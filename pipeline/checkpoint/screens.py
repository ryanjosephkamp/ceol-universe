"""Step 5: the Wiktionary screens (PLAN §5, §6, R-012).

Step 4 writes the English Wiktionary extraction into
`data/cache/wiktionary/`; this step writes the sets step 6 reads into
`data/cache/derived/`, after two rules:

- **Maturity.** A listing that is not open yet opens only when the English
  entry is in this checkpoint's dump and was already in a dump at least six
  months older (the newest such dump among the source's pins: a previous
  checkpoint's, or a mid-year dump archived by hand). An entry that passes
  only the first test goes to `screens/wiktionary_pending.tsv` and is tested
  again at the next checkpoint. Listings already open are kept: the rule
  never reopens or closes one.
- **The maintainer's entries.** A page counts as the maintainer's when an
  account in `maintainer_accounts.toml` created it or added its English
  section (the edit that took the page from no `==English==` heading to
  one), or when the maintainer's tracker lists it. With the rule `exclude`,
  those entries are not counted as Wiktionary evidence in any version; they
  are recorded in `private/wiktionary_maintainer.tsv` with the revision and
  date. The candidates are the pages the accounts edited, from the MediaWiki
  API's user contributions, and each one's revision history decides.

A reproduction applies neither rule: the pin it rebuilds precedes both, so
this step copies the extraction unchanged.

The accounts' names are read from the private registry and are never
written to a file, a log, or a record.
"""

from __future__ import annotations

import calendar
import contextlib
import datetime as dt
import json
import re
import shutil
import tomllib
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

from .layout import sha256_file, write_json

MATURITY_MONTHS = 6
#: a share of the English set above which a change of input kind stops the
#: run (PLAN §4, UPKEEP §4's migration check)
MIGRATION_TOLERANCE = 0.0001
API = "https://en.wiktionary.org/w/api.php"
ENGLISH_HEADING = re.compile(r"^==\s*English\s*==\s*$", re.M)
PENDING_HEADER = "key\ttitle\tpage_id\trev_id\trev_timestamp\n"
MAINTAINER_HEADER = "key\ttitle\tpage_id\thow\trev_id\trev_timestamp\n"


class ScreenError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Reading the extraction
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Page:
    key: str
    title: str
    page_id: int
    ns: int
    rev_id: int
    rev_timestamp: str


def read_pages(path: Path) -> list[Page]:
    pages = []
    with open(path, encoding="utf-8") as f:
        next(f)
        for line in f:
            key, title, pid, ns, rid, ts = line.rstrip("\n").split("\t")
            pages.append(Page(key, title, int(pid), int(ns), int(rid), ts))
    return pages


def read_set(path: Path) -> set[str]:
    if not path.exists():
        return set()
    with open(path, encoding="utf-8") as f:
        return {line.rstrip("\n") for line in f if line.strip()}


#: written last into an extraction folder the screen made: each file's
#: sha256, so that the folder counts only while every file keeps it
COMPLETE = ".complete"


def _whole(folder: Path) -> bool:
    stamp = folder / COMPLETE
    if not stamp.exists():
        return False
    try:
        files = json.loads(stamp.read_text())
    except json.JSONDecodeError:
        return False
    return bool(files) and all((folder / n).exists() and
                               sha256_file(folder / n) == sha
                               for n, sha in files.items())


def spaced_keys(folder: Path) -> set[str] | None:
    """An extraction's spaced English keys: its spaced set, else, for a pin
    written before the command (it has none), the keys of the same pin's
    spaced census (`../space_census/wiktionary_spaced.jsonl`), which lists
    exactly those keys. None when neither is there."""
    path = folder / "wiktionary_english_spaced.txt"
    if path.exists():
        return read_set(path)
    census = folder.parent / "space_census" / "wiktionary_spaced.jsonl"
    if census.exists():
        with open(census, encoding="utf-8") as f:
            return {json.loads(line)["key"] for line in f if line.strip()}
    return None


def english_keys(folder: Path) -> set[str]:
    """Every English key an extraction lists, single-token and spaced. An
    extraction whose spaced keys cannot be read is refused."""
    spaced = spaced_keys(folder)
    if spaced is None:
        raise ScreenError(f"{folder.name}: the extraction lists no spaced keys "
                          "and no spaced census is beside it")
    return read_set(folder / "wiktionary_english_all.txt") | spaced


