"""Payroll audit rules.

Each rule plays the role of a stored procedure: it takes (con, batch_id), changes data
inside the caller's transaction, and returns the number of rows affected.

Three kinds of rule:
  REMOVE     duplicates: logged to ADP_Audit_Exceptions (action REMOVED), deleted from ADP_Clean
  QUARANTINE can't be fixed automatically: logged (action QUARANTINED), deleted from ADP_Clean
  CORRECT    safe to recompute: before/after written to ADP_Corrections_Log, ADP_Clean updated

The SQL fragments below are f-strings built from constants in this file only,
never from user input.
"""

SS_RATE = 0.062          # Social Security employee rate
MEDICARE_RATE = 0.0145   # Medicare employee rate
TOLERANCE = 0.02         # dollars; absorbs rounding to cents

SOURCE_COLS = ["employee_id", "employee_name", "department", "pay_date", "period_start",
               "period_end", "regular_hours", "overtime_hours", "hourly_rate", "regular_pay",
               "overtime_pay", "gross_pay", "federal_tax", "state_tax", "social_security",
               "medicare", "other_deductions", "net_pay"]

NET_EXPR = "gross_pay - federal_tax - state_tax - social_security - medicare - other_deductions"


# ---------- helpers ----------
def _remove(con, batch_id, rule_code, action, detail, where_sql):
    con.execute(f"""
        INSERT INTO ADP_Audit_Exceptions
            (batch_id, row_id, rule_code, action, detail, employee_id, period_end, gross_pay)
        SELECT batch_id, row_id, ?, ?, ?, employee_id, period_end, gross_pay
        FROM ADP_Clean WHERE batch_id = ? AND ({where_sql})""",
        (rule_code, action, detail, batch_id))
    cur = con.execute(f"DELETE FROM ADP_Clean WHERE batch_id = ? AND ({where_sql})", (batch_id,))
    return cur.rowcount


def _correct(con, batch_id, rule_code, column, new_expr, where_sql):
    con.execute(f"""
        INSERT INTO ADP_Corrections_Log (batch_id, row_id, rule_code, column_name, old_value, new_value)
        SELECT batch_id, row_id, ?, ?, {column}, {new_expr}
        FROM ADP_Clean WHERE batch_id = ? AND ({where_sql})""",
        (rule_code, column, batch_id))
    cur = con.execute(f"UPDATE ADP_Clean SET {column} = {new_expr} WHERE batch_id = ? AND ({where_sql})",
                      (batch_id,))
    return cur.rowcount


# ---------- REMOVE ----------
def usp_duplicate_rows(con, batch_id):
    return _remove(con, batch_id, "DUPLICATE_ROW", "REMOVED",
                   "Same employee and pay period already loaded; later copy removed",
                   "employee_id IS NOT NULL AND row_id NOT IN "
                   "(SELECT MIN(row_id) FROM ADP_Clean GROUP BY batch_id, employee_id, period_end)")


# ---------- QUARANTINE ----------
def usp_missing_employee_id(con, batch_id):
    return _remove(con, batch_id, "MISSING_EMPLOYEE_ID", "QUARANTINED",
                   "Employee ID is blank; cannot tell whom this was paid to",
                   "employee_id IS NULL OR TRIM(employee_id) = ''")


def usp_unknown_department(con, batch_id):
    return _remove(con, batch_id, "UNKNOWN_DEPARTMENT", "QUARANTINED",
                   "Department not in Dept_Master; cannot post to a cost center",
                   "department IS NULL OR department NOT IN (SELECT department FROM Dept_Master)")


def usp_pay_date_invalid(con, batch_id):
    return _remove(con, batch_id, "PAY_DATE_INVALID", "QUARANTINED",
                   "Pay date is on or before the pay period end",
                   "pay_date <= period_end")


def usp_hours_out_of_range(con, batch_id):
    return _remove(con, batch_id, "HOURS_OUT_OF_RANGE", "QUARANTINED",
                   "Biweekly regular hours outside 0-80 or overtime outside 0-40",
                   "regular_hours < 0 OR regular_hours > 80 OR overtime_hours < 0 OR overtime_hours > 40")


def usp_negative_net_pay(con, batch_id):
    return _remove(con, batch_id, "NEG_NET_PAY", "QUARANTINED",
                   "Deductions exceed gross pay; needs payroll review",
                   "net_pay < 0")


# ---------- CORRECT (order matters: gross first, net last) ----------
def usp_correct_gross(con, batch_id):
    return _correct(con, batch_id, "GROSS_MISMATCH", "gross_pay",
                    "ROUND(regular_pay + overtime_pay, 2)",
                    f"ABS(gross_pay - (regular_pay + overtime_pay)) > {TOLERANCE}")


def usp_correct_social_security(con, batch_id):
    return _correct(con, batch_id, "SS_TAX_MISMATCH", "social_security",
                    f"ROUND(gross_pay * {SS_RATE}, 2)",
                    f"ABS(social_security - gross_pay * {SS_RATE}) > {TOLERANCE}")


def usp_correct_medicare(con, batch_id):
    return _correct(con, batch_id, "MEDICARE_TAX_MISMATCH", "medicare",
                    f"ROUND(gross_pay * {MEDICARE_RATE}, 2)",
                    f"ABS(medicare - gross_pay * {MEDICARE_RATE}) > {TOLERANCE}")


def usp_correct_net(con, batch_id):
    return _correct(con, batch_id, "NET_MISMATCH", "net_pay",
                    f"ROUND({NET_EXPR}, 2)",
                    f"ABS(net_pay - ({NET_EXPR})) > {TOLERANCE}")


# Run order. Rule code -> function.
RULES = [
    ("DUPLICATE_ROW", usp_duplicate_rows),
    ("MISSING_EMPLOYEE_ID", usp_missing_employee_id),
    ("UNKNOWN_DEPARTMENT", usp_unknown_department),
    ("PAY_DATE_INVALID", usp_pay_date_invalid),
    ("HOURS_OUT_OF_RANGE", usp_hours_out_of_range),
    ("NEG_NET_PAY", usp_negative_net_pay),
    ("GROSS_MISMATCH", usp_correct_gross),
    ("SS_TAX_MISMATCH", usp_correct_social_security),
    ("MEDICARE_TAX_MISMATCH", usp_correct_medicare),
    ("NET_MISMATCH", usp_correct_net),
]
