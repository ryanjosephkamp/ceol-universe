"""The Wiktionary screens (checkpoint/screens.py): the maturity rule on two
synthetic dumps, the maintainer rule on synthetic revision histories (both
ways a page can be the maintainer's), and the migration check's measure.
Every account name here is made up."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest

from checkpoint import screens as S

ACCOUNT = "Example maintainer"
OTHER = "Someone else"


# ---------------------------------------------------------------------------
# The maturity rule
# ---------------------------------------------------------------------------

def test_six_months_is_counted_in_calendar_months():
    assert S.months_later(dt.date(2026, 8, 1), 6) == dt.date(2027, 2, 1)
    assert S.months_later(dt.date(2026, 8, 31), 6) == dt.date(2027, 2, 28)
    assert S.dump_date("20260801") == S.dump_date("2026-08-01") == dt.date(2026, 8, 1)
    with pytest.raises(S.ScreenError):
        S.dump_date("3.0")


def test_the_earlier_dump_is_the_newest_one_six_months_older():
    pins = [("20260201", "feb"), ("20260801", "aug"), ("20261101", "nov")]
    assert S.mature_dump(pins, dt.date(2027, 2, 1)) == ("20260801", "aug")
    assert S.mature_dump(pins, dt.date(2027, 1, 31)) == ("20260201", "feb")
    assert S.mature_dump(pins, dt.date(2026, 7, 1)) is None


def test_the_maturity_rule_on_two_dumps():
    earlier = {"apple", "river", "stone"}           # the dump six months before
    now = {"apple", "river", "tablet", "lantern"}    # this checkpoint's dump
    open_now = {"apple", "stone"}                     # listings open before
    admitted, pending = S.maturity(now, open_now, earlier)
    # an open listing still listed is kept; a new one in both dumps opens;
    # a new one only in this dump waits
    assert admitted == {"apple", "river"}
    assert pending == {"tablet", "lantern"}
    # an open listing is never closed by the rule: `stone` is absent from this
    # dump, so the history closes it, not the screen
    assert "stone" not in admitted | pending


def test_without_a_dump_six_months_older_every_new_entry_waits():
    admitted, pending = S.maturity({"apple", "tablet"}, {"apple"}, None)
    assert admitted == {"apple"} and pending == {"tablet"}


def test_a_pending_entry_opens_at_the_next_checkpoint_that_finds_it_mature():
    # checkpoint 1: `tablet` is new and pending
    a1, p1 = S.maturity({"apple", "tablet"}, {"apple"}, {"apple"})
    assert p1 == {"tablet"}
    # checkpoint 2: the dump six months older now lists it, so it opens
    a2, p2 = S.maturity({"apple", "tablet"}, a1, {"apple", "tablet"})
    assert "tablet" in a2 and p2 == set()


# ---------------------------------------------------------------------------
# The maintainer rule
# ---------------------------------------------------------------------------

def rev(revid: int, user: str, content: str) -> dict:
    return {"revid": revid, "timestamp": f"2026-0{revid % 9 + 1}-01T00:00:00Z",
            "user": user, "content": content}


def test_a_page_the_maintainer_created_is_his():
    revs = [rev(1, ACCOUNT, "==English==\n===Noun===\nx"),
            rev(2, OTHER, "==English==\n===Noun===\nxy")]
    hit = S.maintainer_edit(revs, {S.account_name(ACCOUNT)})
    assert hit == {"how": "created", "rev_id": 1,
                   "rev_timestamp": revs[0]["timestamp"]}


def test_a_page_whose_english_section_the_maintainer_added_is_his():
    revs = [rev(1, OTHER, "==French==\n===Noun===\nx"),
            rev(2, OTHER, "==French==\n===Noun===\nxy"),
            rev(3, ACCOUNT, "==English==\n===Noun===\ny\n==French==\nx"),
            rev(4, OTHER, "==English==\n===Noun===\ny.\n==French==\nx")]
    hit = S.maintainer_edit(revs, {S.account_name(ACCOUNT)})
    assert hit["how"] == "added_english" and hit["rev_id"] == 3


def test_a_page_the_maintainer_only_edited_is_not_his():
    revs = [rev(1, OTHER, "==English==\n===Noun===\nx"),
            rev(2, ACCOUNT, "==English==\n===Noun===\nx, fixed")]
    assert S.maintainer_edit(revs, {S.account_name(ACCOUNT)}) is None


def test_an_english_section_he_once_added_keeps_the_page_his():
    # his section was removed, and another account added one again: the
    # entry is not counted in any version (UPKEEP §12)
    revs = [rev(1, OTHER, "==French==\nx"),
            rev(2, ACCOUNT, "==English==\ny\n==French==\nx"),
            rev(3, OTHER, "==French==\nx"),
            rev(4, OTHER, "==English==\nz\n==French==\nx"),
            rev(5, ACCOUNT, "==French==\nx")]
    hit = S.maintainer_edit(revs, {S.account_name(ACCOUNT)}, up_to=4)
    assert hit["how"] == "added_english" and hit["rev_id"] == 2
    # before his edit, the page is not his
    assert S.maintainer_edit(revs, {S.account_name(ACCOUNT)}, up_to=1) is None


def test_account_names_compare_as_the_wiki_stores_them():
    assert S.account_name("example_maintainer") == "Example maintainer"
    revs = [rev(1, "Example maintainer", "==English==\nx")]
    assert S.maintainer_edit(revs, {S.account_name("example_maintainer")})


class FakeApi:
    """The MediaWiki API's answers for two pages, by request."""

    def __init__(self, contribs: list[int], histories: dict[int, list[dict]]):
        self.contribs, self.histories, self.asked = contribs, histories, []

    def get_text(self, url: str) -> str:
        from urllib.parse import parse_qs, urlparse
        self.asked.append(url)
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        if q.get("list") == "usercontribs":
            return json.dumps({"query": {"usercontribs": [
                {"pageid": p} for p in self.contribs]}})
        pid = int(q["pageids"])
        revs = [{"revid": r["revid"], "timestamp": r["timestamp"],
                 "user": r["user"],
                 "slots": {"main": {"content": r["content"]}}}
                for r in self.histories[pid] if r["revid"] <= int(q["rvendid"])]
        return json.dumps({"query": {"pages": [{"pageid": pid,
                                                "revisions": revs}]}})


