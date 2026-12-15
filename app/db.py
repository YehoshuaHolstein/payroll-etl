"""Table definitions, engine, and table creation."""
from functools import lru_cache

from sqlalchemy import (
    Column, Date, DateTime, Integer, MetaData, Numeric, String, Table, create_engine,
    insert, select,
)

from . import config
from .schema import DATE_COLS, DEFAULT_DEPARTMENTS, NUM_COLS, SOURCE_COLS, STRING_COLS

metadata = MetaData()


def _typed_cols():
    cols = []
    for c in SOURCE_COLS:
        if c in STRING_COLS:
            cols.append(Column(c, String(255)))
        elif c in DATE_COLS:
            cols.append(Column(c, Date))
        else:
            cols.append(Column(c, Numeric(12, 2)))
    return cols


# Rows exactly as received (all text), so bad values are never lost.
adp_raw = Table(
    "ADP_Raw_Export", metadata,
    Column("batch_id", String(36), primary_key=True),
    Column("row_id", Integer, primary_key=True, autoincrement=False),
    *[Column(c, String(255)) for c in SOURCE_COLS],
)

# Rows that survived the rules, typed, with corrections applied.
adp_clean = Table(
    "ADP_Clean", metadata,
    Column("batch_id", String(36), primary_key=True),
    Column("row_id", Integer, primary_key=True, autoincrement=False),
    *_typed_cols(),
)

audit_exceptions = Table(
    "ADP_Audit_Exceptions", metadata,
    Column("exception_id", Integer, primary_key=True, autoincrement=True),
    Column("batch_id", String(36), nullable=False, index=True),
    Column("row_id", Integer, nullable=False),
    Column("rule_code", String(50), nullable=False),
    Column("action", String(20), nullable=False),
    Column("detail", String(255)),
    Column("employee_id", String(255)),
    Column("period_end", Date),
    Column("gross_pay", Numeric(12, 2)),
)

corrections_log = Table(
    "ADP_Corrections_Log", metadata,
    Column("correction_id", Integer, primary_key=True, autoincrement=True),
    Column("batch_id", String(36), nullable=False, index=True),
    Column("row_id", Integer, nullable=False),
    Column("rule_code", String(50), nullable=False),
    Column("column_name", String(50), nullable=False),
    Column("old_value", Numeric(12, 2)),
    Column("new_value", Numeric(12, 2)),
)

# General ledger control totals: what gross wages SHOULD be for each pay period.
gl_journal = Table(
    "GL_Journal", metadata,
    Column("period_end", Date, primary_key=True),
    Column("gl_gross_wages", Numeric(14, 2), nullable=False),
)

dept_master = Table("Dept_Master", metadata, Column("department", String(100), primary_key=True))

batch_log = Table(
    "Import_Batch_Log", metadata,
    Column("batch_id", String(36), primary_key=True),
    Column("file_name", String(255)),
    Column("status", String(30), nullable=False),
    Column("row_count", Integer),
    Column("clean_count", Integer),
    Column("removed_count", Integer),
    Column("quarantined_count", Integer),
    Column("corrections_count", Integer),
    Column("started_at", DateTime, nullable=False),
    Column("finished_at", DateTime),
    Column("error_message", String(1000)),
)


@lru_cache
def get_engine():
    return create_engine(config.DATABASE_URL, pool_pre_ping=True)


def init_db(engine) -> None:
    """Create missing tables and seed Dept_Master. Existing tables/rows are left alone."""
    metadata.create_all(engine)
    with engine.begin() as conn:
        have = {d.lower() for (d,) in conn.execute(select(dept_master.c.department))}
        new = [{"department": d} for d in DEFAULT_DEPARTMENTS if d.lower() not in have]
        if new:
            conn.execute(insert(dept_master), new)
