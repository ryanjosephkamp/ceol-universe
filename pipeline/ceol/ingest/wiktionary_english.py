"""
Wiktionary with the `== English ==` confirmation, under the CEOL grammar —
plus a Noun-heading capture that feeds the C1 possessive sizing.

Port of the EOL's research/ingest/wiktionary_english.py with these changes:

1. normalize() is the CEOL grammar, so hyphenated, accented and apostrophe
   titles now survive instead of dying at `^[a-z]+$`.
2. The case-sensitivity convention (EOL D-031) is enforced explicitly:
   already-lowercase titles only, checked BEFORE normalization — `Café`
   must not fold onto `café`'s page identity.
3. While inside a page's English section, `===Noun===` / `====Noun====`
   headings are recorded. `===Proper noun===` deliberately does not match.
   The noun set sizes the possessive class for the C1 gate.
4. Namespace 0 is required explicitly (`<ns>0</ns>`), not inferred from a
   lowercase title.
5. Each English entry's page id, current revision id, and revision
   timestamp are recorded (`wiktionary_english_pages.tsv`), for the
   checkpoint's maturity and maintainer screens.
6. One parser reads either input: the single pages-articles file, or a
   MediaWiki Content File Export's files, read in page-id order, each
   checked against the export's SHA256SUMS first.
7. The input is never deleted: the checkpoint's archive step owns it.

The census sets (`wiktionary_english.txt`, `_all.txt`, `_nouns.txt`, and
the meta) are single-token, as the census always measured them; the spaced
English entries the extended grammar admits go to
`wiktionary_english_spaced.txt`, and the pages file lists both.

The heading regexes carry the EOL's hard-won `(?:^|>)` prefix: a page whose
wikitext begins with its language heading puts `==English==` on the same
line as the `<text ...>` tag, and a line-start-only match silently loses
every English-first page (caught live EOL-side at a third of the expected
count).

Run:  python -m ceol.ingest.wiktionary_english
      python -m ceol.ingest.wiktionary_english --input DUMP --out DIR
      python -m ceol.ingest.wiktionary_english --file-export SHA256SUMS --out DIR
"""

from __future__ import annotations

import argparse
import bz2
import hashlib
import re
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from ceol.grammar import SPACE, normalize

from .common import DERIVED_DIR, RAW_DIR, SourceCensus, sha256_file, write_derived
from .census_sources import PINS

DUMP = RAW_DIR / "enwiktionary-20260804-pages-articles.xml.bz2"

TITLE = re.compile(r"<title>([^<]*)</title>")
NS = re.compile(r"<ns>(-?\d+)</ns>")
ID = re.compile(r"<id>(\d+)</id>")
TIMESTAMP = re.compile(r"<timestamp>([^<]+)</timestamp>")
ENGLISH = re.compile(r"(?:^|>)==\s*English\s*==\s*$")
LANG_L2 = re.compile(r"(?:^|>)==[^=]")          # any level-2 heading
NOUN = re.compile(r"(?:^|>)={3,4}\s*Noun\s*={3,4}\s*$")

#: a File Export part: enwiktionary-2026-11-01-p6p12889643.xml.bz2
EXPORT_PART = re.compile(r".*-p(\d+)p(\d+)\.xml\.bz2$")

PAGES_HEADER = "key\ttitle\tpage_id\tns\trev_id\trev_timestamp\n"


class InputError(RuntimeError):
    pass


@dataclass
class Extraction:
    """What one pass over the input finds."""
    pages_scanned: int = 0
    english: set[str] = field(default_factory=set)    # every grammar-valid key
    nouns: set[str] = field(default_factory=set)
    #: (key, title, page id, ns, revision id, revision timestamp), one per page
    pages: list[tuple[str, str, int, int, int, str]] = field(default_factory=list)

    @property
    def english_single(self) -> set[str]:
        return {k for k in self.english if SPACE not in k}

    @property
    def english_spaced(self) -> set[str]:
        return {k for k in self.english if SPACE in k}

    @property
    def nouns_single(self) -> set[str]:
        return {k for k in self.nouns if SPACE not in k}


