"""Fast insert with OPENJSON.

Each table's rows are sent to SQL Server as JSON text and unpacked in one set-based
INSERT ... SELECT. That avoids thousands of small insert batches (and SQL Server's
2,100-parameter limit), uses the pymssql connection you already have, and runs inside
the same transaction as everything else, so a failed batch still rolls back completely.
"""
import json
from datetime import date
from decimal import Decimal

from sqlalchemy import Date, DateTime, Integer, Numeric, String, text

from .bulk import _value, bulk_columns

CHUNK_ROWS = 10_000   # rows per statement; keeps each JSON string a sensible size


def sql_type(t) -> str:
    if isinstance(t, Numeric):
        return f"DECIMAL({t.precision},{t.scale})"
    if isinstance(t, Integer):
        return "INT"
    if isinstance(t, String):
        return f"NVARCHAR({t.length})"
    if isinstance(t, DateTime):
        return "DATETIME2"
    if isinstance(t, Date):
        return "DATE"
    raise TypeError(f"No OPENJSON type mapping for {t!r}")


def build_sql(table) -> str:
    cols = bulk_columns(table)
    by_name = {c.name: c for c in table.columns}
    names = ", ".join(f"[{c}]" for c in cols)
    spec = ", ".join(f"[{c}] {sql_type(by_name[c].type)} '$.{c}'" for c in cols)
    return (f"INSERT INTO [{table.name}] ({names}) "
            f"SELECT {names} FROM OPENJSON(:payload) WITH ({spec})")


def _jsonable(column, v):
    v = _value(column, v)              # money -> Decimal rounded to cents
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, date):
        return v.isoformat()
    return v


def payloads(table, rows, chunk_rows: int = CHUNK_ROWS):
    """Yield JSON text, one string per chunk of rows."""
    cols = bulk_columns(table)
    by_name = {c.name: c for c in table.columns}
    for i in range(0, len(rows), chunk_rows):
        part = [{c: _jsonable(by_name[c], r.get(c)) for c in cols} for r in rows[i:i + chunk_rows]]
        yield json.dumps(part)


def insert_json(conn, table, rows) -> None:
    sql = text(build_sql(table))
    for payload in payloads(table, rows):
        conn.execute(sql, {"payload": payload})


insert_json.label = "json"
