"""Strict value parsers. They never guess: anything uncertain is reported, not silently fixed.

Each parser returns a Parsed(value, status, detail):
  ok         value is certain (possibly after a pure reformat, e.g. "$1,200.00" -> 1200.00)
  empty      no value present
  ambiguous  more than one valid reading (e.g. 03/02/2026) -> a human must decide
  invalid    no valid reading
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

Status = Literal["ok", "empty", "ambiguous", "invalid"]


@dataclass(frozen=True)
class Parsed:
    value: Any
    status: Status
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "ok"


EMPTY_TOKENS = {"", "-", "--", "null", "none", "nil"}  # "n/a"/"TBD" are invalid, not empty: someone wrote them

# Unambiguous formats (each has exactly one reading).
_DATE_FORMATS = ["%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%d.%m.%Y", "%d %b %Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y",
                 "%d-%b-%Y", "%d-%b-%y", "%b %d %Y", "%d %b, %Y", "%Y%m%d"]
_SLASH = re.compile(r"^(\d{1,2})[/-](\d{1,2})[/-](\d{4})$")
_ISO_DATETIME = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?$")


def _is_empty(s: str | None) -> bool:
    return s is None or s.strip().lower() in EMPTY_TOKENS


def parse_date(s: str | None, *, day_first: bool | None = None) -> Parsed:
    """Parse a calendar date. Slash dates like 03/02/2026 are ambiguous unless day_first is known
    (e.g. confirmed per sender). Day > 12 makes the reading unique."""
    if _is_empty(s):
        return Parsed(None, "empty")
    t = " ".join(s.strip().split())
    if _ISO_DATETIME.match(t):
        try:
            return Parsed(datetime.fromisoformat(t.replace("Z", "+00:00")).date(), "ok", "iso-datetime")
        except ValueError:
            return Parsed(None, "invalid", "bad ISO datetime")
    m = _SLASH.match(t)
    if m:
        a, b, y = int(m[1]), int(m[2]), int(m[3])
        readings = {}
        for name, (d, mo) in (("day-first", (a, b)), ("month-first", (b, a))):
            try:
                readings[name] = date(y, mo, d)
            except ValueError:
                pass
        if day_first is not None:
            key = "day-first" if day_first else "month-first"
            return Parsed(readings[key], "ok", key) if key in readings else Parsed(None, "invalid", "impossible date")
        distinct = set(readings.values())
        if not distinct:
            return Parsed(None, "invalid", "impossible date")
        if len(distinct) == 1:
            return Parsed(distinct.pop(), "ok", "slash, unique reading")
        return Parsed(None, "ambiguous", " or ".join(f"{v.isoformat()} ({k})" for k, v in readings.items()))
    for fmt in _DATE_FORMATS:
        # strptime accepts short numbers for %Y%m%d (e.g. "100023" -> 1000-02-03): require 8 digits.
        if fmt == "%Y%m%d" and not re.fullmatch(r"\d{8}", t):
            continue
        try:
            return Parsed(datetime.strptime(t, fmt).date(), "ok", fmt)
        except ValueError:
            continue
    return Parsed(None, "invalid", "unrecognised date")


_CURRENCY = re.compile(r"^(?:USD|US\$|\$)\s*|\s*(?:USD|\$)$", re.IGNORECASE)


def parse_decimal(s: str | None) -> Parsed:
    """Parse a money/decimal value with optional $ / USD, thousands commas, (negatives).

    Comma-decimal formats like "1.234,56" are reported ambiguous rather than guessed."""
    if _is_empty(s):
        return Parsed(None, "empty")
    t = s.strip()
    negative = t.startswith("(") and t.endswith(")")
    if negative:
        t = t[1:-1].strip()
    t = _CURRENCY.sub("", t).strip()
    if t.startswith("-"):
        negative, t = not negative, t[1:].strip()
    if re.fullmatch(r"\d{1,3}(\.\d{3})+,\d+", t):
        return Parsed(None, "ambiguous", "comma decimal separator")
    if re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d+)?", t):
        t = t.replace(",", "")
    if not re.fullmatch(r"\d+(\.\d+)?", t):
        return Parsed(None, "invalid", "not a number")
    try:
        v = Decimal(t)
    except InvalidOperation:
        return Parsed(None, "invalid", "not a number")
    return Parsed(-v if negative else v, "ok")


def parse_int(s: str | None) -> Parsed:
    if _is_empty(s):
        return Parsed(None, "empty")
    t = s.strip().replace(",", "") if re.fullmatch(r"\s*\d{1,3}(,\d{3})+\s*", s) else s.strip()
    if re.fullmatch(r"[+-]?\d+", t):
        return Parsed(int(t), "ok")
    if re.fullmatch(r"#\s?\d+", t):  # "#555": a number sign is notation, not part of the value
        return Parsed(int(t[1:]), "ok", "number sign")
    if re.fullmatch(r"[+-]?\d+\.0+", t):  # e.g. Excel float 1429.0
        return Parsed(int(float(t)), "ok", "integral float")
    return Parsed(None, "invalid", "not an integer")


def parse_text(s: str | None) -> Parsed:
    if _is_empty(s):
        return Parsed(None, "empty")
    return Parsed(" ".join(s.split()), "ok")


def parse_bool(s: str | None) -> Parsed:
    if _is_empty(s):
        return Parsed(None, "empty")
    t = s.strip().lower()
    if t in {"true", "yes", "y", "1"}:
        return Parsed(True, "ok")
    if t in {"false", "no", "n", "0"}:
        return Parsed(False, "ok")
    return Parsed(None, "invalid", "not a boolean")
