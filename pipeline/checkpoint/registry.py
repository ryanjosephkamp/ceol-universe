"""The source registry (`registry/sources.toml`) and its private overlay.

The public file names every source, its kind, status, and resolver, and the
pins of the published sources. The private overlay (`CEOL_PRIVATE_REGISTRY`,
file `withheld.toml`) holds the withheld sources' pins and URLs; `load`
merges it in by id where it is present. `validate` states the schema, and
refuses a public file that gives a withheld source's pin, file, URL, or
archive path.
"""

from __future__ import annotations

import datetime as dt
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from ceol.ingest.common import input_path

REPO_ROOT = Path(__file__).resolve().parents[2]
REGISTRY_FILE = REPO_ROOT / "registry" / "sources.toml"

#: the private registry folder: withheld.toml, archive.toml,
#: maintainer_accounts.toml, and the archive's pending-copy lists
PRIVATE_REGISTRY = input_path("CEOL_PRIVATE_REGISTRY", "registry")

KINDS = ("panel", "comparison", "corpus", "screen")
STATUSES = ("active", "frozen", "withheld", "retired")

#: the resolve rules a frozen or withheld source may have: none moves
#: on its own
HELD_RESOLVE = ("frozen", "pinned", "manual")
CADENCES = ("monthly", "yearly", "irregular", "none")
#: resolver names; resolve.py has one function per name
RESOLVERS = ("wikimedia_run", "libreoffice_commit", "scowl_release", "pypi",
             "frozen", "pinned", "manual")
SOURCE_KEYS = {"id", "name", "kind", "family", "status", "cadence", "resolve",
               "license", "license_reading", "decisions", "derived", "notes",
               "pin", "dump_file", "locale", "package", "url"}
PIN_KEYS = {"version", "release_date", "retrieved", "archived", "files",
            "notes", "derived_sha256", "checkpoint"}
FILE_KEYS = {"name", "role", "sha256", "bytes", "provider_checksum", "url",
             "archive_path"}
#: what only the private overlay may give for a withheld source
PRIVATE_ONLY = ("pin", "url")

HEX64 = re.compile(r"[0-9a-f]{64}")
CHECKSUM = re.compile(r"(sha1:[0-9a-f]{40}|md5:[0-9a-f]{32}|sha256:[0-9a-f]{64}"
                      r"|gitblob:[0-9a-f]{40})")


class RegistryError(ValueError):
    pass


@dataclass(frozen=True)
class PinFile:
    name: str
    sha256: str
    bytes: int
    role: str | None = None
    provider_checksum: str | None = None
    url: str | None = None
    archive_path: str | None = None


@dataclass(frozen=True)
class Pin:
    version: str
    retrieved: dt.date
    release_date: dt.date | None = None
    archived: dt.date | None = None
    files: tuple[PinFile, ...] = ()
    notes: str | None = None
    derived_sha256: str | None = None
    #: the cut date of the checkpoint that pinned it, where one did
    checkpoint: dt.date | None = None

    @property
    def adopted(self) -> dt.date:
        """The day the pin took effect: its checkpoint's cut date, else the
        day it was retrieved."""
        return self.checkpoint or self.retrieved


@dataclass
class Source:
    id: str
    name: str
    kind: str
    family: str
    status: str
    cadence: str
    resolve: str
    license: str
    derived: tuple[str, ...] = ()
    pins: list[Pin] = field(default_factory=list)
    url: str | None = None
    extra: dict = field(default_factory=dict)

    @property
    def withheld(self) -> bool:
        return self.status == "withheld"

    @property
    def pin(self) -> Pin | None:
        """The latest pin: the last one listed."""
        return self.pins[-1] if self.pins else None

    def pin_on(self, day: dt.date) -> Pin | None:
        """The last pin adopted on or before `day` (a checkpoint's pin on its
        cut date, any other on the day it was retrieved): what a pin built
        on that day read, whatever was pinned after it."""
        earlier = [p for p in self.pins if p.adopted <= day]
        return earlier[-1] if earlier else None


@dataclass
class Registry:
    sources: dict[str, Source]
    private_loaded: bool

    def __iter__(self):
        return iter(self.sources.values())

    def __getitem__(self, source_id: str) -> Source:
        return self.sources[source_id]

    def active(self) -> list[Source]:
        return [s for s in self if s.status == "active"]


