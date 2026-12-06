"""The acceptance and determinism tests of the checkpoint command (PLAN §7),
read from the reproductions' own records where they are on this machine.

`python3 -m checkpoint reproduce` rebuilds the pin of November 14, 2026 from
its archived inputs and writes ASSERT.json, which holds every derived set,
layer, and release file to the sha256 its record names. A second
reproduction (`--name reproduce-2`) must write the same files. CI has
neither, so these skip there."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from checkpoint.layout import sha256_file

ROOT = Path(os.environ.get("CEOL_CHECKPOINTS", "/nonexistent"))
FIRST, SECOND = ROOT / "reproduce", ROOT / "reproduce-2"


def _assert(folder: Path) -> dict:
    path = folder / "ASSERT.json"
    if not path.exists():
        pytest.skip(f"no reproduction in {folder} (CEOL_CHECKPOINTS)")
    return json.loads(path.read_text())


def test_the_reproduction_rebuilds_the_pin_byte_for_byte():
    result = _assert(FIRST)
    bad = [c for c in result["checks"] if c["status"] != "match"]
    assert result["reproduced"] and not bad, bad
    # the files themselves, hashed again now, not the record of the run
    for c in result["checks"]:
        assert sha256_file(Path(c["path"])) == c["expected"], c["name"]
    names = {c["name"] for c in result["checks"]}
    assert "evidence.parquet" in names and "universe.parquet" in names
    assert any(n.startswith("release v2.1/") for n in names)
    assert any(n.startswith("open/") for n in names)


def test_two_reproductions_write_the_same_files():
    _assert(FIRST)
    _assert(SECOND)
    for rel in ("data/evidence.parquet", "data/universe_v2.parquet",
                "private/listing_history.parquet",
                "history/listing_history.parquet", "CHANGELOG.draft.md"):
        assert sha256_file(FIRST / rel) == sha256_file(SECOND / rel), rel
    for release in ("ceol-universe-v2.1", "ceol-universe-v1.0"):
        a = sorted((FIRST / "data" / "release" / release).iterdir())
        b = sorted((SECOND / "data" / "release" / release).iterdir())
        assert [p.name for p in a] == [p.name for p in b]
        for x, y in zip(a, b):
            assert sha256_file(x) == sha256_file(y), x.name
