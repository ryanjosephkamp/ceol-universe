"""The change log draft and REVIEW.md (checkpoint/render.py) hold counts and
the published sources' ids only: a withheld source is one count, never a
name or a version."""

from __future__ import annotations

import datetime as dt
import json

from checkpoint import render as R
from checkpoint.layout import Checkpoint, write_json
from checkpoint.registry import Registry, Source
from checkpoint.steps import Context


def _source(sid: str, status: str) -> Source:
    return Source(id=sid, name=sid, kind="panel", family=sid, status=status,
                  cadence="yearly", resolve="frozen", license="x")


def _ctx(tmp_path, mode: str = "run") -> Context:
    reg = Registry(sources={s.id: s for s in (
        _source("open_panel", "active"), _source("other_panel", "frozen"),
        _source("hidden_list", "withheld"), _source("hidden_two", "withheld"))},
        private_loaded=True)
    ck = Checkpoint(tmp_path, dt.date(2027, 8, 1))
    ck.dir.mkdir(parents=True)
    write_json(ck.path("history.json"), {
        "checkpoint": "2027-08-01", "rows": 9,
        "counts": {"open_panel": {"opened": 3, "closed": 1},
                   "hidden_list": {"opened": 7, "closed": 2}},
        "versions": {"open_panel": "2027-07", "hidden_list": "ed-2027",
                     "hidden_two": "ed-2"}})
    write_json(ck.path("screens.json"), {
        "applied": True, "english_keys": 5, "kept": 4,
        "maturity": {"months": 6, "earlier": "the dump of 20270101",
                     "open_from": "the previous listing history", "pending": 1},
        "maintainer": {"rule": "exclude", "pages": 1, "keys_left": 1}})
    return Context(ckpt=ck, mode=mode, registry=reg, log=lambda *_: None)


def test_the_documents_name_no_withheld_source(tmp_path):
    ctx = _ctx(tmp_path)
    # a withheld source that moved, as a misconfigured resolver would report
    write_json(ctx.ckpt.path("resolved.json"), {"sources": [
        {"source": "open_panel", "version": "2027-07", "files": [{}]},
        {"source": "hidden_list", "version": "ed-2027", "files": [{}]}]})
    write_json(ctx.ckpt.path("changes.json"), {
        "sets": {"hidden_list.txt": {"before": 1, "now": 2}},
        "versions": {"open_panel": {"before": "2026-07", "now": "2027-07"},
                     "hidden_list": {"before": "ed-2", "now": "ed-2027"}},
        "candidates": 0})
    paths = R.render_all(ctx)
    text = "".join(p.read_text() for p in paths)
    for secret in ("hidden_list", "hidden_two", "ed-2027", "ed-2"):
        assert secret not in text
    assert "Read open_panel's license for version 2027-07" in text
    assert "| open_panel | 2027-07 | 3 | 1 |" in text
    assert "The 2 withheld sources' listings are recorded privately" in text
    assert "- open_panel: version 2026-07 at the previous pin, 2027-07 now." in text
    assert "- 1 withheld source(s) at a new version." in text
    assert "- 1 derived set(s) differ" in text
    assert "Name the version this checkpoint's release becomes" in text


def test_the_review_lists_what_needs_a_person(tmp_path):
    ctx = _ctx(tmp_path)
    write_json(ctx.ckpt.path("measure.json"), {"candidates": 12})
    needs = R.needs_person(ctx)
    joined = json.dumps(needs)
    assert "wiktionary_maintainer.tsv" in joined
    assert "12 candidate strings" in joined
    assert "publishes nothing" in joined


def test_the_documents_name_no_folder(tmp_path):
    # two reproductions in two folders write the same bytes
    ctx = _ctx(tmp_path)
    text = "".join(p.read_text() for p in R.render_all(ctx))
    assert str(tmp_path) not in text


def test_a_cut_drafts_its_new_pins_apart_from_the_withheld_ones(tmp_path):
    ctx = _ctx(tmp_path)
    write_json(ctx.ckpt.path("resolved.json"), {"sources": [
        {"source": "open_panel", "version": "2027-07",
         "release_date": "2027-07-02", "files": [{}]},
        {"source": "other_panel", "version": "1", "unchanged": True},
        {"source": "hidden_list", "version": "ed-2027", "files": [{}]}]})
    f = {"bytes": 3, "role": None, "provider_checksum": None, "url": "u",
         "retrieved": "2027-08-01"}
    write_json(ctx.ckpt.path("fetch.json"), {"files": [
        {**f, "source": "open_panel", "version": "2027-07", "name": "open.txt",
         "sha256": "1" * 64, "archive_path": "open/2027-07/open.txt"},
        {**f, "source": "other_panel", "version": "1", "name": "other.txt",
         "sha256": "2" * 64},
        {**f, "source": "hidden_list", "version": "ed-2027", "name": "h.txt",
         "sha256": "3" * 64, "archive_path": "hidden/h.txt"}]})
    write_json(ctx.ckpt.path("done", "03-archive.json"),
               {"finished": "2027-08-01T12:00:00+00:00"})
    paths = R.render_all(ctx)
    public = ctx.ckpt.path("REGISTRY.draft.toml").read_text()
    private = ctx.ckpt.path("private", "withheld.draft.toml").read_text()
    assert '# open_panel\n[[source.pin]]\nversion = "2027-07"' in public
    assert "archived = 2027-08-01" in public
    assert "checkpoint = 2027-08-01" in public
    assert "other_panel" not in public
    for secret in ("hidden", "ed-2027", "h.txt"):
        assert secret not in public
    assert '# hidden_list\n[[source.pin]]\nversion = "ed-2027"' in private
    assert ctx.ckpt.path("private", "withheld.draft.toml") in paths
    review = ctx.ckpt.path("REVIEW.md").read_text()
    assert "Append the new pins in REGISTRY.draft.toml" in review


def test_a_license_action_names_only_a_published_source(tmp_path):
    ctx = _ctx(tmp_path)
    write_json(ctx.ckpt.path("resolved.json"), {"sources": [
        {"source": "not_in_registry", "version": "v9", "files": [{}]}]})
    assert "not_in_registry" not in json.dumps(R.needs_person(ctx))


def test_a_row_whose_public_status_moves_stops_for_a_person(tmp_path):
    import dataclasses
    import pyarrow as pa
    import pyarrow.parquet as pq
    ctx = _ctx(tmp_path)
    prev = tmp_path / "previous"
    (prev / "release").mkdir(parents=True)
    ctx = dataclasses.replace(ctx, previous_pin=prev)
    now = ctx.ws.data / "release"
    now.mkdir(parents=True)
    name = "ceol-universe-v1.0.held-back.parquet"

    def held(folder, words):
        pq.write_table(pa.table({"word": words}), folder / name)

    held(prev / "release", ["aa", "bb"])
    held(now, ["aa", "bb"])
    assert R.held_back_moves(ctx) == {}
    assert not any("held back" in i for i in R.needs_person(ctx)["items"])
    held(now, ["aa", "cc", "dd"])
    assert R.held_back_moves(ctx) == {
        "v1.0": {"newly held back": 2, "newly shipped": 1}}
    item = next(i for i in R.needs_person(ctx)["items"] if "held back" in i)
    assert item.startswith("v1.0: 2 row(s)") and "cc" not in item
