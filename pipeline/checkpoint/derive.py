"""Step 4's driver: every source's derived set, from its archived file.

Run inside a checkpoint's workspace (workspace.py), where `data/cache/`
is the checkpoint's own:

    python -m checkpoint.derive --plan PLAN.json

The plan names, per source, the file to read, the sha256 it must have, and
the date it was retrieved (the meta records that date, not the run's). The
census ingests (census_sources, evidence_sources) run unchanged; their pins
are replaced by the plan's, so a source at a new version is read under the
same code and refused if its bytes are not the resolved ones.

The word lists the evidence matrix reads as binary detectors (ENABLE and the
tournament lists) are derived by the English OpenList's rule: each line's
first token, lowercased, kept where it is `[a-z]+`, sorted and unique. The
plan says where they go (the workspace's stand-in for the OpenList's cache),
and each gets a meta beside it, which the evidence build holds it to.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

PLAIN = re.compile(r"[a-z]+")


def derive_word_list(raw: Path, out: Path,
                     openlist_meta: Path | None = None,
                     raw_sha256: str | None = None) -> dict:
    """The OpenList's derivation of a plain word list, with a meta beside it
    (`<source>.meta.json`: its count and sha256s, and the OpenList's own
    derived sha256 for the list it stands in for, where its meta names
    one). A raw file whose sha256 is not `raw_sha256` is refused."""
    from .layout import sha256_file
    if raw_sha256 is not None and sha256_file(raw) != raw_sha256:
        raise RuntimeError(f"{Path(out).stem}: the raw list's sha256 is not "
                           "the one the fetch recorded")
    words: set[str] = set()
    with open(raw, encoding="utf-8") as f:
        for line in f:
            parts = line.split()
            if not parts:
                continue
            w = parts[0].lower()
            if PLAIN.fullmatch(w):
                words.add(w)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        for w in sorted(words):
            f.write(w + "\n")
    from .layout import sha256_file
    result = {"record_count": len(words), "derived_sha256": sha256_file(out)}
    meta = {"source": out.stem, **result,
            "artifact_sha256": sha256_file(raw),
            "derived_by": "checkpoint.derive"}
    if openlist_meta is not None:
        # the EOL's derived sha256 for this list, which the evidence build
        # compares with (absent, the comparison stops)
        meta["openlist_derived_sha256"] = json.loads(
            Path(openlist_meta).read_text(encoding="utf-8")).get(
            "derived_sha256") if Path(openlist_meta).exists() else None
    meta_path = out.with_name(f"{out.stem}.meta.json")
    if meta_path.is_symlink():
        meta_path.unlink()                # never write through a link
    meta_path.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n",
                         encoding="utf-8")
    return result


def run(plan: dict, log=print) -> dict:
    from ceol.ingest import census_sources, common, evidence_sources
    from ceol.ingest import wiktionary_english

    common.RETRIEVED.update(plan.get("retrieved", {}))
    for sid, (url, sha, eol_rel) in plan.get("pins", {}).items():
        census_sources.PINS[sid] = (url, sha, eol_rel)
    if "wordfreq_version" in plan:
        census_sources.WORDFREQ_VERSION_PIN = plan["wordfreq_version"]

    results: dict[str, dict] = {}
    if "scowl_archive" in plan:
        census_sources.SCOWL_ARCHIVE = plan["scowl_archive"]
    for sid, spec in plan.get("lists", {}).items():
        results[sid] = derive_word_list(Path(spec["raw"]), Path(spec["out"]),
                                        spec.get("openlist_meta"),
                                        spec.get("raw_sha256"))
        expect = spec.get("derived_sha256")
        if expect and results[sid]["derived_sha256"] != expect:
            raise RuntimeError(f"{sid}: the derived list's sha256 is not the "
                               "pinned one")
        log(f"[derive] {sid}: {results[sid]['record_count']:,}")

    census = {
        "web2": census_sources.ingest_web2,
        "web2a": census_sources.ingest_web2a,
        "wordfreq": census_sources.ingest_wordfreq,
        "scowl": census_sources.ingest_scowl,
        "wiktionary_titles": census_sources.ingest_wiktionary_titles,
        "wordnet": evidence_sources.ingest_wordnet,
    }
    for sid in plan.get("census", []):
        if sid.startswith("hunspell_"):
            meta = census_sources.ingest_hunspell(sid.removeprefix("hunspell_"))
        else:
            meta = census[sid]()
        results[sid] = {"record_count": meta["record_count"],
                        "derived_sha256": meta["derived_sha256"]}
        log(f"[derive] {sid}: {meta['record_count']:,}")
    if plan.get("scowl_tiers"):
        results["scowl_tiers_ceol"] = evidence_sources.ingest_scowl_tiers()
        log("[derive] scowl tiers")

    wk = plan.get("wiktionary")
    if wk:
        meta = wiktionary_english.run(
            dump=Path(wk["dump"]) if wk.get("dump") else None,
            sha256sums=Path(wk["sha256sums"]) if wk.get("sha256sums") else None,
            out_dir=Path(wk.get("out", common.DERIVED_DIR)),
            pin=wk.get("pin"), url=wk.get("url"), log=log)
        results["wiktionary_english"] = {
            "record_count": meta["record_count"],
            "derived_sha256": meta["derived_sha256"]}
    return results


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m checkpoint.derive")
    ap.add_argument("--plan", type=Path, required=True)
    ap.add_argument("--result", type=Path)
    args = ap.parse_args(argv)
    plan = json.loads(args.plan.read_text(encoding="utf-8"))
    results = run(plan)
    if args.result:
        args.result.write_text(json.dumps(results, indent=2, sort_keys=True)
                               + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
