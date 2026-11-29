"""Checks that mssql-python can connect to your SQL Server and bulk copy.  Run: python scripts/check_bulk.py

Uses throwaway temp tables only; nothing in Payroll_API is touched.
"""
import sys
from datetime import date
from decimal import Decimal

import mssql_python

from app import config

if not config.BULK_CONNECTION_STRING:
    sys.exit("Set BULK_CONNECTION_STRING in .env first (see .env.example).")

conn = mssql_python.connect(config.BULK_CONNECTION_STRING)
cur = conn.cursor()
cur.execute("SELECT @@VERSION")
print("Connected:", cur.fetchone()[0].splitlines()[0])

# Test 1: the data types the app sends (text, date, decimal, NULLs)
cur.execute("CREATE TABLE ##check_types (id INT, name NVARCHAR(50), day DATE, amount DECIMAL(12,2))")
conn.commit()
rows = [(1, "Alice", date(2026, 11, 20), Decimal("2000.00")),
        (2, None, date(2026, 11, 21), Decimal("-100.60"))]
res = cur.bulkcopy("##check_types", rows, column_mappings=["id", "name", "day", "amount"])
cur.execute("SELECT COUNT(*) FROM ##check_types")
print("Types test:", res, "-> rows in table:", cur.fetchone()[0])

# Test 2: a table with an identity column, as ADP_Audit_Exceptions has
cur.execute("CREATE TABLE ##check_identity (id INT IDENTITY(1,1) PRIMARY KEY, name NVARCHAR(50))")
conn.commit()
res = cur.bulkcopy("##check_identity", [("a",), ("b",), ("c",)], column_mappings=["name"])
cur.execute("SELECT id, name FROM ##check_identity ORDER BY id")
print("Identity test:", res, "->", [tuple(r) for r in cur.fetchall()])

conn.close()
print("OK: bulk copy works with this connection string.")
