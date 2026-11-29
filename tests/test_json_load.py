import json
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, insert, select

from app.db import (adp_clean, adp_raw, audit_exceptions, batch_log, corrections_log,
                    get_engine, init_db)
from app.jsonload import build_sql, payloads
from app.main import app, get_inserter

SAMPLE = "sample_data/sample_export.csv"
ALL_TABLES = (adp_raw, adp_clean, audit_exceptions, corrections_log)


def test_build_sql_maps_types_and_skips_identity():
    sql = build_sql(audit_exceptions)
    assert sql.startswith("INSERT INTO [ADP_Audit_Exceptions] ([batch_id], [row_id], [rule_code]")
    assert "FROM OPENJSON(:payload) WITH (" in sql
    assert "[row_id] INT '$.row_id'" in sql
    assert "[gross_pay] DECIMAL(12,2) '$.gross_pay'" in sql
    assert "[period_end] DATE '$.period_end'" in sql
    assert "[employee_id] NVARCHAR(255) '$.employee_id'" in sql
    assert "exception_id" not in sql            # identity column is assigned by SQL Server


def test_payloads_chunk_and_encode_values():
    rows = [{"batch_id": "b", "row_id": i, "rule_code": "X", "action": "REMOVED", "detail": "O'Brien",
             "employee_id": None, "period_end": date(2026, 11, 14), "gross_pay": 400.005}
            for i in range(5)]
    chunks = list(payloads(audit_exceptions, rows, chunk_rows=2))
    assert [len(json.loads(c)) for c in chunks] == [2, 2, 1]
    first = json.loads(chunks[0])[0]
    assert first["period_end"] == "2026-11-14"
    assert first["gross_pay"] == 400.01 and first["employee_id"] is None
    assert first["detail"] == "O'Brien"


@pytest.fixture
def env(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'json.db'}")
    init_db(engine)
    app.dependency_overrides[get_engine] = lambda: engine
    return engine


def fake_inserter(fail_on=None):
    """Stands in for insert_json (SQLite has no OPENJSON): same call shape, plain inserts."""
    def run(conn, table, rows):
        if table.name == fail_on:
            raise RuntimeError("simulated insert failure")
        conn.execute(insert(table), rows)
    run.label = "json"
    return run


def upload(client):
    with open(SAMPLE, "rb") as f:
        return client.post("/batches", files={"file": ("sample_export.csv", f, "text/csv")})


def count(engine, table):
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(table)).scalar()


def test_json_method_reports_itself_and_loads_everything(env):
    app.dependency_overrides[get_inserter] = lambda: fake_inserter()
    body = upload(TestClient(app)).json()
    assert body["load_method"] == "json"
    assert (body["rows_received"], body["rows_clean"], body["rows_quarantined"]) == (15, 8, 6)
    assert [count(env, t) for t in ALL_TABLES] == [15, 8, 7, 6]


def test_json_method_rolls_back_the_whole_batch_on_failure(env):
    app.dependency_overrides[get_inserter] = lambda: fake_inserter(fail_on="ADP_Audit_Exceptions")
    assert upload(TestClient(app, raise_server_exceptions=False)).status_code == 500
    assert [count(env, t) for t in ALL_TABLES] == [0, 0, 0, 0]     # nothing partial left behind
    with env.connect() as conn:
        row = conn.execute(select(batch_log)).one()
    assert row.status == "FAILED" and "simulated" in row.error_message
