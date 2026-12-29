"""Gmail adapter against a fake Gmail service object: no network, no real account."""
from __future__ import annotations

import base64

import pytest

from mailgate.ingest.mailbox import GmailMailbox
from mailgate.settings import Settings


class _Call:
    def __init__(self, result):
        self.result = result

    def execute(self):
        return self.result() if callable(self.result) else self.result


class FakeGmail:
    """Just enough of users().messages() and users().labels() for the adapter."""

    def __init__(self, messages: dict[str, bytes], labels: dict[str, str] | None = None) -> None:
        self.store = messages
        self.label_ids = labels if labels is not None else {"MailGate/Inbox": "L1"}
        self.list_calls: list[dict] = []
        self.downloads: list[str] = []
        self.modified: list[tuple[str, dict]] = []
        self.created: list[str] = []

    def users(self):
        return self

    # labels()
    def list(self, userId, **kw):  # noqa: N803, ARG002
        if "pageToken" in kw or "maxResults" in kw:  # messages().list
            self.list_calls.append(kw)
            return _Call({"messages": [{"id": i} for i in self.store]})
        return _Call({"labels": [{"name": n, "id": i} for n, i in self.label_ids.items()]})

    def create(self, userId, body):  # noqa: N803, ARG002
        self.created.append(body["name"])
        self.label_ids[body["name"]] = f"L{len(self.label_ids) + 1}"
        return _Call({"id": self.label_ids[body["name"]]})

    def labels(self):
        return self

    def messages(self):
        return self

    def get(self, userId, id, format):  # noqa: N803, A002, ARG002
        self.downloads.append(id)
        return _Call({"raw": base64.urlsafe_b64encode(self.store[id]).decode("ascii")})

    def modify(self, userId, id, body):  # noqa: N803, A002, ARG002
        self.modified.append((id, body))
        return _Call({})


def _settings(**kw) -> Settings:
    return Settings(mailbox="gmail", **kw)


RAW = {"m1": b"Subject: a\r\n\r\nhello", "m2": b"Subject: b\r\n\r\nworld"}


def test_label_mode_reads_the_label_and_swaps_it_when_processed():
    svc = FakeGmail(dict(RAW))
    box = GmailMailbox(_settings(), service=svc)
    got = list(box.fetch_raw())
    assert [i for i, _ in got] == ["m1", "m2"] and got[0][1] == RAW["m1"]
    assert svc.list_calls[0]["labelIds"] == ["L1"] and "q" not in svc.list_calls[0]
    box.mark_processed_id("m1")
    mid, body = svc.modified[0]
    assert mid == "m1" and body["removeLabelIds"] == ["L1"] and body["addLabelIds"]
    assert svc.created == ["MailGate/Processed"]


def test_inbox_mode_is_refused_without_explicit_authorization():
    with pytest.raises(RuntimeError, match="MAILGATE_GMAIL_INBOX_AUTHORIZED"):
        GmailMailbox(_settings(gmail_source="inbox"), service=FakeGmail({}))
    with pytest.raises(ValueError, match="unknown gmail_source"):
        GmailMailbox(_settings(gmail_source="everything"), service=FakeGmail({}))


def test_inbox_mode_searches_the_inbox_and_only_adds_the_processed_label():
    svc = FakeGmail(dict(RAW), labels={})
    box = GmailMailbox(_settings(gmail_source="inbox", gmail_inbox_authorized=True), service=svc)
    list(box.fetch_raw())
    assert svc.list_calls[0]["q"] == "in:inbox -label:mailgate-processed" and "labelIds" not in svc.list_calls[0]
    box.mark_processed_id("m2")
    assert "removeLabelIds" not in svc.modified[0][1]  # nothing is taken out of the inbox


def test_messages_already_downloaded_are_not_downloaded_again():
    svc = FakeGmail(dict(RAW))
    box = GmailMailbox(_settings(), service=svc)
    list(box.fetch_raw())
    svc.store["m3"] = b"Subject: c\r\n\r\nnew"
    again = list(box.fetch_raw())  # the next watch cycle: m1 and m2 still carry the label
    assert [i for i, _ in again] == ["m3"] and svc.downloads == ["m1", "m2", "m3"]
