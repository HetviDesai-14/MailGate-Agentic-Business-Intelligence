"""Mailbox adapters. Both yield MailItem objects; neither sends, deletes or modifies message content."""
from __future__ import annotations

import base64
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Protocol

from mailgate.settings import Settings, get_settings

from .models import MailItem, parse_eml


class Mailbox(Protocol):
    name: str

    def fetch(self) -> Iterator[MailItem]: ...

    def fetch_raw(self) -> Iterator[tuple[str, bytes]]:
        """(external id, raw RFC 5322 bytes), so the agent can store the exact original."""
        ...

    def mark_processed(self, item: MailItem) -> None: ...


class LocalMailbox:
    """A folder of .eml files (the reproducible demo / benchmark mailbox).

    Processing state lives in the idempotency ledger, not in the folder, so the mailbox stays
    unchanged and re-runnable.
    """

    name = "local"

    def __init__(self, folder: Path) -> None:
        self.folder = Path(folder)

    def fetch_raw(self) -> Iterator[tuple[str, bytes]]:
        for path in sorted(self.folder.glob("*.eml")):
            yield path.name, path.read_bytes()

    def fetch(self) -> Iterator[MailItem]:
        for name, raw in self.fetch_raw():
            yield parse_eml(raw, mailbox=self.name, external_id=name)

    def mark_processed(self, item: MailItem) -> None:  # noqa: ARG002 - state is in the ledger
        return None

    def mark_processed_id(self, external_id: str) -> None:
        return None


class GmailMailbox:
    """Gmail API adapter (pip install -e ".[gmail]").

    Two sources (settings.gmail_source):
    - "label" (default): messages carrying `gmail_label`; once processed that label is swapped for
      `gmail_processed_label`. A Gmail filter decides which emails get the label.
    - "inbox": every inbox message without `gmail_processed_label`, which is added once processed.
      Only for a dedicated reporting mailbox, and refused unless `gmail_inbox_authorized` is true.

    Scope gmail.modify is the narrowest scope that allows label changes; MailGate never sends,
    trashes or deletes mail. Ids already downloaded by this process are not downloaded again (the
    watch loop sees emails waiting for review in every cycle).
    """

    name = "gmail"
    SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]

    def __init__(self, settings: Settings | None = None, service=None) -> None:  # noqa: ANN001
        self.settings = settings or get_settings()
        if self.settings.gmail_source not in ("label", "inbox"):
            raise ValueError(f"unknown gmail_source {self.settings.gmail_source!r}: use label or inbox")
        if self.settings.gmail_source == "inbox" and not self.settings.gmail_inbox_authorized:
            raise RuntimeError("gmail_source=inbox reads every email in the inbox: use it only for a dedicated "
                               "reporting mailbox and set MAILGATE_GMAIL_INBOX_AUTHORIZED=true to confirm")
        self._service = service  # injectable for tests
        self._label_ids: dict[str, str] = {}
        self._seen: set[str] = set()

    def _svc(self):  # noqa: ANN202
        if self._service is None:
            try:
                from google.auth.transport.requests import Request
                from google.oauth2.credentials import Credentials
                from google_auth_oauthlib.flow import InstalledAppFlow
                from googleapiclient.discovery import build
            except ImportError as e:  # pragma: no cover - optional dependency
                raise RuntimeError('Gmail support needs: pip install -e ".[gmail]"') from e
            s = self.settings
            creds = None
            if s.gmail_token_file.exists():
                creds = Credentials.from_authorized_user_file(str(s.gmail_token_file), self.SCOPES)
            if not creds or not creds.valid:
                if creds and creds.expired and creds.refresh_token:
                    creds.refresh(Request())
                else:
                    if not s.gmail_credentials_file.exists():
                        raise RuntimeError(f"OAuth client file not found: {s.gmail_credentials_file}")
                    flow = InstalledAppFlow.from_client_secrets_file(str(s.gmail_credentials_file), self.SCOPES)
                    creds = flow.run_local_server(port=0)
                s.gmail_token_file.parent.mkdir(parents=True, exist_ok=True)
                s.gmail_token_file.write_text(creds.to_json(), encoding="utf-8")
                try:
                    os.chmod(s.gmail_token_file, 0o600)  # owner-only where the OS supports it
                except OSError:
                    pass
            self._service = build("gmail", "v1", credentials=creds, cache_discovery=False)
        return self._service

    def _label_id(self, name: str, create: bool = False) -> str:
        if not self._label_ids:
            labels = self._svc().users().labels().list(userId="me").execute().get("labels", [])
            self._label_ids = {lbl["name"]: lbl["id"] for lbl in labels}
        if name not in self._label_ids:
            if not create:
                raise RuntimeError(f"Gmail label {name!r} does not exist")
            lbl = self._svc().users().labels().create(userId="me", body={"name": name}).execute()
            self._label_ids[name] = lbl["id"]
        return self._label_ids[name]

    def _query(self) -> dict:
        if self.settings.gmail_source == "inbox":
            # Gmail search writes nested label names with "-" for "/" and spaces (MailGate/Processed ->
            # mailgate-processed).
            name = self.settings.gmail_processed_label.replace("/", "-").replace(" ", "-").lower()
            return {"q": f"in:inbox -label:{name}"}
        return {"labelIds": [self._label_id(self.settings.gmail_label)]}

    def fetch_raw(self) -> Iterator[tuple[str, bytes]]:
        svc = self._svc()
        query = self._query()
        page_token = None
        while True:
            resp = svc.users().messages().list(userId="me", pageToken=page_token, maxResults=100,
                                               **query).execute()
            for ref in resp.get("messages", []):
                if ref["id"] in self._seen:
                    continue
                full = svc.users().messages().get(userId="me", id=ref["id"], format="raw").execute()
                self._seen.add(ref["id"])
                yield ref["id"], base64.urlsafe_b64decode(full["raw"].encode("ascii"))
            page_token = resp.get("nextPageToken")
            if not page_token:
                break

    def fetch(self) -> Iterator[MailItem]:
        for ext_id, raw in self.fetch_raw():
            yield parse_eml(raw, mailbox=self.name, external_id=ext_id)

    def mark_processed_id(self, external_id: str) -> None:
        body = {"addLabelIds": [self._label_id(self.settings.gmail_processed_label, create=True)]}
        if self.settings.gmail_source == "label":
            body["removeLabelIds"] = [self._label_id(self.settings.gmail_label)]
        self._svc().users().messages().modify(userId="me", id=external_id, body=body).execute()

    def mark_processed(self, item: MailItem) -> None:
        if item.external_id:
            self.mark_processed_id(item.external_id)


def get_mailbox(settings: Settings | None = None) -> Mailbox:
    s = settings or get_settings()
    if s.mailbox == "gmail":
        return GmailMailbox(s)
    return LocalMailbox(s.mailbox_dir)
