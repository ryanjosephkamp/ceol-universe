"""The planted-entry check (checkpoint/planted.py) on small synthetic inputs:
the creation windows, the history reader, the groups, every count, the
signs, the report's small-count rule, and a whole run on a synthetic archive
root with its refusals. Every word, account, and list membership here is
made up."""

from __future__ import annotations

import bz2
import collections
import datetime as dt
import hashlib
import json
import tomllib
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from checkpoint import planted as P
from checkpoint import registry as R

CUT = dt.date(2026, 8, 1)
JAN1 = dt.date(2026, 1, 1)


def _registry(overlay: bool):
    with open(R.REGISTRY_FILE, "rb") as f:
        public = tomllib.load(f)
    return R.parse(public, {"source": []} if overlay else None)


def _ids(reg, test) -> list[str]:
    return [s.id for s in reg if test(s)]


# ---------------------------------------------------------------------------
# The creation windows
# ---------------------------------------------------------------------------

def test_the_windows_count_back_from_the_dump_date():
    w = P.Windows(CUT, JAN1)
    assert w.edges == ("2026-02-02", "2026-05-03", "2026-07-02", "2026-08-01")
    assert w.bucket(None) == "before"
    assert w.bucket("2026-01-01 00:00:00.0") == "early"
    assert w.bucket("2026-02-01 23:59:59.0") == "early"
    assert w.bucket("2026-02-02 00:00:00.0") == "d180"
    assert w.bucket("2026-05-02 23:59:59.0") == "d180"
    assert w.bucket("2026-05-03 00:00:00.0") == "d90"
    assert w.bucket("2026-07-01 23:59:59.0") == "d90"
    assert w.bucket("2026-07-02 00:00:00.0") == "d30"
    assert w.bucket("2026-08-01 00:00:01.0") == "after"
    assert not w.recent(None)
    assert not w.recent("2026-05-02 23:59:59.0")
    assert w.recent("2026-05-03 00:00:00.0") and w.recent("2026-08-03 10:00:00.0")


def test_the_windows_labels_use_us_dates():
    labels = P.Windows(CUT, JAN1).labels()
    assert labels["before"] == "Before January 1, 2026"
    assert labels["early"] == "January 1 to February 1, 2026"
    assert P.us_range(dt.date(2025, 11, 1), dt.date(2026, 2, 1)) == \
        "November 1, 2025, to February 1, 2026"


def test_the_history_years_reach_back_180_days_and_to_every_earlier_dump():
    assert P.history_years(CUT, []) == [2026]
    assert P.history_years(dt.date(2027, 3, 1), []) == [2026, 2027]
    assert P.history_years(CUT, [dt.date(2025, 11, 1)]) == [2025, 2026]
    assert P.history_years(dt.date(2026, 12, 15), []) == [2026, 2027]


def test_dates_parse_either_form_and_sort():
    assert P.parse_dates("2026-05-01,20260301") == [dt.date(2026, 3, 1),
                                                    dt.date(2026, 5, 1)]
    assert P.parse_dates(None) == []
    with pytest.raises(P.PlantedError):
        P.parse_dates("May 2026")


# ---------------------------------------------------------------------------
# The history reader
# ---------------------------------------------------------------------------

def history_row(entity: str, kind: str, ts: str, user: str, page_id: int | str,
                ns: int = 0, *, bot: str = "", user_historical: str | None = None,
                columns: int = P.HISTORY_COLUMNS) -> str:
    f = [""] * columns
    f[0], f[1], f[P.C_ENTITY], f[P.C_TYPE], f[P.C_TIMESTAMP] = \
        "enwiktionary", "", entity, kind, ts
    f[P.C_USER] = user
    f[P.C_USER_HISTORICAL] = user if user_historical is None else user_historical
    f[P.C_BOT] = bot
    f[P.C_PAGE_ID] = str(page_id)
    f[P.C_NAMESPACE] = str(ns)
    return "\t".join(f) + "\n"


