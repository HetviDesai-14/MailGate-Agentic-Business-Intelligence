"""Rules-first table classification and column mapping; the local LLM only fills the gaps.

Evidence used by the rules (all generic, nothing about the automotive data is hard-coded):
- header names: token similarity, ignoring case/spaces/camelCase, with prefix matches ("Cust" ~
  "Customer") and a few generic synonym groups ("No" ~ "ID");
- values, checked against the reflected schema and the reference data:
    * allowed values of a CHECK constraint (e.g. Cash/Loan/Lease)          -> that column
    * integers that exist in a referenced table                            -> that FK column
    * text that exactly matches a column of a referenced table (names, VINs) -> a lookup to its key
    * fixed-length codes (CHAR(17)), e-mail addresses, the only date / decimal column in a table
- type compatibility: a value pattern that cannot fit a column rules that column out.

The LLM is asked only when the rules are unsure: which table (if the best two are close), and which
source column belongs to a still-unmapped or low-confidence target column. Its answers are limited
to the real table/column/header names, and are accepted only if the data fits the column. Every
plan, confident or not, still goes to a human reviewer.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field, create_model

from mailgate.llm.factory import StructuredLLM
from mailgate.preprocess.normalize import CleanTable
from mailgate.preprocess.parsing import parse_date, parse_decimal, parse_int
from mailgate.schema.reflect import TargetColumn, TargetTable
from mailgate.staging.mapping import ColumnMap, Mapping
from mailgate.validate.reference import ReferenceData

from .base import TablePlan

SYNONYMS = [{"id", "no", "num", "number", "code", "ref", "key", "#"}, {"amount", "amt", "value", "total"},
            {"qty", "quantity", "units", "count"}]
CONFIDENT = 0.6  # a column assignment at or above this is not sent to the LLM
TABLE_MIN = 0.45  # below this no table is a plausible target
TABLE_MARGIN = 0.12  # best table must beat the runner-up by this much to skip the LLM


# ------------------------------------------------------------------ names


def tokens(name: str) -> list[str]:
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name).replace("#", " # ")
    return [t.casefold() for t in re.split(r"[^A-Za-z0-9#]+", s) if t]


def _tok_eq(a: str, b: str) -> bool:
    return a == b or (min(len(a), len(b)) >= 3 and (a.startswith(b) or b.startswith(a))) or \
        any(a in g and b in g for g in SYNONYMS)


def _dice(a: list[str], b: list[str]) -> float:
    if not a or not b:
        return 0.0
    free, m = list(b), 0
    for x in a:
        hit = next((y for y in free if _tok_eq(x, y)), None)
        if hit is not None:
            free.remove(hit)
            m += 1
    return 2 * m / (len(a) + len(b))


def name_sim(header: str, column: str, table: str) -> float:
    if re.sub(r"[\s_\-]+", "", header).casefold() == column.casefold():
        return 1.0
    h, c = tokens(header), tokens(column)
    best = _dice(h, c)
    without_table = [x for x in c if x not in set(tokens(table))]  # SaleDate in Sale -> Date
    if without_table and without_table != c:
        best = max(best, _dice(h, without_table))
    return best


# ------------------------------------------------------------------ values


@dataclass
class SourceProfile:
    header: str
    values: list[str]
    f_int: float = 0.0
    f_dec: float = 0.0
    f_date: float = 0.0
    f_email: float = 0.0
    lengths: set[int] = field(default_factory=set)
    distinct: float = 0.0

    @classmethod
    def of(cls, header: str, column: list[str]) -> "SourceProfile":
        vals = [v for v in column if v.strip()][:300]
        p = cls(header, vals)
        if vals:
            n = len(vals)
            p.f_int = sum(parse_int(v).ok for v in vals) / n
            p.f_dec = sum(parse_decimal(v).ok for v in vals) / n
            p.f_date = sum(parse_date(v).status in ("ok", "ambiguous") for v in vals) / n
            p.f_email = sum(bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.\w+", v)) for v in vals) / n
            p.lengths = {len(v) for v in vals}
            p.distinct = len(set(vals)) / n
        return p


def mostly(fraction: float, n: int, threshold: float = 0.8) -> bool:
    """True if at least `threshold` of the values fit, or all but one (small tables with one bad cell)."""
    return n > 0 and (fraction >= threshold or (n >= 2 and round(fraction * n) >= n - 1))


@dataclass
class Evidence:
    score: float
    lookup: tuple[str, str] | None = None  # (table, match column) when the values are a natural key
    why: str = ""


class RulesLlmPlanner:
    def __init__(self, targets: dict[str, TargetTable], reference: ReferenceData,
                 classifier: StructuredLLM | None = None, mapper: StructuredLLM | None = None) -> None:
        self.targets = targets
        self.ref = reference
        self.classifier = classifier
        self.mapper = mapper
        self._lookup_cache: dict[tuple, tuple[str, str, float] | None] = {}

    # ------------------------------------------------------------ evidence for one (source, target column)

    def evidence(self, p: SourceProfile, col: TargetColumn, table: TargetTable) -> Evidence | None:
        """None when the values cannot belong to this column."""
        if not p.values:
            return None
        n = len(p.values)
        fk = table.fk_for(col.name)
        if fk is not None and not col.is_pk:
            if mostly(p.f_int, n):
                found = sum(self.ref.has_value(fk.ref_table, fk.ref_columns[0], parse_int(v).value)
                            for v in p.values if parse_int(v).ok) / n
                return Evidence(0.9, why=f"ids exist in {fk.ref_table}") if mostly(found, n) else None
            hit = self._best_lookup(p, fk.ref_table)
            if hit and hit[2] >= 0.5:
                return Evidence(0.6 + 0.4 * hit[2], (hit[0], hit[1]), f"values match {hit[0]}.{hit[1]}")
            return None
        if col.enum_values:
            allowed = {e.casefold() for e in col.enum_values}
            frac = sum(v.strip().casefold() in allowed for v in p.values) / n
            return Evidence(0.6 + 0.4 * frac, why="allowed values") if mostly(frac, n, 0.6) else None
        if col.kind == "int":
            if not mostly(p.f_int, n):
                return None
            if col.is_pk and p.distinct >= 0.9:
                return Evidence(0.55, why="unique integers")
            return Evidence(0.4)
        if col.kind in ("decimal", "float"):
            if not mostly(p.f_dec, n):
                return None
            same_kind = [c for c in table.data_columns if c.kind == col.kind]
            return Evidence(0.85, why=f"only {col.kind} column") if len(same_kind) == 1 else Evidence(0.45)
        if col.kind in ("date", "datetime"):
            if not mostly(p.f_date, n):
                return None
            same_kind = [c for c in table.data_columns if c.kind in ("date", "datetime")]
            return Evidence(0.85, why="only date column") if len(same_kind) == 1 else Evidence(0.45)
        if col.kind == "text":
            if mostly(p.f_dec, n) or mostly(p.f_date, n):
                return None
            if col.max_length is not None and max(p.lengths) > col.max_length:
                return None
            if col.sql_type.upper().startswith(("CHAR", "NCHAR")) and p.lengths == {col.max_length}:
                return Evidence(0.9, why=f"fixed length {col.max_length}")
            if p.f_email >= 0.8:
                return Evidence(0.9, why="e-mail addresses") if "mail" in col.name.casefold() else None
            return Evidence(0.4)
        return Evidence(0.3)

    def _best_lookup(self, p: SourceProfile, ref_table: str) -> tuple[str, str, float] | None:
        distinct = sorted(set(p.values))[:60]
        key = (ref_table, tuple(distinct))  # keyed by the values, never by the header alone
        if key not in self._lookup_cache:
            best = None
            t = self.targets.get(ref_table)
            for c in (t.data_columns if t else []):
                if c.kind != "text" or not distinct:
                    continue
                frac = sum(bool(self.ref.lookup(ref_table, c.name, v)) for v in distinct) / len(distinct)
                if best is None or frac > best[2]:
                    best = (ref_table, c.name, frac)
            self._lookup_cache[key] = best
        return self._lookup_cache[key]

    def score(self, p: SourceProfile, col: TargetColumn, table: TargetTable) -> Evidence | None:
        ev = self.evidence(p, col, table)
        if ev is None:
            return None
        name = name_sim(p.header, col.name, table.name)
        combined = 0.55 * name + 0.45 * ev.score
        if ev.score >= 0.85:  # strong value evidence can carry an unfamiliar header on its own
            combined = max(combined, 0.85 * ev.score)
        if name == 1.0:
            combined = max(combined, 0.9)
        return Evidence(round(combined, 3), ev.lookup, ev.why or f"name {name:.2f}")

    # ------------------------------------------------------------ one table

    def map_to(self, clean: CleanTable, table: TargetTable) -> tuple[float, dict[str, tuple[str, Evidence]]]:
        profiles = [SourceProfile.of(h, [r[i] for r in clean.rows]) for i, h in enumerate(clean.headers)]
        cands = []
        for p in profiles:
            for col in table.data_columns:
                ev = self.score(p, col, table)
                if ev is not None and ev.score >= 0.3:
                    cands.append((ev.score, p.header, col.name, ev))
        assigned: dict[str, tuple[str, Evidence]] = {}  # target -> (source, evidence)
        used: set[str] = set()
        for _sc, src, tgt, ev in sorted(cands, key=lambda c: (-c[0], c[1], c[2])):
            if tgt in assigned or src in used:
                continue
            assigned[tgt] = (src, ev)
            used.add(src)
        required = [c.name for c in table.data_columns if c.required]
        req_score = sum(assigned[c][1].score if c in assigned else 0.0 for c in required) / max(1, len(required))
        explained = len(used) / max(1, len(profiles))
        return round(0.8 * req_score + 0.2 * explained, 3), assigned

    # ------------------------------------------------------------ plan

    def plan(self, table: CleanTable, *, sender: str, thread_id: str | None = None) -> TablePlan:  # noqa: ARG002
        if not table.rows:
            return TablePlan(None, None, 1.0, "rules", ["no data rows"])
        ranked = sorted(((self.map_to(table, t), name) for name, t in self.targets.items()),
                        key=lambda x: (-x[0][0], x[1]))
        (best_score, best_assigned), best = ranked[0]
        runner_up = ranked[1][0][0] if len(ranked) > 1 else 0.0
        reasons = [f"rules: {best} {best_score:.2f}, next {ranked[1][1] if len(ranked) > 1 else '-'} {runner_up:.2f}"]
        origin = "rules"
        chosen, assigned, table_conf = best, best_assigned, best_score

        unsure = best_score < TABLE_MIN or best_score - runner_up < TABLE_MARGIN
        if unsure and self.classifier is not None:
            pick = self._ask_table(table, [n for (_s, n) in ranked[:3] if _s[0] >= 0.25], thread_id)
            if pick is not None:
                origin = "rules+llm"
                if pick == "none":
                    reasons.append("llm: belongs to no target table")
                    chosen = None
                else:
                    reasons.append(f"llm chose {pick}")
                    chosen = pick
                    table_conf, assigned = next(s for s, n in ranked if n == pick)
        if chosen is None or (chosen == best and best_score < TABLE_MIN and origin == "rules"):
            return TablePlan(None, None, round(1 - best_score, 3), origin, reasons + ["no plausible target table"])

        target = self.targets[chosen]
        uncertain = [t for t, (_s, ev) in assigned.items() if ev.score < CONFIDENT]
        missing = [c.name for c in target.data_columns if c.name not in assigned]
        if (uncertain or missing) and self.mapper is not None:
            changed = self._ask_columns(table, target, assigned, uncertain + missing, thread_id)
            if changed:
                origin = "rules+llm"
                reasons.append(f"llm mapped {', '.join(sorted(changed))}")
                uncertain = sorted(set(uncertain) | changed)

        cols = []
        for tgt, (src, ev) in sorted(assigned.items(), key=lambda kv: table.headers.index(kv[1][0])):
            origin_col = "llm" if ev.why == "llm" else "fuzzy"
            if ev.lookup:
                cols.append(ColumnMap(source=src, target=tgt, how="lookup", lookup_table=ev.lookup[0],
                                      lookup_column=ev.lookup[1], origin=origin_col))
            else:
                cols.append(ColumnMap(source=src, target=tgt, origin=origin_col))
        mapped = {c.source for c in cols}
        mapping = Mapping(target_table=chosen, columns=cols, unmapped_sources=[h for h in table.headers if h not in mapped])
        req = [c.name for c in target.data_columns if c.required]
        col_conf = min([assigned[c][1].score for c in req if c in assigned] or [0.0])
        if any(c not in assigned for c in req):
            col_conf = 0.0
        return TablePlan(chosen, mapping, round(min(table_conf, col_conf) if col_conf else table_conf * 0.5, 3),
                         origin, reasons, sorted(uncertain))

    # ------------------------------------------------------------ LLM questions

    def _sample(self, table: CleanTable, columns: list[str] | None = None, rows: int = 5) -> str:
        idx = [table.headers.index(c) for c in (columns or table.headers)]
        lines = ["headers: " + " | ".join(table.headers[i] for i in idx)]
        for r in table.rows[:rows]:
            lines.append("row: " + " | ".join(r[i] for i in idx))
        return "\n".join(lines)

    def _describe(self, t: TargetTable, only: list[str] | None = None) -> str:
        parts = []
        for c in t.data_columns:
            if only is not None and c.name not in only:
                continue
            d = f"{c.name} ({c.kind}{', required' if c.required else ''}"
            if c.enum_values:
                d += ", one of " + "/".join(c.enum_values)
            fk = t.fk_for(c.name)
            if fk:
                d += f", refers to {fk.ref_table}"
            parts.append(d + ")")
        return f"{t.name}: " + "; ".join(parts)

    def _ask_table(self, table: CleanTable, candidates: list[str], thread_id: str | None) -> str | None:
        if not candidates:
            return None
        options = tuple(candidates) + ("none",)
        schema = create_model("TableChoice", table=(Literal[options], Field(description="target table or none")),
                              __base__=BaseModel)
        instruction = ("Which target table does the tabular data below belong to? Answer 'none' if it "
                       "belongs to none of them.\nTarget tables:\n" +
                       "\n".join("- " + self._describe(self.targets[c]) for c in candidates))
        ans = self.classifier.ask(instruction, self._sample(table), schema, thread_id)  # type: ignore[union-attr]
        return ans.table if ans is not None else None

    def _ask_columns(self, table: CleanTable, target: TargetTable, assigned: dict[str, tuple[str, Evidence]],
                     questions: list[str], thread_id: str | None) -> set[str]:
        confident_sources = {src for t, (src, ev) in assigned.items() if t not in questions}
        free_sources = [h for h in table.headers if h not in confident_sources]
        if not free_sources:
            return set()
        item = create_model("ColumnChoice", target=(Literal[tuple(questions)], ...),
                            source=(Literal[tuple(free_sources)] | None, Field(description="source column or null")),
                            __base__=BaseModel)
        schema = create_model("ColumnChoices", choices=(list[item], ...), __base__=BaseModel)  # type: ignore[valid-type]
        instruction = (f"Match target columns of table {target.name} to source columns of the data below. "
                       "For each target column listed, give the source column that holds its values, or null "
                       "if none does. Each source column can be used at most once.\nTarget columns:\n" +
                       self._describe(target, questions))
        ans = self.mapper.ask(instruction, self._sample(table, free_sources), schema, thread_id)  # type: ignore[union-attr]
        if ans is None:
            return set()
        changed = set()
        taken = {src for t, (src, _ev) in assigned.items() if t not in questions}
        for ch in ans.choices:
            if ch.source is None or ch.source in taken or ch.target not in questions:
                continue
            col = target.column(ch.target)
            p = SourceProfile.of(ch.source, [r[table.headers.index(ch.source)] for r in table.rows])
            ev = self.evidence(p, col, target) if col else None
            if ev is None:
                continue  # the data does not fit that column: the LLM's answer is not used
            prev = assigned.get(ch.target)
            if prev and prev[0] == ch.source:
                assigned[ch.target] = (ch.source, Evidence(max(prev[1].score, CONFIDENT), prev[1].lookup, "llm"))
            else:
                for t, (src, _e) in list(assigned.items()):  # free the source from a weaker assignment
                    if src == ch.source and t in questions:
                        del assigned[t]
                assigned[ch.target] = (ch.source, Evidence(CONFIDENT, ev.lookup, "llm"))
            taken.add(ch.source)
            changed.add(ch.target)
        return changed
