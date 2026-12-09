"""Step 2: download each resolved file into its own new folder, one
connection at a time, with a plain user agent, and verify the provider's
checksum (Wikimedia's sha1, a File Export's SHA256SUMS, a git blob id, an
md5 from SourceForge's feed, PyPI's sha256). A file whose bytes do not match
is deleted and the step stops; nothing unverified is kept.

A file a resolver reports unchanged is not fetched again: its pinned copy is
re-hashed in the archive instead. A file of a new version that an archive
root already holds at its archive path (archived by an earlier run, or by
hand) is held to the provider's checksum and size there and read from the
archive; a copy that differs stops the step, since an archived input is
never replaced. Its retrieval date is the day that copy was written.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import os
import time
import urllib.request
from pathlib import Path

from .layout import sha256_file

USER_AGENT = ("ceol-universe-checkpoint/1.0 "
              "(+https://github.com/ryanjosephkamp/ceol-universe)")


class FetchError(RuntimeError):
    pass


class Http:
    """One connection at a time, a plain user agent, a pause between
    requests, and a few retries on a dropped connection."""

    def __init__(self, pause: float = 1.0, retries: int = 3, timeout: int = 600):
        self.pause, self.retries, self.timeout = pause, retries, timeout
        self._last = 0.0

    def _open(self, url: str):
        wait = self.pause - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.monotonic()
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        return urllib.request.urlopen(req, timeout=self.timeout)

    def get_text(self, url: str) -> str:
        for attempt in range(self.retries):
            try:
                with self._open(url) as r:
                    return r.read().decode("utf-8")
            except OSError:
                if attempt == self.retries - 1:
                    raise
        raise AssertionError("unreachable")

    def download(self, url: str, dest: Path) -> None:
        tmp = dest.with_name(dest.name + ".part")
        for attempt in range(self.retries):
            try:
                with self._open(url) as r, open(tmp, "wb") as f:
                    for chunk in iter(lambda: r.read(1 << 20), b""):
                        f.write(chunk)
                os.replace(tmp, dest)
                return
            except OSError:
                tmp.unlink(missing_ok=True)
                if attempt == self.retries - 1:
                    raise


def checksum_of(path: Path, algorithm: str) -> str:
    """The file's digest by a provider's algorithm; `gitblob` is git's blob
    id, sha1 over `blob <size>\\0` and the bytes."""
    if algorithm == "gitblob":
        h = hashlib.sha1(f"blob {path.stat().st_size}\0".encode())
    else:
        h = hashlib.new(algorithm)
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def shown(source, name: str) -> str:
    """How a log or a message names a source's file: a withheld source's
    file names, URLs, and archive paths stay in the private overlay."""
    return f"{source.id} (a withheld file)" if source.withheld \
        else f"{source.id} {name}"


def verify(path: Path, provider_checksum: str | None,
           label: str | None = None) -> None:
    """The file's bytes against the provider's checksum. A file with no
    checksum to hold it to is refused."""
    label = label or path.name
    if not provider_checksum:
        raise FetchError(f"{label}: the provider states no checksum for "
                         "it; refused")
    algorithm, _, expected = provider_checksum.partition(":")
    got = checksum_of(path, algorithm)
    if got != expected:
        raise FetchError(f"{label}: {algorithm} {got} != the provider's "
                         f"{expected}; refused")


def plain_name(name: str, label: str) -> str:
    """A provider's file name as one plain name: never a path, so a
    download stays in its own folder."""
    if not name or name in (".", "..") or "/" in name or "\\" in name \
            or "\0" in name:
        raise FetchError(f"{label}: the provider gives a file name that is not "
                         "a plain name; refused")
    return name


def fetch_one(http, item: dict, folder: Path, label: str | None = None) -> dict:
    label = label or item.get("name") or "a file"
    plain_name(item.get("name", ""), label)
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / item["name"]
    if not item.get("provider_checksum"):
        raise FetchError(f"{label}: the provider states no checksum "
                         "for it; refused")
    if dest.exists():
        dest.unlink()
    try:
        http.download(item["url"], dest)
    except Exception as e:                # urllib's errors can quote the URL
        raise FetchError(f"{label}: the download failed "
                         f"({type(e).__name__})") from None
    try:
        verify(dest, item.get("provider_checksum"), label)
        if "bytes" in item and dest.stat().st_size != item["bytes"]:
            raise FetchError(f"{label}: {dest.stat().st_size} bytes, not "
                             f"the {item['bytes']} the provider states")
    except FetchError:
        dest.unlink(missing_ok=True)
        raise
    return {"bytes": dest.stat().st_size, "sha256": sha256_file(dest)}


def fetch_all(resolved: dict, raw_dir: Path, http, registry, roots,
              log=print) -> dict:
    """Every changed source's files into raw/<source>/<version>/; an
    unchanged source's pinned files re-hashed in a mounted root."""
    today = dt.date.today().isoformat()
    cut = dt.date.fromisoformat(resolved["cut"])
    out = {"files": []}
    for item in resolved["sources"]:
        source = registry[item["source"]]
        if item.get("unchanged"):
            pin = source.pin_on(cut)
            # the same version: the provider's checksums now must still be
            # the archived copy's (a file republished under one name stops)
            stated = {f["name"]: f.get("provider_checksum")
                      for f in item.get("files", [])}
            pinned_names = {f.name for f in pin.files} if pin else set()
            extra = sorted(set(stated) - pinned_names)
            if extra:
                raise FetchError(f"{shown(source, extra[0])}: the provider lists "
                                 "a file the pin of this version lacks; a "
                                 "person decides")
            for f in pin.files if pin else ():
                if not f.archive_path:
                    continue
                path = next((r.path / f.archive_path for r in roots
                             if r.mounted and (r.path / f.archive_path).exists()),
                            None)
                if path is None:
                    raise FetchError(f"{shown(source, f.name)}: in no mounted "
                                     "archive root")
                if sha256_file(path) != f.sha256:
                    raise FetchError(f"{shown(source, f.name)}: the archived copy no "
                                     "longer has its pinned sha256")
                if stated.get(f.name):
                    try:
                        verify(path, stated[f.name], shown(source, f.name))
                    except FetchError:
                        raise FetchError(
                            f"{shown(source, f.name)}: the provider now states "
                            "another checksum for this version; an archived "
                            "input is never replaced, so a person decides") \
                            from None
                out["files"].append({
                    "source": source.id, "version": pin.version,
                    "retrieved": pin.retrieved.isoformat(), "name": f.name,
                    "role": f.role, "sha256": f.sha256, "bytes": f.bytes,
                    "archive_path": f.archive_path, "archived_already": True,
                    "url": source.url})
            continue
        folder = Path(raw_dir) / source.id / item["version"]
        for f in item["files"]:
            label = shown(source, f.get("name", ""))
            archive_path = (f"{item['archive_dir']}/"
                            f"{plain_name(f.get('name', ''), label)}")
            held = held_copy(roots, archive_path)
            if held is not None:
                # this version's file is archived already (by an earlier
                # run, or by hand): its bytes are held to the provider's
                # checksum and read from the archive, not downloaded again
                got = verify_held(held, f, label)
                out["files"].append({
                    "source": source.id, "version": item["version"],
                    "retrieved": copied_on(held).isoformat(),
                    "name": f["name"], "role": f.get("role"), "url": f["url"],
                    "provider_checksum": f.get("provider_checksum"),
                    "archive_path": archive_path, "archived_already": True,
                    **got})
                log(f"[fetch] {label}: archived already, {got['bytes']:,} "
                    "bytes, checksum verified")
                continue
            got = fetch_one(http, f, folder, label)
            rel = os.path.relpath(folder / f["name"], Path(raw_dir).parent)
            out["files"].append({
                "source": source.id, "version": item["version"],
                "retrieved": today, "name": f["name"], "role": f.get("role"),
                "url": f["url"], "provider_checksum": f.get("provider_checksum"),
                "path": rel, "archive_path": archive_path, **got})
            log(f"[fetch] {label}: {got['bytes']:,} bytes, checksum verified")
    return out


