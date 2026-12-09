"""The listing history (docs/UPKEEP.md §4; PLAN §3).

An append-only table in long form, one row per event:

    word, source_id, source_version, checkpoint, event, first_checkpoint

`event` is `opened` or `closed`. The backfill opens every listing of the
first pin at that pin's version with `first_checkpoint` true, so that the
absence of earlier events is not read as an absence of listing. Each later
checkpoint appends an `opened` event for a listing it finds that is not open,
and a `closed` event, naming the version that stopped listing the string,
for an open listing it no longer finds. Nothing is ever changed or removed.

"First observed", "last observed", "ever observed", and "listed now" are
computed from the events (`views`), never stored. The file's metadata lists
every checkpoint in order (`checkpoints`), so a checkpoint that opened and
closed nothing still counts as one at which every open listing was observed.

Files:
- `private/listing_history.parquet`: every source and every row of the pin.
  It is the record later checkpoints append to; it never leaves the private
  checkpoint folder.
- `private/listing_history_withheld.parquet`: the withheld sources' events.
- `history/listing_history.parquet`: the published sources' events for the
  rows the public version ships, written by step 8 once the release exists
  (`public_projection`). A withheld source's history never enters it, and
  neither does a row the public version does not carry.
"""

from __future__ import annotations

import json
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

SCHEMA = pa.schema([
    ("word", pa.string()),
    ("source_id", pa.string()),
    ("source_version", pa.string()),
    ("checkpoint", pa.string()),
    ("event", pa.string()),
    ("first_checkpoint", pa.bool_()),
])
EVENTS = ("opened", "closed")
#: the schema metadata key that lists every checkpoint, oldest first
CHECKPOINTS_KEY = b"checkpoints"

#: the evidence matrix's binary detector columns
DETECTORS = ("wordnet", "wiktionary_english", "web2", "web2a",
             "hunspell_en_US", "hunspell_en_GB", "hunspell_en_CA",
             "hunspell_en_AU", "enable1", "sowpods_legacy", "nwl2023", "csw21")


class HistoryError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# What each source lists now
# ---------------------------------------------------------------------------

def _words(table: pa.Table, mask) -> set[str]:
    return set(table.filter(mask)["word"].to_pylist())


def listings(evidence: Path, universe_v2: Path | None = None,
             derived: Path | None = None) -> dict[str, set[str]]:
    """The strings of the pin each source lists: the evidence matrix's
    detectors (value 1), SCOWL (a tier above 0), the title screen (a hit),
    the spaced rows' sources (universe v2's `sources`), the OpenList's
    valid list (`eol`), and wordfreq (its derived sets, within the pin)."""
    ev = pq.read_table(evidence)
    out: dict[str, set[str]] = {}
    for col in DETECTORS:
        out[col] = _words(ev, pc.equal(ev[col], 1))
    out["scowl"] = _words(ev, pc.greater(ev["scowl_tier"], 0))
    out["wiktionary_titles"] = _words(ev, pc.equal(ev["wikt_title_screen"], 1))
    rows = set(ev["word"].to_pylist())
    if universe_v2 is not None:
        u = pq.read_table(universe_v2, columns=["word", "eol", "sources",
                                                "c015_addition"])
        out["english_openlist"] = _words(u, u["eol"])
        spaced = u.filter(u["c015_addition"])
        for word, sources in zip(spaced["word"].to_pylist(),
                                 spaced["sources"].to_pylist()):
            for sid in (sources or "").split(";"):
                if sid in ("wordnet", "wiktionary_english"):
                    out[sid].add(word)
        rows |= set(u["word"].to_pylist())
    if derived is not None:
        wf = set()
        for name in ("wordfreq.txt", "wordfreq_plain.txt"):
            path = Path(derived) / name
            if path.exists():
                wf |= {line.rstrip("\n") for line in open(path, encoding="utf-8")
                       if line.strip()}
        out["wordfreq"] = wf & rows
    return out


# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------

def checkpoints_of(history: pa.Table) -> list[str]:
    """Every checkpoint the history has seen, oldest first, events or not."""
    meta = history.schema.metadata or {}
    if CHECKPOINTS_KEY in meta:
        return json.loads(meta[CHECKPOINTS_KEY])
    return sorted(set(history["checkpoint"].to_pylist()))


