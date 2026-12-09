"""The checkpoint's steps, 0 to 11 (PLAN §1).

| Step | Does |
| --- | --- |
| 0 preflight | free disk, the archive roots, a clean tree, the registry |
| 1 resolve | each active source's latest version on the cut date |
| 2 fetch | each resolved file, checked against the provider's checksum |
| 3 archive | each fetched file into every archive root, re-hashed |
| 4 derive | every source's derived set, from its archived file |
| 5 screens | the Wiktionary maturity and maintainer screens |
| 6 measure | the evidence matrix over the previous pin's rows |
| 7 history | the listing history: opened and closed listings appended |
| 8 pin and release | the pin's layers, the release, and the open subset |
| 9 assert | the release's checks, and the reproduction's hashes |
| 10 render | the change log draft and REVIEW.md |
| 11 stop | what needs a person; nothing is published |

Two modes share them. `run --cut DATE` takes a new checkpoint. `reproduce`
runs steps 4 to 10 on the pinned versions' archived files and the previous
pin's frozen layers (step 5 applies no screen there: the pin precedes the
rules), and step 9 then holds every derived set, layer, and release file to
the sha256 its record names (the acceptance test).

The rows are the previous pin's in both modes: the re-pin reads the
archival universe and the OpenList at its pinned revision, so a new cut
measures new evidence for the same rows. A string a published source lists
that none listed at the previous pin and no row holds is counted as a
candidate (`measure.json`) for a person; admitting rows is a new universe
version, not a checkpoint.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from . import archive as archive_mod
from . import registry as registry_mod
from .layout import Checkpoint, read_json, sha256_file, write_json
from .pin_inputs import OWN_LISTS, carry_previous_pin, openlist_stand_in
from .workspace import Workspace, place

REPO_ROOT = registry_mod.REPO_ROOT

#: free disk a checkpoint needs: the dumps, a workspace's layers, a release
MIN_FREE_BYTES = 12 * 10**9

#: the census ingests and the file names they read under data/cache/raw/
#: (None: the pinned file's own name, which the ingest is given)
CENSUS_RAW = {
    "web2": {None: "web2"},
    "web2a": {None: "web2a"},
    "scowl": {None: None},
    "wiktionary_titles": {None: "all-titles.gz"},
    "hunspell_en_US": {"dic": "en_US.dic", "aff": "en_US.aff"},
    "hunspell_en_GB": {"dic": "en_GB.dic", "aff": "en_GB.aff"},
    "hunspell_en_CA": {"dic": "en_CA.dic", "aff": "en_CA.aff"},
    "hunspell_en_AU": {"dic": "en_AU.dic", "aff": "en_AU.aff"},
}
CENSUS = ("web2", "web2a", "wordfreq", "scowl", "hunspell_en_US",
          "hunspell_en_GB", "hunspell_en_CA", "hunspell_en_AU",
          "wiktionary_titles", "wordnet")

#: the census files step 4 writes under data/cache/derived/
CENSUS_FILES = tuple(
    [f"{s}{suffix}" for s in CENSUS for suffix in (".txt", "_plain.txt",
                                                   ".meta.json")]
    + ["scowl_tiers_ceol.tsv"])
#: the extraction's files: step 4 writes them under data/cache/wiktionary/,
#: and step 5 writes the screened copies step 6 reads under derived/
WIKTIONARY_FILES = ("wiktionary_english.txt", "wiktionary_english.meta.json",
                    "wiktionary_english_all.txt", "wiktionary_english_nouns.txt",
                    "wiktionary_english_spaced.txt",
                    "wiktionary_english_pages.tsv")
#: the derived files a reproduction holds to the previous pin's (the
#: spaced set and the pages file are new with the checkpoint command)
DERIVED_FILES = CENSUS_FILES + WIKTIONARY_FILES[:4]
SPACE_CENSUS_FILES = ("space_census/wiktionary_spaced.jsonl",
                      "space_census/wiktionary_spaced_rejects.json",
                      "space_census/wordnet_spaced.jsonl")

#: the pin's layers, the module that builds each, and the record that names
#: its sha256 (path inside the code, key path)
LAYERS = (
    ("universe.parquet", "research.universe.repin",
     "pipeline/research/universe/repin.json",
     ("artifacts", "universe_parquet_sha256")),
    ("universe_v2.parquet", "research.universe_v2.build_universe_v2",
     "pipeline/research/universe_v2/universe_v2.json",
     ("artifacts", "universe_v2_parquet_sha256")),
    ("features.parquet", "research.features.build_features",
     "pipeline/research/provenance/provenance.json",
     ("inputs", "features_parquet_sha256")),
    ("universe_v2_provenance.parquet", "research.provenance.build_provenance",
     "pipeline/research/provenance/provenance.json", ("artifact", "sha256")),
    ("eol_valid_model_basis.parquet", "research.provenance.model_basis",
     "pipeline/research/provenance/model_basis.json", ("artifact", "sha256")),
)
EVIDENCE_RECORD = ("pipeline/research/evidence/evidence.json",
                   ("artifacts", "evidence_parquet_sha256"))
RELEASES = ("v2.1", "v1.0")


class StepError(RuntimeError):
    pass


class NeedsPerson(StepError):
    """A finding the command stops on for a person (PLAN §8)."""


@dataclass
class Context:
    ckpt: Checkpoint
    mode: str                      # "run" or "reproduce"
    registry: registry_mod.Registry
    repo: Path = REPO_ROOT
    previous_pin: Path | None = None
    previous_history: Path | None = None
    private_registry: Path | None = None
    private_src: Path | None = None
    eol_repo: Path | None = None
    roots: list = field(default_factory=list)
    pending_dir: Path | None = None
    http: object | None = None
    log: object = print

    @property
    def ws(self) -> Workspace:
        return Workspace(self.ckpt.dir)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def _dig(record: dict, keys: tuple[str, ...]):
    for k in keys:
        record = record[k]
    return record


def _committed_json(ctx: Context, rel: str) -> dict:
    commit = read_json(ctx.ckpt.path("preflight.json"))["commit"]
    return json.loads(_git(ctx.repo, "show", f"{commit}:{rel}"))


# ---------------------------------------------------------------------------
# Step 0
# ---------------------------------------------------------------------------

def step_preflight(ctx: Context) -> list[Path]:
    free = shutil.disk_usage(ctx.ckpt.dir.parent).free
    if free < MIN_FREE_BYTES:
        raise StepError(f"{free / 1e9:.1f} GB free beside the checkpoint "
                        f"folder; it needs {MIN_FREE_BYTES / 1e9:.0f} GB")
    status = _git(ctx.repo, "status", "--porcelain", "--untracked-files=no")
    if status:
        raise StepError("the tree has uncommitted changes to tracked files; "
                        "a checkpoint runs only committed code")
    if ctx.mode == "run" and (ctx.previous_pin is None
                              or ctx.previous_history is None):
        raise StepError("a checkpoint extends the previous pin and appends to "
                        "its listing history: give --previous-pin and "
                        "--previous-history (the first checkpoint's history is "
                        "the reproduction's private/listing_history.parquet)")
    if not ctx.registry.private_loaded:
        raise StepError("the private registry overlay (withheld.toml) is "
                        "absent: set CEOL_PRIVATE_REGISTRY")
    # the release's NOTICES are rebuilt from saved license texts (step 8)
    from research.release import notices
    _name, paths, _sha = notices.EN_GB_README
    if not any(Path(p).exists() for p in paths):
        raise StepError("the saved license texts are not here: set "
                        "CEOL_EVIDENCE_DIR (step 8 rebuilds NOTICES from them)")
    check_apart(ctx)
    roots = {}
    for root in ctx.roots:
        if root.required and not root.mounted:
            raise StepError(f"the archive root `{root.name}` is not there")
        roots[root.name] = {"mounted": root.mounted, "required": root.required}
        if not root.mounted:
            ctx.log(f"[preflight] warning: archive root `{root.name}` is not "
                    "mounted; its copies go to its pending-copy list")
    # every later step runs again after this one: the workspace starts
    # clean, so nothing an earlier run placed or built (another previous
    # pin's file, an older extraction) is read again
    clear_workspace(ctx)
    out = ctx.ckpt.path("preflight.json")
    write_json(out, {
        "mode": ctx.mode, "cut": ctx.ckpt.cut,
        "commit": _git(ctx.repo, "rev-parse", "HEAD"),
        "free_bytes": free, "archive_roots": roots,
        "sources": sorted(s.id for s in ctx.registry),
        "python": sys.version.split()[0],
        "settings": settings(ctx),
    })
    return [out]


#: the checkpoint folder's workspace: the code, the placed inputs, and what
#: the builders write; never an archived input (inputs are placed as clones
#: or copies, and the links to the OpenList checkout are removed, not
#: followed)
WORKSPACE = ("work", "data", "inputs", "private")


def within(path: Path, folder: Path) -> bool:
    """`path` is `folder` or lies inside it, by file identity: a link, or
    another spelling of a name on a volume that ignores case, still counts."""
    folder = Path(folder)
    if not folder.exists():
        return False
    p = Path(path).resolve()
    for anc in (p, *p.parents):
        try:
            if anc.exists() and os.path.samefile(anc, folder):
                return True
        except OSError:
            continue
    return False


def _read_paths(ctx: Context) -> list[Path]:
    """What a checkpoint reads and never writes: the archive roots, the
    previous pin and history, the private folders, the OpenList checkout,
    and this checkout."""
    return [r.path for r in ctx.roots] + [
        Path(p) for p in (ctx.previous_pin, ctx.previous_history,
                          ctx.private_registry, ctx.private_src, ctx.eol_repo,
                          ctx.repo) if p is not None]


def check_apart(ctx: Context) -> None:
    """The steps write and remove only inside the checkpoint folder: nothing
    they read may lie inside it, and it may not lie inside an archive root."""
    for path in _read_paths(ctx):
        if within(path, ctx.ckpt.dir):
            raise StepError("an archive root or an input this checkpoint "
                            "reads lies inside the checkpoint folder")
    for root in ctx.roots:
        if within(ctx.ckpt.dir, root.path):
            raise StepError(f"the checkpoint folder lies inside the archive "
                            f"root `{root.name}`")
        # a link inside a root that leads into the checkpoint folder would
        # put archived files where the steps remove folders
        if root.mounted:
            for folder, dirs, files in os.walk(root.path, followlinks=False):
                for name in dirs + files:
                    entry = Path(folder) / name
                    if entry.is_symlink() and within(entry, ctx.ckpt.dir):
                        raise StepError(f"a link inside the archive root "
                                        f"`{root.name}` leads into the "
                                        "checkpoint folder")


def clear_workspace(ctx: Context) -> list[str]:
    # nothing the checkpoint reads may lie inside what is removed: an archive
    # root, the previous pin or history, the private folders, the OpenList
    # checkout, or this checkout. Checked before anything is removed.
    kept = _read_paths(ctx)
    for name in WORKSPACE:
        folder = (ctx.ckpt.dir / name)
        if folder.is_symlink() or not folder.exists():
            continue
        if any(within(p, folder) for p in kept):
            raise StepError(f"an archive root or an input this checkpoint "
                            f"reads lies inside its `{name}/` folder, which "
                            "step 0 clears; nothing was removed")
    cleared = []
    for name in WORKSPACE:
        path = ctx.ckpt.dir / name
        if path.is_symlink():
            path.unlink()
        elif path.exists():
            shutil.rmtree(path)
        else:
            continue
        cleared.append(name)
    return cleared


def settings(ctx: Context) -> dict:
    """What a checkpoint reads besides the code and the archive: a resume
    with other settings would mix two checkpoints' inputs."""
    history = ctx.previous_history
    return {
        "previous_pin": str(ctx.previous_pin) if ctx.previous_pin else None,
        "previous_history": str(history) if history else None,
        "previous_history_sha256": sha256_file(history)
        if history and Path(history).exists() else None,
        "private_registry": str(ctx.private_registry)
        if ctx.private_registry else None,
        # which roots hold the archive: step 3's copies are checked there
        "archive_roots": [[r.name, str(Path(r.path).resolve()), r.required]
                          for r in ctx.roots],
        # the private files steps 4 to 11 read: the withheld sources' pins
        # and the maintainer's accounts and tracker
        "private_files": {
            name: sha256_file(Path(ctx.private_registry) / name)
            for name in PRIVATE_FILES
            if ctx.private_registry and (Path(ctx.private_registry) / name).exists()},
    }


