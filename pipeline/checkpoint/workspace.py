"""The workspace a checkpoint's builds run in: the committed code, and a data
folder of the checkpoint's own.

The pipeline's builders read and write fixed paths under their checkout
(`data/`, `.cache/`, `private/`, and their records beside their code). So a
checkpoint never runs them in a checkout. It extracts the code at the
preflight commit (`git archive`) into `work/`, links `work/data` and
`work/pipeline/data` to the checkpoint's `data/` folder and
`work/pipeline/.cache` to `data/cache/`, and copies the private folder into
`private/`. Every builder then writes only inside the checkpoint folder, and
the records it writes beside its code can be compared with the committed
ones.

Inputs are placed by `place`, as an APFS clone where the volume allows it
(no space used until one side changes) and a copy elsewhere; a link is never
used, so a builder that writes to an input's path cannot reach the original.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from .layout import sha256_file

#: the folders of the repository a build needs
TREE = ("pipeline", "reference", "registry")

#: environment variables passed through to the builds unchanged
PASSTHROUGH = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "CEOL_EOL_REPO",
               "CEOL_ARCHIVE", "CEOL_BOOTSTRAP", "CEOL_EVIDENCE_DIR",
               "CEOL_LICENSE_REVIEW", "CEOL_PRIVATE_REGISTRY")


class WorkspaceError(RuntimeError):
    pass


def place(src: Path, dest: Path, sha256: str | None = None) -> Path:
    """Put a copy of src at dest (a clone where possible), checked against
    sha256, or else against src's own sha256. An existing dest with the
    right bytes is kept; one with other bytes (an earlier source's) is
    replaced."""
    src, dest = Path(src), Path(dest)
    if sha256 is None:
        sha256 = sha256_file(src)
    if dest.is_symlink():
        dest.unlink()
    if dest.exists():
        if sha256_file(dest) == sha256:
            return dest
        dest.unlink()
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name("." + dest.name + ".part")
    tmp.unlink(missing_ok=True)
    cloned = False
    if sys.platform == "darwin" and \
            os.stat(src).st_dev == os.stat(dest.parent).st_dev:
        cloned = subprocess.run(["cp", "-c", str(src), str(tmp)],
                                capture_output=True).returncode == 0
    if not cloned:
        tmp.unlink(missing_ok=True)
        shutil.copyfile(src, tmp)
    if sha256_file(tmp) != sha256:
        tmp.unlink()
        raise WorkspaceError(f"the copy of the input with sha256 "
                             f"{sha256[:12]}… does not hash to it")
    os.replace(tmp, dest)
    return dest


def place_tree(src: Path, dest: Path) -> None:
    """Copy a folder (a clone of each file where possible)."""
    for path in sorted(Path(src).rglob("*")):
        if path.is_file() and not path.is_symlink():
            place(path, Path(dest) / path.relative_to(src))


class Workspace:
    def __init__(self, ckpt_dir: Path):
        self.root = Path(ckpt_dir)
        self.work = self.root / "work"
        self.pipeline = self.work / "pipeline"
        self.data = self.root / "data"
        self.private = self.root / "private"
        self.inputs = self.root / "inputs"
        self.site = self.inputs / "site-packages"
        self.logs = self.root / "logs"

    def extract(self, repo: Path, commit: str) -> None:
        """The code at `commit`, extracted once; a workspace of another
        commit is replaced."""
        stamp = self.work / ".commit"
        if stamp.exists() and stamp.read_text().strip() == commit:
            return
        if self.work.exists():
            shutil.rmtree(self.work)
        self.work.mkdir(parents=True)
        archive = subprocess.run(
            ["git", "-C", str(repo), "archive", "--format=tar", commit, *TREE],
            capture_output=True, check=True).stdout
        subprocess.run(["tar", "-x", "-C", str(self.work)], input=archive,
                       check=True)
        self.data.mkdir(parents=True, exist_ok=True)
        (self.data / "cache").mkdir(exist_ok=True)
        os.symlink(self.data, self.work / "data")
        os.symlink(self.data, self.pipeline / "data")
        os.symlink(self.data / "cache", self.pipeline / ".cache")
        stamp.write_text(commit + "\n")

    def copy_private(self, src: Path | None) -> None:
        if src is not None and Path(src).is_dir():
            place_tree(src, self.private)
        else:
            self.private.mkdir(parents=True, exist_ok=True)

    def env(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        env = {k: os.environ[k] for k in PASSTHROUGH if k in os.environ}
        env.update({
            # the archived wheels unpacked here come before any installed copy
            "PYTHONPATH": os.pathsep.join(
                [str(self.pipeline)] + ([str(self.site)] if self.site.exists()
                                        else [])),
            "PYTHONHASHSEED": "0",
            "PYTHONDONTWRITEBYTECODE": "1",
            "CEOL_DATA": str(self.data),
            "CEOL_PRIVATE": str(self.private),
            "CEOL_INPUTS": str(self.inputs),
        })
        stamp = self.work / ".commit"
        if stamp.exists():
            # the release records name the commit this code was extracted from
            env["CEOL_BUILD_COMMIT"] = stamp.read_text().strip()
        nltk = self.inputs / "nltk_data"
        if nltk.exists():
            env["NLTK_DATA"] = str(nltk)
            env["CEOL_NLTK_WORDNET"] = str(nltk / "corpora" / "wordnet.zip")
        eol = self.inputs / "english-openlist"
        if eol.exists():
            env["CEOL_EOL_REPO"] = str(eol)
        if extra:
            env.update(extra)
        return env

    def unpack_wheel(self, wheel: Path, sha256: str) -> Path:
        """A pure-Python wheel, held to its sha256, unpacked into the
        workspace's own site-packages, which every run reads before the
        installed packages. Unpacked once per sha256."""
        import zipfile
        stamp = self.site / f".{Path(wheel).name}.sha256"
        if stamp.exists() and stamp.read_text().strip() == sha256:
            return self.site
        from .layout import sha256_file
        if sha256_file(wheel) != sha256:
            raise WorkspaceError(f"{wheel}: its sha256 is not the pinned one")
        self.site.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(wheel) as z:
            for name in z.namelist():
                parts = Path(name).parts
                if Path(name).is_absolute() or ".." in parts:
                    raise WorkspaceError(f"{wheel}: unsafe member {name!r}")
            z.extractall(self.site)
        stamp.write_text(sha256 + "\n")
        return self.site

    def run(self, name: str, module: str, *args: str,
            extra_env: dict[str, str] | None = None) -> None:
        """Run `python -m module args` in the workspace's pipeline folder;
        its output goes to logs/<name>.log. A failure raises."""
        self.logs.mkdir(parents=True, exist_ok=True)
        log = self.logs / f"{name}.log"
        with open(log, "w", encoding="utf-8") as out:
            done = subprocess.run([sys.executable, "-m", module, *args],
                                  cwd=self.pipeline, env=self.env(extra_env),
                                  stdout=out, stderr=subprocess.STDOUT)
        if done.returncode != 0:
            # the log can name a withheld source's input, so it is named,
            # not shown; it stays in the private checkpoint folder
            raise WorkspaceError(f"{module} failed ({done.returncode}); its "
                                 f"output is in the checkpoint's logs/{name}.log")
