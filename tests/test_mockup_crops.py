"""The pictures in `docs/images/` — one run, one fleet, one manifest (issue #104).

Nineteen of the twenty pictures used to be cut by hand, one at a time, with a
clip and a scale that lived nowhere but in someone's shell history. They were
all a day old and showed a dashboard that no longer existed. The rule now is the
repository's rule: the result is the script.

These tests hold the three promises that make that work, and none of them needs
a browser:

- **every picture the documents show is produced by a crop** — the names are
  read out of `docs/manual-en.md` and the two install guides, so a new picture
  in a document fails here until the tool grows a crop for it;
- **the payloads are a documented test fleet** — documentation addresses,
  `node-a`/`node-b`/`node-c`, invented model names, and no identifier from a
  production installation anywhere in the shim;
- **the manifest matches the files** — every PNG on disk is listed with its
  real pixel size and byte count, so a picture older than the manifest is
  visible instead of arguable.
"""

from __future__ import annotations

import json
import pathlib
import re
import struct
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ripple.config import EDITABLE_PATHS, HostConfig, host_block  # noqa: E402
from tools import mockup_fleet as fleet  # noqa: E402
from tools import mockup_snapshot as ms  # noqa: E402

IMAGES = ROOT / "docs" / "images"
MANIFEST = IMAGES / "MANIFEST.md"

# The picture the README carries is not a crop: it is `--screenshot`, the whole
# Fleet tab at 2x, and it has its own path in the tool.
README_PICTURE = "readme-fleet.png"

# The four the install guides carry are crops like the manual's, but they hang
# off install.md / install-de.md rather than the manual.
INSTALL_DOCS = ("install.md", "install-de.md")


def _references(doc: pathlib.Path) -> list[str]:
    text = doc.read_text(encoding="utf-8")
    return sorted(set(re.findall(r"images/([A-Za-z0-9._-]+\.png)", text)))


def _crop_names() -> set[str]:
    return {crop.name + ".png" for crop in ms.CROPS}


def png_size(path: pathlib.Path) -> tuple[int, int]:
    head = path.read_bytes()[:24]
    assert head[:8] == b"\x89PNG\r\n\x1a\n", "%s is not a PNG" % path.name
    return struct.unpack(">II", head[16:24])


# ── every picture a document shows comes out of the tool ────────────────────
def test_every_picture_the_manual_shows_is_a_crop():
    manual = ROOT / "docs" / "manual-en.md"
    if not manual.is_file():
        pytest.skip("the manual is not in this tree")
    referenced = _references(manual)
    assert referenced, "the manual references no pictures at all"
    produced = _crop_names() | {README_PICTURE}
    missing = [name for name in referenced if name not in produced]
    assert not missing, "the manual shows pictures no crop produces: %s" % missing


def test_every_picture_the_install_guides_show_is_a_crop():
    produced = _crop_names() | {README_PICTURE}
    for name in INSTALL_DOCS:
        doc = ROOT / "docs" / name
        if not doc.is_file():
            continue
        missing = [p for p in _references(doc) if p not in produced]
        assert not missing, "%s shows pictures no crop produces: %s" % (name, missing)


def test_the_sixteen_manual_crops_are_the_ones_the_manual_names():
    # The issue named fifteen; #131 added the parameter table and #210 the
    # migration banner, which #218 removed again — so it is sixteen. The tool
    # must produce exactly those plus the four install views. A crop nobody
    # shows is as much a drift as a picture nobody produces.
    manual = ROOT / "docs" / "manual-en.md"
    if not manual.is_file():
        pytest.skip("the manual is not in this tree")
    manual_crops = {c.name for c in ms.CROPS if c.name.startswith("manual-")}
    referenced = {n[:-4] for n in _references(manual)}
    assert manual_crops == referenced


def test_crop_names_are_unique_and_readme_is_not_a_crop():
    names = [c.name for c in ms.CROPS]
    assert len(names) == len(set(names))
    assert "readme-fleet" not in names