#: the private registry's files whose change makes a resume run again
PRIVATE_FILES = ("withheld.toml", "maintainer_accounts.toml",
                 "maintainer_tracker.tsv")


# ---------------------------------------------------------------------------
# Steps 1 to 3 (a new cut only)
# ---------------------------------------------------------------------------

def step_resolve(ctx: Context) -> list[Path]:
    from .resolve import resolve_all
    resolved = resolve_all(ctx.registry, ctx.ckpt.cut, ctx.http, log=ctx.log)
    out = ctx.ckpt.path("resolved.json")
    write_json(out, resolved)
    return [out]


def step_fetch(ctx: Context) -> list[Path]:
    from .fetch import fetch_all
    resolved = read_json(ctx.ckpt.path("resolved.json"))
    record = fetch_all(resolved, ctx.ckpt.path("raw"), ctx.http,
                       ctx.registry, ctx.roots, log=ctx.log)
    out = ctx.ckpt.path("fetch.json")
    write_json(out, record)
    # the downloaded files too: one lost before step 3 makes step 2 run again
    return [out] + [ctx.ckpt.dir / item["path"] for item in record["files"]
                    if item.get("path")]


def step_archive(ctx: Context) -> list[Path]:
    fetched = read_json(ctx.ckpt.path("fetch.json"))
    entries = []
    for item in fetched["files"]:
        # every file into every root, a file some root already holds too:
        # one root's copy never stands in for another's
        src = ctx.ckpt.dir / item["path"] if item.get("path") \
            else _archived(ctx, item["archive_path"])
        entries.append(archive_mod.Entry(
            rel=item["archive_path"], sha256=item["sha256"],
            bytes=item["bytes"], src=src))
    report = archive_mod.add(ctx.roots, entries, ctx.pending_dir, log=ctx.log)
    lines = sorted(f"{e.sha256}  ./{e.rel}" for e in entries)
    out = ctx.ckpt.path("ARCHIVE.sha256")
    out.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    rep = ctx.ckpt.path("archive.json")
    write_json(rep, report)
    # the copies in every required root too: one lost makes step 3 run
    # again (an optional root's copies are kept by its pending list and
    # archive-sync, so unmounting it never forces a rerun)
    copies = [root.path / e.rel for root in ctx.roots
              if root.required and root.mounted for e in entries]
    return [out, rep] + copies


