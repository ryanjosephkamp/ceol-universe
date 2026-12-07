"""The archive: every pinned download, kept in every archive root.

The roots are listed in the private `archive.toml` (each a name, a path, and
whether it is required). Every root holds the same tree and a
`MANIFEST.sha256` in `shasum -a 256` form (`<sha256>  ./<path>`).

- **Adding a file** copies it into every mounted root, re-hashes the copy,
  and appends its manifest line. A file already there with the same sha256
  is left as it is; one with a different sha256 stops the step, because an
  archived input is never replaced.
- **A root that is not mounted** stops the step if it is required. Otherwise
  the step warns, carries on with the other roots, and appends what that root
  lacks to its pending-copy list, `pending/<root>.tsv` in the private
  registry folder.
- **Syncing** (`make archive-sync`) copies each pending file from the first
  required root into the root that lacks it, once that root is mounted,
  re-hashes the copy against the source root's manifest, and clears the
  entry.

Nothing here deletes an archived file. The only files it removes are its own
partial copies.

Messages name a file by its sha256, never by its archive path: a withheld
source's archive paths stay in the private overlay.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .layout import sha256_file

MANIFEST = "MANIFEST.sha256"


class ArchiveError(RuntimeError):
    pass


def _mount_point(path: Path) -> Path:
    path = Path(path).resolve()
    while not os.path.ismount(path) and path != path.parent:
        path = path.parent
    return path


@dataclass(frozen=True)
class Root:
    name: str
    path: Path
    required: bool

    @property
    def mounted(self) -> bool:
        """The root is there: its folder holds its manifest, or it is on a
        mounted volume of its own. A folder left on the system disk where an
        ejected drive was mounted is not."""
        if (self.path / MANIFEST).is_file():
            return True
        return self.path.is_dir() and _mount_point(self.path) != Path("/")


@dataclass(frozen=True)
class Entry:
    """One file to archive: its path inside every root, its sha256 and size,
    and a local copy to read it from."""
    rel: str
    sha256: str
    bytes: int
    src: Path | None = None


def load_config(private_dir: Path) -> tuple[list[Root], Path | None]:
    """The roots, and the checkpoints folder where `archive.toml` names one."""
    path = Path(private_dir) / "archive.toml"
    if not path.exists():
        raise ArchiveError(f"{path} is absent: the archive roots are set there")
    with open(path, "rb") as f:
        data = tomllib.load(f)
    roots = [Root(name=r["name"], path=Path(r["path"]).expanduser().absolute(),
                  required=bool(r.get("required", False)))
             for r in data.get("root", [])]
    if not roots or not any(r.required for r in roots):
        raise ArchiveError(f"{path}: at least one required root is needed")
    names = [r.name for r in roots]
    if len(set(names)) != len(names):
        raise ArchiveError(f"{path}: a root name is listed twice")
    checkpoints = data.get("checkpoints")
    return roots, (Path(checkpoints).expanduser().absolute()
                   if checkpoints else None)


def shown(digest: str) -> str:
    """How a message names an archived file: by its sha256, not its path."""
    return f"the file with sha256 {digest[:12]}…"


def _check_rel(rel: str) -> None:
    p = Path(rel)
    if p.is_absolute() or ".." in p.parts or not p.parts:
        raise ArchiveError("an archive path must be relative to the root, "
                           "with no `..`")


def read_manifest(root: Path) -> dict[str, str]:
    """`./path` -> sha256, from a root's manifest; empty where it has none."""
    path = root / MANIFEST
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        digest, sep, rel = line.partition("  ")
        if not sep or len(digest) != 64:
            raise ArchiveError(f"{path}:{n}: not a shasum line")
        rel = rel if rel.startswith("./") else "./" + rel
        if rel in out and out[rel] != digest:
            raise ArchiveError(f"{path}:{n}: a path is listed twice with two "
                               "sha256s")
        out[rel] = digest
    return out