def test_every_crop_names_a_tab_the_page_has_and_says_what_it_shows():
    tabs = {slug for slug, _, _ in ms.TABS} | {"keys"}
    for crop in ms.CROPS:
        assert crop.tab in tabs, "%s: unknown tab %r" % (crop.name, crop.tab)
        assert crop.what and len(crop.what) > 10, "%s: no description" % crop.name
        assert crop.mode in ("detail", "full")
        if crop.mode == "detail":
            assert crop.selector, "%s: a detail crop needs an element" % crop.name
        else:
            assert crop.selector is None, "%s: a full view is the viewport" % crop.name


# ── the fleet the pictures show ─────────────────────────────────────────────
def _payloads() -> str:
    return json.dumps(fleet.endpoints(1_763_000_000.0, commit="1e89c89"),
                      ensure_ascii=False)


def test_the_pictures_name_the_version_and_the_date_they_were_taken_from():
    """Der Fuß jeder Aufnahme nennt Version und Baudatum — beides muss stimmen.

    Hier stand die Version fest verdrahtet auf "0.1.0", und der README-Hero-Shot
    trug sie noch, als 0.2.0 längst veröffentlicht war (Betreiberhinweis
    21.11.2026). Die Nummer kommt jetzt aus dem Paket, das Datum aus dem Commit;
    dieser Test hält beides fest, damit die nächste Versionserhöhung nicht wieder
    an einer Bildunterschrift vorbeigeht.
    """
    from datetime import datetime, timezone

    from ripple import __version__

    payload = fleet.healthz(commit="abc1234", date="2026-11-21")
    assert payload["version"] == __version__, (
        "the picture's footer says %r, the package is %r"
        % (payload["version"], __version__))
    assert payload["build"] == {"commit": "abc1234", "date": "2026-11-21", "dirty": False}
    # Ohne Datum fällt es auf heute zurück, nicht auf ein festes Jahr.
    assert fleet.healthz(commit="abc1234")["build"]["date"] == datetime.now(timezone.utc).date().isoformat()
    # Positionsargumente in der Reihenfolge der Signatur: hier standen `dirty` und
    # `date` vertauscht, und weil ein Datumsstring wahr ist, trug der Fuß der
    # Aufnahme ein „-dirty“, das nie einer war (gefunden 21.11.2026 am Bild).
    positional = fleet.healthz(None, "abc1234", True, "2026-11-21")
    assert positional["build"] == {"commit": "abc1234", "date": "2026-11-21", "dirty": True}


