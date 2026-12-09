"""Step 1: each source's latest version available on the cut date, by the
rule its registry entry names (`resolve`).

Every resolver reads the provider's own index (an HTML listing, a JSON API,
a feed) through `http.get_text(url)`, so the tests run each one against a
saved copy of that page. A resolver returns the version string verbatim,
the release date, and each file with its URL and the provider's checksum.

- `wikimedia_run`: the newest `enwiktionary-YYYYMMDD` run dated on or before
  the cut whose `dumpstatus.json` says the dump was done on or before the
  cut; the source's `dump_file` names the file (pages-articles or the
  all-titles list). If a run no longer offers pages-articles, the MediaWiki
  Content File Export of the same date, accepted only once its `SHA256SUMS`
  exists and was written on or before the cut; the copy of `SHA256SUMS` that
  named the parts is the one the fetch must download.
- `libreoffice_commit`: the newest commit of LibreOffice/dictionaries on or
  before the cut; the source's `locale` names the `.dic` and `.aff`.
- `scowl_release`: the newest SCOWL release on SourceForge on or before the
  cut (its feed gives each file's md5).
- `pypi`: the newest release on PyPI uploaded on or before the cut, with
  the sha256 PyPI states for its wheel.
- `frozen`, `pinned`: the registry's pin, unchanged; no fetch. A pinned
  source moves only by a decision.
- `manual` (a tournament list): the pin, unchanged, and a note that a new
  edition is a person's decision.
"""

from __future__ import annotations

import datetime as dt
import email.utils
import hashlib
import json
import re
import urllib.error

WIKIMEDIA = "https://dumps.wikimedia.org"
FILE_EXPORT = f"{WIKIMEDIA}/other/mediawiki_content_current"
GITHUB_API = "https://api.github.com/repos/LibreOffice/dictionaries"
GITHUB_RAW = "https://raw.githubusercontent.com/LibreOffice/dictionaries"
SCOWL_FEED = "https://sourceforge.net/projects/wordlist/rss?path=/SCOWL"
PYPI = "https://pypi.org/pypi"

#: the dumpstatus entry that writes each single file
WIKIMEDIA_TASKS = {"pages-articles.xml.bz2": "articlesdumprecombine",
                  "all-titles-in-ns0.gz": "pagetitlesdump"}


class ResolveError(RuntimeError):
    pass


def _resolved(source, version: str, release_date: dt.date | None,
              files: list[dict], archive_dir: str, **extra) -> dict:
    return {"source": source.id, "version": version,
            "release_date": release_date.isoformat() if release_date else None,
            "files": files, "archive_dir": archive_dir, **extra}


def _pin_result(source, cut: dt.date, note: str) -> dict:
    pin = source.pin_on(cut)
    return {"source": source.id, "version": pin.version if pin else None,
            "release_date": pin.release_date.isoformat()
            if pin and pin.release_date else None,
            "files": [], "unchanged": True, "note": note}


# ---------------------------------------------------------------------------
# Wikimedia
# ---------------------------------------------------------------------------

#: the dumpstatus states of an entry that will not change again
FINISHED = ("done", "failed", "skipped")


def wikimedia_runs(index_html: str) -> list[str]:
    """The run dates an index page lists, oldest first."""
    return sorted(set(re.findall(r'href="(\d{8})/"', index_html)))


def _index(http, url: str) -> str:
    """An index page; one that is not there (404) lists nothing, so the other
    kind of dump can still resolve. Any other error stops."""
    try:
        return http.get_text(url)
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        return ""


def resolve_wikimedia(source, cut: dt.date, http, wiki: str = "enwiktionary") -> dict:
    dump_file = source.extra.get("dump_file")
    task = WIKIMEDIA_TASKS.get(dump_file)
    if task is None:
        raise ResolveError(f"{source.id}: no dumpstatus entry for {dump_file!r}")
    runs = [r for r in wikimedia_runs(_index(http, f"{WIKIMEDIA}/{wiki}/"))
            if dt.date(int(r[:4]), int(r[4:6]), int(r[6:])) <= cut]
    legacy = None
    for run in reversed(runs):
        status = json.loads(http.get_text(f"{WIKIMEDIA}/{wiki}/{run}/dumpstatus.json"))
        entry = status.get("jobs", {}).get(task)
        name = f"{wiki}-{run}-{dump_file}"
        if entry is not None and entry.get("status") not in FINISHED:
            continue                      # still running: an older run may do
        if entry is None and any(j.get("status") not in FINISHED
                                 for j in status.get("jobs", {}).values()):
            continue                      # a run in progress may list it later
        if entry is None or entry.get("status") != "done" or \
                name not in entry.get("files", {}):
            continue                      # finished without the file
        f = entry["files"][name]
        updated = dt.date.fromisoformat(entry["updated"][:10])
        if updated > cut:
            continue                      # finished after the cut
        legacy = _resolved(
            source, run, updated,
            [{"name": name, "url": WIKIMEDIA + f["url"], "bytes": f["size"],
              "provider_checksum": f"sha1:{f['sha1']}"}],
            archive_dir=f"wiktionary/{wiki}-{run}", input_kind="pages_articles")
        break
    export_note = ""
    if dump_file == "pages-articles.xml.bz2":
        # a File Export complete by the cut and newer than the newest
        # pages-articles run is the latest version, whether or not a run of
        # its date exists (the runs may have ended)
        since = legacy["version"] if legacy else ""
        days = [d for d in file_export_dates(
                    _index(http, f"{FILE_EXPORT}/{wiki}/"))
                if dt.date.fromisoformat(d) <= cut and d.replace("-", "") > since]
        for day in reversed(days):
            try:
                return resolve_file_export(source, day.replace("-", ""), cut,
                                           http, wiki)
            except ResolveError as e:
                export_note = export_note or f" ({e})"
    if legacy is not None:
        return legacy
    raise ResolveError(f"{source.id}: no finished run on or before {cut}"
                       + export_note)