def archive_lines_hold(ctx: Context) -> bool:
    """Every fetched file is still listed, with its sha256, in every
    required root's manifest; in a mounted optional root, each is either on
    its pending-copy list or listed there with a copy that still hashes to
    it (a changed copy makes step 3 run again, and step 3 stops on it)."""
    fetched = read_json(ctx.ckpt.path("fetch.json"))
    for root in ctx.roots:
        if not root.required and not root.mounted:
            continue                      # its pending list keeps its copies
        listed = archive_mod.read_manifest(root.path)
        pending = set() if root.required else \
            {e.rel for e in archive_mod.read_pending(ctx.pending_dir, root)}
        for item in fetched["files"]:
            rel = item["archive_path"]
            if rel in pending:
                continue
            if listed.get("./" + rel) != item["sha256"]:
                return False
            copy = root.path / rel
            if not root.required and (not copy.exists() or
                                      sha256_file(copy) != item["sha256"]):
                return False
    return True


def carried_aggregate_holds(ctx: Context) -> bool:
    gb, sha = carried_aggregate(ctx, ctx.ws)
    return gb.exists() and sha256_file(gb) == sha


# ---------------------------------------------------------------------------
# Where each pinned file is
# ---------------------------------------------------------------------------

def pinned_files(ctx: Context) -> dict[str, dict]:
    """Each source's files at the version this run reads: the fetched copy
    (a new cut) or the archived copy (a reproduction), with the pin's sha256
    and retrieved date."""
    out: dict[str, dict] = {}
    if ctx.mode == "run":
        fetched = read_json(ctx.ckpt.path("fetch.json"))
        for item in fetched["files"]:
            entry = out.setdefault(item["source"], {
                "version": item["version"], "retrieved": item["retrieved"],
                "url": item.get("url"), "files": {}})
            role = item.get("role")
            key = item["name"] if role in (None, "part") else role
            staged = ctx.ckpt.dir / item["path"] if item.get("path") else None
            path = staged if staged is not None and staged.exists() \
                else _archived(ctx, item["archive_path"])
            entry["files"][key] = {"path": str(path), "sha256": item["sha256"],
                                   "name": item["name"]}
        return out
    for source in ctx.registry:
        pin = source.pin_on(ctx.ckpt.cut)
        if pin is None:
            continue
        files = {}
        for f in pin.files:
            if f.archive_path is None:
                continue
            files[f.role or f.name] = {"path": str(_archived(ctx, f.archive_path)),
                                       "sha256": f.sha256, "name": f.name}
        out[source.id] = {"version": pin.version,
                          "retrieved": pin.retrieved.isoformat(),
                          "url": source.url, "files": files,
                          "derived_sha256": pin.derived_sha256}
    return out


def stage_export(entries, folder: Path, sums_name: str) -> Path:
    """A File Export's files placed in one folder, each held to its recorded
    sha256 (`place` refuses a copy that differs). Returns its SHA256SUMS."""
    for e in entries:
        place(Path(e["path"]), folder / e["name"], e["sha256"])
    return folder / sums_name


def _archived(ctx: Context, rel: str) -> Path:
    for root in ctx.roots:
        if root.mounted and (root.path / rel).exists():
            return root.path / rel
    raise StepError("an archived input is in no mounted archive root "
                    "(its path is in the registry)")


# ---------------------------------------------------------------------------
# Step 4
# ---------------------------------------------------------------------------

def _prepare_workspace(ctx: Context) -> Workspace:
    ws = ctx.ws
    commit = read_json(ctx.ckpt.path("preflight.json"))["commit"]
    ws.extract(ctx.repo, commit)
    if not ws.private.exists():
        ws.copy_private(ctx.private_src)
    return ws


