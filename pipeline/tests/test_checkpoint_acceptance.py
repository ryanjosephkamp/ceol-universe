"""The acceptance and determinism tests of the checkpoint command (PLAN §7),
read from the reproductions on this machine.

`python3 -m checkpoint reproduce` rebuilds the pin of November 14, 2026 from
its archived inputs and writes ASSERT.json. These tests do not take that
report's word: every sha256 the committed records name (the census, the
space census, the evidence, the 5 layers, both releases, and the open
subset) is read here from the records themselves, and each must be the
sha256 of a rebuilt file, hashed again now. A second reproduction
(`--name reproduce-2`) must reproduce too and write the same bytes for every
file both list. CI has neither, so these skip there."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from checkpoint.layout import sha256_file
from checkpoint.steps import EVIDENCE_RECORD, LAYERS

ROOT = Path(os.environ.get("CEOL_CHECKPOINTS", "/nonexistent"))
FIRST, SECOND = ROOT / "reproduce", ROOT / "reproduce-2"
REPO = Path(__file__).resolve().parents[2]


def _assert(folder: Path) -> dict:
    path = folder / "ASSERT.json"
    if not path.exists():
        pytest.skip(f"no reproduction in {folder} (CEOL_CHECKPOINTS)")
    return json.loads(path.read_text())


def _record(rel: str) -> dict:
    return json.loads((REPO / rel).read_text(encoding="utf-8"))


def _dig(d, keys):
    for k in keys:
        d = d[k]
    return d


def required_hashes() -> dict[str, str]:
    """What the committed records name, read from them here: label ->
    sha256."""
    out = {}
    census = _record("reference/research/census/census.json")
    for sid, src in census["sources"].items():
        if "derived_sha256" in src:
            out[f"census {sid}"] = src["derived_sha256"]
    wk = _record("reference/research/space_census/wiktionary_census.json")
    for key in ("english_all", "exceptions", "nouns"):
        out[f"wiktionary anchor {key}"] = wk["anchor"][key]["sha256"]
    out["wiktionary spaced census"] = wk["spaced_jsonl_sha256"]
    wn = _record("reference/research/space_census/wordnet_census.json")
    out["wordnet anchor exceptions"] = wn["anchor"]["exception_sha256"]
    out["wordnet anchor plain"] = wn["anchor"]["plain_sha256"]
    out["wordnet spaced census"] = wn["spaced_jsonl_sha256"]
    rec, keys = EVIDENCE_RECORD
    evidence = _record(rec)
    out["evidence"] = _dig(evidence, keys)
    out["wordnet beyond frame"] = evidence["artifacts"]["wordnet_beyond_frame_sha256"]
    for name, _module, rec, keys in LAYERS:
        out[f"layer {name}"] = _dig(_record(rec), keys)
    for version in ("v2.1", "v1.0"):
        record = _record(f"pipeline/research/release/release_{version}.json")
        for f in record["files"] + record.get("documents", []):
            out[f"release {version}/{f['path']}"] = f["sha256"]
    record = _record("pipeline/research/release/open_subset_v1.0.json")
    for c in record["configs"]:
        out[f"open/{c['path']}"] = c["sha256"]
    for name, doc in record["documents"].items():
        out[f"open/{name}"] = doc["sha256"]
    return out


def test_the_reproduction_rebuilds_the_pin_byte_for_byte():
    result = _assert(FIRST)
    bad = [c for c in result["checks"] if c["status"] != "match"]
    assert result["reproduced"] and not bad, bad
    # every file the report checked, hashed again now
    rebuilt = {}
    for c in result["checks"]:
        got = sha256_file(Path(c["path"]))
        assert got == c["expected"], c["name"]
        assert Path(c["path"]).resolve().is_relative_to(FIRST.resolve()), c["name"]
        rebuilt[got] = c["name"]
    # and every sha256 the committed records name is among them
    missing = {label: sha for label, sha in required_hashes().items()
               if sha not in rebuilt}
    assert not missing, sorted(missing)


def test_two_reproductions_write_the_same_files():
    first, second = _assert(FIRST), _assert(SECOND)
    assert second["reproduced"], [c for c in second["checks"]
                                  if c["status"] != "match"]
    a = {c["name"]: Path(c["path"]) for c in first["checks"]}
    b = {c["name"]: Path(c["path"]) for c in second["checks"]}
    assert set(a) == set(b)
    for name in sorted(a):
        assert sha256_file(a[name]) == sha256_file(b[name]), name
    # and the files no record names: the history and the change log
    for rel in ("private/listing_history.parquet",
                "private/listing_history_withheld.parquet",
                "history/listing_history.parquet", "CHANGELOG.draft.md"):
        assert sha256_file(FIRST / rel) == sha256_file(SECOND / rel), rel