def test_the_history_reader_keeps_each_pages_first_creation_in_namespace_0():
    lines = [
        history_row("revision", "create", "2026-01-01 00:00:01.0", "Editor A", 1),
        history_row("page", "create", "2026-03-04 05:06:07.0", "Editor A", 1),
        history_row("page", "create-page", "2026-03-04 05:06:07.0", "Editor A", 1),
        # created again later: the first creation counts
        history_row("page", "create", "2026-06-01 00:00:00.0", "Editor B", 1),
        history_row("page", "create", "2026-02-01 00:00:00.0", "Bot C", 2,
                    bot="name,group"),
        # no current name: the historical one
        history_row("page", "create", "2026-07-07 07:07:07.0", "", 3,
                    user_historical="Editor D"),
        # other namespaces never count, but the latest time does
        history_row("page", "create", "2026-10-30 00:00:00.0", "Editor E", 4, ns=14),
        history_row("page", "move", "2026-11-01 00:00:00.0", "Editor F", 1),
    ]
    created, last = P.read_creations(lines)
    assert created == {1: ("2026-03-04 05:06:07.0", "Editor A", False),
                       2: ("2026-02-01 00:00:00.0", "Bot C", True),
                       3: ("2026-07-07 07:07:07.0", "Editor D", False)}
    assert last == "2026-10-30 00:00:00.0"


def test_the_history_reader_stops_on_another_layout():
    with pytest.raises(P.PlantedError, match="columns"):
        P.read_creations([history_row("page", "create", "2026-03-04 00:00:00.0",
                                      "Editor A", 1, columns=80)])


def test_an_entrys_page_is_its_lowest_page_id():
    pages = [("salt", "salt", 30, 0, 1, ""), ("salt", "salt", 12, 0, 1, ""),
             ("pepper", "pepper", 0, 0, 1, ""), ("oil", "oil", 7, 0, 1, "")]
    assert P.first_pages(pages) == {"salt": 12, "oil": 7}


# ---------------------------------------------------------------------------
# The groups
# ---------------------------------------------------------------------------

def _evidence(path: Path, rows: dict[str, dict[str, int]], reg) -> Path:
    """A synthetic evidence matrix: every list column the registry names,
    0 unless a row sets it."""
    columns = ["wiktionary_english"]
    for s in reg:
        if s.kind in P.LIST_KINDS and s.family != "wiktionary":
            columns.append("scowl_tier" if s.id == "scowl" else s.id)
    columns = [c for c in columns if c != "english_openlist"]
    data = {"word": list(rows)}
    for c in columns:
        data[c] = [rows[w].get(c, 0) for w in rows]
    pq.write_table(pa.table(data), path)
    return path


def _group_rows(reg) -> dict[str, dict[str, int]]:
    withheld = _ids(reg, lambda s: s.withheld and s.family != P.TOURNAMENT_FAMILY)
    tournament = _ids(reg, lambda s: s.family == P.TOURNAMENT_FAMILY)
    return {
        "plainword": {"wiktionary_english": 1},
        "tierword": {"wiktionary_english": 1, "scowl_tier": 35},
        "lowtier": {"wiktionary_english": 1, "scowl_tier": -1},
        "openword": {"wiktionary_english": 1, "enable1": 1},
        "unknownword": {"wiktionary_english": 1, "wordnet": -1},
        "heldword": {"wiktionary_english": 1, withheld[0]: 1},
        "gameword": {"wiktionary_english": 1, tournament[0]: 1},
        "gameword-two": {"wiktionary_english": 1, tournament[-1]: 1,
                         "enable1": 1},
        "notwikt": {"wiktionary_english": 0},
    }


def test_without_the_overlay_only_the_open_lists_are_read(tmp_path):
    reg = _registry(overlay=False)
    rows = _group_rows(reg)
    pin = set(rows) - {"notwikt"}
    g = P.read_groups(_evidence(tmp_path / "e.parquet", rows, reg), pin, reg)
    assert not g.overlay and g.withheld_lists == 0
    assert set(g.sets) == {P.GROUP_ALL, P.GROUP_ONLY}
    # a withheld list's column is not read: its words count as only Wiktionary
    assert g.sets[P.GROUP_ONLY] == {"plainword", "lowtier", "unknownword",
                                    "heldword", "gameword"}
    assert "scowl_tier" in g.open_lists and "english_openlist" in g.not_in_matrix
    assert not set(g.open_lists) & set(_ids(reg, lambda s: s.withheld))


