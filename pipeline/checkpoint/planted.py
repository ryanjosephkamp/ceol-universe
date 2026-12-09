"""The planted-entry check: did English Wiktionary entries arrive shortly
before a pin's dump, in a way that put words into the CEOL that should not be
there?

    make planted-check CUT=2026-08-01 EARLIER=2026-03-01,2026-05-01 LATER=2026-12-01
    python3 -m checkpoint.planted --cut 2026-08-01 \\
        --earlier 2026-03-01,2026-05-01 --later 2026-12-01 [--pin DATA] [--out DIR]

`--cut` is the date of the pin's Wiktionary dump (the run's start date, as in
its version `20260801`). For the pin's English Wiktionary set
(`cache/derived/wiktionary_english_all.txt` in the pin's data folder, by
default this checkout's `data/`), the check measures:

1. **When each entry's page was created**, counted back from the dump's
   date: before the history's first year, from then to 181 days before, 91
   to 180 days, 31 to 90 days, the last 30 days, and after the dump started.
2. **Who created the recent ones** (page created in the 90 days before the
   dump, or after it started): the accounts and the largest one's share.
3. **How many are still English entries on a later dump** (`--later`), and
   which accounts' recent entries are gone.
4. **English sections added to pages that already existed**: entries that
   were not English on each earlier dump (`--earlier`), split into pages
   created since that dump and older pages that gained an English section.

Each count is split three ways: all the pin's entries, the entries no other
list in the pin's evidence matrix holds ("only Wiktionary lists them"), and
the entries a tournament list also holds. The lists are the registry's
panel and comparison sources outside the Wiktionary family. The withheld
lists are read only when the private overlay is loaded
(`CEOL_PRIVATE_REGISTRY`, file `withheld.toml`); without it the second
group counts the open lists only and the third is left out. The tournament
group's counts are shown only when 10 or more, and no word's membership in a
list is written anywhere.

**Inputs.** The archived pages-articles dumps,
`wiktionary/enwiktionary-<YYYYMMDD>/enwiktionary-<YYYYMMDD>-pages-articles.xml.bz2`,
and Wikimedia's MediaWiki History files,
`wiktionary/mediawiki_history-<snapshot>/<snapshot>.enwiktionary.<year>.tsv.bz2`
(the newest snapshot that holds every year the check needs), are read from
the first archive root that holds them (the roots in the private
`archive.toml`, or `--archive`), each held to the root's `MANIFEST.sha256`.
Each dump goes through the pipeline's own English extraction
(`ceol.ingest.wiktionary_english.extract`); an entry's page is the lowest
page id among the pages its key comes from. A page's creation is its first
`page`/`create` event in namespace 0; its creator is the event's account.

**Output**, in a private folder outside every git repository (`--out`, by
default `planted-check-<cut>/` in the checkpoints folder):
`PLANTED-CHECK.md` (the tables, the signs to look at, the inputs, and the
limits) and `recent-entries.tsv` (each recent entry with its page id,
creation time, creator, and whether it is still English on the later dump).
Each input's extraction is kept in `work/`, named by its sha256, so a second
run reads no dump.
"""

from __future__ import annotations

import argparse
import bz2
import collections
import concurrent.futures as cf
import datetime as dt
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from . import archive as archive_mod
from . import registry as registry_mod
from .layout import sha256_file
from .screens import ScreenError, dump_date

REPO_ROOT = registry_mod.REPO_ROOT

#: an entry is recent when its page was created this many days before the
#: dump's date, or later
RECENT_DAYS = 90
#: the creation windows' edges, in days before the dump's date
WINDOWS = (180, 90, 30)
#: the tournament group's counts below this are shown as "fewer than 10"
SMALL = 10

#: the signs: a measure past its limit is flagged for a closer look
RECENT_SHARE_LIMIT = 0.03        # recent entries' share of their group
RATE_RATIO_LIMIT = 2.0           # last 30 days' daily rate over 91 to 180 days'
TOP_CREATOR_LIMIT = 0.25         # the largest account's share of recent entries
SURVIVAL_LIMIT = 0.98            # recent entries still English on the later dump
OLDER_PAGE_LIMIT = 0.15          # older pages' share of entries new since the earliest dump
#: below this many recent entries, the shares are not judged
MIN_RECENT = 100

WIKTIONARY_COLUMN = "wiktionary_english"
LIST_KINDS = ("panel", "comparison")
TOURNAMENT_FAMILY = "tournament"

DUMP_REL = "wiktionary/enwiktionary-{v}/enwiktionary-{v}-pages-articles.xml.bz2"
HISTORY_DIR = re.compile(r"mediawiki_history-(\d{4}-\d{2})")
HISTORY_NAME = "{snapshot}.enwiktionary.{year}.tsv.bz2"

