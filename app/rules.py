"""Payroll audit rules in pandas, ported from the a-Shell/SQLite rules.py.

Same three kinds of rule, same run order, same thresholds:
  REMOVED      duplicates: logged to ADP_Audit_Exceptions, dropped from clean
  QUARANTINED  can't be fixed automatically: logged, dropped from clean
  CORRECTED    safe to recompute: before/after to ADP_Corrections_Log, clean updated

Each rule runs on the rows still in clean, so removals and corrections made by earlier
rules are seen by later ones (gross is corrected before the taxes that depend on it).
Rules are plain functions of a DataFrame, so they can be unit tested with no database.
"""
from dataclasses import dataclass
from typing import Callable, Optional

import numpy as np
import pandas as pd

from .schema import DATE_COLS, NUM_COLS, STRING_COLS

SS_RATE = 0.062          # Social Security employee rate
MEDICARE_RATE = 0.0145   # Medicare employee rate
TOLERANCE = 0.02         # dollars; absorbs rounding to cents
EPS = 1e-9               # guards float noise at exactly the tolerance

REMOVED, QUARANTINED, CORRECTED = "REMOVED", "QUARANTINED", "CORRECTED"

EXC_COLS = ["row_id", "rule_code", "action", "detail", "employee_id", "period_end", "gross_pay"]
CORR_COLS = ["row_id", "rule_code", "column_name", "old_value", "new_value"]


# ---------- typing ----------
def coerce_types(raw: pd.DataFrame) -> pd.DataFrame:
    """All-text CSV frame -> typed frame. Unreadable values become NaN/NaT.
    row_id is the data row number (file line number minus 1). raw must have a default index."""
    out = pd.DataFrame(index=raw.index)
    out["row_id"] = raw.index + 1
    for col in STRING_COLS:
        s = raw[col].astype("object").map(lambda v: v.strip() if isinstance(v, str) else v)
        out[col] = s.map(lambda v: None if v == "" else v)
    for col in DATE_COLS:
        out[col] = pd.to_datetime(raw[col], errors="coerce", format="mixed")
    for col in NUM_COLS:
        cleaned = raw[col].astype(str).str.replace(r"[$,\s]", "", regex=True)
        out[col] = pd.to_numeric(cleaned, errors="coerce")
    return out


def round_money(s: pd.Series) -> pd.Series:
    """Round to cents, halves away from zero (what SQL ROUND does; Python's round() does not)."""
    return np.sign(s) * np.floor(s.abs() * 100 + 0.5 + EPS) / 100


def _net(d: pd.DataFrame) -> pd.Series:
    return d.gross_pay - d.federal_tax - d.state_tax - d.social_security - d.medicare - d.other_deductions


# ---------- rules ----------
@dataclass(frozen=True)
class Rule:
    code: str
    action: str
    detail: str
    test: Callable[[pd.DataFrame], pd.Series]          # True = the rule applies to this row
    column: Optional[str] = None                       # CORRECTED rules only
    fix: Optional[Callable[[pd.DataFrame], pd.Series]] = None


def period_key(d: pd.DataFrame) -> pd.Series:
    """'employee_id|YYYY-MM-DD' for each row; NaN when either part is missing."""
    return d.employee_id + "|" + d.period_end.dt.strftime("%Y-%m-%d")


