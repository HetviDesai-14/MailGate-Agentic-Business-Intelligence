"""Verify a generated Power BI Project on disk before anyone opens it in Desktop.

Checks (all offline):
  1. Every PBIR/PBIP/PBISM JSON file validates against Microsoft's vendored JSON schemas.
  2. TMDL lint: tab-only indentation, relationships point at existing columns.
  3. Cross-references: every visual projection / sort field exists in the TMDL model
     with the right kind (column vs measure).
  4. DAX references: 'Table'[Col] / Table[Col] / [Measure] in measures and calculated
     columns resolve; parentheses balance.

Usage:  python -m mailgate.powerbi.verify output/poc/MailGate_POC.pbip
"""
from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from jsonschema import Draft7Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT7

SCHEMA_ROOT = Path(__file__).resolve().parents[2] / "vendor" / "fabric-schemas"
SCHEMA_URL_BASE = "https://developer.microsoft.com/json-schemas/fabric/"


@dataclass
class VerifyResult:
    errors: list[str] = field(default_factory=list)
    files_checked: int = 0

    @property
    def ok(self) -> bool:
        return not self.errors


# ------------------------------------------------------------ JSON schemas


@lru_cache(maxsize=1)
def _registry() -> Registry:
    if not SCHEMA_ROOT.exists():
        raise FileNotFoundError(f"{SCHEMA_ROOT} missing - run: python scripts/fetch_pbir_schemas.py")
    resources = []
    for path in SCHEMA_ROOT.rglob("*.json"):
        url = SCHEMA_URL_BASE + path.relative_to(SCHEMA_ROOT).as_posix()
        contents = json.loads(path.read_text(encoding="utf-8"))
        resources.append((url, Resource.from_contents(contents, default_specification=DRAFT7)))
        if isinstance(contents, dict) and contents.get("$id") and contents["$id"] != url:
            resources.append((contents["$id"], Resource.from_contents(contents, default_specification=DRAFT7)))
    return Registry().with_resources(resources)


def _validate_json(path: Path, result: VerifyResult) -> dict | None:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        result.errors.append(f"{path}: invalid JSON ({e})")
        return None
    result.files_checked += 1
    schema_url = doc.get("$schema") if isinstance(doc, dict) else None
    if not schema_url:
        return doc  # e.g. theme JSON
    if not schema_url.startswith(SCHEMA_URL_BASE):
        result.errors.append(f"{path}: unexpected $schema {schema_url}")
        return doc
    try:
        schema = _registry().contents(schema_url)
    except Exception:  # noqa: BLE001 - unknown schema version
        result.errors.append(f"{path}: schema {schema_url} not vendored")
        return doc
    validator = Draft7Validator(schema, registry=_registry())
    for err in sorted(validator.iter_errors(doc), key=lambda e: list(e.absolute_path)):
        loc = "/".join(str(p) for p in err.absolute_path) or "<root>"
        result.errors.append(f"{path.name} [{loc}]: {err.message[:300]}")
    return doc


# ------------------------------------------------------------ TMDL parsing

_NAME = r"(?:'(?:[^']|'')+'|[A-Za-z_][A-Za-z0-9_]*)"
_OBJ_RE = re.compile(rf"^\t(measure|column) ({_NAME})(?: =(.*))?$")
_TABLE_RE = re.compile(rf"^table ({_NAME})\s*$")


def _unquote(name: str) -> str:
    return name[1:-1].replace("''", "'") if name.startswith("'") else name


@dataclass
class TmdlModel:
    columns: dict[str, set[str]] = field(default_factory=dict)  # table -> columns
    measures: dict[str, set[str]] = field(default_factory=dict)  # table -> measures
    expressions: list[tuple[str, str, str]] = field(default_factory=list)  # (table, object, dax)

    def has_column(self, t: str, c: str) -> bool:
        return c in self.columns.get(t, set())

    def has_measure(self, t: str, m: str) -> bool:
        return m in self.measures.get(t, set())

    def all_measures(self) -> set[str]:
        return set().union(*self.measures.values()) if self.measures else set()


def parse_tmdl_tables(definition_dir: Path, result: VerifyResult) -> TmdlModel:
    model = TmdlModel()
    for path in sorted((definition_dir / "tables").glob("*.tmdl")):
        lines = path.read_text(encoding="utf-8").splitlines()
        result.files_checked += 1
        table = None
        i = 0
        while i < len(lines):
            line = lines[i]
            leading = line[: len(line) - len(line.lstrip(" \t"))]
            # Expression bodies (>= 3 tabs) may align with spaces; structure levels must be tabs.
            if line.strip() and " " in leading and leading.count("\t") < 3:
                result.errors.append(f"{path.name}:{i + 1}: indentation must use tabs")
            if m := _TABLE_RE.match(line):
                table = _unquote(m.group(1))
                model.columns.setdefault(table, set())
                model.measures.setdefault(table, set())
            elif table and (m := _OBJ_RE.match(line)):
                kind, name, expr = m.group(1), _unquote(m.group(2)), m.group(3)
                (model.measures if kind == "measure" else model.columns)[table].add(name)
                if expr is not None:
                    if expr.strip():
                        model.expressions.append((table, name, expr.strip()))
                    else:  # multi-line: following lines indented >= 3 tabs
                        body = []
                        while i + 1 < len(lines) and (lines[i + 1].startswith("\t\t\t") or not lines[i + 1].strip()):
                            i += 1
                            if lines[i].strip():
                                body.append(lines[i].strip())
                        model.expressions.append((table, name, "\n".join(body)))
            i += 1
        if table is None:
            result.errors.append(f"{path.name}: no 'table' declaration")
    return model