#: the MediaWiki History TSV's columns (0-based) that the check reads
HISTORY_COLUMNS = 78
C_ENTITY, C_TYPE, C_TIMESTAMP = 2, 3, 4
C_USER_HISTORICAL, C_USER, C_BOT = 8, 9, 15
C_PAGE_ID, C_NAMESPACE = 28, 33
#: a page-creation row holds this within its first 64 characters
CREATE = "\tpage\tcreate\t"

#: the cache files' layout; a new one is written when this changes
CACHE_VERSION = 1

GROUP_ALL, GROUP_ONLY, GROUP_TOURNAMENT = "all", "only_wiktionary", "tournament"


class PlantedError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Dates
# ---------------------------------------------------------------------------

def us_date(day: dt.date) -> str:
    return f"{day:%B} {day.day}, {day.year}"


def us_range(first: dt.date, last: dt.date) -> str:
    if first.year == last.year:
        return f"{first:%B} {first.day} to {last:%B} {last.day}, {last.year}"
    return f"{us_date(first)}, to {us_date(last)}"


def parse_dates(value: str | None) -> list[dt.date]:
    if not value:
        return []
    try:
        return sorted(dump_date(v.strip()) for v in value.split(",") if v.strip())
    except ScreenError as e:
        raise PlantedError(str(e)) from None


def version(day: dt.date) -> str:
    return day.strftime("%Y%m%d")


class Windows:
    """The creation windows of a dump dated `cut`, for a history that starts
    on `coverage_start`."""

    def __init__(self, cut: dt.date, coverage_start: dt.date):
        self.cut, self.coverage_start = cut, coverage_start
        #: the first day of each window after the earliest, as text
        self.edges = tuple((cut - dt.timedelta(days=d)).isoformat()
                           for d in WINDOWS) + (cut.isoformat(),)

    def bucket(self, created: str | None) -> str:
        """`before`, `early`, `d180`, `d90`, `d30`, or `after`, from a page's
        creation time (`YYYY-MM-DD ...`), or None for no creation in the
        history."""
        if created is None:
            return "before"
        day = created[:10]
        d180, d90, d30, cut = self.edges
        if day >= cut:
            return "after"
        if day >= d30:
            return "d30"
        if day >= d90:
            return "d90"
        if day >= d180:
            return "d180"
        return "early"

    def recent(self, created: str | None) -> bool:
        return created is not None and created[:10] >= self.edges[1]

    def labels(self) -> dict[str, str]:
        last_early = self.cut - dt.timedelta(days=WINDOWS[0] + 1)
        return {"before": f"Before {us_date(self.coverage_start)}",
                "early": us_range(self.coverage_start, last_early),
                "d180": "91 to 180 days before",
                "d90": "31 to 90 days before",
                "d30": "Last 30 days",
                "after": "After the dump started"}


BUCKETS = ("before", "early", "d180", "d90", "d30", "after")
#: each window's length in days, for its daily rate
WINDOW_DAYS = {"d180": WINDOWS[0] - WINDOWS[1], "d90": WINDOWS[1] - WINDOWS[2],
               "d30": WINDOWS[2]}


# ---------------------------------------------------------------------------
# Reading the inputs
# ---------------------------------------------------------------------------

def read_creations(lines) -> tuple[dict[int, tuple[str, str, bool]], str]:
    """Each namespace-0 page's first creation in a MediaWiki History TSV:
    page id -> (timestamp, account, whether a bot), and the latest creation
    time read."""
    out: dict[int, tuple[str, str, bool]] = {}
    last = ""
    for line in lines:
        if line.find(CREATE, 0, 64) < 0:
            continue
        f = line.rstrip("\n").split("\t")
        if len(f) != HISTORY_COLUMNS:
            raise PlantedError(f"a history row has {len(f)} columns, not "
                               f"{HISTORY_COLUMNS}: the file's layout is not "
                               "the one this check reads")
        if f[C_ENTITY] != "page" or f[C_TYPE] != "create":
            continue
        ts = f[C_TIMESTAMP]
        last = max(last, ts)
        if f[C_NAMESPACE] != "0" or not f[C_PAGE_ID]:
            continue
        pid = int(f[C_PAGE_ID])
        if pid not in out or ts < out[pid][0]:
            out[pid] = (ts, f[C_USER] or f[C_USER_HISTORICAL], f[C_BOT] != "")
    return out, last


def first_pages(pages) -> dict[str, int]:
    """key -> the lowest page id among an extraction's pages for it."""
    out: dict[str, int] = {}
    for key, _title, pid, *_ in pages:
        if pid and (key not in out or pid < out[key]):
            out[key] = pid
    return out


