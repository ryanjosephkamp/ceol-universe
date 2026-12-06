"""The English Wiktionary extraction (ceol/ingest/wiktionary_english.py) on
small synthetic dumps: English-first pages, other namespaces, capitalized
titles, the pages file, a split File Export, and an input it never deletes."""

from __future__ import annotations

import bz2
import hashlib
from pathlib import Path

import pytest

from ceol.ingest import wiktionary_english as W


def page(title: str, text: str, *, ns: int = 0, page_id: int = 1,
         rev_id: int = 100, ts: str = "2026-07-01T00:00:00Z",
         first_line: bool = False) -> str:
    """One <page> as the dumps write it; `first_line` puts the wikitext's
    first line on the <text> tag's line, as an English-first page does."""
    body = text if first_line else "\n" + text
    return (f"  <page>\n    <title>{title}</title>\n    <ns>{ns}</ns>\n"
            f"    <id>{page_id}</id>\n    <revision>\n      <id>{rev_id}</id>\n"
            f"      <parentid>{rev_id - 1}</parentid>\n"
            f"      <timestamp>{ts}</timestamp>\n"
            f"      <contributor>\n        <username>Someone</username>\n"
            f"        <id>4242</id>\n      </contributor>\n"
            f'      <text bytes="1" xml:space="preserve">{body}</text>\n'
            f"    </revision>\n  </page>\n")


def dump(path: Path, pages: list[str]) -> Path:
    xml = "<mediawiki>\n" + "".join(pages) + "</mediawiki>\n"
    path.write_bytes(bz2.compress(xml.encode("utf-8")))
    return path


PAGES = [
    page("apple", "==English==\n===Noun===\nA fruit.", page_id=11, rev_id=111),
    # the language heading on the <text> tag's own line
    page("river", "==English==\n===Verb===\nTo flow.", page_id=12, rev_id=112,
         first_line=True),
    # English after another language; its Noun heading counts, the other's not
    page("tablet", "==French==\n===Noun===\nx\n==English==\n===Noun===\ny",
         page_id=13, rev_id=113),
    page("chanson", "==French==\n===Noun===\nA song.", page_id=14, rev_id=114),
    # a capitalized title is another page, never folded onto a lowercase one
    page("Paris", "==English==\n===Proper noun===\nA city.", page_id=15),
    # other namespaces never count, lowercase title or not
    page("apple", "==English==\nTalk.", ns=1, page_id=16),
    page("template:fruit", "==English==\n===Noun===\nx", ns=10, page_id=17),
    page("ice cream", "==English==\n===Noun===\nA dessert.", page_id=18,
         rev_id=118),
]


def test_the_extraction_finds_english_entries_in_namespace_zero_only(tmp_path):
    ex = W.extract([dump(tmp_path / "d.xml.bz2", PAGES)], log=lambda *_: None)
    assert ex.pages_scanned == len(PAGES)
    assert ex.english_single == {"apple", "river", "tablet"}
    assert ex.english_spaced == {"ice cream"}
    assert ex.nouns_single == {"apple", "tablet"}
    rows = {r[0]: r for r in ex.pages}
    assert rows["apple"] == ("apple", "apple", 11, 0, 111, "2026-07-01T00:00:00Z")
    assert rows["river"][2:5] == (12, 0, 112)
    assert set(rows) == {"apple", "river", "tablet", "ice cream"}


def test_the_writer_keeps_the_census_files_and_adds_the_pages_file(tmp_path):
    d = dump(tmp_path / "d.xml.bz2", PAGES)
    out = tmp_path / "out"
    out.mkdir()
    meta = W.run(dump=d, out_dir=out, url="https://example.invalid/d",
                 log=lambda *_: None)
    assert meta["english_entries_all"] == 3
    assert (out / "wiktionary_english_all.txt").read_text() == "apple\nriver\ntablet\n"
    assert (out / "wiktionary_english_spaced.txt").read_text() == "ice cream\n"
    lines = (out / "wiktionary_english_pages.tsv").read_text().splitlines()
    assert lines[0] == W.PAGES_HEADER.rstrip("\n")
    assert len(lines) == 5
    assert d.exists()                     # the input is never deleted


def test_a_dump_whose_sha256_is_not_the_pin_is_refused(tmp_path):
    d = dump(tmp_path / "d.xml.bz2", PAGES)
    with pytest.raises(W.InputError, match="refusing"):
        W.run(dump=d, out_dir=tmp_path, pin="0" * 64, log=lambda *_: None)


def _export(folder: Path, parts: dict[str, list[str]], *, sums: dict | None = None):
    folder.mkdir(parents=True, exist_ok=True)
    lines = []
    for name, pages in parts.items():
        path = dump(folder / name, pages)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        lines.append(f"{(sums or {}).get(name, digest)}  {name}")
    (folder / "SHA256SUMS").write_text("\n".join(lines) + "\n")
    return folder / "SHA256SUMS"


def test_a_split_file_export_reads_like_the_single_file(tmp_path):
    single = W.extract([dump(tmp_path / "d.xml.bz2", PAGES)], log=lambda *_: None)
    # listed out of order in SHA256SUMS: read in page-id order all the same
    sums = _export(tmp_path / "export", {
        "enwiktionary-2027-01-01-p15p18.xml.bz2": PAGES[4:],
        "enwiktionary-2027-01-01-p11p14.xml.bz2": PAGES[:4]})
    parts = W.export_parts(sums)
    assert [p.name for p in parts] == ["enwiktionary-2027-01-01-p11p14.xml.bz2",
                                       "enwiktionary-2027-01-01-p15p18.xml.bz2"]
    split = W.extract(parts, log=lambda *_: None)
    assert split.english == single.english and split.nouns == single.nouns
    assert split.pages == single.pages


def test_a_file_export_part_that_is_not_its_listed_bytes_is_refused(tmp_path):
    sums = _export(tmp_path / "export",
                   {"enwiktionary-2027-01-01-p11p14.xml.bz2": PAGES[:4]},
                   sums={"enwiktionary-2027-01-01-p11p14.xml.bz2": "0" * 64})
    with pytest.raises(W.InputError, match="refusing"):
        W.export_parts(sums)


def test_a_file_export_with_overlapping_or_unlisted_parts_is_refused(tmp_path):
    sums = _export(tmp_path / "a", {
        "enwiktionary-2027-01-01-p11p14.xml.bz2": PAGES[:4],
        "enwiktionary-2027-01-01-p14p18.xml.bz2": PAGES[4:]})
    with pytest.raises(W.InputError, match="overlap"):
        W.export_parts(sums)
    sums = _export(tmp_path / "b", {
        "enwiktionary-2027-01-01-p11p14.xml.bz2": PAGES[:4]})
    dump(tmp_path / "b" / "enwiktionary-2027-01-01-p15p18.xml.bz2", PAGES[4:])
    with pytest.raises(W.InputError, match="not in SHA256SUMS"):
        W.export_parts(sums)


def test_two_extractions_of_one_input_write_the_same_bytes(tmp_path):
    d = dump(tmp_path / "d.xml.bz2", PAGES)
    outs = []
    for name in ("one", "two"):
        out = tmp_path / name
        out.mkdir()
        W.run(dump=d, out_dir=out, url="https://example.invalid/d",
              log=lambda *_: None)
        outs.append({p.name: p.read_bytes() for p in sorted(out.iterdir())})
    assert outs[0] == outs[1]
