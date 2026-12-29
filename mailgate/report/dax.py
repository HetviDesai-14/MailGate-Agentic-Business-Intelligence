"""The measure template catalog: each template has a DAX rendering and a Python evaluation.

The local model never writes DAX. It (or the rules) picks a template and its arguments; this module
renders the DAX for Power BI and computes the same number in Python for the Streamlit fallback and
for tests, so both outputs come from one definition.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import date
from decimal import Decimal

from .spec import MeasureSpec, ReportSpec

DATE_TABLE = "Date"
FORMAT_STRINGS = {"currency": r"\$#,0", "integer": "#,0", "percent": "0.0%", "decimal": "#,0.00"}


def col_ref(table: str, column: str) -> str:
    return f"'{table}'[{column}]"


def render(m: MeasureSpec, spec: ReportSpec) -> str:
    """DAX expression of a measure. Arguments are other measures of the same spec, by id."""
    def ref(mid: str) -> str:
        other = spec.measure(mid)
        if other is None:
            raise KeyError(f"{m.id}: unknown measure {mid!r}")
        return f"[{other.name}]"

    t = m.template
    if t == "sum":
        return f"SUM({col_ref(m.table, m.column)})"
    if t == "average":
        return f"AVERAGE({col_ref(m.table, m.column)})"
    if t == "distinct_count":
        return f"DISTINCTCOUNT({col_ref(m.table, m.column)})"
    if t == "count":
        return f"COUNTROWS('{m.table}')"
    if t in ("ratio", "attainment"):
        return f"DIVIDE({ref(m.args[0])}, {ref(m.args[1])})"
    if t == "previous_year":
        return f"CALCULATE({ref(m.args[0])}, SAMEPERIODLASTYEAR({col_ref(DATE_TABLE, 'Date')}))"
    if t == "yoy_pct":
        return f"DIVIDE({ref(m.args[0])} - {ref(m.args[1])}, {ref(m.args[1])})"
    raise ValueError(f"unknown template {t!r}")


# ------------------------------------------------------------------ Python evaluation

Rows = dict[str, list[dict]]  # table -> rows (already filtered)


def _num(v: object) -> Decimal | None:
    if v is None or v == "":
        return None
    return v if isinstance(v, Decimal) else Decimal(str(v))


def _year(v: object) -> int | None:
    if isinstance(v, date):
        return v.year
    if isinstance(v, str) and len(v) >= 4 and v[:4].isdigit():
        return int(v[:4])
    return None


class Evaluator:
    """Computes measures over plain rows, the way the DAX would over the same filter context.

    Time intelligence in Python uses an explicit year: `year=None` means all rows; previous_year and
    yoy_pct need a year (the dashboard uses the latest full year present in the data).
    """

    def __init__(self, spec: ReportSpec, date_columns: dict[str, str]) -> None:
        self.spec = spec
        self.date_columns = date_columns  # fact table -> its date column (for year filters)

    def _rows(self, rows: Rows, table: str, year: int | None) -> list[dict]:
        data = rows.get(table, [])
        dc = self.date_columns.get(table)
        if year is None or dc is None:
            return data
        return [r for r in data if _year(r.get(dc)) == year]

    def value(self, mid: str, rows: Rows, year: int | None = None) -> Decimal | None:
        m = self.spec.measure(mid)
        if m is None:
            raise KeyError(mid)
        t = m.template
        if t in ("sum", "average", "distinct_count", "count"):
            data = self._rows(rows, m.table, year)
            if t == "count":
                return Decimal(len(data))
            vals = [r.get(m.column) for r in data if r.get(m.column) not in (None, "")]
            if t == "distinct_count":
                return Decimal(len({str(v) for v in vals}))
            nums = [n for n in (_num(v) for v in vals) if n is not None]
            if t == "sum":
                return sum(nums, Decimal(0)) if data else None
            return (sum(nums, Decimal(0)) / len(nums)) if nums else None
        if t in ("ratio", "attainment"):
            return _divide(self.value(m.args[0], rows, year), self.value(m.args[1], rows, year))
        if t == "previous_year":
            return None if year is None else self.value(m.args[0], rows, year - 1)
        if t == "yoy_pct":
            cur, prev = self.value(m.args[0], rows, year), self.value(m.args[1], rows, year)
            return None if cur is None or prev is None else _divide(cur - prev, prev)
        raise ValueError(t)

    def by_category(self, mid: str, rows: Rows, keyfn: Callable[[str, dict], object | None],
                    categories: Iterable[object], year: int | None = None) -> dict[object, Decimal | None]:
        """The measure per category. keyfn(table, row) returns the row's category (or None)."""
        out = {}
        for cat in categories:
            filtered = {t: [r for r in rs if keyfn(t, r) == cat] for t, rs in rows.items()}
            out[cat] = self.value(mid, filtered, year)
        return out


def _divide(a: Decimal | None, b: Decimal | None) -> Decimal | None:
    """DAX DIVIDE: blank when either side is blank or the denominator is zero."""
    if a is None or b is None or b == 0:
        return None
    return a / b