def _verify(path: Path, expected: str) -> None:
    got = sha256_file(path)
    if got != expected:
        raise PlantedError(f"{path.name}: sha256 {got[:16]}… is not the "
                           f"manifest's {expected[:16]}…")


def _write_atomic(path: Path, text_lines) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    with open(tmp, "w", encoding="utf-8") as f:
        for line in text_lines:
            f.write(line)
    os.replace(tmp, path)


def english_task(path: str, sha: str, cache: str) -> str:
    """Extract a dump's English entries into `cache` (key, page id)."""
    from ceol.ingest.wiktionary_english import extract
    _verify(Path(path), sha)
    pages = first_pages(extract([Path(path)], log=lambda *_: None).pages)
    _write_atomic(Path(cache), (f"{k}\t{pages[k]}\n" for k in sorted(pages)))
    return cache


def history_task(path: str, sha: str, cache: str) -> str:
    """Read a history file's page creations into `cache`."""
    _verify(Path(path), sha)
    with bz2.open(path, "rt", encoding="utf-8", errors="replace",
                  newline="\n") as f:
        created, last = read_creations(f)
    rows = (f"{pid}\t{ts}\t{int(bot)}\t{user}\n"
            for pid, (ts, user, bot) in sorted(created.items()))
    _write_atomic(Path(cache), _with_header(f"#last\t{last}\n", rows))
    return cache


def _with_header(header: str, rows):
    yield header
    yield from rows


def load_english(cache: Path) -> dict[str, int]:
    out = {}
    with open(cache, encoding="utf-8") as f:
        for line in f:
            key, pid = line.rstrip("\n").split("\t")
            out[key] = int(pid)
    return out


def load_creations(cache: Path) -> tuple[dict[int, tuple[str, str, bool]], str]:
    out = {}
    with open(cache, encoding="utf-8") as f:
        _, last = next(f).rstrip("\n").split("\t")
        for line in f:
            pid, ts, bot, user = line.rstrip("\n").split("\t", 3)
            out[int(pid)] = (ts, user, bot == "1")
    return out, last


# ---------------------------------------------------------------------------
# Finding the archived inputs
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Archived:
    rel: str            # the path inside the archive root
    path: Path
    sha256: str


def find_archived(roots: list[Path], rel: str) -> Archived:
    """The first root that holds `rel` and lists it in its manifest."""
    for root in roots:
        path = root / rel
        if path.is_file():
            sha = archive_mod.read_manifest(root).get("./" + rel)
            if sha is None:
                raise PlantedError(f"{rel} is not in its archive root's "
                                   "manifest")
            return Archived(rel, path, sha)
    raise PlantedError(f"{rel} is in no archive root")


def history_years(cut: dt.date, earlier: list[dt.date]) -> list[int]:
    """The years whose page creations the check needs: from 180 days before
    the dump (or the earliest earlier dump) to 31 days after it."""
    first = min([cut - dt.timedelta(days=WINDOWS[0]), *earlier])
    last = cut + dt.timedelta(days=31)
    return list(range(first.year, last.year + 1))


def find_history(roots: list[Path], years: list[int]) -> list[Archived]:
    """The newest snapshot's file for each year, from the newest snapshot
    that holds them all."""
    snapshots = set()
    for root in roots:
        folder = root / "wiktionary"
        if folder.is_dir():
            for child in folder.iterdir():
                m = HISTORY_DIR.fullmatch(child.name)
                if m and child.is_dir():
                    snapshots.add(m.group(1))
    for snapshot in sorted(snapshots, reverse=True):
        rels = [f"wiktionary/mediawiki_history-{snapshot}/"
                + HISTORY_NAME.format(snapshot=snapshot, year=y) for y in years]
        if all(any((r / rel).is_file() for r in roots) for rel in rels):
            return [find_archived(roots, rel) for rel in rels]
    raise PlantedError("no archived MediaWiki History snapshot holds every "
                       f"year the check needs ({', '.join(map(str, years))})")


def archive_roots(args_archive: list[str] | None,
                  private_dir: Path) -> list[Path]:
    if args_archive:
        roots = [Path(a).expanduser().absolute() for a in args_archive]
    else:
        configured, _ = archive_mod.load_config(private_dir)
        roots = [r.path for r in configured if r.mounted]
    if not roots:
        raise PlantedError("no archive root is mounted")
    return roots


# ---------------------------------------------------------------------------
# The groups
# ---------------------------------------------------------------------------

@dataclass
class Groups:
    """The pin's entries in each group, and how the groups were read."""
    sets: dict[str, set[str]]
    open_lists: list[str]
    withheld_lists: int
    not_in_matrix: list[str]
    overlay: bool