def _with_checkpoints(table: pa.Table, checkpoints: list[str]) -> pa.Table:
    return table.replace_schema_metadata(
        {CHECKPOINTS_KEY: json.dumps(checkpoints).encode()})


def _table(rows: list[tuple]) -> pa.Table:
    rows = sorted(rows)
    cols = list(zip(*rows)) if rows else [[] for _ in SCHEMA]
    return pa.table([pa.array(list(c), type=f.type) for c, f in zip(cols, SCHEMA)],
                    schema=SCHEMA)


def backfill(now: dict[str, set[str]], versions: dict[str, str],
             checkpoint: str) -> pa.Table:
    """Every listing opened at the first pin's version, flagged."""
    rows = [(w, sid, versions[sid], checkpoint, "opened", True)
            for sid, words in now.items() for w in words]
    return _with_checkpoints(_table(rows), [checkpoint])


def open_listings(history: pa.Table) -> dict[str, set[str]]:
    """The listings open after every event: per source, the strings whose
    last event is `opened`."""
    state: dict[tuple[str, str], str] = {}
    for w, sid, ev in zip(history["word"].to_pylist(),
                          history["source_id"].to_pylist(),
                          history["event"].to_pylist()):
        state[(w, sid)] = ev
    out: dict[str, set[str]] = {}
    for (w, sid), ev in state.items():
        if ev == "opened":
            out.setdefault(sid, set()).add(w)
    return out


def append(history: pa.Table, now: dict[str, set[str]],
           versions: dict[str, str], checkpoint: str,
           sources_measured: set[str] | None = None) -> pa.Table:
    """The history with this checkpoint's events appended. A source not
    measured at this checkpoint (frozen, or not in `now`) opens and closes
    nothing. A source new to the history opens its listings with
    `first_checkpoint` true."""
    seen = checkpoints_of(history)
    if checkpoint in seen or (seen and checkpoint < seen[-1]):
        raise HistoryError(f"checkpoint {checkpoint} is already in the history "
                           "or older than its last one")
    measured = set(now) if sources_measured is None else sources_measured
    known_sources = set(history["source_id"].to_pylist())
    state = open_listings(history)
    rows = []
    for sid in sorted(measured):
        listed = now.get(sid, set())
        first = sid not in known_sources
        was = state.get(sid, set())
        rows += [(w, sid, versions[sid], checkpoint, "opened", first)
                 for w in listed - was]
        rows += [(w, sid, versions[sid], checkpoint, "closed", False)
                 for w in was - listed]
    return _with_checkpoints(
        pa.concat_tables([history.replace_schema_metadata(None), _table(rows)]),
        seen + [checkpoint])


def check_invariants(new: pa.Table, old: pa.Table | None = None) -> None:
    """No row of `old` is changed or removed (it is `new`'s prefix); for each
    word and source the events alternate, opened first; every event names a
    version and a checkpoint."""
    if new.schema != SCHEMA:
        raise HistoryError("the history's schema is not the declared one")
    if old is not None:
        if len(new) < len(old) or not new.slice(0, len(old)).equals(old):
            raise HistoryError("an earlier row was changed or removed")
        before = checkpoints_of(old)
        if checkpoints_of(new)[:len(before)] != before:
            raise HistoryError("an earlier checkpoint was changed or removed")
    last: dict[tuple[str, str], str] = {}
    for w, sid, ver, ckpt, ev in zip(new["word"].to_pylist(),
                                     new["source_id"].to_pylist(),
                                     new["source_version"].to_pylist(),
                                     new["checkpoint"].to_pylist(),
                                     new["event"].to_pylist()):
        if ev not in EVENTS:
            raise HistoryError(f"event {ev!r} is neither opened nor closed")
        if not ver or not ckpt:
            raise HistoryError("an event without a version or a checkpoint")
        prev = last.get((w, sid))
        if (prev is None and ev != "opened") or prev == ev:
            raise HistoryError(f"events for a ({sid}) listing do not "
                               "alternate, opened first")
        last[(w, sid)] = ev


# ---------------------------------------------------------------------------
# Views, computed, never stored
# ---------------------------------------------------------------------------

