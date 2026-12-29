"""Day 18: the evaluation report only states what was measured."""
from __future__ import annotations

import json

from mailgate.bench import report_md


def test_without_results_or_manual_timings_nothing_is_claimed(tmp_path, monkeypatch):
    monkeypatch.setattr(report_md, "BENCH", tmp_path / "bench")
    monkeypatch.setattr(report_md, "ROOT", tmp_path)
    text = report_md.build()
    assert "**Not measured.**" in text
    for section in ("## End to end", "## Validation", "## Report generation", "## Free-text"):
        assert section not in text


def test_sections_come_from_result_files_and_manual_rows_are_read(tmp_path, monkeypatch):
    bench = tmp_path / "bench"
    bench.mkdir()
    (bench / "validation.json").write_text(json.dumps({"datasets": 2, "rows": 10, "planted_errors": 3, "detected": 3,
                                                        "false_alarms": 0, "clean_rows_wrongly_rejected": 0,
                                                        "clean_rows": 7}), encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "manual_baseline.csv").write_text(
        "# comment\nemail_file,task,minutes,notes\na.eml,ingest,4.5,\nb.eml,ingest,5.5,\n,report,90,\n", encoding="utf-8")
    monkeypatch.setattr(report_md, "BENCH", bench)
    monkeypatch.setattr(report_md, "ROOT", tmp_path)
    text = report_md.build()
    assert "Planted errors found: 3 of 3" in text
    assert "ingest: 2 measured, median 5.0 min by hand." in text and "report: 1 measured, median 90.0 min" in text
    assert "Not measured" not in text