def list_columns(registry, columns: list[str],
                 overlay: bool) -> tuple[dict[str, str], list[str]]:
    """source id -> its evidence column, for each list outside the Wiktionary
    family (withheld ones only with the overlay), and the lists the matrix
    has no column for. A `<id>_tier` column counts a tier above 0."""
    found, absent = {}, []
    for source in registry:
        if source.kind not in LIST_KINDS or source.family == "wiktionary":
            continue
        if source.withheld and not overlay:
            continue
        for column in (source.id, f"{source.id}_tier"):
            if column in columns:
                found[source.id] = column
                break
        else:
            if source.withheld:
                raise PlantedError(f"the evidence matrix has no column for "
                                   f"the withheld source {source.id!r}")
            absent.append(source.id)
    return found, absent


def read_groups(evidence: Path, pin: set[str], registry) -> Groups:
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    overlay = registry.private_loaded
    names = pq.read_schema(evidence).names
    if WIKTIONARY_COLUMN not in names or "word" not in names:
        raise PlantedError("the evidence matrix has no Wiktionary column")
    columns, absent = list_columns(registry, names, overlay)
    table = pq.read_table(evidence, columns=["word", WIKTIONARY_COLUMN,
                                             *columns.values()])
    table = table.filter(pc.equal(table[WIKTIONARY_COLUMN], 1))

    def listed(column: str):
        values = table[column]
        return pc.greater(values, 0) if column.endswith("_tier") \
            else pc.equal(values, 1)

    def any_of(ids):
        mask = None
        for sid in ids:
            m = listed(columns[sid])
            mask = m if mask is None else pc.or_(mask, m)
        return mask

    other = any_of(columns)
    only = table if other is None else table.filter(pc.invert(other))
    sets = {GROUP_ALL: set(pin),
            GROUP_ONLY: set(only["word"].to_pylist()) & pin}
    if overlay:
        tournament = [s.id for s in registry if s.family == TOURNAMENT_FAMILY]
        mask = any_of(tournament)
        sets[GROUP_TOURNAMENT] = (set(table.filter(mask)["word"].to_pylist())
                                  & pin) if mask is not None else set()
    withheld = {s.id for s in registry if s.withheld}
    return Groups(sets=sets,
                  open_lists=sorted(c for s, c in columns.items()
                                    if s not in withheld),
                  withheld_lists=sum(1 for s in columns if s in withheld),
                  not_in_matrix=absent, overlay=overlay)


# ---------------------------------------------------------------------------
# The measures
# ---------------------------------------------------------------------------

@dataclass
class Measures:
    cut: dt.date
    windows: Windows
    sizes: dict[str, int]
    buckets: dict[str, collections.Counter]
    recent: dict[str, collections.Counter]          # group -> creator counts
    recent_bots: dict[str, int]
    later: dt.date | None = None
    still: dict[str, int] = field(default_factory=dict)
    recent_still: dict[str, int] = field(default_factory=dict)
    gone_by: dict[str, collections.Counter] = field(default_factory=dict)
    sections: dict[dt.date, dict[str, tuple[int, int]]] = field(default_factory=dict)
    missing_from_cut: int = 0
    rows: list[tuple[str, int, str, str, bool, bool | None]] = field(default_factory=list)


def measure(*, cut: dt.date, coverage_start: dt.date, groups: dict[str, set[str]],
            cut_pages: dict[str, int],
            creations: dict[int, tuple[str, str, bool]],
            earlier: dict[dt.date, set[str]] | None = None,
            later: tuple[dt.date, set[str]] | None = None) -> Measures:
    """Every count of the report, from the inputs read."""
    windows = Windows(cut, coverage_start)
    pin = groups[GROUP_ALL]

    def created(key: str):
        pid = cut_pages.get(key)
        return creations.get(pid) if pid is not None else None

    m = Measures(cut=cut, windows=windows,
                 sizes={g: len(keys) for g, keys in groups.items()},
                 buckets={}, recent={}, recent_bots={},
                 missing_from_cut=sum(1 for k in pin if k not in cut_pages))
    for g, keys in groups.items():
        counts = collections.Counter()
        creators = collections.Counter()
        bots = 0
        for k in keys:
            c = created(k)
            counts[windows.bucket(c[0] if c else None)] += 1
            if c and windows.recent(c[0]):
                creators[c[1]] += 1
                bots += c[2]
        m.buckets[g], m.recent[g], m.recent_bots[g] = counts, creators, bots
    if later is not None:
        m.later, keys_later = later
        for g, keys in groups.items():
            m.still[g] = sum(1 for k in keys if k in keys_later)
            gone = collections.Counter()
            kept = 0
            for k in keys:
                c = created(k)
                if c and windows.recent(c[0]):
                    if k in keys_later:
                        kept += 1
                    else:
                        gone[c[1]] += 1
            m.recent_still[g], m.gone_by[g] = kept, gone
    for day, keys_then in sorted((earlier or {}).items()):
        since = day.isoformat()
        row = {}
        for g, keys in groups.items():
            new = [k for k in keys if k not in keys_then]
            new_pages = 0
            for k in new:
                c = created(k)
                if c and c[0][:10] >= since:
                    new_pages += 1
            row[g] = (len(new), new_pages)
        m.sections[day] = row
    for k in sorted(pin):
        c = created(k)
        if c and windows.recent(c[0]):
            still = (k in later[1]) if later is not None else None
            m.rows.append((k, cut_pages[k], c[0], c[1], c[2], still))
    m.rows.sort(key=lambda r: (r[2], r[0]))
    return m


