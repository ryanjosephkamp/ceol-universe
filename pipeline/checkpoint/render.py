"""Steps 10 and 11: the change log draft and REVIEW.md, and what needs a
person (PLAN §1, §8).

Both documents hold counts, versions, and source ids of the published
sources only. Neither names a word, a withheld source, or an account; the
withheld sources appear as one count.
"""

from __future__ import annotations

from pathlib import Path

from .layout import read_json

#: a pending list longer than this is flagged for a person
PENDING_FLAG = 1000


def _maybe(path: Path) -> dict:
    return read_json(path) if path.exists() else {}


def _published(ctx) -> list[str]:
    return sorted(s.id for s in ctx.registry if not s.withheld)


def _withheld_count(ctx) -> int:
    return sum(1 for s in ctx.registry if s.withheld)


def listing_table(ctx) -> list[str]:
    """Listings opened and closed per published source at this checkpoint."""
    history = _maybe(ctx.ckpt.path("history.json"))
    counts = history.get("counts", {})
    versions = history.get("versions", {})
    lines = ["| Source | Version | Opened | Closed |", "| --- | --- | ---: | ---: |"]
    for sid in _published(ctx):
        if sid not in counts and sid not in versions:
            continue
        c = counts.get(sid, {"opened": 0, "closed": 0})
        lines.append(f"| {sid} | {versions.get(sid, '')} | {c['opened']:,} | "
                     f"{c['closed']:,} |")
    return lines


def rows_left(ctx) -> dict[str, int]:
    """Rows of the previous public version that this one does not ship, by
    reason (counts only)."""
    import pyarrow.parquet as pq
    prev = ctx.previous_pin and Path(ctx.previous_pin) / "release" / \
        "ceol-universe-v1.0" / "universe.parquet"
    now_dir = ctx.ws.data / "release"
    now = now_dir / "ceol-universe-v1.0" / "universe.parquet"
    if not prev or not prev.exists() or not now.exists():
        return {}
    before = set(pq.read_table(prev, columns=["word"])["word"].to_pylist())
    after = set(pq.read_table(now, columns=["word"])["word"].to_pylist())
    left = before - after
    held_path = now_dir / "ceol-universe-v1.0.held-back.parquet"
    held = set(pq.read_table(held_path, columns=["word"])["word"].to_pylist()) \
        if held_path.exists() else set()
    rows = set(pq.read_table(ctx.ws.data / "universe.parquet",
                             columns=["word"])["word"].to_pylist())
    out = {"held back: no public evidence": len(left & held),
           "left the rows": len(left - rows),
           "other": len((left - held) & rows)}
    return {k: v for k, v in out.items() if v}


def changelog(ctx) -> str:
    history = _maybe(ctx.ckpt.path("history.json"))
    first = ctx.previous_history is None
    cut = ctx.ckpt.cut.isoformat()
    lines = [f"# Change log draft: checkpoint of {cut}", ""]
    if first:
        lines += ["This is the listing history's first checkpoint: every "
                  "listing is recorded as opened at its source's pinned "
                  "version, flagged as the first checkpoint, so earlier "
                  "absence is not read as an absence of listing.", ""]
    lines += ["## Listings by source", ""] + listing_table(ctx) + [""]
    lines += [f"The {_withheld_count(ctx)} withheld sources' listings are "
              "recorded privately and are not counted here.", ""]
    left = rows_left(ctx)
    lines += ["## Rows that left the public version", ""]
    if left:
        lines += [f"- {reason}: {n:,}" for reason, n in left.items()]
    else:
        lines += ["None."]
    lines += ["", f"History rows in all: {history.get('rows', 0):,}."]
    return "\n".join(lines) + "\n"


