"""Single source of truth for the export layout (same columns as the a-Shell version)."""

SOURCE_COLS = [
    "employee_id", "employee_name", "department", "pay_date", "period_start",
    "period_end", "regular_hours", "overtime_hours", "hourly_rate", "regular_pay",
    "overtime_pay", "gross_pay", "federal_tax", "state_tax", "social_security",
    "medicare", "other_deductions", "net_pay",
]
STRING_COLS = ["employee_id", "employee_name", "department"]
DATE_COLS = ["pay_date", "period_start", "period_end"]
NUM_COLS = [c for c in SOURCE_COLS if c not in STRING_COLS + DATE_COLS]

# Seeded into Dept_Master by `python -m app.init_db`. Add more via POST /departments.
DEFAULT_DEPARTMENTS = ["Sales", "Finance", "Operations", "HR", "IT"]