def test_with_the_overlay_every_list_is_read_and_the_tournament_group_is_formed(tmp_path):
    reg = _registry(overlay=True)
    rows = _group_rows(reg)
    pin = set(rows) - {"notwikt", "gameword-two"}
    g = P.read_groups(_evidence(tmp_path / "e.parquet", rows, reg), pin, reg)
    assert g.overlay and g.withheld_lists == len(_ids(reg, lambda s: s.withheld))
    assert g.sets[P.GROUP_ONLY] == {"plainword", "lowtier", "unknownword"}
    # the tournament group holds pin entries only
    assert g.sets[P.GROUP_TOURNAMENT] == {"gameword"}


def test_with_the_overlay_a_missing_withheld_column_stops_the_check(tmp_path):
    reg = _registry(overlay=True)
    withheld = _ids(reg, lambda s: s.withheld)
    table = pa.table({"word": ["plainword"], "wiktionary_english": [1]})
    pq.write_table(table, tmp_path / "e.parquet")
    with pytest.raises(P.PlantedError, match=withheld[0]):
        P.read_groups(tmp_path / "e.parquet", {"plainword"}, reg)


# ---------------------------------------------------------------------------
# The counts
# ---------------------------------------------------------------------------

def _scenario():
    """Eight entries on pages 1 to 8; each page's creation; two earlier dumps
    and a later one."""
    pin = {"oldword", "earlyword", "midword", "springword", "summerword",
           "julyword", "runword", "addedword"}
    pages = {k: i for i, k in enumerate(sorted(pin), 1)}
    when = {"earlyword": ("2026-01-15 00:00:00.0", "Editor A", False),
            "midword": ("2026-03-10 00:00:00.0", "Editor A", False),
            "springword": ("2026-05-03 00:00:00.0", "Editor B", False),
            "summerword": ("2026-06-20 00:00:00.0", "Bot C", True),
            "julyword": ("2026-07-15 00:00:00.0", "Editor B", False),
            "runword": ("2026-08-02 00:00:00.0", "Editor B", False)}
    creations = {pages[k]: c for k, c in when.items()}
    groups = {P.GROUP_ALL: pin,
              P.GROUP_ONLY: {"springword", "summerword", "julyword", "runword",
                             "midword"},
              P.GROUP_TOURNAMENT: {"oldword", "julyword"}}
    march = {"oldword", "earlyword"}                      # addedword not yet English
    may = march | {"midword", "addedword"}
    later = pin - {"julyword", "runword"}
    return pin, pages, creations, groups, march, may, later


def test_every_count_on_a_small_scenario():
    pin, pages, creations, groups, march, may, later = _scenario()
    m = P.measure(cut=CUT, coverage_start=JAN1, groups=groups, cut_pages=pages,
                  creations=creations,
                  earlier={dt.date(2026, 3, 1): march, dt.date(2026, 5, 1): may},
                  later=(dt.date(2026, 12, 1), later))
    assert m.sizes == {P.GROUP_ALL: 8, P.GROUP_ONLY: 5, P.GROUP_TOURNAMENT: 2}
    assert dict(m.buckets[P.GROUP_ALL]) == {"before": 2, "early": 1, "d180": 1,
                                             "d90": 2, "d30": 1, "after": 1}
    assert dict(m.buckets[P.GROUP_TOURNAMENT]) == {"before": 1, "d30": 1}
    assert m.recent[P.GROUP_ALL] == {"Editor B": 3, "Bot C": 1}
    assert m.recent_bots[P.GROUP_ALL] == 1
    assert m.still[P.GROUP_ALL] == 6 and m.recent_still[P.GROUP_ALL] == 2
    assert m.gone_by[P.GROUP_ALL] == {"Editor B": 2}
    # not English on March 1: six entries; midword, springword, summerword,
    # julyword, and runword are pages created since; addedword's page is older
    assert m.sections[dt.date(2026, 3, 1)][P.GROUP_ALL] == (6, 5)
    assert m.sections[dt.date(2026, 5, 1)][P.GROUP_ALL] == (4, 4)
    assert m.sections[dt.date(2026, 3, 1)][P.GROUP_ONLY] == (5, 5)
    assert m.missing_from_cut == 0
    assert [r[0] for r in m.rows] == ["springword", "summerword", "julyword",
                                      "runword"]
    assert m.rows[1] == ("summerword", pages["summerword"],
                         "2026-06-20 00:00:00.0", "Bot C", True, True)
    assert m.rows[2][-1] is False


