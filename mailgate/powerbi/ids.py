"""Deterministic identifiers so the same spec always produces byte-identical projects."""
from __future__ import annotations

import hashlib
import uuid

_NAMESPACE = uuid.UUID("6f1c2b0e-5a8d-4c3e-9b7a-2d4e6f8a0b1c")


def lineage_tag(*parts: str) -> str:
    """Stable GUID for TMDL lineageTag / relationship names."""
    return str(uuid.uuid5(_NAMESPACE, "/".join(parts)))


def object_name(*parts: str) -> str:
    """Stable 20-char hex name for PBIR page/visual folders (matches Desktop's default format)."""
    return hashlib.sha1("/".join(parts).encode("utf-8")).hexdigest()[:20]