def _append_manifest(root: Path, rel: str, digest: str) -> None:
    key = "./" + rel
    known = read_manifest(root)
    if key in known:
        if known[key] != digest:
            raise ArchiveError(f"{root / MANIFEST}: {shown(digest)} is already "
                               "listed there with another sha256")
        return
    path = root / MANIFEST
    needs_newline = path.exists() and path.stat().st_size > 0 \
        and not path.read_bytes().endswith(b"\n")
    with open(path, "a", encoding="utf-8") as f:
        if needs_newline:
            f.write("\n")
        f.write(f"{digest}  {key}\n")


def _copy(src: Path, dest: Path) -> None:
    """Copy src to dest: an APFS clone where both are on one macOS volume,
    else a plain copy."""
    if sys.platform == "darwin" and \
            os.stat(src).st_dev == os.stat(dest.parent).st_dev:
        done = subprocess.run(["cp", "-c", str(src), str(dest)],
                              capture_output=True)
        if done.returncode == 0:
            return
        dest.unlink(missing_ok=True)
    shutil.copyfile(src, dest)


#: link() errors that mean the volume has no hard links (exFAT, some
#: network shares), as opposed to a name that is already taken
NO_LINKS = {errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EXDEV,
            errno.EMLINK, errno.ENOSYS}


def _promote(tmp: Path, dest: Path, digest: str) -> None:
    """Move a verified copy into place without ever replacing a file at the
    destination. A hard link fails where the name exists. On a volume
    without hard links the bytes go into a file created exclusively (it too
    fails where the name exists) and are hashed again there."""
    try:
        os.link(tmp, dest)
    except FileExistsError:
        tmp.unlink()
        raise ArchiveError(f"{shown(digest)} appeared at its archive path "
                           "while it was being copied; an archived input is "
                           "never replaced") from None
    except OSError as e:
        if e.errno not in NO_LINKS:
            tmp.unlink()
            raise
        try:
            fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        except FileExistsError:
            tmp.unlink()
            raise ArchiveError(f"{shown(digest)} appeared at its archive path "
                               "while it was being copied; an archived input "
                               "is never replaced") from None
        try:
            with os.fdopen(fd, "wb") as out, open(tmp, "rb") as f:
                shutil.copyfileobj(f, out, 1 << 20)
                out.flush()
                os.fsync(out.fileno())
        except BaseException:
            # this process created the file exclusively: it is its own
            # partial copy, never an archived input
            dest.unlink(missing_ok=True)
            tmp.unlink(missing_ok=True)
            raise
        tmp.unlink()
        if sha256_file(dest) != digest:
            raise ArchiveError(f"{shown(digest)}: the copy written in place "
                               "does not hash to it; it is left for a person "
                               "to look at")
        return
    tmp.unlink()


def put(root: Root, entry: Entry, src: Path) -> str:
    """Put one file into one mounted root. Returns `present` or `copied`.
    A file already there is only re-hashed; nothing archived is replaced."""
    _check_rel(entry.rel)
    dest = root.path / entry.rel
    listed = read_manifest(root.path).get("./" + entry.rel)
    if listed is not None and listed != entry.sha256:
        raise ArchiveError(f"{root.name}: the path of {shown(entry.sha256)} is "
                           f"listed with sha256 {listed[:12]}…; an archived "
                           "input is never replaced")
    if dest.exists():
        got = sha256_file(dest)
        if got != entry.sha256:
            raise ArchiveError(f"{root.name}: the path of {shown(entry.sha256)} "
                               f"holds sha256 {got[:12]}…; an archived input "
                               "is never replaced")
        _append_manifest(root.path, entry.rel, entry.sha256)
        return "present"
    dest.parent.mkdir(parents=True, exist_ok=True)
    # a temporary name of this writer's own, so 2 writers never share one
    fd, name = tempfile.mkstemp(prefix="." + dest.name + ".", suffix=".part",
                                dir=dest.parent)
    os.close(fd)
    tmp = Path(name)
    try:
        tmp.unlink()
        _copy(src, tmp)
        got = sha256_file(tmp)
        if got != entry.sha256 or tmp.stat().st_size != entry.bytes:
            raise ArchiveError(f"{root.name}: the copy of {shown(entry.sha256)} "
                               f"hashes to {got[:12]}…; refused")
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    _promote(tmp, dest, entry.sha256)
    _append_manifest(root.path, entry.rel, entry.sha256)
    return "copied"


