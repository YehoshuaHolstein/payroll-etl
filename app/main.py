"""FastAPI service.  Run:  uvicorn app.main:app --reload   then open /docs"""
import io

import pandas as pd
from fastapi import Depends, FastAPI, File, HTTPException, Query, UploadFile
from pandas.errors import EmptyDataError, ParserError
from pydantic import BaseModel
from sqlalchemy import func, insert, select

from . import config
from .bulk import get_bulk_loader
from .db import (adp_clean, audit_exceptions, batch_log, corrections_log, dept_master,
                 get_engine)
from .jsonload import insert_json
from .loader import process_batch
from .schema import SOURCE_COLS

app = FastAPI(title="Payroll ETL API", version="0.2.0")


def get_inserter():
    """FastAPI dependency: the OPENJSON inserter when LOAD_METHOD=json, else None (plain inserts)."""
    return insert_json if config.LOAD_METHOD == "json" else None


def _rows(engine, stmt):
    with engine.connect() as conn:
        return [dict(r._mapping) for r in conn.execute(stmt)]


@app.get("/health")
def health():
    return {"status": "ok"}


# ---------- batches ----------
@app.post("/batches", status_code=201)
def create_batch(file: UploadFile = File(...), engine=Depends(get_engine),
                 bulk_loader=Depends(get_bulk_loader), inserter=Depends(get_inserter)):
    """Upload an ADP-style CSV: it is loaded, run through the rules, and logged as one batch."""
    content = file.file.read()
    if not content:
        raise HTTPException(400, "The uploaded file is empty")
    try:
        df = pd.read_csv(io.BytesIO(content), dtype=str)
    except (ParserError, EmptyDataError, UnicodeDecodeError) as exc:
        raise HTTPException(400, f"Could not read the file as CSV: {exc}")

    df.columns = [str(c).strip().lower() for c in df.columns]
    missing = [c for c in SOURCE_COLS if c not in df.columns]
    if missing:
        raise HTTPException(400, f"Missing required columns: {', '.join(missing)}")
    if df.empty:
        raise HTTPException(400, "The file has a header but no data rows")

    return process_batch(engine, file.filename, df[SOURCE_COLS].reset_index(drop=True),
                         bulk_loader, inserter)


@app.get("/batches")
def list_batches(limit: int = Query(20, le=200), engine=Depends(get_engine)):
    return _rows(engine, select(batch_log).order_by(batch_log.c.started_at.desc()).limit(limit))


@app.get("/batches/{batch_id}")
def get_batch(batch_id: str, engine=Depends(get_engine)):
    rows = _rows(engine, select(batch_log).where(batch_log.c.batch_id == batch_id))
    if not rows:
        raise HTTPException(404, "Batch not found")
    return rows[0]


@app.get("/batches/{batch_id}/exceptions")
def get_exceptions(batch_id: str, action: str | None = None, engine=Depends(get_engine)):
    """Removed and quarantined rows. Filter with ?action=quarantined or ?action=removed."""
    stmt = select(audit_exceptions).where(audit_exceptions.c.batch_id == batch_id)
    if action:
        stmt = stmt.where(audit_exceptions.c.action == action.upper())
    return _rows(engine, stmt.order_by(audit_exceptions.c.row_id, audit_exceptions.c.exception_id))


@app.get("/batches/{batch_id}/corrections")
def get_corrections(batch_id: str, engine=Depends(get_engine)):
    """Before/after for every field the rules corrected."""
    stmt = select(corrections_log).where(corrections_log.c.batch_id == batch_id)
    return _rows(engine, stmt.order_by(corrections_log.c.row_id, corrections_log.c.correction_id))


@app.get("/batches/{batch_id}/clean")
def get_clean(batch_id: str, limit: int = Query(100, le=1000), engine=Depends(get_engine)):
    stmt = select(adp_clean).where(adp_clean.c.batch_id == batch_id).order_by(adp_clean.c.row_id)
    return _rows(engine, stmt.limit(limit))


# ---------- Dept_Master ----------
class DepartmentIn(BaseModel):
    department: str


@app.get("/departments")
def list_departments(engine=Depends(get_engine)):
    return [r["department"] for r in _rows(engine, select(dept_master).order_by(dept_master.c.department))]


@app.post("/departments", status_code=201)
def add_department(body: DepartmentIn, engine=Depends(get_engine)):
    name = body.department.strip()
    if not name:
        raise HTTPException(400, "Department name is blank")
    with engine.begin() as conn:
        exists = conn.execute(select(dept_master).where(
            func.lower(dept_master.c.department) == name.lower())).first()
        if exists:
            raise HTTPException(409, "Department already exists")
        conn.execute(insert(dept_master).values(department=name))
    return {"department": name}