def test_the_maintainer_s_pages_from_his_contributions_and_the_tracker():
    pages = [S.Page("apple", "apple", 1, 0, 2, "t"),
             S.Page("river", "river", 2, 0, 4, "t"),
             S.Page("stone", "stone", 3, 0, 5, "t"),
             S.Page("lantern", "lantern", 4, 0, 6, "t")]
    api = FakeApi(contribs=[1, 2, 99], histories={
        1: [rev(1, ACCOUNT, "==English==\nx"), rev(2, OTHER, "==English==\nxy")],
        2: [rev(3, OTHER, "==English==\nx"), rev(4, ACCOUNT, "==English==\nx.")],
    })
    found = S.maintainer_pages(pages, {S.account_name(ACCOUNT)}, {"lantern"}, api)
    assert found == {1: {"how": "created", "rev_id": 1,
                         "rev_timestamp": rev(1, "", "")["timestamp"]},
                     4: {"how": "tracker", "rev_id": 6, "rev_timestamp": "t"}}
    # a page outside the dump's English pages is never fetched
    assert not any("pageids=99" in u for u in api.asked)


def test_the_maintainer_file_is_read_without_printing_a_name(tmp_path, capsys):
    (tmp_path / "maintainer_accounts.toml").write_text(
        'rule = "exclude"\n[[account]]\nwiki = "en.wiktionary.org"\n'
        f'username = "{ACCOUNT}"\n')
    (tmp_path / "maintainer_tracker.tsv").write_text("# title\nlantern\n")
    rule, accounts, tracker = S.load_maintainer(tmp_path)
    assert rule == "exclude" and accounts == {ACCOUNT} and tracker == {"lantern"}
    assert ACCOUNT not in capsys.readouterr().out
    for rule in ("count", "flag"):
        (tmp_path / "maintainer_accounts.toml").write_text(f'rule = "{rule}"\n')
        with pytest.raises(S.ScreenError):
            S.load_maintainer(tmp_path)


# ---------------------------------------------------------------------------
# The screened sets, and the migration check
# ---------------------------------------------------------------------------

def test_the_screened_sets_drop_only_the_screened_keys(tmp_path):
    from test_checkpoint_extraction import PAGES, dump
    from ceol.ingest import wiktionary_english as W
    src, out = tmp_path / "src", tmp_path / "out"
    src.mkdir(), out.mkdir()
    W.run(dump=dump(tmp_path / "d.xml.bz2", PAGES), out_dir=src,
          url="https://example.invalid/d", log=lambda *_: None)
    keep = S.english_keys(src) - {"tablet"}
    S.write_screened(src, out, keep, {"maturity": {"pending": 1}})
    assert S.english_keys(out) == {"apple", "river", "ice cream"}
    assert S.read_set(out / "wiktionary_english_nouns.txt") == {"apple"}
    assert {p.key for p in S.read_pages(out / "wiktionary_english_pages.tsv")} == \
        {"apple", "river", "ice cream"}
    meta = json.loads((out / "wiktionary_english.meta.json").read_text())
    assert meta["screens"] == {"maturity": {"pending": 1}}
    assert meta["english_entries_all"] == 2
    # nothing dropped: the files are the extraction's own
    same = tmp_path / "same"
    same.mkdir()
    S.write_screened(src, same, S.english_keys(src), {})
    for name in ("wiktionary_english_all.txt", "wiktionary_english.txt",
                 "wiktionary_english_pages.tsv", "wiktionary_english.meta.json"):
        assert (same / name).read_bytes() == (src / name).read_bytes(), name


def test_the_migration_check_s_tolerance():
    a = {f"w{i}" for i in range(20000)}
    assert S.migration_difference(a, a)["within_tolerance"]
    assert S.migration_difference(a, a - {"w1"})["within_tolerance"]
    assert not S.migration_difference(a, a - {"w1", "w2", "w3"})["within_tolerance"]


