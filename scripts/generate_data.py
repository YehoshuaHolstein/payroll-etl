"""Creates synthetic ADP-style payroll data with known, injected errors.

Outputs (in ../sample_data by default, which Git ignores except sample_export.csv):
  adp_export.csv          the payroll export, errors included
  gl_journal.csv          what the general ledger says gross wages SHOULD be, per pay period
  injected_errors_key.csv answer key: which rows got which error (used by the tests)

Stdlib only. Fixed seed, so the data is the same every run.
"""
import csv
import os
import random
from datetime import date, timedelta

DEPARTMENTS = ["Finance", "HR", "IT", "Operations", "Sales"]
FIRST = ["Alex", "Jordan", "Sam", "Taylor", "Morgan", "Casey", "Riley", "Jamie", "Drew", "Avery",
         "Quinn", "Reese", "Blake", "Cameron", "Dana", "Ellis", "Finley", "Harper", "Kendall", "Logan"]
LAST = ["Smith", "Johnson", "Brown", "Davis", "Miller", "Wilson", "Moore", "Clark", "Lewis", "Walker",
        "Hall", "Allen", "Young", "King", "Wright", "Scott", "Green", "Baker", "Adams", "Nelson"]

COLUMNS = ["employee_id", "employee_name", "department", "pay_date", "period_start", "period_end",
           "regular_hours", "overtime_hours", "hourly_rate", "regular_pay", "overtime_pay",
           "gross_pay", "federal_tax", "state_tax", "social_security", "medicare",
           "other_deductions", "net_pay"]

# error code -> how many rows get it. Codes match the rule codes in rules.py.
INJECTIONS = {
    "DUPLICATE_ROW": 6,
    "MISSING_EMPLOYEE_ID": 4,
    "UNKNOWN_DEPARTMENT": 3,
    "PAY_DATE_INVALID": 4,
    "HOURS_OUT_OF_RANGE": 3,
    "NEG_NET_PAY": 3,
    "GROSS_MISMATCH": 6,
    "SS_TAX_MISMATCH": 3,
    "MEDICARE_TAX_MISMATCH": 2,
    "NET_MISMATCH": 5,
}


def _net(r):
    return round(r["gross_pay"] - r["federal_tax"] - r["state_tax"]
                 - r["social_security"] - r["medicare"] - r["other_deductions"], 2)


def build_row(emp, period_end, rnd):
    reg_hours = 80 if rnd.random() < 0.9 else rnd.choice([64, 72, 76])
    ot_hours = rnd.choice([2, 4, 6, 8, 10, 12]) if (reg_hours == 80 and rnd.random() < 0.3) else 0
    rate = emp["rate"]
    r = {
        "employee_id": emp["id"], "employee_name": emp["name"], "department": emp["dept"],
        "pay_date": (period_end + timedelta(days=6)).isoformat(),
        "period_start": (period_end - timedelta(days=13)).isoformat(),
        "period_end": period_end.isoformat(),
        "regular_hours": reg_hours, "overtime_hours": ot_hours, "hourly_rate": rate,
        "regular_pay": round(rate * reg_hours, 2),
        "overtime_pay": round(rate * 1.5 * ot_hours, 2),
    }
    r["gross_pay"] = round(r["regular_pay"] + r["overtime_pay"], 2)
    r["federal_tax"] = round(r["gross_pay"] * 0.12, 2)
    r["state_tax"] = round(r["gross_pay"] * 0.04, 2)
    r["social_security"] = round(r["gross_pay"] * 0.062, 2)
    r["medicare"] = round(r["gross_pay"] * 0.0145, 2)
    r["other_deductions"] = float(rnd.choice([0, 0, 25, 40, 60]))
    r["net_pay"] = _net(r)
    return r


# ---- injectors: each damages one row in exactly the way its rule should catch ----
def _missing_id(r, rnd):
    r["employee_id"] = ""


def _unknown_dept(r, rnd):
    r["department"] = rnd.choice(["Marketng", "Legal", "XX-99"])


def _bad_pay_date(r, rnd):
    r["pay_date"] = (date.fromisoformat(r["period_end"]) - timedelta(days=3)).isoformat()


def _bad_hours(r, rnd):
    r["regular_hours"] = rnd.choice([120, 96, -8])


def _neg_net(r, rnd):
    r["other_deductions"] = round(r["gross_pay"] + 100, 2)
    r["net_pay"] = _net(r)


def _gross(r, rnd):
    r["gross_pay"] = round(r["gross_pay"] + rnd.choice([-1, 1]) * rnd.uniform(50, 500), 2)


def _ss(r, rnd):
    r["social_security"] = round(r["social_security"] + rnd.uniform(20, 80), 2)


def _medicare(r, rnd):
    r["medicare"] = round(r["medicare"] + rnd.uniform(10, 40), 2)


def _net_mismatch(r, rnd):
    r["net_pay"] = round(r["net_pay"] + rnd.uniform(100, 400), 2)


INJECTORS = {
    "MISSING_EMPLOYEE_ID": _missing_id, "UNKNOWN_DEPARTMENT": _unknown_dept,
    "PAY_DATE_INVALID": _bad_pay_date, "HOURS_OUT_OF_RANGE": _bad_hours,
    "NEG_NET_PAY": _neg_net, "GROSS_MISMATCH": _gross, "SS_TAX_MISMATCH": _ss,
    "MEDICARE_TAX_MISMATCH": _medicare, "NET_MISMATCH": _net_mismatch,
}


def generate(out_dir, seed=42):
    os.makedirs(out_dir, exist_ok=True)
    rnd = random.Random(seed)

    employees = [{"id": f"E{1001 + i}", "name": f"{FIRST[i % 20]} {LAST[(i * 7) % 20]}",
                  "dept": DEPARTMENTS[i % 5], "rate": round(rnd.uniform(18, 65), 2)}
                 for i in range(60)]
    period_ends = [date(2026, 8, 15) + timedelta(days=14 * i) for i in range(6)]
    base = [build_row(e, end, rnd) for end in period_ends for e in employees]

    # GL = the truth, computed BEFORE any errors are injected
    gl = {}
    for r in base:
        gl[r["period_end"]] = round(gl.get(r["period_end"], 0) + r["gross_pay"], 2)

    # each injected row is distinct, so every error has exactly one cause
    picks = rnd.sample(range(len(base)), sum(INJECTIONS.values()))
    key, dups, pos = [], [], 0
    for code, n in INJECTIONS.items():
        for i in picks[pos:pos + n]:
            r = base[i]
            key.append({"error_type": code, "employee_id": r["employee_id"], "period_end": r["period_end"]})
            if code == "DUPLICATE_ROW":
                dups.append(dict(r))
            else:
                INJECTORS[code](r, rnd)
        pos += n

    rows = list(base)
    for d in dups:
        rows.insert(rnd.randrange(len(rows) + 1), d)

    paths = {"adp": os.path.join(out_dir, "adp_export.csv"),
             "gl": os.path.join(out_dir, "gl_journal.csv"),
             "key": os.path.join(out_dir, "injected_errors_key.csv")}
    with open(paths["adp"], "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows)
    with open(paths["gl"], "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["period_end", "gl_gross_wages"])
        w.writerows(sorted(gl.items()))
    with open(paths["key"], "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["error_type", "employee_id", "period_end"])
        w.writeheader()
        w.writerows(key)
    return paths


if __name__ == "__main__":
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sample_data")
    for name, path in generate(os.path.normpath(out)).items():
        print("wrote", path)
