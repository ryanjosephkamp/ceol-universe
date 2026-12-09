"""The open subset (research/release/open_subset.py): its rule on small
tables, its NOTICES against the version's, its record's counts against
each other and the release's, and, where the files are present, the record
re-derived."""

import hashlib
import json

import pyarrow as pa
import pytest

from research.release import open_subset as O

RECORD = json.loads(O.RECORD.read_text(encoding="utf-8"))
CONFIGS = {c["config"]: c for c in RECORD["configs"]}
RELEASE = json.loads((O.RELEASE_DIR / f"release_{O.VERSION}.json").read_text(encoding="utf-8"))


def _row(word, tc=1, wn=0, wk=0, us=0, ca=0, au=0, tier=0, gb=True, panel="",
         classes=""):
    multi = tc > 1
    return {"id": hashlib.sha256(word.encode()).hexdigest()[:16], "word": word,
            "token_count": tc, "classes": classes,
            "wordnet": None if multi else wn,
            "wiktionary_english": None if multi else wk,
            "hunspell_en_US": None if multi else us,
            "hunspell_en_CA": None if multi else ca,
            "hunspell_en_AU": None if multi else au,
            "scowl_tier": None if multi else tier,
            "gb_type": None if multi else gb, "panel_sets": panel,
            "wn_instance": (False if "wordnet" in panel else None) if multi else None,
            "wn_capitalized": (False if "wordnet" in panel else None) if multi else None,
            "wk_proper_noun": (False if "wiktionary_english" in panel else None) if multi else None,
            "wk_flags": ("" if "wiktionary_english" in panel else None) if multi else None}


SCHEMA = pa.schema([("id", pa.string()), ("word", pa.string()),
                    ("token_count", pa.int32()), ("classes", pa.string()),
                    ("wordnet", pa.int8()), ("wiktionary_english", pa.int8()),
                    ("hunspell_en_US", pa.int8()), ("hunspell_en_CA", pa.int8()),
                    ("hunspell_en_AU", pa.int8()), ("scowl_tier", pa.int16()),
                    ("gb_type", pa.bool_()), ("panel_sets", pa.string()),
                    ("wn_instance", pa.bool_()), ("wn_capitalized", pa.bool_()),
                    ("wk_proper_noun", pa.bool_()), ("wk_flags", pa.string())])

TINY = pa.Table.from_pylist([
    _row("alpha", wn=1, wk=1, us=1, ca=1, au=1, tier=10),
    _row("beta", wk=1, tier=95),                      # Wiktionary; SCOWL 95 hidden
    _row("gamma", tier=80),                           # only SCOWL 80: left out
    _row("delta", us=1),                              # hunspell alone
    _row("epsilon", tier=70),                         # SCOWL 70 alone
    _row("zeta"),                                     # no list: left out
    _row("eta-theta", wn=-1, us=-1, ca=-1, au=-1, tier=-1, wk=1, classes="hyphenated"),
    _row("iota kappa", tc=2, panel="wordnet"),
    _row("lambda mu", tc=2, panel="wordnet;wiktionary_english"),
    _row("nu xi", tc=2, panel="wiktionary_english"),
    _row("afu", wk=1),                                # id starts 00: in the sample
    _row("ark"),                                      # id starts 00, no list: not in it
], schema=SCHEMA)


def _cfg(name):
    return [c for c in O.CONFIGS if c["config"] == name][0]


def test_scowl_size_never_names_a_size_above_70():
    got = O.scowl_size(pa.array([None, -1, 0, 10, 70, 80, 95], pa.int16())).to_pylist()
    assert got == [None, -1, 0, 10, 70, 0, 0]


def test_open_lists_keeps_the_rows_an_open_list_lists():
    t = O.project(TINY, _cfg("open-lists"))
    assert t.column_names == list(O.OPEN_COLUMNS)
    assert t["word"].to_pylist() == ["alpha", "beta", "delta", "epsilon",
                                     "eta-theta", "iota kappa", "lambda mu", "nu xi", "afu"]
    by = dict(zip(t["word"].to_pylist(), t["listed_by"].to_pylist()))
    assert by["alpha"] == ";".join(O.OPEN_LISTS)
    assert by["beta"] == "wiktionary_english"
    assert by["epsilon"] == "scowl"
    assert by["lambda mu"] == "wordnet;wiktionary_english"
    sizes = dict(zip(t["word"].to_pylist(), t["scowl_size"].to_pylist()))
    assert sizes["beta"] == 0 and sizes["alpha"] == 10 and sizes["eta-theta"] == -1
    counts = dict(zip(t["word"].to_pylist(), t["list_count"].to_pylist()))
    assert counts["alpha"] == 6 and counts["lambda mu"] == 2 and min(counts.values()) == 1


