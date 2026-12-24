"""Vendor Microsoft's Fabric/Power BI JSON schemas (PBIR, PBIP, PBISM) for offline validation.

Mirrors the server folder layout under vendor/fabric-schemas/ and follows relative $refs
recursively, so `jsonschema` can resolve every reference from disk.

Usage:  python scripts/fetch_pbir_schemas.py
"""
from __future__ import annotations

import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urljoin

BASE = "https://developer.microsoft.com/json-schemas/fabric/"
ROOT = Path(__file__).resolve().parent.parent / "vendor" / "fabric-schemas"

# Entry points: (relative path under BASE). Versions pinned; bump deliberately after PoC checks.
ENTRY_POINTS = [
    "item/report/definition/report/3.3.0/schema.json",
    "item/report/definition/page/2.1.0/schema.json",
    "item/report/definition/pagesMetadata/1.1.0/schema.json",
    "item/report/definition/versionMetadata/1.0.0/schema.json",
    "item/report/definition/visualContainer/2.13.0/schema.json",
    "item/report/definitionProperties/2.0.0/schema.json",
]
# Schemas whose latest version we have not confirmed: try candidates, newest first.
PROBE = {
    "pbip/pbipProperties": ["1.0.0"],
    "item/semanticModel/definitionProperties": ["1.0.0"],
}

REF_RE = re.compile(r'"\$ref"\s*:\s*"([^"#][^"]*?)(?:#[^"]*)?"')


def fetch(url: str) -> bytes | None:
    try:
        with urllib.request.urlopen(url, timeout=30) as r:  # noqa: S310 (fixed https host)
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def save_recursive(rel: str, seen: set[str]) -> bool:
    if rel in seen:
        return True
    seen.add(rel)
    url = urljoin(BASE, rel)
    data = fetch(url)
    if data is None:
        print(f"  404  {rel}")
        return False
    json.loads(data)  # must be valid JSON
    out = ROOT / rel
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    print(f"  ok   {rel} ({len(data)} bytes)")
    for ref in set(REF_RE.findall(data.decode("utf-8"))):
        child = urljoin(url, ref)
        if not child.startswith(BASE):
            print(f"  skip external ref {child}")
            continue
        save_recursive(child[len(BASE):], seen)
    return True


def main() -> int:
    seen: set[str] = set()
    failed = []
    for rel in ENTRY_POINTS:
        if not save_recursive(rel, seen):
            failed.append(rel)
    for folder, versions in PROBE.items():
        if not any(save_recursive(f"{folder}/{v}/schema.json", seen) for v in versions):
            failed.append(folder)
    print(f"\n{len(seen) - len(failed)} schemas saved under {ROOT}")
    if failed:
        print("Not found:", *failed, sep="\n  ")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