def dump_date(version: str) -> dt.date:
    """A run's date from its version: `20260801` or `2026-11-01`."""
    digits = version.replace("-", "")
    if not re.fullmatch(r"\d{8}", digits):
        raise ScreenError(f"version {version!r} is not a dump date")
    return dt.date(int(digits[:4]), int(digits[4:6]), int(digits[6:]))


def months_later(day: dt.date, months: int) -> dt.date:
    """The same day `months` later, clamped to the month's last day."""
    m = day.month - 1 + months
    year, month = day.year + m // 12, m % 12 + 1
    return dt.date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


# ---------------------------------------------------------------------------
# The maturity rule
# ---------------------------------------------------------------------------

def mature_dump(pins: list[tuple[str, object]], current: dt.date,
                months: int = MATURITY_MONTHS):
    """The newest of `(version, value)` dated at least `months` before
    `current`, or None."""
    eligible = [(dump_date(v), v, x) for v, x in pins
                if months_later(dump_date(v), months) <= current]
    if not eligible:
        return None
    _day, version, value = max(eligible, key=lambda t: t[0])
    return version, value


def maturity(now: set[str], open_now: set[str],
             earlier: set[str] | None) -> tuple[set[str], set[str]]:
    """(admitted, pending). An open listing still listed is kept; a new one
    is admitted only when the earlier dump lists it too."""
    kept = now & open_now
    new = now - open_now
    if earlier is None:
        return kept, new
    return kept | (new & earlier), new - earlier


# ---------------------------------------------------------------------------
# The maintainer rule
# ---------------------------------------------------------------------------

def account_name(name: str) -> str:
    """A MediaWiki user name as the wiki stores it: underscores as spaces,
    the first letter in capitals."""
    name = name.replace("_", " ").strip()
    return name[:1].upper() + name[1:]


def load_maintainer(private_dir: Path) -> tuple[str, set[str], set[str]]:
    """(rule, account names, tracker titles) from the private registry."""
    path = Path(private_dir) / "maintainer_accounts.toml"
    if not path.exists():
        raise ScreenError("maintainer_accounts.toml is absent from the private "
                          "registry; the maintainer rule needs it")
    with open(path, "rb") as f:
        data = tomllib.load(f)
    rule = data.get("rule", "exclude")
    if rule != "exclude":
        raise ScreenError(f"maintainer rule {rule!r}: only `exclude` is built "
                          "(R-012); a flagged entry would need a mark the "
                          "release does not carry")
    accounts = {account_name(a["username"]) for a in data.get("account", [])
                if a.get("wiki", "en.wiktionary.org") == "en.wiktionary.org"}
    tracker_path = Path(private_dir) / "maintainer_tracker.tsv"
    titles = set()
    if tracker_path.exists():
        with open(tracker_path, encoding="utf-8") as f:
            titles = {line.split("\t")[0].strip() for line in f
                      if line.strip() and not line.startswith("#")}
    return rule, accounts, titles


def maintainer_edit(revisions: list[dict], accounts: set[str],
                    up_to: int | None = None) -> dict | None:
    """How a page is the maintainer's, from its revisions oldest first
    (`revid`, `timestamp`, `user`, `content`), up to revision `up_to`: it
    was created by an account, or an account's edit ever took it from no
    English section to one (UPKEEP §12: such an entry is not counted in any
    version, so a later removal and restoration by someone else does not
    undo it). None when neither."""
    revs = [r for r in revisions if up_to is None or r["revid"] <= up_to]
    if not revs:
        return None
    first = revs[0]
    if account_name(first.get("user", "")) in accounts:
        return {"how": "created", "rev_id": first["revid"],
                "rev_timestamp": first["timestamp"]}
    had = False
    for r in revs:
        has = bool(ENGLISH_HEADING.search(r.get("content") or ""))
        if has and not had and account_name(r.get("user", "")) in accounts:
            return {"how": "added_english", "rev_id": r["revid"],
                    "rev_timestamp": r["timestamp"]}
        had = has
    return None


def _api(http, **params) -> dict:
    """One API answer. An error, a warning, or an answer without its
    `query` stops the screen: an empty answer read as "no edits" would let
    the maintainer's pages through."""
    params = {"format": "json", "formatversion": "2", **params}
    data = json.loads(http.get_text(f"{API}?{urllib.parse.urlencode(params)}"))
    if "error" in data or "warnings" in data or "query" not in data:
        raise ScreenError(f"the MediaWiki API refused a {params.get('list') or params.get('prop')} "
                          "request; the maintainer screen cannot be trusted")
    return data


