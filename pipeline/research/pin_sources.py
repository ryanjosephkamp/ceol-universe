"""The versions of the sources a build reads.

A new checkpoint (pipeline/checkpoint/, step 4) writes `pin_sources.json`
into the data folder of its workspace: its cut date and each published
source's version, release date, retrieval date, and files, as the cut read
them. The builds that name a source's version (the release's NOTICES and
attribution, the open subset's documents) or a build date (the features
record) read it from there, and the evidence build reads from its presence
that the rows are a previous pin's, measured again.

Without that file (a build in a checkout, or the reproduction of the pin of
November 14, 2026) every value is the registry's pin of that pin, which the
committed records describe.

    python3 -m research.pin_sources          print the record a build reads
"""

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

PIPELINE = Path(__file__).resolve().parents[1]
RECORD = PIPELINE / "data" / "pin_sources.json"

#: the pin the committed records describe
PIN_DATE = dt.date(2026, 11, 14)

MONTHS = ("January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December")


def _registry_record() -> dict:
    """The published sources' pins on PIN_DATE, from the public registry."""
    from checkpoint.registry import load
    sources = {}
    for source in load(private_dir=None):
        if source.withheld:
            continue
        pin = source.pin_on(PIN_DATE)
        if pin is None:
            continue
        sources[source.id] = {
            "version": pin.version,
            "release_date": pin.release_date.isoformat()
            if pin.release_date else None,
            "retrieved": pin.retrieved.isoformat(),
            "files": [{"name": f.name, "sha256": f.sha256, "role": f.role}
                      for f in pin.files]}
    return {"checkpoint": None, "sources": sources}


def record(path: Path | None = None) -> dict:
    """The record a build reads: a checkpoint's, else the registry's pins
    of the pin of November 14, 2026."""
    path = RECORD if path is None else Path(path)
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return _registry_record()


def checkpoint(path: Path | None = None) -> dt.date | None:
    """The cut date of the checkpoint this build is part of, or None."""
    cut = record(path).get("checkpoint")
    return dt.date.fromisoformat(cut) if cut else None


def source(source_id: str, path: Path | None = None) -> dict:
    sources = record(path)["sources"]
    if source_id not in sources:
        raise KeyError(f"the pin's record names no version of {source_id}")
    return sources[source_id]


def version(source_id: str, path: Path | None = None) -> str:
    return source(source_id, path)["version"]


def pinned_file(source_id: str, role: str | None = None,
                path: Path | None = None) -> dict:
    """One of a source's files: the one with `role`, else its only file."""
    files = [f for f in source(source_id, path).get("files", [])
             if role is None or f.get("role") == role]
    if len(files) != 1:
        raise KeyError(f"{source_id}: the pin's record names "
                       f"{len(files)} files{' of role ' + role if role else ''}")
    return files[0]


def us_date(day: dt.date) -> str:
    """`August 1, 2026`."""
    return f"{MONTHS[day.month - 1]} {day.day}, {day.year}"


def month_year(day: dt.date) -> str:
    """`August 2026`."""
    return f"{MONTHS[day.month - 1]} {day.year}"


def _run_date(source_id: str, value: str) -> dt.date:
    digits = value.replace("-", "")
    if len(digits) != 8 or not digits.isdigit():
        raise ValueError(f"{source_id}: version {digits!r} is not a run date")
    return dt.date(int(digits[:4]), int(digits[4:6]), int(digits[6:]))


def run_date(source_id: str = "wiktionary_english",
             path: Path | None = None) -> dt.date:
    """The date of the Wikimedia run a Wiktionary source's version names:
    `20260801` or `2026-08-01`."""
    return _run_date(source_id, version(source_id, path))


def wiktionary_dump(path: Path | None = None) -> dict:
    """The pages-articles dump the English Wiktionary's single-word fields
    were read from. A MediaWiki Content File Export (its parts and their
    SHA256SUMS) is refused: the documents name a pages-articles dump, and
    their wording for an export is a person's to write."""
    files = source("wiktionary_english", path).get("files", [])
    if any(f.get("role") in ("sha256sums", "part") for f in files):
        raise ValueError("the English Wiktionary input is a Content File "
                         "Export; the documents name a pages-articles dump, "
                         "and their wording for an export is a person's")
    return pinned_file("wiktionary_english", path=path)


def spaced_rows(path: Path | None = None) -> dict:
    """The Wiktionary run the spaced rows' listing was derived from, and
    its dump's sha256. A checkpoint keeps the previous pin's spaced rows, so
    it records that pin's run (`spaced_rows`); otherwise it is the run the
    single-word fields read."""
    src = source("wiktionary_english", path)
    if "spaced_rows" in src:
        return src["spaced_rows"]
    return {"version": src["version"],
            "sha256": wiktionary_dump(path)["sha256"]}


def spaced_run_date(path: Path | None = None) -> dt.date:
    return _run_date("wiktionary_english", spaced_rows(path)["version"])


def main() -> int:
    print(json.dumps(record(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