def listing_dates(index_html: str) -> dict[str, dt.date]:
    """name -> the date an Apache-style index lists beside it
    (`08-Nov-2026 09:22`)."""
    out = {}
    for name, day in re.findall(
            r'<a href="([^"/]+)">[^<]*</a>\s+(\d{2}-[A-Z][a-z]{2}-\d{4})', index_html):
        out[name] = dt.datetime.strptime(day, "%d-%b-%Y").date()
    return out


def file_export_dates(index_html: str) -> list[str]:
    return sorted(set(re.findall(r'href="(\d{4}-\d{2}-\d{2})/"', index_html)))


def resolve_file_export(source, run: str, cut: dt.date, http,
                        wiki: str = "enwiktionary") -> dict:
    """The File Export of the run's date (YYYY-MM-DD), complete only once its
    SHA256SUMS exists."""
    day = f"{run[:4]}-{run[4:6]}-{run[6:]}"
    if day not in file_export_dates(http.get_text(f"{FILE_EXPORT}/{wiki}/")):
        raise ResolveError(f"{source.id}: no File Export of {day}")
    base = f"{FILE_EXPORT}/{wiki}/{day}/xml/bzip2/"
    try:
        listing = http.get_text(base)
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        raise ResolveError(f"{source.id}: the File Export of {day} has no "
                           "xml/bzip2 folder yet, so it is not complete") from None
    written = listing_dates(listing).get("SHA256SUMS")
    if written is None:
        raise ResolveError(f"{source.id}: the File Export of {day} has no "
                           "SHA256SUMS yet, so it is not complete")
    if written > cut:
        raise ResolveError(f"{source.id}: the File Export of {day} was "
                           f"completed on {written}, after the cut {cut}")
    sums_text = http.get_text(base + "SHA256SUMS")
    sums_sha = hashlib.sha256(sums_text.encode("utf-8")).hexdigest()
    files = [{"name": "SHA256SUMS", "url": base + "SHA256SUMS",
              "role": "sha256sums", "provider_checksum": f"sha256:{sums_sha}"}]
    for line in sums_text.splitlines():
        if not line.strip():
            continue
        digest, _, name = line.partition("  ")
        files.append({"name": name.lstrip("*"), "url": base + name.lstrip("*"),
                      "provider_checksum": f"sha256:{digest}", "role": "part"})
    return _resolved(source, day, dt.date.fromisoformat(day), files,
                     archive_dir=f"wiktionary/{wiki}-file-export-{day}",
                     input_kind="file_export",
                     note="the File Export is newer than any pages-articles "
                          "run on the cut date and is read instead; the "
                          "migration check (PLAN §4) applies")


# ---------------------------------------------------------------------------
# LibreOffice dictionaries
# ---------------------------------------------------------------------------

def resolve_libreoffice(source, cut: dt.date, http) -> dict:
    locale = source.extra.get("locale")
    if not locale:
        raise ResolveError(f"{source.id}: `locale` is required")
    commits = json.loads(http.get_text(
        f"{GITHUB_API}/commits?sha=master&until={cut.isoformat()}T23:59:59Z"
        "&per_page=1"))
    if not commits:
        raise ResolveError(f"{source.id}: no commit on or before {cut}")
    sha = commits[0]["sha"]
    date = dt.date.fromisoformat(commits[0]["commit"]["committer"]["date"][:10])
    files = []
    for ext, role in ((".dic", "dic"), (".aff", "aff")):
        path = f"en/{locale}{ext}"
        meta = json.loads(http.get_text(f"{GITHUB_API}/contents/{path}?ref={sha}"))
        files.append({"name": f"{locale}{ext}", "role": role,
                      "url": f"{GITHUB_RAW}/{sha}/{path}", "bytes": meta["size"],
                      "provider_checksum": f"gitblob:{meta['sha']}"})
    return _resolved(source, sha, date, files,
                     archive_dir=f"libreoffice-dictionaries/{sha[:12]}")