def test_ties_among_accounts_are_listed_in_name_order():
    counts = collections.Counter(
        {"Editor C": 1, "Editor A": 1, "Editor B": 2, "Editor D": 1})
    assert P.largest(counts, 3) == [("Editor B", 2), ("Editor A", 1),
                                    ("Editor C", 1)]


def test_a_pin_entry_the_dump_lacks_is_counted():
    pin, pages, creations, groups, *_ = _scenario()
    del pages["oldword"]
    m = P.measure(cut=CUT, coverage_start=JAN1, groups=groups, cut_pages=pages,
                  creations=creations)
    assert m.missing_from_cut == 1
    assert m.buckets[P.GROUP_ALL]["before"] == 2
    assert m.later is None and not m.sections


def _many(n_recent: int, top: int, gone: int, older: int = 0):
    """An only-Wiktionary group of 1,000 entries: `n_recent` recent ones,
    `top` of them by one account, `gone` of them gone by the later dump, and
    `older` entries new since March whose pages are older."""
    keys = [f"w{i:04d}x" for i in range(1000)]
    pages = {k: i + 1 for i, k in enumerate(keys)}
    creations = {}
    for i, k in enumerate(keys[:n_recent]):
        user = "Editor A" if i < top else f"Editor {i}"
        creations[pages[k]] = ("2026-06-01 00:00:00.0", user, False)
    for k in keys[n_recent:n_recent + 100]:
        creations[pages[k]] = ("2026-03-15 00:00:00.0", "Editor Z", False)
    march = set(keys[n_recent + 100 + older:])
    later = set(keys) - set(keys[:gone])
    groups = {P.GROUP_ALL: set(keys), P.GROUP_ONLY: set(keys)}
    return P.measure(cut=CUT, coverage_start=JAN1, groups=groups,
                     cut_pages=pages, creations=creations,
                     earlier={dt.date(2026, 3, 1): march},
                     later=(dt.date(2026, 12, 1), later))


def test_the_signs_flag_a_measure_past_its_limit():
    quiet = {s.name: s.result for s in P.signs(_many(0, 0, 0))}
    assert quiet["Recent entries' share of the entries only Wiktionary lists"] == "ok"
    assert all(r.startswith(("ok", "not judged")) for r in quiet.values())
    loud = {s.name.split(" on ")[0]: s.result
            for s in P.signs(_many(200, 120, 20, older=100))}
    assert loud["Recent entries' share of the entries only Wiktionary lists"] \
        == "look closer"
    assert loud["The largest account's share of the recent entries"] == "look closer"
    assert loud["Recent entries still English"] == "look closer"
    assert loud["Older pages' share of the entries not English"] == "look closer"
    calm = {s.name.split(" on ")[0]: s.result for s in P.signs(_many(25, 1, 0))}
    assert calm["Recent entries' share of the entries only Wiktionary lists"] == "ok"
    assert calm["The largest account's share of the recent entries"].startswith(
        "not judged")


