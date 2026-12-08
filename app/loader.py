"""Loads one batch: log it, store raw rows, run the rules, store clean rows and findings.

Three load methods, same rules and same results:
  * sqlalchemy (default) and json (inserter=insert_json): everything in one transaction,
    so a failure rolls the whole batch back
  * bulk (bulk_loader=...): one bulk copy per table. Bulk copy commits on its own
    connection, so if anything fails the batch's rows are deleted and the batch is marked FAILED.
Readers should only trust batches whose status is COMPLETED or COMPLETED_WITH_EXCEPTIONS.
"""
import uuid
from datetime import datetime, timezone

import pandas as pd
from sqlalchemy import delete, insert, select, update

from .db import (adp_clean, adp_raw, audit_exceptions, batch_log, corrections_log,
                 dept_master)
from .rules import QUARANTINED, REMOVED, coerce_types, run_rules

from .schema import DATE_COLS
# Batches whose rows count as loaded (see the module docstring).
GOOD_STATUSES = ("COMPLETED", "COMPLETED_WITH_EXCEPTIONS")


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _records(df: pd.DataFrame, date_cols=(), **extra) -> list:
    """DataFrame -> plain-Python dicts (NaN/NaT -> None) that the DB driver accepts."""
    out = df.copy()
    if len(out):
        for c in date_cols:
            out[c] = out[c].dt.date
    rows = out.astype(object).where(out.notna(), None).to_dict("records")
    for r in rows:
        r.update(extra)
    return rows


def _purge(engine, batch_id: str, original: Exception) -> None:
    """Remove whatever a failed bulk load managed to write."""
    try:
        with engine.begin() as conn:
            for table in (adp_raw, adp_clean, audit_exceptions, corrections_log):
                conn.execute(delete(table).where(table.c.batch_id == batch_id))
    except Exception as purge_exc:
        raise RuntimeError(f"{original}; cleanup of partial rows also failed: {purge_exc}") from original


def _already_loaded(conn, typed: pd.DataFrame) -> set:
    """period_key strings ('employee_id|YYYY-MM-DD') already in ADP_Clean from completed
    batches, limited to the pay period ends in this file so the query stays small."""
    ends = typed["period_end"].dropna()
    if ends.empty:
        return set()
    q = (select(adp_clean.c.employee_id, adp_clean.c.period_end).distinct()
         .join(batch_log, batch_log.c.batch_id == adp_clean.c.batch_id)
         .where(batch_log.c.status.in_(GOOD_STATUSES))
         .where(adp_clean.c.period_end.between(ends.min().date(), ends.max().date())))
    return {f"{emp}|{pd.Timestamp(end):%Y-%m-%d}" for emp, end in conn.execute(q)}


def _insert_rows(conn, table, rows) -> None:
    conn.execute(insert(table), rows)


def process_batch(engine, file_name: str, raw: pd.DataFrame, bulk_loader=None, inserter=None) -> dict:
    batch_id = str(uuid.uuid4())

    # Committed on its own so a FAILED status survives any rollback or cleanup below.
    with engine.begin() as conn:
        conn.execute(insert(batch_log).values(
            batch_id=batch_id, file_name=(file_name or "unknown")[:255],
            status="RUNNING", started_at=_now()))

    try:
        typed = coerce_types(raw)
        with engine.connect() as conn:
            depts = [d for (d,) in conn.execute(select(dept_master.c.department))]
            loaded = _already_loaded(conn, typed)
        result = run_rules(typed, depts, loaded)

        removed = int((result.exceptions["action"] == REMOVED).sum())
        quarantined = int((result.exceptions["action"] == QUARANTINED).sum())
        # Control total: every row received must be clean, removed, or quarantined.
        if len(typed) != len(result.clean) + removed + quarantined:
            raise RuntimeError("Row counts do not reconcile; batch not loaded")

        loads = [
            (adp_raw, _records(raw.assign(row_id=typed["row_id"]), batch_id=batch_id)),
            (adp_clean, _records(result.clean, DATE_COLS, batch_id=batch_id)),
            (audit_exceptions, _records(result.exceptions, ["period_end"], batch_id=batch_id)),
            (corrections_log, _records(result.corrections, batch_id=batch_id)),
        ]
        status = "COMPLETED_WITH_EXCEPTIONS" if quarantined else "COMPLETED"

        def finish():
            return update(batch_log).where(batch_log.c.batch_id == batch_id).values(
                status=status, row_count=len(typed), clean_count=len(result.clean),
                removed_count=removed, quarantined_count=quarantined,
                corrections_count=len(result.corrections), finished_at=_now())

        if bulk_loader is None:
            insert_rows = inserter or _insert_rows
            with engine.begin() as conn:   # everything commits together or not at all
                for table, rows in loads:
                    if rows:
                        insert_rows(conn, table, rows)
                conn.execute(finish())
        else:
            try:
                for table, rows in loads:
                    if rows:
                        bulk_loader(table, rows)
                with engine.begin() as conn:
                    conn.execute(finish())
            except Exception as exc:
                _purge(engine, batch_id, exc)
                raise
    except Exception as exc:
        with engine.begin() as conn:
            conn.execute(update(batch_log).where(batch_log.c.batch_id == batch_id).values(
                status="FAILED", error_message=str(exc)[:1000], finished_at=_now()))
        raise

    return {
        "batch_id": batch_id, "file_name": file_name, "status": status,
        "load_method": "bulk" if bulk_loader else getattr(inserter, "label", "sqlalchemy"),
        "rows_received": len(typed), "rows_clean": len(result.clean),
        "rows_removed": removed, "rows_quarantined": quarantined,
        "fields_corrected": len(result.corrections),
        "by_rule": {k: v for k, v in result.counts.items() if v},
    }