# ---------------------------------------------------------------------------
# SCOWL
# ---------------------------------------------------------------------------

def scowl_releases(feed: str) -> list[dict]:
    """The `.tar.gz` releases a SourceForge feed lists."""
    out = []
    for item in re.findall(r"<item>(.*?)</item>", feed, re.S):
        title = re.search(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", item)
        if not title:
            continue
        m = re.fullmatch(r"/SCOWL/([\d.]+)/(scowl-[\d.]+\.tar\.gz)", title.group(1))
        if not m:
            continue
        pub = re.search(r"<pubDate>(.*?)</pubDate>", item)
        md5 = re.search(r'<media:hash algo="md5">([0-9a-f]{32})</media:hash>', item)
        link = re.search(r"<link>(.*?)</link>", item)
        out.append({"version": m.group(1), "name": m.group(2),
                    "date": email.utils.parsedate_to_datetime(pub.group(1)).date()
                    if pub else None,
                    "md5": md5.group(1) if md5 else None,
                    "url": link.group(1) if link else None})
    return out


def resolve_scowl(source, cut: dt.date, http) -> dict:
    releases = [r for r in scowl_releases(http.get_text(SCOWL_FEED))
                if r["date"] and r["date"] <= cut]
    if not releases:
        raise ResolveError(f"{source.id}: no release on or before {cut}")
    r = max(releases, key=lambda r: (r["date"], r["version"]))
    if not r["md5"]:
        raise ResolveError(f"{source.id}: the feed states no md5 for "
                           f"{r['name']}; it cannot be verified")
    url = f"https://downloads.sourceforge.net/wordlist/{r['name']}"
    return _resolved(source, r["version"], r["date"],
                     [{"name": r["name"], "url": url,
                       "provider_checksum": f"md5:{r['md5']}"}],
                     archive_dir=f"scowl/{r['version']}")


# ---------------------------------------------------------------------------
# PyPI
# ---------------------------------------------------------------------------

def resolve_pypi(source, cut: dt.date, http) -> dict:
    package = source.extra.get("package")
    if not package:
        raise ResolveError(f"{source.id}: `package` is required")
    data = json.loads(http.get_text(f"{PYPI}/{package}/json"))
    best = None
    for version, files in data["releases"].items():
        wheels = [f for f in files if f["filename"].endswith("-py3-none-any.whl")
                  and not f.get("yanked")]
        if not wheels:
            continue
        w = wheels[0]
        uploaded = dt.date.fromisoformat(w["upload_time"][:10])
        if uploaded > cut:
            continue
        key = (uploaded, w["upload_time"])
        if best is None or key > best[0]:
            best = (key, version, w)
    if best is None:
        raise ResolveError(f"{source.id}: no release on or before {cut}")
    _key, version, w = best
    return _resolved(source, version, dt.date.fromisoformat(w["upload_time"][:10]),
                     [{"name": w["filename"], "url": w["url"], "bytes": w["size"],
                       "provider_checksum": f"sha256:{w['digests']['sha256']}"}],
                     archive_dir=f"pypi/{package}-{version}")


RESOLVERS = {
    "wikimedia_run": resolve_wikimedia,
    "libreoffice_commit": resolve_libreoffice,
    "scowl_release": resolve_scowl,
    "pypi": resolve_pypi,
}


def resolve_source(source, cut: dt.date, http) -> dict:
    if source.resolve == "frozen":
        return _pin_result(source, cut, "frozen: the pinned version, re-hashed from "
                                   "the archive")
    if source.resolve == "pinned":
        return _pin_result(source, cut, "pinned: a new version is a decision, "
                                   "never automatic")
    if source.resolve == "manual":
        return _pin_result(source, cut, "a new edition may exist; a person decides "
                                   "(it would be withheld in any case)")
    if source.status != "active":
        # the registry refuses this; a source that is not active never moves
        return _pin_result(source, cut, f"{source.status}: the pinned version")
    result = RESOLVERS[source.resolve](source, cut, http)
    pin = source.pin_on(cut)
    result["unchanged"] = bool(pin and pin.version == result["version"])
    return result


def resolve_all(registry, cut: dt.date, http, log=print) -> dict:
    out = {"cut": cut.isoformat(), "sources": []}
    for source in registry:
        if source.status == "retired":
            continue
        item = resolve_source(source, cut, http)
        out["sources"].append(item)
        version = "(withheld)" if source.withheld else item["version"]
        log(f"[resolve] {source.id}: {version}"
            + (" (unchanged)" if item.get("unchanged") else ""))
    return out