def test_the_payloads_carry_no_production_identifier():
    blob = _payloads()
    for word in ("alpha", "beta", "DeepSeek", "Qwen", "MarkItDown", "GLM",
                 "10.11.12", "10.30.1", "192.168.77"):
        assert word not in blob, "%r is a production identifier" % word
    # …and the addresses that are there are documentation addresses.
    addresses = re.findall(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b", blob)
    assert addresses
    for address in addresses:
        assert (address.startswith("192.0.2.") or address.startswith("198.51.100.")
                or address == "127.0.0.1"), address


def test_the_fleet_is_the_one_the_manual_describes():
    health = fleet.healthz(1_763_000_000.0)
    assert [h["name"] for h in health["hosts"]] == ["node-a", "node-b"]
    assert {h["role"] for h in health["hosts"]} == {"entry", "worker"}
    assert fleet.node_preview()["name"] == "node-c"
    # node-c is previewed, not part of the fleet: two cards, not three.
    assert len(health["hosts"]) == 2


def test_the_parameter_table_shows_the_fleet_and_its_real_shares():
    """`/config` is "the configuration actually in force" — so it is the fleet.

    The parameter table prints `weight → share` per host from this payload, and
    the share is not a number anyone may write down: it is
    `weight / sum(weight)` over the enabled hosts (`Config.target_share`).
    A hand-typed share next to a weight is how the manual's picture came to show
    `node-c · 1 → 0.0 %` (24.11.2026) — a node that was only ever previewed, in
    a table of the fleet, with a share that no arithmetic produces.
    """
    health = fleet.healthz(1_763_000_000.0)
    view = fleet.config()
    names = [h["name"] for h in view["hosts"]]
    assert names == [h["name"] for h in health["hosts"]], (
        "the parameter table shows hosts the fleet does not have")
    total = sum(h["weight"] for h in view["hosts"] if h["enabled"]) or 1.0
    for host in view["hosts"]:
        assert host["share"] == pytest.approx(host["weight"] / total, abs=1e-4), (
            "%s: weight %s cannot be a share of %s"
            % (host["name"], host["weight"], host["share"]))
    assert sum(h["share"] for h in view["hosts"]) == pytest.approx(1.0)


def test_the_parameter_table_carries_every_field_the_live_one_does():
    """A field added to the payload must reach the picture, or the picture lies.

    The table renders whatever `/config` sends, and the shim builds that dict by
    hand. So a new field is invisible in the manual until someone remembers to
    add it here — `max_inflight_utility` (25.11.2026) would have been exactly
    that: a setting the reader is told about in the text and cannot find in the
    picture. Comparing the key sets is the guard, the same way the share is
    compared with its own arithmetic instead of being written down.
    """
    live = host_block(HostConfig(name="node-a", addresses=["http://192.0.2.10:8000"]))
    shim = fleet.config()["hosts"][0]
    missing = sorted(set(live) - set(shim))
    assert missing == [], f"the shim's /config host row misses {missing}"


def test_the_shims_editable_list_is_the_allow_list():
    """The shim's `editable` is a hand-kept copy of `POLICY_EDITABLE` (#204).

    A path on the allow-list and not in the copy has no field in the picture the
    manual shows; a path in the copy and not on the list invents a control the
    page would refuse. Both directions are compared, not just the count — that
    is the drift this test exists for.
    """
    shim = fleet.config()["editable"]
    assert sorted(shim) == sorted(EDITABLE_PATHS)


def test_the_parameter_table_shows_both_states_of_a_nullable_value():
    """#204: one node *set at the page* with a reset control, one *off*.

    `memory_pressure` is the first path whose value may be `null`, and the
    picture has to teach the convention: `node-a` carries a value **and** an
    entry in `overrides` (so the row says *set at the page* and offers the
    reset), `node-b` carries `null` and no entry (so the row says `config.yaml`
    and its cell reads `off`). A picture with only one of the two states would
    leave the reader guessing what an empty field means.
    """
    view = fleet.config()
    rows = {host["name"]: host for host in view["hosts"]}
    a, b = rows[fleet.NODE_A], rows[fleet.NODE_B]
    assert a["memory_pressure"] == 0.75
    assert b["memory_pressure"] is None
    assert view["overrides"] == {"hosts.%s.memory_pressure" % fleet.NODE_A: 0.75}
    assert "hosts.*.memory_pressure" in view["editable"]
    # The nullable subset of the same list — the page draws the empty field and
    # the `off` placeholder from this key, not from the path's name.
    assert view["nullable"] == ["hosts.*.memory_pressure"]


def test_the_memory_bar_adds_up_to_the_models_it_sits_above():
    """The measured number is the sum of the loaded models' `actual_size`."""
    health = fleet.healthz(1_763_000_000.0)
    for host in health["hosts"]:
        loaded = [row for model in health["models"] for row in model["hosts"]
                  if row["host"] == host["name"] and row["loaded"]]
        assert sum(row["actual_size"] or 0 for row in loaded) == \
            host["used_bytes_measured"], host["name"]
        assert sum(row["estimated_size"] or 0 for row in loaded) == \
            host["used_bytes"], host["name"]


def test_the_history_carries_several_threads_including_an_fp8_one():
    decisions = fleet.stats(1_763_000_000.0)["decisions"]
    threads = {d["thread"] for d in decisions}
    assert len(decisions) >= 10
    assert len(threads) >= 4
    assert any(t.endswith("#fp8") for t in threads)
    # oldest first: the page reverses a copy for display (issue #101).
    stamps = [d["ts"] for d in decisions]
    assert stamps == sorted(stamps)


def test_one_thread_is_busy_and_one_model_is_not_loaded():
    health = fleet.healthz(1_763_000_000.0)
    registry = health["threads"]["registry"]
    assert len(registry) == 6
    assert sum(1 for t in registry if t.get("active")) == 1
    assert any(not x["loaded"] for m in health["models"] for x in m["hosts"])


def test_the_nodes_tab_has_a_scan_a_preview_and_a_drain_timeout():
    scan = fleet.discover()
    assert scan["count"] == len(scan["found"]) == 2
    assert any(f["known"] for f in scan["found"])
    assert fleet.node_preview()["step"] is None
    timeout = fleet.drain_timeout()["error"]
    assert timeout["code"] == "drain_timeout"
    assert timeout["inflight"] == 2


def test_ops_has_a_maintenance_window():
    window = fleet.maintenance_set(1_763_000_000.0)["maintenance"]
    assert window["until"] and window["minutes_left"] == 24.0


def test_the_fleet_card_has_a_series_with_real_samples():
    health = fleet.healthz(1_763_000_000.0)
    series = health["hosts"][0]["series"][0]
    assert series["model"] in health["hosts"][0]["metrics"]
    samples = [v for v in series["total"] if v is not None]
    assert len(samples) >= 5, "the line needs several measured points"
    assert any(v == 0.0 for v in series["total"]), "a sampled lull is a real zero"


def test_the_fleet_card_has_a_node_series_that_sums_its_models():
    """#237: the card draws the node total, and it is computed, not typed.

    The payload has to be one the page can draw: `series_node` covers the same
    window as the per-model arrays (one axis), carries no per-request rate, and
    its newest bucket is the sum of what the models in that bucket produced.
    The busy node's newest bucket has to be busy — the card reads it.
    """
    health = fleet.healthz(1_763_000_000.0)
    host = health["hosts"][0]
    node = host["series_node"]
    assert "per_thread" not in node, "a node has no per-request rate"
    assert node["models"] == len(host["series"])
    assert node["window_s"] == host["series"][0]["window_s"]
    assert len(node["total"]) == len(host["series"][0]["total"]), "one axis, one window"
    bucket = node["bucket"]
    assert bucket is not None and node["total"][bucket] > 0.0
    rated = [s["total"][bucket] for s in host["series"]
             if s["n"][bucket] and s["total"][bucket] is not None]
    assert node["total"][bucket] == round(sum(rated), 1), "the node total is the sum"
    assert node["n"][bucket] == sum(s["n"][bucket] for s in host["series"]
                                    if s["n"][bucket])
    assert node["partial"][bucket] is False and node["unrated_n"][bucket] == 0
    assert node["age_s"] == 4.0 and node["rate_age_s"] == 12.0
    idle = health["hosts"][1]["series_node"]
    assert idle["total"][idle["bucket"]] == 0.0, "an idle node is a measured zero"
    assert idle["partial"][idle["bucket"]] is False


def test_the_shim_answers_the_three_endpoints_and_the_admin_calls():
    script = fleet.shim_script(1_763_000_000.0, commit="1e89c89")
    for path in ("/healthz", "/stats", "/config", "/admin/keys",
                 "/admin/discover", "dry_run"):
        assert path in script, path
    assert "window.confirm" in script


# ── the files and the manifest ─────────────────────────────────────────────
def _manifest_rows() -> dict[str, tuple[int, int, int]]:
    text = MANIFEST.read_text(encoding="utf-8")
    rows = {}
    for line in text.splitlines():
        m = re.match(r"\| `([^`]+)` \| (\d+) × (\d+) \| (\d+) \|", line)
        if m:
            rows[m.group(1)] = (int(m.group(2)), int(m.group(3)), int(m.group(4)))
    return rows


def test_the_manifest_names_the_command_the_commit_and_the_date():
    text = MANIFEST.read_text(encoding="utf-8")
    assert "mockup_snapshot.py" in text
    assert "--manual-crops" in text
    assert re.search(r"\*\*Commit\*\* \| `[0-9a-f]{7,}`", text)
    assert re.search(r"\*\*Date\*\* \| \d{4}-\d\d-\d\dT", text)


def test_every_picture_on_disk_is_in_the_manifest_with_its_real_size():
    rows = _manifest_rows()
    on_disk = {p.name for p in IMAGES.glob("*.png")}
    assert on_disk, "no pictures at all"
    assert on_disk == set(rows), "manifest and directory disagree: %s" % (
        on_disk ^ set(rows))
    for name, (width, height, size) in rows.items():
        path = IMAGES / name
        assert path.stat().st_size == size, "%s: byte count moved" % name
        assert png_size(path) == (width, height), "%s: pixels moved" % name


def test_every_picture_is_non_empty_and_has_plausible_dimensions():
    for path in sorted(IMAGES.glob("*.png")):
        width, height = png_size(path)
        assert path.stat().st_size > 2000, "%s is a stub" % path.name
        assert width >= 600 and height >= 80, "%s is %d x %d" % (path.name, width, height)
        if path.name == README_PICTURE:
            assert width == 2880, "the README picture is the Fleet tab at 2x"
        elif path.name.startswith("manual-") and path.name in (
                "manual-fleet.png", "manual-models.png", "manual-threads.png",
                "manual-history.png", "manual-ops.png", "manual-nodes.png",
                "manual-keys.png", "dashboard-fleet.png", "dashboard-fleet-de.png",
                "dashboard-models.png", "dashboard-models-de.png"):
            assert width == 1440, "%s is a full view, 1440 wide" % path.name
        else:
            assert width % 2 == 0 and height % 2 == 0, (
                "%s is a detail crop at 2x" % path.name)



def test_the_pictures_show_the_ladder_the_manual_describes():
    """#243: the mock fleet answered `/healthz` without a single level.

    `_model()` wrote `id`, `lock` and `hosts`; the page's `levelIcon()` reads
    `models[].level`, found nothing, and painted nothing — so every picture in
    `docs/images/` showed a Models tab without one glyph while the manual
    described four shapes. Nothing failed: the manifest matched the files, the
    files matched the crops, and the crops showed a page that was not this one.

    The counts are derived from `placement.routing_level` and from the same
    gate `_residency_counts` uses (`permitted` decides eligibility), so a
    picture cannot disagree with the code about what a level means.
    """
    health = fleet.healthz()
    levels = {m["id"]: m["level"] for m in health["models"]}

    # Every row carries the three numbers the ladder is made of, and the level
    # follows from them — not the other way round.
    for m in health["models"]:
        assert set(("resident", "eligible", "level")) <= set(m), m["id"]
        assert m["resident"] <= m["eligible"], m["id"]
        reachable = [h for h in m["hosts"]
                     if h.get("available", True) and h.get("permitted", True)]
        assert m["eligible"] == len(reachable), m["id"]

    # The four shapes the manual explains are all in the fleet, or the picture
    # teaches a legend it does not show.
    assert set(levels.values()) == {"resilient", "single", "cold", "blocked", None}

    # And each one is where the story says it is.
    assert levels[fleet.ATLAS32] == "resilient"      # two copies, locked
    assert levels[fleet.ATLAS140] == "blocked"       # 108.4 GB, fits nowhere
    assert levels[fleet.TIDE] == "cold"              # 4.1 GB, room on node-b
    assert levels[fleet.SCRIBE_V] == "cold"          # 2.4 GB, room on node-a
    # A model the operator hid on every node has no level at all: `m = 0`.
    assert levels[fleet.ATLAS32_Q6] is None
