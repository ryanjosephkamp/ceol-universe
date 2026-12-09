"""The resolvers and the fetcher (checkpoint/resolve.py, checkpoint/fetch.py),
against saved copies of each provider's index page; nothing is downloaded."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path

import pytest

from checkpoint import fetch as F
from checkpoint import resolve as V
from checkpoint.registry import Source

INDEX = Path(__file__).parent / "fixtures" / "checkpoint" / "index"


class SavedPages:
    """`get_text` from saved pages by URL; `download` writes given bytes."""

    def __init__(self, pages: dict[str, str], files: dict[str, bytes] | None = None):
        self.pages, self.files, self.asked = pages, files or {}, []

    def get_text(self, url: str) -> str:
        self.asked.append(url)
        if url not in self.pages:
            raise OSError(f"no saved page for {url}")
        return self.pages[url]

    def download(self, url: str, dest: Path) -> None:
        dest.write_bytes(self.files[url])


def _saved(name: str) -> str:
    return (INDEX / name).read_text(encoding="utf-8")


def _source(sid: str, resolve: str, **extra) -> Source:
    return Source(id=sid, name=sid, kind="panel", family=sid, status="active",
                  cadence="monthly", resolve=resolve, license="x", extra=extra)


WM = "https://dumps.wikimedia.org/enwiktionary"
FE = "https://dumps.wikimedia.org/other/mediawiki_content_current/enwiktionary"


def _wikimedia_pages(**over) -> dict[str, str]:
    pages = {f"{WM}/": _saved("wikimedia-enwiktionary-index.html"),
             f"{WM}/20260801/dumpstatus.json":
                 _saved("wikimedia-enwiktionary-20260801-dumpstatus.json"),
             f"{WM}/20261201/dumpstatus.json":
                 _saved("wikimedia-enwiktionary-20261201-dumpstatus.json"),
             f"{FE}/": _saved("file-export-enwiktionary-index.html"),
             f"{FE}/2026-11-01/xml/bzip2/":
                 _saved("file-export-enwiktionary-2026-11-01-bzip2.html"),
             f"{FE}/2026-11-01/xml/bzip2/SHA256SUMS":
                 _saved("file-export-enwiktionary-2026-11-01-SHA256SUMS")}
    pages.update(over)
    return pages


def test_wikimedia_picks_the_newest_finished_run_on_or_before_the_cut():
    http = SavedPages(_wikimedia_pages())
    src = _source("wiktionary_english", "wikimedia_run",
                  dump_file="pages-articles.xml.bz2")
    got = V.resolve_wikimedia(src, dt.date(2026, 12, 6), http)
    assert got["version"] == "20261201"
    (f,) = got["files"]
    assert f["name"] == "enwiktionary-20261201-pages-articles.xml.bz2"
    assert f["provider_checksum"].startswith("sha1:")
    assert got["archive_dir"] == "wiktionary/enwiktionary-20261201"


def test_wikimedia_skips_a_run_whose_dump_is_not_done():
    status = json.loads(_saved("wikimedia-enwiktionary-20261201-dumpstatus.json"))
    status["jobs"]["pagetitlesdump"]["status"] = "in-progress"
    pages = _wikimedia_pages(**{f"{WM}/20261201/dumpstatus.json": json.dumps(status),
                                f"{WM}/20261101/dumpstatus.json":
                                    _saved("wikimedia-enwiktionary-20260801-"
                                           "dumpstatus.json").replace(
                                        "20260801", "20261101")})
    src = _source("wiktionary_titles", "wikimedia_run",
                  dump_file="all-titles-in-ns0.gz")
    got = V.resolve_wikimedia(src, dt.date(2026, 12, 6), SavedPages(pages))
    assert got["version"] == "20261101"


def test_a_waiting_pages_articles_dump_falls_back_to_the_older_run():
    # the newest run's dump has not started, so it lists no file yet: the
    # older finished run is the latest version, not a File Export
    status = json.loads(_saved("wikimedia-enwiktionary-20261201-dumpstatus.json"))
    status["jobs"]["articlesdumprecombine"]["status"] = "waiting"
    status["jobs"]["articlesdumprecombine"]["files"] = {}
    pages = _wikimedia_pages(**{f"{WM}/20261201/dumpstatus.json": json.dumps(status),
                                f"{WM}/20261101/dumpstatus.json":
                                    _saved("wikimedia-enwiktionary-20260801-"
                                           "dumpstatus.json").replace(
                                        "20260801", "20261101")})
    src = _source("wiktionary_english", "wikimedia_run",
                  dump_file="pages-articles.xml.bz2")
    got = V.resolve_wikimedia(src, dt.date(2026, 12, 6), SavedPages(pages))
    assert got["version"] == "20261101"
    assert got["input_kind"] == "pages_articles"


def test_a_run_in_progress_that_lists_no_pages_articles_entry_yet_is_passed_over():
    status = json.loads(_saved("wikimedia-enwiktionary-20261201-dumpstatus.json"))
    del status["jobs"]["articlesdumprecombine"]
    status["jobs"]["pagetitlesdump"]["status"] = "waiting"
    pages = _wikimedia_pages(**{f"{WM}/20261201/dumpstatus.json": json.dumps(status),
                                f"{WM}/20261101/dumpstatus.json":
                                    _saved("wikimedia-enwiktionary-20260801-"
                                           "dumpstatus.json").replace(
                                        "20260801", "20261101")})
    src = _source("wiktionary_english", "wikimedia_run",
                  dump_file="pages-articles.xml.bz2")
    got = V.resolve_wikimedia(src, dt.date(2026, 12, 6), SavedPages(pages))
    assert got["version"] == "20261101"


def test_wikimedia_does_not_look_past_the_cut():
    src = _source("wiktionary_english", "wikimedia_run",
                  dump_file="pages-articles.xml.bz2")
    got = V.resolve_wikimedia(src, dt.date(2026, 8, 31),
                              SavedPages(_wikimedia_pages()))
    assert got["version"] == "20260801"


def test_a_run_without_pages_articles_falls_back_to_the_file_export():
    pages = _ended_run_pages("20260801 20261101")
    src = _source("wiktionary_english", "wikimedia_run",
                  dump_file="pages-articles.xml.bz2")
    got = V.resolve_wikimedia(src, dt.date(2026, 11, 30), SavedPages(pages))
    assert got["version"] == "2026-11-01"
    assert got["input_kind"] == "file_export"
    roles = [f["role"] for f in got["files"]]
    assert roles == ["sha256sums", "part"]
    assert got["files"][1]["provider_checksum"] == (
        "sha256:b772b0695b84eabb0887d0b116ab3cfd8bd2080704ff80055b81f34e90e6addc")


def _ended_run_pages(cut_index: str, **over) -> dict[str, str]:
    """A November run that finished without pages-articles, with only
    `cut_index`'s runs listed."""
    status = json.loads(_saved("wikimedia-enwiktionary-20261201-dumpstatus.json"))
    del status["jobs"]["articlesdumprecombine"]
    runs = "".join(f'<a href="{r}/">{r}/</a>\n' for r in cut_index.split())
    return _wikimedia_pages(**{f"{WM}/": runs,
                               f"{WM}/20261101/dumpstatus.json": json.dumps(status),
                               f"{FE}/": _EXPORTS_AUG_NOV, **over})


