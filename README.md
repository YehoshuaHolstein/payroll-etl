# Payroll ETL: Audit & Reconciliation Pipeline

**In plain English:** this project takes a payroll export
(ADP-style CSV) and checks every row before it reaches the
database, the way an accountant reviews a payroll register
before posting it.

**What it does**
- **Catches errors:** duplicate employees, missing IDs or
  dates, unknown departments, pay dates before period end,
  out-of-range hours, negative net pay.
- **Corrects calculation mistakes:** recalculates gross pay,
  Social Security (6.2%), Medicare (1.45%) and net pay, and
  logs every correction, with before and after values, in an
  audit trail.
- **Quarantines what it can't fix** for review instead of
  loading it silently.
- **Proves completeness:** every batch must reconcile
  (received = clean + removed + quarantined) or the entire
  load is rolled back.
- **Prevents double-posting:** rows already loaded in an
  earlier batch are held for review.
- **Reconciles to the general ledger:** for each pay period,
  payroll gross is compared with the GL control total, and
  every dollar of difference is traced to rows waiting in
  quarantine, or flagged as out of balance.

**Why it matters for finance**
These are the controls behind a clean month-end close:
completeness checks, an audit trail for every adjustment,
exception review, protection against duplicate postings,
and a payroll-to-GL reconciliation.
The same approach applies to inventory counts, cost
reports and GL reconciliations.

**Data:** all data is generated test data. No real employee
information is used.

**Built with:** Python (pandas, FastAPI), SQL Server 2022
in Docker, SQLAlchemy. Loads 100,000 rows in about
10 seconds with the optimized OPENJSON load method.

## Results on SQL Server 2022

Run against SQL Server in Docker with the generated test file
(360 payroll rows over 6 pay periods, with known errors deliberately injected).

**Every injected error was caught, and nothing else was:**

| Rule | Caught | Injected | Action |
|---|---|---|---|
| Duplicate row | 6 | 6 | removed |
| Missing employee ID | 4 | 4 | quarantined |
| Unknown department | 3 | 3 | quarantined |
| Pay date before period end | 4 | 4 | quarantined |
| Hours out of range | 3 | 3 | quarantined |
| Negative net pay | 3 | 3 | quarantined |
| Gross pay mismatch | 6 | 6 | corrected |
| Social Security mismatch | 3 | 3 | corrected |
| Medicare mismatch | 2 | 2 | corrected |
| Net pay mismatch | 5 | 5 | corrected |

Batch control total: 366 received = 343 clean + 6 removed + 17 quarantined.

**Payroll reconciles to the general ledger, to the cent:**

| Pay period | GL gross | Payroll gross | Variance | Held in quarantine | Unexplained | Status |
|---|---:|---:|---:|---:|---:|---|
| 2026-08-15 | 191,268.46 | 180,767.16 | 10,501.30 | 10,501.30 (3 rows) | 0.00 | EXPLAINED |
| 2026-08-29 | 191,381.27 | 184,634.87 | 6,746.40 | 6,746.40 (3 rows) | 0.00 | EXPLAINED |
| 2026-09-12 | 192,175.79 | 176,090.03 | 16,085.76 | 16,085.76 (5 rows) | 0.00 | EXPLAINED |
| 2026-09-26 | 192,809.54 | 189,596.64 | 3,212.90 | 3,212.90 (1 row) | 0.00 | EXPLAINED |
| 2026-10-10 | 189,386.17 | 186,714.77 | 2,671.40 | 2,671.40 (1 row) | 0.00 | EXPLAINED |
| 2026-10-24 | 195,065.01 | 180,569.81 | 14,495.20 | 14,495.20 (4 rows) | 0.00 | EXPLAINED |

Every difference between payroll and the GL is a row waiting for review. Clear the
quarantine and each period matches.

**The reconciliation caught a real problem.** On the first run, payroll was exactly
twice the GL in every period: the test file had been loaded twice during earlier
development, before the double-posting guard existed. The guard now stops that, and
the reconciliation would catch it if anything else let it through.

**Load speed (100,000 rows):** 71.7 s with standard inserts, 10.4 s with the
set-based OPENJSON method, about 7x faster. Same rules, same results.

**Tests:** 38 automated tests (pytest), including end-to-end runs on the generated data.

## How it works

```mermaid
flowchart LR
    A[ADP export CSV] -->|POST /batches| B[FastAPI service]
    B --> C[(ADP_Raw_Export<br/>as received)]
    B --> D{Audit rules<br/>pandas}
    D -->|passed or corrected| E[(ADP_Clean)]
    D -->|removed or quarantined| F[(ADP_Audit_Exceptions)]
    D -->|before and after values| G[(ADP_Corrections_Log)]
    B --> H[(Import_Batch_Log)]
    I[GL journal CSV] -->|POST /gl| J[(GL_Journal)]
    E --> K[Reconciliation]
    F --> K
    J --> K
    K -->|GET /reconciliation| L[MATCHED / EXPLAINED /<br/>OUT_OF_BALANCE]
```

The database only stores data. All business logic is in Python (`app/rules.py`,
`app/recon.py`) as plain functions that are unit tested without a database.

## What I'd add for production
- **Scheduled ingestion** from an SFTP drop or Azure Data Factory instead of a manual upload
- **Schema migrations** with Alembic, so table changes are versioned and repeatable
- **Authentication** on the API, and role-based access to payroll data
- **A database-level unique key** on employee + pay period as a second line of defense
- **Continuous integration** running the tests on every pull request

