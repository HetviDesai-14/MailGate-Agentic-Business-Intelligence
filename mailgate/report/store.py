"""Where generated reports are recorded: mg.report_artifact (SQL Server) or memory (tests)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import Engine, text


@dataclass
class Artifact:
    dataset_version: str
    spec_hash: str
    designer: str
    spec_json: str
    output_path: str
    verified: bool


class ArtifactStore(Protocol):
    def record(self, a: Artifact) -> bool: ...  # False if this dataset version + spec was recorded before
    def latest(self) -> Artifact | None: ...


class MemoryArtifacts:
    def __init__(self) -> None:
        self.items: list[Artifact] = []

    def record(self, a: Artifact) -> bool:
        if any(x.dataset_version == a.dataset_version and x.spec_hash == a.spec_hash for x in self.items):
            return False
        self.items.append(a)
        return True

    def latest(self) -> Artifact | None:
        return self.items[-1] if self.items else None


class SqlArtifacts:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def record(self, a: Artifact) -> bool:
        with self.engine.begin() as conn:
            seen = conn.execute(text("SELECT 1 FROM mg.report_artifact WITH (UPDLOCK, HOLDLOCK) "
                                     "WHERE dataset_version = :d AND spec_hash = :s"),
                                {"d": a.dataset_version, "s": a.spec_hash}).first()
            if seen:
                return False
            conn.execute(text("INSERT INTO mg.report_artifact (dataset_version, spec_hash, designer, spec_json, "
                              "output_path, verified) VALUES (:d, :s, :g, :j, :p, :v)"),
                         {"d": a.dataset_version, "s": a.spec_hash, "g": a.designer[:50], "j": a.spec_json,
                          "p": a.output_path[:500], "v": a.verified})
        return True

    def latest(self) -> Artifact | None:
        with self.engine.connect() as conn:
            r = conn.execute(text("SELECT TOP 1 dataset_version, spec_hash, designer, spec_json, output_path, verified "
                                  "FROM mg.report_artifact ORDER BY id DESC")).first()
        return Artifact(*r[:5], bool(r[5])) if r else None