def test_wordnet_wiktionary_counts_those_2_lists_alone():
    t = O.project(TINY, _cfg("wordnet-wiktionary"))
    assert t.column_names == list(O.WN_WK_COLUMNS)
    assert t["word"].to_pylist() == ["alpha", "beta", "eta-theta", "iota kappa",
                                     "lambda mu", "nu xi", "afu"]
    assert dict(zip(t["word"].to_pylist(), t["listed_by"].to_pylist()))["alpha"] == \
        "wordnet;wiktionary_english"


def test_the_sample_is_open_lists_rows_whose_id_starts_00():
    assert O.project(TINY, _cfg("sample"))["word"].to_pylist() == ["afu"]
    assert list(O.expected_positions(TINY, _cfg("sample"))) == [10]


def test_the_independent_rule_agrees_with_the_projection():
    for name in ("open-lists", "wordnet-wiktionary", "sample"):
        pos = O.expected_positions(TINY, _cfg(name))
        assert TINY["id"].take(pa.array(pos)).to_pylist() == \
            O.project(TINY, _cfg(name))["id"].to_pylist()


def test_notices_carry_the_versions_texts_unchanged():
    version = (O.RELEASE_DIR / "NOTICES_v1.0.md").read_text(encoding="utf-8")
    text, carried = O.notices(version)
    assert [c["section"] for c in carried] == [s["heading"][3:] for s in O.notice_sections()]
    blocks = O.verbatim_blocks(version)
    assert all(b in blocks for b in O.verbatim_blocks(text))
    for field in ("wikt_title_screen", "wikt_title_any", "scowl_tier", "zipf_resid", "eol:"):
        assert field not in text
    assert text == O.NOTICES_OUT.read_text(encoding="utf-8")


def test_the_committed_card_and_notices_are_the_records():
    for name, path in (("README.md", O.CARD_OUT), ("NOTICES.md", O.NOTICES_OUT)):
        data = path.read_bytes()
        assert hashlib.sha256(data).hexdigest() == RECORD["documents"][name]["sha256"]
        assert len(data) == RECORD["documents"][name]["bytes"]


def test_the_card_renders_from_the_record():
    assert O.render_card(RECORD) == O.CARD_OUT.read_text(encoding="utf-8")


def test_the_records_counts_account_for_each_other():
    o, w, s = (CONFIGS[k]["counts"] for k in ("open-lists", "wordnet-wiktionary", "sample"))
    for c in (o, w, s):
        assert c["single"] + c["multiword"] == c["rows"]
        assert sum(c["single_by_list_count"].values()) == c["single"]
        assert sum(c["multiword_by_listing"].values()) == c["multiword"]
    assert w["multiword"] == o["multiword"] == RELEASE_ROWS["spaced"]
    assert w["single"] <= o["single"] and s["rows"] < o["rows"]
    assert w["single_by_list"] == {k: o["single_by_list"][k] for k in O.WN_WK_LISTS}
    # the version's panel-listed rows are the subset's and the rows the card
    # counts as left out (the record's figure; which lists hold those is
    # checked outside this test)
    assert o["rows"] + RECORD["version"]["listed_not_open"] == RELEASE_ROWS["panel-listed"]
    assert sum(o["single_by_scowl_size"].values()) == o["single_by_list"]["scowl"]
    assert RECORD["version"]["universe_rows"] == RELEASE_ROWS["universe"]
    assert RECORD["version"]["universe_sha256"] == {
        f["path"]: f["sha256"] for f in RELEASE["files"]}["universe.parquet"]


RELEASE_ROWS = {f["config"]: f["rows"] for f in RELEASE["files"]}


def test_no_file_carries_a_column_outside_the_open_set():
    never = set(RECORD["version"]["columns_never_read"]) | set(O.NEVER_WRITTEN) \
        | set(RECORD["version"]["columns_read_for_a_count"])
    for c in RECORD["configs"]:
        assert not set(c["columns"]) & never
        assert c["columns"] == list(_cfg(c["config"])["columns"])


@pytest.mark.skipif(not (O.default_out() / "data" / "open-lists.parquet").exists()
                    or not (O.DATA_RELEASE / f"ceol-universe-{O.VERSION}" / "universe.parquet").exists(),
                    reason="needs the release's files under data/ and the built subset beside it")