#: an export index with November's export only
_NOVEMBER_ONLY = '<a href="2026-11-01/">2026-11-01/</a>\n'

#: an export index with the months the legacy runs above have
_EXPORTS_AUG_NOV = ('<a href="2026-08-01/">2026-08-01/</a>\n'
                    '<a href="2026-11-01/">2026-11-01/</a>\n')


def test_a_file_export_without_its_sha256sums_is_not_complete():
    listing = _saved("file-export-enwiktionary-2026-11-01-bzip2.html").replace(
        'href="SHA256SUMS"', 'href="README"')
    src = _source("wiktionary_english", "wikimedia_run",
                  dump_file="pages-articles.xml.bz2")
    # the older run's dump is the latest version on the cut date
    pages = _ended_run_pages("20260801 20261101",
                             **{f"{FE}/2026-11-01/xml/bzip2/": listing})
    got = V.resolve_wikimedia(src, dt.date(2026, 11, 30), SavedPages(pages))
    assert got["version"] == "20260801"
    # with no older run, the export's state is the reason given
    pages = _ended_run_pages("20261101", **{f"{FE}/2026-11-01/xml/bzip2/": listing,
                                           f"{FE}/": _NOVEMBER_ONLY})
    with pytest.raises(V.ResolveError, match="SHA256SUMS"):
        V.resolve_wikimedia(src, dt.date(2026, 11, 30), SavedPages(pages))


