"""Times each load method on synthetic payroll rows.

  python -m scripts.benchmark 100000
  python -m scripts.benchmark 100000 --methods sqlalchemy,json,bulk

Writes to the database in your .env, then deletes its own batches. Start at 100,000 rows:
the standard method builds every row in memory and gets slow and heavy at a million.
"""
import argparse
import random
import time
from datetime import date, timedelta

import pandas as pd
from sqlalchemy import delete, select

from app import config
from app.db import (adp_clean, adp_raw, audit_exceptions, batch_log, corrections_log,
                    dept_master, get_engine, init_db)
from app.jsonload import insert_json
from app.loader import process_batch
from app.rules import coerce_types, run_rules
from app.schema import SOURCE_COLS
from scripts.generate_data import build_row

DEPTS = ["Finance", "HR", "IT", "Operations", "Sales"]


def make_frame(n: int, seed: int = 1) -> pd.DataFrame:
    rnd = random.Random(seed)
    ends = [date(2026, 8, 15) + timedelta(days=14 * i) for i in range(6)]
    rows = []
    for i in range(n):
        k = i // 6   # six pay periods per employee, so (employee, period) is always unique
        emp = {"id": f"E{k + 1:07d}", "name": f"Employee {k + 1}", "dept": DEPTS[k % 5],
               "rate": round(rnd.uniform(18, 65), 2)}
        rows.append(build_row(emp, ends[i % 6], rnd))
    return pd.DataFrame(rows, columns=SOURCE_COLS).astype(str)


def cleanup(engine, batch_id):
    with engine.begin() as conn:
        for t in (adp_raw, adp_clean, audit_exceptions, corrections_log, batch_log):
            conn.execute(delete(t).where(t.c.batch_id == batch_id))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("rows", type=int)
    ap.add_argument("--methods", default="sqlalchemy,json")
    args = ap.parse_args()

    engine = get_engine()
    init_db(engine)
    print(f"Building {args.rows:,} synthetic rows...")
    df = make_frame(args.rows)

    with engine.connect() as conn:
        depts = [d for (d,) in conn.execute(select(dept_master.c.department))]
    t0 = time.perf_counter()
    run_rules(coerce_types(df), depts)
    rules_s = time.perf_counter() - t0
    print(f"pandas rules alone: {rules_s:.1f}s ({args.rows / rules_s:,.0f} rows/s)\n")

    print(f"{'method':<11}{'total s':>9}{'rows/s':>10}{'load-only s':>13}")
    for method in args.methods.split(","):
        method = method.strip()
        kwargs = {}
        if method == "json":
            kwargs["inserter"] = insert_json
        elif method == "bulk":
            from app.bulk import make_bulk_loader
            kwargs["bulk_loader"] = make_bulk_loader(config.BULK_CONNECTION_STRING)
        elif method != "sqlalchemy":
            raise SystemExit(f"Unknown method {method!r}")
        t0 = time.perf_counter()
        out = process_batch(engine, "benchmark", df, **kwargs)
        total = time.perf_counter() - t0
        print(f"{method:<11}{total:>9.1f}{args.rows / total:>10,.0f}{max(total - rules_s, 0):>13.1f}")
        cleanup(engine, out["batch_id"])


if __name__ == "__main__":
    main()