def test_the_record_re_derives():
    assert O.main(["--check"]) == 0


class _NoHub:
    """A stand-in hub that fails the test if anything reaches it."""
    def __getattr__(self, name):
        raise AssertionError(f"the upload reached the hub ({name}) past a guard")


def test_the_upload_refuses_without_the_owners_word_or_a_matching_confirm(monkeypatch, tmp_path):
    from research.release import upload_open_subset as U
    from safeguards import restricted
    monkeypatch.setattr(restricted, "restricted_words", lambda: set())
    good = f"{U.REPO_ID}@{U.record_sha256()}"
    for word, confirm, match in (("", good, "owner's word"),
                                 ("yes", f"{U.REPO_ID}@{'0' * 64}", "--confirm"),
                                 ("yes", f"someone/else@{U.record_sha256()}", "--confirm")):
        with pytest.raises(U.UploadRefused, match=match):
            U.upload(word, confirm, tmp_path, api=_NoHub())


def test_a_record_that_does_not_parse_is_refused(monkeypatch, tmp_path):
    from research.release import upload_open_subset as U
    bad = tmp_path / "record.json"
    bad.write_bytes(b"{not json")
    monkeypatch.setattr(O, "RECORD", bad)
    with pytest.raises(U.UploadRefused, match="--confirm"):
        U.upload("yes", f"{U.REPO_ID}@{'0' * 64}", tmp_path, api=_NoHub())
    with pytest.raises(U.UploadRefused, match="parse"):
        U.upload("yes", f"{U.REPO_ID}@{U.record_sha256()}", tmp_path, api=_NoHub())


def test_the_document_check_uses_the_repositorys_matcher():
    from research.release import upload_open_subset as U
    card = O.CARD_OUT.read_bytes()
    # a word that occurs in the card only inside a hyphenated compound
    assert U.document_hits(card, {"phrasal"}) == {"phrasal"}


def test_a_crlf_inside_a_license_text_is_kept_or_refused():
    version = (O.RELEASE_DIR / "NOTICES_v1.0.md").read_bytes().decode("utf-8")
    block = O.verbatim_blocks(O.sections(version)["## WordNet 3.0 (Princeton University)"])[0]
    lines = block.split("\n")
    bent = version.replace(block, "\n".join(lines[:3]) + "\r\n" + "\n".join(lines[3:]), 1)
    try:
        text, _ = O.notices(bent)
        O.check_notices(bent, text)
    except O.OpenSubsetError:
        return
    assert "\r\n" in text


@pytest.mark.skipif(not (O.default_out() / "data" / "open-lists.parquet").exists(),
                    reason="needs the built subset beside the data folder")
def test_the_upload_preflight_passes_and_sends_what_it_checked(monkeypatch, tmp_path):
    import json as _json
    from types import SimpleNamespace
    from research.release import upload_open_subset as U
    from safeguards import restricted
    monkeypatch.setattr(restricted, "restricted_words", lambda: set())
    assert U.main(["--dry-run"]) == 0
    record = tmp_path / "record.json"
    record.write_bytes(O.RECORD.read_bytes())
    monkeypatch.setattr(O, "RECORD", record)
    monkeypatch.setattr(U, "OUT", tmp_path / "receipt.json")
    confirmed = U.record_sha256()
    sent = {}

    class Api:
        def whoami(self):
            return {"name": U.OWNER}

        def dataset_info(self, repo, revision=None, files_metadata=False):
            if revision is None:
                return SimpleNamespace(private=False)
            sib = []
            for path, data in sent.items():
                lfs = SimpleNamespace(sha256=__import__("hashlib").sha256(data).hexdigest())
                sib.append(SimpleNamespace(rfilename=path, lfs=lfs if path.endswith(".parquet") else None,
                                           blob_id=U.git_blob_id(data)))
            return SimpleNamespace(private=False, siblings=sib)

        def create_commit(self, repo, ops, repo_type, commit_message):
            for op in ops:
                sent[op.path_in_repo] = op.path_or_fileobj
            record.write_text("{}")  # the record changes while the upload runs
            return SimpleNamespace(oid="c0ffee")

    first = U.record_snapshot

    def snapshot_then_replace():
        snap = first()
        record.write_text("{}")  # the record changes right after its one read
        return snap
    monkeypatch.setattr(U, "record_snapshot", snapshot_then_replace)
    out = U.upload("yes", f"{U.REPO_ID}@{confirmed}", O.default_out(), api=Api())
    assert out["verification"] == "verified"
    assert out["record_sha256"] == confirmed
    assert _json.loads((tmp_path / "receipt.json").read_text())["record_sha256"] == confirmed
    real = _json.loads(O.CARD_OUT.parent.joinpath("open_subset_v1.0.json").read_text())
    want = {c["path"]: c["sha256"] for c in real["configs"]}
    want |= {name: real["documents"][name]["sha256"] for name in ("README.md", "NOTICES.md")}
    assert set(sent) == set(want)
    for path, sha in want.items():
        assert __import__("hashlib").sha256(sent[path]).hexdigest() == sha