def _date(value, where: str) -> dt.date:
    if isinstance(value, dt.date) and not isinstance(value, dt.datetime):
        return value
    raise RegistryError(f"{where}: a date (YYYY-MM-DD) is required, not {value!r}")


def _pin_file(raw: dict, where: str) -> PinFile:
    unknown = set(raw) - FILE_KEYS
    if unknown:
        raise RegistryError(f"{where}: unknown keys {sorted(unknown)}")
    for key in ("name", "sha256", "bytes"):
        if key not in raw:
            raise RegistryError(f"{where}: `{key}` is required")
    if not HEX64.fullmatch(raw["sha256"]):
        raise RegistryError(f"{where}: sha256 is not 64 lowercase hex digits")
    if not isinstance(raw["bytes"], int) or raw["bytes"] < 0:
        raise RegistryError(f"{where}: bytes must be a non-negative integer")
    pc = raw.get("provider_checksum")
    if pc is not None and not CHECKSUM.fullmatch(pc):
        raise RegistryError(f"{where}: provider_checksum {pc!r} is not "
                            "algorithm:hex")
    ap = raw.get("archive_path")
    if ap is not None and (ap.startswith("/") or ".." in Path(ap).parts):
        raise RegistryError(f"{where}: archive_path must be relative to the root")
    return PinFile(name=raw["name"], sha256=raw["sha256"], bytes=raw["bytes"],
                   role=raw.get("role"), provider_checksum=pc,
                   url=raw.get("url"), archive_path=ap)


def _pin(raw: dict, where: str) -> Pin:
    unknown = set(raw) - PIN_KEYS
    if unknown:
        raise RegistryError(f"{where}: unknown keys {sorted(unknown)}")
    if not isinstance(raw.get("version"), str) or not raw["version"]:
        raise RegistryError(f"{where}: `version` (the provider's own string) "
                            "is required")
    if "retrieved" not in raw:
        raise RegistryError(f"{where}: `retrieved` is required")
    files = tuple(_pin_file(f, f"{where} file {i}")
                  for i, f in enumerate(raw.get("files", [])))
    names = [f.name for f in files]
    if len(set(names)) != len(names):
        raise RegistryError(f"{where}: a file is listed twice")
    ds = raw.get("derived_sha256")
    if ds is not None and not HEX64.fullmatch(ds):
        raise RegistryError(f"{where}: derived_sha256 is not 64 hex digits")
    return Pin(version=raw["version"],
               retrieved=_date(raw["retrieved"], f"{where} retrieved"),
               release_date=(_date(raw["release_date"], f"{where} release_date")
                             if "release_date" in raw else None),
               archived=(_date(raw["archived"], f"{where} archived")
                         if "archived" in raw else None),
               files=files, notes=raw.get("notes"), derived_sha256=ds,
               checkpoint=(_date(raw["checkpoint"], f"{where} checkpoint")
                           if "checkpoint" in raw else None))


def _source(raw: dict, where: str) -> Source:
    unknown = set(raw) - SOURCE_KEYS
    if unknown:
        raise RegistryError(f"{where}: unknown keys {sorted(unknown)}")
    for key in ("id", "name", "kind", "family", "status", "cadence",
                "resolve", "license"):
        if not isinstance(raw.get(key), str) or not raw[key]:
            raise RegistryError(f"{where}: `{key}` is required")
    if not re.fullmatch(r"[a-z][A-Za-z0-9_]*", raw["id"]):
        raise RegistryError(f"{where}: id {raw['id']!r} is not an identifier "
                            "(a letter, then letters, digits, or _)")
    for key, allowed in (("kind", KINDS), ("status", STATUSES),
                         ("cadence", CADENCES), ("resolve", RESOLVERS)):
        if raw[key] not in allowed:
            raise RegistryError(f"{where}: {key} {raw[key]!r} is not one of "
                                f"{', '.join(allowed)}")
    pins = [_pin(p, f"{where} pin {i}") for i, p in enumerate(raw.get("pin", []))]
    extra = {k: raw[k] for k in ("dump_file", "locale", "package",
                                 "license_reading", "decisions", "notes")
             if k in raw}
    return Source(id=raw["id"], name=raw["name"], kind=raw["kind"],
                  family=raw["family"], status=raw["status"],
                  cadence=raw["cadence"], resolve=raw["resolve"],
                  license=raw["license"],
                  derived=tuple(raw.get("derived", ())), pins=pins,
                  url=raw.get("url"), extra=extra)


