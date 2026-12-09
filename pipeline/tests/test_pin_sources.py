"""The versions a build names (research/pin_sources.py): the registry's pin of
November 14, 2026 without a checkpoint's record, the checkpoint's own with
one; and the record step 4 writes (checkpoint/steps.py)."""

from __future__ import annotations

import datetime as dt
import json

import pytest

from research import pin_sources as P


def test_without_a_record_the_values_are_the_pin_of_november_14(tmp_path):
    absent = tmp_path / "pin_sources.json"
    assert P.checkpoint(absent) is None
    assert P.version("scowl", absent) == "2020.12.07"
    assert P.run_date("wiktionary_english", absent) == dt.date(2026, 8, 1)
    assert P.pinned_file("scowl", path=absent)["name"] == "scowl-2020.12.07.tar.gz"
    # a withheld source is never in the public record
    assert "web2" not in P.record(absent)["sources"]


def test_a_checkpoint_s_record_names_its_own_versions(tmp_path):
    path = tmp_path / "pin_sources.json"
    path.write_text(json.dumps({"checkpoint": "2027-08-01", "sources": {
        "wiktionary_english": {"version": "20270701", "files": [
            {"name": "enwiktionary-20270701-pages-articles.xml.bz2",
             "sha256": "ab" * 32, "role": None}]}}}))
    assert P.checkpoint(path) == dt.date(2027, 8, 1)
    assert P.month_year(P.run_date("wiktionary_english", path)) == "July 2027"
    assert P.pinned_file("wiktionary_english", path=path)["sha256"] == "ab" * 32
    with pytest.raises(KeyError, match="no version of scowl"):
        P.version("scowl", path)


def test_dates_are_written_the_us_way():
    assert P.us_date(dt.date(2020, 12, 7)) == "December 7, 2020"
    assert P.month_year(dt.date(2026, 8, 1)) == "August 2026"


def test_a_version_that_is_not_a_run_date_is_refused(tmp_path):
    path = tmp_path / "pin_sources.json"
    path.write_text(json.dumps({"checkpoint": "2027-08-01", "sources": {
        "wiktionary_english": {"version": "export-7", "files": []}}}))
    with pytest.raises(ValueError, match="not a run date"):
        P.run_date("wiktionary_english", path)


def test_step_4_records_the_versions_and_files_the_cut_read(tmp_path):
    from checkpoint import steps as S
    from checkpoint.layout import Checkpoint, write_json
    from checkpoint.registry import Pin, PinFile, Registry, Source

    def source(sid, status, version):
        return Source(id=sid, name=sid, kind="panel", family=sid, status=status,
                      cadence="yearly", resolve="pypi", license="x",
                      pins=[Pin(version=version, retrieved=dt.date(2026, 8, 20),
                                release_date=dt.date(2026, 8, 4),
                                files=(PinFile(name=f"{sid}-{version}.txt", bytes=1,
                                               sha256="0" * 64),))])
    reg = Registry(sources={s.id: s for s in (
        source("held", "active", "1"), source("moved", "active", "1"),
        source("hidden", "withheld", "1"))}, private_loaded=True)
    ck = Checkpoint(tmp_path, dt.date(2027, 8, 1))
    ck.dir.mkdir(parents=True)
    write_json(ck.path("resolved.json"), {"sources": [
        {"source": "held", "version": "1", "unchanged": True},
        {"source": "moved", "version": "2", "release_date": "2027-07-02"},
        {"source": "hidden", "version": "2"}]})
    write_json(ck.path("fetch.json"), {"files": [
        {"source": "moved", "version": "2", "retrieved": "2027-08-01",
         "name": "moved-2.txt", "role": None, "sha256": "1" * 64},
        {"source": "hidden", "version": "2", "retrieved": "2027-08-01",
         "name": "hidden-2.txt", "role": None, "sha256": "2" * 64}]})
    ctx = S.Context(ckpt=ck, mode="run", registry=reg, log=lambda *_: None)
    rec = S.pin_sources_record(ctx)
    assert rec["checkpoint"] == "2027-08-01"
    assert set(rec["sources"]) == {"held", "moved"}
    assert rec["sources"]["held"] == {
        "version": "1", "release_date": "2026-08-04", "retrieved": "2026-08-20",
        "files": [{"name": "held-1.txt", "sha256": "0" * 64, "role": None}]}
    assert rec["sources"]["moved"] == {
        "version": "2", "release_date": "2027-07-02", "retrieved": "2027-08-01",
        "files": [{"name": "moved-2.txt", "sha256": "1" * 64, "role": None}]}


def test_an_own_list_gets_a_meta_naming_the_list_it_stands_in_for(tmp_path):
    from checkpoint.derive import derive_word_list
    raw = tmp_path / "raw.txt"
    raw.write_text("Apple x\nriver\nnot-a-word\n")
    openlist = tmp_path / "openlist.meta.json"
    openlist.write_text(json.dumps({"derived_sha256": "f" * 64}))
    out = tmp_path / "derived" / "enable1.txt"
    out.parent.mkdir()
    (out.parent / "enable1.meta.json").symlink_to(openlist)   # a stand-in link
    got = derive_word_list(raw, out, openlist)
    meta = json.loads((out.parent / "enable1.meta.json").read_text())
    assert not (out.parent / "enable1.meta.json").is_symlink()
    assert meta["record_count"] == got["record_count"] == 2
    assert meta["derived_sha256"] == got["derived_sha256"]
    assert meta["openlist_derived_sha256"] == "f" * 64
    assert json.loads(openlist.read_text()) == {"derived_sha256": "f" * 64}