def test_an_api_error_stops_the_maintainer_screen():
    class Refusing:
        def get_text(self, url):
            return json.dumps({"error": {"code": "ratelimited"}})
    pages = [S.Page("apple", "apple", 1, 0, 2, "t")]
    with pytest.raises(S.ScreenError, match="cannot be trusted"):
        S.maintainer_pages(pages, {ACCOUNT}, set(), Refusing())


class Answers:
    """The API's answer to every revisions request, given whole."""

    def __init__(self, pages):
        self.pages = pages

    def get_text(self, url):
        if "usercontribs" in url:
            return json.dumps({"query": {"usercontribs": [{"pageid": 1}]}})
        return json.dumps({"query": {"pages": self.pages}})


@pytest.mark.parametrize("pages, message", [
    ([{"pageid": 1, "missing": True}], "no such page"),
    ([], "no page"),
    ([{"pageid": 1, "revisions": [
        {"revid": 2, "timestamp": "t", "userhidden": True,
         "slots": {"main": {"content": "==English==\nx"}}}]}], "not available"),
    ([{"pageid": 1, "revisions": [
        {"revid": 2, "timestamp": "t", "user": OTHER,
         "slots": {"main": {"texthidden": True}}}]}], "not available"),
    ([{"pageid": 1, "revisions": [
        {"revid": 1, "timestamp": "t", "user": OTHER,
         "slots": {"main": {"content": "==English==\nx"}}}]}], "does not reach"),
])
def test_a_history_the_api_cannot_give_whole_stops_the_screen(pages, message):
    # an absent page, a hidden author or text, or a history short of the
    # dump's revision is never read as "not his"
    dump_pages = [S.Page("apple", "apple", 1, 0, 2, "t")]
    with pytest.raises(S.ScreenError, match=message):
        S.maintainer_pages(dump_pages, {S.account_name(ACCOUNT)}, set(),
                           Answers(pages))


@pytest.mark.parametrize("answer, user, message", [
    ({"query": {}}, None, "no contribution list"),
    ({"query": {"usercontribs": []}}, {"name": "X", "missing": True},
     "not registered"),
    ({"query": {"usercontribs": []}}, {"name": "X", "invalid": True},
     "not registered"),
    ({"query": {"usercontribs": []}}, {"userid": 5, "editcount": 3},
     "has edits"),
    ({"query": {"usercontribs": []}}, {"userid": 5}, "no edit count"),
    ({"query": {"usercontribs": []}}, {"userid": None, "editcount": 0},
     "not registered"),
])
def test_an_answer_without_contributions_stops_the_screen(answer, user, message):
    class Api:
        def get_text(self, url):
            if "list=users" in url:
                return json.dumps({"query": {"users": [user]}})
            return json.dumps(answer)
    pages = [S.Page("apple", "apple", 1, 0, 2, "t")]
    with pytest.raises(S.ScreenError, match=message):
        S.maintainer_pages(pages, {S.account_name(ACCOUNT)}, set(), Api())


def test_a_registered_account_with_no_edits_has_no_pages():
    # the maintainer decided to make no entries: his account is registered
    # and has an edit count of 0, so no page is his
    class Api:
        def get_text(self, url):
            if "list=users" in url:
                return json.dumps({"query": {"users": [
                    {"userid": 5, "name": "X", "editcount": 0}]}})
            return json.dumps({"query": {"usercontribs": []}})
    pages = [S.Page("apple", "apple", 1, 0, 2, "t")]
    assert S.maintainer_pages(pages, {S.account_name(ACCOUNT)}, set(),
                              Api()) == {}


def test_an_extraction_counts_only_while_its_stamp_holds(tmp_path):
    import hashlib
    folder = tmp_path / "wiktionary-20260201"
    folder.mkdir()
    (folder / "wiktionary_english_all.txt").write_text("apple\n")
    assert not S._whole(folder)                        # no stamp
    (folder / S.COMPLETE).write_text(json.dumps({
        "wiktionary_english_all.txt": hashlib.sha256(b"apple\n").hexdigest()}))
    assert S._whole(folder)
    (folder / "wiktionary_english_all.txt").unlink()   # a file lost
    assert not S._whole(folder)


def test_an_earlier_dump_s_extraction_records_its_pin_s_retrieval_date():
    import datetime as dt
    from ceol.ingest import common
    from checkpoint.screens import _retrieved_on
    before = dict(common.RETRIEVED)
    with _retrieved_on(dt.date(2026, 3, 2)):
        assert common.RETRIEVED["wiktionary_english"] == "2026-03-02"
    assert common.RETRIEVED == before


def test_contributions_are_asked_in_every_namespace():
    # a page moved out of namespace 0 since the dump is filed under its
    # namespace now; asking for namespace 0 only would miss it
    class Api:
        asked: list[str] = []

        def get_text(self, url):
            self.asked.append(url)
            return json.dumps({"query": {"usercontribs": [{"pageid": 7}]}})
    api = Api()
    assert S.contributed_pages(api, "someone") == {7}
    assert all("ucnamespace" not in url for url in api.asked)