def test_libreoffice_reads_the_newest_commit_and_each_file_s_blob_id():
    commits = _saved("github-libreoffice-dictionaries-commits.json")
    sha = json.loads(commits)[0]["sha"]
    pages = {f"{V.GITHUB_API}/commits?sha=master&until=2026-08-01T23:59:59Z"
             "&per_page=1": commits}
    for ext in (".dic", ".aff"):
        pages[f"{V.GITHUB_API}/contents/en/en_US{ext}?ref={sha}"] = json.dumps(
            {"size": 10, "sha": "1" * 40})
    got = V.resolve_libreoffice(_source("hunspell_en_US", "libreoffice_commit",
                                        locale="en_US"),
                                dt.date(2026, 8, 1), SavedPages(pages))
    assert got["version"] == sha == "f2ff99058268502bdcf4cad25c1ca2935ad8aa7d"
    assert got["release_date"] == "2026-07-27"
    assert [f["name"] for f in got["files"]] == ["en_US.dic", "en_US.aff"]
    assert all(f["provider_checksum"] == "gitblob:" + "1" * 40 for f in got["files"])
    assert got["files"][0]["url"].endswith(f"/{sha}/en/en_US.dic")


def test_scowl_reads_the_feed_and_its_md5():
    feed = _saved("sourceforge-wordlist-scowl.rss")
    got = V.resolve_scowl(_source("scowl", "scowl_release"), dt.date(2026, 12, 6),
                          SavedPages({V.SCOWL_FEED: feed}))
    assert got["version"] == "2020.12.07"
    (f,) = got["files"]
    assert f["name"] == "scowl-2020.12.07.tar.gz"
    assert f["provider_checksum"] == "md5:dda7a18d86bc1d65856abf4656389429"


def test_pypi_picks_the_newest_wheel_uploaded_on_or_before_the_cut():
    data = _saved("pypi-wordfreq.json")
    http = SavedPages({f"{V.PYPI}/wordfreq/json": data})
    src = _source("wordfreq", "pypi", package="wordfreq")
    got = V.resolve_pypi(src, dt.date(2026, 12, 6), http)
    assert got["version"] == "3.1.1"
    assert got["files"][0]["provider_checksum"] == (
        "sha256:4b1c6ecffc6198be3396d5cf871c4423ca71c907c231348d352dd54d62b97473")
    older = V.resolve_pypi(src, dt.date(2023, 1, 1), http)
    assert older["version"] == "3.0.3"


def test_frozen_pinned_and_manual_sources_are_not_fetched():
    for rule in ("frozen", "pinned", "manual"):
        got = V.resolve_source(_source("example", rule), dt.date(2026, 12, 6),
                               SavedPages({}))
        assert got["unchanged"] is True and got["files"] == []


def test_a_backdated_cut_reads_the_pin_in_effect_on_its_date():
    from checkpoint.registry import Pin
    source = _source("example", "frozen")
    source.pins = [Pin(version="1", retrieved=dt.date(2026, 8, 1),
                       release_date=dt.date(2026, 8, 1)),
                   Pin(version="2", retrieved=dt.date(2026, 12, 9),
                       release_date=dt.date(2026, 12, 1),
                       checkpoint=dt.date(2026, 12, 5))]
    got = V.resolve_source(source, dt.date(2026, 11, 14), SavedPages({}))
    assert (got["version"], got["release_date"]) == ("1", "2026-08-01")
    got = V.resolve_source(source, dt.date(2026, 12, 5), SavedPages({}))
    assert (got["version"], got["release_date"]) == ("2", "2026-12-01")


# ---------------------------------------------------------------------------
# The fetcher
# ---------------------------------------------------------------------------

