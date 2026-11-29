"""Fast loading through mssql-python's cursor.bulkcopy() (TDS bulk insert, the same
mechanism bcp and SSIS fast load use).

bulkcopy() opens its own connection and commits on its own, so it cannot join the
SQLAlchemy transaction. The loader handles that by deleting a failed batch's rows.
"""
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache

from sqlalchemy import Numeric

from . import config

CENT = Decimal("0.01")


def bulk_columns(table) -> list:
    """Columns we supply data for. Identity columns are left out so SQL Server assigns them."""
    return [c.name for c in table.columns if c.autoincrement is not True]


def _value(column, v):
    if v is None:
        return None
    if isinstance(column.type, Numeric):
        return Decimal(repr(float(v))).quantize(CENT, rounding=ROUND_HALF_UP)
    return v


def to_tuples(table, rows):
    """List of dict rows -> (column names, list of tuples in that column order)."""
    cols = bulk_columns(table)
    by_name = {c.name: c for c in table.columns}
    data = [tuple(_value(by_name[c], row.get(c)) for c in cols) for row in rows]
    return cols, data


def make_bulk_loader(connection_string: str, timeout: int = 600):
    import mssql_python  # imported here so SQLite tests and plain installs don't need it

    def load(table, rows):
        cols, data = to_tuples(table, rows)
        conn = mssql_python.connect(connection_string)
        try:
            result = conn.cursor().bulkcopy(
                table.name, data, column_mappings=cols,
                use_internal_transaction=True, timeout=timeout,
            )
        finally:
            conn.close()
        if result["rows_copied"] != len(data):
            raise RuntimeError(
                f"Bulk copy into {table.name}: sent {len(data)} rows, "
                f"server reports {result['rows_copied']}")
    return load


@lru_cache
def get_bulk_loader():
    """FastAPI dependency: the bulk loader when LOAD_METHOD=bulk, else None."""
    if config.LOAD_METHOD != "bulk":
        return None
    if not config.BULK_CONNECTION_STRING:
        raise ValueError("LOAD_METHOD=bulk needs BULK_CONNECTION_STRING in .env")
    return make_bulk_loader(config.BULK_CONNECTION_STRING)
