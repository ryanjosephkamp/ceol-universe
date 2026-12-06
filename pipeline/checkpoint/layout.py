"""The checkpoint folder and its `done` markers.

    checkpoint-<cut>/
      preflight.json  resolved.json  fetch.json  ARCHIVE.sha256
      raw/<source>/<version>/<file>       the fetched files
      derived/                            the derived sets and their metas
      screens/                            the Wiktionary screens (private)
      measure/evidence.parquet            the evidence matrix
      history/listing_history.parquet     the published sources' history
      private/listing_history_withheld.parquet
      release/                            the pin, the release, the subset
      ASSERT.json  CHANGELOG.draft.md  REVIEW.md
      done/<NN>-<name>.json               one marker per finished step

A step is done when its marker exists and every output it names still has
the sha256 the marker records. A step that is not done runs again, and so
does every step after it.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
from pathlib import Path


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def write_json(path: Path, data) -> None:
    """JSON with sorted keys and a final newline, written atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, sort_keys=True, ensure_ascii=False,
                  default=_json_default)
        f.write("\n")
    os.replace(tmp, path)


def _json_default(value):
    if isinstance(value, (dt.date, Path)):
        return str(value)
    raise TypeError(f"not JSON: {value!r}")


def read_json(path: Path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


class Checkpoint:
    """One checkpoint's folder."""

    def __init__(self, root: Path, cut: dt.date):
        self.cut = cut
        self.dir = Path(root) / f"checkpoint-{cut.isoformat()}"

    def path(self, *parts: str) -> Path:
        return self.dir.joinpath(*parts)

    @property
    def done_dir(self) -> Path:
        return self.dir / "done"

    def marker(self, number: int, name: str) -> Path:
        return self.done_dir / f"{number:02d}-{name}.json"

    def outputs_record(self, outputs: list[Path]) -> dict[str, str]:
        record = {}
        for out in sorted(outputs):
            rel = os.path.relpath(out, self.dir)
            record[rel] = sha256_file(out)
        return record

    def mark_done(self, number: int, name: str, outputs: list[Path],
                  note: dict | None = None) -> None:
        write_json(self.marker(number, name), {
            "step": number, "name": name,
            "finished": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "outputs": self.outputs_record(outputs),
            **({"note": note} if note else {}),
        })

    def is_done(self, number: int, name: str) -> bool:
        marker = self.marker(number, name)
        if not marker.exists():
            return False
        record = read_json(marker)
        for rel, digest in record.get("outputs", {}).items():
            path = self.dir / rel
            if not path.exists() or sha256_file(path) != digest:
                return False
        return True

    def clear_from(self, number: int) -> list[str]:
        """Remove the markers of step `number` and every later step, so that
        they run again. Their outputs stay until the steps overwrite them."""
        removed = []
        if self.done_dir.exists():
            for marker in sorted(self.done_dir.glob("*.json")):
                if int(marker.name[:2]) >= number:
                    marker.unlink()
                    removed.append(marker.name)
        return removed
