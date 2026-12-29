"""Email classification before any extraction: Relevant, Irrelevant or Uncertain, with a short reason.

Only metadata and a short preview are read here: sender, subject, date, the first part of the body
text, and each attachment's name, type and size. Attachments are not opened and nothing is extracted.

1. Rules first (deterministic, instant):
   - Relevant: a data attachment, or rows of values in the body, together with a word of a target
     table name (sale, vehicle, region, ...)
   - Irrelevant: no attachment, no rows of values and no business word at all
2. Everything else goes to the local model (role `email_classifier`), which sees the same metadata and
   preview as untrusted data and answers with a label and a reason. If the model is not configured,
   fails or answers invalidly, the email is Uncertain.

The label never approves anything: it only sorts the Email Review list, where a person decides.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Literal

from pydantic import BaseModel, Field

from mailgate.extract.freetext import looks_like_records
from mailgate.ingest.models import MailItem
from mailgate.llm.factory import StructuredLLM
from mailgate.schema.reflect import TargetTable

Label = Literal["Relevant", "Irrelevant", "Uncertain"]
DATA_EXTENSIONS = {"csv", "tsv", "txt", "xlsx", "xlsm", "xls", "json", "xml", "pdf"}
PREVIEW_CHARS = 600
REASON_CHARS = 200
# Words that point at business data in general; the rest come from the target schema itself.
GENERIC_WORDS = {"report", "reports", "reporting", "register", "export", "extract", "invoice", "invoices",
                 "stock", "inventory", "units", "sales", "sold", "deliveries", "delivered", "orders", "plan",
                 "budget", "forecast", "figures", "numbers", "data", "monthly", "weekly", "daily", "quarterly",
                 "list", "update", "summary", "revenue"}
_WORD = re.compile(r"[a-z]+")
_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])")


def schema_words(targets: dict[str, TargetTable]) -> set[str]:
    """Words of the target table names (RegionalTarget -> regional, target), with simple plurals.
    Column names are left out: words such as "email" or "name" appear in every kind of mail."""
    words: set[str] = set()
    for t in targets.values():
        for w in _WORD.findall(_CAMEL.sub(" ", t.name).lower()):
            if len(w) >= 3:
                words |= {w, w[:-1] + "ies" if w.endswith("y") else w + ("es" if w.endswith(("s", "x", "ch")) else "s")}
    return words


@dataclass
class EmailFacts:
    sender: str
    subject: str
    date: str | None
    preview: str
    attachments: list[dict] = field(default_factory=list)  # name, type, size
    data_attachments: int = 0
    body_records: bool = False
    business_words: list[str] = field(default_factory=list)  # words of the target table names
    generic_words: list[str] = field(default_factory=list)  # report, invoice, stock, ...


def email_facts(item: MailItem, words: set[str], generic: set[str] = GENERIC_WORDS) -> EmailFacts:
    body = item.body_text or ""
    preview = " ".join(body.split())[:PREVIEW_CHARS]
    atts = [{"name": a.filename, "type": a.extension or a.content_type, "size": a.size} for a in item.attachments]
    data_atts = sum(1 for a in item.attachments if a.extension in DATA_EXTENSIONS)
    table_lines = sum(1 for line in body.splitlines() if line.count("|") >= 2 or line.count("\t") >= 2)
    html_table = "<table" in (item.body_html or "").lower()
    records = looks_like_records(body) or table_lines >= 2 or html_table
    names = " ".join(a.filename for a in item.attachments)
    seen = set(_WORD.findall(f"{item.subject} {names} {body[:2000]}".lower()))
    return EmailFacts(sender=item.sender, subject=item.subject,
                      date=item.received_at.isoformat() if item.received_at else None, preview=preview,
                      attachments=atts, data_attachments=data_atts, body_records=records,
                      business_words=sorted(seen & words), generic_words=sorted(seen & generic))


class EmailVerdict(BaseModel):
    label: Label
    reason: str = Field(max_length=400, description="one short sentence")


INSTRUCTION = (
    "Decide whether this email carries business data that belongs in these database tables: {tables}. "
    "Relevant: it contains or attaches records for them (rows of sales, vehicles, customers, targets and "
    "so on), even from an unfamiliar sender or without attachments. Irrelevant: no such records (notices, "
    "newsletters, meetings, personal or IT messages). Uncertain: you cannot tell from what is shown. "
    "You only see the sender, subject, date, attachment names and sizes, and the start of the body. "
    "Give a short reason in plain words."
)


class EmailClassifier:
    def __init__(self, targets: dict[str, TargetTable], llm: StructuredLLM | None = None,
                 rules_first: bool = True) -> None:
        self.targets = targets
        self.llm = llm
        self.rules_first = rules_first  # False only for measuring the model on every email
        self.words = schema_words(targets)

    def rules(self, f: EmailFacts) -> tuple[Label, str] | None:
        has_data = f.data_attachments > 0 or f.body_records
        if has_data and f.business_words:
            what = (f"{f.data_attachments} data attachment(s)" if f.data_attachments else "rows of values in the body")
            return "Relevant", f"{what} and words of the target tables ({', '.join(f.business_words[:4])})"
        if not f.attachments and not f.body_records and not f.business_words and not f.generic_words:
            return "Irrelevant", "no attachment, no rows of values and no business words"
        return None  # mixed signals: the model decides

    def classify(self, item: MailItem, thread_id: str | None = None) -> dict:
        f = email_facts(item, self.words)
        decided = self.rules(f) if self.rules_first or self.llm is None else None
        if decided:
            label, reason, by = decided[0], decided[1], "rules"
        elif self.llm is None:
            label, reason, by = "Uncertain", "the rules could not decide and no model is configured", "rules"
        else:
            data = "\n".join([f"sender: {f.sender}", f"subject: {f.subject}", f"date: {f.date}",
                              "attachments: " + ("; ".join(f"{a['name']} ({a['type']}, {a['size']} bytes)"
                                                           for a in f.attachments) or "none"),
                              f"body preview: {f.preview}"])
            v = self.llm.ask(INSTRUCTION.format(tables=", ".join(sorted(self.targets))), data, EmailVerdict,
                             thread_id=thread_id)
            if v is None:
                label, reason, by = "Uncertain", "the model did not give a usable answer", "fallback"
            else:
                label, reason, by = v.label, " ".join(v.reason.split()), self.llm.name
        return {"label": label, "reason": reason[:REASON_CHARS], "by": by, "facts": asdict(f)}