def step_derive(ctx: Context) -> list[Path]:
    from ceol.ingest.census_sources import PINS
    from ceol.ingest.evidence_sources import EOL_DERIVED_PINS

    ws = _prepare_workspace(ctx)
    files = pinned_files(ctx)
    raw = ws.data / "cache" / "raw"
    derived = ws.data / "cache" / "derived"
    # the census ingests' raw files, under the names they read
    pins_override = {}
    for sid, names in CENSUS_RAW.items():
        src = files[sid]["files"]
        for role, name in names.items():
            key = role if role else next(iter(src))
            place(Path(src[key]["path"]), raw / (name or src[key]["name"]),
                  src[key]["sha256"])
        main = src["dic"] if "dic" in src else next(iter(src.values()))
        # a source at its pin's version keeps the pin's URL in its meta
        url = PINS[sid][0] if ctx.mode == "reproduce" or \
            not files[sid].get("url") else files[sid]["url"]
        pins_override[sid] = (url, main["sha256"], None)
    scowl_archive = next(iter(files["scowl"]["files"].values()))["name"]
    # wordfreq: the archived wheel, ahead of any installed copy
    wf = next(iter(files["wordfreq"]["files"].values()))
    ws.unpack_wheel(Path(wf["path"]), wf["sha256"])
    # nltk's WordNet, from the archived zip, for the ingest and the space census
    wn = next(iter(files["wordnet"]["files"].values()))
    for home in (ws.inputs / "nltk_data", ws.inputs / "home" / "nltk_data"):
        place(Path(wn["path"]), home / "corpora" / "wordnet.zip", wn["sha256"])
    # the OpenList stand-in, with this checkpoint's own derived word lists
    lists_dir = openlist_stand_in(ctx.eol_repo, ws.inputs / "english-openlist")
    lists = {}
    for sid in OWN_LISTS:
        src = next(iter(files[sid]["files"].values()))
        expect = files[sid].get("derived_sha256") or EOL_DERIVED_PINS[sid][0]
        lists[sid] = {"raw": src["path"], "out": str(lists_dir / f"{sid}.txt"),
                      "raw_sha256": src["sha256"],
                      "derived_sha256": expect if ctx.mode == "reproduce" else None,
                      # the EOL's own meta for the list this one stands in for
                      "openlist_meta": str(Path(ctx.eol_repo) / ".cache" /
                                           "sources" / "derived" /
                                           f"{sid}.meta.json")}
    wk_files = files["wiktionary_english"]["files"]
    if "sha256sums" in wk_files:
        # a File Export: SHA256SUMS and every part placed side by side, each
        # held to the sha256 recorded when it was fetched and verified
        wk = wk_files["sha256sums"]
        wk_input = {"sha256sums": str(stage_export(
            wk_files.values(), ws.inputs / "wiktionary-export", wk["name"]))}
    else:
        wk = next(iter(wk_files.values()))
        wk_input = {"dump": wk["path"], "pin": wk["sha256"]}
    plan = {
        "retrieved": {sid: files[sid]["retrieved"] for sid in CENSUS
                      if sid in files} | {
            "wiktionary_english": files["wiktionary_english"]["retrieved"]},
        "pins": pins_override,
        "scowl_archive": scowl_archive,
        "wordfreq_version": files["wordfreq"]["version"],
        "lists": lists,
        "census": list(CENSUS),
        "scowl_tiers": True,
        "wiktionary": {**wk_input,
                       "out": str(ws.data / "cache" / "wiktionary"),
                       **({"url": files["wiktionary_english"]["url"]}
                          if ctx.mode == "run" else {})},
    }
    plan_path = ctx.ckpt.path("derive_plan.json")
    write_json(plan_path, plan)
    if ctx.mode == "run":
        # the versions this cut reads, for the builds that name them
        # (research/pin_sources.py); a reproduction's are the registry's
        write_json(ws.data / "pin_sources.json", pin_sources_record(ctx))
    # the space census (the archived C-015 scripts) runs beside the census
    # in a reproduction: each streams its own copy of the dump, which it
    # deletes when done. A new cut keeps the previous pin's rows, so it
    # carries the previous pin's space census instead.
    if ctx.mode == "reproduce":
        space = _start_space_census(ctx, ws, Path(wk["path"]), wk["sha256"])
    else:
        space = []
        for rel in SPACE_CENSUS_FILES:
            place(Path(ctx.previous_pin) / "cache" / rel, ws.data / "cache" / rel)
    result = ctx.ckpt.path("derive.json")
    try:
        ws.run("04-derive", "checkpoint.derive", "--plan", str(plan_path),
               "--result", str(result))
    finally:
        failures = _wait_space_census(space)
    if failures:
        raise StepError("the space census failed: " + "; ".join(failures))
    outputs = [derived / name for name in CENSUS_FILES]
    outputs += [ws.data / "cache" / "wiktionary" / n for n in WIKTIONARY_FILES]
    outputs += [ws.data / "cache" / rel for rel in SPACE_CENSUS_FILES]
    outputs += [result]
    outputs += [lists_dir / f"{sid}{suffix}" for sid in OWN_LISTS
                for suffix in (".txt", ".meta.json")]
    if ctx.mode == "run":
        outputs.append(ws.data / "pin_sources.json")
    missing = [str(p) for p in outputs if not p.exists()]
    if missing:
        raise StepError(f"step 4 did not write {missing}")
    return outputs


def pin_sources_record(ctx: Context) -> dict:
    """The record research/pin_sources.py reads: this cut's date and each
    published source's version, release date, retrieval date, and files,
    as the cut read them (resolved.json and fetch.json)."""
    resolved = {item["source"]: item for item in
                read_json(ctx.ckpt.path("resolved.json"))["sources"]}
    fetched: dict[str, list[dict]] = {}
    for item in read_json(ctx.ckpt.path("fetch.json"))["files"]:
        fetched.setdefault(item["source"], []).append(item)
    sources = {}
    for source in ctx.registry:
        if source.withheld or source.id not in resolved:
            continue
        item, pin = resolved[source.id], source.pin_on(ctx.ckpt.cut)
        held = pin is not None and item.get("unchanged")
        release = pin.release_date if held else None
        entry = {"version": item["version"],
                 "release_date": release.isoformat() if release
                 else item.get("release_date"),
                 "retrieved": pin.retrieved.isoformat() if held else None,
                 "files": [{"name": f.name, "sha256": f.sha256, "role": f.role}
                           for f in (pin.files if held else ())]}
        if source.id in fetched:
            files = fetched[source.id]
            entry["retrieved"] = min(f["retrieved"] for f in files)
            entry["files"] = [{"name": f["name"], "sha256": f["sha256"],
                               "role": f.get("role")} for f in files]
        sources[source.id] = entry
    if "wiktionary_english" in sources:
        # the spaced rows and their listing are the previous pin's (step 6
        # carries its space census), so the run they were read from is too
        sources["wiktionary_english"]["spaced_rows"] = previous_spaced_rows(ctx)
    return {"checkpoint": ctx.ckpt.cut.isoformat(), "sources": sources}