def parse(public: dict, overlay: dict | None = None) -> Registry:
    """The registry from the parsed public file and, where given, the parsed
    private overlay."""
    if public.get("schema") != 1:
        raise RegistryError("registry: `schema = 1` is required")
    if set(public) - {"schema", "source"}:
        raise RegistryError(f"registry: unknown top-level keys "
                            f"{sorted(set(public) - {'schema', 'source'})}")
    sources: dict[str, Source] = {}
    for i, raw in enumerate(public.get("source", [])):
        where = f"source {raw.get('id', i)!r}"
        if raw.get("status") == "withheld":
            given = [k for k in PRIVATE_ONLY if k in raw]
            if given:
                raise RegistryError(f"{where}: a withheld source's "
                                    f"{', '.join(given)} belong in the private "
                                    "overlay, not the public registry")
        source = _source(raw, where)
        if source.status in ("frozen", "withheld") and \
                source.resolve not in HELD_RESOLVE:
            raise RegistryError(f"{where}: a {source.status} source never moves "
                                "automatically; its resolve is one of "
                                f"{', '.join(HELD_RESOLVE)}")
        if source.id in sources:
            raise RegistryError(f"{where}: the id is listed twice")
        sources[source.id] = source
    if overlay is not None:
        if set(overlay) - {"source"}:
            raise RegistryError("overlay: only [[source]] tables are allowed")
        for raw in overlay.get("source", []):
            sid = raw.get("id")
            where = f"overlay source {sid!r}"
            if sid not in sources:
                raise RegistryError(f"{where}: not in the public registry")
            if not sources[sid].withheld:
                raise RegistryError(f"{where}: only a withheld source's pins "
                                    "go in the overlay")
            if set(raw) - {"id", "url", "pin"}:
                raise RegistryError(f"{where}: only id, url, and pin are allowed")
            sources[sid].url = raw.get("url")
            sources[sid].pins = [_pin(p, f"{where} pin {i}")
                                 for i, p in enumerate(raw.get("pin", []))]
    for source in sources.values():
        if source.status in ("active", "frozen") and not source.pins:
            raise RegistryError(f"source {source.id!r}: an {source.status} "
                                "source needs at least one pin")
    return Registry(sources=sources, private_loaded=overlay is not None)


def load(path: Path = REGISTRY_FILE,
         private_dir: Path | None = PRIVATE_REGISTRY) -> Registry:
    """The registry, with the private overlay merged in where its file
    exists."""
    with open(path, "rb") as f:
        public = tomllib.load(f)
    overlay = None
    if private_dir is not None:
        overlay_path = Path(private_dir) / "withheld.toml"
        if overlay_path.exists():
            with open(overlay_path, "rb") as f:
                overlay = tomllib.load(f)
    return parse(public, overlay)


# ---------------------------------------------------------------------------
# Writing pins: the draft a checkpoint leaves for a person to merge
# ---------------------------------------------------------------------------

def _toml_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int,)):
        return str(value)
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, str):
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    raise TypeError(f"no TOML form for {value!r}")


def pin_toml(source_id: str, pin: Pin) -> str:
    """One `[[source.pin]]` block, preceded by a comment naming its source,
    in the registry's own layout."""
    lines = [f"# {source_id}", "[[source.pin]]",
             f"version = {_toml_value(pin.version)}"]
    if pin.release_date:
        lines.append(f"release_date = {_toml_value(pin.release_date)}")
    lines.append(f"retrieved = {_toml_value(pin.retrieved)}")
    if pin.archived:
        lines.append(f"archived = {_toml_value(pin.archived)}")
    if pin.checkpoint:
        lines.append(f"checkpoint = {_toml_value(pin.checkpoint)}")
    for f in pin.files:
        lines.append("[[source.pin.files]]")
        for key in ("name", "role", "sha256", "bytes", "provider_checksum",
                    "url", "archive_path"):
            value = getattr(f, key)
            if value is not None:
                lines.append(f"{key} = {_toml_value(value)}")
    return "\n".join(lines) + "\n"
