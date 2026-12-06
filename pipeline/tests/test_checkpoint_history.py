"""The listing history (checkpoint/history.py): the backfill, appended
checkpoints, its invariants, the computed views, and the public projection
that never carries a withheld source or a row the public version lacks."""

from __future__ import annotations

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from checkpoint import history as H

V1 = {"panel_a": "2026-08", "panel_b": "1.0", "held": "x"}
V2 = {"panel_a": "2027-02", "panel_b": "1.0", "held": "x"}


def _first():
    now = {"panel_a": {"apple", "river"}, "panel_b": {"apple"}, "held": {"stone"}}
    return H.backfill(now, V1, "2026-11-14")


def test_the_backfill_opens_every_listing_flagged_as_the_first():
    h = _first()
    H.check_invariants(h)
    assert len(h) == 4
    assert set(h["event"].to_pylist()) == {"opened"}
    assert all(h["first_checkpoint"].to_pylist())
    assert H.open_listings(h) == {"panel_a": {"apple", "river"},
                                  "panel_b": {"apple"}, "held": {"stone"}}


def test_a_checkpoint_appends_opened_and_closed_events_only():
    old = _first()
    now = {"panel_a": {"apple", "lantern"}, "panel_b": {"apple"}}
    new = H.append(old, now, V2, "2027-02-01")
    H.check_invariants(new, old)
    tail = new.slice(len(old)).to_pylist()
    assert tail == [
        {"word": "lantern", "source_id": "panel_a", "source_version": "2027-02",
         "checkpoint": "2027-02-01", "event": "opened", "first_checkpoint": False},
        {"word": "river", "source_id": "panel_a", "source_version": "2027-02",
         "checkpoint": "2027-02-01", "event": "closed", "first_checkpoint": False},
    ]
    # `held` was not measured at this checkpoint, so nothing of it changed
    assert H.open_listings(new)["held"] == {"stone"}


def test_a_closed_listing_reopens_with_a_new_event():
    h = H.append(_first(), {"panel_a": {"apple"}}, V2, "2027-02-01",
                 sources_measured={"panel_a"})
    h = H.append(h, {"panel_a": {"apple", "river"}}, V2, "2027-08-01",
                 sources_measured={"panel_a"})
    H.check_invariants(h)
    v = H.views(h, "river", "panel_a")
    assert v["listed_now"] and v["first_observed"] == "2026-11-14"
    assert v["observed_from_first_checkpoint"]


def test_the_views_are_computed_from_the_events():
    h = H.append(_first(), {"panel_a": {"apple"}}, V2, "2027-02-01",
                 sources_measured={"panel_a"})
    v = H.views(h, "river", "panel_a")
    assert v == {"ever_observed": True, "listed_now": False,
                 "first_observed": "2026-11-14", "last_observed": "2026-11-14",
                 "observed_from_first_checkpoint": True}
    assert H.views(h, "lantern", "panel_a")["ever_observed"] is False
    assert H.counts(h, "2027-02-01") == {"panel_a": {"opened": 0, "closed": 1}}


def test_a_new_source_opens_its_listings_as_its_first_checkpoint():
    h = H.append(_first(), {"panel_c": {"apple"}}, {"panel_c": "1"}, "2027-02-01")
    row = h.slice(len(h) - 1).to_pylist()[0]
    assert row["source_id"] == "panel_c" and row["first_checkpoint"] is True


def test_the_invariants_refuse_a_changed_row_or_events_out_of_turn():
    old = _first()
    new = H.append(old, {"panel_a": {"apple"}}, V2, "2027-02-01",
                   sources_measured={"panel_a"})
    edited = new.set_column(2, "source_version",
                            pa.array(["edited"] * len(new), pa.string()))
    with pytest.raises(H.HistoryError, match="changed or removed"):
        H.check_invariants(edited, old)
    with pytest.raises(H.HistoryError, match="changed or removed"):
        H.check_invariants(new.slice(1), old)
    twice = pa.concat_tables([old, old])
    with pytest.raises(H.HistoryError, match="alternate"):
        H.check_invariants(twice)
    closed_first = H._table([("apple", "panel_a", "1", "c", "closed", True)])
    with pytest.raises(H.HistoryError, match="alternate"):
        H.check_invariants(closed_first)
    no_version = H._table([("apple", "panel_a", "", "c", "opened", True)])
    with pytest.raises(H.HistoryError, match="version"):
        H.check_invariants(no_version)


def test_a_checkpoint_is_appended_once():
    with pytest.raises(H.HistoryError, match="already"):
        H.append(_first(), {"panel_a": set()}, V1, "2026-11-14")


def test_the_public_projection_keeps_published_sources_and_shipped_rows():
    h = _first()
    public = H.public_projection(h, {"panel_a", "panel_b"},
                                 pa.array(["apple", "stone"]))
    assert set(public["source_id"].to_pylist()) == {"panel_a", "panel_b"}
    assert set(public["word"].to_pylist()) == {"apple"}
    withheld = H.split_withheld(h, {"held"})
    assert withheld["word"].to_pylist() == ["stone"]


def test_the_history_writes_the_same_bytes_twice(tmp_path):
    a = H.write(_first(), tmp_path / "a.parquet")
    b = H.write(_first(), tmp_path / "b.parquet")
    assert a.read_bytes() == b.read_bytes()
    assert pq.read_table(a).equals(_first())


def test_a_checkpoint_with_no_events_still_counts_as_an_observation():
    h = H.append(_first(), {"panel_a": {"apple", "river"}}, V2, "2027-08-01",
                 sources_measured={"panel_a"})
    assert H.counts(h, "2027-08-01") == {}
    assert H.checkpoints_of(h) == ["2026-11-14", "2027-08-01"]
    assert H.views(h, "river", "panel_a")["last_observed"] == "2027-08-01"
    # and it may not be appended twice, or out of order
    with pytest.raises(H.HistoryError):
        H.append(h, {"panel_a": {"apple"}}, V2, "2027-08-01")
    with pytest.raises(H.HistoryError):
        H.append(h, {"panel_a": {"apple"}}, V2, "2027-02-01")


def test_a_new_cut_never_backfills(tmp_path):
    import datetime as dt
    from types import SimpleNamespace
    from checkpoint.layout import Checkpoint
    ctx = SimpleNamespace(mode="run", previous_history=None,
                          previous_pin=tmp_path, registry=None,
                          ckpt=Checkpoint(tmp_path, dt.date(2027, 8, 1)))
    with pytest.raises(H.HistoryError, match="previous listing history"):
        H.checkpoint_history(ctx, SimpleNamespace(data=tmp_path))