def build_rules(valid_departments, already_loaded=frozenset()) -> list:
    """already_loaded: period_key strings for employee + pay period pairs that are
    already in ADP_Clean from an earlier completed batch."""
    valid = {d.strip().lower() for d in valid_departments}  # case-insensitive, like SQL Server
    loaded = set(already_loaded)

    return [
        # ----- REMOVE -----
        Rule("DUPLICATE_ROW", REMOVED,
             "Same employee and pay period appears earlier in this file; later copy removed",
             lambda d: d.duplicated(subset=["employee_id", "period_end"], keep="first")
             & d.employee_id.notna()),

        # ----- QUARANTINE -----
        # Quarantined, not removed: a re-sent pay period may be an accidental re-upload
        # or a deliberate re-run with adjustments, and payroll has to decide which.
        Rule("ALREADY_LOADED", QUARANTINED,
             "Employee and pay period already loaded by an earlier batch; review before reloading",
             lambda d: period_key(d).isin(loaded)),
        Rule("MISSING_EMPLOYEE_ID", QUARANTINED,
             "Employee ID is blank; cannot tell whom this was paid to",
             lambda d: d.employee_id.isna()),
        # Added in the pandas port: SQLite accepted any text; typed pandas columns need this.
        Rule("INVALID_VALUE", QUARANTINED,
             "A date or amount is missing or unreadable",
             lambda d: d[DATE_COLS + NUM_COLS].isna().any(axis=1)),
        Rule("UNKNOWN_DEPARTMENT", QUARANTINED,
             "Department not in Dept_Master; cannot post to a cost center",
             lambda d: d.department.isna() | ~d.department.fillna("").str.lower().isin(valid)),
        Rule("PAY_DATE_INVALID", QUARANTINED,
             "Pay date is on or before the pay period end",
             lambda d: d.pay_date <= d.period_end),
        Rule("HOURS_OUT_OF_RANGE", QUARANTINED,
             "Biweekly regular hours outside 0-80 or overtime outside 0-40",
             lambda d: (d.regular_hours < 0) | (d.regular_hours > 80)
             | (d.overtime_hours < 0) | (d.overtime_hours > 40)),
        Rule("NEG_NET_PAY", QUARANTINED,
             "Deductions exceed gross pay; needs payroll review",
             lambda d: d.net_pay < 0),

        # ----- CORRECT (order matters: gross first, net last) -----
        Rule("GROSS_MISMATCH", CORRECTED, "Gross recomputed from regular + overtime pay",
             lambda d: (d.gross_pay - (d.regular_pay + d.overtime_pay)).abs() > TOLERANCE + EPS,
             "gross_pay", lambda d: round_money(d.regular_pay + d.overtime_pay)),
        Rule("SS_TAX_MISMATCH", CORRECTED, "Social Security recomputed at the employee rate",
             lambda d: (d.social_security - d.gross_pay * SS_RATE).abs() > TOLERANCE + EPS,
             "social_security", lambda d: round_money(d.gross_pay * SS_RATE)),
        Rule("MEDICARE_TAX_MISMATCH", CORRECTED, "Medicare recomputed at the employee rate",
             lambda d: (d.medicare - d.gross_pay * MEDICARE_RATE).abs() > TOLERANCE + EPS,
             "medicare", lambda d: round_money(d.gross_pay * MEDICARE_RATE)),
        Rule("NET_MISMATCH", CORRECTED, "Net recomputed from gross minus deductions",
             lambda d: (d.net_pay - _net(d)).abs() > TOLERANCE + EPS,
             "net_pay", lambda d: round_money(_net(d))),
    ]


# ---------- engine ----------
@dataclass
class RuleResult:
    clean: pd.DataFrame
    exceptions: pd.DataFrame
    corrections: pd.DataFrame
    counts: dict            # rule_code -> rows affected, in run order


def run_rules(df: pd.DataFrame, valid_departments, already_loaded=frozenset()) -> RuleResult:
    clean = df.copy()
    exc_parts, corr_parts, counts = [], [], {}

    for rule in build_rules(valid_departments, already_loaded):
        mask = rule.test(clean).fillna(False).astype(bool)
        counts[rule.code] = int(mask.sum())
        if not mask.any():
            continue
        hit = clean[mask]

        if rule.action == CORRECTED:
            new = rule.fix(hit)
            corr_parts.append(pd.DataFrame({
                "row_id": hit["row_id"], "rule_code": rule.code, "column_name": rule.column,
                "old_value": hit[rule.column], "new_value": new,
            }))
            clean.loc[mask, rule.column] = new
        else:
            exc_parts.append(
                hit[["row_id", "employee_id", "period_end", "gross_pay"]].assign(
                    rule_code=rule.code, action=rule.action, detail=rule.detail)[EXC_COLS]
            )
            clean = clean[~mask]

    return RuleResult(
        clean=clean.reset_index(drop=True),
        exceptions=pd.concat(exc_parts, ignore_index=True) if exc_parts else pd.DataFrame(columns=EXC_COLS),
        corrections=pd.concat(corr_parts, ignore_index=True) if corr_parts else pd.DataFrame(columns=CORR_COLS),
        counts=counts,
    )
