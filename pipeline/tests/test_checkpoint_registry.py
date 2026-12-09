"""The source registry (registry/sources.toml, checkpoint/registry.py): its
schema, the rule that keeps a withheld source's pins out of the public file,
and its first pins against the metas of the pin of November 14, 2026."""

from __future__ import annotations

import json
import os
import tomllib
from pathlib import Path

import pytest

from checkpoint import registry as R

PUBLIC = tomllib.loads(R.REGISTRY_FILE.read_text(encoding="utf-8"))
HEX = "0" * 64


def _registry() -> R.Registry:
    return R.parse(PUBLIC)


def _minimal(**over) -> dict:
    source = {"id": "example", "name": "Example", "kind": "panel",
              "family": "example", "status": "active", "cadence": "yearly",
              "resolve": "frozen", "license": "public domain",
              "pin": [{"version": "1", "retrieved": R.dt.date(2026, 1, 1),
                       "files": [{"name": "a.txt", "sha256": HEX, "bytes": 1}]}]}
    source.update(over)
    return {"schema": 1, "source": [source]}


def test_the_public_registry_parses_and_names_every_census_source():
    reg = _registry()
    ids = {s.id for s in reg}
    for sid in ("wiktionary_english", "wiktionary_titles", "hunspell_en_US",
                "hunspell_en_GB", "hunspell_en_CA", "hunspell_en_AU", "scowl",
                "wordnet", "enable1", "wordfreq", "english_openlist",
                "google_books"):
        assert sid in ids
    for s in reg:
        if s.status in ("active", "frozen"):
            assert s.pin is not None, s.id


def test_a_withheld_source_is_named_with_its_status_only():
    for raw in PUBLIC["source"]:
        if raw["status"] == "withheld":
            assert "pin" not in raw and "url" not in raw, raw["id"]
    reg = _registry()
    for s in reg:
        if s.withheld:
            assert s.pins == [] and s.url is None


def test_the_public_file_may_not_give_a_withheld_source_a_pin_or_url():
    with pytest.raises(R.RegistryError, match="private overlay"):
        R.parse(_minimal(status="withheld"))
    with pytest.raises(R.RegistryError, match="private overlay"):
        R.parse(_minimal(status="withheld", pin=[],
                         url="https://example.invalid/list.txt"))


def test_the_overlay_gives_only_a_withheld_source_its_pin():
    public = _minimal(status="withheld")
    del public["source"][0]["pin"]
    overlay = {"source": [{"id": "example",
                           "url": "https://example.invalid/list.txt",
                           "pin": [{"version": "1",
                                    "retrieved": R.dt.date(2026, 1, 1)}]}]}
    reg = R.parse(public, overlay)
    assert reg.private_loaded and reg["example"].pin.version == "1"
    with pytest.raises(R.RegistryError):
        R.parse(_minimal(), {"source": [{"id": "example", "pin": []}]})


@pytest.mark.parametrize("change, message", [
    ({"kind": "dictionary"}, "kind"),
    ({"status": "live"}, "status"),
    ({"resolve": "guess"}, "resolve"),
    ({"id": "Bad-Id"}, "identifier"),
    ({"colour": "red"}, "unknown keys"),
])
def test_the_schema_refuses_what_it_does_not_name(change, message):
    with pytest.raises(R.RegistryError, match=message):
        R.parse(_minimal(**change))


def test_a_pinned_file_needs_a_sha256_and_a_relative_archive_path():
    bad_sha = _minimal()
    bad_sha["source"][0]["pin"][0]["files"][0]["sha256"] = "abc"
    with pytest.raises(R.RegistryError, match="sha256"):
        R.parse(bad_sha)
    bad_path = _minimal()
    bad_path["source"][0]["pin"][0]["files"][0]["archive_path"] = "/abs/a.txt"
    with pytest.raises(R.RegistryError, match="relative"):
        R.parse(bad_path)
    bad_sum = _minimal()
    bad_sum["source"][0]["pin"][0]["files"][0]["provider_checksum"] = "crc:1"
    with pytest.raises(R.RegistryError, match="algorithm"):
        R.parse(bad_sum)


def test_a_pin_written_back_parses_to_the_same_pin():
    reg = _registry()
    pin = reg["wiktionary_english"].pin
    text = "schema = 1\n" + _source_header(PUBLIC, "wiktionary_english") + \
        R.pin_toml("wiktionary_english", pin)
    again = R.parse(tomllib.loads(text))["wiktionary_english"].pin
    assert again == pin


