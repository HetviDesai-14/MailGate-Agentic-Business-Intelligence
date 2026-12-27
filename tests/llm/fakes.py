"""A stand-in chat model with the small part of the LangChain interface StructuredLLM uses."""
from __future__ import annotations

from typing import Any, Callable


class FakeChat:
    """answer(schema, messages) returns a dict to validate against schema, or an exception to raise."""

    def __init__(self, answer: Callable[[type, list], Any]) -> None:
        self.answer = answer
        self.seen: list[list] = []
        self.kwargs: list[dict] = []

    def with_structured_output(self, schema: type, include_raw: bool = False, **kw: Any) -> "_Runnable":
        self.kwargs.append({"include_raw": include_raw, **kw})
        return _Runnable(self, schema)


class _Runnable:
    def __init__(self, chat: FakeChat, schema: type) -> None:
        self.chat, self.schema = chat, schema

    def invoke(self, messages: list) -> dict:
        self.chat.seen.append(messages)
        a = self.chat.answer(self.schema, messages)
        if isinstance(a, Exception):
            raise a
        try:
            return {"raw": None, "parsed": self.schema.model_validate(a), "parsing_error": None}
        except Exception as e:  # noqa: BLE001 - mirrors include_raw=True: errors are returned, not raised
            return {"raw": None, "parsed": None, "parsing_error": e}
