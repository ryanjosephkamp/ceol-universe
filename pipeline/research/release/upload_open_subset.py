"""Upload the open subset to its public dataset, `ryanjosephkamp/ceol-universe-open`.

    python3 -m research.release.upload_open_subset --dry-run
    python3 -m research.release.upload_open_subset \\
        --owner-word "<his words>" --confirm ryanjosephkamp/ceol-universe-open@<record sha256>
    python3 -m research.release.upload_open_subset --card-only \\
        --owner-word "<his words>" --confirm ryanjosephkamp/ceol-universe-open@<record sha256>

The record and each file are read once, into memory; every check runs on
those bytes, those bytes are what is sent, and the record's digest from that
one read is what `--confirm` must name and what the receipt records. Before anything is sent it asserts, and a
failure sends nothing:

  - every file's sha256 equals the record's (`open_subset_v1.0.json`), and
    the card and NOTICES are byte for byte the committed copies;
  - no word column of any Parquet file holds a restricted word, and the
    card and NOTICES hold none (`safeguards.restricted.find_hits`);
  - `--confirm` names this dataset and the sha256 of this record, so the
    owner's word is tied to these files;
  - the authenticated account is the owner's, and the dataset exists.

The owner's word is an attestation the session records: the script can't
tell who typed it. It runs only on the owner's word given in the session
that runs it, under the owner's own credential on his machine. Creating the
dataset and choosing its visibility are the owner's (C-007): this script
never creates a dataset or changes its visibility.

It sends the files in 1 commit and writes the receipt,
`research/release/hf_upload_open_v1.0.json`, as soon as the commit returns
(verification `pending`). It then re-reads the dataset at that revision:
every Parquet file's LFS sha256 and every other file's git blob id must
equal those of the bytes sent; the receipt is updated with the result.
`--dry-run` runs the local checks only and touches no network.

`--card-only` sends the card alone, after a change to its template
(`open_subset --card`). It runs the same local checks on every file, and
also asserts that the data files and NOTICES are the ones the data upload's
verified receipt names, and that the hub's main holds them and an older
card. It commits on top of the revision it checked, refuses an answer that
made no commit or names no new one, and records and says the commit as soon
as it is made. It then re-reads the new revision: the card is the one sent,
and every other file is as it was at the revision checked. It writes its
own receipt, `research/release/hf_card_open_v1.0.json`, so the data
receipt, and the commit the site's list builder reads the data at, stand.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from research.release import open_subset as O

OWNER = "ryanjosephkamp"
REPO_ID = O.DATASET
OUT = O.RELEASE_DIR / f"hf_upload_open_{O.VERSION}.json"
CARD_RECEIPT = O.RELEASE_DIR / f"hf_card_open_{O.VERSION}.json"
CARD = "README.md"


class UploadRefused(RuntimeError):
    pass


def record_snapshot() -> dict:
    """The record, read once: its digest, and its manifest parsed from the
    same bytes (a record that doesn't parse is refused)."""
    data = O.RECORD.read_bytes()
    snap = {"sha256": hashlib.sha256(data).hexdigest(), "data": data}
    try:
        snap["manifest"] = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        snap["manifest"] = None
        snap["error"] = f"the record doesn't parse: {type(e).__name__}"
    return snap


def manifest(snap: dict) -> dict:
    if snap["manifest"] is None:
        raise UploadRefused(snap["error"])
    return snap["manifest"]


def record_sha256() -> str:
    return record_snapshot()["sha256"]


def payloads(out_dir: Path, snap: dict) -> list[dict]:
    """Each file to send, read once: its path in the repo, its bytes, and
    the sha256 the record snapshot names."""
    rec = manifest(snap)
    want = [(c["path"], c["sha256"]) for c in rec["configs"]]
    want += [(name, rec["documents"][name]["sha256"]) for name in ("README.md", "NOTICES.md")]
    out = []
    for target, sha in want:
        path = out_dir / target
        if not path.exists():
            raise UploadRefused(f"{target}: absent at {path}")
        out.append({"target": target, "data": path.read_bytes(), "sha256": sha})
    return out


def git_blob_id(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def document_hits(data: bytes, words: set[str]) -> set[str]:
    """The restricted words in a document, by the repository's own matcher."""
    from safeguards import restricted
    return restricted.find_hits(data.decode("utf-8"), words)


def preflight(items: list[dict]) -> None:
    """The checks, on the bytes that will be sent."""
    import pyarrow.parquet as pq
    from safeguards import restricted
    for it in items:
        if hashlib.sha256(it["data"]).hexdigest() != it["sha256"]:
            raise UploadRefused(f"{it['target']}: sha256 is not the record's")
    by = {it["target"]: it["data"] for it in items}
    for committed, name in ((O.CARD_OUT, "README.md"), (O.NOTICES_OUT, "NOTICES.md")):
        if committed.read_bytes() != by[name]:
            raise UploadRefused(f"{name} is not the committed copy")
    words = restricted.restricted_words()
    for it in items:
        if it["target"].endswith(".parquet"):
            col = set(pq.read_table(io.BytesIO(it["data"]), columns=["word"])["word"].to_pylist())
            if col & words:
                raise UploadRefused(f"{it['target']}: {len(col & words)} restricted word(s)")
        elif document_hits(it["data"], words):
            raise UploadRefused(f"{it['target']}: a restricted word")


def write_receipt(rec: dict, path: Path | None = None) -> None:
    """Write the receipt whole or not at all: a failed write leaves the
    previous receipt readable."""
    path = path or OUT
    data = (json.dumps(rec, indent=2) + "\n").encode("utf-8")
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        if tmp.read_bytes() != data:
            raise UploadRefused("the receipt reads back changed")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


#: the streams `say` found broken, held so that their ids can't be reused
_GONE: list = []


def _silence(stream) -> None:
    """Point a broken stream's descriptor at the null device, best effort,
    so the interpreter's own flush at exit can't fail the run."""
    try:
        fd = stream.fileno()
        null = os.open(os.devnull, os.O_WRONLY)
    except Exception:
        return
    try:
        os.dup2(null, fd)
    except Exception:
        pass
    finally:
        try:
            os.close(null)
        except Exception:
            pass


def say(line: str, err: bool = False) -> None:
    """Tell the operator, on stdout (stderr first when `err`), falling back
    to the other stream. It never raises. A stream that breaks is silenced
    and skipped from then on, so later lines reach the other; a line the
    stream can't encode falls back alone."""
    first, second = (sys.stderr, sys.stdout) if err else (sys.stdout, sys.stderr)
    for stream in (first, second):
        try:
            if stream is None or getattr(stream, "closed", False) or any(stream is g for g in _GONE):
                continue
            print(line, file=stream, flush=True)
            return
        except UnicodeError:
            continue
        except Exception:
            _GONE.append(stream)
            _silence(stream)


def upload(owner_word: str, confirm: str, out_dir: Path, api=None) -> dict:
    if not owner_word.strip():
        raise UploadRefused("no owner's word: the upload runs only on it")
    snap = record_snapshot()
    if confirm != f"{REPO_ID}@{snap['sha256']}":
        raise UploadRefused("--confirm must name the dataset and this record's sha256")
    items = payloads(out_dir, snap)
    preflight(items)
    if api is None:
        from huggingface_hub import HfApi
        api = HfApi()
    user = api.whoami()["name"]
    if user != OWNER:
        raise UploadRefused(f"authenticated as {user!r}, not {OWNER!r}")
    before = api.dataset_info(REPO_ID)  # raises when the dataset is absent
    from huggingface_hub import CommitOperationAdd
    ops = [CommitOperationAdd(path_in_repo=it["target"], path_or_fileobj=it["data"])
           for it in items]
    commit = api.create_commit(REPO_ID, ops, repo_type="dataset",
                               commit_message=f"The CEOL Universe, open subset, {O.VERSION}")
    receipt = {"generated_by": "research/release/upload_open_subset.py",
               "repo_id": REPO_ID, "account": OWNER, "commit": commit.oid,
               "record_sha256": snap["sha256"],
               "private_before": bool(before.private),
               "uploaded_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
               "owner_word": owner_word,
               "files": [{"path": it["target"], "sha256": it["sha256"],
                          "git_blob_id": git_blob_id(it["data"])} for it in items],
               "verification": "pending"}
    write_receipt(receipt)
    try:
        final = api.dataset_info(REPO_ID, revision=commit.oid, files_metadata=True)
        remote = {s.rfilename: s for s in final.siblings}
        problems = []
        for it in items:
            s = remote.get(it["target"])
            if s is None:
                problems.append(f"{it['target']}: absent at the revision")
            elif it["target"].endswith(".parquet"):
                if not s.lfs or s.lfs.sha256 != it["sha256"]:
                    problems.append(f"{it['target']}: LFS sha256 differs")
            elif s.blob_id != git_blob_id(it["data"]):
                problems.append(f"{it['target']}: blob id differs")
        receipt["private_after"] = bool(final.private)
        receipt["verification"] = "verified" if not problems else "failed: " + "; ".join(problems)
    except Exception as e:  # the commit stands; the receipt says what is unknown
        receipt["verification"] = f"failed: {type(e).__name__}: {e}"
    write_receipt(receipt)
    if receipt["verification"] != "verified":
        raise UploadRefused(f"the commit {commit.oid} was sent, but {receipt['verification']}")
    return receipt


def kept_files(items: list[dict]) -> dict[str, dict]:
    """The files a card-only upload leaves on the hub: every file but the
    card, each as the data upload's verified receipt names it, and each the
    record's (the bytes on disk passed the preflight against the record)."""
    data = json.loads(OUT.read_text(encoding="utf-8"))
    if data.get("repo_id") != REPO_ID or data.get("verification") != "verified":
        raise UploadRefused("the data upload's receipt is not a verified upload of this dataset")
    kept = {f["path"]: f for f in data["files"] if f["path"] != CARD}
    want = {it["target"]: it["sha256"] for it in items if it["target"] != CARD}
    if set(kept) != set(want):
        raise UploadRefused("the record's files are not the data upload's")
    for path, sha in want.items():
        if kept[path]["sha256"] != sha:
            raise UploadRefused(f"{path}: not the file the data upload sent")
    return kept


def unchanged(info, kept: dict[str, dict]) -> list[str]:
    """What differs, at a revision of the hub, from the kept files."""
    remote = {s.rfilename: s for s in info.siblings}
    problems = []
    for path, f in kept.items():
        s = remote.get(path)
        if s is None:
            problems.append(f"{path}: absent")
        elif path.endswith(".parquet"):
            if not s.lfs or s.lfs.sha256 != f["sha256"]:
                problems.append(f"{path}: LFS sha256 differs")
        elif s.blob_id != f["git_blob_id"]:
            problems.append(f"{path}: blob id differs")
    return problems


OID = re.compile(r"[0-9a-f]{40}")


def blobs(info) -> dict[str, tuple[str, str | None]]:
    """Every file at a revision: its git blob id and, for an LFS file, its
    sha256. A file the hub's answer gives no blob id for is refused."""
    out = {}
    for s in info.siblings:
        if not s.blob_id:
            raise UploadRefused(f"{s.rfilename}: the hub's answer has no blob id")
        out[s.rfilename] = (s.blob_id, s.lfs.sha256 if s.lfs else None)
    return out


def visibility(info) -> bool | None:
    """The dataset's visibility as the hub states it; None when it doesn't."""
    return info.private if isinstance(info.private, bool) else None


def upload_card(owner_word: str, confirm: str, out_dir: Path, api=None) -> dict:
    if not owner_word.strip():
        raise UploadRefused("no owner's word: the upload runs only on it")
    snap = record_snapshot()
    if confirm != f"{REPO_ID}@{snap['sha256']}":
        raise UploadRefused("--confirm must name the dataset and this record's sha256")
    items = payloads(out_dir, snap)
    preflight(items)
    kept = kept_files(items)
    card = next(it for it in items if it["target"] == CARD)
    blob = git_blob_id(card["data"])
    if api is None:
        from huggingface_hub import HfApi
        api = HfApi()
    user = api.whoami()["name"]
    if user != OWNER:
        raise UploadRefused(f"authenticated as {user!r}, not {OWNER!r}")
    before = api.dataset_info(REPO_ID, revision="main", files_metadata=True)
    if not isinstance(before.sha, str) or not OID.fullmatch(before.sha):
        raise UploadRefused("the hub's answer names no commit for main; nothing sent")
    problems = unchanged(before, kept)
    if problems:
        raise UploadRefused("the hub's files are not the data upload's: " + "; ".join(problems))
    have = blobs(before)
    if have.get(CARD, (None, None))[0] == blob:
        raise UploadRefused("the hub's card is already this card; nothing sent")
    from huggingface_hub import CommitOperationAdd
    op = CommitOperationAdd(path_in_repo=CARD, path_or_fileobj=card["data"])
    # on top of the revision checked above: the hub refuses the commit if
    # main has moved since
    try:
        commit = api.create_commit(
            REPO_ID, [op], repo_type="dataset", revision="main", parent_commit=before.sha,
            commit_message=f"The CEOL Universe, open subset, {O.VERSION}: the card")
    except Exception as e:
        # the hub may have written the commit and lost the answer
        state = ("the hub accepted the commit, but its answer was unreadable"
                 if getattr(op, "_is_committed", False) else "the outcome is unknown")
        say(f"[hub] {state}: {type(e).__name__}: {e}. Read main's head before any retry; "
            f"the revision checked was {before.sha}.")
        raise UploadRefused(f"{state}; read main's head before any retry") from e
    # the client marks an addition committed only after the hub accepts the
    # commit; when it finds nothing to change it skips the commit and
    # answers with main's head instead
    if not getattr(op, "_is_committed", False):
        raise UploadRefused(f"the hub made no commit (it answered {commit.oid}); nothing sent")
    if not isinstance(commit.oid, str) or not OID.fullmatch(commit.oid) or commit.oid == before.sha:
        say(f"[hub] the hub accepted a commit but answered {commit.oid!r}, not a new commit on "
            f"{before.sha}. Read main's head before any retry.")
        raise UploadRefused(f"no new commit confirmed (the hub answered {commit.oid!r})")
    receipt = {"generated_by": "research/release/upload_open_subset.py --card-only",
               "repo_id": REPO_ID, "account": OWNER, "commit": commit.oid,
               "parent_commit": before.sha, "record_sha256": snap["sha256"],
               "private_before": visibility(before),
               "uploaded_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
               "owner_word": owner_word,
               "files": [{"path": CARD, "sha256": card["sha256"], "git_blob_id": blob}],
               "unchanged": sorted(kept),
               "verification": "pending"}
    # the receipt first, and the commit said whether or not it is written
    try:
        write_receipt(receipt, CARD_RECEIPT)
    finally:
        say(f"[hub] committed {commit.oid} on top of {before.sha}")
    try:
        final = api.dataset_info(REPO_ID, revision=commit.oid, files_metadata=True)
        problems = []
        if final.sha != commit.oid:
            problems.append(f"the hub answered for {final.sha}, not {commit.oid}")
        problems += unchanged(final, kept)
        after = blobs(final)
        if after.get(CARD, (None, None))[0] != blob:
            problems.append(f"{CARD}: blob id differs")
        moved = {p for p in set(have) | set(after)
                 if p != CARD and have.get(p) != after.get(p)}
        if moved:
            problems.append("files other than the card changed: " + ", ".join(sorted(moved)))
        receipt["private_after"] = visibility(final)
        receipt["verification"] = "verified" if not problems else "failed: " + "; ".join(problems)
    except Exception as e:  # the commit stands; the receipt says what is unknown
        receipt["verification"] = f"failed: {type(e).__name__}: {e}"
    write_receipt(receipt, CARD_RECEIPT)
    if receipt["verification"] != "verified":
        raise UploadRefused(f"the commit {commit.oid} was sent, but {receipt['verification']}")
    return receipt


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=None, help="the built files' folder")
    ap.add_argument("--owner-word", default="")
    ap.add_argument("--confirm", default="")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--card-only", action="store_true",
                    help="send the card alone; the data files stay as the data upload sent them")
    args = ap.parse_args(argv)
    out_dir = (args.out or O.default_out()).resolve()
    try:
        if args.dry_run:
            snap = record_snapshot()
            items = payloads(out_dir, snap)
            preflight(items)
            if args.card_only:
                kept_files(items)
            print(f"[dry run] {len(items)} files pass the local checks"
                  f"{'; the card alone would be sent' if args.card_only else ''}; nothing sent. "
                  f"To send: --confirm {REPO_ID}@{snap['sha256']}")
            return 0
        send = upload_card if args.card_only else upload
        rec = send(args.owner_word, args.confirm, out_dir)
    except UploadRefused as e:
        say(f"refused: {e}", err=True)
        return 2
    say(f"[hub] {rec['repo_id']} commit {rec['commit']} verification {rec['verification']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