_REL_COL = re.compile(rf"^\t(fromColumn|toColumn): ({_NAME})\.({_NAME})\s*$")


def _check_relationships(definition_dir: Path, model: TmdlModel, result: VerifyResult) -> None:
    path = definition_dir / "relationships.tmdl"
    if not path.exists():
        return
    result.files_checked += 1
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if m := _REL_COL.match(line):
            t, c = _unquote(m.group(2)), _unquote(m.group(3))
            if not model.has_column(t, c):
                result.errors.append(f"relationships.tmdl:{n}: {m.group(1)} {t}.{c} does not exist")


# ------------------------------------------------------------ DAX checks

_DAX_STRING = re.compile(r'"(?:[^"]|"")*"')
_DAX_QUALIFIED = re.compile(r"(?:'((?:[^']|'')+)'|\b([A-Za-z_][A-Za-z0-9_]*))\[([^\]]+)\]")
_DAX_BARE = re.compile(r"(?<![\w'\]])\[([^\]]+)\]")


def _check_dax(model: TmdlModel, result: VerifyResult) -> None:
    measures = model.all_measures()
    for table, obj, dax in model.expressions:
        code = _DAX_STRING.sub('""', dax)
        if code.count("(") != code.count(")"):
            result.errors.append(f"DAX {table}[{obj}]: unbalanced parentheses")
        for m in _DAX_QUALIFIED.finditer(code):
            t = (m.group(1) or m.group(2)).replace("''", "'")
            c = m.group(3)
            if not (model.has_column(t, c) or model.has_measure(t, c)):
                result.errors.append(f"DAX {table}[{obj}]: unknown reference {t}[{c}]")
        stripped = _DAX_QUALIFIED.sub("", code)
        for m in _DAX_BARE.finditer(stripped):
            name = m.group(1)
            if name not in measures and not model.has_column(table, name):
                result.errors.append(f"DAX {table}[{obj}]: unknown measure/column [{name}]")


# ------------------------------------------------------------ report checks


def _field_of(expr: dict) -> tuple[str, str, str] | None:
    for kind in ("Column", "Measure"):
        if kind in expr:
            node = expr[kind]
            entity = node.get("Expression", {}).get("SourceRef", {}).get("Entity")
            return kind.lower(), entity, node.get("Property")
    return None


def _check_visual_refs(path: Path, doc: dict, model: TmdlModel, result: VerifyResult) -> None:
    query = doc.get("visual", {}).get("query", {})
    fields = []
    for role, state in query.get("queryState", {}).items():
        fields += [(role, p.get("field", {})) for p in state.get("projections", [])]
    fields += [("sort", s.get("field", {})) for s in query.get("sortDefinition", {}).get("sort", [])]
    for role, expr in fields:
        ref = _field_of(expr)
        if ref is None:
            continue
        kind, table, name = ref
        ok = model.has_measure(table, name) if kind == "measure" else model.has_column(table, name)
        if not ok:
            result.errors.append(f"{path.parent.name}/visual.json role {role}: {kind} {table}.{name} not in model")


# ------------------------------------------------------------ entry point


def verify_project(pbip_path: Path) -> VerifyResult:
    pbip_path = Path(pbip_path)
    result = VerifyResult()
    pbip = _validate_json(pbip_path, result)
    if pbip is None:
        return result
    root = pbip_path.parent
    report_dir = root / pbip["artifacts"][0]["report"]["path"]
    pbir = _validate_json(report_dir / "definition.pbir", result) or {}
    sm_rel = pbir.get("datasetReference", {}).get("byPath", {}).get("path", "")
    sm_dir = (report_dir / sm_rel).resolve()
    if not sm_dir.exists():
        result.errors.append(f"definition.pbir: semantic model path {sm_rel} not found")
        return result
    _validate_json(sm_dir / "definition.pbism", result)

    definition = sm_dir / "definition"
    for required in ("database.tmdl", "model.tmdl"):
        if not (definition / required).exists():
            result.errors.append(f"semantic model: missing {required}")
    model = parse_tmdl_tables(definition, result)
    _check_relationships(definition, model, result)
    _check_dax(model, result)

    rdef = report_dir / "definition"
    for required in ("version.json", "report.json"):
        if not (rdef / required).exists():
            result.errors.append(f"report: missing definition/{required}")
    for path in sorted(rdef.rglob("*.json")):
        doc = _validate_json(path, result)
        if doc and path.name == "visual.json":
            _check_visual_refs(path, doc, model, result)
    for path in sorted((report_dir / "StaticResources").rglob("*.json")):
        _validate_json(path, result)

    # Folder names must be word chars / hyphens or Desktop silently ignores them.
    for p in (rdef / "pages").glob("*"):
        if p.is_dir() and not re.fullmatch(r"[\w-]+", p.name):
            result.errors.append(f"page folder name {p.name!r} is invalid")
    return result


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__)
        return 2
    res = verify_project(Path(argv[0]))
    for e in res.errors:
        print("ERROR", e)
    print(f"{'OK' if res.ok else 'FAILED'}: {res.files_checked} files checked, {len(res.errors)} errors")
    return 0 if res.ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