@dataclass(frozen=True)
class Sign:
    name: str
    measured: str
    limit: str
    result: str          # "ok", "look closer", or "not judged: ..."


def _pct(n: int, d: int) -> float:
    return n / d if d else 0.0


def largest(counts: collections.Counter, n: int) -> list[tuple[str, int]]:
    """The `n` largest counts, ties in name order, so that a report is the
    same on every run."""
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:n]


def signs(m: Measures) -> list[Sign]:
    """The signs, on the entries only Wiktionary lists."""
    g = GROUP_ONLY
    out = []
    size = m.sizes[g]
    recent = sum(m.recent[g].values())
    share = _pct(recent, size)
    out.append(Sign("Recent entries' share of the entries only Wiktionary "
                    "lists", f"{share:.2%} ({recent:,} of {size:,})",
                    f"above {RECENT_SHARE_LIMIT:.0%}",
                    "look closer" if share > RECENT_SHARE_LIMIT else "ok"))
    b = m.buckets[g]
    if b["d180"]:
        ratio = (b["d30"] / WINDOW_DAYS["d30"]) / (b["d180"] / WINDOW_DAYS["d180"])
        out.append(Sign("Pages a day in the last 30 days against 91 to 180 "
                        "days before", f"{ratio:.2f} times",
                        f"above {RATE_RATIO_LIMIT:g} times",
                        "look closer" if ratio > RATE_RATIO_LIMIT else "ok"))
    else:
        out.append(Sign("Pages a day in the last 30 days against 91 to 180 "
                        "days before", "no pages 91 to 180 days before",
                        f"above {RATE_RATIO_LIMIT:g} times",
                        "not judged: nothing to compare with"))
    few = f"not judged: fewer than {MIN_RECENT} recent entries"
    if recent >= MIN_RECENT:
        _, top = largest(m.recent[g], 1)[0]
        top_share = _pct(top, recent)
        out.append(Sign("The largest account's share of the recent entries",
                        f"{top_share:.2%} ({top:,})",
                        f"above {TOP_CREATOR_LIMIT:.0%}",
                        "look closer" if top_share > TOP_CREATOR_LIMIT else "ok"))
    else:
        out.append(Sign("The largest account's share of the recent entries",
                        f"{recent:,} recent entries",
                        f"above {TOP_CREATOR_LIMIT:.0%}", few))
    if m.later is not None:
        name = f"Recent entries still English on {us_date(m.later)}"
        if recent >= MIN_RECENT:
            kept = _pct(m.recent_still[g], recent)
            out.append(Sign(name, f"{kept:.2%}", f"below {SURVIVAL_LIMIT:.0%}",
                            "look closer" if kept < SURVIVAL_LIMIT else "ok"))
        else:
            out.append(Sign(name, f"{recent:,} recent entries",
                            f"below {SURVIVAL_LIMIT:.0%}", few))
    if m.sections:
        day = min(m.sections)
        new, new_pages = m.sections[day][g]
        name = f"Older pages' share of the entries not English on {us_date(day)}"
        if new >= MIN_RECENT:
            older = _pct(new - new_pages, new)
            out.append(Sign(name, f"{older:.2%} ({new - new_pages:,} of {new:,})",
                            f"above {OLDER_PAGE_LIMIT:.0%}",
                            "look closer" if older > OLDER_PAGE_LIMIT else "ok"))
        else:
            out.append(Sign(name, f"{new:,} entries", f"above {OLDER_PAGE_LIMIT:.0%}",
                            f"not judged: fewer than {MIN_RECENT} entries"))
    out.append(Sign("Pin entries the dump's extraction does not hold",
                    f"{m.missing_from_cut:,}", "above 0",
                    "look closer" if m.missing_from_cut else "ok"))
    return out


# ---------------------------------------------------------------------------
# The report
# ---------------------------------------------------------------------------

LABELS = {GROUP_ALL: "All pin English entries",
          GROUP_ONLY: "Only Wiktionary lists them",
          GROUP_TOURNAMENT: "Also in a tournament list"}
OPEN_ONLY_LABEL = "Only Wiktionary among the open lists"