def test_a_checkpoint_s_pin_takes_effect_on_its_cut_date():
    import dataclasses
    import datetime as dt
    reg = _registry()
    src = reg["hunspell_en_US"]
    first = src.pin
    # retrieved after its cut (a cut run late), or before the pin it follows
    late = dataclasses.replace(first, version="b" * 40,
                               retrieved=dt.date(2026, 12, 9),
                               checkpoint=dt.date(2026, 12, 5))
    early = dataclasses.replace(first, version="c" * 40,
                                retrieved=dt.date(2026, 11, 10),
                                checkpoint=dt.date(2027, 6, 1))
    src.pins = [first, late, early]
    assert src.pin_on(dt.date(2026, 11, 14)) is first
    assert src.pin_on(dt.date(2026, 12, 5)) is late
    assert src.pin_on(dt.date(2027, 6, 1)) is early
    text = "schema = 1\n" + _source_header(PUBLIC, "hunspell_en_US") + \
        R.pin_toml("hunspell_en_US", late)
    assert "checkpoint = 2026-12-05" in text
    assert R.parse(tomllib.loads(text))["hunspell_en_US"].pin == late


def _source_header(public: dict, sid: str) -> str:
    raw = next(s for s in public["source"] if s["id"] == sid)
    lines = ["[[source]]"]
    for k, v in raw.items():
        if k == "pin":
            continue
        lines.append(f"{k} = {json.dumps(v)}")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# The first pins against the November 14 pin's metas (where they are here)
# ---------------------------------------------------------------------------

def _metas_dir() -> Path | None:
    prev = os.environ.get("CEOL_PREVIOUS_PIN")
    candidates = [Path(prev) / "cache" / "derived"] if prev else []
    from ceol.ingest.common import DERIVED_DIR
    candidates.append(DERIVED_DIR)
    for d in candidates:
        if (d / "wiktionary_english.meta.json").exists():
            return d
    return None


METAS = _metas_dir()
needs_metas = pytest.mark.skipif(METAS is None, reason="the pin's derived "
                                 "metas are not here (data/ or CEOL_PREVIOUS_PIN)")


@needs_metas
@pytest.mark.parametrize("sid", ["wiktionary_english", "wiktionary_titles",
                                 "hunspell_en_US", "hunspell_en_GB",
                                 "hunspell_en_CA", "hunspell_en_AU", "scowl",
                                 "wordnet", "wordfreq"])
def test_the_first_pins_match_the_pin_s_metas(sid):
    meta = json.loads((METAS / f"{sid}.meta.json").read_text())
    pin = _registry()[sid].pin
    assert meta["retrieved"] == pin.retrieved.isoformat()
    by_role = {f.role: f for f in pin.files}
    if "artifact_sha256" in meta:
        main = by_role.get("dic") or pin.files[0]
        assert meta["artifact_sha256"] == main.sha256
    if "aff_sha256" in meta:
        assert meta["aff_sha256"] == by_role["aff"].sha256
    if "package_version" in meta:
        assert meta["package_version"] == pin.version


@needs_metas
def test_the_wordfreq_pin_is_the_version_the_census_read():
    from ceol.ingest import census_sources
    assert _registry()["wordfreq"].pin.version == census_sources.WORDFREQ_VERSION_PIN


def test_the_published_pins_match_the_census_code_s_pins():
    from ceol.ingest.census_sources import PINS
    reg = _registry()
    for sid, (_url, sha, _rel) in PINS.items():
        if sid not in reg.sources or reg[sid].withheld or sha is None:
            continue
        files = reg[sid].pin.files
        assert sha in {f.sha256 for f in files}, sid


def test_a_reproduction_reads_the_pin_of_its_day():
    two = _minimal()
    two["source"][0]["pin"].append({"version": "2", "retrieved": R.dt.date(2027, 2, 1)})
    src = R.parse(two)["example"]
    assert src.pin.version == "2"
    assert src.pin_on(R.dt.date(2026, 11, 14)).version == "1"
    assert src.pin_on(R.dt.date(2025, 1, 1)) is None


def test_the_may_2026_dump_serves_the_maturity_rule_and_is_never_in_effect():
    from checkpoint.screens import mature_dump
    pins = _registry()["wiktionary_english"].pins
    may = next(p for p in pins if p.version == "20260501")
    after = pins[pins.index(may) + 1:]
    # a pin listed after it took effect no later, so it never wins pin_on
    assert any(p.adopted <= may.adopted for p in after)
    assert mature_dump([(p.version, p) for p in pins],
                       R.dt.date(2026, 12, 1))[0] == "20260501"


def test_a_withheld_source_never_resolves_automatically():
    public = _minimal(status="withheld", resolve="pypi")
    del public["source"][0]["pin"]        # its pins are the overlay's
    with pytest.raises(R.RegistryError, match="never moves automatically"):
        R.parse(public)
    with pytest.raises(R.RegistryError, match="never moves automatically"):
        R.parse(_minimal(status="frozen", resolve="pypi"))
