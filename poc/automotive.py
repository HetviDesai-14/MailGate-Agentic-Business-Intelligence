"""Hand-written PoC spec for the synthetic automotive schema (sql/001_automotive_schema.sql).

Step A: one table, one measure, one page (card + column chart).
Step B: full star schema, Date table, time-intelligence + attainment measures, 3 pages, theme.

In the integrated agent these objects come from the profiler + designer; here they are fixed
so the PoC isolates one question: do generated PBIP files open and render in Desktop?
"""
from __future__ import annotations

import json
from pathlib import Path

from mailgate.powerbi.model import (
    Column as C,
    FieldRef,
    Measure as M,
    Page,
    Relationship as R,
    Report,
    SemanticModel,
    Sort,
    Table,
    Visual,
)

CURRENCY = r"\$#,0"
PERCENT = "0.0%"
INTEGER = "#,0"
THEME = json.loads((Path(__file__).resolve().parents[1] / "config" / "theme.json").read_text(encoding="utf-8"))


def col(t: str, n: str) -> FieldRef:
    return FieldRef(t, n, "column")


def meas(t: str, n: str) -> FieldRef:
    return FieldRef(t, n, "measure")


def key(name: str) -> C:
    return C(name, "int64", source_column=name, hidden=True, format_string="0")


# ----------------------------------------------------------------- Step A


def step_a(server: str, database: str) -> tuple[SemanticModel, Report]:
    sale = Table("Sale", [
        key("SaleID"),
        C("SaleDate", "dateTime", source_column="SaleDate", format_string="Short Date"),
        C("PaymentType", "string", source_column="PaymentType"),
        C("SalePrice", "double", source_column="SalePrice", format_string=CURRENCY, summarize_by="sum"),
        C("DiscountAmount", "double", source_column="DiscountAmount", format_string=CURRENCY, summarize_by="sum"),
    ], measures=[M("Total Revenue", "SUM('Sale'[SalePrice])", CURRENCY)])
    model = SemanticModel("MailGate_POC_A", [sale], server=server, database=database)
    report = Report("MailGate_POC_A", [Page("Overview", [
        Visual("card", {"Values": [meas("Sale", "Total Revenue")]}, title="Total Revenue",
               x=20, y=20, width=300, height=150),
        Visual("clusteredColumnChart",
               {"Category": [col("Sale", "PaymentType")], "Y": [meas("Sale", "Total Revenue")]},
               title="Revenue by Payment Type", x=340, y=20, width=600, height=400,
               sort=Sort(meas("Sale", "Total Revenue"))),
    ])])
    return model, report


# ----------------------------------------------------------------- Step B


def _tables() -> list[Table]:
    region = Table("Region", [
        key("RegionID"),
        C("RegionName", "string", source_column="RegionName"),
        C("Country", "string", source_column="Country"),
    ])
    dealership = Table("Dealership", [
        key("DealershipID"),
        C("DealershipName", "string", source_column="DealershipName"),
        C("City", "string", source_column="City"),
        key("RegionID"),
        C("OpenedDate", "dateTime", source_column="OpenedDate", format_string="Short Date"),
    ])
    customer = Table("Customer", [
        key("CustomerID"),
        C("FullName", "string", source_column="FullName"),
        C("CustomerType", "string", source_column="CustomerType"),
        C("City", "string", source_column="City"),
    ])
    vehicle = Table("Vehicle", [
        key("VehicleID"),
        C("VIN", "string", source_column="VIN"),
        C("Model", "string", source_column="Model"),
        C("Segment", "string", source_column="Segment"),
        C("FuelType", "string", source_column="FuelType"),
        C("ModelYear", "int64", source_column="ModelYear", format_string="0"),
        C("MSRP", "double", source_column="MSRP", format_string=CURRENCY, summarize_by="average"),
    ])
    sale = Table("Sale", [
        key("SaleID"),
        C("SaleDate", "dateTime", source_column="SaleDate", format_string="Short Date"),
        key("DealershipID"), key("CustomerID"), key("VehicleID"),
        C("SalePrice", "double", source_column="SalePrice", format_string=CURRENCY, summarize_by="sum"),
        C("DiscountAmount", "double", source_column="DiscountAmount", format_string=CURRENCY, summarize_by="sum"),
        C("PaymentType", "string", source_column="PaymentType"),
    ], measures=[
        M("Total Revenue", "SUM('Sale'[SalePrice])", CURRENCY, "KPIs"),
        M("Units Sold", "COUNTROWS('Sale')", INTEGER, "KPIs"),
        M("Avg Sale Price", "AVERAGE('Sale'[SalePrice])", CURRENCY, "KPIs"),
        M("Avg Discount %",
          "DIVIDE(SUM('Sale'[DiscountAmount]), SUM('Sale'[SalePrice]) + SUM('Sale'[DiscountAmount]))",
          PERCENT, "KPIs"),
        M("Revenue PY", "CALCULATE([Total Revenue], SAMEPERIODLASTYEAR('Date'[Date]))", CURRENCY, "Time"),
        M("Revenue YoY %", "DIVIDE([Total Revenue] - [Revenue PY], [Revenue PY])", PERCENT, "Time"),
    ])
    target = Table("RegionalTarget", [
        key("TargetID"), key("RegionID"),
        C("TargetMonth", "dateTime", source_column="TargetMonth", format_string="Short Date"),
        C("TargetUnits", "int64", source_column="TargetUnits", format_string=INTEGER, summarize_by="sum"),
        C("TargetRevenue", "double", source_column="TargetRevenue", format_string=CURRENCY, summarize_by="sum"),
    ], measures=[
        M("Target Revenue", "SUM('RegionalTarget'[TargetRevenue])", CURRENCY, "Targets"),
        M("Target Units", "SUM('RegionalTarget'[TargetUnits])", INTEGER, "Targets"),
        M("Attainment %", "DIVIDE([Total Revenue], [Target Revenue])", PERCENT, "Targets"),
    ])
    date = Table("Date", [
        C("Date", "dateTime", source_column="Date", is_key=True, format_string="Short Date"),
        C("Year", "int64", expression="YEAR('Date'[Date])", format_string="0"),
        C("Month Number", "int64", expression="MONTH('Date'[Date])", format_string="0", hidden=True),
        C("Month", "string", expression="FORMAT('Date'[Date], \"MMM\")", sort_by_column="Month Number"),
        C("Year-Month", "string", expression="FORMAT('Date'[Date], \"yyyy-MM\")"),
    ], calculated_expression="CALENDAR(DATE(2023, 1, 1), DATE(2025, 12, 31))", data_category="Time")
    return [region, dealership, customer, vehicle, sale, target, date]


