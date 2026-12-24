"""Assemble a complete Power BI Project (.pbip) folder from a SemanticModel and a Report."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from . import pbir_writer, tmdl_writer
from .model import Report, SemanticModel

GITIGNORE = "**/.pbi/localSettings.json\n**/.pbi/cache.abf\n"


def _write_text(path: Path, text: str) -> None:
    """UTF-8 without BOM, CRLF line endings (what Power BI Desktop writes)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\r\n") as fh:
        fh.write(text)


def _write_json(path: Path, obj: object) -> None:
    _write_text(path, json.dumps(obj, indent=2, ensure_ascii=False) + "\n")


def write_project(model: SemanticModel, report: Report, out_dir: Path) -> Path:
    """Write <out_dir>/<report.name>.pbip plus its .SemanticModel and .Report folders.

    Existing artifact folders with the same name are replaced; nothing else in out_dir is touched.
    Returns the path of the .pbip file.
    """
    out_dir = Path(out_dir)
    sm_folder = f"{report.name}.SemanticModel"
    rp_folder = f"{report.name}.Report"
    for folder in (sm_folder, rp_folder):
        target = out_dir / folder
        if target.exists():
            shutil.rmtree(target)

    # Semantic model
    _write_json(out_dir / sm_folder / "definition.pbism", {
        "$schema": pbir_writer.SCHEMAS["pbism"],
        "version": pbir_writer.PBISM_VERSION,
        "settings": {},
    })
    for rel, text in tmdl_writer.render(model).items():
        _write_text(out_dir / sm_folder / "definition" / rel, text)

    # Report
    for rel, obj in pbir_writer.render(report, sm_folder).items():
        _write_json(out_dir / rp_folder / rel, obj)

    # Shortcut + gitignore
    pbip = out_dir / f"{report.name}.pbip"
    _write_json(pbip, {
        "$schema": pbir_writer.SCHEMAS["pbip"],
        "version": "1.0",
        "artifacts": [{"report": {"path": rp_folder}}],
        "settings": {"enableAutoRecovery": True},
    })
    _write_text(out_dir / ".gitignore", GITIGNORE)
    return pbip
