"""Create the MailGate database and seed synthetic automotive reference + sales data.

Deterministic (fixed seed). Uses Windows authentication by default.

Usage:
    python scripts/seed_automotive.py --server "localhost\\SQLEXPRESS"
    python scripts/seed_automotive.py --server localhost --sales 12000
"""
from __future__ import annotations

import argparse
import os
import random
import re
import string
import sys
from datetime import date, timedelta
from pathlib import Path

import pyodbc
from faker import Faker

ROOT = Path(__file__).resolve().parents[1]
SEED = 20261224
REGIONS = ["North", "South", "East", "West", "Central"]
MODELS = {  # fictional model line-up: (segment, fuel options, base MSRP)
    "Aster": ("Hatchback", ["Petrol", "Hybrid"], 18000), "Borealis": ("Sedan", ["Petrol", "Diesel", "Hybrid"], 26000),
    "Cobalt": ("SUV", ["Petrol", "Diesel", "Hybrid"], 34000), "Dune": ("Pickup", ["Diesel", "Petrol"], 38000),
    "Ember": ("SUV", ["Electric"], 45000), "Fjord": ("Van", ["Diesel", "Electric"], 36000),
    "Glacier": ("Sedan", ["Electric"], 41000), "Harbor": ("Hatchback", ["Electric"], 29000),
}


def connect(server: str, database: str = "master") -> pyodbc.Connection:
    drivers = [d for d in pyodbc.drivers() if "ODBC Driver" in d and "SQL Server" in d]
    if not drivers:
        sys.exit("No 'ODBC Driver xx for SQL Server' found. Install ODBC Driver 18 for SQL Server.")
    conn_str = (f"DRIVER={{{sorted(drivers)[-1]}}};SERVER={server};DATABASE={database};"
                "Trusted_Connection=yes;TrustServerCertificate=yes")
    return pyodbc.connect(conn_str, autocommit=True)


def run_schema(server: str) -> None:
    sql = (ROOT / "sql" / "001_automotive_schema.sql").read_text(encoding="utf-8")
    conn = connect(server)
    cur = conn.cursor()
    for batch in re.split(r"^\s*GO\s*$", sql, flags=re.MULTILINE | re.IGNORECASE):
        if batch.strip():
            cur.execute(batch)
    conn.close()


def vin(rng: random.Random) -> str:
    alphabet = "".join(c for c in string.ascii_uppercase + string.digits if c not in "IOQ")
    return "".join(rng.choice(alphabet) for _ in range(17))


def generate(n_sales: int) -> dict[str, list[tuple]]:
    rng = random.Random(SEED)
    fake = Faker("en_US")
    fake.seed_instance(SEED)

    regions = [(i + 1, name, "Demo Country") for i, name in enumerate(REGIONS)]
    dealerships = []
    for i in range(25):
        rid = (i % len(REGIONS)) + 1
        city = fake.unique.city()
        dealerships.append((i + 1, f"{city} Motors", city, rid, fake.date_between(date(2005, 1, 1), date(2020, 12, 31))))
    customers = []
    for i in range(2000):
        ctype = rng.choices(["Retail", "Fleet", "Corporate"], weights=[80, 12, 8])[0]
        name = fake.company() if ctype != "Retail" else fake.name()
        customers.append((i + 1, name[:100], ctype, fake.city(), fake.email()))
    vehicles, vins = [], set()
    for i in range(400):
        model = rng.choice(list(MODELS))
        segment, fuels, base = MODELS[model]
        v = vin(rng)
        while v in vins:
            v = vin(rng)
        vins.add(v)
        year = rng.choice([2023, 2024, 2025])
        vehicles.append((i + 1, v, model, segment, rng.choice(fuels), year, round(base * rng.uniform(0.95, 1.25), 2)))

    start, days = date(2023, 1, 1), (date(2025, 12, 31) - date(2023, 1, 1)).days
    region_weight = {1: 1.2, 2: 0.9, 3: 1.0, 4: 1.1, 5: 0.8}
    sales = []
    for i in range(n_sales):
        d = start + timedelta(days=rng.randint(0, days))
        dealer = rng.choices(dealerships, weights=[region_weight[x[3]] for x in dealerships])[0]
        veh = rng.choice(vehicles)
        msrp = veh[6] * (1 + 0.03 * (d.year - 2023))
        discount = round(msrp * rng.choice([0, 0, 0.02, 0.05, 0.08]), 2)
        sales.append((i + 1, d, dealer[0], rng.randint(1, len(customers)), veh[0],
                      round(msrp - discount, 2), discount, rng.choices(["Cash", "Loan", "Lease"], [25, 55, 20])[0]))

    targets, tid = [], 1
    for y in (2023, 2024, 2025):
        for m in range(1, 13):
            for rid, *_ in regions:
                units = int(n_sales / 36 / len(REGIONS) * region_weight[rid] * rng.uniform(0.9, 1.15))
                targets.append((tid, rid, date(y, m, 1), units, round(units * 33000 * (1 + 0.03 * (y - 2023)), 2)))
                tid += 1
    return {"Region": regions, "Dealership": dealerships, "Customer": customers,
            "Vehicle": vehicles, "Sale": sales, "RegionalTarget": targets}


COLUMNS = {
    "Region": "RegionID, RegionName, Country",
    "Dealership": "DealershipID, DealershipName, City, RegionID, OpenedDate",
    "Customer": "CustomerID, FullName, CustomerType, City, Email",
    "Vehicle": "VehicleID, VIN, Model, Segment, FuelType, ModelYear, MSRP",
    "Sale": "SaleID, SaleDate, DealershipID, CustomerID, VehicleID, SalePrice, DiscountAmount, PaymentType",
    "RegionalTarget": "TargetID, RegionID, TargetMonth, TargetUnits, TargetRevenue",
}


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
    ap.add_argument("--database", default="MailGate")
    ap.add_argument("--sales", type=int, default=12000)
    args = ap.parse_args()
    print(f"Creating schema on {args.server} ...")
    run_schema(args.server)
    print("Seeding ...")
    load(args.server, args.database, generate(args.sales))
    print("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
