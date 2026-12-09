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
    ctx = S.Context(ckpt=ck, mode="run", registry=reg, log=lambda *_: None,
                    previous_pin=tmp_path / "previous")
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


def test_the_spaced_rows_are_the_previous_pin_s_run(tmp_path):
    absent = tmp_path / "pin_sources.json"
    nov14 = P.spaced_rows(absent)
    assert nov14 == {"version": "20260801",
                     "sha256": P.pinned_file("wiktionary_english",
                                             path=absent)["sha256"]}
    path = tmp_path / "cut.json"
    path.write_text(json.dumps({"checkpoint": "2026-12-05", "sources": {
        "wiktionary_english": {"version": "20261201", "spaced_rows": nov14,
                               "files": [{"name": "d", "sha256": "ab" * 32,
                                          "role": None}]}}}))
    assert P.spaced_run_date(path) == dt.date(2026, 8, 1)
    assert P.run_date("wiktionary_english", path) == dt.date(2026, 12, 1)


def test_the_notices_name_the_run_of_the_spaced_rows_apart(tmp_path, monkeypatch):
    from research.release import notices as N
    from research.release import open_subset as O
    record = P.record(tmp_path / "absent.json")
    spaced = P.spaced_rows(tmp_path / "absent.json")
    for sid in ("wiktionary_english", "wiktionary_titles"):
        record["sources"][sid]["version"] = "20261201"
    record["sources"]["wiktionary_english"]["files"][0]["sha256"] = "ab" * 32
    record["sources"]["wiktionary_english"]["spaced_rows"] = spaced
    record["checkpoint"] = "2026-12-05"
    path = tmp_path / "pin_sources.json"
    path.write_text(json.dumps(record))
    monkeypatch.setattr(P, "RECORD", path)
    lead = N.wiktionary_lead()
    assert "`wikt_title_any` are derived from the English Wiktionary's " \
           "pages-articles dump and all-titles list of the run of December 1, " \
           "2026, and the fields `wk_proper_noun` and `wk_flags`, and the " \
           "listing of the spaced rows, from its pages-articles dump of the " \
           "run of August 1, 2026 (" in lead
    wk = O.notice_sections()[0]
    assert wk["lead"] == lead
    assert f"dump of December 2026 (the file with sha256 `{'ab' * 32}`)" in wk["new"]
    assert f"dump of August 2026 (the file with sha256 `{spaced['sha256']}`;" in wk["new"]
    assert O.wiktionary_dumps() == ("the Wikimedia pages-articles dumps of "
                                    "December 2026, and of August 2026 for the "
                                    "multiword rows")
    assert O.built_on() == "2026-12-05"


def test_step_4_records_the_run_of_the_carried_spaced_rows(tmp_path):
    from checkpoint import steps as S
    from checkpoint.layout import Checkpoint
    ck = Checkpoint(tmp_path, dt.date(2026, 12, 5))
    ctx = S.Context(ckpt=ck, mode="run", registry=None, log=lambda *_: None,
                    previous_pin=tmp_path / "previous")
    # a previous pin without a record of its own is the pin of November 14
    assert S.previous_spaced_rows(ctx)["version"] == "20260801"
    (tmp_path / "previous").mkdir()
    (tmp_path / "previous" / "pin_sources.json").write_text(json.dumps({
        "checkpoint": "2027-06-01", "sources": {"wiktionary_english": {
            "version": "20270501", "files": [],
            "spaced_rows": {"version": "20260801", "sha256": "cd" * 32}}}}))
    assert S.previous_spaced_rows(ctx) == {"version": "20260801",
                                           "sha256": "cd" * 32}


def test_a_content_file_export_is_left_to_a_person(tmp_path):
    path = tmp_path / "pin_sources.json"
    path.write_text(json.dumps({"checkpoint": "2027-08-01", "sources": {
        "wiktionary_english": {"version": "20270701", "files": [
            {"name": "SHA256SUMS", "sha256": "ab" * 32, "role": "sha256sums"},
            {"name": "part-1", "sha256": "cd" * 32, "role": "part"}]}}}))
    with pytest.raises(ValueError, match="Content File Export"):
        P.wiktionary_dump(path)


def test_two_runs_of_one_month_are_told_apart_on_the_card(tmp_path, monkeypatch):
    from research.release import open_subset as O
    record = P.record(tmp_path / "absent.json")
    spaced = P.spaced_rows(tmp_path / "absent.json")
    record["sources"]["wiktionary_english"]["version"] = "20260820"
    record["sources"]["wiktionary_english"]["files"][0]["sha256"] = "ab" * 32
    record["sources"]["wiktionary_english"]["spaced_rows"] = spaced
    path = tmp_path / "pin_sources.json"
    path.write_text(json.dumps(record))
    monkeypatch.setattr(P, "RECORD", path)
    assert O.wiktionary_dumps() == ("the Wikimedia pages-articles dumps of "
                                    "August 20, 2026, and of August 1, 2026 "
                                    "for the multiword rows")


def test_scowl_s_notices_come_only_from_an_archive_whose_texts_were_read(
        tmp_path, monkeypatch):
    from research.release import notices as N
    record = P.record(tmp_path / "absent.json")
    record["sources"]["scowl"]["version"] = "2026.01.01"
    record["sources"]["scowl"]["files"][0]["sha256"] = "ab" * 32
    path = tmp_path / "pin_sources.json"
    path.write_text(json.dumps(record))
    monkeypatch.setattr(P, "RECORD", path)
    with pytest.raises(SystemExit, match="SCOWL 2026.01.01: no license text"):
        N.scowl_tar()