def _n(n: int, small: bool) -> str:
    return "fewer than 10" if small and n < SMALL else f"{n:,}"


def _np(n: int, d: int, small: bool) -> str:
    if small and n < SMALL:
        return "fewer than 10"
    return f"{n:,} ({_pct(n, d):.2%})"


def _table(header: list[str], rows: list[list[str]]) -> list[str]:
    return (["| " + " | ".join(header) + " |",
             "| " + " | ".join("---" for _ in header) + " |"]
            + ["| " + " | ".join(r) + " |" for r in rows])


def render(m: Measures, *, groups: Groups, inputs: list[str],
           commit: str, today: dt.date) -> str:
    labels = dict(LABELS)
    if not groups.overlay:
        labels[GROUP_ONLY] = OPEN_ONLY_LABEL
    order = [g for g in (GROUP_ALL, GROUP_ONLY, GROUP_TOURNAMENT) if g in m.sizes]
    small = {g: g == GROUP_TOURNAMENT for g in order}
    w = m.windows.labels()
    lines = [f"# Planted-entry check: the English Wiktionary dump of "
             f"{us_date(m.cut)}", "",
             "Private: this report names Wiktionary accounts. Keep it out of "
             "every repository.", "",
             f"Written {us_date(today)} by `pipeline/checkpoint/planted.py` at "
             f"commit `{commit}`.", "", "## Signs", ""]
    lines += _table(["Sign", "Measured", "Look closer when", "Result"],
                    [[s.name, s.measured, s.limit, s.result] for s in signs(m)])
    lines += ["", "A flag means look closer, not that entries were planted. "
              "The signs read the entries only Wiktionary lists.", "",
              "## When were the pin's English pages created?", "",
              f"Days are counted back from the dump's date, {us_date(m.cut)}.", ""]
    lines += _table(["Group", "Entries", *(w[b] for b in BUCKETS)],
                    [[labels[g], _n(m.sizes[g], small[g]),
                      *(_n(m.buckets[g][b], small[g]) for b in BUCKETS)]
                     for g in order])
    lines += ["", "## Who created the recent ones?", "",
              f"Recent: the page was created in the {RECENT_DAYS} days before "
              "the dump, or after it started.", ""]
    rows = []
    for g in order:
        creators = m.recent[g]
        recent = sum(creators.values())
        top = largest(creators, 1)[0][1] if creators else 0
        rows.append([labels[g], _np(recent, m.sizes[g], small[g]),
                     _n(len(creators), small[g]),
                     _np(top, recent, small[g]) if recent else _n(0, small[g]),
                     _n(m.recent_bots[g], small[g])])
    lines += _table(["Group", "Recent entries (share of the group)", "Accounts",
                     "Largest account (share of recent)", "By bot accounts"],
                    rows)
    lines.append("")
    for g in (GROUP_ALL, GROUP_ONLY):
        top = largest(m.recent[g], 5)
        if top:
            lines.append(f"- {labels[g]}, the five largest: "
                         + "; ".join(f"{u} {n:,}" for u, n in top) + ".")
    if m.later is not None:
        lines += ["", f"## Still English on {us_date(m.later)}?", ""]
        rows = []
        for g in order:
            recent = sum(m.recent[g].values())
            gone = recent - m.recent_still[g]
            rows.append([labels[g], _np(m.still[g], m.sizes[g], small[g]),
                         _np(m.recent_still[g], recent, small[g]) if recent
                         else _n(0, small[g]),
                         _n(gone, small[g])])
        lines += _table(["Group", "Entries still English",
                         "Recent entries still English", "Recent entries gone"],
                        rows)
        lines.append("")
        for g in (GROUP_ALL, GROUP_ONLY):
            top = largest(m.gone_by[g], 3)
            if top:
                lines.append(f"- {labels[g]}, recent entries gone, by account: "
                             + "; ".join(f"{u} {n:,}" for u, n in top) + ".")
    if m.sections:
        lines += ["", "## English sections added to older pages", "",
                  "Page creation misses an English section added to a page "
                  "that already existed. An entry not English on an earlier "
                  "dump is either a page created since then or an older page "
                  "that gained an English section; the second also catches "
                  "renamed pages and fixed headings, so it is an upper bound.",
                  ""]
        header = ["Group"]
        for day in m.sections:
            header += [f"Not English on {us_date(day)}", "of which new pages",
                       "English added to an older page"]
        rows = []
        for g in order:
            row = [labels[g]]
            for day in m.sections:
                new, new_pages = m.sections[day][g]
                row += [_np(new, m.sizes[g], small[g]), _n(new_pages, small[g]),
                        _n(new - new_pages, small[g])]
            rows.append(row)
        lines += _table(header, rows)
    lines += ["", "## Inputs", "", *inputs, "",
              "Groups: entries no other list holds, among "
              + (", ".join(groups.open_lists) or "no open list")
              + (f", and the {groups.withheld_lists} withheld lists"
                 if groups.overlay else
                 "; the private overlay was not loaded, so the withheld lists "
                 "were not read and the tournament group is left out")
              + ". A tier column counts a tier above 0."
              + (f" No evidence column: {', '.join(groups.not_in_matrix)}."
                 if groups.not_in_matrix else ""),
              "", "## Limits", "",
              "- The history names the page's creator, not who added its "
              "English section.",
              "- A page deleted and created again counts from its new "
              "creation.",
              "- The content of the entries is not read: whether a recent "
              "entry's citations are real is not checked.",
              "- The tournament group's counts below 10 are not shown.", ""]
    return "\n".join(lines)