def test_the_report_hides_the_tournament_groups_small_counts():
    pin, pages, creations, groups, march, may, later = _scenario()
    m = P.measure(cut=CUT, coverage_start=JAN1, groups=groups, cut_pages=pages,
                  creations=creations, earlier={dt.date(2026, 3, 1): march},
                  later=(dt.date(2026, 12, 1), later))
    g = P.Groups(sets=groups, open_lists=["enable1"], withheld_lists=5,
                 not_in_matrix=[], overlay=True)
    text = P.render(m, groups=g, inputs=["- inputs"], commit="abc1234",
                    today=dt.date(2026, 12, 9))
    rows = [line for line in text.splitlines()
            if line.startswith("| Also in a tournament list")]
    assert len(rows) == 4                     # creation, recent, still, sections
    for row in rows:
        cells = [c.strip() for c in row.strip("|").split("|")][1:]
        assert all(c == "fewer than 10" for c in cells), row
    # the tournament group's accounts are never named
    assert "Also in a tournament list, the five largest" not in text
    assert "December 9, 2026" in text and "Editor B 3" in text


def test_without_the_overlay_the_report_says_which_lists_it_read():
    pin, pages, creations, groups, *_ = _scenario()
    del groups[P.GROUP_TOURNAMENT]
    m = P.measure(cut=CUT, coverage_start=JAN1, groups=groups, cut_pages=pages,
                  creations=creations)
    g = P.Groups(sets=groups, open_lists=["enable1"], withheld_lists=0,
                 not_in_matrix=["english_openlist"], overlay=False)
    text = P.render(m, groups=g, inputs=[], commit="abc1234",
                    today=dt.date(2026, 12, 9))
    assert P.OPEN_ONLY_LABEL in text and P.LABELS[P.GROUP_TOURNAMENT] not in text
    assert "the private overlay was not loaded" in text


# ---------------------------------------------------------------------------
# A whole run on a synthetic archive root
# ---------------------------------------------------------------------------

def xml_page(title: str, page_id: int, english: bool = True) -> str:
    text = "==English==\n===Noun===\nx" if english else "==French==\n===Noun===\nx"
    return (f"  <page>\n    <title>{title}</title>\n    <ns>0</ns>\n"
            f"    <id>{page_id}</id>\n    <revision>\n      <id>{page_id + 900}</id>\n"
            f"      <timestamp>2026-07-01T00:00:00Z</timestamp>\n"
            f'      <text bytes="1" xml:space="preserve">{text}</text>\n'
            f"    </revision>\n  </page>\n")