def held_copy(roots, archive_path: str) -> Path | None:
    """The copy of an archive path in the first mounted root that holds
    one, or None."""
    for root in roots:
        if root.mounted and (root.path / archive_path).exists():
            return root.path / archive_path
    return None


def verify_held(path: Path, item: dict, label: str) -> dict:
    """An archived copy of a resolved file, held to the provider's checksum
    and size. One that differs is never replaced or downloaded over: a
    person decides."""
    if not item.get("provider_checksum"):
        raise FetchError(f"{label}: the provider states no checksum for it; "
                         "refused")
    try:
        verify(path, item["provider_checksum"], label)
    except FetchError:
        raise FetchError(f"{label}: the archived copy at this version's "
                         "archive path does not match the provider's "
                         "checksum; an archived input is never replaced, so "
                         "a person decides") from None
    size = path.stat().st_size
    if "bytes" in item and size != item["bytes"]:
        raise FetchError(f"{label}: the archived copy has {size:,} bytes, not "
                         f"the {item['bytes']:,} the provider states; a "
                         "person decides")
    return {"bytes": size, "sha256": sha256_file(path)}


def copied_on(path: Path) -> dt.date:
    """The day an archived copy was written: the day it was retrieved, for a
    file archived when it was downloaded."""
    st = path.stat()
    return dt.date.fromtimestamp(getattr(st, "st_birthtime", st.st_mtime))


