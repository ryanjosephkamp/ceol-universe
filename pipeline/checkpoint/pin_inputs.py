"""What a checkpoint's builds read, besides the sources' own files: the
previous pin's frozen layers, the private folder, and a stand-in for the
English OpenList's checkout.

**The previous pin** (`--previous-pin`, `CEOL_PREVIOUS_PIN`) is the data
folder of the pin the checkpoint extends. Its layers that no source
re-measures are carried into the checkpoint's data folder: the archival v1
universe and the OpenList's lists at the pinned revision (the rows), the
OpenList's intake layer, the Google Books aggregate (a frozen corpus,
streamed once), the lexicon ledger, and the census audit's files. The layers
a checkpoint rebuilds are listed in REBUILT and never carried.

**The OpenList stand-in** (`inputs/english-openlist/`) links every entry of
the OpenList's checkout (`CEOL_EOL_REPO`), read-only, except its derived word
lists and their metas, which are the checkpoint's own derivations from the
archived raw files. The evidence build reads them there.
"""

from __future__ import annotations

import os
from pathlib import Path

from .workspace import place, place_tree

#: carried from the previous pin, relative to its data folder
CARRIED = (
    "archival", "eol", "lexdev", "DATA_SOURCES.csv",
    "exceptions.parquet", "merged.parquet", "posteriors.parquet",
    "s4_posterior.npy", "s5_posterior.npy", "s6_posterior.npy",
    "cache/provenance", "cache/gb", "cache/audit",
    "cache/derived/google_books_1grams_ceol.parquet",
    "cache/derived/google_books_ceol.meta.json",
)

#: rebuilt by a checkpoint; never carried
REBUILT = ("universe.parquet", "universe_v2.parquet", "evidence.parquet",
           "features.parquet", "universe_v2_provenance.parquet",
           "eol_valid_model_basis.parquet", "release")

#: the OpenList's derived lists a checkpoint derives itself
OWN_LISTS = ("enable1", "nwl2023", "csw21", "sowpods_legacy")


def carry_previous_pin(previous: Path, data: Path) -> list[str]:
    """Clone the previous pin's carried layers into `data`."""
    carried = []
    for rel in CARRIED:
        src = Path(previous) / rel
        if not src.exists():
            continue
        if src.is_dir():
            place_tree(src, Path(data) / rel)
        else:
            place(src, Path(data) / rel)
        carried.append(rel)
    return carried


def _link_children(src: Path, dest: Path, skip: str) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for child in sorted(src.iterdir()):
        if child.name == skip:
            continue
        link = dest / child.name
        if link.is_symlink() or link.exists():
            continue
        os.symlink(child, link)


def openlist_stand_in(eol_repo: Path, dest: Path) -> Path:
    """Links to the OpenList checkout, with a real folder at
    `.cache/sources/derived/` holding links to its derived files except the
    lists this checkpoint derives and their metas, which `derive.py` writes
    there."""
    eol_repo, dest = Path(eol_repo), Path(dest)
    if not eol_repo.is_dir():
        raise FileNotFoundError(f"{eol_repo}: the OpenList checkout "
                                "(CEOL_EOL_REPO) is not there")
    _link_children(eol_repo, dest, ".cache")
    _link_children(eol_repo / ".cache", dest / ".cache", "sources")
    _link_children(eol_repo / ".cache" / "sources", dest / ".cache" / "sources",
                   "derived")
    derived = dest / ".cache" / "sources" / "derived"
    derived.mkdir(parents=True, exist_ok=True)
    own = {f"{sid}{suffix}" for sid in OWN_LISTS
           for suffix in (".txt", ".meta.json")}
    for child in sorted((eol_repo / ".cache" / "sources" / "derived").iterdir()):
        if child.name in own:
            continue
        link = derived / child.name
        if not (link.is_symlink() or link.exists()):
            os.symlink(child, link)
    return derived
