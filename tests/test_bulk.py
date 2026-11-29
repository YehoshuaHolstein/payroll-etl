from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, insert, select

from app.bulk import get_bulk_loader, to_tuples
from app.db import (adp_clean, adp_raw, audit_exceptions, batch_log, corrections_log,
                    get_engine, init_db)
from app.main import app

SAMPLE = "sample_data/sample_export.csv"
ALL_TABLES = (adp_raw, adp_clean, audit_exceptions, corrections_log)


def test_to_tuples_skips_identity_and_formats_money():
    rows = [{"batch_id": "b", "row_id": 3, "rule_code": "NEG_NET_PAY", "action": "QUARANTINED",
             "detail": "d", "employee_id": None, "period_end": date(2026, 11, 14),
             "gross_pay": 400.005}]
    cols, data = to_tuples(audit_exceptions, rows)
    assert cols == ["batch_id", "row_id", "rule_code", "action", "detail",
                    "employee_id", "period_end", "gross_pay"]          # no exception_id
    assert data == [("b", 3, "NEG_NET_PAY", "QUARANTINED", "d", None,
                     date(2026, 11, 14), Decimal("400.01"))]


@pytest.fixture
def env(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'bulk.db'}")
    init_db(engine)
    app.dependency_overrides[get_engine] = lambda: engine
    return engine


def fake_loader(engine, fail_on=None):
    """Stands in for mssql-python: inserts via SQLAlchemy, optionally failing on one table."""
    def load(table, rows):
        if table.name == fail_on:
            raise RuntimeError("simulated bulk copy failure")
        with engine.begin() as conn:
            conn.execute(insert(table), rows)
    return load


def upload(client):
    with open(SAMPLE, "rb") as f:
        return client.post("/batches", files={"file": ("sample_export.csv", f, "text/csv")})


def count(engine, table):
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(table)).scalar()


def test_bulk_path_gives_same_results(env):
    app.dependency_overrides[get_bulk_loader] = lambda: fake_loader(env)
    body = upload(TestClient(app)).json()
    assert body["load_method"] == "bulk"
    assert (body["rows_received"], body["rows_clean"], body["rows_removed"],
            body["rows_quarantined"], body["fields_corrected"]) == (15, 8, 1, 6, 6)
    assert body["status"] == "COMPLETED_WITH_EXCEPTIONS"
    assert [count(env, t) for t in ALL_TABLES] == [15, 8, 7, 6]


def test_failed_bulk_load_leaves_no_rows_behind(env):
    app.dependency_overrides[get_bulk_loader] = lambda: fake_loader(env, fail_on="ADP_Audit_Exceptions")
    r = upload(TestClient(app, raise_server_exceptions=False))
    assert r.status_code == 500
    assert [count(env, t) for t in ALL_TABLES] == [0, 0, 0, 0]     # raw and clean were purged
    with env.connect() as conn:
        row = conn.execute(select(batch_log)).one()
    assert row.status == "FAILED" and "simulated" in row.error_message