def _written(tmp_path, name="open-lists", mutate=None, extra_md=None):
    import pyarrow.parquet as pq
    cfg = _cfg(name)
    t = O.project(TINY, cfg)
    if mutate:
        t = mutate(t)
    path = tmp_path / "f.parquet"
    md = O.file_metadata()
    if extra_md:
        md = {**md, **extra_md}
    pq.write_table(t.replace_schema_metadata(md), path)
    return path, cfg


def _check(path, cfg):
    return O.check_file(path, cfg, TINY, O.expected_positions(TINY, cfg),
                        list(TINY.column_names) + ["eol", "sources"])


def _set_col(t, name, values):
    i = t.column_names.index(name)
    return t.set_column(i, name, pa.array(values, t.schema.field(name).type))


def test_the_file_check_passes_a_true_file(tmp_path):
    path, cfg = _written(tmp_path)
    assert _check(path, cfg)["rows"] == 9


def test_the_file_check_refuses_a_wrong_multiword_listing(tmp_path):
    def swap(t):
        names = t["listed_by"].to_pylist()
        names[t["word"].to_pylist().index("iota kappa")] = "wiktionary_english"
        return _set_col(t, "listed_by", names)
    path, cfg = _written(tmp_path, mutate=swap)
    with pytest.raises(O.OpenSubsetError):
        _check(path, cfg)


def test_the_file_check_refuses_a_list_named_twice(tmp_path):
    def dup(t):
        names = t["listed_by"].to_pylist()
        names[t["word"].to_pylist().index("beta")] = "wiktionary_english;wiktionary_english"
        return _set_col(t, "listed_by", names)
    path, cfg = _written(tmp_path, mutate=dup)
    with pytest.raises(O.OpenSubsetError):
        _check(path, cfg)


def test_the_file_check_refuses_extra_metadata(tmp_path):
    path, cfg = _written(tmp_path, extra_md={b"ceol.extra": b"x"})
    with pytest.raises(O.OpenSubsetError):
        _check(path, cfg)


def test_the_notices_check_refuses_a_missing_license_block():
    version = (O.RELEASE_DIR / "NOTICES_v1.0.md").read_text(encoding="utf-8")
    text, _ = O.notices(version)
    O.check_notices(version, text)
    block = O.verbatim_blocks(O.sections(text)["## WordNet 3.0 (Princeton University)"])[0]
    with pytest.raises(O.OpenSubsetError):
        O.check_notices(version, text.replace(block, ""))


@pytest.mark.skipif(not (O.DATA_RELEASE / f"ceol-universe-{O.VERSION}" / "universe.parquet").exists(),
                    reason="needs the release's files under data/")
def test_the_check_fails_on_an_empty_folder(tmp_path):
    assert O.main(["--check", "--out", str(tmp_path)]) == 1


def test_the_card_only_upload_refuses_without_the_owners_word_or_a_matching_confirm(monkeypatch, tmp_path):
    from research.release import upload_open_subset as U
    from safeguards import restricted
    monkeypatch.setattr(restricted, "restricted_words", lambda: set())
    good = f"{U.REPO_ID}@{U.record_sha256()}"
    for word, confirm, match in (("", good, "owner's word"),
                                 ("yes", f"{U.REPO_ID}@{'0' * 64}", "--confirm")):
        with pytest.raises(U.UploadRefused, match=match):
            U.upload_card(word, confirm, tmp_path, api=_NoHub())


def _hub_files(files: dict[str, bytes], U):
    """A hub revision's siblings for the given files' bytes."""
    import hashlib
    from types import SimpleNamespace
    out = []
    for path, data in files.items():
        lfs = SimpleNamespace(sha256=hashlib.sha256(data).hexdigest())
        out.append(SimpleNamespace(rfilename=path, lfs=lfs if path.endswith(".parquet") else None,
                                   blob_id=U.git_blob_id(data)))
    return out


