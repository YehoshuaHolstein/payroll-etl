"""Payroll-to-GL reconciliation: the pure function, then end to end through the API."""
from datetime import date

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from app.db import get_engine, init_db
from app.main import app
from app.recon import reconcile
from scripts.generate_data import generate

P1, P2 = date(2026, 11, 14), date(2026, 11, 28)
ROW = ["employee_id", "period_end", "gross_pay"]


def frames(gl, clean, quarantined=()):
    return (pd.DataFrame(gl, columns=["period_end", "gl_gross_wages"]),
            pd.DataFrame(clean, columns=ROW), pd.DataFrame(list(quarantined), columns=ROW))


def by_period(df):
    return df.set_index("period_end")


# ---------- the pure function ----------
def test_matched_when_payroll_equals_gl():
    out = by_period(reconcile(*frames([(P1, 3000.0)], [("E1", P1, 1000.0), ("E2", P1, 2000.0)])))
    assert out.loc[P1, "status"] == "MATCHED" and out.loc[P1, "variance"] == 0


def test_quarantined_rows_explain_the_difference():
    out = by_period(reconcile(*frames([(P1, 3000.0)], [("E1", P1, 1000.0)], [("E2", P1, 2000.0)])))
    r = out.loc[P1]
    assert (r.variance, r.quarantined_gross, r.unexplained, r.status) == (2000.0, 2000.0, 0.0, "EXPLAINED")


def test_unexplained_difference_is_out_of_balance():
    out = by_period(reconcile(*frames([(P1, 3000.0)], [("E1", P1, 1000.0)], [("E2", P1, 1500.0)])))
    assert out.loc[P1, "unexplained"] == 500.0 and out.loc[P1, "status"] == "OUT_OF_BALANCE"


def test_missing_sides():
    out = by_period(reconcile(*frames([(P2, 500.0)], [("E1", P1, 1000.0)])))
    assert out.loc[P1, "status"] == "NO_GL" and out.loc[P2, "status"] == "NO_PAYROLL"


def test_quarantined_row_since_loaded_is_not_outstanding():
    out = by_period(reconcile(*frames([(P1, 3000.0)], [("E1", P1, 1000.0), ("E2", P1, 2000.0)],
                                      [("E2", P1, 2000.0)])))
    assert out.loc[P1, "quarantined_rows"] == 0 and out.loc[P1, "status"] == "MATCHED"


def test_same_row_quarantined_twice_counts_once():
    out = by_period(reconcile(*frames([(P1, 3000.0)], [("E1", P1, 1000.0)],
                                      [("E2", P1, 2000.0), ("E2", P1, 2000.0)])))
    assert out.loc[P1, "quarantined_gross"] == 2000.0 and out.loc[P1, "status"] == "EXPLAINED"


def test_within_tolerance_is_matched():
    out = by_period(reconcile(*frames([(P1, 1000.01)], [("E1", P1, 1000.0)])))
    assert out.loc[P1, "status"] == "MATCHED"


# ---------- end to end on the generated data ----------
@pytest.fixture
def client(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'recon.db'}")
    init_db(engine)
    app.dependency_overrides[get_engine] = lambda: engine
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture(scope="module")
def generated(tmp_path_factory):
    return generate(str(tmp_path_factory.mktemp("gen")))


def post(client, url, path):
    with open(path, "rb") as f:
        return client.post(url, files={"file": ("f.csv", f, "text/csv")})


def statuses(client):
    return {r["status"] for r in client.get("/reconciliation").json()}


def test_generated_payroll_reconciles_to_gl(client, generated):
    assert post(client, "/batches", generated["adp"]).status_code == 201
    assert post(client, "/gl", generated["gl"]).json() == {"periods_loaded": 6}
    rows = client.get("/reconciliation").json()
    assert len(rows) == 6
    # every difference is rows waiting in quarantine; nothing unexplained
    assert all(abs(r["unexplained"]) < 0.005 for r in rows)
    assert {r["status"] for r in rows} <= {"MATCHED", "EXPLAINED"}
    assert sum(r["quarantined_rows"] for r in rows) == 4 + 3 + 4 + 3 + 3   # quarantine injections


def test_reloading_the_same_file_does_not_double_count(client, generated):
    post(client, "/batches", generated["adp"])
    post(client, "/gl", generated["gl"])
    before = client.get("/reconciliation").json()
    post(client, "/batches", generated["adp"])          # everything ALREADY_LOADED or re-quarantined
    assert client.get("/reconciliation").json() == before


def test_fixing_a_department_clears_its_quarantine(client, generated):
    post(client, "/batches", generated["adp"])
    post(client, "/gl", generated["gl"])
    for d in ("Marketng", "Legal", "XX-99"):            # the generator's bad departments
        client.post("/departments", json={"department": d})
    post(client, "/batches", generated["adp"])          # those rows now load
    rows = client.get("/reconciliation").json()
    assert sum(r["quarantined_rows"] for r in rows) == 4 + 4 + 3 + 3
    assert all(abs(r["unexplained"]) < 0.005 for r in rows)


def test_gl_upload_replaces_a_period_and_rejects_bad_rows(client):
    assert client.post("/gl", files={"file": ("g.csv", b"period_end,gl_gross_wages\n2026-11-14,100\n")}).status_code == 201
    assert client.post("/gl", files={"file": ("g.csv", b"period_end,gl_gross_wages\n2026-11-14,250\n")}).status_code == 201
    assert client.get("/reconciliation").json()[0]["gl_gross"] == 250.0
    r = client.post("/gl", files={"file": ("g.csv", b"period_end,gl_gross_wages\nnope,1\n")})
    assert r.status_code == 400 and "row(s): 1" in r.json()["detail"]


def test_sample_file_without_gl_is_no_gl(client):
    post(client, "/batches", "sample_data/sample_export.csv")
    assert statuses(client) == {"NO_GL"}