def test_a_fetch_whose_bytes_match_the_provider_s_checksum_is_kept(tmp_path):
    body = b"alpha\nbravo\n"
    item = {"name": "list.txt", "url": "https://example.invalid/list.txt",
            "bytes": len(body),
            "provider_checksum": "sha256:" + hashlib.sha256(body).hexdigest()}
    got = F.fetch_one(SavedPages({}, {item["url"]: body}), item, tmp_path)
    assert got == {"bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()}


@pytest.mark.parametrize("checksum", ["sha256:" + "0" * 64, "md5:" + "0" * 32,
                                      "sha1:" + "0" * 40, "gitblob:" + "0" * 40])
def test_a_fetch_with_a_wrong_checksum_is_refused_and_deleted(tmp_path, checksum):
    body = b"alpha\n"
    item = {"name": "list.txt", "url": "https://example.invalid/list.txt",
            "provider_checksum": checksum}
    with pytest.raises(F.FetchError, match="refused"):
        F.fetch_one(SavedPages({}, {item["url"]: body}), item, tmp_path)
    assert not (tmp_path / "list.txt").exists()


def test_a_fetch_of_the_wrong_size_is_refused(tmp_path):
    body = b"alpha\n"
    item = {"name": "list.txt", "url": "https://example.invalid/list.txt",
            "bytes": 99,
            "provider_checksum": "sha256:" + hashlib.sha256(body).hexdigest()}
    with pytest.raises(F.FetchError, match="bytes"):
        F.fetch_one(SavedPages({}, {item["url"]: body}), item, tmp_path)
    assert not (tmp_path / "list.txt").exists()


def test_the_git_blob_id_is_git_s(tmp_path):
    path = tmp_path / "f"
    path.write_bytes(b"hello\n")
    # `git hash-object` of "hello\n"
    assert F.checksum_of(path, "gitblob") == "ce013625030ba8dba906f756967f9e9ca394464a"


def test_a_fetch_with_no_provider_checksum_is_refused(tmp_path):
    item = {"name": "list.txt", "url": "https://example.invalid/list.txt"}
    with pytest.raises(F.FetchError, match="no checksum"):
        F.fetch_one(SavedPages({}, {item["url"]: b"alpha\n"}), item, tmp_path)
    assert not (tmp_path / "list.txt").exists()


def test_a_run_finished_after_the_cut_is_not_the_cut_s_version():
    late = json.loads(_saved("wikimedia-enwiktionary-20261201-dumpstatus.json"))
    for entry in late["jobs"].values():
        entry["updated"] = "2026-12-09 10:00:00"
    pages = _wikimedia_pages(**{
        f"{WM}/20261201/dumpstatus.json": json.dumps(late),
        f"{WM}/20261101/dumpstatus.json": _saved(
            "wikimedia-enwiktionary-20260801-dumpstatus.json").replace(
                "20260801", "20261101").replace("2026-08-04", "2026-11-04")})
    src = _source("wiktionary_english", "wikimedia_run",
                  dump_file="pages-articles.xml.bz2")
    got = V.resolve_wikimedia(src, dt.date(2026, 12, 6), SavedPages(pages))
    assert got["version"] == "20261101"


def test_a_file_export_completed_after_the_cut_is_refused():
    src = _source("wiktionary_english", "wikimedia_run",
                  dump_file="pages-articles.xml.bz2")
    pages = _ended_run_pages("20260801 20261101")
    got = V.resolve_wikimedia(src, dt.date(2026, 11, 5), SavedPages(pages))
    assert got["version"] == "20260801"
    with pytest.raises(V.ResolveError, match="after the cut"):
        V.resolve_wikimedia(src, dt.date(2026, 11, 5), SavedPages(
            _ended_run_pages("20261101", **{f"{FE}/": _NOVEMBER_ONLY})))


def test_the_file_export_s_sha256sums_is_held_to_the_copy_that_named_the_parts():
    pages = _ended_run_pages("20260801 20261101")
    src = _source("wiktionary_english", "wikimedia_run",
                  dump_file="pages-articles.xml.bz2")
    got = V.resolve_wikimedia(src, dt.date(2026, 11, 30), SavedPages(pages))
    sums = _saved("file-export-enwiktionary-2026-11-01-SHA256SUMS").encode()
    assert got["files"][0]["provider_checksum"] == \
        "sha256:" + hashlib.sha256(sums).hexdigest()


def test_a_scowl_release_without_an_md5_is_refused():
    feed = _saved("sourceforge-wordlist-scowl.rss")
    feed = __import__("re").sub(r'<media:hash algo="md5">[0-9a-f]{32}</media:hash>',
                                "", feed)
    with pytest.raises(V.ResolveError, match="md5"):
        V.resolve_scowl(_source("scowl", "scowl_release"), dt.date(2026, 12, 6),
                        SavedPages({V.SCOWL_FEED: feed}))


def test_a_download_error_never_quotes_its_url():
    class Broken:
        def download(self, url, dest):
            raise ValueError(f"URL can't contain control characters. {url!r}")
    item = {"name": "list.txt", "url": "https://example.invalid/private path/list.txt",
            "provider_checksum": "sha256:" + "0" * 64}
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        with pytest.raises(F.FetchError) as err:
            F.fetch_one(Broken(), item, Path(tmp), label="held (a withheld file)")
    assert "private path" not in str(err.value) and "example.invalid" not in str(err.value)


def test_an_export_folder_not_published_yet_sends_the_resolver_to_the_older_dump():
    import io
    import urllib.error

    class NotYet(SavedPages):
        def get_text(self, url):
            if url == f"{FE}/2026-11-01/xml/bzip2/":
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO())
            return super().get_text(url)
    src = _source("wiktionary_english", "wikimedia_run",
                  dump_file="pages-articles.xml.bz2")
    got = V.resolve_wikimedia(src, dt.date(2026, 11, 30),
                              NotYet(_ended_run_pages("20260801 20261101")))
    assert got["version"] == "20260801"