def contributed_pages(http, account: str) -> set[int]:
    """The page ids an account edited, in every namespace: the API files a
    contribution under the page's namespace now, and a page moved out of
    namespace 0 since the dump keeps its id."""
    ids: set[int] = set()
    cont: dict = {}
    while True:
        data = _api(http, action="query", list="usercontribs", ucuser=account,
                    uclimit="500", ucprop="ids", **cont)
        if "usercontribs" not in data["query"]:
            raise ScreenError("the API's answer holds no contribution list; "
                              "the maintainer screen cannot be trusted")
        ids |= {c["pageid"] for c in data["query"]["usercontribs"]}
        if "continue" not in data:
            if not ids:
                registered_without_edits(http, account)
            return ids
        cont = {"uccontinue": data["continue"]["uccontinue"]}


def registered_without_edits(http, account: str) -> None:
    """An account with no contributions passes only when the wiki has it
    registered with an edit count of 0 (the maintainer made no entries); an
    account the wiki does not know, or one whose count says it edited, stops
    the screen, since a misspelled name would let his pages through."""
    data = _api(http, action="query", list="users", ususers=account,
                usprop="editcount")
    users = data["query"].get("users") or [{}]
    user = users[0]
    uid = user.get("userid")
    if user.get("missing") or user.get("invalid") or type(uid) is not int \
            or uid <= 0:
        raise ScreenError("an account in the maintainer file is not "
                          "registered on the wiki by the API's answer; a "
                          "person checks the account name")
    count = user.get("editcount")
    if type(count) is not int:
        raise ScreenError("the API's answer gives no edit count for an "
                          "account in the maintainer file")
    if count != 0:
        raise ScreenError("an account in the maintainer file has edits by its "
                          "edit count but none in its contributions; a person "
                          "checks it (deleted or hidden edits)")


def page_revisions(http, page_id: int, up_to: int) -> list[dict]:
    """A page's revisions oldest first, up to revision `up_to`, with each
    one's user and wikitext."""
    out: list[dict] = []
    cont: dict = {}
    while True:
        data = _api(http, action="query", prop="revisions", pageids=str(page_id),
                    rvprop="ids|timestamp|user|content", rvslots="main",
                    rvdir="newer", rvlimit="50", rvendid=str(up_to), **cont)
        pages = data["query"].get("pages")
        if not pages:
            raise ScreenError(f"page {page_id}: the API returned no page")
        for page in pages:
            if page.get("missing") or page.get("invalid"):
                raise ScreenError(f"page {page_id}: the API has no such page "
                                  "(deleted or moved since the dump); a person "
                                  "decides")
            for r in page.get("revisions", []):
                main = r.get("slots", {}).get("main", {})
                if "user" not in r or r.get("userhidden") or "content" not in main \
                        or main.get("texthidden") or main.get("textmissing"):
                    raise ScreenError(f"page {page_id}, revision {r.get('revid')}: "
                                      "its author or text is not available; a "
                                      "person decides")
                out.append({"revid": r["revid"], "timestamp": r["timestamp"],
                            "user": r["user"], "content": main["content"]})
        if "continue" not in data:
            if not out or out[-1]["revid"] != up_to:
                raise ScreenError(f"page {page_id}: the API's history does not "
                                  f"reach revision {up_to}, the dump's")
            return out
        cont = {"rvcontinue": data["continue"]["rvcontinue"]}


def maintainer_pages(pages: list[Page], accounts: set[str], tracker: set[str],
                     http) -> dict[int, dict]:
    """page id -> how the page is the maintainer's, for this dump's pages."""
    by_id = {p.page_id: p for p in pages}
    by_title = {p.title: p for p in pages}
    found: dict[int, dict] = {}
    for title in sorted(tracker):
        p = by_title.get(title)
        if p is not None:
            found[p.page_id] = {"how": "tracker", "rev_id": p.rev_id,
                                "rev_timestamp": p.rev_timestamp}
    candidates: set[int] = set()
    for account in sorted(accounts):
        candidates |= contributed_pages(http, account)
    for pid in sorted(candidates & set(by_id)):
        hit = maintainer_edit(page_revisions(http, pid, by_id[pid].rev_id),
                              accounts, up_to=by_id[pid].rev_id)
        if hit is not None:
            found.setdefault(pid, hit)
    return found


# ---------------------------------------------------------------------------
# The migration check (a change of input kind)
# ---------------------------------------------------------------------------

