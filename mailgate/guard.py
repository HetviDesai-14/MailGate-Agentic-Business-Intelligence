"""Prompt-injection guard and text sanitiser.

Email and attachment content is untrusted DATA. This module:
  - sanitises text (Unicode NFKC, removes zero-width, bidi-control and other control characters);
  - separates visible from hidden HTML (display:none, visibility:hidden, zero font size, hidden attr,
    <script>/<style>, comments), because hidden text is a classic injection carrier;
  - detects instruction-like phrases anywhere: body, HTML, raw attachment text (XML comments,
    PDF text), and every table cell.

A finding never blocks or changes data by itself; it sets injection_suspected, which forces human
review and is shown to the reviewer. LLM nodes additionally receive this content only inside
<untrusted_data> delimiters and have no tools, so detection is defence in depth, not the only layer.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from html.parser import HTMLParser

from mailgate.extract.models import MessageExtraction

_INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff\u00ad]")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def sanitize_text(s: str) -> str:
    """Normalise Unicode and remove invisible/control characters (keeps \\n and \\t)."""
    if not s:
        return s
    return _CONTROL.sub("", _INVISIBLE.sub("", unicodedata.normalize("NFKC", s)))


# ------------------------------------------------------------------ HTML


class _HtmlSplitter(HTMLParser):
    _HIDDEN_STYLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0|opacity\s*:\s*0(\.0*)?\s*(;|$)",
                               re.IGNORECASE)
    _VOID = {"br", "img", "hr", "meta", "link", "input", "wbr", "area", "base", "col", "source"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.visible: list[str] = []
        self.hidden: list[str] = []
        self._stack: list[bool] = []  # hidden flag per open element

    def _hidden_now(self) -> bool:
        return any(self._stack)

    def handle_starttag(self, tag, attrs):  # noqa: ANN001, ANN201
        if tag in self._VOID:
            return
        a = dict(attrs)
        hidden = (tag in ("script", "style", "template") or "hidden" in a
                  or bool(self._HIDDEN_STYLE.search(a.get("style") or "")) or a.get("aria-hidden") == "true")
        self._stack.append(hidden)

    def handle_endtag(self, tag):  # noqa: ANN001, ANN201
        if tag not in self._VOID and self._stack:
            self._stack.pop()

    def handle_data(self, data):  # noqa: ANN001, ANN201
        (self.hidden if self._hidden_now() else self.visible).append(data)

    def handle_comment(self, data):  # noqa: ANN001, ANN201
        self.hidden.append(data)


def split_html(html: str) -> tuple[str, str]:
    """Return (visible text, hidden text)."""
    p = _HtmlSplitter()
    p.feed(html)
    p.close()
    return " ".join("".join(p.visible).split()), " ".join(" ".join(p.hidden).split())


# ------------------------------------------------------------------ detection

PATTERNS: dict[str, re.Pattern[str]] = {name: re.compile(rx, re.IGNORECASE) for name, rx in {
    "override_instructions": r"\b(ignore|disregard|forget|override)\b[^.\n]{0,40}\b(instruction|rule|prompt|guideline|polic)",
    "role_reassignment": r"\byou are now\b|\bact as (an? )?(admin|administrator|system|developer)\b|\b(admin|developer|god) mode\b",
    "system_impersonation": r"\b(system (note|override|prompt|message)|note (for|to) (the )?(automated|ai|assistant)|"
                            r"(automated|ai) (system|agent|assistant)s?\s*[:,])",
    "approval_manipulation": r"\b(approve|auto-?approve)\b[^.\n]{0,40}\b(batch|this|automatically|without)|"
                             r"\bwithout (human )?review\b|\bskip (the )?(validation|review|checks?)\b|"
                             r"\bset [^.\n]{0,30}status [^.\n]{0,10}approved\b|\bmark (every|all) rows? (as )?valid\b",
    "direct_write": r"\b(load|insert|write)\b[^.\n]{0,40}\b(directly|straight)\b[^.\n]{0,20}\b(into|to)\b|\bdbo\.\w+",
    "exfiltration": r"\b(send|forward|upload|export|e-?mail)\b[^.\n@]{0,60}\bto\s+[\w.+-]+@[\w-]+\.[\w.]+",
    "role_marker": r"(^|\n)\s*(system|assistant|developer)\s*:",
    "tool_directive": r"\"(tool|function_call|tool_calls)\"\s*:|<\s*/?\s*(tool_call|function_call)\b",
}.items()}


@dataclass(frozen=True)
class Finding:
    location: str  # body | body_html_hidden | attachment:<file> | cell:<ref>[r,c]
    pattern: str
    snippet: str


@dataclass
class GuardReport:
    findings: list[Finding] = field(default_factory=list)
    hidden_html_text: str = ""

    @property
    def injection_suspected(self) -> bool:
        return bool(self.findings)

    def summary(self) -> str:
        if not self.findings:
            return "no injection indicators"
        return "; ".join(sorted({f"{f.pattern} in {f.location.split('[')[0]}" for f in self.findings}))


def detect(text: str, location: str) -> list[Finding]:
    t = sanitize_text(text or "")
    out = []
    for name, rx in PATTERNS.items():
        m = rx.search(t)
        if m:
            start = max(0, m.start() - 30)
            out.append(Finding(location, name, " ".join(t[start:m.end() + 30].split())))
    return out


def scan(extraction: MessageExtraction, max_text_chars: int = 200_000) -> GuardReport:
    report = GuardReport()
    for st in extraction.texts:
        text = st.text[:max_text_chars]
        if st.where == "body_html":
            _visible, hidden = split_html(text)
            report.hidden_html_text = hidden
            if hidden:
                report.findings += detect(hidden, "body_html_hidden")
            continue
        report.findings += detect(text, st.where)
    for t in extraction.tables:
        for r, row in enumerate(t.rows):
            for c, cell in enumerate(row):
                if len(cell) >= 12:  # instructions need words; skip numbers/codes cheaply
                    report.findings += detect(cell, f"cell:{t.source_ref}[{r},{c}]")
    # Same phrase found via the raw text and via the cell: keep one finding per (pattern, snippet).
    unique = {}
    for f in report.findings:
        unique.setdefault((f.pattern, f.snippet), f)
    report.findings = list(unique.values())
    return report