def previous_spaced_rows(ctx: Context) -> dict:
    """The Wiktionary run the previous pin's spaced rows were derived from:
    its own record's, where it was a checkpoint, else the pin of November
    14, 2026's (research/pin_sources.py)."""
    from research import pin_sources
    previous = Path(ctx.previous_pin) / "pin_sources.json"
    return pin_sources.spaced_rows(previous)


def _start_space_census(ctx: Context, ws: Workspace, dump: Path, sha: str):
    """Start the archived space-census scripts (reference/research/
    space_census/) in the workspace."""
    ref = ws.work / "reference"
    cache = ref / ".cache"
    if not cache.exists():
        cache.symlink_to(ws.data / "cache")
    # the stream reads this name and deletes it when done: a clone, never
    # the archived file
    place(dump, ws.data / "cache" / "raw" /
          "enwiktionary-20260804-pages-articles.xml.bz2", sha)
    # the scripts import only the grammar; run by path, each finds its
    # outputs from its own location (reference/.cache, reference/research)
    env = ws.env({"HOME": str(ws.inputs / "home"),
                  "NLTK_DATA": str(ws.inputs / "home" / "nltk_data")})
    ws.logs.mkdir(parents=True, exist_ok=True)
    procs = []
    for name in ("run_wordnet_census", "run_wiktionary_stream"):
        script = ref / "research" / "space_census" / f"{name}.py"
        log = open(ws.logs / f"04-space-{name}.log", "w", encoding="utf-8")
        procs.append((name, log, subprocess.Popen(
            [sys.executable, str(script)], cwd=ref, env=env, stdout=log,
            stderr=subprocess.STDOUT)))
    return procs


def _wait_space_census(procs) -> list[str]:
    failures = []
    for name, log, proc in procs:
        code = proc.wait()
        log.close()
        if code != 0:
            failures.append(f"{name} exited {code} (see {log.name})")
    return failures


# ---------------------------------------------------------------------------
# Step 6
# ---------------------------------------------------------------------------

def step_measure(ctx: Context) -> list[Path]:
    ws = _prepare_workspace(ctx)
    if ctx.previous_pin is None:
        raise StepError("the previous pin's data folder is needed "
                        "(--previous-pin or CEOL_PREVIOUS_PIN)")
    carried = carry_previous_pin(ctx.previous_pin, ws.data)
    gb, gb_sha = carried_aggregate(ctx, ws)
    if sha256_file(gb) != gb_sha:
        raise StepError("the previous pin's Google Books aggregate is not the "
                        "one the committed features record names")
    if ctx.mode == "run":
        # what moved since the previous pin, for the review: the builds
        # hold each set to its own meta and name the versions this cut
        # read (pin_sources.json), so a change is measured, not refused
        changes = set_changes(ws.data / "cache" / "derived",
                              Path(ctx.previous_pin) / "cache" / "derived")
        moved = version_changes(ctx)
        found = candidates(ctx, ws)
        write_json(ctx.ckpt.path("changes.json"),
                   {"sets": changes, "versions": moved,
                    "candidates": len(found)})
    # the rows: the previous pin's
    place(ctx.previous_pin / "universe.parquet", ws.data / "universe.parquet")
    ws.run("06-evidence", "research.evidence.build_evidence")
    out = ws.data / "evidence.parquet"
    rows = ctx.ckpt.path("measure.json")
    record = {"carried": carried,
              "universe_sha256": sha256_file(ws.data / "universe.parquet"),
              "evidence_sha256": sha256_file(out)}
    if ctx.mode == "run":
        record["candidates"] = read_json(ctx.ckpt.path("changes.json"))["candidates"]
    write_json(rows, record)
    # the evidence record and its companion, which step 8 checks the
    # evidence table against
    evidence = ws.work / "pipeline" / "research" / "evidence"
    records = [evidence / "evidence.json", evidence / "wordnet_beyond_frame.txt"]
    if ctx.mode == "run":
        return [out, rows, ctx.ckpt.path("changes.json"), *records]
    return [out, rows, *records]


#: the derived files step 6's evidence build reads, compared with the
#: previous pin's before a new cut is measured
MEASURED_SETS = tuple(n for n in CENSUS_FILES if not n.endswith(".meta.json")) + (
    "wiktionary_english.txt", "wiktionary_english_all.txt",
    "wiktionary_english_nouns.txt", "wiktionary_english_spaced.txt")


def version_changes(ctx: Context) -> dict[str, dict]:
    """Each source this cut reads at a version other than the previous
    pin's: a published source's version as the previous pin's own record
    names it (research/pin_sources.py; the pin of November 14, 2026 where
    it has none), a withheld source's as the registry's last pin does."""
    from research import pin_sources
    previous = pin_sources.record(Path(ctx.previous_pin) / "pin_sources.json")[
        "sources"] if ctx.previous_pin is not None else {}
    out = {}
    for item in read_json(ctx.ckpt.path("resolved.json"))["sources"]:
        sid = item["source"]
        if sid in previous:
            before = previous[sid]["version"]
        elif item.get("unchanged"):
            continue
        else:
            pin = ctx.registry[sid].pin_on(ctx.ckpt.cut)
            before = pin.version if pin else None
        if before != item["version"]:
            out[sid] = {"before": before, "now": item["version"]}
    return out


def set_changes(derived: Path, previous: Path) -> dict[str, dict]:
    """Each measured set that differs from the previous pin's: its size
    then and now. The spaced set, new with the command, is read from the
    previous pin's spaced census where the pin wrote no spaced set (the
    census lists the same keys); with neither, it counts as changed."""
    from .screens import read_set, spaced_keys
    out = {}
    for name in MEASURED_SETS:
        old_path, new_path = previous / name, derived / name
        if name == "wiktionary_english_spaced.txt":
            old = spaced_keys(previous)
            new = read_set(new_path) if new_path.exists() else set()
            if old is None:
                out[name] = {"before": None, "now": len(new)}
            elif old != new:
                out[name] = {"before": len(old), "now": len(new)}
            continue
        if not old_path.exists() and not new_path.exists():
            continue
        if old_path.exists() and new_path.exists() and \
                sha256_file(old_path) == sha256_file(new_path):
            continue
        old = read_set(old_path) if old_path.exists() else set()
        new = read_set(new_path) if new_path.exists() else set()
        if old != new or old_path.exists() != new_path.exists():
            out[name] = {"before": len(old), "now": len(new)}
    return out


