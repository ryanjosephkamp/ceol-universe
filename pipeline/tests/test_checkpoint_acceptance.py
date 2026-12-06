"""The acceptance and determinism tests of the checkpoint command (PLAN §7),
read from the reproductions on this machine.

`python3 -m checkpoint reproduce` rebuilds the pin of November 14, 2026 from
its archived inputs and writes ASSERT.json. These tests do not take that
report's word: every sha256 the committed records name (the census, the
space census, the evidence, the carried Google Books aggregate, the 5
layers, both releases, and the open subset) is read here from the records themselves, and each must be the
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
    """What the committed records name, read from them here: the name of
    the check that must hold each file -> its sha256. Two records that
    name one file must agree."""
    out: dict[str, str] = {}

    def put(name: str, sha: str) -> None:
        assert out.setdefault(name, sha) == sha, f"{name}: 2 records disagree"

    census = _record("reference/research/census/census.json")
    for sid, src in census["sources"].items():
        if "derived_sha256" in src:
            put(f"derived/{sid}.txt", src["derived_sha256"])
    wk = _record("reference/research/space_census/wiktionary_census.json")
    put("derived/wiktionary_english_all.txt", wk["anchor"]["english_all"]["sha256"])
    put("derived/wiktionary_english.txt", wk["anchor"]["exceptions"]["sha256"])
    put("derived/wiktionary_english_nouns.txt", wk["anchor"]["nouns"]["sha256"])
    put("space_census/wiktionary_spaced.jsonl", wk["spaced_jsonl_sha256"])
    wn = _record("reference/research/space_census/wordnet_census.json")
    put("derived/wordnet.txt", wn["anchor"]["exception_sha256"])
    put("derived/wordnet_plain.txt", wn["anchor"]["plain_sha256"])
    put("space_census/wordnet_spaced.jsonl", wn["spaced_jsonl_sha256"])
    rec, keys = EVIDENCE_RECORD
    evidence = _record(rec)
    put("evidence.parquet", _dig(evidence, keys))
    put("wordnet_beyond_frame.txt",
        evidence["artifacts"]["wordnet_beyond_frame_sha256"])
    gb = _record("pipeline/research/features/features_manifest.json")["gb"]
    put(f"carried/{gb['aggregate']}", gb["aggregate_sha256"])
    for name, _module, rec, keys in LAYERS:
        put(name, _dig(_record(rec), keys))
    for version in ("v2.1", "v1.0"):
        record = _record(f"pipeline/research/release/release_{version}.json")
        for f in record["files"] + record.get("documents", []):
            put(f"release {version}/{f['path']}", f["sha256"])
    record = _record("pipeline/research/release/open_subset_v1.0.json")
    for c in record["configs"]:
        put(f"open/{c['path']}", c["sha256"])
    for name, doc in record["documents"].items():
        put(f"open/{name}", doc["sha256"])
    return out


def _inside(path: str, folder: Path) -> bool:
    return Path(path).resolve().is_relative_to(folder.resolve())


def test_the_reproduction_rebuilds_the_pin_byte_for_byte():
    result = _assert(FIRST)
    bad = [c for c in result["checks"] if c["status"] != "match"]
    assert result["reproduced"] and not bad, bad
    by_name = {c["name"]: c for c in result["checks"]}
    # each file a committed record names: checked under its own name, in
    # this reproduction, and hashed again now against the record itself
    for name, sha in sorted(required_hashes().items()):
        assert name in by_name, f"{name}: not checked"
        path = by_name[name]["path"]
        assert _inside(path, FIRST), name
        assert sha256_file(Path(path)) == sha, name
    # and every other file the report checked, hashed again now
    for c in result["checks"]:
        assert _inside(c["path"], FIRST), c["name"]
        assert sha256_file(Path(c["path"])) == c["expected"], c["name"]


def test_two_reproductions_write_the_same_files():
    first, second = _assert(FIRST), _assert(SECOND)
    assert second["reproduced"], [c for c in second["checks"]
                                  if c["status"] != "match"]
    a = {c["name"]: c["path"] for c in first["checks"]}
    b = {c["name"]: c["path"] for c in second["checks"]}
    assert set(a) == set(b)
    for name in sorted(a):
        assert _inside(a[name], FIRST) and _inside(b[name], SECOND), name
        assert sha256_file(Path(a[name])) == sha256_file(Path(b[name])), name
    # and the files no record names: the history and the documents
    for rel in ("private/listing_history.parquet",
                "private/listing_history_withheld.parquet",
                "history/listing_history.parquet", "CHANGELOG.draft.md",
                "REVIEW.md", "NEEDS_PERSON.json"):
        assert sha256_file(FIRST / rel) == sha256_file(SECOND / rel), rel
