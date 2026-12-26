"""Deterministic synthetic automotive reference and sales data (fixed seed).

This is the single source of truth for what is seeded into SQL Server
(scripts/seed_automotive.py) and for the entities the synthetic emails refer to
(mailgate.synthetic.emails). Changing anything here changes the seeded database.
"""
from __future__ import annotations

import random
import string
from datetime import date, timedelta

from faker import Faker

SEED = 20261224
REGIONS = ["North", "South", "East", "West", "Central"]
MODELS = {  # fictional model line-up: (segment, fuel options, base MSRP)
    "Aster": ("Hatchback", ["Petrol", "Hybrid"], 18000), "Borealis": ("Sedan", ["Petrol", "Diesel", "Hybrid"], 26000),
    "Cobalt": ("SUV", ["Petrol", "Diesel", "Hybrid"], 34000), "Dune": ("Pickup", ["Diesel", "Petrol"], 38000),
    "Ember": ("SUV", ["Electric"], 45000), "Fjord": ("Van", ["Diesel", "Electric"], 36000),
    "Glacier": ("Sedan", ["Electric"], 41000), "Harbor": ("Hatchback", ["Electric"], 29000),
}
PAYMENT_TYPES = ["Cash", "Loan", "Lease"]
CUSTOMER_TYPES = ["Retail", "Fleet", "Corporate"]

# Column order per table, matching sql/001_automotive_schema.sql (lineage columns excluded).
COLUMNS = {
    "Region": "RegionID, RegionName, Country",
    "Dealership": "DealershipID, DealershipName, City, RegionID, OpenedDate",
    "Customer": "CustomerID, FullName, CustomerType, City, Email",
    "Vehicle": "VehicleID, VIN, Model, Segment, FuelType, ModelYear, MSRP",
    "Sale": "SaleID, SaleDate, DealershipID, CustomerID, VehicleID, SalePrice, DiscountAmount, PaymentType",
    "RegionalTarget": "TargetID, RegionID, TargetMonth, TargetUnits, TargetRevenue",
}


def vin(rng: random.Random) -> str:
    alphabet = "".join(c for c in string.ascii_uppercase + string.digits if c not in "IOQ")
    return "".join(rng.choice(alphabet) for _ in range(17))


def generate(n_sales: int = 12000) -> dict[str, list[tuple]]:
    """Return {table: rows} in FK order. Deterministic for a given n_sales."""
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
