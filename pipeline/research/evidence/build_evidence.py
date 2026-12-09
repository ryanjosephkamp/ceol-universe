"""
C4 step 1: the evidence matrix over the pinned universe, under C-010.

E[word, detector] ∈ {1, 0, NA(-1)} for the twelve binary detectors, plus
the SCOWL ordinal tier (-1 NA · 0 absent · else smallest containing size)
and the all-languages Wiktionary title screen. Lookup is exact
CEOL-normalized key equality; NA placement follows the C-010
applicability table, which this module DERIVES from the measured derived
sets — the decision entry and the build can therefore be cross-checked
against each other by the enforcer, and a drifted source breaks the build
rather than the semantics.

Cross-checks carried by the build (all hard errors):
- every derived set matches the sha256s and the count its own meta records
  (the record the census ingest or the checkpoint's derive step wrote
  beside it);
- every detector's vocabulary is contained in the pinned universe —
  except WordNet's newly-visible exception lemmas, which are reported and
  committed as intake candidates (they are wordnet-attested, hence
  redistributable). A checkpoint (research/pin_sources.py) measures a
  previous pin's rows again, so a string a source lists now that no row
  holds is a candidate for a later version: it is counted per detector
  (`outside_rows`), not refused;
- the twelve detector columns reproduce the EOL evidence matrix's
  per-detector totals digit-for-digit on the shared 9,787,841-word frame,
  for every detector whose set was derived from the same input file as the
  EOL's (the 2 metas' artifact sha256s). A detector read from another
  input (a later version of its source) has its 2 totals recorded and
  marked not comparable.

Run:  python -m research.evidence.build_evidence
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from ceol.grammar import CENSUS_CLASSES
from ceol.ingest.common import DERIVED_DIR, EOL_REPO, sha256_file
from research.universe import repin
from ceol.ingest.evidence_sources import (EOL_DERIVED_PINS, SCOWL_TIERS_TSV,
                                          read_eol_derived)

REPO = Path(__file__).resolve().parents[2]
DATA_DIR = REPO / "data"
EVIDENCE_DIR = REPO / "research" / "evidence"
UNIVERSE_PARQUET = DATA_DIR / "universe.parquet"
EOL_EVIDENCE = EOL_REPO / "research" / "data" / "evidence.parquet"

#: Column order of the twelve binary detectors (EOL order, web2a after web2).
DETECTORS = ("wordnet", "wiktionary_english", "web2", "web2a",
             "hunspell_en_US", "hunspell_en_GB", "hunspell_en_CA",
             "hunspell_en_AU", "enable1", "sowpods_legacy", "nwl2023",
             "csw21")

#: Class flags a word can carry: the six census classes, the s-final
#: diagnostic (emitted by classes() alongside apostrophe-form), and the
#: synthetic "plain".
ALL_FLAGS = tuple(CENSUS_CLASSES) + ("s-final", "plain")

#: Recorded format/scope accounts for measured-zero cells (C-010). A cell
#: is NA iff measured zero AND its account appears here; a zero without an
#: account, or an account without a zero, is a build error.
BLINDNESS_ACCOUNTS = {
    "wordnet": {"accented", "ligature", "diaeresis"},
    "web2": {"accented", "contraction", "apostrophe-form", "s-final",
             "ligature", "diaeresis"},
    "web2a": {"accented", "contraction", "apostrophe-form", "s-final",
              "ligature", "diaeresis", "plain"},
    "hunspell_en_US": {"hyphenated", "accented", "ligature", "diaeresis"},
    "hunspell_en_GB": {"ligature"},
    "hunspell_en_CA": {"hyphenated", "accented", "ligature", "diaeresis"},
    "hunspell_en_AU": {"hyphenated", "accented", "ligature", "diaeresis"},
    "enable1": {"hyphenated", "accented", "contraction", "apostrophe-form",
                "s-final", "ligature", "diaeresis"},
    "sowpods_legacy": {"hyphenated", "accented", "contraction",
                       "apostrophe-form", "s-final", "ligature", "diaeresis"},
    "nwl2023": {"hyphenated", "accented", "contraction", "apostrophe-form",
                "s-final", "ligature", "diaeresis"},
    "csw21": {"hyphenated", "accented", "contraction", "apostrophe-form",
              "s-final", "ligature", "diaeresis"},
    "wiktionary_english": set(),
    "scowl": {"hyphenated", "ligature"},
}

#: The census sets held to their metas (the word lists the EOL derives,
#: read by read_eol_derived, are held to theirs there).
RECORDED_SETS = ("wiktionary_english", "wordnet", "web2", "web2a",
                 "hunspell_en_US", "hunspell_en_GB", "hunspell_en_CA",
                 "hunspell_en_AU", "scowl", "wiktionary_titles", "wordfreq")
#: the space census's record of the English Wiktionary extraction, which
#: names the sha256 of its full list of English entries
WIKTIONARY_CENSUS = REPO.parent / "reference" / "research" / "space_census" / \
    "wiktionary_census.json"
#: The detectors whose set is the EOL's own derived list (read_eol_derived).
EOL_LISTS = ("enable1", "sowpods_legacy", "nwl2023", "csw21")
EOL_DERIVED = EOL_REPO / ".cache" / "sources" / "derived"


def _meta(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def check_recorded(src: str, words: set[str]) -> int:
    """A census set against its meta: each file's sha256 and the set's
    size. The meta is the pin's record of the set (C1; a checkpoint's
    derive step writes its own)."""
    meta = _meta(DERIVED_DIR / f"{src}.meta.json")
    if src == "wiktionary_english":
        # the full list of English entries, which the build reads: its
        # sha256 is in a checkpoint's meta, else in the census record
        full = meta.get("english_all_sha256") or json.loads(
            WIKTIONARY_CENSUS.read_text(encoding="utf-8")
        )["anchor"]["english_all"]["sha256"]
        files = {"wiktionary_english.txt": meta["derived_sha256"],
                 "wiktionary_english_all.txt": full}
        want = meta["english_entries_all"]
    else:
        files = {f"{src}.txt": meta["derived_sha256"],
                 f"{src}_plain.txt": meta["plain_sha256"]}
        want = meta["record_count"] + meta["plain_az"]
    for name, sha in files.items():
        if sha256_file(DERIVED_DIR / name) != sha:
            raise RuntimeError(f"{name}: its sha256 is not the one its meta "
                               "records")
    if len(words) != want:
        raise RuntimeError(f"{src}: {len(words):,} words != recorded {want:,}")
    return want


def same_input(src: str) -> bool:
    """Whether this build's set of `src` was derived from the input file the
    EOL's evidence matrix measured: the 2 metas name the same artifact (and,
    for a hunspell dictionary, the same .aff). For a list the EOL derives,
    whether the list read is the one its meta records. A meta that is absent
    or names no artifact raises: only a recorded difference answers no."""
    eol_meta_path = EOL_DERIVED / f"{src}.meta.json"
    if not eol_meta_path.exists():
        raise RuntimeError(f"{src}: the EOL has no meta for it, so its input "
                           "cannot be compared")
    eol = _meta(eol_meta_path)
    if src in EOL_LISTS:
        # a checkpoint derives these lists itself, and its meta beside each
        # names the EOL's derived sha256 it stands in for
        want = eol.get("openlist_derived_sha256", eol.get("derived_sha256"))
        if want is None:
            raise RuntimeError(f"{src}: its meta names no derived sha256")
        return sha256_file(EOL_DERIVED / f"{src}.txt") == want
    mine = _meta(DERIVED_DIR / f"{src}.meta.json")
    keys = ("artifact_sha256", "aff_sha256") if src.startswith("hunspell_") \
        else ("artifact_sha256",)
    absent = [k for k in keys if mine.get(k) is None or eol.get(k) is None]
    if absent:
        # only a recorded difference makes a detector not comparable
        raise RuntimeError(f"{src}: a meta lacks {', '.join(absent)}, so its "
                           "input cannot be compared with the EOL's")
    if screened_out(mine):
        return False                  # the same dump, less the screened keys
    return all(mine[k] == eol[k] for k in keys)


def screened_out(meta: dict) -> bool:
    """Whether a checkpoint's Wiktionary screens left entries out of the
    set (its pending entries and the maintainer's keys)."""
    screens = meta.get("screens") or {}
    return bool(screens.get("maturity", {}).get("pending") or
                screens.get("maintainer", {}).get("keys_left"))


def in_checkpoint() -> bool:
    """A checkpoint measures a previous pin's rows again
    (research/pin_sources.py)."""
    from research import pin_sources
    return pin_sources.checkpoint() is not None


def _read_lines(path: Path) -> set[str]:
    with open(path, encoding="utf-8") as f:
        return {line.rstrip("\n") for line in f if line.strip()}


def _class_counts(words: set[str]) -> dict[str, int]:
    from ceol.grammar import classes as class_flags
    counts: dict[str, int] = {f: 0 for f in ALL_FLAGS}
    for w in words:
        flags = class_flags(w)
        if not flags:
            counts["plain"] += 1
        else:
            for f in flags:
                counts[f] += 1
    return counts


def load_sources() -> tuple[dict[str, set[str]], dict[str, set[str]], dict]:
    """Detector sets + applicability, derived and verified."""
    sets: dict[str, set[str]] = {}
    for src in ("wiktionary_english",):
        sets[src] = _read_lines(DERIVED_DIR / "wiktionary_english_all.txt")
    for src in ("wordnet", "web2", "web2a", "hunspell_en_US",
                "hunspell_en_GB", "hunspell_en_CA", "hunspell_en_AU"):
        sets[src] = (_read_lines(DERIVED_DIR / f"{src}.txt")
                     | _read_lines(DERIVED_DIR / f"{src}_plain.txt"))
    for src in ("enable1", "sowpods_legacy", "nwl2023", "csw21"):
        sets[src] = read_eol_derived(src)
    scowl_set = (_read_lines(DERIVED_DIR / "scowl.txt")
                 | _read_lines(DERIVED_DIR / "scowl_plain.txt"))

    for src in RECORDED_SETS:
        if src in sets or src == "scowl":
            check_recorded(src, scowl_set if src == "scowl" else sets[src])

    applicability: dict[str, list[str]] = {}
    measured: dict[str, dict[str, int]] = {}
    for src in DETECTORS + ("scowl",):
        words = scowl_set if src == "scowl" else sets[src]
        counts = _class_counts(words)
        measured[src] = counts
        blind = BLINDNESS_ACCOUNTS[src]
        applicable = []
        for flag in ALL_FLAGS:
            if counts[flag] == 0 and flag not in blind:
                raise RuntimeError(
                    f"{src}: measured zero on {flag!r} with no recorded "
                    "blindness account — C-010 rule violated")
            if counts[flag] > 0 and flag in blind:
                raise RuntimeError(
                    f"{src}: {counts[flag]:,} {flag!r} words but the cell "
                    "is declared blind — C-010 rule violated")
            if flag not in blind:
                applicable.append(flag)
        applicability[src] = applicable

    screen = (_read_lines(DERIVED_DIR / "wiktionary_titles.txt")
              | _read_lines(DERIVED_DIR / "wiktionary_titles_plain.txt"))
    check_recorded("wiktionary_titles", screen)
    return sets, {"scowl": scowl_set, "screen": screen}, {
        "applicability": applicability, "measured_classes": measured}


def build() -> dict:
    import numpy as np
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    sets, aux, meta = load_sources()
    applicability = {src: set(v) for src, v in meta["applicability"].items()}
    scowl_set, screen = aux["scowl"], aux["screen"]
    tiers: dict[str, int] = {}
    with open(SCOWL_TIERS_TSV, encoding="utf-8") as f:
        for line in f:
            w, t = line.rstrip("\n").split("\t")
            tiers[w] = int(t)
    if set(tiers) != scowl_set:
        raise RuntimeError("scowl tier map does not cover the scowl set")

    uni = pq.read_table(UNIVERSE_PARQUET,
                        columns=["word", "classes", "is_restricted"])
    n = uni.num_rows
    universe_words = set(uni.column("word").to_pylist())

    # -- containment: every detector vocabulary must be inside the pin,
    #    except wordnet's newly-visible exception lemmas (reported) and the
    #    strings the re-pin to the EOL's revision removed (counted).
    left = repin.left_strings()
    if left & universe_words:
        raise RuntimeError("a string the re-pin removed is in the pin")
    checkpoint = in_checkpoint()
    beyond: dict[str, set[str]] = {}
    listed_left: set[str] = set()
    outside_rows: dict[str, int] = {}
    for src in DETECTORS:
        out = sets[src] - universe_words
        listed_left |= out & left
        out -= left
        if src == "wordnet":
            beyond[src] = out
        elif out and checkpoint:
            outside_rows[src] = len(out)      # candidates; never named
        elif out:
            raise RuntimeError(f"{src}: {len(out):,} words outside the "
                               f"pinned universe: {sorted(out)[:5]}")
    scowl_out = scowl_set - universe_words
    listed_left |= scowl_out & left
    scowl_out -= left
    if scowl_out and checkpoint:
        outside_rows["scowl"] = len(scowl_out)
    elif scowl_out:
        raise RuntimeError(f"scowl: {len(scowl_out):,} outside the universe")
    wordnet_beyond = sorted(beyond["wordnet"])
    with open(EVIDENCE_DIR / "wordnet_beyond_frame.txt", "w",
              encoding="utf-8") as f:
        for w in wordnet_beyond:
            f.write(w + "\n")

    # -- the matrix ---------------------------------------------------------
    words = uni.column("word").to_pylist()
    classes_col = uni.column("classes").to_pylist()
    cols = {src: np.empty(n, dtype=np.int8) for src in DETECTORS}
    tier_col = np.empty(n, dtype=np.int16)
    screen_col = np.empty(n, dtype=np.int8)
    fires = {src: 0 for src in DETECTORS}
    na_counts = {src: 0 for src in DETECTORS}
    n_all_zero = 0

    for i, (w, cls) in enumerate(zip(words, classes_col)):
        flags = frozenset(cls.split(";")) if cls else frozenset(("plain",))
        positive = False
        for src in DETECTORS:
            if flags <= applicability[src]:
                hit = w in sets[src]
                cols[src][i] = 1 if hit else 0
                if hit:
                    fires[src] += 1
                    positive = True
            else:
                cols[src][i] = -1
                na_counts[src] += 1
        if flags <= applicability["scowl"]:
            t = tiers.get(w, 0)
            tier_col[i] = t
            if t:
                positive = True
        else:
            tier_col[i] = -1
        screen_col[i] = 1 if w in screen else 0
        if not positive:
            n_all_zero += 1

    # -- EOL reproduction: shared-frame totals, digit for digit -------------
    eol_words = set(pq.read_table(EOL_EVIDENCE, columns=["word"])
                    .column("word").to_pylist())
    eol_table = pq.read_table(
        EOL_EVIDENCE, columns=[d for d in DETECTORS if d != "web2a"]
        + ["scowl_tier"])
    reproduction = {}
    for src in DETECTORS:
        if src == "web2a":
            continue
        eol_total = pc.sum(eol_table.column(src)).as_py()
        mine = len(sets[src] & eol_words)
        reproduction[src] = {"eol": int(eol_total), "ceol_on_frame": mine}
        if not same_input(src):
            if not checkpoint:
                # a reproduction reads the EOL's own inputs, every one
                raise RuntimeError(f"{src}: not the input the EOL's evidence "
                                   "matrix read, by the 2 metas")
            # a later version of the source than the EOL measured: the 2
            # totals are recorded, and differ by what the source changed
            reproduction[src]["comparable"] = False
            continue
        if int(eol_total) != mine:
            raise RuntimeError(f"EOL reproduction FAILED for {src}: "
                               f"{eol_total:,} != {mine:,}")
    # scowl is NOT like-for-like by design: the census's C-005 inclusion
    # rule (words + contractions, every category) is wider than the EOL's
    # six *-words families. The reproduction check is therefore the EOL's
    # own tier map against its own frame; the CEOL surplus on the shared
    # frame is reported with its explanation, and tier AGREEMENT on every
    # shared word is already asserted at ingest (eol_comparison: higher=0,
    # eol_only=0).
    eol_tier_nonzero = pc.sum(
        pc.cast(pc.not_equal(eol_table.column("scowl_tier"), 0),
                pa.int64())).as_py()
    eol_tiermap_words = set()
    with open(EOL_REPO / ".cache" / "sources" / "derived" /
              "scowl_tiers.tsv", encoding="utf-8") as f:
        for line in f:
            eol_tiermap_words.add(line.split("\t")[0])
    eol_map_on_frame = len(eol_tiermap_words & eol_words)
    ceol_on_frame = len(scowl_set & eol_words)
    reproduction["scowl_tier_nonzero"] = {
        "eol": int(eol_tier_nonzero),
        "eol_tiermap_on_frame": eol_map_on_frame,
        "ceol_on_frame": ceol_on_frame,
        "ceol_surplus_from_wider_inclusion": ceol_on_frame - eol_map_on_frame,
    }
    if int(eol_tier_nonzero) != eol_map_on_frame:
        # the EOL's own tier map against its own frame: no CEOL set enters
        raise RuntimeError("EOL reproduction FAILED for scowl_tier")
    del eol_tiermap_words
    del eol_words, eol_table

    # -- SR2 analogue -------------------------------------------------------
    wordfreq_full = (_read_lines(DERIVED_DIR / "wordfreq.txt")
                     | _read_lines(DERIVED_DIR / "wordfreq_plain.txt"))
    check_recorded("wordfreq", wordfreq_full)
    no_corpus = np.fromiter((w not in wordfreq_full for w in words),
                            dtype=bool, count=n)
    binary_zero = np.ones(n, dtype=bool)
    for src in DETECTORS:
        binary_zero &= cols[src] != 1
    binary_zero &= tier_col <= 0
    sr2_a = int(binary_zero.sum())
    sr2_b_upper = int((binary_zero & no_corpus).sum())
    assert sr2_a == n_all_zero

    # -- patterns -----------------------------------------------------------
    stacked = np.stack([cols[src] for src in DETECTORS], axis=1)
    patterns = len(np.unique(stacked, axis=0))

    table = pa.table({
        "word": uni.column("word"), "is_restricted":
            uni.column("is_restricted"),
        **{src: pa.array(cols[src]) for src in DETECTORS},
        "scowl_tier": pa.array(tier_col),
        "wikt_title_screen": pa.array(screen_col),
    })
    out_path = DATA_DIR / "evidence.parquet"
    pq.write_table(table, out_path, compression="zstd")

    evidence = {
        "generated_by": "research/evidence/build_evidence.py",
        "decision": "C-010",
        "universe_rows": n,
        "detectors": list(DETECTORS),
        "applicability": meta["applicability"],
        "measured_classes": meta["measured_classes"],
        "fires": fires,
        "na_counts": na_counts,
        "eol_reproduction": reproduction,
        "sr2": {
            "reading_a_rows": sr2_a,
            "reading_a_pct": round(100 * sr2_a / n, 2),
            "reading_b_upper_rows": sr2_b_upper,
            "reading_b_upper_pct": round(100 * sr2_b_upper / n, 2),
            "note": ("reading B finalized in step 2 once Google Books "
                     "presence exists; the upper bound can only shrink"),
        },
        "binary_pattern_count": patterns,
        "wordnet_beyond_frame": len(wordnet_beyond),
        "listed_left_by_repin": len(listed_left),
        **({"outside_rows": dict(sorted(outside_rows.items()))}
           if checkpoint else {}),
        "screen_hits": int(screen_col.sum()),
        "artifacts": {
            "evidence_parquet_sha256": sha256_file(out_path),
            "wordnet_beyond_frame_sha256":
                sha256_file(EVIDENCE_DIR / "wordnet_beyond_frame.txt"),
        },
    }
    evidence["doc_figures"] = {
        "universe_rows": n,
        "binary_pattern_count": patterns,
        "wordnet_beyond_frame": len(wordnet_beyond),
        "sr2_reading_a_pct": evidence["sr2"]["reading_a_pct"],
        "sr2_b_upper_pct": evidence["sr2"]["reading_b_upper_pct"],
        "screen_hits": int(screen_col.sum()),
        "scowl_on_frame":
            reproduction["scowl_tier_nonzero"]["eol_tiermap_on_frame"],
        "scowl_ceol_surplus": reproduction["scowl_tier_nonzero"][
            "ceol_surplus_from_wider_inclusion"],
        "scowl_total": len(scowl_set),
        **{f"fires_{s}": fires[s] for s in DETECTORS},
        **{f"na_{s}": na_counts[s] for s in DETECTORS},
    }
    (EVIDENCE_DIR / "evidence.json").write_text(
        json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    return evidence


def main() -> int:
    ev = build()
    print(f"[evidence] {ev['universe_rows']:,} rows × {len(ev['detectors'])} "
          f"binary detectors + tier + screen; {ev['binary_pattern_count']:,} "
          "distinct binary patterns")
    held = [k for k, v in ev["eol_reproduction"].items()
            if isinstance(v, dict) and v.get("comparable", True)]
    moved = [k for k, v in ev["eol_reproduction"].items()
             if isinstance(v, dict) and not v.get("comparable", True)]
    print(f"[evidence] EOL reproduction: {len(held)} shared-frame totals "
          f"exact; {len(moved)} not comparable (another input)")
    print(f"[evidence] SR2 reading A {ev['sr2']['reading_a_pct']}% | "
          f"reading-B upper bound {ev['sr2']['reading_b_upper_pct']}% "
          f"(bar 50%)")
    print(f"[evidence] wordnet beyond frame: {ev['wordnet_beyond_frame']:,} "
          "(committed, intake candidates)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
