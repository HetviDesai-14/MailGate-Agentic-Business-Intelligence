"""SQLAlchemy engine for SQL Server via pyodbc."""
from __future__ import annotations

from functools import lru_cache
from urllib.parse import quote_plus

import pyodbc
from sqlalchemy import Engine, create_engine

from mailgate.settings import Settings, get_settings


def detect_driver() -> str:
    drivers = sorted(d for d in pyodbc.drivers() if d.startswith("ODBC Driver") and "SQL Server" in d)
    if not drivers:
        raise RuntimeError("No 'ODBC Driver xx for SQL Server' installed (install ODBC Driver 18).")
    return drivers[-1]


def odbc_connection_string(s: Settings, database: str | None = None) -> str:
    parts = [
        f"DRIVER={{{s.sql_driver or detect_driver()}}}",
        f"SERVER={s.sql_server}",
        f"DATABASE={database or s.sql_database}",
    ]
    if s.sql_user:
        parts += [f"UID={s.sql_user}", f"PWD={s.sql_password.get_secret_value() if s.sql_password else ''}"]
    else:
        parts.append("Trusted_Connection=yes")
    if s.sql_trust_server_certificate:
        parts.append("TrustServerCertificate=yes")
    return ";".join(parts)


def make_engine(s: Settings | None = None, database: str | None = None) -> Engine:
    s = s or get_settings()
    url = "mssql+pyodbc:///?odbc_connect=" + quote_plus(odbc_connection_string(s, database))
    return create_engine(url, fast_executemany=True, pool_pre_ping=True)


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    return make_engine()