PARENT, NEW = "a" * 40, "b" * 40


class _CardHub:
    """A stand-in hub for the card-only upload: main at PARENT holds
    `before`; a commit makes NEW, which holds `before` with the files sent
    and any `drift`, unless `skip` (the client found nothing to change)."""
    def __init__(self, U, before, private=False, skip=False, drift=None, answer_sha=None,
                 fail=None, oid=NEW):
        self.U, self.before, self.private = U, before, private
        self.skip, self.drift, self.answer_sha = skip, drift or {}, answer_sha
        self.fail, self.oid = fail, oid
        self.sent, self.calls = {}, []

    def whoami(self):
        return {"name": self.U.OWNER}

    def dataset_info(self, repo, revision=None, files_metadata=False):
        from types import SimpleNamespace
        if revision == "main":
            files, sha = self.before, PARENT
        else:
            files, sha = {**self.before, **self.sent, **self.drift}, self.answer_sha or revision
        return SimpleNamespace(private=self.private, sha=sha, siblings=_hub_files(files, self.U))

    def create_commit(self, repo, ops, repo_type, revision, parent_commit, commit_message):
        from types import SimpleNamespace
        self.calls.append((revision, parent_commit))
        if self.skip:
            return SimpleNamespace(oid=PARENT)
        if self.fail == "lost":
            raise ConnectionError("the answer was lost")
        for op in ops:
            self.sent[op.path_in_repo] = op.path_or_fileobj
            op._is_committed = True
        if self.fail == "unreadable":
            raise KeyError("commitOid")
        return SimpleNamespace(oid=self.oid)


@pytest.mark.skipif(not (O.default_out() / "data" / "open-lists.parquet").exists(),
                    reason="needs the built subset beside the data folder")
def test_the_card_only_upload_sends_the_card_alone_and_keeps_the_data(monkeypatch, tmp_path):
    import json as _json
    from research.release import upload_open_subset as U
    from safeguards import restricted
    monkeypatch.setattr(restricted, "restricted_words", lambda: set())
    out_dir = O.default_out()
    assert U.main(["--dry-run", "--card-only"]) == 0
    receipt = tmp_path / "card.json"
    monkeypatch.setattr(U, "CARD_RECEIPT", receipt)
    go = ("yes", f"{U.REPO_ID}@{U.record_sha256()}", out_dir)
    data = {p: (out_dir / p).read_bytes() for p in
            ("data/open-lists.parquet", "data/wordnet-wiktionary.parquet",
             "data/sample.parquet", "NOTICES.md")}
    head = {**data, ".gitattributes": b"*.parquet filter=lfs", "README.md": b"the card before"}

    # refused before any commit: data that isn't the data upload's, a card
    # already current, and an answer with no commit for main
    for hub, match in ((_CardHub(U, {**head, "NOTICES.md": b"other"}), "NOTICES.md: blob id differs"),
                       (_CardHub(U, {**head, "README.md": O.CARD_OUT.read_bytes()}), "already this card")):
        with pytest.raises(U.UploadRefused, match=match):
            U.upload_card(*go, api=hub)
        assert not hub.calls and not receipt.exists()
    nosha = _CardHub(U, head)
    nosha.dataset_info = lambda *a, **k: __import__("types").SimpleNamespace(
        private=False, sha=None, siblings=_hub_files(head, U))
    with pytest.raises(U.UploadRefused, match="names no commit"):
        U.upload_card(*go, api=nosha)
    assert not nosha.calls and not receipt.exists()

    # a client that skipped the commit is not a commit, nor is an answer
    # that names the revision checked; a lost or unreadable answer is said
    # out loud, even when stdout is closed
    skip = _CardHub(U, head, skip=True)
    with pytest.raises(U.UploadRefused, match="made no commit"):
        U.upload_card(*go, api=skip)
    assert not receipt.exists()
    with pytest.raises(U.UploadRefused, match="no new commit confirmed"):
        U.upload_card(*go, api=_CardHub(U, head, oid=PARENT))
    assert not receipt.exists()

    class Closed:
        def write(self, _):
            raise BrokenPipeError

        def flush(self):
            raise BrokenPipeError
    monkeypatch.setattr("sys.stdout", Closed())
    import io as _io
    err = _io.StringIO()
    monkeypatch.setattr("sys.stderr", err)
    for fail, match in (("lost", "outcome is unknown"), ("unreadable", "accepted the commit")):
        with pytest.raises(U.UploadRefused, match=match):
            U.upload_card(*go, api=_CardHub(U, head, fail=fail))
        assert PARENT in err.getvalue() and "before any retry" in err.getvalue()
    assert not receipt.exists()

    # the commit: the card alone, on top of the revision checked
    hub = _CardHub(U, head, private=None)
    out = U.upload_card(*go, api=hub)
    assert hub.calls == [("main", PARENT)]
    assert set(hub.sent) == {"README.md"} and hub.sent["README.md"] == O.CARD_OUT.read_bytes()
    assert out["verification"] == "verified"
    assert (out["commit"], out["parent_commit"]) == (NEW, PARENT)
    assert out["private_before"] is None and out["private_after"] is None
    assert out["unchanged"] == sorted(data)
    assert _json.loads(receipt.read_text()) == out
    assert NEW in err.getvalue()  # said on stderr, with stdout closed
    assert [p.name for p in tmp_path.iterdir()] == ["card.json"]  # no temporary file left
    assert _json.loads(U.OUT.read_text())["commit"] != NEW  # the data receipt stands

    # a revision where anything else moved, or an answer for another
    # revision, is recorded as failed
    for hub, match in ((_CardHub(U, head, drift={".gitattributes": b"changed"}), "other than the card"),
                       (_CardHub(U, head, answer_sha="c" * 40), "answered for")):
        with pytest.raises(U.UploadRefused, match="was sent"):
            U.upload_card(*go, api=hub)
        assert _json.loads(receipt.read_text())["verification"].startswith("failed")
        assert match in _json.loads(receipt.read_text())["verification"]