def published_strings(ctx: Context, derived: Path) -> set[str]:
    """Every string a published census source's derived sets list. A screen
    (the all-titles list of every language's entries) lists nothing; it is
    a signal on rows (docs/UPKEEP.md §1)."""
    from .screens import english_keys, read_set
    out: set[str] = set()
    for sid in CENSUS:
        if ctx.registry[sid].withheld or ctx.registry[sid].kind == "screen":
            continue
        out |= read_set(derived / f"{sid}.txt")
        out |= read_set(derived / f"{sid}_plain.txt")
    return out | english_keys(derived)


def candidates(ctx: Context, ws: Workspace) -> set[str]:
    """The strings a published source lists now, that no published source
    (the frozen ENABLE list among them) listed at the previous pin, and that
    no row holds."""
    import pyarrow.parquet as pq
    from .screens import read_set
    now = published_strings(ctx, ws.data / "cache" / "derived")
    before = published_strings(ctx, Path(ctx.previous_pin) / "cache" / "derived")
    # the OpenList's frozen ENABLE list, which step 4 derives, listed then too
    enable = ws.inputs / "english-openlist" / ".cache" / "sources" / \
        "derived" / "enable1.txt"
    if not enable.exists():
        raise StepError("step 4's ENABLE list is not in the workspace")
    before |= read_set(enable)
    rows = set()
    for name in ("universe.parquet", "universe_v2.parquet"):
        path = Path(ctx.previous_pin) / name
        if path.exists():
            rows |= set(pq.read_table(path, columns=["word"])["word"].to_pylist())
    return now - before - rows


# ---------------------------------------------------------------------------
# Step 7
# ---------------------------------------------------------------------------

def step_history(ctx: Context) -> list[Path]:
    from .history import checkpoint_history
    ws = ctx.ws
    # the OpenList membership and the spaced listings come from the previous
    # pin's universe_v2, held to the sha256 its committed record names
    name, _module, rec, keys = next(l for l in LAYERS
                                    if l[0] == "universe_v2.parquet")
    expected = _dig(_committed_json(ctx, rec), keys)
    if sha256_file(Path(ctx.previous_pin) / name) != expected:
        raise StepError("the previous pin's universe_v2.parquet is not the one "
                        "the committed record names")
    return checkpoint_history(ctx, ws)


# ---------------------------------------------------------------------------
# Step 8
# ---------------------------------------------------------------------------

def step_pin_release(ctx: Context) -> list[Path]:
    ws = _prepare_workspace(ctx)
    measured = read_json(ctx.ckpt.path("measure.json"))
    outputs = []
    for name, module, _rec, _key in LAYERS:
        ws.run(f"08-{module.rsplit('.', 1)[-1]}", module)
        outputs.append(ws.data / name)
        if name == "universe.parquet":
            got = sha256_file(ws.data / name)
            if got != measured["universe_sha256"]:
                raise StepError("the rebuilt rows differ from the rows step 6 "
                                "measured; step 6 must run again on them")
    for version in RELEASES:
        rel = ws.data / "release" / f"ceol-universe-{version}"
        if ctx.mode == "run":
            # the version's NOTICES name the versions this cut read
            # (pin_sources.json); a reproduction ships the committed file
            ws.run(f"08-notices-{version}", "research.release.notices",
                   "--version", version)
        # a folder a stopped run left is rebuilt, never read
        replace = ("--replace",) if rel.exists() else ()
        ws.run(f"08-release-{version}", "research.release.build_release",
               "--version", version, "--built-on", built_on(ctx, version),
               *replace)
        outputs += sorted(p for p in rel.iterdir() if p.is_file())
    open_dir = ctx.ckpt.path("release", "open")
    if open_dir.exists():
        shutil.rmtree(open_dir)
    ws.run("08-open-subset", "research.release.open_subset",
           "--out", str(open_dir))
    outputs += sorted(p for p in open_dir.rglob("*") if p.is_file())
    outputs.append(_public_history(ctx, ws))
    # the records the builds wrote beside their code, which later builds
    # and the open subset read
    records = {rec for _name, _module, rec, _keys in LAYERS} | {
        "pipeline/research/features/features_manifest.json",
        "pipeline/research/release/open_subset_v1.0.json"} | {
        f"pipeline/research/release/release_{v}.json" for v in RELEASES}
    outputs += sorted(ws.work / rec for rec in records
                      if (ws.work / rec).exists())
    return outputs


def built_on(ctx: Context, version: str) -> str:
    """The date a release record states, fixed so that a rebuild on another
    day writes the same record: a new cut's date, or, in a reproduction,
    the date the committed record states."""
    if ctx.mode == "run":
        return ctx.ckpt.cut.isoformat()
    commit = read_json(ctx.ckpt.path("preflight.json"))["commit"]
    record = json.loads(_git(ctx.repo, "show", f"{commit}:pipeline/research/"
                             f"release/release_{version}.json"))
    return record["built_on"]


def _public_history(ctx: Context, ws: Workspace) -> Path:
    """The listing history's public projection: the published sources'
    events, for the rows the public version (v1.0) ships."""
    import pyarrow.parquet as pq
    from .history import public_projection, write
    full = pq.read_table(ctx.ckpt.path("private", "listing_history.parquet"))
    shipped = pq.read_table(
        ws.data / "release" / "ceol-universe-v1.0" / "universe.parquet",
        columns=["word"])["word"]
    published = {s.id for s in ctx.registry if not s.withheld}
    return write(public_projection(full, published, shipped.combine_chunks()),
                 ctx.ckpt.path("history", "listing_history.parquet"))


# ---------------------------------------------------------------------------
# Step 9
# ---------------------------------------------------------------------------