@contextlib.contextmanager
def _one_writer(pending_dir: Path, root: Root):
    """Hold a root's writer lock for the duration: an advisory lock on a file
    in the private registry folder (on this machine's own disk, whatever
    the root's volume), released when the process ends however it ends."""
    path = Path(pending_dir).parent / "locks" / f"{root.name}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


# ---------------------------------------------------------------------------
# The pending-copy lists
# ---------------------------------------------------------------------------

def pending_path(pending_dir: Path, root: Root) -> Path:
    return Path(pending_dir) / f"{root.name}.tsv"


def read_pending(pending_dir: Path, root: Root) -> list[Entry]:
    path = pending_path(pending_dir, root)
    if not path.exists():
        return []
    entries = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        rel, digest, size = line.split("\t")
        entries.append(Entry(rel=rel, sha256=digest, bytes=int(size)))
    return entries


def write_pending(pending_dir: Path, root: Root, entries: list[Entry]) -> None:
    path = pending_path(pending_dir, root)
    if not entries:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(f"# Files the archive root `{root.name}` still lacks: path, "
                "sha256, bytes. `make archive-sync` copies them once it is "
                "mounted.\n")
        for e in sorted(entries, key=lambda e: e.rel):
            f.write(f"{e.rel}\t{e.sha256}\t{e.bytes}\n")
    os.replace(tmp, path)


def _add_pending(pending_dir: Path, root: Root, new: list[Entry]) -> list[Entry]:
    current = {e.rel: e for e in read_pending(pending_dir, root)}
    for e in new:
        if e.rel in current and current[e.rel].sha256 != e.sha256:
            raise ArchiveError(f"pending/{root.name}.tsv: the path of "
                               f"{shown(e.sha256)} is pending with another "
                               "sha256")
        current[e.rel] = Entry(rel=e.rel, sha256=e.sha256, bytes=e.bytes)
    entries = list(current.values())
    write_pending(pending_dir, root, entries)
    return entries


# ---------------------------------------------------------------------------
# The two operations
# ---------------------------------------------------------------------------

def add(roots: list[Root], entries: list[Entry], pending_dir: Path,
        log=print) -> dict:
    """Archive `entries` into every root. Returns, per root, what was copied
    or already present, or what was left pending."""
    for e in entries:
        _check_rel(e.rel)
        if e.src is None:
            raise ArchiveError(f"{shown(e.sha256)}: no local copy to archive "
                               "from")
        if sha256_file(e.src) != e.sha256:
            raise ArchiveError(f"the local copy of {shown(e.sha256)} does not "
                               "hash to it")
    report: dict[str, dict] = {}
    for root in roots:
        if not root.mounted:
            if root.required:
                raise ArchiveError(f"the required archive root `{root.name}` "
                                   f"({root.path}) is not there")
            pending = _add_pending(pending_dir, root, entries)
            log(f"[archive] warning: `{root.name}` is not mounted; "
                f"{len(entries)} file(s) added to its pending-copy list "
                f"({len(pending)} pending in all); run `make archive-sync` "
                "once it is mounted")
            report[root.name] = {"mounted": False,
                                 "pending": sorted(e.rel for e in entries)}
            continue
        done = {"copied": [], "present": []}
        with _one_writer(pending_dir, root):
            for e in entries:
                done[put(root, e, e.src)].append(e.rel)
        report[root.name] = {"mounted": True, **done}
    return report