def read_sha256sums(path: Path) -> dict[str, str]:
    """name -> sha256, from a SHA256SUMS file (`<hex>  <name>` lines)."""
    out = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        digest, _, name = line.partition("  ")
        name = name.lstrip("*")
        if len(digest) != 64 or not name:
            raise InputError(f"{path}: not a SHA256SUMS line: {line[:80]!r}")
        out[name] = digest
    return out


def export_parts(sha256sums: Path) -> list[Path]:
    """A File Export's parts, beside its SHA256SUMS, in page-id order, each
    checked against it. Every listed part must be there, and no other part."""
    sums = read_sha256sums(sha256sums)
    folder = Path(sha256sums).parent
    parts = []
    for name in sums:
        m = EXPORT_PART.match(name)
        if not m:
            raise InputError(f"{name}: not a File Export part name")
        parts.append((int(m.group(1)), int(m.group(2)), folder / name))
    present = {p.name for p in folder.glob("*.xml.bz2")}
    extra = present - set(sums)
    if extra:
        raise InputError(f"parts not in SHA256SUMS: {sorted(extra)}")
    parts.sort()
    for (first, last, path), nxt in zip(parts, parts[1:]):
        if nxt[0] <= last:
            raise InputError(f"{path.name} and {nxt[2].name} overlap in page ids")
    for _, _, path in parts:
        if not path.exists():
            raise InputError(f"{path.name} is listed in SHA256SUMS but absent")
        got = sha256_file(path)
        if got != sums[path.name]:
            raise InputError(f"{path.name}: sha256 {got} != SHA256SUMS "
                             f"{sums[path.name]}; refusing to read it")
    return [p for _, _, p in parts]


