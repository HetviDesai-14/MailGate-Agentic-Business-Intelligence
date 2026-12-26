"""Days 5-6: extraction finds exactly the labelled table in every structured data message."""
from __future__ import annotations

import pytest

from mailgate.extract.body import extract_body
from mailgate.extract.router import extract_message
from mailgate.extract.tabular import detect_header_row, extract_csv, extract_json, extract_xml
from mailgate.ingest.mailbox import LocalMailbox


def test_every_structured_data_message_extracts_its_table(mailbox_dir, labels):
    checked = 0
    for item in LocalMailbox(mailbox_dir).fetch():
        lab = labels[item.external_id]
        if lab["kind"] != "data" or lab["format"] == "body_prose":
            continue
        ds = lab["datasets"][0]
        want = [c["source"] for c in ds["columns"]]
        ex = extract_message(item)
        matches = [t for t in ex.tables if [h.strip() for h in t.headers] == want]
        assert len(matches) == 1, (item.external_id, [t.headers for t in ex.tables])
        t = matches[0]
        assert len(t.rows) == ds["rows"], item.external_id
        if ds["header_row"] is not None:
            assert t.header_row == ds["header_row"], item.external_id
        if ds["sheet"]:
            assert t.sheet == ds["sheet"]
        checked += 1
    assert checked > 100


def test_prose_messages_yield_no_table_but_keep_body(mailbox_dir, labels):
    for item in LocalMailbox(mailbox_dir).fetch():
        if labels[item.external_id]["format"] == "body_prose":
            ex = extract_message(item)
            assert ex.tables == [] and "VIN" in ex.body_text


def test_header_detection_skips_title_rows():
    grid = [["Monthly report"], [""], ["Date", "Amount"], ["2026-01-01", "5"]]
    assert detect_header_row(grid) == 2


def test_csv_semicolon_and_bom():
    tables, _ = extract_csv("\ufeffA;B\n1;2\n".encode("utf-8"), "x.csv")
    assert tables[0].headers == ["A", "B"] and tables[0].rows == [["1", "2"]]


def test_json_nested_records():
    tables, _ = extract_json(b'{"report": {"title": "t", "data": [{"a": 1, "b": 2.5}, {"a": 3}]}}', "x.json")
    assert tables[0].headers == ["a", "b"] and tables[0].rows == [["1", "2.5"], ["3", ""]]


def test_xml_attribute_records():
    tables, _ = extract_xml(b'<R><S A="1" B="x"/><S A="2" B="y"/></R>', "x.xml")
    assert tables[0].headers == ["A", "B"] and tables[0].rows == [["1", "x"], ["2", "y"]]


def test_xml_entity_expansion_is_refused():
    bomb = b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;">]><r>&b;</r>'
    with pytest.raises(Exception):  # defusedxml raises EntitiesForbidden
        extract_xml(bomb, "bomb.xml")


def test_malformed_attachment_is_skipped_not_raised(tmp_path):
    from mailgate.ingest.models import MailItem, RawAttachment

    item = MailItem("<m@x>", "local", None, "a@x", "s", None, "body", None,
                    (RawAttachment("broken.xlsx", "application/octet-stream", b"not a zip"),), 10)
    ex = extract_message(item)
    assert ex.tables == [] and ex.skipped and ex.skipped[0][0] == "broken.xlsx"


def test_body_pipe_and_html_tables():
    text = "Hi\n\n| A | B |\n|---|---|\n| 1 | 2 |\n\nBye"
    assert extract_body(text)[0].rows == [["1", "2"]]
    html = "<table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td> 2 </td></tr></table>"
    t = extract_body("no table", html)[0]
    assert t.fmt == "html_table" and t.rows == [["1", "2"]]
