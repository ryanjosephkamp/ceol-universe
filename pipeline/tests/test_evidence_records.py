"""The evidence build's checks of its inputs (research/evidence/build_evidence.py):
each set is held to its own meta, and the EOL reproduction is held only
where this build read the input the EOL read."""

from __future__ import annotations

import hashlib
import json

import pytest

from research.evidence import build_evidence as B


def _write(folder, name, body: str) -> str:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(body)
    return hashlib.sha256(body.encode()).hexdigest()


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    mine, eol = tmp_path / "derived", tmp_path / "eol"
    monkeypatch.setattr(B, "DERIVED_DIR", mine)
    monkeypatch.setattr(B, "EOL_DERIVED", eol)
    return mine, eol


def test_a_set_is_held_to_the_sha256s_and_count_its_meta_records(dirs):
    mine, _ = dirs
    exc = _write(mine, "scowl.txt", "o'clock\n")
    plain = _write(mine, "scowl_plain.txt", "apple\nriver\n")
    meta = {"derived_sha256": exc, "plain_sha256": plain, "record_count": 1,
            "plain_az": 2}
    _write(mine, "scowl.meta.json", json.dumps(meta))
    assert B.check_recorded("scowl", {"o'clock", "apple", "river"}) == 3
    with pytest.raises(RuntimeError, match="3 words != recorded 4"):
        _write(mine, "scowl.meta.json", json.dumps({**meta, "plain_az": 3}))
        B.check_recorded("scowl", {"o'clock", "apple", "river"})
    _write(mine, "scowl.meta.json", json.dumps(meta))
    _write(mine, "scowl_plain.txt", "apple\n")
    with pytest.raises(RuntimeError, match="scowl_plain.txt"):
        B.check_recorded("scowl", {"o'clock", "apple", "river"})


def test_the_wiktionary_set_is_held_to_its_count_and_full_list(dirs):
    mine, _ = dirs
    sha = _write(mine, "wiktionary_english.txt", "o'clock\n")
    full = _write(mine, "wiktionary_english_all.txt", "apple\no'clock\n")
    meta = {"derived_sha256": sha, "english_entries_all": 2,
            "english_all_sha256": full}
    _write(mine, "wiktionary_english.meta.json", json.dumps(meta))
    assert B.check_recorded("wiktionary_english", {"o'clock", "apple"}) == 2
    # the same count, other entries
    _write(mine, "wiktionary_english_all.txt", "apple\nriver\n")
    with pytest.raises(RuntimeError, match="wiktionary_english_all.txt"):
        B.check_recorded("wiktionary_english", {"river", "apple"})


def test_a_reproduction_holds_the_full_list_to_the_census_record(dirs):
    mine, _ = dirs
    record = json.loads(B.WIKTIONARY_CENSUS.read_text())
    sha = _write(mine, "wiktionary_english.txt", "o'clock\n")
    _write(mine, "wiktionary_english_all.txt", "apple\n")
    _write(mine, "wiktionary_english.meta.json", json.dumps(
        {"derived_sha256": sha, "english_entries_all": 1}))
    assert record["anchor"]["english_all"]["sha256"] != \
        hashlib.sha256(b"apple\n").hexdigest()
    with pytest.raises(RuntimeError, match="wiktionary_english_all.txt"):
        B.check_recorded("wiktionary_english", {"apple"})


def test_a_screened_set_is_not_the_input_the_eol_read(dirs):
    mine, eol = dirs
    _write(eol, "wiktionary_english.meta.json", json.dumps(
        {"artifact_sha256": "a" * 64}))
    _write(mine, "wiktionary_english.meta.json", json.dumps(
        {"artifact_sha256": "a" * 64, "screens": {
            "maturity": {"pending": 0}, "maintainer": {"keys_left": 0}}}))
    assert B.same_input("wiktionary_english")
    _write(mine, "wiktionary_english.meta.json", json.dumps(
        {"artifact_sha256": "a" * 64, "screens": {
            "maturity": {"pending": 3}, "maintainer": {"keys_left": 0}}}))
    assert not B.same_input("wiktionary_english")


def test_the_reproduction_is_held_only_on_the_input_the_eol_read(dirs):
    mine, eol = dirs
    _write(eol, "hunspell_en_US.meta.json", json.dumps(
        {"artifact_sha256": "a" * 64, "aff_sha256": "b" * 64}))
    _write(mine, "hunspell_en_US.meta.json", json.dumps(
        {"artifact_sha256": "a" * 64, "aff_sha256": "b" * 64}))
    assert B.same_input("hunspell_en_US")
    # a later dictionary: another .aff is another input
    _write(mine, "hunspell_en_US.meta.json", json.dumps(
        {"artifact_sha256": "a" * 64, "aff_sha256": "c" * 64}))
    assert not B.same_input("hunspell_en_US")
    # a meta that is absent, or names no artifact, is not a difference
    with pytest.raises(RuntimeError, match="no meta"):
        B.same_input("wordnet")
    _write(mine, "hunspell_en_US.meta.json", json.dumps({"aff_sha256": "b" * 64}))
    with pytest.raises(RuntimeError, match="no artifact_sha256"):
        B.same_input("hunspell_en_US")


def test_an_own_list_is_comparable_when_it_is_the_list_the_eol_derived(dirs):
    _, eol = dirs
    sha = _write(eol, "enable1.txt", "apple\n")
    # a checkpoint's own meta, naming the OpenList's derived sha256
    mine = {"derived_sha256": sha, "derived_by": "checkpoint.derive"}
    _write(eol, "enable1.meta.json", json.dumps(
        {**mine, "openlist_derived_sha256": sha}))
    assert B.same_input("enable1")
    _write(eol, "enable1.meta.json", json.dumps(
        {**mine, "openlist_derived_sha256": "d" * 64}))
    assert not B.same_input("enable1")
    # a checkpoint's meta that names no OpenList list is never its own
    for absent in ({**mine, "openlist_derived_sha256": None}, mine):
        _write(eol, "enable1.meta.json", json.dumps(absent))
        with pytest.raises(RuntimeError, match="openlist_derived_sha256"):
            B.same_input("enable1")
    # the OpenList's own meta
    _write(eol, "enable1.meta.json", json.dumps({"derived_sha256": sha}))
    assert B.same_input("enable1")