def _compare(name: str, path: Path, expected: str | None,
             authority: str = "committed record") -> dict:
    base = {"name": name, "path": str(path), "authority": authority}
    if expected is None:
        return {**base, "status": "no record"}
    if not path.exists():
        return {**base, "status": "absent", "expected": expected}
    got = sha256_file(path)
    return {**base, "status": "match" if got == expected else "DIFFERS",
            "sha256": got, "expected": expected}


def carried_aggregate(ctx: Context, ws: Workspace) -> tuple[Path, str]:
    """The carried Google Books aggregate, and the sha256 the committed
    features record names for it."""
    record = _committed_json(ctx, "pipeline/research/features/"
                                  "features_manifest.json")
    return (ws.data / "cache" / "derived" / record["gb"]["aggregate"],
            record["gb"]["aggregate_sha256"])


def committed_hashes(ctx: Context) -> dict[str, str]:
    """Each derived file the committed census records name a sha256 for:
    the census's derived sets, and the space census's anchors and spaced
    sets."""
    out = {}
    census = _committed_json(ctx, "reference/research/census/census.json")
    for sid, src in census["sources"].items():
        if "derived_sha256" in src:
            out[f"{sid}.txt"] = src["derived_sha256"]
    wk = _committed_json(
        ctx, "reference/research/space_census/wiktionary_census.json")
    out["wiktionary_english_all.txt"] = wk["anchor"]["english_all"]["sha256"]
    out["wiktionary_english.txt"] = wk["anchor"]["exceptions"]["sha256"]
    out["wiktionary_english_nouns.txt"] = wk["anchor"]["nouns"]["sha256"]
    out["space_census/wiktionary_spaced.jsonl"] = wk["spaced_jsonl_sha256"]
    wn = _committed_json(ctx, "reference/research/space_census/wordnet_census.json")
    out["wordnet.txt"] = wn["anchor"]["exception_sha256"]
    out["wordnet_plain.txt"] = wn["anchor"]["plain_sha256"]
    out["space_census/wordnet_spaced.jsonl"] = wn["spaced_jsonl_sha256"]
    return out


def reproduction_checks(ctx: Context) -> list[dict]:
    """Every rebuilt file against the sha256 its record names."""
    ws = ctx.ws
    checks = []
    prev = ctx.previous_pin
    derived = ws.data / "cache" / "derived"
    committed = committed_hashes(ctx)
    # a committed record's sha256 where one names the file; else the
    # previous pin's own file (the metas, the plain sets, the SCOWL tiers)
    for name in DERIVED_FILES:
        if name in committed:
            checks.append(_compare(f"derived/{name}", derived / name,
                                   committed[name]))
            continue
        old = prev / "cache" / "derived" / name
        checks.append(_compare(f"derived/{name}", derived / name,
                               sha256_file(old) if old.exists() else None,
                               "the previous pin's file"))
    for rel in SPACE_CENSUS_FILES:
        if rel in committed:
            checks.append(_compare(rel, ws.data / "cache" / rel, committed[rel]))
            continue
        old = prev / "cache" / rel
        checks.append(_compare(rel, ws.data / "cache" / rel,
                               sha256_file(old) if old.exists() else None,
                               "the previous pin's file"))
    from ceol.ingest.evidence_sources import EOL_DERIVED_PINS
    lists_dir = ws.inputs / "english-openlist" / ".cache" / "sources" / "derived"
    for sid in OWN_LISTS:
        checks.append(_compare(f"lists/{sid}.txt", lists_dir / f"{sid}.txt",
                               EOL_DERIVED_PINS[sid][0]))
    rec, keys = EVIDENCE_RECORD
    evidence = _committed_json(ctx, rec)
    checks.append(_compare("evidence.parquet", ws.data / "evidence.parquet",
                           _dig(evidence, keys)))
    checks.append(_compare(
        "wordnet_beyond_frame.txt",
        ws.pipeline / "research" / "evidence" / "wordnet_beyond_frame.txt",
        evidence["artifacts"]["wordnet_beyond_frame_sha256"]))
    gb, gb_sha = carried_aggregate(ctx, ws)
    checks.append(_compare(f"carried/{gb.name}", gb, gb_sha))
    for name, _module, rec, keys in LAYERS:
        checks.append(_compare(name, ws.data / name,
                               _dig(_committed_json(ctx, rec), keys)))
    for version in RELEASES:
        record = _committed_json(
            ctx, f"pipeline/research/release/release_{version}.json")
        rel = ws.data / "release" / f"ceol-universe-{version}"
        for f in record["files"]:
            checks.append(_compare(f"release {version}/{f['path']}",
                                   rel / f["path"], f["sha256"]))
        for d in record.get("documents", []):
            checks.append(_compare(f"release {version}/{d['path']}",
                                   rel / d["path"], d["sha256"]))
    record = _committed_json(ctx, "pipeline/research/release/open_subset_v1.0.json")
    open_dir = ctx.ckpt.path("release", "open")
    for c in record["configs"]:
        checks.append(_compare(f"open/{c['path']}", open_dir / c["path"],
                               c["sha256"]))
    for name, doc in record["documents"].items():
        checks.append(_compare(f"open/{name}", open_dir / name, doc["sha256"]))
    return checks


def record_differences(ctx: Context) -> list[dict]:
    """The records the builds wrote beside their code, against the committed
    ones: byte-equal, or the top-level keys that differ."""
    commit = read_json(ctx.ckpt.path("preflight.json"))["commit"]
    out = []
    for path in sorted((ctx.ws.work / "pipeline" / "research").rglob("*.json")):
        rel = path.relative_to(ctx.ws.work).as_posix()
        try:
            committed = _git(ctx.repo, "show", f"{commit}:{rel}")
        except subprocess.CalledProcessError:
            out.append({"record": rel, "status": "new"})
            continue
        now = path.read_text(encoding="utf-8")
        if now.strip() == committed.strip():
            continue
        try:
            a, b = json.loads(committed), json.loads(now)
            keys = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
        except (json.JSONDecodeError, AttributeError):
            keys = ["(not a JSON object)"]
        out.append({"record": rel, "status": "differs", "keys": keys})
    return out


