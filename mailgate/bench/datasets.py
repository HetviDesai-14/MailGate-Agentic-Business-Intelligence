"""Datasets for the report benchmark: the automotive tables, the same without targets, and a small
retail schema (to check the report agent is not tied to one schema; one candidate rule was added after it
showed a gap, so it is not fully held out).

All are synthetic and deterministic (fixed seeds).
"""
from __future__ import annotations

import random
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from mailgate.schema import snapshot
from mailgate.schema.reflect import ForeignKey, TargetColumn, TargetTable
from mailgate.validate.reference import MemoryReference

SNAPSHOT = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "dbo_schema.json"


def automotive() -> tuple[dict[str, TargetTable], MemoryReference]:
    return snapshot.load(SNAPSHOT), MemoryReference.from_synthetic()


def automotive_without_targets() -> tuple[dict[str, TargetTable], MemoryReference]:
    targets, ref = automotive()
    targets.pop("RegionalTarget")
    return targets, MemoryReference({t: rows for t, rows in ref.tables.items() if t != "RegionalTarget"})


def _col(name: str, kind: str, sql: str, *, pk: bool = False, nullable: bool = False, scale: int | None = None,
         length: int | None = None) -> TargetColumn:
    return TargetColumn(name, sql, kind, nullable, is_pk=pk, scale=scale, max_length=length,
                        precision=12 if scale is not None else None)


def retail(seed: int = 11) -> tuple[dict[str, TargetTable], MemoryReference]:
    """Stores, products and orders: one fact, two dimensions, no targets."""
    rnd = random.Random(seed)
    store = TargetTable("dbo", "Store", [
        _col("StoreID", "int", "INT", pk=True), _col("StoreName", "text", "NVARCHAR(100)", length=100),
        _col("City", "text", "NVARCHAR(60)", length=60),
    ], ("StoreID",), [], [], [])
    product = TargetTable("dbo", "Product", [
        _col("ProductID", "int", "INT", pk=True), _col("ProductName", "text", "NVARCHAR(100)", length=100),
        _col("Category", "text", "NVARCHAR(40)", length=40), _col("ListPrice", "decimal", "DECIMAL(12,2)", scale=2),
    ], ("ProductID",), [], [], [])
    orders = TargetTable("dbo", "Orders", [
        _col("OrderID", "int", "INT", pk=True), _col("OrderDate", "date", "DATE"),
        _col("StoreID", "int", "INT"), _col("ProductID", "int", "INT"),
        _col("Quantity", "int", "INT"), _col("Amount", "decimal", "DECIMAL(12,2)", scale=2),
    ], ("OrderID",), [], [ForeignKey("FK_Orders_Store", ("StoreID",), "dbo", "Store", ("StoreID",)),
                          ForeignKey("FK_Orders_Product", ("ProductID",), "dbo", "Product", ("ProductID",))], [])
    cities = ["Lakeside", "Hillview", "Riverton", "Oakdale"]
    stores = [{"StoreID": i, "StoreName": f"{c} {kind}", "City": c}
              for i, (c, kind) in enumerate(((c, k) for c in cities for k in ("Market", "Express")), start=1)]
    cats = ["Tools", "Garden", "Kitchen", "Lighting", "Paint"]
    products = [{"ProductID": i, "ProductName": f"{rnd.choice(['Pro', 'Eco', 'Max', 'Mini'])} {c} item {i}",
                 "Category": c, "ListPrice": Decimal(rnd.randint(500, 20000)) / 100}
                for i, c in enumerate((rnd.choice(cats) for _ in range(60)), start=1)]
    start = date(2024, 1, 1)
    rows = []
    for i in range(1, 3001):
        p = rnd.choice(products)
        q = rnd.randint(1, 5)
        rows.append({"OrderID": i, "OrderDate": start + timedelta(days=rnd.randint(0, 729)),
                     "StoreID": rnd.choice(stores)["StoreID"], "ProductID": p["ProductID"], "Quantity": q,
                     "Amount": (p["ListPrice"] * q).quantize(Decimal("0.01"))})
    return ({"Store": store, "Product": product, "Orders": orders},
            MemoryReference({"Store": stores, "Product": products, "Orders": rows}))


DATASETS = {"automotive": automotive, "automotive_no_targets": automotive_without_targets, "retail": retail}
