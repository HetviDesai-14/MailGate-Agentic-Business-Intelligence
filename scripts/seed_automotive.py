"""Create the MailGate database and seed synthetic automotive reference + sales data.

Deterministic (fixed seed, see mailgate/synthetic/reference.py). Uses Windows authentication.

Usage:
    python scripts/seed_automotive.py --server "localhost\\SQLEXPRESS"
    python scripts/seed_automotive.py --server localhost --sales 12000
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

import pyodbc

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mailgate.synthetic.reference import COLUMNS, generate  # noqa: E402


def connect(server: str, database: str = "master") -> pyodbc.Connection:
    drivers = [d for d in pyodbc.drivers() if "ODBC Driver" in d and "SQL Server" in d]
    if not drivers:
        sys.exit("No 'ODBC Driver xx for SQL Server' found. Install ODBC Driver 18 for SQL Server.")
    conn_str = (f"DRIVER={{{sorted(drivers)[-1]}}};SERVER={server};DATABASE={database};"
                "Trusted_Connection=yes;TrustServerCertificate=yes")
    return pyodbc.connect(conn_str, autocommit=True)


def run_schema(server: str, database: str = "MailGate") -> None:
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,99}", database):
        sys.exit(f"invalid database name {database!r}: letters, digits and _ only")
    sql = (ROOT / "sql" / "001_automotive_schema.sql").read_text(encoding="utf-8")
    sql = (sql.replace("DB_ID(N'MailGate')", f"DB_ID(N'{database}')")
              .replace("CREATE DATABASE MailGate;", f"CREATE DATABASE [{database}];")
              .replace("USE MailGate;", f"USE [{database}];"))
    conn = connect(server)
    cur = conn.cursor()
    for batch in re.split(r"^\s*GO\s*$", sql, flags=re.MULTILINE | re.IGNORECASE):
        if batch.strip():
            cur.execute(batch)
    conn.close()


def load(server: str, database: str, data: dict[str, list[tuple]]) -> None:
    conn = connect(server, database)
    conn.autocommit = False
    cur = conn.cursor()
    cur.fast_executemany = True
    for table, rows in data.items():  # dict order == FK order
        cols = COLUMNS[table]
        marks = ", ".join("?" * len(cols.split(",")))
        cur.executemany(f"INSERT INTO dbo.{table} ({cols}) VALUES ({marks})", rows)
        print(f"  {table:<15} {len(rows):>6} rows")
    conn.commit()
    conn.close()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--server", default=os.environ.get("MAILGATE_SQL_SERVER", "localhost"))
    ap.add_argument("--database", default=os.environ.get("MAILGATE_SQL_DATABASE", "MailGate"))
    ap.add_argument("--sales", type=int, default=12000)
    args = ap.parse_args()
    print(f"Creating schema in {args.database} on {args.server} (drops and recreates the dbo tables) ...")
    run_schema(args.server, args.database)
    print("Seeding ...")
    load(args.server, args.database, generate(args.sales))
    print("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
