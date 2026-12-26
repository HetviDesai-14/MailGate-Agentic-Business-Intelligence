"""Mailbox-independent representation of an email and its attachments."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
from functools import cached_property


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def normalize_message_id(message_id: str) -> str:
    return message_id.strip().strip("<>").strip().lower()


@dataclass(frozen=True)
class RawAttachment:
    filename: str
    content_type: str
    data: bytes = field(repr=False)

    @cached_property
    def sha256(self) -> str:
        return sha256_hex(self.data)

    @property
    def size(self) -> int:
        return len(self.data)

    @property
    def extension(self) -> str:
        return self.filename.rsplit(".", 1)[-1].lower() if "." in self.filename else ""


@dataclass(frozen=True)
class MailItem:
    message_id: str
    mailbox: str  # "local" | "gmail"
    external_id: str | None  # file name or Gmail id
    sender: str
    subject: str
    received_at: datetime | None
    body_text: str
    body_html: str | None
    attachments: tuple[RawAttachment, ...]
    raw_size: int

    @property
    def message_id_hash(self) -> str:
        return sha256_hex(normalize_message_id(self.message_id).encode("utf-8"))

    @property
    def body_sha256(self) -> str:
        return sha256_hex(self.body_text.encode("utf-8"))


def _decode_part(part: EmailMessage) -> str:
    try:
        content = part.get_content()
    except (LookupError, UnicodeDecodeError):  # unknown/incorrect charset declared by sender
        payload = part.get_payload(decode=True) or b""
        content = payload.decode("utf-8", errors="replace")
    return content if isinstance(content, str) else content.decode("utf-8", errors="replace")


def parse_eml(raw: bytes, mailbox: str, external_id: str | None = None) -> MailItem:
    """Parse RFC 5322 bytes. Missing Message-IDs get a stable synthetic ID from the content hash."""
    msg: EmailMessage = BytesParser(policy=policy.default).parsebytes(raw)  # type: ignore[assignment]
    message_id = str(msg.get("Message-ID") or "").strip() or f"<sha256-{sha256_hex(raw)}@mailgate.local>"
    try:
        received = parsedate_to_datetime(str(msg["Date"])) if msg.get("Date") else None
    except (TypeError, ValueError):
        received = None
    text_part = msg.get_body(preferencelist=("plain",))
    html_part = msg.get_body(preferencelist=("html",))
    attachments = []
    for part in msg.iter_attachments():
        data = part.get_payload(decode=True)
        if data is None:  # e.g. attached message/rfc822; not a data file
            continue
        attachments.append(RawAttachment(part.get_filename() or "unnamed", part.get_content_type(), data))
    return MailItem(
        message_id=message_id,
        mailbox=mailbox,
        external_id=external_id,
        sender=str(msg.get("From") or ""),
        subject=str(msg.get("Subject") or ""),
        received_at=received,
        body_text=_decode_part(text_part) if text_part is not None else "",
        body_html=_decode_part(html_part) if html_part is not None else None,
        attachments=tuple(attachments),
        raw_size=len(raw),
    )
