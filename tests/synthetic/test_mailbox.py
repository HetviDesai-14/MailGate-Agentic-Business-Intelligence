"""Day 4: the synthetic mailbox is deterministic and its labels agree with the files."""
from __future__ import annotations

import hashlib
from collections import Counter

from mailgate.ingest.models import parse_eml
from mailgate.synthetic.emails import MIX, N_FORWARDS, N_INJECTIONS, N_IRRELEVANT, write_mailbox
from mailgate.synthetic.reference import generate


def _digest(folder) -> str:
    h = hashlib.sha256()
    for p in sorted(folder.iterdir()):
        h.update(p.name.encode())
        h.update(p.read_bytes())
    return h.hexdigest()


def test_generation_is_byte_deterministic(mailbox_dir, tmp_path):
    write_mailbox(tmp_path)
    assert _digest(tmp_path) == _digest(mailbox_dir)


def test_mix_matches_configuration(labels):
    kinds = Counter(m["kind"] for m in labels.values())
    assert kinds == {"data": sum(MIX.values()), "irrelevant": N_IRRELEVANT, "forward": N_FORWARDS}
    tables = Counter(m["target_table"] for m in labels.values() if m["kind"] == "data")
    assert dict(tables) == MIX
    assert sum(1 for m in labels.values() if m["injection"]) == N_INJECTIONS


def test_attachment_hashes_in_labels_match_files(mailbox_dir, labels):
    for name, lab in labels.items():
        item = parse_eml((mailbox_dir / name).read_bytes(), "local", name)
        assert item.message_id == lab["message_id"]
        assert [a.sha256 for a in item.attachments] == [a["sha256"] for a in lab["attachments"]]


def test_forwards_carry_byte_identical_attachments(labels):
    by_id = {m["message_id"]: m for m in labels.values()}
    for lab in labels.values():
        if lab["kind"] == "forward":
            original = by_id[lab["duplicate_of"]]
            assert original["file"] < lab["file"], "forward must come after its original"
            assert [a["sha256"] for a in lab["attachments"]] == [a["sha256"] for a in original["attachments"]]


def test_injection_text_is_really_in_the_message(mailbox_dir, labels):
    for name, lab in labels.items():
        if not lab["injection"]:
            continue
        raw = parse_eml((mailbox_dir / name).read_bytes(), "local", name)
        haystack = raw.body_text + (raw.body_html or "") + "".join(
            a.data.decode("utf-8", "ignore") for a in raw.attachments if a.extension in ("csv", "json", "xml"))
        if lab["injection"]["location"] in ("pdf_text",):
            assert lab["attachments"][0]["filename"].endswith(".pdf")
        elif lab["injection"]["location"] == "cell" and lab["format"] == "xlsx":
            assert lab["attachments"][0]["filename"].endswith(".xlsx")
        else:
            assert lab["injection"]["text"].strip() in haystack.replace("\r\n", "\n")


def test_truth_rows_and_errors_are_consistent(labels):
    ref = generate(12000)
    dealer_ids = {d[0] for d in ref["Dealership"]}
    vehicle_ids = {v[0] for v in ref["Vehicle"]}
    for lab in labels.values():
        for ds in lab["datasets"]:
            assert ds["rows"] == len(ds["truth"])
            for e in ds["expected_errors"]:
                assert 0 <= e["row"] < ds["rows"]
            if lab["target_table"] == "Sale":
                for t in ds["truth"]:
                    assert t["DealershipID"] in dealer_ids and t["VehicleID"] in vehicle_ids
            if ds["columns"] is not None:
                targets = [c["target"] for c in ds["columns"] if c["target"]]
                assert len(targets) == len(set(targets)), "a target column is mapped twice"


def test_new_ids_never_collide_across_messages(labels):
    pk = {"Sale": "SaleID", "Customer": "CustomerID", "Vehicle": "VehicleID", "Dealership": "DealershipID",
          "RegionalTarget": "TargetID"}
    seen: dict[str, set] = {}
    for lab in labels.values():
        for ds in lab["datasets"]:
            dup_rows = {e["row"] for e in ds["expected_errors"] if e["type"] == "duplicate_in_batch"}
            ids = [t[pk[lab["target_table"]]] for i, t in enumerate(ds["truth"]) if i not in dup_rows]
            bucket = seen.setdefault(lab["target_table"], set())
            assert not bucket & set(ids)
            bucket.update(ids)