def _write_bz2(path: Path, text: str) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = bz2.compress(text.encode("utf-8"))
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def _archive(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    """A root with the dumps of March 1, August 1, and December 1, 2026, and
    a 2026 history file, and its manifest."""
    root = tmp_path / "root"
    english = {
        "20260301": [("oldword", 1), ("earlyword", 2), ("addedword", 8, False)],
        "20260801": [("oldword", 1), ("earlyword", 2), ("midword", 3),
                     ("springword", 4), ("summerword", 5), ("julyword", 6),
                     ("runword", 7), ("addedword", 8), ("two words", 9)],
        "20261201": [("oldword", 1), ("earlyword", 2), ("midword", 3),
                     ("springword", 4), ("summerword", 5), ("addedword", 8)],
    }
    manifest = {}
    for v, pages in english.items():
        xml = "<mediawiki>\n" + "".join(
            xml_page(t, pid, *(rest or [True])) for t, pid, *rest in pages
        ) + "</mediawiki>\n"
        rel = P.DUMP_REL.format(v=v)
        manifest[rel] = _write_bz2(root / rel, xml)
    rows = [history_row("page", "create", ts, user, pid, bot=bot)
            for pid, ts, user, bot in [
                (2, "2026-01-15 00:00:00.0", "Editor A", ""),
                (3, "2026-03-10 00:00:00.0", "Editor A", ""),
                (4, "2026-05-03 00:00:00.0", "Editor B", ""),
                (5, "2026-06-20 00:00:00.0", "Bot C", "name"),
                (6, "2026-07-15 00:00:00.0", "Editor B", ""),
                (7, "2026-08-02 00:00:00.0", "Editor B", ""),
                (9, "2026-10-31 00:00:00.0", "Editor D", "")]]
    rel = ("wiktionary/mediawiki_history-2026-11/"
           "2026-11.enwiktionary.2026.tsv.bz2")
    manifest[rel] = _write_bz2(root / rel, "".join(rows))
    (root / "MANIFEST.sha256").write_text(
        "".join(f"{sha}  ./{rel}\n" for rel, sha in manifest.items()))
    return root, manifest


def _pin(tmp_path: Path, reg, built_from: str) -> Path:
    pin = tmp_path / "pin"
    derived = pin / "cache" / "derived"
    derived.mkdir(parents=True)
    words = ["addedword", "earlyword", "julyword", "midword", "oldword",
             "runword", "springword", "summerword"]
    (derived / "wiktionary_english_all.txt").write_text("\n".join(words) + "\n")
    (derived / "wiktionary_english.meta.json").write_text(
        json.dumps({"artifact_sha256": built_from}))
    tournament = _ids(reg, lambda s: s.family == P.TOURNAMENT_FAMILY)
    rows = {w: {"wiktionary_english": 1} for w in words}
    rows["oldword"]["enable1"] = 1
    rows["julyword"][tournament[0]] = 1
    _evidence(pin / "evidence.parquet", rows, reg)
    return pin


def _run(tmp_path, reg, *, out=None, jobs=1, root=None, pin=None, **kw):
    if root is None:
        root, manifest = _archive(tmp_path)
        pin = _pin(tmp_path, reg, manifest[P.DUMP_REL.format(v="20260801")])
    logs = []
    report = P.run(cut=CUT, earlier=kw.get("earlier", [dt.date(2026, 3, 1)]),
                   later=kw.get("later", dt.date(2026, 12, 1)), pin_dir=pin,
                   out=out or tmp_path / "private" / "out", roots=[root],
                   registry=reg, jobs=jobs, log=logs.append,
                   today=dt.date(2026, 12, 9))
    return report, logs, root, pin


def test_a_whole_run_writes_the_report_and_the_rows(tmp_path):
    reg = _registry(overlay=True)
    report, logs, root, pin = _run(tmp_path, reg)
    text = report.read_text()
    assert "# Planted-entry check: the English Wiktionary dump of August 1, 2026" in text
    assert "| All pin English entries | 8 | 2 | 1 | 1 | 2 | 1 | 1 |" in text
    assert "| Only Wiktionary lists them | 6 | 1 | 1 | 1 | 2 | 0 | 1 |" in text
    assert "Not English on March 1, 2026" in text
    assert "| All pin English entries | 6 (75.00%) | 5 | 1 |" in text
    assert "namespace 0, January 1 to October 31, 2026:" in text
    tsv = (report.parent / "recent-entries.tsv").read_text().splitlines()
    assert tsv[0] == "key\tpage_id\tcreated\tcreator\tbot\tstill_english_20261201"
    assert tsv[1:] == [
        "springword\t4\t2026-05-03 00:00:00.0\tEditor B\tno\tyes",
        "summerword\t5\t2026-06-20 00:00:00.0\tBot C\tyes\tyes",
        "julyword\t6\t2026-07-15 00:00:00.0\tEditor B\tno\tno",
        "runword\t7\t2026-08-02 00:00:00.0\tEditor B\tno\tno"]
    # a second run reads no input again and writes the same report
    again, logs2, *_ = _run(tmp_path, reg, out=report.parent, root=root,
                            pin=pin)
    assert again.read_text() == text
    assert sum("read from work/" in line for line in logs2) == 4


def test_a_run_reads_its_inputs_in_parallel(tmp_path):
    reg = _registry(overlay=False)
    report, logs, *_ = _run(tmp_path, reg, jobs=2)
    assert sum(line.endswith(": done") for line in logs) == 4
    assert P.OPEN_ONLY_LABEL in report.read_text()


def test_the_output_must_be_outside_every_repository(tmp_path):
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    with pytest.raises(P.PlantedError, match="git repository"):
        _run(tmp_path, _registry(False), out=tmp_path / "repo" / "out")


def test_a_pin_built_from_another_dump_stops_the_check(tmp_path):
    reg = _registry(False)
    root, manifest = _archive(tmp_path)
    pin = _pin(tmp_path, reg, "0" * 64)
    with pytest.raises(P.PlantedError, match="another dump"):
        P.run(cut=CUT, earlier=[], later=None, pin_dir=pin,
              out=tmp_path / "out", roots=[root], registry=reg, jobs=1,
              log=lambda *_: None)


def test_an_input_that_does_not_match_its_manifest_stops_the_check(tmp_path):
    reg = _registry(False)
    root, manifest = _archive(tmp_path)
    pin = _pin(tmp_path, reg, manifest[P.DUMP_REL.format(v="20260801")])
    rel = P.DUMP_REL.format(v="20261201")
    (root / rel).write_bytes(bz2.compress(b"<mediawiki>\n</mediawiki>\n"))
    with pytest.raises(P.PlantedError, match="manifest"):
        P.run(cut=CUT, earlier=[], later=dt.date(2026, 12, 1), pin_dir=pin,
              out=tmp_path / "out", roots=[root], registry=reg, jobs=1,
              log=lambda *_: None)


def test_a_missing_dump_or_history_year_stops_the_check(tmp_path):
    reg = _registry(False)
    root, manifest = _archive(tmp_path)
    pin = _pin(tmp_path, reg, manifest[P.DUMP_REL.format(v="20260801")])
    args = dict(cut=CUT, later=None, pin_dir=pin, out=tmp_path / "out",
                roots=[root], registry=reg, jobs=1, log=lambda *_: None)
    with pytest.raises(P.PlantedError, match="in no archive root"):
        P.run(earlier=[dt.date(2026, 5, 1)], **args)
    (pin / "cache" / "derived" / "wiktionary_english.meta.json").unlink()
    with pytest.raises(P.PlantedError, match="2025"):
        P.run(earlier=[], **{**args, "cut": dt.date(2026, 3, 1)})


def test_a_history_that_ends_before_the_dump_stops_the_check(tmp_path):
    reg = _registry(False)
    root, manifest = _archive(tmp_path)
    rel = ("wiktionary/mediawiki_history-2026-11/"
           "2026-11.enwiktionary.2026.tsv.bz2")
    sha = _write_bz2(root / rel, history_row(
        "page", "create", "2026-07-01 00:00:00.0", "Editor A", 2))
    manifest[rel] = sha
    (root / "MANIFEST.sha256").write_text(
        "".join(f"{s}  ./{r}\n" for r, s in manifest.items()))
    pin = _pin(tmp_path, reg, manifest[P.DUMP_REL.format(v="20260801")])
    with pytest.raises(P.PlantedError, match="before the dump"):
        P.run(cut=CUT, earlier=[], later=None, pin_dir=pin,
              out=tmp_path / "out", roots=[root], registry=reg, jobs=1,
              log=lambda *_: None)


def test_the_command_line_runs_with_a_private_registry(tmp_path, capsys,
                                                      monkeypatch):
    monkeypatch.delenv("CEOL_CHECKPOINTS", raising=False)
    root, manifest = _archive(tmp_path)
    reg = _registry(True)
    pin = _pin(tmp_path, reg, manifest[P.DUMP_REL.format(v="20260801")])
    private = tmp_path / "registry"
    private.mkdir()
    (private / "withheld.toml").write_text("")
    code = P.main(["--cut", "2026-08-01", "--earlier", "2026-03-01",
                   "--later", "20261201", "--pin", str(pin),
                   "--out", str(tmp_path / "out"), "--archive", str(root),
                   "--private-registry", str(private), "--jobs", "1"])
    assert code == 0
    text = (tmp_path / "out" / "PLANTED-CHECK.md").read_text()
    assert P.LABELS[P.GROUP_TOURNAMENT] in text
    printed = capsys.readouterr()
    assert "report:" in printed.out and "Editor" not in printed.out
    # no output folder and no checkpoints folder: the command says so
    code = P.main(["--cut", "2026-08-01", "--pin", str(pin), "--archive",
                   str(root), "--private-registry", str(tmp_path / "none")])
    assert code == 1 and "--out" in capsys.readouterr().err
