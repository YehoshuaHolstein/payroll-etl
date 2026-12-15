"""Payroll-to-GL reconciliation: does loaded gross pay agree with the general ledger?

For each pay period:
  gl_gross            control total from GL_Journal
  payroll_gross       gross pay in ADP_Clean (completed batches only, corrections applied)
  variance            gl_gross - payroll_gross
  quarantined_gross   gross on rows still held in quarantine for that period
  unexplained         variance - quarantined_gross

Status:
  MATCHED         payroll agrees with the GL
  EXPLAINED       the whole difference is rows waiting in quarantine; clear them and it matches
  OUT_OF_BALANCE  a difference nobody can account for yet: investigate
  NO_GL           payroll was loaded but the GL has no total for the period
  NO_PAYROLL      the GL has a total but no payroll has been loaded
The reconciliation logic is a pure function of three DataFrames so it can be tested with no database.
"""
import pandas as pd
from sqlalchemy import select

from .db import adp_clean, audit_exceptions, batch_log, gl_journal
from .loader import GOOD_STATUSES
from .rules import QUARANTINED

TOLERANCE = 0.01   # dollars

OUT_COLS = ["period_end", "gl_gross", "payroll_gross", "variance", "quarantined_rows",
            "quarantined_gross", "unexplained", "status"]


def _key(df: pd.DataFrame) -> pd.Series:
    return df["employee_id"].astype("string") + "|" + df["period_end"].astype(str)


def reconcile(gl: pd.DataFrame, clean: pd.DataFrame, quarantined: pd.DataFrame,
              tolerance: float = TOLERANCE) -> pd.DataFrame:
    """gl: period_end, gl_gross_wages.  clean and quarantined: employee_id, period_end, gross_pay.
    period_end values must be comparable (all datetime.date, say)."""
    q = quarantined.copy()
    if len(q):
        # A quarantined employee + period that has since been loaded (fixed and re-uploaded)
        # is no longer outstanding.
        q = q[~_key(q).isin(set(_key(clean).dropna()))]
        # The same row quarantined by several uploads counts once. Rows with a blank employee ID
        # are matched on pay period + gross instead (two blank-ID rows with the same gross in the
        # same period would count once; rare, and they need fixing either way).
        has_id = q["employee_id"].notna()
        q = pd.concat([q[has_id].drop_duplicates(["employee_id", "period_end"]),
                       q[~has_id].drop_duplicates(["period_end", "gross_pay"])])

    pay = clean.groupby("period_end")["gross_pay"].sum().rename("payroll_gross")
    qg = q.groupby("period_end")["gross_pay"].agg(["size", "sum"]).rename(
        columns={"size": "quarantined_rows", "sum": "quarantined_gross"})
    glt = gl.set_index("period_end")["gl_gross_wages"].rename("gl_gross")

    out = pd.concat([glt, pay, qg], axis=1)
    out.index.name = "period_end"
    out = out.reset_index().sort_values("period_end", ignore_index=True)
    for c in ["gl_gross", "payroll_gross", "quarantined_gross"]:
        out[c] = out[c].astype(float).round(2)
    out["quarantined_rows"] = out["quarantined_rows"].fillna(0).astype(int)
    out["quarantined_gross"] = out["quarantined_gross"].fillna(0.0)

    loaded = out["payroll_gross"].notna()
    out["payroll_gross"] = out["payroll_gross"].fillna(0.0)
    out["variance"] = (out["gl_gross"] - out["payroll_gross"]).round(2)
    out["unexplained"] = (out["variance"] - out["quarantined_gross"]).round(2)

    def status(r, was_loaded):
        if pd.isna(r.gl_gross):
            return "NO_GL"
        if not was_loaded and r.quarantined_rows == 0:
            return "NO_PAYROLL"
        if abs(r.variance) <= tolerance:
            return "MATCHED"
        if abs(r.unexplained) <= tolerance:
            return "EXPLAINED"
        return "OUT_OF_BALANCE"

    out["status"] = [status(r, l) for r, l in zip(out.itertuples(), loaded)]
    return out[OUT_COLS]


def _frame(conn, stmt, cols) -> pd.DataFrame:
    df = pd.DataFrame(conn.execute(stmt).all(), columns=cols)
    if "gross_pay" in df:
        df["gross_pay"] = df["gross_pay"].astype(float)
    if "gl_gross_wages" in df:
        df["gl_gross_wages"] = df["gl_gross_wages"].astype(float)
    return df


def run_reconciliation(engine) -> pd.DataFrame:
    good = batch_log.c.status.in_(GOOD_STATUSES)
    row_cols = ["employee_id", "period_end", "gross_pay"]
    with engine.connect() as conn:
        gl = _frame(conn, select(gl_journal.c.period_end, gl_journal.c.gl_gross_wages),
                    ["period_end", "gl_gross_wages"])
        clean = _frame(conn, select(adp_clean.c.employee_id, adp_clean.c.period_end,
                                    adp_clean.c.gross_pay)
                       .join(batch_log, batch_log.c.batch_id == adp_clean.c.batch_id)
                       .where(good), row_cols)
        quarantined = _frame(conn, select(audit_exceptions.c.employee_id,
                                          audit_exceptions.c.period_end,
                                          audit_exceptions.c.gross_pay)
                             .join(batch_log, batch_log.c.batch_id == audit_exceptions.c.batch_id)
                             .where(good)
                             .where(audit_exceptions.c.action == QUARANTINED)
                             # these rows are copies of rows already in ADP_Clean
                             .where(audit_exceptions.c.rule_code != "ALREADY_LOADED")
                             .where(audit_exceptions.c.period_end.is_not(None)), row_cols)
    return reconcile(gl, clean, quarantined)
