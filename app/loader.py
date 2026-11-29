"""Loads one batch: log it, store raw rows, run the rules, store clean rows and findings."""
import uuid
from datetime import datetime, timezone

import pandas as pd
from sqlalchemy import insert, select, update

from .db import (adp_clean, adp_raw, audit_exceptions, batch_log, corrections_log,
                 dept_master)
from .rules import QUARANTINED, REMOVED, coerce_types, run_rules
from .schema import DATE_COLS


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


def process_batch(engine, file_name: str, raw: pd.DataFrame) -> dict:
    batch_id = str(uuid.uuid4())

    # Committed on its own so a FAILED status survives the rollback of the load.
    with engine.begin() as conn:
        conn.execute(insert(batch_log).values(
            batch_id=batch_id, file_name=(file_name or "unknown")[:255],
            status="RUNNING", started_at=_now()))

    try:
        typed = coerce_types(raw)
        raw_rows = _records(raw.assign(row_id=typed["row_id"]), batch_id=batch_id)

        with engine.begin() as conn:   # everything below commits together or not at all
            depts = [d for (d,) in conn.execute(select(dept_master.c.department))]
            result = run_rules(typed, depts)

            removed = int((result.exceptions["action"] == REMOVED).sum())
            quarantined = int((result.exceptions["action"] == QUARANTINED).sum())
            # Control total: every row received must be clean, removed, or quarantined.
            if len(typed) != len(result.clean) + removed + quarantined:
                raise RuntimeError("Row counts do not reconcile; batch rolled back")

            conn.execute(insert(adp_raw), raw_rows)
            if len(result.clean):
                conn.execute(insert(adp_clean),
                             _records(result.clean, DATE_COLS, batch_id=batch_id))
            if len(result.exceptions):
                conn.execute(insert(audit_exceptions),
                             _records(result.exceptions, ["period_end"], batch_id=batch_id))
            if len(result.corrections):
                conn.execute(insert(corrections_log),
                             _records(result.corrections, batch_id=batch_id))

            status = "COMPLETED_WITH_EXCEPTIONS" if quarantined else "COMPLETED"
            conn.execute(update(batch_log).where(batch_log.c.batch_id == batch_id).values(
                status=status, row_count=len(typed), clean_count=len(result.clean),
                removed_count=removed, quarantined_count=quarantined,
                corrections_count=len(result.corrections), finished_at=_now()))
    except Exception as exc:
        with engine.begin() as conn:
            conn.execute(update(batch_log).where(batch_log.c.batch_id == batch_id).values(
                status="FAILED", error_message=str(exc)[:1000], finished_at=_now()))
        raise

    return {
        "batch_id": batch_id, "file_name": file_name, "status": status,
        "rows_received": len(typed), "rows_clean": len(result.clean),
        "rows_removed": removed, "rows_quarantined": quarantined,
        "fields_corrected": len(result.corrections),
        "by_rule": {k: v for k, v in result.counts.items() if v},
    }