def test_the_card_only_upload_refuses_data_the_data_upload_did_not_send(monkeypatch, tmp_path):
    import json as _json
    from research.release import upload_open_subset as U
    receipt = _json.loads(U.OUT.read_text())
    items = [{"target": f["path"], "sha256": f["sha256"]} for f in receipt["files"]]
    assert set(U.kept_files(items)) == {f["path"] for f in receipt["files"]} - {"README.md"}
    for i, it in enumerate(items):
        if it["target"] == "README.md":
            continue
        bent = [dict(x) for x in items]
        bent[i]["sha256"] = "0" * 64
        with pytest.raises(U.UploadRefused, match="not the file the data upload sent"):
            U.kept_files(bent)
    unverified = tmp_path / "receipt.json"
    unverified.write_text(_json.dumps({**receipt, "verification": "pending"}))
    monkeypatch.setattr(U, "OUT", unverified)
    with pytest.raises(U.UploadRefused, match="not a verified upload"):
        U.kept_files(items)


@pytest.mark.parametrize("how", ["broken pipe", "closed"])
def test_the_operator_is_told_when_stdout_is_gone(how):
    """In a real process: a pipe with no reader, or a closed stdout. Every
    line, not just the first, reaches stderr, and the process exits 0."""
    import subprocess
    import sys as _sys
    code = ("import sys\n"
            "from research.release import upload_open_subset as U\n"
            "sys.stdin.read(1)\n"
            + ("sys.stdout.close()\n" if how == "closed" else "")
            + "U.say('committed ' + 'f' * 40)\n"
            + "U.say('verification verified')\n")
    p = subprocess.Popen([_sys.executable, "-c", code], cwd=O.REPO,
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    p.stdout.close()  # no reader left on stdout
    p.stdin.write(b"x")
    p.stdin.close()
    err = p.stderr.read().decode()
    assert p.wait(timeout=60) == 0, err
    assert "committed " + "f" * 40 in err and "verification verified" in err


def test_the_operator_line_survives_a_failing_null_device(monkeypatch):
    """Even when the broken stream can't be silenced, `say` never raises,
    every line reaches the other stream, and a new stream is used again."""
    import io as _io
    from research.release import upload_open_subset as U

    class Broken(_io.StringIO):
        def write(self, _):
            raise BrokenPipeError

        def fileno(self):
            return 1

    def no_null(*a, **k):
        raise OSError("no null device")
    monkeypatch.setattr(U.os, "open", no_null)
    monkeypatch.setattr(U, "_GONE", [])
    err = _io.StringIO()
    monkeypatch.setattr("sys.stdout", Broken())
    monkeypatch.setattr("sys.stderr", err)
    U.say("first")
    U.say("second")
    assert err.getvalue() == "first\nsecond\n"
    fresh = _io.StringIO()
    monkeypatch.setattr("sys.stdout", fresh)
    U.say("third")
    assert fresh.getvalue() == "third\n"