def sync(roots: list[Root], pending_dir: Path, log=print) -> dict:
    """Copy each root's pending files from the first required root, re-hash
    each copy against that root's manifest, and clear the list. Every file
    the source root and a mounted root already hold is re-hashed too: one
    whose bytes changed stops the sync (an archived input is never
    replaced)."""
    source = next(r for r in roots if r.required)
    if not source.mounted:
        raise ArchiveError(f"the source root `{source.name}` is not there")
    # the root every copy comes from, re-hashed first: a changed file there
    # stops the sync (the other root's copy may be the good one)
    checked = verify(source)
    if checked["bad"] or checked["missing"]:
        raise ArchiveError(f"`{source.name}`: {len(checked['bad'])} file(s) no "
                           f"longer hash to its manifest and "
                           f"{len(checked['missing'])} are gone; a person "
                           "decides which copy is good")
    manifest = read_manifest(source.path)
    report: dict[str, dict] = {}
    for root in roots:
        if root is source:
            continue
        pending = read_pending(pending_dir, root)
        recheck: list[Entry] = []
        if root.mounted:
            # every file the source root lists that this root's manifest
            # lacks, pending or not: a root can miss files archived before
            # it was added, and a copy stopped before its manifest line
            # leaves the file without the line (put() re-hashes it there).
            # A listed file that is there is re-hashed; one that is gone is
            # copied again.
            listed = {e.rel for e in pending}
            held = read_manifest(root.path)
            extra = set(held) - set(manifest)
            if extra:
                raise ArchiveError(f"`{root.name}` lists {len(extra)} file(s) "
                                   f"`{source.name}`'s manifest lacks; a person "
                                   "decides which manifest is right")
            for key, digest in sorted(manifest.items()):
                rel = key.removeprefix("./")
                if rel in listed:
                    continue
                entry = Entry(rel=rel, sha256=digest,
                              bytes=(source.path / rel).stat().st_size)
                if key in held and (root.path / rel).exists():
                    recheck.append(entry)
                else:
                    pending.append(entry)
        if not pending and not recheck:
            report[root.name] = {"pending": 0}
            continue
        if not root.mounted:
            log(f"[archive-sync] `{root.name}` is not mounted; "
                f"{len(pending)} file(s) still pending")
            report[root.name] = {"mounted": False, "pending": len(pending)}
            continue
        left = list(pending)
        copied, present = [], []
        with _one_writer(pending_dir, root):
            for e in recheck:             # re-hashed; never replaced
                if put(root, e, source.path / e.rel) == "copied":
                    copied.append(e.rel)
            for e in pending:
                listed = manifest.get("./" + e.rel)
                if listed != e.sha256:
                    raise ArchiveError(f"{shown(e.sha256)} is pending for "
                                       f"`{root.name}`, but `{source.name}`'s "
                                       "manifest lists another sha256 at its "
                                       "path")
                src = source.path / e.rel
                (copied if put(root, e, src) == "copied" else present).append(e.rel)
                left.remove(e)
                write_pending(pending_dir, root, left)
        log(f"[archive-sync] `{root.name}`: {len(copied)} copied, "
            f"{len(present)} already there, {len(recheck)} held before; each "
            "re-hashed against the manifest")
        report[root.name] = {"mounted": True, "copied": copied,
                             "present": present,
                             "rechecked": sorted(e.rel for e in recheck),
                             "pending": len(left)}
    return report


def verify(root: Root) -> dict:
    """Re-hash every file a mounted root's manifest lists."""
    bad, missing = [], []
    for rel, digest in read_manifest(root.path).items():
        path = root.path / rel
        if not path.exists():
            missing.append(rel)
        elif sha256_file(path) != digest:
            bad.append(rel)
    return {"root": root.name, "bad": bad, "missing": missing}