def migration_difference(a: set[str], b: set[str]) -> dict:
    """The two inputs' English sets compared: the share of their union in
    one only, and whether it is within the tolerance."""
    union = a | b
    only = len(a ^ b)
    share = only / len(union) if union else 0.0
    return {"in_one_only": only, "union": len(union), "share": share,
            "within_tolerance": share <= MIGRATION_TOLERANCE}


# ---------------------------------------------------------------------------
# Writing the screened sets
# ---------------------------------------------------------------------------

def write_screened(src: Path, out: Path, keep: set[str], screens: dict) -> None:
    """The extraction in `src` written to `out` with only the keys in `keep`,
    through the extraction's own writer, the meta recording the screens."""
    from ceol.grammar import SPACE
    from ceol.ingest import common
    from ceol.ingest.wiktionary_english import Extraction, write
    meta = json.loads((src / "wiktionary_english.meta.json").read_text())
    english = english_keys(src) & keep
    nouns = read_set(src / "wiktionary_english_nouns.txt") & keep
    pages = [(p.key, p.title, p.page_id, p.ns, p.rev_id, p.rev_timestamp)
             for p in read_pages(src / "wiktionary_english_pages.tsv")
             if p.key in keep]
    ex = Extraction(pages_scanned=meta["pages_scanned"], english=english,
                    nouns=nouns, pages=pages)
    assert all(SPACE not in k for k in ex.nouns)
    common.RETRIEVED["wiktionary_english"] = meta["retrieved"]
    write(ex, out, artifact_sha256=meta["artifact_sha256"], url=meta["url"],
          input_meta=meta.get("input"), screens=screens)


def _write_tsv(path: Path, header: str, rows) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(header)
        for row in rows:
            f.write("\t".join(str(v) for v in row) + "\n")
    return path


def checkpoint_screens(ctx) -> list[Path]:
    from . import registry as registry_mod
    from .history import open_listings
    from .steps import WIKTIONARY_FILES
    from .layout import read_json
    import pyarrow.parquet as pq

    ws = ctx.ws
    src = ws.data / "cache" / "wiktionary"
    derived = ws.data / "cache" / "derived"
    derived.mkdir(parents=True, exist_ok=True)
    outputs = [derived / name for name in WIKTIONARY_FILES]
    summary = ctx.ckpt.path("screens.json")
    if ctx.mode == "reproduce":
        for name in WIKTIONARY_FILES:
            shutil.copyfile(src / name, derived / name)
        write_json(summary, {"applied": False,
                             "reason": "a reproduction of a pin that precedes "
                                       "the maturity and maintainer rules"})
        return outputs + [summary]

    meta = json.loads((src / "wiktionary_english.meta.json").read_text())
    now = english_keys(src)
    pages = read_pages(src / "wiktionary_english_pages.tsv")
    fetched = read_json(ctx.ckpt.path("fetch.json"))
    current = next(f for f in fetched["files"]
                   if f["source"] == "wiktionary_english")
    current_date = dump_date(current["version"])

    # the migration check: a change of input kind needs both inputs of one month
    prev_meta_path = Path(ctx.previous_pin) / "cache" / "derived" / \
        "wiktionary_english.meta.json"
    prev_meta = json.loads(prev_meta_path.read_text()) \
        if prev_meta_path.exists() else {}
    kind = meta.get("input", {}).get("kind", "pages_articles")
    prev_kind = prev_meta.get("input", {}).get("kind", "pages_articles")
    if kind != prev_kind:
        from .steps import NeedsPerson
        raise NeedsPerson(
            f"the Wiktionary input changed from {prev_kind} to {kind}: the "
            "migration check (PLAN §4) needs both inputs of one month, "
            "extracted and compared, before any listing may close")

    # the listings open now
    if ctx.previous_history:
        open_now = open_listings(pq.read_table(ctx.previous_history)) \
            .get("wiktionary_english", set())
        open_from = "the previous listing history"
    else:
        open_now = english_keys(Path(ctx.previous_pin) / "cache" / "derived")
        open_from = "the previous pin's extraction"

    # the newest pinned dump at least six months older than this one
    source = ctx.registry["wiktionary_english"]
    pinned = [(p.version, p) for p in source.pins]
    found = mature_dump(pinned, current_date)
    earlier = None
    earlier_note = f"no pinned dump is {MATURITY_MONTHS} months older"
    if found is not None:
        version, pin = found
        earlier = _english_set_of(ctx, ws, pin)
        earlier_note = f"the dump of {version}"
    admitted, pending = maturity(now, open_now, earlier)

    # the maintainer's entries
    rule, accounts, tracker = load_maintainer(ctx.private_registry or
                                              registry_mod.PRIVATE_REGISTRY)
    if not accounts and not tracker:
        raise ScreenError("the maintainer rule names no account and no tracker")
    mine = maintainer_pages(pages, accounts, tracker, ctx.http)
    mine_keys = {p.key for p in pages if p.page_id in mine}
    keep = admitted - mine_keys

    pending_rows = sorted((p.key, p.title, p.page_id, p.rev_id, p.rev_timestamp)
                          for p in pages if p.key in pending)
    mine_rows = sorted((p.key, p.title, p.page_id, mine[p.page_id]["how"],
                        mine[p.page_id]["rev_id"],
                        mine[p.page_id]["rev_timestamp"])
                       for p in pages if p.page_id in mine)
    pending_path = _write_tsv(ctx.ckpt.path("screens", "wiktionary_pending.tsv"),
                              PENDING_HEADER, pending_rows)
    mine_path = _write_tsv(ctx.ckpt.path("private", "wiktionary_maintainer.tsv"),
                           MAINTAINER_HEADER, mine_rows)
    screens = {"maturity": {"months": MATURITY_MONTHS, "earlier": earlier_note,
                            "open_from": open_from, "pending": len(pending)},
               "maintainer": {"rule": rule, "pages": len(mine),
                              "keys_left": len(mine_keys & admitted)}}
    write_screened(src, derived, keep, screens)
    write_json(summary, {"applied": True, "english_keys": len(now),
                         "kept": len(keep), **screens})
    return outputs + [pending_path, mine_path, summary]


