import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from app.db import get_engine, init_db
from app.main import app

SAMPLE = "sample_data/sample_export.csv"


@pytest.fixture
def client(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    init_db(engine)
    app.dependency_overrides[get_engine] = lambda: engine
    yield TestClient(app)
    app.dependency_overrides.clear()


def upload(client):
    with open(SAMPLE, "rb") as f:
        return client.post("/batches", files={"file": ("sample_export.csv", f, "text/csv")})


def test_upload_summary_and_reconciliation(client):
    r = upload(client)
    assert r.status_code == 201
    b = r.json()
    assert (b["rows_received"], b["rows_clean"], b["rows_removed"], b["rows_quarantined"]) == (15, 8, 1, 6)
    assert b["fields_corrected"] == 6
    assert b["status"] == "COMPLETED_WITH_EXCEPTIONS"
    assert b["rows_received"] == b["rows_clean"] + b["rows_removed"] + b["rows_quarantined"]


def test_query_endpoints(client):
    bid = upload(client).json()["batch_id"]
    assert client.get(f"/batches/{bid}").json()["clean_count"] == 8
    q = client.get(f"/batches/{bid}/exceptions", params={"action": "quarantined"}).json()
    assert len(q) == 6
    corr = client.get(f"/batches/{bid}/corrections").json()
    assert len(corr) == 6 and {"old_value", "new_value", "rule_code"} <= set(corr[0])
    assert len(client.get(f"/batches/{bid}/clean").json()) == 8


def test_raw_rows_keep_bad_values(client):
    bid = upload(client).json()["batch_id"]
    # the unreadable gross_pay "TBD" is quarantined, not silently turned into something else
    exc = client.get(f"/batches/{bid}/exceptions").json()
    assert any(e["rule_code"] == "INVALID_VALUE" and e["row_id"] == 15 for e in exc)


def test_adding_department_releases_quarantined_row(client):
    assert client.post("/departments", json={"department": "Marketing"}).status_code == 201
    assert client.post("/departments", json={"department": "marketing"}).status_code == 409
    b = upload(client).json()
    assert b["rows_quarantined"] == 5 and b["rows_clean"] == 9


def test_bad_uploads_rejected(client):
    r = client.post("/batches", files={"file": ("bad.csv", b"a,b\n1,2\n", "text/csv")})
    assert r.status_code == 400 and "Missing required columns" in r.json()["detail"]
    assert client.get("/batches/nope").status_code == 404


def test_same_file_twice_loads_nothing_new(client):
    first = upload(client).json()
    second = upload(client).json()
    assert second["rows_clean"] == 0
    assert second["by_rule"]["ALREADY_LOADED"] == first["rows_clean"] == 8
    assert second["status"] == "COMPLETED_WITH_EXCEPTIONS"
    assert second["rows_received"] == second["rows_clean"] + second["rows_removed"] + second["rows_quarantined"]
    # only the first batch's rows are in ADP_Clean
    assert len(client.get(f"/batches/{second['batch_id']}/clean").json()) == 0


def test_failed_batches_do_not_block_a_reload(client):
    from sqlalchemy import update
    from app.db import batch_log
    bid = upload(client).json()["batch_id"]
    engine = app.dependency_overrides[get_engine]()
    with engine.begin() as conn:
        conn.execute(update(batch_log).where(batch_log.c.batch_id == bid).values(status="FAILED"))
    assert upload(client).json()["rows_clean"] == 8
