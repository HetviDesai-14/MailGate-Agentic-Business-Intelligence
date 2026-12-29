"""Day 11: records written as sentences, copied out by the extractor model under a verbatim check."""
from __future__ import annotations

from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from mailgate.agent.factory import memory_services
from mailgate.agent.runner import Agent
from mailgate.extract.freetext import FreeTextExtractor, looks_like_records
from mailgate.llm.factory import MemoryLlmLog, RoleConfig, StructuredLLM
from mailgate.mapping.matcher import RulesLlmPlanner
from mailgate.schema import snapshot
from mailgate.validate.reference import MemoryReference
from tests.llm.fakes import FakeChat

SNAPSHOT = Path(__file__).resolve().parents[1] / "fixtures" / "dbo_schema.json"
TEXT = """Hi,

Quick update on today's deliveries:

Ref 101125: on 15 March 2026, Doyleland Motors sold a Dune (VIN LSW8P2KSX30W7X48G) to customer #555 for $42,471.17 with a $2,235.32 discount, paid by cash.
Ref 101126: on 27 February 2026, Mendezview Motors sold a Glacier (VIN TM3GF601K5DSLJS5A) to customer #671 for $44,281.74 with a $903.71 discount, paid by loan.

Best,
Sales"""
ROW1 = {"SaleID": "101125", "SaleDate": "15 March 2026", "DealershipID": "Doyleland Motors", "CustomerID": "#555",
        "VehicleID": "LSW8P2KSX30W7X48G", "SalePrice": "$42,471.17", "DiscountAmount": "$2,235.32",
        "PaymentType": "Cash"}
ROW2 = {**ROW1, "SaleID": "101126", "SaleDate": "27 February 2026", "DealershipID": "Mendezview Motors",
        "CustomerID": "#671", "VehicleID": "TM3GF601K5DSLJS5A", "SalePrice": "$44,281.74",
        "DiscountAmount": "$903.71", "PaymentType": "Loan"}


@pytest.fixture(scope="module")
def targets():
    return snapshot.load(SNAPSHOT)


def fake(rows, table="Sale"):  # noqa: ANN001, ANN201
    def answer(schema, _messages):  # noqa: ANN001, ANN202
        return {"table": table} if "table" in schema.model_fields else {"rows": rows}
    log = MemoryLlmLog()
    chat = FakeChat(answer)
    llm = StructuredLLM(RoleConfig("extractor", "ollama", "fake", {"max_attempts": 1}), log, chat)
    return llm, chat, log


def test_gate_keeps_ordinary_mail_away_from_the_model():
    assert looks_like_records(TEXT)
    assert not looks_like_records("Hi all,\nthe garage is closed on Saturday 14 June from 8 to 12.\nThanks")
    assert not looks_like_records("Order 1, 2 and 3 arrived.")  # one line is not a list of records


def test_values_are_copied_verbatim_and_keep_the_sources_spelling(targets):
    llm, chat, log = fake([ROW1, ROW2])
    res = FreeTextExtractor(targets, llm, llm).extract(TEXT)
    assert res.table is not None and res.table.fmt == "prose" and res.table.headers[0] == "SaleID"
    assert len(res.table.rows) == 2 and not res.dropped
    pay = res.table.headers.index("PaymentType")
    assert res.table.rows[0][pay] == "cash"  # the model wrote "Cash"; the email says "cash"
    assert "source lines: 5, 6" in res.table.notes[1]
    assert "<untrusted_data>" in chat.seen[0][1].content and len(log.calls) == 2


def test_a_value_not_in_the_text_is_dropped_never_kept(targets):
    llm, _, _ = fake([{**ROW1, "SalePrice": "$42,000.00", "DiscountAmount": "0"}])
    res = FreeTextExtractor(targets, llm, llm).extract(TEXT)
    price = res.table.headers.index("SalePrice")
    assert res.table.rows[0][price] == "" and "SalePrice='$42,000.00'" in res.dropped
    # "0" occurs inside "2026" and "$0.00", but it is not written anywhere as a value of its own
    assert res.table.rows[0][res.table.headers.index("DiscountAmount")] == "" and "DiscountAmount='0'" in res.dropped


def test_whole_value_matching():
    from mailgate.extract.freetext import find_whole

    text = "ref 101125: $42,471.17 on 15 march 2026, $0.00 discount, paid by cash."
    assert find_whole(text, "101125") >= 0 and find_whole(text, "101") == -1
    assert find_whole(text, "$42,471.17") >= 0 and find_whole(text, "42,471") == -1
    assert find_whole(text, "0") == -1 and find_whole(text, "$0.00") >= 0 and find_whole(text, "Cash") >= 0


def test_model_saying_none_or_failing_extracts_nothing(targets):
    llm, _, _ = fake([], table="none")
    assert FreeTextExtractor(targets, llm, llm).extract(TEXT).table is None
    broken = StructuredLLM(RoleConfig("extractor", "ollama", "fake", {"max_attempts": 1}), MemoryLlmLog(),
                           FakeChat(lambda *_: ConnectionError("refused")))
    assert FreeTextExtractor(targets, broken, broken).extract(TEXT).table is None


def test_prose_email_goes_through_the_normal_review_path(targets, labels, mailbox_dir, tmp_path):
    name = next(n for n, m in sorted(labels.items()) if m.get("format") == "body_prose")
    truth = labels[name]["datasets"][0]["truth"]
    text_rows = []
    from mailgate.ingest.models import parse_eml

    body = parse_eml((mailbox_dir / name).read_bytes(), "local", name).body_text
    for line in body.splitlines():
        if line.startswith("Ref "):
            parts = line.split()
            text_rows.append({"SaleID": parts[1].rstrip(":"), "SaleDate": " ".join(parts[3:6]).rstrip(","),
                              "DealershipID": line.split(", ")[1].split(" sold")[0],
                              "CustomerID": "#" + line.split("#")[1].split()[0],
                              "VehicleID": line.split("VIN ")[1].split(")")[0],
                              "SalePrice": line.split(" for ")[1].split()[0],
                              "DiscountAmount": line.split(" with a ")[1].split()[0],
                              "PaymentType": line.rsplit(" ", 1)[1].rstrip(".")})
    llm, _, _ = fake(text_rows)
    ref = MemoryReference.from_synthetic()
    s = memory_services(targets, ref, RulesLlmPlanner(targets, ref), tmp_path / "raw",
                        freetext=FreeTextExtractor(targets, llm, llm))
    agent = Agent(s, InMemorySaver())
    r = agent.submit("local", name, (mailbox_dir / name).read_bytes())
    assert r["status"] == "REVIEW" and r["waiting_for_review"], r["notes"]
    b = agent.waiting(r["thread_id"])["batches"][0]
    assert b["target_table"] == "Sale" and b["counts"]["VALID"] == len(truth)
    assert any("verbatim" in t for t in b["transforms"])
    done = agent.approve_all(r["thread_id"], "Test Reviewer")
    assert done["batches"][0]["load"]["inserted"] == len(truth)
    loaded = {row["SaleID"]: row for row in ref.tables["Sale"] if row["SaleID"] in {t["SaleID"] for t in truth}}
    for t in truth:
        assert loaded[t["SaleID"]]["DealershipID"] == t["DealershipID"]
        assert loaded[t["SaleID"]]["VehicleID"] == t["VehicleID"]
        assert str(loaded[t["SaleID"]]["SalePrice"]) == f"{t['SalePrice']:.2f}"