@contextlib.contextmanager
def _retrieved_on(day):
    """The extraction's meta records the pin's own retrieval date, never
    the day it runs."""
    from ceol.ingest import common
    before = common.RETRIEVED.get("wiktionary_english")
    common.RETRIEVED["wiktionary_english"] = day.isoformat()
    try:
        yield
    finally:
        if before is None:
            common.RETRIEVED.pop("wiktionary_english", None)
        else:
            common.RETRIEVED["wiktionary_english"] = before


def _english_set_of(ctx, ws, pin) -> set[str]:
    """An earlier dump's English keys, as extracted, before any screen: the
    previous pin's extraction when it read that dump and no screen touched
    it (its `cache/wiktionary/`, or a `cache/derived/` whose meta records no
    screen), else the archived dump extracted into the workspace."""
    from ceol.ingest import wiktionary_english
    for folder in (Path(ctx.previous_pin) / "cache" / "wiktionary",
                   Path(ctx.previous_pin) / "cache" / "derived"):
        meta_path = folder / "wiktionary_english.meta.json"
        if not meta_path.exists() or \
                not (folder / "wiktionary_english_all.txt").exists() or \
                spaced_keys(folder) is None:
            continue
        meta = json.loads(meta_path.read_text())
        if "screens" in meta:
            continue
        if any(f.sha256 == meta.get("artifact_sha256") for f in pin.files):
            return english_keys(folder)
    out = ws.data / "cache" / f"wiktionary-{pin.version}"
    if out.exists() and not _whole(out):
        shutil.rmtree(out)                # not known to be whole: again
    if not out.exists():
        from .steps import _archived, stage_export
        # extracted into a partial folder and renamed only when whole, so an
        # interrupted extraction is never read as a complete one
        final, out = out, out.with_name(out.name + ".partial")
        if out.exists():
            shutil.rmtree(out)
        out.mkdir(parents=True)
        with _retrieved_on(pin.retrieved):
            sums = [f for f in pin.files if f.role == "sha256sums"]
            if sums:
                # every part with its pinned sha256, as a new cut's export is
                entries = [{"path": _archived(ctx, f.archive_path),
                            "name": f.name, "sha256": f.sha256}
                           for f in pin.files
                           if f.role in ("sha256sums", "part")]
                path = stage_export(entries, ws.inputs /
                                    f"wiktionary-export-{pin.version}",
                                    sums[0].name)
                wiktionary_english.run(sha256sums=path, out_dir=out,
                                       log=ctx.log)
            else:
                f = next(f for f in pin.files if f.role in (None, "dump"))
                wiktionary_english.run(dump=_archived(ctx, f.archive_path),
                                       out_dir=out, pin=f.sha256, log=ctx.log)
        (out / COMPLETE).write_text(json.dumps(
            {p.name: sha256_file(p) for p in sorted(out.iterdir())
             if p.name != COMPLETE}, indent=1) + "\n")
        out.rename(final)
        out = final
    return english_keys(out)
