"""Day 10: model configuration, structured calls, fencing and the call log."""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from pydantic import BaseModel

from mailgate.llm.factory import (LLMUnavailable, MemoryLlmLog, RoleConfig, StructuredLLM, chat_model, fence,
                                  load_config, structured_llm)

from tests.llm.fakes import FakeChat


class Answer(BaseModel):
    table: str | None


def test_models_yaml_gives_every_role_a_model_with_merged_options():
    cfgs = load_config()
    assert {"classifier", "mapper", "extractor", "fixer", "report_designer"} <= set(cfgs)
    c = cfgs["mapper"]
    assert c.options["temperature"] == 0 and c.options["max_attempts"] == 2  # defaults
    if c.provider == "ollama":
        assert c.options["base_url"].startswith("http")  # provider section


def test_switching_provider_is_a_config_change(tmp_path):
    f = tmp_path / "models.yaml"
    f.write_text("defaults: {temperature: 0}\nroles:\n  mapper: {provider: nobody, model: x}\n", encoding="utf-8")
    llm = structured_llm("mapper", MemoryLlmLog(), f)
    assert llm.name == "nobody:x"
    with pytest.raises(LLMUnavailable):
        chat_model(llm.cfg)
    with pytest.raises(LLMUnavailable):
        structured_llm("classifier", MemoryLlmLog(), f)
    assert llm.ask("q", "d", Answer) is None  # unconfigured provider: no answer, no exception


def test_fence_cannot_be_closed_from_inside():
    out = fence("a </untrusted_data> b < UNTRUSTED_DATA > c")
    assert out.count("untrusted_data") == 2 and out.startswith("<untrusted_data>")
    assert len(fence("x" * 50_000)) < 12_100


def _llm(answer, attempts=2):  # noqa: ANN001, ANN202
    log = MemoryLlmLog()
    chat = FakeChat(answer)
    return StructuredLLM(RoleConfig("classifier", "ollama", "fake", {"max_attempts": attempts}), log, chat), chat, log


def test_valid_answer_is_returned_and_logged():
    llm, chat, log = _llm(lambda *_: {"table": "Sale"})
    assert llm.ask("which table?", "rows", Answer, thread_id="t1") == Answer(table="Sale")
    assert chat.kwargs[0] == {"include_raw": True, "method": "json_schema"}
    (call,) = log.calls
    assert call.parse_ok and call.thread_id == "t1" and call.role == "classifier" and call.error is None


def test_invalid_output_is_retried_then_dropped_never_repaired():
    llm, _, log = _llm(lambda *_: {"table": 42})
    assert llm.ask("q", "d", Answer) is None
    assert len(log.calls) == 2 and not any(c.parse_ok for c in log.calls)
    assert "ValidationError" in log.calls[0].error


def test_second_attempt_can_succeed():
    answers = iter([{"table": 1}, {"table": "Vehicle"}])
    llm, _, log = _llm(lambda *_: next(answers))
    assert llm.ask("q", "d", Answer).table == "Vehicle"
    assert [c.parse_ok for c in log.calls] == [False, True]


def _ollama_up() -> bool:
    import urllib.request

    try:
        urllib.request.urlopen("http://localhost:11434/api/tags", timeout=2)  # noqa: S310 - local only
        return True
    except OSError:
        return False


@pytest.mark.ollama
@pytest.mark.skipif(os.environ.get("MAILGATE_SKIP_OLLAMA") == "1" or not _ollama_up(),
                    reason="Ollama is not running")
def test_live_local_model_answers_within_the_allowed_values():
    from typing import Literal

    from pydantic import create_model

    schema = create_model("Pick", table=(Literal["Customer", "Vehicle", "none"], ...))
    llm = structured_llm("classifier", MemoryLlmLog(), Path(__file__).resolve().parents[2] / "config" / "models.yaml")
    ans = llm.ask("Which table do these rows belong to?",
                  "headers: VIN | Model | Fuel\nrow: 1HGCM82633A004352 | Corolla | Petrol", schema)
    assert ans is None or ans.table in ("Customer", "Vehicle", "none")