def test_a_skipped_pages_articles_dump_goes_to_that_month_s_file_export():
    # the November run finished but skipped the dump: that month's export,
    # complete by the cut, is newer than any older run's dump
    status = json.loads(_saved("wikimedia-enwiktionary-20261201-dumpstatus.json"))
    status["jobs"]["articlesdumprecombine"]["status"] = "skipped"
    status["jobs"]["articlesdumprecombine"]["files"] = {}
    pages = _ended_run_pages("20260801 20261101", **{
        f"{WM}/20261101/dumpstatus.json": json.dumps(status)})
    src = _source("wiktionary_english", "wikimedia_run",
                  dump_file="pages-articles.xml.bz2")
    got = V.resolve_wikimedia(src, dt.date(2026, 11, 30), SavedPages(pages))
    assert got["version"] == "2026-11-01"
    assert got["input_kind"] == "file_export"


@pytest.mark.parametrize("name", ["/elsewhere/kept.txt", "../kept.txt", "..",
                                  "a/b.txt", ""])
def test_a_provider_file_name_that_is_not_a_plain_name_is_refused(tmp_path, name):
    kept = tmp_path / "kept.txt"
    kept.write_bytes(b"archived\n")
    if name.startswith("/"):
        name = str(kept)
    item = {"name": name, "url": "https://example.invalid/x",
            "provider_checksum": "sha256:" + "0" * 64}
    with pytest.raises(F.FetchError, match="plain name"):
        F.fetch_one(SavedPages({}, {item["url"]: b"other\n"}), item,
                    tmp_path / "raw")
    assert kept.read_bytes() == b"archived\n"


def _unchanged(tmp_path: Path, stated: str):
    """An active source whose resolved version is its pin's, with its
    archived copy in a root, and the provider's checksum now `stated`."""
    from checkpoint.archive import MANIFEST, Root
    from checkpoint.registry import Pin, PinFile
    body = b"alpha\n"
    root = Root("mac", tmp_path / "mac", required=True)
    (root.path / "lists").mkdir(parents=True)
    (root.path / "lists" / "list.txt").write_bytes(body)
    (root.path / MANIFEST).touch()        # a root as it is set up
    src = _source("panel", "scowl_release")
    src.pins = [Pin(version="1", retrieved=dt.date(2026, 8, 1), files=(
        PinFile(name="list.txt", sha256=hashlib.sha256(body).hexdigest(),
                bytes=len(body), archive_path="lists/list.txt"),))]
    resolved = {"cut": "2026-12-06",
                "sources": [{"source": "panel", "version": "1",
                             "unchanged": True, "files": [{
                                 "name": "list.txt",
                                 "url": "https://example.invalid/list.txt",
                                 "provider_checksum": stated}]}]}
    return resolved, {"panel": src}, [root]