def write_rows(path: Path, m: Measures) -> None:
    later = f"\tstill_english_{version(m.later)}" if m.later else ""
    header = f"key\tpage_id\tcreated\tcreator\tbot{later}\n"

    def lines():
        yield header
        for key, pid, ts, user, bot, still in m.rows:
            tail = "" if still is None else f"\t{'yes' if still else 'no'}"
            yield f"{key}\t{pid}\t{ts}\t{user}\t{'yes' if bot else 'no'}{tail}\n"
    _write_atomic(path, lines())


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------

def inside_git(path: Path) -> bool:
    for p in (path, *path.parents):
        if (p / ".git").exists():
            return True
    return False


def _commit() -> str:
    try:
        return subprocess.run(["git", "-C", str(REPO_ROOT), "rev-parse",
                               "--short", "HEAD"], check=True,
                              capture_output=True, text=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _run_tasks(tasks: list[tuple], jobs: int, log) -> None:
    """Each (function, path, sha, cache) whose cache is absent."""
    todo = [t for t in tasks if not Path(t[3]).exists()]
    for t in tasks:
        if t not in todo:
            log(f"[planted] {Path(t[1]).name}: read from work/")
    if not todo:
        return
    for t in todo:
        log(f"[planted] {Path(t[1]).name}: reading")
    if jobs <= 1 or len(todo) == 1:
        for fn, *rest in todo:
            fn(*rest)
    else:
        with cf.ProcessPoolExecutor(max_workers=min(jobs, len(todo))) as pool:
            futures = {pool.submit(fn, *rest): rest[0] for fn, *rest in todo}
            for future in cf.as_completed(futures):
                future.result()
                log(f"[planted] {Path(futures[future]).name}: done")


def run(*, cut: dt.date, earlier: list[dt.date], later: dt.date | None,
        pin_dir: Path, out: Path, roots: list[Path], registry,
        jobs: int = 4, log=print, today: dt.date | None = None) -> Path:
    """The check: reads the inputs, writes the report and the rows into
    `out`, and returns the report's path."""
    if any(d >= cut for d in earlier):
        raise PlantedError("every earlier dump must be dated before the cut")
    if later is not None and later <= cut:
        raise PlantedError("the later dump must be dated after the cut")
    out = out.expanduser().absolute()
    if inside_git(out):
        raise PlantedError("the output folder is inside a git repository; "
                           "give a private folder outside every repository")
    pin_set_path = pin_dir / "cache" / "derived" / "wiktionary_english_all.txt"
    evidence = pin_dir / "evidence.parquet"
    for need in (pin_set_path, evidence):
        if not need.is_file():
            raise PlantedError(f"{need.name} is not in the pin's data folder")

    dumps = {d: find_archived(roots, DUMP_REL.format(v=version(d)))
             for d in [cut, *earlier, *([later] if later else [])]}
    meta = pin_dir / "cache" / "derived" / "wiktionary_english.meta.json"
    built_from = None
    if meta.is_file():
        built_from = json.loads(meta.read_text(encoding="utf-8")).get("artifact_sha256")
        if built_from and built_from != dumps[cut].sha256:
            raise PlantedError("the pin's Wiktionary set was built from "
                               f"another dump (sha256 {built_from[:16]}…), not "
                               f"the archived {version(cut)} "
                               f"({dumps[cut].sha256[:16]}…)")
    years = history_years(cut, earlier)
    histories = find_history(roots, years)

    work = out / "work"
    tasks = [(english_task, str(a.path), a.sha256,
              str(work / f"english-{version(d)}-{a.sha256[:12]}"
                         f".v{CACHE_VERSION}.tsv"))
             for d, a in dumps.items()]
    tasks += [(history_task, str(a.path), a.sha256,
               str(work / f"creations-{Path(a.rel).name.split('.')[2]}-"
                          f"{a.sha256[:12]}.v{CACHE_VERSION}.tsv"))
              for a in histories]
    _run_tasks(tasks, jobs, log)
    english = {d: load_english(Path(t[3])) for d, t in zip(dumps, tasks)}

    creations: dict[int, tuple[str, str, bool]] = {}
    last = ""
    for t in tasks[len(dumps):]:
        part, part_last = load_creations(Path(t[3]))
        last = max(last, part_last)
        for pid, c in part.items():
            if pid not in creations or c[0] < creations[pid][0]:
                creations[pid] = c
    if last[:10] < cut.isoformat():
        raise PlantedError(f"the history's last page creation is {last[:10]}, "
                           "before the dump: use a newer snapshot")

    pin = {line.rstrip("\n") for line in
           open(pin_set_path, encoding="utf-8") if line.strip()}
    groups = read_groups(evidence, pin, registry)
    m = measure(cut=cut, coverage_start=dt.date(years[0], 1, 1),
                groups=groups.sets, cut_pages=english[cut],
                creations=creations,
                earlier={d: set(english[d]) for d in earlier},
                later=((later, {k for k in english[later] if " " not in k})
                       if later else None))

    inputs = [f"- The pin's English Wiktionary set: {len(pin):,} entries, "
              f"`{pin_set_path}`"
              + ("; its meta names the dump below." if built_from else
                 "; it has no meta naming its dump."),
              "- The dumps, each held to its archive root's manifest:"]
    for d, a in dumps.items():
        role = ("the pin's" if d == cut else "later" if d == later
                else "earlier")
        single = sum(1 for k in english[d] if " " not in k)
        inputs.append(f"  - {us_date(d)} ({role}): `{a.rel}`, sha256 "
                      f"`{a.sha256[:16]}…`, {single:,} single-word English "
                      "entries")
    inputs.append("- The MediaWiki History, page creations in namespace 0, "
                  + us_range(dt.date(years[0], 1, 1),
                             dt.date.fromisoformat(last[:10])) + ":")
    for a in histories:
        inputs.append(f"  - `{a.rel}`, sha256 `{a.sha256[:16]}…`")

    report = out / "PLANTED-CHECK.md"
    _write_atomic(report, [render(m, groups=groups, inputs=inputs,
                                  commit=_commit(),
                                  today=today or dt.date.today())])
    write_rows(out / "recent-entries.tsv", m)
    for s in signs(m):
        log(f"[planted] {s.result:12s} {s.name}: {s.measured}")
    log(f"[planted] report: {report}")
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python3 -m checkpoint.planted",
        description="The planted-entry check on a pin's English Wiktionary "
                    "entries; writes a private report, publishes nothing.")
    ap.add_argument("--cut", required=True,
                    help="the date of the pin's Wiktionary dump (YYYY-MM-DD)")
    ap.add_argument("--earlier", help="earlier dumps' dates, comma-separated")
    ap.add_argument("--later", help="a later dump's date")
    ap.add_argument("--pin", help="the pin's data folder (default: this "
                    "checkout's data/)")
    ap.add_argument("--out", help="a private folder for the report (default: "
                    "planted-check-<cut>/ in the checkpoints folder)")
    ap.add_argument("--archive", action="append",
                    help="an archive root (default: the mounted roots in the "
                    "private archive.toml); may be given more than once")
    ap.add_argument("--private-registry",
                    help="the private registry folder (CEOL_PRIVATE_REGISTRY)")
    ap.add_argument("--jobs", type=int, default=4,
                    help="inputs read at once (default 4)")
    args = ap.parse_args(argv)
    try:
        cut = parse_dates(args.cut)[0]
        earlier = parse_dates(args.earlier)
        later = parse_dates(args.later)[0] if args.later else None
        private_dir = Path(args.private_registry or
                           registry_mod.PRIVATE_REGISTRY).expanduser().absolute()
        registry = registry_mod.load(private_dir=private_dir)
        roots = archive_roots(args.archive, private_dir)
        if args.out:
            out = Path(args.out)
        else:
            checkpoints = os.environ.get("CEOL_CHECKPOINTS")
            if not checkpoints and (private_dir / "archive.toml").exists():
                _, configured = archive_mod.load_config(private_dir)
                checkpoints = configured
            if not checkpoints:
                raise PlantedError("no output folder: give --out (OUT=), or "
                                   "set CEOL_CHECKPOINTS")
            out = Path(checkpoints) / f"planted-check-{cut.isoformat()}"
        pin_dir = Path(args.pin).expanduser().absolute() if args.pin \
            else REPO_ROOT / "data"
        run(cut=cut, earlier=earlier, later=later, pin_dir=pin_dir, out=out,
            roots=roots, registry=registry, jobs=args.jobs)
        return 0
    except (PlantedError, archive_mod.ArchiveError,
            registry_mod.RegistryError) as e:
        print(f"[planted] stopped: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