def extract(paths: list[Path], log=print) -> Extraction:
    """One pass over the input files, in the order given."""
    out = Extraction()
    title = ""
    title_key: str | None = None    # grammar-valid lowercase title
    cur_key: str | None = None      # set once the page is known to be ns 0
    ns: int | None = None
    page_id: int | None = None
    rev_id: int | None = None
    rev_ts: str | None = None
    in_revision = in_contributor = False
    in_english = False
    recorded = False
    t0 = time.time()

    for path in paths:
        with bz2.open(path, "rt", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if "<" in line:
                    if "<title>" in line:
                        out.pages_scanned += 1
                        if out.pages_scanned % 1_000_000 == 0:
                            log(f"[wikt-en] {out.pages_scanned:,} pages, "
                                f"{len(out.english):,} English entries, "
                                f"{time.time() - t0:,.0f}s")
                        title, title_key, cur_key = "", None, None
                        ns = page_id = rev_id = rev_ts = None
                        in_revision = in_contributor = in_english = False
                        recorded = False
                        m = TITLE.search(line)
                        if m:
                            t = unicodedata.normalize("NFC", m.group(1))
                            if t == t.lower():          # case-sensitive convention
                                title = t
                                title_key = normalize(t)
                        continue
                    if ns is None and "<ns>" in line:
                        m = NS.search(line)
                        if m:
                            ns = int(m.group(1))
                            if ns == 0:
                                cur_key = title_key
                    elif "<revision>" in line:
                        in_revision = True
                    elif "</revision>" in line:
                        in_revision = False
                    elif "<contributor>" in line:
                        in_contributor = True
                    elif "</contributor>" in line:
                        in_contributor = False
                    elif "<id>" in line and not in_contributor:
                        m = ID.search(line)
                        if m:
                            if not in_revision and page_id is None:
                                page_id = int(m.group(1))
                            elif in_revision and rev_id is None:
                                rev_id = int(m.group(1))
                    elif in_revision and rev_ts is None and "<timestamp>" in line:
                        m = TIMESTAMP.search(line)
                        if m:
                            rev_ts = m.group(1)
                if cur_key is not None and "==" in line:
                    stripped = line.rstrip("\n")
                    if "English" in stripped and ENGLISH.search(stripped):
                        out.english.add(cur_key)
                        if not recorded:
                            out.pages.append((cur_key, title, page_id or 0,
                                              ns, rev_id or 0, rev_ts or ""))
                            recorded = True
                        in_english = True
                    elif in_english:
                        if NOUN.search(stripped):
                            out.nouns.add(cur_key)
                        elif LANG_L2.search(stripped) \
                                and not ENGLISH.search(stripped):
                            in_english = False
    return out


def write(ex: Extraction, out_dir: Path, *, artifact_sha256: str, url: str,
          input_meta: dict | None = None, screens: dict | None = None) -> dict:
    """The census sets and meta (byte-identical in form to the C4 ingest's),
    and the spaced set and the pages file beside them. `screens` records the
    checkpoint's Wiktionary screens in the meta, where they were applied."""
    out_dir = Path(out_dir)
    single = ex.english_single
    census = SourceCensus("wiktionary_english")
    for key in sorted(single):
        census.add(key)
    meta = {**census.stats(), "artifact_sha256": artifact_sha256, "url": url,
            "pages_scanned": ex.pages_scanned,
            "english_entries_all": len(single),
            "english_nouns_all": len(ex.nouns_single)}
    if input_meta:
        meta["input"] = input_meta
    if screens:
        meta["screens"] = screens
        # the full list's sha256, which the evidence build holds it to (the
        # pin's is in the space census record)
        meta["english_all_sha256"] = hashlib.sha256("".join(
            w + "\n" for w in sorted(single)).encode("utf-8")).hexdigest()
    meta = write_derived("wiktionary_english", census.words, meta=meta,
                         out_dir=out_dir)
    for name, words in (("wiktionary_english_all.txt", single),
                        ("wiktionary_english_nouns.txt", ex.nouns_single),
                        ("wiktionary_english_spaced.txt", ex.english_spaced)):
        with open(out_dir / name, "w", encoding="utf-8") as f:
            for w in sorted(words):
                f.write(w + "\n")
    with open(out_dir / "wiktionary_english_pages.tsv", "w",
              encoding="utf-8") as f:
        f.write(PAGES_HEADER)
        for key, title, pid, ns, rid, ts in sorted(ex.pages,
                                                    key=lambda r: (r[0], r[2])):
            f.write(f"{key}\t{title}\t{pid}\t{ns}\t{rid}\t{ts}\n")
    return meta


def run(*, dump: Path | None = None, sha256sums: Path | None = None,
        out_dir: Path = DERIVED_DIR, pin: str | None = None,
        url: str | None = None, log=print) -> dict:
    """Extract from a pages-articles file (held to `pin` where given) or a
    File Export (held to its SHA256SUMS). The input is never deleted."""
    if (dump is None) == (sha256sums is None):
        raise InputError("give exactly one input: a dump or a File Export")
    if dump is not None:
        if not Path(dump).exists():
            raise InputError(f"{dump} not present")
        sha = sha256_file(dump)
        if pin is not None and sha != pin:
            raise InputError(f"sha256 {sha} != pin {pin}; refusing to ingest")
        log(f"[wikt-en] artifact sha256: {sha}")
        paths, input_meta = [Path(dump)], None
    else:
        paths = export_parts(sha256sums)
        sha = sha256_file(sha256sums)
        input_meta = {"kind": "file_export",
                      "parts": [p.name for p in paths],
                      "sha256sums_sha256": sha}
        log(f"[wikt-en] File Export: {len(paths)} part(s), each checked")
    t0 = time.time()
    ex = extract(paths, log=log)
    meta = write(ex, out_dir, artifact_sha256=sha,
                 url=url or PINS["wiktionary_english"][0],
                 input_meta=input_meta)
    log(f"[wikt-en] DONE: {meta['english_entries_all']:,} English entries "
        f"({meta['record_count']:,} exception-class, "
        f"{meta['english_nouns_all']:,} nouns, "
        f"{len(ex.english_spaced):,} spaced) from {ex.pages_scanned:,} pages "
        f"in {time.time() - t0:,.0f}s")
    return meta


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m ceol.ingest.wiktionary_english")
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--input", type=Path, help="a pages-articles .xml.bz2")
    src.add_argument("--file-export", type=Path,
                     help="a File Export's SHA256SUMS, beside its parts")
    ap.add_argument("--out", type=Path, default=DERIVED_DIR)
    ap.add_argument("--pin", help="the sha256 the pages-articles file must have")
    args = ap.parse_args(argv)
    url, pin, _ = PINS["wiktionary_english"]
    try:
        if args.file_export:
            run(sha256sums=args.file_export, out_dir=args.out)
        else:
            run(dump=args.input or DUMP, out_dir=args.out,
                pin=args.pin or (pin if args.input is None else None))
    except InputError as e:
        print(f"[wikt-en] {e}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