def test_a_version_republished_with_another_checksum_stops(tmp_path):
    body = b"alpha\n"
    resolved, registry, roots = _unchanged(
        tmp_path, "md5:" + hashlib.md5(body).hexdigest())
    got = F.fetch_all(resolved, tmp_path / "raw", SavedPages({}), registry,
                      roots, log=lambda *_: None)
    assert got["files"][0]["archived_already"] is True
    resolved, registry, roots = _unchanged(tmp_path / "b", "md5:" + "0" * 32)
    with pytest.raises(F.FetchError, match="another checksum"):
        F.fetch_all(resolved, tmp_path / "b" / "raw", SavedPages({}), registry,
                    roots, log=lambda *_: None)


def _new_version_held(tmp_path: Path, held: bytes, stated: bytes):
    """A source at a new version whose file a root already holds at the
    version's archive path, with the provider's checksum of `stated`."""
    from checkpoint.archive import MANIFEST, Root
    root = Root("mac", tmp_path / "mac", required=True)
    (root.path / "dump" / "20261201").mkdir(parents=True)
    (root.path / "dump" / "20261201" / "d.xml.bz2").write_bytes(held)
    (root.path / MANIFEST).touch()
    src = _source("panel", "wikimedia_run")
    resolved = {"cut": "2026-12-06",
                "sources": [{"source": "panel", "version": "20261201",
                             "unchanged": False, "archive_dir": "dump/20261201",
                             "files": [{
                                 "name": "d.xml.bz2", "bytes": len(stated),
                                 "url": "https://example.invalid/d.xml.bz2",
                                 "provider_checksum": "sha1:" +
                                 hashlib.sha1(stated).hexdigest()}]}]}
    return resolved, {"panel": src}, [root]


def test_a_new_version_a_root_already_holds_is_read_from_the_archive(tmp_path):
    body = b"<mediawiki/>\n"
    resolved, registry, roots = _new_version_held(tmp_path, body, body)
    http = SavedPages({})                 # any download would fail
    got = F.fetch_all(resolved, tmp_path / "raw", http, registry, roots,
                      log=lambda *_: None)
    item = got["files"][0]
    assert item["archived_already"] is True and "path" not in item
    assert item["sha256"] == hashlib.sha256(body).hexdigest()
    assert item["archive_path"] == "dump/20261201/d.xml.bz2"
    assert not (tmp_path / "raw").exists()


def test_a_held_copy_that_is_not_the_provider_s_file_stops(tmp_path):
    resolved, registry, roots = _new_version_held(tmp_path, b"old\n", b"new\n")
    with pytest.raises(F.FetchError, match="never replaced"):
        F.fetch_all(resolved, tmp_path / "raw", SavedPages({}), registry, roots,
                    log=lambda *_: None)
    assert (roots[0].path / "dump" / "20261201" / "d.xml.bz2").read_bytes() \
        == b"old\n"



def test_a_file_export_newer_than_the_last_run_is_read_when_the_runs_ended():
    # the runs stop in August; November's export is complete by the cut
    pages = _ended_run_pages("20260801")
    src = _source("wiktionary_english", "wikimedia_run",
                  dump_file="pages-articles.xml.bz2")
    got = V.resolve_wikimedia(src, dt.date(2026, 11, 30), SavedPages(pages))
    assert got["version"] == "2026-11-01"
    assert got["input_kind"] == "file_export"
    # an export of the last run's own month is not newer: the run is read
    got = V.resolve_wikimedia(src, dt.date(2026, 10, 31), SavedPages(pages))
    assert got["version"] == "20260801"


@pytest.mark.parametrize("missing, version", [
    (f"{WM}/", "2026-11-01"),             # no legacy index: the export
    (f"{FE}/", "20260801"),               # no export index: the run
])
def test_an_index_that_is_not_there_leaves_the_other_kind(missing, version):
    import io
    import urllib.error

    class Gone(SavedPages):
        def get_text(self, url):
            if url == missing:
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO())
            return super().get_text(url)
    src = _source("wiktionary_english", "wikimedia_run",
                  dump_file="pages-articles.xml.bz2")
    got = V.resolve_wikimedia(src, dt.date(2026, 11, 30),
                              Gone(_ended_run_pages("20260801 20261101")))
    assert got["version"] == version