def review(ctx, needs: dict) -> str:
    pre = _maybe(ctx.ckpt.path("preflight.json"))
    screens = _maybe(ctx.ckpt.path("screens.json"))
    measured = _maybe(ctx.ckpt.path("measure.json"))
    asserted = _maybe(ctx.ckpt.path("ASSERT.json"))
    cut = ctx.ckpt.cut.isoformat()
    title = ("Reproduction of the pin of " if ctx.mode == "reproduce"
             else "Checkpoint of ") + cut
    lines = [f"# {title}: review", "",
             f"- Mode: {ctx.mode}", f"- Code commit: `{pre.get('commit', '')}`",
             ""]
    lines += ["## Sources", ""] + listing_table(ctx) + [""]
    if screens:
        lines += ["## Wiktionary screens", ""]
        if screens.get("applied"):
            m, k = screens["maturity"], screens["maintainer"]
            lines += [f"- Maturity: {m['pending']:,} new entries pending "
                      f"(earlier dump: {m['earlier']}; open listings from "
                      f"{m['open_from']}).",
                      f"- Maintainer rule `{k['rule']}`: {k['pages']:,} pages; "
                      f"{k['keys_left']:,} keys not counted.", ""]
        else:
            lines += [f"- Not applied: {screens.get('reason', '')}.", ""]
    changes = _maybe(ctx.ckpt.path("changes.json"))
    if changes:
        lines += ["## What moved since the previous pin", ""]
        lines += moved_lines(ctx, changes) + [""]
    if measured.get("candidates") is not None:
        lines += ["## Candidates", "",
                  f"{measured['candidates']:,} strings a published source "
                  "lists now that no row holds. A checkpoint keeps the "
                  "previous pin's rows; admitting them is a new universe "
                  "version.", ""]
    if asserted:
        lines += ["## Checks", ""]
        if ctx.mode == "reproduce":
            lines += [f"- Reproduced byte for byte: "
                      f"{'yes' if asserted.get('reproduced') else 'NO'} "
                      f"({asserted.get('summary')}).",
                      f"- Records that differ from the committed ones: "
                      f"{len(asserted.get('records', []))} (see ASSERT.json).", ""]
        else:
            lines += [f"- {asserted}", ""]
    lines += ["## Needs a person", ""]
    lines += [f"- {item}" for item in needs["items"]]
    return "\n".join(lines) + "\n"


def moved_lines(ctx, changes: dict) -> list[str]:
    """The sources at a new version (the published ones by name) and the
    number of derived sets that differ from the previous pin's."""
    withheld = {s.id for s in ctx.registry if s.withheld} \
        if ctx.registry is not None else set()
    out = []
    for sid, v in sorted(changes.get("versions", {}).items()):
        if sid not in withheld:
            out.append(f"- {sid}: version {v['before']} at the previous pin, "
                       f"{v['now']} now.")
    hidden = sum(1 for sid in changes.get("versions", {}) if sid in withheld)
    if hidden:
        out.append(f"- {hidden} withheld source(s) at a new version.")
    out.append(f"- {len(changes.get('sets', {}))} derived set(s) differ from "
               "the previous pin's (changes.json).")
    return out


def needs_person(ctx) -> dict:
    """What the command leaves to a person (PLAN §8)."""
    from . import archive as archive_mod
    items = ["Review CHANGELOG.draft.md and this file."]
    screens = _maybe(ctx.ckpt.path("screens.json"))
    if screens.get("applied"):
        if screens["maturity"]["pending"] > PENDING_FLAG:
            items.append(f"The Wiktionary pending list is long "
                         f"({screens['maturity']['pending']:,}).")
        if screens["maintainer"]["pages"]:
            items.append("Check private/wiktionary_maintainer.tsv against the "
                         "maintainer's own record.")
    resolved = _maybe(ctx.ckpt.path("resolved.json"))
    if any(s.get("note", "").startswith("a new edition")
           for s in resolved.get("sources", [])):
        items.append("A tournament list may have a new edition: a person "
                     "decides (it would be withheld in any case).")
    withheld = {s.id for s in ctx.registry if s.withheld} \
        if ctx.registry is not None else set()
    for s in resolved.get("sources", []):
        if s["source"] in withheld:
            continue                      # named by count only
        if not s.get("unchanged") and s.get("files"):
            items.append(f"Read {s['source']}'s license for version "
                         f"{s['version']}: this command does not compare "
                         "license pages.")
    if ctx.pending_dir:
        for root in ctx.roots:
            pending = archive_mod.read_pending(ctx.pending_dir, root)
            if pending:
                items.append(f"Mount `{root.name}` and run `make archive-sync`: "
                             f"{len(pending)} file(s) wait for it.")
    changes = _maybe(ctx.ckpt.path("changes.json"))
    if changes.get("sets") or changes.get("versions"):
        items.append("Name the version this checkpoint's release becomes "
                     "(docs/UPKEEP.md §8): its folders keep the names of the "
                     "versions they extend (v2.1 and v1.0).")
    measured = _maybe(ctx.ckpt.path("measure.json"))
    if measured.get("candidates"):
        items.append(f"{measured['candidates']:,} candidate strings: whether to "
                     "build a new universe version that admits them.")
    items.append("Every outward step: the Hugging Face upload, the card, the "
                 "site, and the DOI. The command publishes nothing.")
    return {"items": items}


def render_all(ctx) -> list[Path]:
    needs = needs_person(ctx)
    log = ctx.ckpt.path("CHANGELOG.draft.md")
    log.write_text(changelog(ctx), encoding="utf-8")
    rev = ctx.ckpt.path("REVIEW.md")
    rev.write_text(review(ctx, needs), encoding="utf-8")
    return [log, rev]
