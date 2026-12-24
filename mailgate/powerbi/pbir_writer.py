"""Serialise a Report to the PBIR folder format (definition/ with one JSON file per page/visual).

Schema versions match the files vendored by scripts/fetch_pbir_schemas.py.
"""
from __future__ import annotations

from typing import Any

from .ids import object_name
from .model import FieldRef, Page, Report, Visual

SCHEMA_BASE = "https://developer.microsoft.com/json-schemas/fabric"
SCHEMAS = {
    "pbip": f"{SCHEMA_BASE}/pbip/pbipProperties/1.0.0/schema.json",
    "pbism": f"{SCHEMA_BASE}/item/semanticModel/definitionProperties/1.0.0/schema.json",
    "pbir": f"{SCHEMA_BASE}/item/report/definitionProperties/2.0.0/schema.json",
    "version": f"{SCHEMA_BASE}/item/report/definition/versionMetadata/1.0.0/schema.json",
    "report": f"{SCHEMA_BASE}/item/report/definition/report/3.3.0/schema.json",
    "pages": f"{SCHEMA_BASE}/item/report/definition/pagesMetadata/1.1.0/schema.json",
    "page": f"{SCHEMA_BASE}/item/report/definition/page/2.1.0/schema.json",
    "visual": f"{SCHEMA_BASE}/item/report/definition/visualContainer/2.13.0/schema.json",
}
PBIR_DEFINITION_VERSION = "2.0.0"
PBIR_FILE_VERSION = "4.0"  # >= 4.0 means PBIR (definition/ folder) instead of report.json
PBISM_VERSION = "4.0"  # >= 4.0 means TMDL definition/ folder
# Internal Desktop versions recorded with an imported theme (any x.y.z is schema-valid).
THEME_VERSION_AT_IMPORT = {"visual": "1.8.95", "report": "2.0.95", "page": "1.3.95"}
THEME_FILE = "MailGateTheme.json"


def _literal(value: str) -> dict:
    return {"expr": {"Literal": {"Value": value}}}


def _field_expr(f: FieldRef) -> dict:
    key = "Measure" if f.kind == "measure" else "Column"
    return {key: {"Expression": {"SourceRef": {"Entity": f.table}}, "Property": f.name}}


def _projection(f: FieldRef) -> dict:
    return {"field": _field_expr(f), "queryRef": f"{f.table}.{f.name}", "nativeQueryRef": f.name}


def page_name(report: Report, index: int, page: Page) -> str:
    return object_name(report.name, "page", str(index), page.display_name)


def visual_name(report: Report, page_id: str, index: int, visual: Visual) -> str:
    return object_name(report.name, page_id, "visual", str(index), visual.visual_type)


def visual_json(name: str, visual: Visual, z: int) -> dict[str, Any]:
    query: dict[str, Any] = {
        "queryState": {role: {"projections": [_projection(f) for f in fields]} for role, fields in visual.roles.items()}
    }
    if visual.sort:
        query["sortDefinition"] = {
            "sort": [{"field": _field_expr(visual.sort.field), "direction": "Descending" if visual.sort.descending else "Ascending"}],
            "isDefaultSort": True,
        }
    body: dict[str, Any] = {"visualType": visual.visual_type, "query": query, "drillFilterOtherVisuals": True}
    if visual.title:
        escaped = visual.title.replace("'", "''")
        body["visualContainerObjects"] = {
            "title": [{"properties": {"show": _literal("true"), "text": _literal(f"'{escaped}'")}}]
        }
    return {
        "$schema": SCHEMAS["visual"],
        "name": name,
        "position": {
            "x": visual.x,
            "y": visual.y,
            "z": z,
            "height": visual.height,
            "width": visual.width,
            "tabOrder": z,
        },
        "visual": body,
    }


def report_json(report: Report) -> dict[str, Any]:
    doc: dict[str, Any] = {"$schema": SCHEMAS["report"], "themeCollection": {}}
    if report.theme is not None:
        doc["themeCollection"]["customTheme"] = {
            "name": THEME_FILE,
            "reportVersionAtImport": THEME_VERSION_AT_IMPORT,
            "type": "RegisteredResources",
        }
        doc["resourcePackages"] = [
            {
                "name": "RegisteredResources",
                "type": "RegisteredResources",
                "items": [{"name": THEME_FILE, "path": THEME_FILE, "type": "CustomTheme"}],
            }
        ]
    return doc


def render(report: Report, semantic_model_folder: str) -> dict[str, Any]:
    """Return {path relative to <Name>.Report/: JSON-serialisable object}."""
    files: dict[str, Any] = {
        "definition.pbir": {
            "$schema": SCHEMAS["pbir"],
            "version": PBIR_FILE_VERSION,
            "datasetReference": {"byPath": {"path": f"../{semantic_model_folder}"}},
        },
        "definition/version.json": {"$schema": SCHEMAS["version"], "version": PBIR_DEFINITION_VERSION},
        "definition/report.json": report_json(report),
    }
    order = []
    for i, page in enumerate(report.pages):
        pid = page_name(report, i, page)
        order.append(pid)
        files[f"definition/pages/{pid}/page.json"] = {
            "$schema": SCHEMAS["page"],
            "name": pid,
            "displayName": page.display_name,
            "displayOption": "FitToPage",
            "height": page.height,
            "width": page.width,
        }
        for j, v in enumerate(page.visuals):
            vid = visual_name(report, pid, j, v)
            files[f"definition/pages/{pid}/visuals/{vid}/visual.json"] = visual_json(vid, v, z=j)
    files["definition/pages/pages.json"] = {
        "$schema": SCHEMAS["pages"],
        "pageOrder": order,
        "activePageName": order[0] if order else "",
    }
    if report.theme is not None:
        files[f"StaticResources/RegisteredResources/{THEME_FILE}"] = report.theme
    return files