## About
Built by Yehoshua Holstein: SQL Server and SSIS developer (10+ years) with GL and
financial-systems support experience in banking, moving into technical payroll and
finance data roles. [LinkedIn](https://www.linkedin.com/in/yehoshuaholstein)

---

# Technical Details (Python + FastAPI + SQL Server)

Upload an ADP-style CSV to an API. The service stores the file as received, runs the audit
rules in pandas, writes surviving rows to `ADP_Clean`, logs removed/quarantined rows to
`ADP_Audit_Exceptions`, logs every correction (before and after) to `ADP_Corrections_Log`,
and records the run in `Import_Batch_Log`. The database only stores data; all logic is in `app/rules.py`.

Ported from the a-Shell/SQLite version (`v1-ashell/`): same rules, same order, same thresholds.

## Rules (run in this order)
| Rule | Action | What it does |
|---|---|---|
| DUPLICATE_ROW | removed | Same employee + period end twice in one file; later copy dropped |
| ALREADY_LOADED | quarantined | Same employee + period end already in `ADP_Clean` from an earlier completed batch (re-upload or adjustment run; payroll decides) |
| MISSING_EMPLOYEE_ID | quarantined | Blank employee ID |
| INVALID_VALUE | quarantined | Date or amount missing/unreadable (added in the pandas port) |
| UNKNOWN_DEPARTMENT | quarantined | Department not in `Dept_Master` |
| PAY_DATE_INVALID | quarantined | Pay date on or before period end |
| HOURS_OUT_OF_RANGE | quarantined | Regular hours outside 0-80 or overtime outside 0-40 |
| NEG_NET_PAY | quarantined | Net pay below zero |
| GROSS_MISMATCH | corrected | Gross = regular pay + overtime pay |
| SS_TAX_MISMATCH | corrected | Social Security = 6.2% of gross |
| MEDICARE_TAX_MISMATCH | corrected | Medicare = 1.45% of gross |
| NET_MISMATCH | corrected | Net = gross minus all deductions |

Every batch must reconcile: rows received = clean + removed + quarantined, or the load rolls back.

## Reconciliation to the general ledger
After loading, payroll gross is checked against the GL control totals (`GL_Journal`) for each pay period.
Only completed batches count, and corrections are already applied.

| Column | Meaning |
|---|---|
| variance | GL gross minus payroll gross |
| quarantined_gross | Gross on rows still held in quarantine for that period |
| unexplained | variance minus quarantined_gross |

| Status | Meaning |
|---|---|
| MATCHED | Payroll agrees with the GL (within $0.01) |
| EXPLAINED | The whole difference is rows waiting in quarantine; clear them and it matches |
| OUT_OF_BALANCE | A difference nobody can account for yet: investigate |
| NO_GL / NO_PAYROLL | One side has a total for the period and the other doesn't |

Quarantined rows that were later fixed and loaded, `ALREADY_LOADED` copies, and the same row quarantined by
several uploads are not counted twice. On the generated data (`python -m scripts.generate_data`), every
period comes out `EXPLAINED` with $0.00 unexplained:

```
period_end  gl_gross   payroll_gross  variance  quarantined_rows  quarantined_gross  unexplained  status
2026-08-15  191268.46  180767.16      10501.30  3                 10501.30           0.0          EXPLAINED
2026-09-12  192175.79  176090.03      16085.76  5                 16085.76           0.0          EXPLAINED
...
```

```bash
python scripts/upload_csv.py sample_data/adp_export.csv
curl -F file=@sample_data/gl_journal.csv http://127.0.0.1:8000/gl
curl http://127.0.0.1:8000/reconciliation
```

## Setup (Mac, Docker SQL Server already running)
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # then edit the password
```
Create an empty database in SSMS: `CREATE DATABASE Payroll_API;`

```bash
python -m app.init_db                       # creates tables (incl. GL_Journal), seeds Dept_Master
uvicorn app.main:app --reload               # API docs at http://127.0.0.1:8000/docs
python scripts/upload_csv.py sample_data/sample_export.csv
pytest                                      # runs on SQLite, no SQL Server needed
```

## Endpoints
| Method | Path | Purpose |
|---|---|---|
| POST | /batches | Upload a CSV; load, audit, log |
| GET | /batches, /batches/{id} | Batch history and status |
| GET | /batches/{id}/exceptions | Removed/quarantined rows (`?action=quarantined`) |
| GET | /batches/{id}/corrections | Before/after for corrected fields |
| GET | /batches/{id}/clean | Rows that passed |
| GET, POST | /departments | View or add `Dept_Master` entries |
| POST | /gl | Upload GL control totals (`period_end, gl_gross_wages`); a period already loaded is replaced |
| GET | /reconciliation | Payroll gross vs GL gross per pay period |

Edit the starting department list in `app/schema.py` (`DEFAULT_DEPARTMENTS`).

## Fast loading (optional)
`LOAD_METHOD` in `.env` chooses how rows reach SQL Server. Rules and results are identical; the API response shows `load_method`.

| Method | How | Failed batch |
|---|---|---|
| `sqlalchemy` (default) | Standard inserts | Rolled back completely |
| `json` | One set-based `INSERT ... SELECT` per table using `OPENJSON`; works with pymssql | Rolled back completely |
| `bulk` | `mssql-python` bulk copy (TDS bulk insert, like `bcp` and SSIS fast load); needs `BULK_CONNECTION_STRING` | Rows deleted and batch marked `FAILED` (bulk copy commits on its own connection) |

Compare them on your machine (start at 100,000 rows):
```bash
python -m scripts.benchmark 100000 --methods sqlalchemy,json
```
`bulk` also needs Microsoft's driver to find OpenSSL 3. On a Mac with Homebrew's OpenSSL 4 that can fail; `python -m scripts.check_bulk` tests it.
Only trust batches whose status is `COMPLETED` or `COMPLETED_WITH_EXCEPTIONS`.