def step_assert(ctx: Context) -> list[Path]:
    result: dict = {"mode": ctx.mode}
    if ctx.mode == "reproduce":
        checks = reproduction_checks(ctx)
        result["checks"] = checks
        result["records"] = record_differences(ctx)
        bad = [c for c in checks if c["status"] != "match"]
        result["reproduced"] = not bad
        result["summary"] = {s: sum(c["status"] == s for c in checks)
                             for s in sorted({c["status"] for c in checks})}
    else:
        result["checks"] = []
        result["note"] = (
            "the release build's own assertions ran in step 8 and refuse on "
            "a failure; this command does not yet run the consumer checks, "
            "the figure check, or a second run of steps 4 to 8 on a new cut")
    out = ctx.ckpt.path("ASSERT.json")
    write_json(out, result)
    if ctx.mode == "reproduce" and not result["reproduced"]:
        names = ", ".join(c["name"] for c in checks if c["status"] != "match")
        raise StepError(f"the reproduction differs: {names} (ASSERT.json)")
    return [out]


# ---------------------------------------------------------------------------
# Steps 5, 10, 11
# ---------------------------------------------------------------------------

def step_screens(ctx: Context) -> list[Path]:
    from .screens import checkpoint_screens
    return checkpoint_screens(ctx)


def step_render(ctx: Context) -> list[Path]:
    from .render import render_all
    return render_all(ctx)


def step_stop(ctx: Context) -> list[Path]:
    from .render import needs_person
    out = ctx.ckpt.path("NEEDS_PERSON.json")
    write_json(out, needs_person(ctx))
    ctx.log(f"[stop] nothing published; {ctx.ckpt.path('REVIEW.md')} lists "
            "what needs a person")
    return [out]


STEPS = (
    (0, "preflight", step_preflight),
    (1, "resolve", step_resolve),
    (2, "fetch", step_fetch),
    (3, "archive", step_archive),
    (4, "derive", step_derive),
    (5, "screens", step_screens),
    (6, "measure", step_measure),
    (7, "history", step_history),
    (8, "pin-release", step_pin_release),
    (9, "assert", step_assert),
    (10, "render", step_render),
    (11, "stop", step_stop),
)
#: the steps a reproduction runs
REPRODUCE = (0, 4, 5, 6, 7, 8, 9, 10)
#: the steps that run every time: the assertions hash files that earlier
#: steps' markers do not cover, so a kept result could be stale
ALWAYS_RUN = (9,)
#: what a kept step's result also needs, beyond its outputs' sha256s
KEPT_CHECKS = {"archive": archive_lines_hold, "measure": carried_aggregate_holds}


def kept(ctx: Context, number: int, name: str) -> bool:
    """A step is kept on a resume while its outputs keep their recorded
    sha256 and its own further check, if it has one, holds."""
    return ctx.ckpt.is_done(number, name) and \
        KEPT_CHECKS.get(name, lambda _ctx: True)(ctx)


def resume_refusal(ctx: Context, numbers: tuple[int, ...],
                   from_step: int | None = None) -> str | None:
    """Why a resume would stop before any step runs, or None."""
    started = ctx.ckpt.path("preflight.json")
    preflight_runs = 0 in numbers and (
        (from_step is not None and from_step <= 0)
        or not ctx.ckpt.is_done(0, "preflight"))
    if started.exists() and not preflight_runs and ctx.repo is not None:
        # the builders run from the commit step 0 recorded, the steps from
        # this checkout: a resume on other code, committed or not, would
        # mix the two
        was = read_json(started).get("commit")
        now = _git(ctx.repo, "rev-parse", "HEAD").strip()
        if was and was != now:
            return (f"this checkpoint was started on commit {was[:10]}, "
                    f"and the checkout is at {now[:10]}: give --from-step 0 "
                    "to run every step again on this code")
        if _git(ctx.repo, "status", "--porcelain", "--untracked-files=no"):
            return ("the tree has uncommitted changes to tracked files; a "
                    "checkpoint resumes only on the committed code it started "
                    "on")
        recorded = read_json(started).get("settings")
        if recorded is not None and recorded != settings(ctx):
            changed = sorted(k for k, v in settings(ctx).items()
                             if recorded.get(k) != v)
            return (f"this checkpoint was started with other settings "
                    f"({', '.join(changed)}): give --from-step 0 to run every "
                    "step again with these")
    return None


def resume_plan(ctx: Context, numbers: tuple[int, ...],
                from_step: int | None = None,
                to_step: int | None = None) -> list[tuple[int, str, str]]:
    """What a resume would do with each step, by the test `run_steps` uses:
    kept, or run (again): every step from `from_step`, every step after one
    that runs, and the assertions on every resume."""
    out, rerun = [], False
    for number, name, _fn in STEPS:
        if number not in numbers:
            continue
        if to_step is not None and number > to_step:
            break
        if from_step is not None and number >= from_step:
            rerun = True
        if not rerun and number not in ALWAYS_RUN and kept(ctx, number, name):
            out.append((number, name, "done"))
            continue
        rerun = True
        if number in ALWAYS_RUN and ctx.ckpt.is_done(number, name):
            state = "done; runs again on every resume"
        elif ctx.ckpt.marker(number, name).exists():
            state = "runs again"
        else:
            state = "not run"
        out.append((number, name, state))
    return out


def run_steps(ctx: Context, numbers: tuple[int, ...],
              from_step: int | None = None, to_step: int | None = None) -> None:
    if from_step is not None:
        removed = ctx.ckpt.clear_from(from_step)
        if removed:
            ctx.log(f"[checkpoint] cleared {', '.join(removed)}")
    refusal = resume_refusal(ctx, numbers)
    if refusal:
        raise StepError(refusal)
    rerun = False
    for number, name, fn in STEPS:
        if number not in numbers:
            continue
        if to_step is not None and number > to_step:
            break
        if not rerun and number not in ALWAYS_RUN and kept(ctx, number, name):
            ctx.log(f"[checkpoint] step {number} ({name}): done, kept")
            continue
        rerun = True
        # this step's marker and every later one go before it runs, so an
        # interrupted run never leaves a later step marked done on old inputs
        ctx.ckpt.clear_from(number)
        ctx.log(f"[checkpoint] step {number} ({name}): running "
                f"({dt.datetime.now().strftime('%H:%M:%S')})")
        outputs = fn(ctx)
        ctx.ckpt.mark_done(number, name, outputs)
        ctx.log(f"[checkpoint] step {number} ({name}): done "
                f"({dt.datetime.now().strftime('%H:%M:%S')})")
