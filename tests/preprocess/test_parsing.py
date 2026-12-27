"""Day 6: strict parsers never guess, and table normalisation records what it changed."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from mailgate.extract.models import ExtractedTable
from mailgate.preprocess.normalize import clean_table
from mailgate.preprocess.parsing import parse_date, parse_decimal, parse_int


@pytest.mark.parametrize("raw,expected", [
    ("2026-03-22", date(2026, 3, 22)), ("2026/03/22", date(2026, 3, 22)), ("22.03.2026", date(2026, 3, 22)),
    ("22 Mar 2026", date(2026, 3, 22)), ("Mar 22, 2026", date(2026, 3, 22)), ("22-Mar-26", date(2026, 3, 22)),
    ("22/03/2026", date(2026, 3, 22)),  # day > 12: unique reading
    ("2026-03-22T10:15:00", date(2026, 3, 22)),
])
def test_dates_with_one_reading(raw, expected):
    p = parse_date(raw)
    assert p.ok and p.value == expected


def test_ambiguous_slash_date_is_not_guessed():
    p = parse_date("03/02/2026")
    assert p.status == "ambiguous" and p.value is None and "2026-02-03" in p.detail and "2026-03-02" in p.detail


def test_ambiguous_date_resolves_only_with_explicit_convention():
    assert parse_date("03/02/2026", day_first=True).value == date(2026, 2, 3)
    assert parse_date("03/02/2026", day_first=False).value == date(2026, 3, 2)


@pytest.mark.parametrize("raw,status", [("31/02/2026", "invalid"), ("TBD", "invalid"), ("next week", "invalid"),
                                        ("100023", "invalid"),  # an invoice number, not 1000-02-03
                                        ("", "empty"), ("  ", "empty"), ("-", "empty")])
def test_bad_or_missing_dates(raw, status):
    assert parse_date(raw).status == status


@pytest.mark.parametrize("raw,expected", [("52444.60", "52444.60"), ("$52,444.60", "52444.60"),
                                          ("USD 52444.60", "52444.60"), ("52,444.60", "52444.60"),
                                          ("(250.00)", "-250.00"), ("-500.00", "-500.00"), ("0", "0")])
def test_money(raw, expected):
    p = parse_decimal(raw)
    assert p.ok and p.value == Decimal(expected)


@pytest.mark.parametrize("raw,status", [("n/a", "invalid"), ("see notes", "invalid"), ("1.234,56", "ambiguous"),
                                        ("12,34", "invalid"), ("", "empty")])
def test_money_never_guessed(raw, status):
    assert parse_decimal(raw).status == status


def test_ints():
    assert parse_int("1429").value == 1429
    assert parse_int("1429.0").value == 1429
    assert parse_int("1,429").value == 1429
    assert parse_int("12a").status == "invalid"


def test_clean_table_records_transforms_and_keeps_lineage():
    t = ExtractedTable("attachment", "csv", [" Sale ID ", "Name", "Name", ""],
                       [["1", "  Ann\u200b ", "x", ""], ["", "", "", ""], ["2", "Bob", "y", ""]])
    c = clean_table(t)
    assert c.headers == ["Sale ID", "Name", "Name_2"]
    assert c.rows == [["1", "Ann", "x"], ["2", "Bob", "y"]]
    assert c.source_row_numbers == [0, 2]
    joined = " ".join(c.transforms)
    assert "duplicate header" in joined and "empty rows" in joined and "invisible" in joined