def archive_registry(registry, roots, pending_dir: Path, http,
                     log=print) -> dict:
    """Archive each pinned file the registry gives an archive path and a URL
    for, where the required root does not hold it yet: download it, verify
    the provider's checksum and the pin's sha256, and archive it into every
    root (a root that is not mounted gets it in its pending-copy list).
    Files the required root already holds are only re-hashed there."""
    from . import archive as archive_mod
    import tempfile
    source_root = next(r for r in roots if r.required)
    if not source_root.mounted:
        raise FetchError(f"the required root `{source_root.name}` is not there")
    entries, rehashed = [], []
    with tempfile.TemporaryDirectory() as tmp:
        for source in registry:
            for n, pin in enumerate(source.pins):
                for f in pin.files:
                    if not f.archive_path:
                        continue
                    held = source_root.path / f.archive_path
                    if held.exists():
                        if sha256_file(held) != f.sha256:
                            raise FetchError(f"{shown(source, f.name)}: the "
                                             "archived copy no longer has its "
                                             "pinned sha256")
                        rehashed.append(f.archive_path)
                        continue
                    if f.url:
                        # each pin's files apart: 2 pins can share a name
                        folder = Path(tmp) / source.id / str(n)
                        fetch_one(http, {"name": f.name, "url": f.url,
                                         "bytes": f.bytes,
                                         "provider_checksum": f.provider_checksum},
                                  folder, shown(source, f.name))
                        src = folder / f.name
                        log(f"[archive-registry] fetched {shown(source, f.name)}")
                    else:
                        raise FetchError(f"{shown(source, f.name)}: in no "
                                         "mounted root, and no URL")
                    entries.append(archive_mod.Entry(
                        rel=f.archive_path, sha256=f.sha256, bytes=f.bytes,
                        src=src))
        log(f"[archive-registry] {len(rehashed)} archived file(s) re-hashed "
            f"in `{source_root.name}`; {len(entries)} to archive")
        report = archive_mod.add(roots, entries, pending_dir, log=log)
        report[source_root.name]["rehashed"] = len(rehashed)
        return report