RELATIONSHIPS = [
    R("Sale", "DealershipID", "Dealership", "DealershipID"),
    R("Sale", "CustomerID", "Customer", "CustomerID"),
    R("Sale", "VehicleID", "Vehicle", "VehicleID"),
    R("Sale", "SaleDate", "Date", "Date"),
    R("Dealership", "RegionID", "Region", "RegionID"),
    R("RegionalTarget", "RegionID", "Region", "RegionID"),
    R("RegionalTarget", "TargetMonth", "Date", "Date"),
]


def step_b(server: str, database: str) -> tuple[SemanticModel, Report]:
    model = SemanticModel("MailGate_POC_B", _tables(), RELATIONSHIPS, server=server, database=database)
    slicer = lambda: Visual("slicer", {"Values": [col("Region", "RegionName")]}, title="Region",  # noqa: E731
                            x=10, y=10, width=190, height=700)
    kpis = ["Total Revenue", "Units Sold", "Avg Discount %", "Revenue YoY %", "Attainment %"]
    kpi_tables = {"Attainment %": "RegionalTarget"}
    card_w = (1270 - 210 - 4 * 10) / 5
    overview = [slicer()] + [
        Visual("card", {"Values": [meas(kpi_tables.get(k, "Sale"), k)]}, title=k,
               x=210 + i * (card_w + 10), y=10, width=card_w, height=120)
        for i, k in enumerate(kpis)
    ] + [
        Visual("lineChart", {"Category": [col("Date", "Year-Month")], "Y": [meas("Sale", "Total Revenue")]},
               title="Revenue Trend", x=210, y=140, width=525, height=285),
        Visual("clusteredColumnChart", {"Category": [col("Vehicle", "Segment")], "Y": [meas("Sale", "Units Sold")]},
               title="Units by Segment", x=745, y=140, width=525, height=285, sort=Sort(meas("Sale", "Units Sold"))),
        Visual("clusteredBarChart",
               {"Category": [col("Dealership", "DealershipName")], "Y": [meas("Sale", "Total Revenue")]},
               title="Top Dealerships by Revenue", x=210, y=435, width=525, height=275,
               sort=Sort(meas("Sale", "Total Revenue"))),
        Visual("donutChart", {"Category": [col("Vehicle", "FuelType")], "Y": [meas("Sale", "Units Sold")]},
               title="Units by Fuel Type", x=745, y=435, width=525, height=275),
    ]
    regional = [slicer(),
        Visual("clusteredColumnChart",
               {"Category": [col("Region", "RegionName")],
                "Y": [meas("Sale", "Total Revenue"), meas("RegionalTarget", "Target Revenue")]},
               title="Revenue vs Target by Region", x=210, y=10, width=1060, height=340),
        Visual("tableEx", {"Values": [col("Region", "RegionName"), meas("Sale", "Total Revenue"),
                                      meas("RegionalTarget", "Target Revenue"), meas("RegionalTarget", "Attainment %")]},
               title="Regional Attainment", x=210, y=360, width=525, height=350,
               sort=Sort(meas("RegionalTarget", "Attainment %"))),
        Visual("lineChart", {"Category": [col("Date", "Year-Month")], "Y": [meas("RegionalTarget", "Attainment %")]},
               title="Attainment Trend", x=745, y=360, width=525, height=350),
    ]
    customers = [slicer(),
        Visual("clusteredBarChart", {"Category": [col("Customer", "CustomerType")], "Y": [meas("Sale", "Units Sold")]},
               title="Units by Customer Type", x=210, y=10, width=525, height=340, sort=Sort(meas("Sale", "Units Sold"))),
        Visual("clusteredColumnChart", {"Category": [col("Sale", "PaymentType")], "Y": [meas("Sale", "Avg Sale Price")]},
               title="Avg Sale Price by Payment Type", x=745, y=10, width=525, height=340),
        Visual("tableEx", {"Values": [col("Vehicle", "Model"), meas("Sale", "Units Sold"), meas("Sale", "Total Revenue"),
                                      meas("Sale", "Avg Discount %")]},
               title="Model Performance", x=210, y=360, width=1060, height=350, sort=Sort(meas("Sale", "Total Revenue"))),
    ]
    report = Report("MailGate_POC_B", [
        Page("Executive Overview", overview),
        Page("Regional vs Target", regional),
        Page("Customers & Vehicles", customers),
    ], theme=THEME)
    return model, report
