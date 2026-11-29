import os

from dotenv import load_dotenv

load_dotenv()

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "mssql+pymssql://sa:CHANGE_ME@localhost:1433/Payroll_API",
)

# How rows get into SQL Server:
#   sqlalchemy  standard inserts (default)
#   json        one set-based INSERT ... SELECT per table using OPENJSON (fast, works with pymssql)
#   bulk        mssql-python bulk copy (fastest; needs BULK_CONNECTION_STRING)
LOAD_METHOD = os.getenv("LOAD_METHOD", "sqlalchemy").strip().lower()
if LOAD_METHOD not in {"sqlalchemy", "json", "bulk"}:
    raise ValueError(f"LOAD_METHOD must be sqlalchemy, json or bulk, not {LOAD_METHOD!r}")

BULK_CONNECTION_STRING = os.getenv("BULK_CONNECTION_STRING") or None
