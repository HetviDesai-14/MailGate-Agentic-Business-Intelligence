"""stg.<Table>_stg tables: created from the reflected target, holding raw text values per batch.

Every data column is NVARCHAR and nullable so that bad-but-readable values (e.g. "TBD" in a date
column) can be shown to the reviewer instead of being rejected before anyone sees them.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass

from sqlalchemy import Engine, text

from mailgate.schema.reflect import TargetTable

STAGING_SCHEMA = "stg"
SYSTEM_COLUMNS = {"batch_id", "row_num", "source_row", "row_status", "errors_json"}
ROW_STATUSES = ("NEW", "VALID", "WARNING", "ERROR", "EXCLUDED")


def staging_name(target: TargetTable) -> str:
    return f"{target.name}_stg"


def _q(name: str) -> str:
    return "[" + name.replace("]", "]]") + "]"


def _qualified(target: TargetTable) -> str:
    return f"{_q(STAGING_SCHEMA)}.{_q(staging_name(target))}"


def ensure_staging_table(engine: Engine, target: TargetTable) -> list[str]:
    """Create stg.<Table>_stg if missing, or add columns the target gained since. Returns actions."""
    clash = [c.name for c in target.data_columns if c.name.lower() in SYSTEM_COLUMNS]
    if clash:
        raise ValueError(f"{target.name} has columns that clash with staging system columns: {clash}")
    actions = []
    with engine.begin() as conn:
        exists = conn.execute(text("SELECT OBJECT_ID(:o, 'U')"),
                              {"o": f"{STAGING_SCHEMA}.{staging_name(target)}"}).scalar()
        if exists is None:
            data_cols = ",\n".join(f"    {_q(c.name)} NVARCHAR(4000) NULL" for c in target.data_columns)
            conn.exec_driver_sql(f"""
                CREATE TABLE {_qualified(target)} (
                    batch_id    UNIQUEIDENTIFIER NOT NULL,
                    row_num     INT NOT NULL,
                    source_row  INT NULL,
                    row_status  NVARCHAR(10) NOT NULL CONSTRAINT {_q('DF_' + staging_name(target) + '_status')} DEFAULT N'NEW',
                    errors_json NVARCHAR(MAX) NULL,
                {data_cols},
                    CONSTRAINT {_q('PK_' + staging_name(target))} PRIMARY KEY (batch_id, row_num)
                )""")
            actions.append(f"created {STAGING_SCHEMA}.{staging_name(target)}")
        else:
            have = {r[0].lower() for r in conn.execute(text(
                "SELECT name FROM sys.columns WHERE object_id = OBJECT_ID(:o)"),
                {"o": f"{STAGING_SCHEMA}.{staging_name(target)}"})}
            for c in target.data_columns:
                if c.name.lower() not in have:
                    conn.exec_driver_sql(f"ALTER TABLE {_qualified(target)} ADD {_q(c.name)} NVARCHAR(4000) NULL")
                    actions.append(f"added column {c.name}")
    return actions


@dataclass
class StagedRow:
    row_num: int
    source_row: int | None
    status: str
    errors: list[dict]
    values: dict[str, str | None]


def write_rows(engine: Engine, target: TargetTable, batch_id: uuid.UUID, rows: list[dict[str, str]],
               source_rows: list[int] | None = None) -> int:
    """Replace the staged rows of one batch atomically (re-staging a new version is idempotent)."""
    cols = [c.name for c in target.data_columns]
    unknown = {k for r in rows for k in r} - set(cols)
    if unknown:
        raise ValueError(f"values for unknown columns {sorted(unknown)}")
    insert = (f"INSERT INTO {_qualified(target)} (batch_id, row_num, source_row, "
              + ", ".join(_q(c) for c in cols) + ") VALUES (?, ?, ?" + ", ?" * len(cols) + ")")
    params = [
        (str(batch_id), i, (source_rows[i] if source_rows else i), *[(r.get(c) or None) for c in cols])
        for i, r in enumerate(rows)
    ]
    with engine.begin() as conn:
        conn.exec_driver_sql(f"DELETE FROM {_qualified(target)} WHERE batch_id = ?", (str(batch_id),))
        if params:
            conn.exec_driver_sql(insert, params)
    return len(params)


def read_rows(engine: Engine, target: TargetTable, batch_id: uuid.UUID) -> list[StagedRow]:
    cols = [c.name for c in target.data_columns]
    sql = (f"SELECT row_num, source_row, row_status, errors_json, " + ", ".join(_q(c) for c in cols)
           + f" FROM {_qualified(target)} WHERE batch_id = ? ORDER BY row_num")
    with engine.connect() as conn:
        out = []
        for r in conn.exec_driver_sql(sql, (str(batch_id),)):
            out.append(StagedRow(r[0], r[1], r[2], json.loads(r[3]) if r[3] else [],
                                 dict(zip(cols, r[4:], strict=True))))
        return out


def set_row_status(engine: Engine, target: TargetTable, batch_id: uuid.UUID,
                   statuses: dict[int, tuple[str, list[dict]]]) -> None:
    bad = {s for s, _ in statuses.values()} - set(ROW_STATUSES)
    if bad:
        raise ValueError(f"invalid row status {bad}")
    sql = f"UPDATE {_qualified(target)} SET row_status = ?, errors_json = ? WHERE batch_id = ? AND row_num = ?"
    params = [(s, json.dumps(e) if e else None, str(batch_id), n) for n, (s, e) in statuses.items()]
    with engine.begin() as conn:
        if params:
            conn.exec_driver_sql(sql, params)


def delete_batch(engine: Engine, target: TargetTable, batch_id: uuid.UUID) -> None:
    with engine.begin() as conn:
        conn.exec_driver_sql(f"DELETE FROM {_qualified(target)} WHERE batch_id = ?", (str(batch_id),))