def views(history: pa.Table, word: str, source_id: str) -> dict:
    """First and last observed checkpoint, ever observed, and listed now,
    for one string and source."""
    mask = pc.and_(pc.equal(history["word"], word),
                   pc.equal(history["source_id"], source_id))
    sub = history.filter(mask)
    events = list(zip(sub["checkpoint"].to_pylist(), sub["event"].to_pylist(),
                      sub["first_checkpoint"].to_pylist()))
    if not events:
        return {"ever_observed": False, "listed_now": False,
                "first_observed": None, "last_observed": None,
                "observed_from_first_checkpoint": False}
    opened = [c for c, e, _ in events if e == "opened"]
    listed_now = events[-1][1] == "opened"
    closed = [c for c, e, _ in events if e == "closed"]
    checkpoints = checkpoints_of(history)
    if listed_now:
        last = checkpoints[-1]
    else:
        # the last checkpoint before the one that closed it
        before = [c for c in checkpoints if c < closed[-1]]
        last = before[-1] if before else None
    return {"ever_observed": True, "listed_now": listed_now,
            "first_observed": opened[0], "last_observed": last,
            "observed_from_first_checkpoint": bool(events[0][2])}


def counts(history: pa.Table, checkpoint: str) -> dict[str, dict[str, int]]:
    """Listings opened and closed per source at one checkpoint."""
    sub = history.filter(pc.equal(history["checkpoint"], checkpoint))
    out: dict[str, dict[str, int]] = {}
    for sid, ev in zip(sub["source_id"].to_pylist(), sub["event"].to_pylist()):
        out.setdefault(sid, {"opened": 0, "closed": 0})[ev] += 1
    return dict(sorted(out.items()))


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------

def write(table: pa.Table, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    pq.write_table(table, tmp, compression="zstd")
    tmp.replace(path)
    return path


def split_withheld(history: pa.Table, withheld: set[str]) -> pa.Table:
    mask = pc.is_in(history["source_id"], value_set=pa.array(sorted(withheld)))
    return history.filter(mask)


def public_projection(history: pa.Table, published: set[str],
                      shipped_words: pa.Array) -> pa.Table:
    """The published sources' events, for the rows the public version
    ships, in the history's order."""
    by_source = pc.is_in(history["source_id"], value_set=pa.array(sorted(published)))
    by_row = pc.is_in(history["word"], value_set=shipped_words)
    return history.filter(pc.and_(by_source, by_row))


def checkpoint_history(ctx, ws) -> list[Path]:
    """Step 7: append this checkpoint's listings to the previous history,
    or backfill the first one."""
    from .layout import read_json
    prev_path = getattr(ctx, "previous_history", None)
    if ctx.mode == "run" and not prev_path:
        # checked here as well as in preflight: a resumed run skips preflight
        raise HistoryError("a new checkpoint appends to the previous listing "
                           "history: give --previous-history (or "
                           "CEOL_PREVIOUS_HISTORY); only the first checkpoint "
                           "backfills")
    reg = ctx.registry
    label = ctx.ckpt.cut.isoformat()
    previous_pin = Path(ctx.previous_pin)
    now = listings(ws.data / "evidence.parquet",
                   universe_v2=previous_pin / "universe_v2.parquet",
                   derived=ws.data / "cache" / "derived")
    versions = {}
    for sid in now:
        # the version this checkpoint read: the last pin on or before its cut
        pin = reg[sid].pin_on(ctx.ckpt.cut)
        versions[sid] = pin.version if pin else "unrecorded"
    if ctx.mode == "run":
        fetched = read_json(ctx.ckpt.path("fetch.json"))
        for item in fetched["files"]:
            versions[item["source"]] = item["version"]
    full_path = ctx.ckpt.path("private", "listing_history.parquet")
    if prev_path:
        old = pq.read_table(prev_path)
        new = append(old, now, versions, label)
        check_invariants(new, old)
    else:
        new = backfill(now, versions, label)
        check_invariants(new)
    withheld = {s.id for s in reg if s.withheld}
    outs = [write(new, full_path),
            write(split_withheld(new, withheld),
                  ctx.ckpt.path("private", "listing_history_withheld.parquet"))]
    from .layout import write_json
    summary = ctx.ckpt.path("history.json")
    write_json(summary, {"checkpoint": label, "rows": len(new),
                         "counts": counts(new, label),
                         "versions": versions})
    return outs + [summary]
