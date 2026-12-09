"""The archive (checkpoint/archive.py): every root gets a re-hashed copy, an
archived input is never replaced, and a root that is not mounted gets a
pending-copy list that `archive-sync` clears once it is there. A temporary
folder stands in for the external drive."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from checkpoint import archive as A
from checkpoint.layout import Checkpoint


def _file(folder: Path, name: str, body: bytes) -> A.Entry:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(body)
    return A.Entry(rel=f"lists/{name}", sha256=hashlib.sha256(body).hexdigest(),
                   bytes=len(body), src=path)


def _init(root: A.Root) -> None:
    """An archive root as it is set up: its folder with an empty manifest."""
    root.path.mkdir(parents=True, exist_ok=True)
    (root.path / A.MANIFEST).touch()


def _roots(tmp_path: Path, drive_mounted: bool):
    mac = A.Root("mac", tmp_path / "mac", required=True)
    _init(mac)
    drive = A.Root("ssd", tmp_path / "drive", required=False)
    if drive_mounted:
        _init(drive)
    return mac, drive


def test_a_file_is_copied_into_every_root_and_listed_in_its_manifest(tmp_path):
    mac, drive = _roots(tmp_path, drive_mounted=True)
    e = _file(tmp_path / "fetched", "a.txt", b"alpha\n")
    report = A.add([mac, drive], [e], tmp_path / "pending", log=lambda *_: None)
    assert report["mac"]["copied"] == ["lists/a.txt"]
    assert report["ssd"]["copied"] == ["lists/a.txt"]
    for root in (mac, drive):
        assert (root.path / "lists/a.txt").read_bytes() == b"alpha\n"
        assert A.read_manifest(root.path) == {"./lists/a.txt": e.sha256}
        assert A.verify(root) == {"root": root.name, "bad": [], "missing": []}
    # archiving it again finds it present and lists it once
    again = A.add([mac], [e], tmp_path / "pending", log=lambda *_: None)
    assert again["mac"]["present"] == ["lists/a.txt"]
    assert (mac.path / A.MANIFEST).read_text().count("lists/a.txt") == 1


def test_an_archived_file_that_differs_is_never_replaced(tmp_path):
    mac, _ = _roots(tmp_path, drive_mounted=False)
    held = mac.path / "lists" / "a.txt"
    held.parent.mkdir(parents=True, exist_ok=True)
    held.write_bytes(b"the archived bytes\n")
    e = _file(tmp_path / "fetched", "a.txt", b"other bytes\n")
    with pytest.raises(A.ArchiveError, match="never replaced"):
        A.put(mac, e, e.src)
    assert held.read_bytes() == b"the archived bytes\n"


def test_a_copy_that_differs_from_its_source_is_refused(tmp_path, monkeypatch):
    mac, _ = _roots(tmp_path, drive_mounted=False)
    e = _file(tmp_path / "fetched", "a.txt", b"alpha\n")

    def bad_copy(src, dest):
        dest.write_bytes(b"corrupted\n")
    monkeypatch.setattr(A, "_copy", bad_copy)
    with pytest.raises(A.ArchiveError, match="the copy of .* hashes to"):
        A.put(mac, e, e.src)
    assert not (mac.path / "lists" / "a.txt").exists()
    assert not list((mac.path / "lists").glob(".*.part"))


def test_a_source_whose_bytes_are_not_pinned_is_refused(tmp_path):
    mac, _ = _roots(tmp_path, drive_mounted=False)
    e = _file(tmp_path / "fetched", "a.txt", b"alpha\n")
    e.src.write_bytes(b"changed\n")
    with pytest.raises(A.ArchiveError, match="does not hash to it"):
        A.add([mac], [e], tmp_path / "pending", log=lambda *_: None)


def test_the_required_root_must_be_there(tmp_path):
    mac = A.Root("mac", tmp_path / "absent", required=True)
    e = _file(tmp_path / "fetched", "a.txt", b"alpha\n")
    with pytest.raises(A.ArchiveError, match="required"):
        A.add([mac], [e], tmp_path / "pending", log=lambda *_: None)


def test_an_unmounted_drive_gets_a_pending_list_that_sync_clears(tmp_path):
    mac, drive = _roots(tmp_path, drive_mounted=False)
    pending = tmp_path / "pending"
    a = _file(tmp_path / "fetched", "a.txt", b"alpha\n")
    b = _file(tmp_path / "fetched", "b.txt", b"bravo\n")
    warnings = []
    report = A.add([mac, drive], [a, b], pending, log=warnings.append)
    assert report["ssd"] == {"mounted": False,
                             "pending": ["lists/a.txt", "lists/b.txt"]}
    assert "not mounted" in warnings[0]
    assert [e.rel for e in A.read_pending(pending, drive)] == ["lists/a.txt",
                                                               "lists/b.txt"]
    # still not mounted: sync leaves the list as it is
    assert A.sync([mac, drive], pending, log=lambda *_: None)["ssd"] == {
        "mounted": False, "pending": 2}
    # mounted: sync copies, re-hashes against the manifest, and clears the list
    _init(drive)
    report = A.sync([mac, drive], pending, log=lambda *_: None)
    assert report["ssd"]["copied"] == ["lists/a.txt", "lists/b.txt"]
    assert report["ssd"]["pending"] == 0
    assert not A.pending_path(pending, drive).exists()
    assert A.read_manifest(drive.path) == A.read_manifest(mac.path)
    assert A.verify(drive)["bad"] == []


def test_sync_refuses_a_pending_entry_the_manifest_does_not_list(tmp_path):
    mac, drive = _roots(tmp_path, drive_mounted=True)
    pending = tmp_path / "pending"
    A.write_pending(pending, drive, [A.Entry("lists/x.txt", "1" * 64, 3)])
    with pytest.raises(A.ArchiveError, match="manifest"):
        A.sync([mac, drive], pending, log=lambda *_: None)


def test_an_archive_path_stays_inside_its_root(tmp_path):
    mac, _ = _roots(tmp_path, drive_mounted=False)
    e = _file(tmp_path / "fetched", "a.txt", b"alpha\n")
    for rel in ("/etc/a.txt", "../a.txt", "lists/../../a.txt"):
        with pytest.raises(A.ArchiveError, match="relative"):
            A.put(mac, A.Entry(rel, e.sha256, e.bytes, e.src), e.src)


def test_the_config_needs_a_required_root(tmp_path):
    (tmp_path / "archive.toml").write_text(
        '[[root]]\nname = "ssd"\npath = "/nowhere"\nrequired = false\n')
    with pytest.raises(A.ArchiveError, match="required root"):
        A.load_config(tmp_path)
    (tmp_path / "archive.toml").write_text(
        '[[root]]\nname = "mac"\npath = "/a"\nrequired = true\n'
        '[[root]]\nname = "ssd"\npath = "/b"\n')
    roots, checkpoints = A.load_config(tmp_path)
    assert [(r.name, r.required) for r in roots] == [("mac", True), ("ssd", False)]
    assert checkpoints is None


# ---------------------------------------------------------------------------
# The checkpoint folder's step markers
# ---------------------------------------------------------------------------

def test_a_step_is_done_only_while_its_outputs_keep_their_sha256(tmp_path):
    import datetime as dt
    ck = Checkpoint(tmp_path, dt.date(2027, 8, 1))
    out = ck.path("resolved.json")
    out.parent.mkdir(parents=True)
    out.write_text("{}")
    ck.mark_done(1, "resolve", [out])
    assert ck.is_done(1, "resolve")
    out.write_text('{"changed": true}')
    assert not ck.is_done(1, "resolve")
    ck.mark_done(1, "resolve", [out])
    ck.mark_done(2, "fetch", [out])
    assert ck.clear_from(2) == ["02-fetch.json"]
    assert ck.is_done(1, "resolve") and not ck.is_done(2, "fetch")


def test_a_step_after_one_that_ran_again_runs_again(tmp_path, monkeypatch):
    import datetime as dt
    from checkpoint import steps as S
    ran = []

    def step(n):
        def fn(ctx):
            ran.append(n)
            p = ctx.ckpt.path(f"{n}.txt")
            p.write_text(str(len(ran)))
            return [p]
        return fn
    monkeypatch.setattr(S, "STEPS", tuple((n, f"s{n}", step(n)) for n in (1, 2, 3)))
    ck = Checkpoint(tmp_path, dt.date(2027, 8, 1))
    ck.dir.mkdir(parents=True)
    ctx = S.Context(ckpt=ck, mode="run", registry=None, log=lambda *_: None)
    S.run_steps(ctx, (1, 2, 3))
    assert ran == [1, 2, 3]
    S.run_steps(ctx, (1, 2, 3))
    assert ran == [1, 2, 3]                   # every step kept
    ck.path("2.txt").write_text("edited")
    S.run_steps(ctx, (1, 2, 3))
    assert ran == [1, 2, 3, 2, 3]             # step 2 stale, so 3 runs too


def test_a_new_cut_records_each_derived_set_that_changed(tmp_path):
    from checkpoint import steps as S
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir(), new.mkdir()
    for folder, words in ((old, "apple\nriver\n"), (new, "apple\nriver\n")):
        (folder / "wordnet.txt").write_text(words)
    (old / "wiktionary_english_all.txt").write_text("apple\nriver\n")
    (new / "wiktionary_english_all.txt").write_text("apple\nlantern\nriver\n")
    (new / "wiktionary_english_spaced.txt").write_text("ice cream\n")
    # a pin with no spaced set and no spaced census: the spaced set cannot
    # be compared, so it counts as changed
    assert S.set_changes(new, old) == {
        "wiktionary_english_all.txt": {"before": 2, "now": 3},
        "wiktionary_english_spaced.txt": {"before": None, "now": 1}}


def test_a_pin_without_a_spaced_set_is_compared_through_its_spaced_census(tmp_path):
    import json
    from checkpoint import steps as S
    cache = tmp_path / "pin" / "cache"
    old, new = cache / "derived", tmp_path / "new"
    old.mkdir(parents=True), new.mkdir()
    (cache / "space_census").mkdir()
    (cache / "space_census" / "wiktionary_spaced.jsonl").write_text(
        json.dumps({"key": "ice cream", "pages": 1}) + "\n")
    (new / "wiktionary_english_spaced.txt").write_text("ice cream\n")
    assert S.set_changes(new, old) == {}
    (new / "wiktionary_english_spaced.txt").write_text("ice cream\nhot dog\n")
    assert S.set_changes(new, old) == {
        "wiktionary_english_spaced.txt": {"before": 1, "now": 2}}


def test_an_archived_wheel_is_unpacked_ahead_of_the_installed_packages(tmp_path):
    import hashlib
    import zipfile
    from checkpoint.workspace import Workspace, WorkspaceError
    wheel = tmp_path / "example-1.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as z:
        z.writestr("example/__init__.py", "VERSION = '1.0'\n")
        z.writestr("example-1.0.dist-info/METADATA", "Name: example\nVersion: 1.0\n")
    sha = hashlib.sha256(wheel.read_bytes()).hexdigest()
    ws = Workspace(tmp_path / "ckpt")
    with pytest.raises(WorkspaceError, match="pinned"):
        ws.unpack_wheel(wheel, "0" * 64)
    site = ws.unpack_wheel(wheel, sha)
    assert (site / "example" / "__init__.py").exists()
    path = ws.env()["PYTHONPATH"].split(":")
    assert path == [str(ws.pipeline), str(site)]
    bad = tmp_path / "bad-1.0-py3-none-any.whl"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("../escape.py", "x = 1\n")
    with pytest.raises(WorkspaceError, match="unsafe"):
        ws.unpack_wheel(bad, hashlib.sha256(bad.read_bytes()).hexdigest())


def test_a_folder_left_where_a_drive_was_mounted_is_not_a_root(tmp_path):
    leftover = A.Root("ssd", tmp_path / "Extreme SSD" / "CEOL-pins", required=False)
    leftover.path.mkdir(parents=True)
    assert not leftover.mounted          # on the system disk, with no manifest
    _init(leftover)
    assert leftover.mounted


def test_a_manifest_conflict_is_refused_before_anything_is_copied(tmp_path):
    mac, _ = _roots(tmp_path, drive_mounted=False)
    (mac.path / A.MANIFEST).write_text(f"{'1' * 64}  ./lists/a.txt\n")
    e = _file(tmp_path / "fetched", "a.txt", b"alpha\n")
    with pytest.raises(A.ArchiveError, match="never replaced"):
        A.put(mac, e, e.src)
    assert not (mac.path / "lists" / "a.txt").exists()


def test_a_file_that_appears_during_the_copy_is_never_replaced(tmp_path, monkeypatch):
    mac, _ = _roots(tmp_path, drive_mounted=False)
    e = _file(tmp_path / "fetched", "a.txt", b"alpha\n")
    real_copy = A._copy

    def copy_then_race(src, dest):
        real_copy(src, dest)
        (mac.path / "lists" / "a.txt").write_bytes(b"another writer\n")
    monkeypatch.setattr(A, "_copy", copy_then_race)
    with pytest.raises(A.ArchiveError, match="appeared"):
        A.put(mac, e, e.src)
    assert (mac.path / "lists" / "a.txt").read_bytes() == b"another writer\n"


def test_sync_copies_what_a_root_lacks_even_when_no_list_names_it(tmp_path):
    mac, drive = _roots(tmp_path, drive_mounted=False)
    e = _file(tmp_path / "fetched", "a.txt", b"alpha\n")
    A.add([mac], [e], tmp_path / "pending", log=lambda *_: None)   # no drive yet
    _init(drive)                                                    # added later
    report = A.sync([mac, drive], tmp_path / "pending", log=lambda *_: None)
    assert report["ssd"]["copied"] == ["lists/a.txt"]
    assert A.read_manifest(drive.path) == A.read_manifest(mac.path)


def test_an_interrupted_rerun_never_leaves_a_later_step_marked_done(tmp_path, monkeypatch):
    import datetime as dt
    from checkpoint import steps as S
    ran = []

    def step(n, fail=False):
        def fn(ctx):
            ran.append(n)
            if fail and ran.count(n) > 1:
                raise KeyboardInterrupt
            p = ctx.ckpt.path(f"{n}.txt")
            p.write_text("x")
            return [p]
        return fn
    steps = ((1, "s1", step(1)), (2, "s2", step(2, fail=True)), (3, "s3", step(3)))
    monkeypatch.setattr(S, "STEPS", steps)
    ck = Checkpoint(tmp_path, dt.date(2027, 8, 1))
    ck.dir.mkdir(parents=True)
    ctx = S.Context(ckpt=ck, mode="run", registry=None, log=lambda *_: None)
    S.run_steps(ctx, (1, 2, 3))
    ck.path("1.txt").write_text("changed input")          # step 1 is stale
    with pytest.raises(KeyboardInterrupt):
        S.run_steps(ctx, (1, 2, 3))                       # stops inside step 2
    assert ck.is_done(1, "s1")
    assert not ck.is_done(2, "s2") and not ck.is_done(3, "s3")


def test_messages_name_a_file_by_its_sha256_never_its_path(tmp_path):
    mac, _ = _roots(tmp_path, drive_mounted=False)
    e = A.Entry(rel="private-only/held-list.txt", sha256="2" * 64, bytes=1,
                src=None)
    (mac.path / A.MANIFEST).write_text(f"{'1' * 64}  ./{e.rel}\n")
    for call in (lambda: A.put(mac, e, tmp_path / "x"),
                 lambda: A.add([mac], [e], tmp_path / "pending")):
        with pytest.raises(A.ArchiveError) as err:
            call()
        assert "held-list" not in str(err.value) and "private-only" not in str(err.value)
        assert "2" * 12 in str(err.value)


def test_another_writer_s_partial_copy_is_left_alone(tmp_path):
    # each writer copies to a temporary name of its own
    mac, _ = _roots(tmp_path, drive_mounted=False)
    e = _file(tmp_path / "fetched", "a.txt", b"alpha\n")
    (mac.path / "lists").mkdir()
    theirs = mac.path / "lists" / ".a.txt.part"
    theirs.write_bytes(b"half of another copy")
    assert A.put(mac, e, e.src) == "copied"
    assert theirs.read_bytes() == b"half of another copy"
    assert (mac.path / "lists" / "a.txt").read_bytes() == b"alpha\n"


def test_a_volume_without_hard_links_never_replaces_a_file(tmp_path, monkeypatch):
    import errno
    mac, _ = _roots(tmp_path, drive_mounted=False)

    def no_links(src, dst):
        raise OSError(errno.EPERM, "no hard links here")
    monkeypatch.setattr(A.os, "link", no_links)
    e = _file(tmp_path / "fetched", "a.txt", b"alpha\n")
    assert A.put(mac, e, e.src) == "copied"            # an exclusive create
    assert (mac.path / "lists" / "a.txt").read_bytes() == b"alpha\n"
    f = _file(tmp_path / "fetched", "b.txt", b"beta\n")
    real_copy = A._copy

    def copy_then_race(src, dest):
        real_copy(src, dest)
        (mac.path / "lists" / "b.txt").write_bytes(b"another writer\n")
    monkeypatch.setattr(A, "_copy", copy_then_race)
    with pytest.raises(A.ArchiveError, match="appeared"):
        A.put(mac, f, f.src)
    assert (mac.path / "lists" / "b.txt").read_bytes() == b"another writer\n"


def test_sync_lists_a_file_a_stopped_copy_left_without_its_manifest_line(tmp_path):
    mac, drive = _roots(tmp_path, drive_mounted=True)
    e = _file(tmp_path / "fetched", "a.txt", b"alpha\n")
    A.add([mac], [e], tmp_path / "pending", log=lambda *_: None)
    # the copy reached the drive, and the run stopped before its manifest line
    (drive.path / "lists").mkdir()
    (drive.path / "lists" / "a.txt").write_bytes(b"alpha\n")
    report = A.sync([mac, drive], tmp_path / "pending", log=lambda *_: None)
    assert report["ssd"]["present"] == ["lists/a.txt"]
    assert A.read_manifest(drive.path) == A.read_manifest(mac.path)


def test_relative_root_paths_are_made_absolute(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "archive.toml").write_text(
        'checkpoints = "ckpts"\n'
        '[[root]]\nname = "mac"\npath = "pins"\nrequired = true\n')
    roots, checkpoints = A.load_config(tmp_path)
    assert roots[0].path == tmp_path / "pins"
    assert checkpoints == tmp_path / "ckpts"


def test_the_assertions_run_again_on_every_resume(tmp_path, monkeypatch):
    import datetime as dt
    from checkpoint import steps as S
    ran = []

    def step(n):
        def fn(ctx):
            ran.append(n)
            p = ctx.ckpt.path(f"{n}.txt")
            p.write_text("x")
            return [p]
        return fn
    monkeypatch.setattr(S, "STEPS", tuple((n, f"s{n}", step(n)) for n in (8, 9, 10)))
    ck = Checkpoint(tmp_path, dt.date(2027, 8, 1))
    ck.dir.mkdir(parents=True)
    ctx = S.Context(ckpt=ck, mode="reproduce", registry=None, log=lambda *_: None)
    S.run_steps(ctx, (8, 9, 10))
    S.run_steps(ctx, (8, 9, 10))
    assert ran == [8, 9, 10, 9, 10]          # 8 kept; 9 always runs, so 10 too


def test_a_new_cut_s_release_record_states_its_cut_date(tmp_path):
    import datetime as dt
    from checkpoint import steps as S
    ck = Checkpoint(tmp_path, dt.date(2027, 8, 1))
    ctx = S.Context(ckpt=ck, mode="run", registry=None, log=lambda *_: None)
    assert S.built_on(ctx, "2.1") == "2027-08-01"


def test_a_file_export_part_that_changed_after_its_fetch_is_refused(tmp_path):
    from checkpoint import steps as S
    from checkpoint.workspace import WorkspaceError
    staged = tmp_path / "staged"
    staged.mkdir()
    (staged / "SHA256SUMS").write_text("x")
    (staged / "part-1.xml").write_text("changed since the fetch")
    entries = [{"path": staged / "SHA256SUMS", "name": "SHA256SUMS",
                "sha256": hashlib.sha256(b"x").hexdigest()},
               {"path": staged / "part-1.xml", "name": "part-1.xml",
                "sha256": hashlib.sha256(b"as fetched").hexdigest()}]
    with pytest.raises(WorkspaceError, match="does not hash"):
        S.stage_export(entries, tmp_path / "ws", "SHA256SUMS")


def test_a_checkpoint_resumes_only_on_the_commit_it_started_on(tmp_path, monkeypatch):
    import datetime as dt
    import json
    from checkpoint import steps as S
    ran = []

    def step(n):
        def fn(ctx):
            ran.append(n)
            p = ctx.ckpt.path(f"{n}.txt")
            p.write_text("x")
            if n == 0:
                p = ctx.ckpt.path("preflight.json")
                p.write_text(json.dumps({"commit": S._git(ctx.repo, "rev-parse",
                                                          "HEAD").strip()}))
            return [p]
        return fn
    monkeypatch.setattr(S, "STEPS", tuple((n, f"s{n}" if n else "preflight", step(n))
                                          for n in (0, 1, 2)))
    ck = Checkpoint(tmp_path, dt.date(2027, 8, 1))
    ck.dir.mkdir(parents=True)
    ck.path("preflight.json").write_text(json.dumps({"commit": "0" * 40}))
    ck.marker(0, "preflight").parent.mkdir(parents=True, exist_ok=True)
    ck.marker(0, "preflight").write_text("{}")
    ctx = S.Context(ckpt=ck, mode="run", registry=None, log=lambda *_: None)
    with pytest.raises(S.StepError, match="--from-step 0"):
        S.run_steps(ctx, (0, 1, 2))
    # clearing step 0 without running it is no way around the check
    with pytest.raises(S.StepError, match="--from-step 0"):
        S.run_steps(ctx, (1, 2), from_step=0)
    assert ran == []
    S.run_steps(ctx, (0, 1, 2), from_step=0)     # every step again: allowed
    assert ran == [0, 1, 2]


def test_step_3_puts_a_file_one_root_holds_into_a_root_that_lacks_it(tmp_path):
    import datetime as dt
    import json
    from checkpoint import steps as S
    mac, drive = _roots(tmp_path, drive_mounted=True)
    e = _file(tmp_path / "fetched", "a.txt", b"alpha\n")
    A.add([drive], [e], tmp_path / "pending", log=lambda *_: None)  # the drive only
    ck = Checkpoint(tmp_path / "ckpts", dt.date(2027, 8, 1))
    ck.dir.mkdir(parents=True)
    ck.path("fetch.json").write_text(json.dumps({"files": [{
        "source": "panel", "version": "1", "name": "a.txt", "role": None,
        "sha256": e.sha256, "bytes": e.bytes, "archive_path": e.rel,
        "archived_already": True}]}))
    ctx = S.Context(ckpt=ck, mode="run", registry=None, log=lambda *_: None,
                    roots=[mac, drive], pending_dir=tmp_path / "pending")
    S.step_archive(ctx)
    assert (mac.path / e.rel).read_bytes() == b"alpha\n"
    assert A.read_manifest(mac.path) == A.read_manifest(drive.path)


def test_an_interrupted_exclusive_copy_leaves_nothing_at_the_archive_path(tmp_path, monkeypatch):
    import errno
    mac, _ = _roots(tmp_path, drive_mounted=False)

    def no_links(src, dst):
        raise OSError(errno.EPERM, "no hard links here")
    monkeypatch.setattr(A.os, "link", no_links)
    e = _file(tmp_path / "fetched", "a.txt", b"alpha\n")
    real = A.shutil.copyfileobj

    def stopped(*a, **k):
        raise KeyboardInterrupt
    monkeypatch.setattr(A.shutil, "copyfileobj", stopped)
    with pytest.raises(KeyboardInterrupt):
        A.put(mac, e, e.src)
    assert not (mac.path / e.rel).exists()
    monkeypatch.setattr(A.shutil, "copyfileobj", real)
    assert A.put(mac, e, e.src) == "copied"            # the retry goes through


def test_a_reproduction_s_release_record_states_the_committed_date():
    import datetime as dt
    import json
    import tempfile
    from checkpoint import steps as S
    with tempfile.TemporaryDirectory() as tmp:
        ck = Checkpoint(Path(tmp), dt.date(2026, 11, 14))
        ck.dir.mkdir(parents=True)
        head = S._git(S.REPO_ROOT, "rev-parse", "HEAD").strip()
        ck.path("preflight.json").write_text(json.dumps({"commit": head}))
        ctx = S.Context(ckpt=ck, mode="reproduce", registry=None,
                        log=lambda *_: None)
        for version in S.RELEASES:
            record = json.loads(S._git(S.REPO_ROOT, "show", f"{head}:pipeline/"
                                       f"research/release/release_{version}.json"))
            assert S.built_on(ctx, version) == record["built_on"]


def test_sync_restores_a_listed_file_that_is_gone(tmp_path):
    mac, drive = _roots(tmp_path, drive_mounted=True)
    e = _file(tmp_path / "fetched", "a.txt", b"alpha\n")
    A.add([mac, drive], [e], tmp_path / "pending", log=lambda *_: None)
    (drive.path / e.rel).unlink()                      # lost from the drive
    report = A.sync([mac, drive], tmp_path / "pending", log=lambda *_: None)
    assert report["ssd"]["copied"] == ["lists/a.txt"]
    assert (drive.path / e.rel).read_bytes() == b"alpha\n"


def test_step_3_is_done_only_while_every_root_keeps_its_copy(tmp_path):
    import datetime as dt
    import json
    from checkpoint import steps as S
    mac, drive = _roots(tmp_path, drive_mounted=True)
    e = _file(tmp_path / "ckpts" / "checkpoint-2027-08-01" / "raw", "a.txt",
              b"alpha\n")
    ck = Checkpoint(tmp_path / "ckpts", dt.date(2027, 8, 1))
    ck.path("fetch.json").write_text(json.dumps({"files": [{
        "source": "panel", "version": "1", "name": "a.txt", "role": None,
        "sha256": e.sha256, "bytes": e.bytes, "archive_path": e.rel,
        "path": str(e.src.relative_to(ck.dir))}]}))
    ctx = S.Context(ckpt=ck, mode="run", registry=None, log=lambda *_: None,
                    roots=[mac, drive], pending_dir=tmp_path / "pending")
    outputs = S.step_archive(ctx)
    # the required root's copy; the optional root's is kept by its pending
    # list, so unmounting it never forces a rerun
    assert mac.path / e.rel in outputs and drive.path / e.rel not in outputs
    assert S.archive_lines_hold(ctx)
    # a mounted optional root's copy that changed: step 3 is not done, and
    # running it again stops on the copy rather than replace it
    (drive.path / e.rel).write_bytes(b"alphb\n")
    assert not S.archive_lines_hold(ctx)
    with pytest.raises(A.ArchiveError, match="never replaced"):
        S.step_archive(ctx)
    (drive.path / e.rel).write_bytes(b"alpha\n")
    assert S.archive_lines_hold(ctx)
    # a manifest line lost from the required root: step 3 is not done
    (mac.path / A.MANIFEST).write_text("")
    assert not S.archive_lines_hold(ctx)


def test_sync_re_hashes_every_copy_a_root_already_holds(tmp_path):
    mac, drive = _roots(tmp_path, drive_mounted=True)
    e = _file(tmp_path / "fetched", "a.txt", b"alpha\n")
    A.add([mac, drive], [e], tmp_path / "pending", log=lambda *_: None)
    report = A.sync([mac, drive], tmp_path / "pending", log=lambda *_: None)
    assert report["ssd"]["rechecked"] == ["lists/a.txt"]
    (drive.path / e.rel).write_bytes(b"alphb\n")      # the drive's bytes changed
    with pytest.raises(A.ArchiveError, match="never replaced"):
        A.sync([mac, drive], tmp_path / "pending", log=lambda *_: None)
    assert (drive.path / e.rel).read_bytes() == b"alphb\n"


def test_a_workspace_copy_of_an_earlier_source_is_replaced(tmp_path):
    from checkpoint.workspace import place
    a, b = tmp_path / "pin-a.parquet", tmp_path / "pin-b.parquet"
    a.write_bytes(b"rows of pin a\n")
    b.write_bytes(b"rows of pin b\n")
    dest = tmp_path / "work" / "universe.parquet"
    place(a, dest)
    place(b, dest)                     # no sha256 given: held to the source's
    assert dest.read_bytes() == b"rows of pin b\n"


def test_a_resume_with_other_settings_is_refused(tmp_path, monkeypatch):
    import datetime as dt
    import json
    from checkpoint import steps as S
    monkeypatch.setattr(S, "STEPS", ((1, "s1", lambda ctx: []),))
    ck = Checkpoint(tmp_path, dt.date(2027, 8, 1))
    ck.dir.mkdir(parents=True)
    ctx = S.Context(ckpt=ck, mode="run", registry=None, log=lambda *_: None,
                    previous_history=tmp_path / "history-a.parquet")
    head = S._git(ctx.repo, "rev-parse", "HEAD").strip()
    ck.path("preflight.json").write_text(json.dumps(
        {"commit": head, "settings": S.settings(ctx)}))
    ck.marker(0, "preflight").parent.mkdir(parents=True, exist_ok=True)
    ck.marker(0, "preflight").write_text("{}")
    ctx.previous_history = tmp_path / "history-b.parquet"
    if S._git(ctx.repo, "status", "--porcelain", "--untracked-files=no"):
        pytest.skip("the checkout has uncommitted changes, which stop first")
    with pytest.raises(S.StepError, match="previous_history"):
        S.run_steps(ctx, (1,))


def test_sync_stops_when_the_source_root_s_copy_changed(tmp_path):
    mac, drive = _roots(tmp_path, drive_mounted=True)
    e = _file(tmp_path / "fetched", "a.txt", b"alpha\n")
    A.add([mac, drive], [e], tmp_path / "pending", log=lambda *_: None)
    (mac.path / e.rel).write_bytes(b"alphb\n")        # the Mac's bytes changed
    with pytest.raises(A.ArchiveError, match="a person decides"):
        A.sync([mac, drive], tmp_path / "pending", log=lambda *_: None)
    assert (drive.path / e.rel).read_bytes() == b"alpha\n"


def test_step_0_starts_a_clean_workspace_and_follows_no_link(tmp_path):
    import datetime as dt
    from checkpoint import steps as S
    outside = tmp_path / "openlist"
    outside.mkdir()
    (outside / "kept.txt").write_text("the checkout's file\n")
    ck = Checkpoint(tmp_path / "ckpts", dt.date(2027, 8, 1))
    for name in S.WORKSPACE:
        (ck.dir / name).mkdir(parents=True)
    (ck.dir / "data" / "universe.parquet").write_text("an earlier pin's rows\n")
    (ck.dir / "inputs" / "openlist").symlink_to(outside)
    (ck.dir / "fetch.json").write_text("{}")
    ctx = S.Context(ckpt=ck, mode="run", registry=None, log=lambda *_: None)
    assert S.clear_workspace(ctx) == list(S.WORKSPACE)
    assert not any((ck.dir / name).exists() for name in S.WORKSPACE)
    assert (outside / "kept.txt").read_text() == "the checkout's file\n"
    assert (ck.dir / "fetch.json").exists()


def test_status_shows_what_a_resume_would_do(tmp_path, monkeypatch):
    import datetime as dt
    from checkpoint import steps as S
    monkeypatch.setattr(S, "STEPS", tuple(
        (n, f"s{n}", lambda ctx: []) for n in (1, 2, 9, 10)))
    monkeypatch.setattr(S, "KEPT_CHECKS", {"s2": lambda ctx: False})
    ck = Checkpoint(tmp_path, dt.date(2027, 8, 1))
    for n in (1, 2, 9, 10):
        ck.mark_done(n, f"s{n}", [])
    ctx = S.Context(ckpt=ck, mode="run", registry=None, log=lambda *_: None)
    assert S.resume_plan(ctx, (1, 2, 9, 10)) == [
        (1, "s1", "done"), (2, "s2", "runs again"),
        (9, "s9", "done; runs again on every resume"), (10, "s10", "runs again")]
    monkeypatch.setattr(S, "KEPT_CHECKS", {})
    assert [s for _n, _name, s in S.resume_plan(ctx, (1, 2, 9, 10))] == [
        "done", "done", "done; runs again on every resume", "runs again"]


def test_step_0_removes_nothing_when_an_archive_root_lies_in_its_workspace(tmp_path):
    import datetime as dt
    from checkpoint import steps as S
    ck = Checkpoint(tmp_path / "ckpts", dt.date(2027, 8, 1))
    for name in S.WORKSPACE:
        (ck.dir / name).mkdir(parents=True)
    root = A.Root("mac", ck.dir / "data" / "pins", required=True)
    _init(root)
    (ck.dir / "work" / "code.py").write_text("x = 1\n")
    ctx = S.Context(ckpt=ck, mode="run", registry=None, log=lambda *_: None,
                    roots=[root])
    with pytest.raises(S.StepError, match="nothing was removed"):
        S.clear_workspace(ctx)
    assert (root.path / A.MANIFEST).exists()
    assert (ck.dir / "work" / "code.py").exists()


def test_the_settings_name_the_archive_roots(tmp_path):
    import datetime as dt
    from checkpoint import steps as S
    ck = Checkpoint(tmp_path, dt.date(2027, 8, 1))
    a = S.Context(ckpt=ck, mode="run", registry=None, log=lambda *_: None,
                  roots=[A.Root("mac", tmp_path / "pins", required=True)])
    b = S.Context(ckpt=ck, mode="run", registry=None, log=lambda *_: None,
                  roots=[A.Root("mac", tmp_path / "mirror", required=True)])
    assert S.settings(a)["archive_roots"] != S.settings(b)["archive_roots"]


def test_sync_stops_when_a_root_lists_what_the_source_root_lacks(tmp_path):
    mac, drive = _roots(tmp_path, drive_mounted=True)
    e = _file(tmp_path / "fetched", "a.txt", b"alpha\n")
    A.add([mac, drive], [e], tmp_path / "pending", log=lambda *_: None)
    (mac.path / A.MANIFEST).write_text("")             # the line is gone
    (mac.path / e.rel).unlink()
    with pytest.raises(A.ArchiveError, match="manifest lacks"):
        A.sync([mac, drive], tmp_path / "pending", log=lambda *_: None)


def test_status_starts_again_where_the_run_would(tmp_path, monkeypatch):
    import datetime as dt
    import json
    from checkpoint import steps as S
    names = {0: "preflight", 4: "s4", 5: "s5"}
    monkeypatch.setattr(S, "STEPS", tuple(
        (n, names[n], lambda ctx: []) for n in (0, 4, 5)))
    ck = Checkpoint(tmp_path, dt.date(2027, 8, 1))
    for n in (0, 4, 5):
        ck.mark_done(n, names[n], [])
    ctx = S.Context(ckpt=ck, mode="run", registry=None, log=lambda *_: None)
    assert [st for _n, _name, st in S.resume_plan(ctx, (0, 4, 5), from_step=4)] \
        == ["done", "runs again", "runs again"]
    assert [n for n, _name, _st in S.resume_plan(ctx, (0, 4, 5), to_step=4)] \
        == [0, 4]
    # started on another commit: a resume stops, unless step 0 runs again
    ck.path("preflight.json").write_text(json.dumps({"commit": "0" * 40}))
    assert "started on commit" in S.resume_refusal(ctx, (0, 4, 5))
    assert S.resume_refusal(ctx, (0, 4, 5), from_step=0) is None


def test_an_archive_root_under_another_name_for_the_workspace_is_found(tmp_path):
    import datetime as dt
    from checkpoint import steps as S
    ck = Checkpoint(tmp_path / "ckpts", dt.date(2027, 8, 1))
    for name in S.WORKSPACE:
        (ck.dir / name).mkdir(parents=True)
    (tmp_path / "alias").symlink_to(ck.dir / "data")
    roots = [A.Root("mac", tmp_path / "alias" / "pins", required=True)]
    if (ck.dir / "DATA").exists():        # a volume that ignores case
        roots.append(A.Root("ssd", ck.dir / "DATA" / "pins", required=False))
    for root in roots:
        _init(root)
        ctx = S.Context(ckpt=ck, mode="run", registry=None, log=lambda *_: None,
                        roots=[root])
        with pytest.raises(S.StepError, match="nothing was removed"):
            S.clear_workspace(ctx)
        with pytest.raises(S.StepError, match="inside the checkpoint folder"):
            S.check_apart(ctx)
        assert (root.path / A.MANIFEST).exists()


def test_the_checkpoint_folder_may_not_lie_inside_an_archive_root(tmp_path):
    import datetime as dt
    from checkpoint import steps as S
    root = A.Root("mac", tmp_path / "pins", required=True)
    _init(root)
    ck = Checkpoint(root.path / "checkpoints", dt.date(2027, 8, 1))
    ck.dir.mkdir(parents=True)
    ctx = S.Context(ckpt=ck, mode="run", registry=None, log=lambda *_: None,
                    roots=[root], repo=tmp_path / "repo")
    with pytest.raises(S.StepError, match="inside the archive root"):
        S.check_apart(ctx)


def test_a_source_at_a_new_version_stops_a_new_cut(tmp_path):
    import datetime as dt
    import json
    from checkpoint import steps as S
    from checkpoint.registry import Pin, Registry, Source
    src = Source(id="panel", name="panel", kind="panel", family="panel",
                 status="active", cadence="yearly", resolve="pypi",
                 license="x", pins=[Pin(version="1", retrieved=dt.date(2026, 8, 1))])
    ck = Checkpoint(tmp_path, dt.date(2027, 8, 1))
    ck.dir.mkdir(parents=True)
    ck.path("resolved.json").write_text(json.dumps({"sources": [
        {"source": "panel", "version": "2", "unchanged": False}]}))
    ctx = S.Context(ckpt=ck, mode="run", log=lambda *_: None,
                    registry=Registry(sources={"panel": src}, private_loaded=True))
    assert S.version_changes(ctx) == {"panel": {"before": "1", "now": "2"}}


def test_a_link_in_an_archive_root_into_the_checkpoint_folder_is_refused(tmp_path):
    import datetime as dt
    from checkpoint import steps as S
    ck = Checkpoint(tmp_path / "ckpts", dt.date(2027, 8, 1))
    (ck.dir / "release" / "open").mkdir(parents=True)
    root = A.Root("mac", tmp_path / "pins", required=True)
    _init(root)
    (root.path / "older").symlink_to(ck.dir / "release" / "open")
    ctx = S.Context(ckpt=ck, mode="run", registry=None, log=lambda *_: None,
                    roots=[root], repo=tmp_path / "repo")
    with pytest.raises(S.StepError, match="leads into the checkpoint folder"):
        S.check_apart(ctx)


def test_step_7_reads_the_previous_universe_only_at_its_committed_sha256(
        tmp_path, monkeypatch):
    import datetime as dt
    from checkpoint import steps as S
    pin = tmp_path / "pin"
    pin.mkdir()
    (pin / "universe_v2.parquet").write_bytes(b"another universe\n")
    monkeypatch.setattr(S, "_committed_json", lambda ctx, rel: {
        "artifacts": {"universe_v2_parquet_sha256": "0" * 64}})
    ck = Checkpoint(tmp_path / "ckpts", dt.date(2027, 8, 1))
    ctx = S.Context(ckpt=ck, mode="reproduce", registry=None,
                    log=lambda *_: None, previous_pin=pin)
    with pytest.raises(S.StepError, match="universe_v2.parquet"):
        S.step_history(ctx)


def test_a_release_built_in_a_workspace_names_its_commit(tmp_path, monkeypatch):
    from checkpoint.workspace import Workspace
    from research.release import build_release
    ws = Workspace(tmp_path)
    ws.work.mkdir(parents=True)
    (ws.work / ".commit").write_text("abc123\n")
    assert ws.env()["CEOL_BUILD_COMMIT"] == "abc123"
    monkeypatch.setenv("CEOL_BUILD_COMMIT", "abc123")
    assert build_release.code_identity(tmp_path) == {
        "commit": "abc123", "tracked_files_changed": False}


def test_a_new_version_is_recorded_and_measured_by_step_6(tmp_path, monkeypatch):
    # a new cut records what moved since the previous pin (changes.json)
    # and goes on to measure the previous pin's rows on its sets
    import datetime as dt
    import json
    from checkpoint import steps as S
    from checkpoint.registry import Pin, Registry, Source
    from checkpoint.workspace import Workspace
    src = Source(id="panel", name="panel", kind="panel", family="panel",
                 status="active", cadence="yearly", resolve="pypi",
                 license="x", pins=[Pin(version="1", retrieved=dt.date(2026, 8, 1))])
    ck = Checkpoint(tmp_path / "ckpts", dt.date(2027, 8, 1))
    ck.dir.mkdir(parents=True)
    ck.path("resolved.json").write_text(json.dumps({"sources": [
        {"source": "panel", "version": "2", "unchanged": False}]}))
    gb = tmp_path / "gb.parquet"
    gb.write_bytes(b"aggregate\n")
    monkeypatch.setattr(S, "_prepare_workspace", lambda ctx: Workspace(ck.dir))
    monkeypatch.setattr(S, "carry_previous_pin", lambda prev, data: [])
    monkeypatch.setattr(S, "carried_aggregate",
                        lambda ctx, ws: (gb, hashlib.sha256(b"aggregate\n").hexdigest()))
    monkeypatch.setattr(S, "set_changes", lambda derived, previous: {})
    monkeypatch.setattr(S, "candidates", lambda ctx, ws: set())
    ctx = S.Context(ckpt=ck, mode="run", log=lambda *_: None,
                    previous_pin=tmp_path / "pin",
                    registry=Registry(sources={"panel": src}, private_loaded=True))
    class Measuring(Exception):
        pass

    def placed(src, dest, sha256=None):
        raise Measuring(dest.name)
    monkeypatch.setattr(S, "place", placed)
    with pytest.raises(Measuring, match="universe.parquet"):
        S.step_measure(ctx)
    assert json.loads(ck.path("changes.json").read_text())["versions"] == {
        "panel": {"before": "1", "now": "2"}}


def test_a_string_the_frozen_enable_list_held_is_not_a_new_candidate(
        tmp_path, monkeypatch):
    import datetime as dt
    import pyarrow as pa
    import pyarrow.parquet as pq
    from checkpoint import steps as S
    from checkpoint.workspace import Workspace
    ck = Checkpoint(tmp_path / "ckpts", dt.date(2027, 8, 1))
    ws = Workspace(ck.dir)
    enable = ws.inputs / "english-openlist" / ".cache" / "sources" / "derived"
    enable.mkdir(parents=True)
    (enable / "enable1.txt").write_text("zyzzyva\n")
    pin = tmp_path / "pin"
    pin.mkdir()
    pq.write_table(pa.table({"word": ["apple"]}), pin / "universe.parquet")
    now_dir = ws.data / "cache" / "derived"
    monkeypatch.setattr(S, "published_strings", lambda ctx, derived: (
        {"apple", "zyzzyva", "newword"} if derived == now_dir else {"apple"}))
    ctx = S.Context(ckpt=ck, mode="run", registry=None, log=lambda *_: None,
                    previous_pin=pin)
    assert S.candidates(ctx, ws) == {"newword"}
