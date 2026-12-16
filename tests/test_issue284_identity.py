"""The node identity must not depend on the cluster feature (issue #284).

Measured 2026-12-14: the cluster feature was switched off on both nodes, and
`GET /api/cluster/node_id` — the route `OmlxBackend.identity()` reads — answered
404 on both. Every host then reported no identity, `capabilities.identity` was
empty and the dashboard said "the address counts as identity (RB-9 violated)".
Both machines were born as clones: same mDNS name, overlapping addresses. The
address is the last thing that separates them, and RB-9 exists because it is the
wrong thing to separate them by.

The decision (operator, 2026-12-14): `owner_hash` from `/admin/api/device-info`
**is** the machine identity. These tests pin the three properties that make that
decision safe rather than merely green:

- the two concepts stay apart — `node_id` (cluster, may be 404, still what a
  declared `node_id:` is compared against and what picks the coordinator) and
  `identity_seen` (`owner_hash`, what RB-9 and the calibration hang off);
- a *changed* hash carries a known host's calibration to the new key instead of
  orphaning it, and two hosts on one hash are reported;
- an *unreadable* `device-info` (a 401 after a key rotation) is "unknown", not
  "a different machine": nothing is deleted, nothing is migrated.
"""

from __future__ import annotations

import logging
from dataclasses import replace

import yaml

from ripple import calibration as engine
from ripple.config import LoadingConfig

from tests.support import host_config, host_row, keyed_config, make_config

# The two live values, measured 2026-12-14.
M5_HASH = "f63b5ad7a571566bf73946f9f192a66925af4d4331d725a152aa8abfada30e30"
M3_HASH = "231f45882491b06776d01d82c1b9f0ae06232bb1b53d8551523fbec1d433c8ab"
# The two cluster node ids the live calibration file is keyed by today.
M5_NODE_ID = "11111111-1111-4111-8111-111111111111"
M3_NODE_ID = "22222222-2222-4222-8222-222222222222"


def _device_info(owner_hash: str) -> dict:
    return {"chip_name": "M5", "chip_variant": "Ultra", "memory_gb": 512,
            "gpu_cores": 80, "owner_hash": owner_hash}


def _cfg(tmp_path, hosts):
    """`make_config` plus a calibration file of this test's own.

    `replace` and not a fresh `PlacementConfig`: the latter would undo the
    `/tmp` redirects `make_config` applies to the operator's real stores.
    """
    cfg = make_config(hosts)
    cfg.placement = replace(cfg.placement, loading=LoadingConfig(
        calibration_file=str(tmp_path / "calibration.yaml")))
    return cfg


def _write_calibration(tmp_path, nodes: dict) -> str:
    path = tmp_path / "calibration.yaml"
    path.write_text(yaml.safe_dump({"version": 1, "nodes": nodes}), encoding="utf-8")
    return str(path)


# ---------------------------------------------------------------------------
# 1. The measured case: the cluster route is gone, the machine answers
# ---------------------------------------------------------------------------
async def test_the_cluster_route_404_does_not_take_the_host_out(
        stub_factory, ripple_factory, tmp_path, caplog):
    """Cluster 404, device-info 200 — exactly the state of both live nodes.

    The host declares its `node_id:` (as both live hosts do), so this also pins
    that the declaration no longer has to be verifiable for the node to be
    usable: with the route gone there is nothing to compare, and failing here
    would take the whole fleet out over a feature that is switched off.
    """
    a = stub_factory(models=[], cluster_node_id_status=404,
                     device_info=_device_info(M5_HASH))
    cfg = _cfg(tmp_path, [host_config("A", a.url, node_id=M5_NODE_ID)])
    with caplog.at_level(logging.WARNING, logger="ripple.hosts"):
        harness = await ripple_factory(cfg)
    host = harness.host("A")

    assert host.healthy, host.last_error
    # The cluster id is gone and stays gone — its semantics are unchanged.
    assert host.node_id_seen is None
    assert host.cfg.node_id == M5_NODE_ID          # the declaration is untouched
    # The machine identity is the one that answered.
    assert host.identity_seen == M5_HASH
    assert "identity" in host.capabilities
    assert "identity" in harness.ripple.fleet.capabilities

    row = host_row(await harness.healthz(), "A")
    assert row["identity_seen"] == M5_HASH
    assert row["node_id"] is None
    assert row["node_id_expected"] == M5_NODE_ID

    health = await harness.healthz()
    assert health["capabilities"]["identity"] is True
    # The RB-9 sentence is gone with the violation it described.
    notes = [n for n in host.capability_notes if n.startswith("identity missing")]
    assert notes == []
    assert not [w for w in health["warnings"] if "RB-9" in w]


async def test_the_probe_sends_the_hosts_own_admin_key_to_device_info(
        stub_factory, ripple_factory, tmp_path):
    """`/admin/api/device-info` takes the same auth as `/v1/models`.

    No new auth path: the key the hardware card already uses is the key the
    identity is read with, and a node without one answers 401 — which is the
    case test 3 is about.
    """
    a = stub_factory(models=[], cluster_node_id_status=404,
                     device_info=_device_info(M5_HASH))
    cfg = _cfg(tmp_path, [host_config("A", a.url, node_id=M5_NODE_ID, api_key="k-1")])
    harness = await ripple_factory(cfg)

    assert harness.host("A").identity_seen == M5_HASH
    assert "Bearer k-1" in a.state.device_info_auth


# ---------------------------------------------------------------------------
# 2. Both routes gone: the identity is unknown, and that is said out loud
# ---------------------------------------------------------------------------
async def test_both_routes_gone_leaves_the_identity_unknown(
        stub_factory, ripple_factory, tmp_path):
    """No cluster route, no admin route (an older oMLX): nothing is invented."""
    a = stub_factory(models=[], cluster_node_id_status=404, device_info=None)
    cfg = _cfg(tmp_path, [host_config("A", a.url)])
    harness = await ripple_factory(cfg)
    host = harness.host("A")

    assert host.identity_seen is None
    assert "identity" not in host.capabilities
    note = [n for n in host.capability_notes if n.startswith("identity missing")]
    assert note and "owner_hash" in note[0]

    health = await harness.healthz()
    assert health["capabilities"]["identity"] is False
    assert host_row(health, "A")["identity_seen"] is None
    # A host without any identity is still a host: it resolved, it is healthy.
    assert host.healthy


# ---------------------------------------------------------------------------
# 3. A 401 on device-info is "unknown", not "a different machine"
# ---------------------------------------------------------------------------
async def test_a_401_on_device_info_keeps_the_identity_and_the_calibration(
        stub_factory, ripple_factory, tmp_path, caplog):
    """The admin key rotates, `device-info` answers 401: nothing is lost.

    This is the guard that costs the least and matters the most: an unreadable
    answer says nothing about *which* machine this is, so the last known identity
    stands and the calibration file is not touched — not migrated, not deleted.
    """
    a = stub_factory(models=[], cluster_node_id_status=404,
                     device_info=_device_info(M5_HASH))
    path = _write_calibration(tmp_path, {M5_NODE_ID: {
        "calibrated_at": "2026-11-15T01:03:00+01:00", "calibrated_by": "dashboard",
        "source": "measured", "models": ["a", "b"],
        "samples": [{"size_gb": 111.6, "seconds": 24.7},
                    {"size_gb": 453.6, "seconds": 131.0}]}})
    cfg = _cfg(tmp_path, [host_config("A", a.url, node_id=M5_NODE_ID)])
    harness = await ripple_factory(cfg)
    host = harness.host("A")
    assert host.identity_seen == M5_HASH

    # The first read migrated the entry — that is guard 1 doing its work.
    before = open(path, "rb").read()
    assert M5_HASH in yaml.safe_load(before)["nodes"]

    a.state.device_info_status = 401
    caplog.clear()                                # only the 401 tick is measured
    with caplog.at_level(logging.WARNING, logger="ripple.hosts"):
        await host.refresh()

    assert host.identity_seen == M5_HASH          # last known stands
    assert "identity" in host.capabilities
    assert open(path, "rb").read() == before      # nothing written, nothing deleted
    assert not [r for r in caplog.records if "calibration_" in r.getMessage()]


async def test_a_401_from_the_start_deletes_nothing_and_migrates_nothing(
        stub_factory, ripple_factory, tmp_path):
    """Cold start behind a wrong admin key: the store is left exactly as it was."""
    path = _write_calibration(tmp_path, {M5_NODE_ID: {
        "calibrated_at": "2026-11-15T01:03:00+01:00", "calibrated_by": "dashboard",
        "source": "measured", "models": ["a", "b"],
        "samples": [{"size_gb": 111.6, "seconds": 24.7},
                    {"size_gb": 453.6, "seconds": 131.0}]}})
    before = open(path, "rb").read()

    a = stub_factory(models=[], cluster_node_id_status=404,
                     device_info=_device_info(M5_HASH), device_info_status=401)
    cfg = _cfg(tmp_path, [host_config("A", a.url, node_id=M5_NODE_ID)])
    harness = await ripple_factory(cfg)

    assert harness.host("A").identity_seen is None
    assert open(path, "rb").read() == before


# ---------------------------------------------------------------------------
# 4. Two hosts on one identity is reported, not smoothed over
# ---------------------------------------------------------------------------
async def test_two_hosts_on_one_owner_hash_are_reported(
        stub_factory, ripple_factory, tmp_path, caplog):
    """Two identically cloned machines hash identically — say so.

    Both machines in the home lab were born as clones, so this is not a
    hypothetical. RB-9 then sees one machine where there are two and the
    calibration of one is read for the other; a silent fleet would hide that.
    """
    a = stub_factory(models=[], cluster_node_id_status=404,
                     device_info=_device_info(M5_HASH))
    b = stub_factory(models=[], cluster_node_id_status=404,
                     device_info=_device_info(M5_HASH))
    cfg = _cfg(tmp_path, [host_config("A", a.url), host_config("B", b.url)])
    with caplog.at_level(logging.WARNING, logger="ripple.hosts"):
        harness = await ripple_factory(cfg)

    assert harness.host("A").identity_seen == harness.host("B").identity_seen
    notes = [n for n in harness.ripple.fleet.capability_notes
             if n.startswith("identity collision")]
    assert len(notes) == 1, notes
    assert "A" in notes[0] and "B" in notes[0] and M5_HASH[:12] in notes[0]
    assert any("identity collision" in w for w in (await harness.healthz())["warnings"])
    assert [r.getMessage() for r in caplog.records
            if r.getMessage().startswith("identity collision")]


async def test_distinct_hashes_produce_no_collision_note(
        stub_factory, ripple_factory, tmp_path):
    a = stub_factory(models=[], cluster_node_id_status=404,
                     device_info=_device_info(M5_HASH))
    b = stub_factory(models=[], cluster_node_id_status=404,
                     device_info=_device_info(M3_HASH))
    cfg = _cfg(tmp_path, [host_config("A", a.url), host_config("B", b.url)])
    harness = await ripple_factory(cfg)

    assert [h.identity_seen for h in harness.ripple.fleet.hosts] == [M5_HASH, M3_HASH]
    assert not [n for n in harness.ripple.fleet.capability_notes
                if n.startswith("identity collision")]


# ---------------------------------------------------------------------------
# 5. A known host's entries follow it to the new key
# ---------------------------------------------------------------------------
async def test_a_known_hosts_calibration_moves_to_its_owner_hash(
        stub_factory, ripple_factory, tmp_path, caplog):
    """The one-time migration, and every later change of the hash.

    The live file holds both entries under cluster node ids. The host still
    declares that id, so the association is what carries them: the entry is moved
    to the `owner_hash` key, the old key is gone, and the event is logged.
    """
    path = _write_calibration(tmp_path, {
        M5_NODE_ID: {"calibrated_at": "2026-11-15T01:03:00+01:00",
                     "calibrated_by": "dashboard", "source": "measured",
                     "models": ["a", "b"],
                     "samples": [{"size_gb": 111.6, "seconds": 24.7},
                                 {"size_gb": 453.6, "seconds": 131.0}]},
        M3_NODE_ID: {"calibrated_at": "2026-11-15T01:03:00+01:00",
                     "calibrated_by": "dashboard", "source": "measured",
                     "models": ["c"], "samples": [{"size_gb": 50.0, "seconds": 12.0}]},
    })
    a = stub_factory(models=[], cluster_node_id_status=404,
                     device_info=_device_info(M5_HASH))
    cfg = _cfg(tmp_path, [host_config("A", a.url, node_id=M5_NODE_ID)])
    with caplog.at_level(logging.WARNING, logger="ripple.calibration"):
        harness = await ripple_factory(cfg)

    store = harness.ripple.fleet.calibration
    assert M5_HASH in store.nodes
    assert M5_NODE_ID not in store.nodes
    # The other machine's entry is not this host's business.
    assert M3_NODE_ID in store.nodes
    entry = store.nodes[M5_HASH]
    assert entry["host"] == "A"
    assert entry["calibrated_at"] == "2026-11-15T01:03:00+01:00"
    assert len(entry["samples"]) == 2

    # Persisted, not just in memory: the next start must find it there.
    on_disk = yaml.safe_load((tmp_path / "calibration.yaml").read_text())
    assert M5_HASH in on_disk["nodes"]
    assert on_disk["nodes"][M5_HASH]["host"] == "A"
    assert M5_NODE_ID not in on_disk["nodes"]

    assert [r.getMessage() for r in caplog.records
            if r.getMessage().startswith("calibration_migrated host=A")]


async def test_the_migrated_curve_is_what_the_estimate_uses(
        stub_factory, ripple_factory, tmp_path):
    """A carried-over curve that nobody reads would still be an orphan."""
    _write_calibration(tmp_path, {M5_NODE_ID: {
        "calibrated_at": "2026-11-15T01:03:00+01:00", "calibrated_by": "dashboard",
        "source": "measured", "models": ["a", "b"],
        "samples": [{"size_gb": 111.6, "seconds": 24.7},
                    {"size_gb": 453.6, "seconds": 131.0}]}})
    a = stub_factory(models=[], cluster_node_id_status=404,
                     device_info=_device_info(M5_HASH))
    cfg = _cfg(tmp_path, [host_config("A", a.url, node_id=M5_NODE_ID)])
    harness = await ripple_factory(cfg)
    host = harness.host("A")

    assert host.calibration_key() == M5_HASH
    assert engine.source_for(host.calibration, host.calibration_key(),
                             "A") == "measured"
    measured = host.estimate_load_seconds(453.6)
    # The measured curve (131 s · 1.3) and the conservative default are far
    # apart, so this cannot pass by accident.
    assert measured == engine.estimate(host.calibration, M5_HASH, 453.6,
                                       safety_factor=cfg.placement.loading.safety_factor,
                                       max_seconds=cfg.placement.loading.max_seconds)


async def test_a_changed_hash_carries_the_entry_to_the_new_key(
        stub_factory, ripple_factory, tmp_path, caplog):
    """The hash is a foreign product: oMLX may change how it computes it.

    A user who installs an update must not silently lose his measured rates, so
    the entry of a *known* host follows the new key — merged, never overwritten,
    and never left behind under the old one.
    """
    path = _write_calibration(tmp_path, {M5_HASH: {
        "calibrated_at": "2026-11-15T01:03:00+01:00", "calibrated_by": "dashboard",
        "source": "measured", "host": "A", "models": ["a", "b"],
        "samples": [{"size_gb": 111.6, "seconds": 24.7},
                    {"size_gb": 453.6, "seconds": 131.0}]}})
    new_hash = "aa" * 32
    a = stub_factory(models=[], cluster_node_id_status=404,
                     device_info=_device_info(new_hash))
    cfg = _cfg(tmp_path, [host_config("A", a.url, node_id=M5_NODE_ID)])
    with caplog.at_level(logging.WARNING, logger="ripple.calibration"):
        harness = await ripple_factory(cfg)

    store = harness.ripple.fleet.calibration
    assert new_hash in store.nodes and M5_HASH not in store.nodes
    assert store.nodes[new_hash]["host"] == "A"
    assert len(store.nodes[new_hash]["samples"]) == 2
    assert new_hash in yaml.safe_load(open(path))["nodes"]
    assert M5_HASH not in yaml.safe_load(open(path))["nodes"]
    assert [r.getMessage() for r in caplog.records
            if r.getMessage().startswith("calibration_migrated host=A")]


async def test_the_curve_is_found_by_the_host_when_the_identity_is_unknown(
        stub_factory, ripple_factory, tmp_path):
    """An entry already carried over is still found while device-info is 401.

    The key degenerates to the cluster id (or to nothing) while the identity is
    unknown; the association is what keeps the curve readable, so a key rotation
    costs no estimates.
    """
    _write_calibration(tmp_path, {M5_HASH: {
        "calibrated_at": "2026-11-15T01:03:00+01:00", "calibrated_by": "dashboard",
        "source": "measured", "host": "A", "models": ["a", "b"],
        "samples": [{"size_gb": 111.6, "seconds": 24.7},
                    {"size_gb": 453.6, "seconds": 131.0}]}})
    a = stub_factory(models=[], cluster_node_id_status=404,
                     device_info=_device_info(M5_HASH), device_info_status=401)
    cfg = _cfg(tmp_path, [host_config("A", a.url, node_id=M5_NODE_ID)])
    harness = await ripple_factory(cfg)
    host = harness.host("A")

    assert host.identity_seen is None
    assert host.calibration_key() == M5_NODE_ID
    assert engine.source_for(host.calibration, host.calibration_key(),
                             "A") == "measured"
    entry = engine.entry_for(host.calibration, host.calibration_key(), "A")
    assert entry is not None and entry["host"] == "A"


async def test_a_collision_does_not_move_the_other_hosts_entry(
        stub_factory, ripple_factory, tmp_path):
    """Two machines, one hash: the entry stays with the host that measured it."""
    _write_calibration(tmp_path, {M5_HASH: {
        "calibrated_at": "2026-11-15T01:03:00+01:00", "calibrated_by": "dashboard",
        "source": "measured", "host": "A", "models": ["a", "b"],
        "samples": [{"size_gb": 111.6, "seconds": 24.7},
                    {"size_gb": 453.6, "seconds": 131.0}]}})
    a = stub_factory(models=[], cluster_node_id_status=404,
                     device_info=_device_info(M5_HASH))
    b = stub_factory(models=[], cluster_node_id_status=404,
                     device_info=_device_info(M5_HASH))
    cfg = _cfg(tmp_path, [host_config("A", a.url), host_config("B", b.url)])
    harness = await ripple_factory(cfg)

    entry = harness.ripple.fleet.calibration.nodes[M5_HASH]
    assert entry["host"] == "A"
    # B is not silently calibrated with A's numbers...
    assert engine.source_for(harness.host("B").calibration, M5_HASH, "B") == "measured"
    # ... and the collision is what the operator reads instead.
    assert [n for n in harness.ripple.fleet.capability_notes
            if n.startswith("identity collision")]


# ---------------------------------------------------------------------------
# 6. The declared `node_id:` path is not a regression
# ---------------------------------------------------------------------------
async def test_a_host_that_declares_its_node_id_still_resolves(
        stub_factory, ripple_factory, tmp_path):
    """Cluster route alive: the declared id is still verified, as before.

    `identity()` keeps answering the cluster id — that is what makes this path
    work — and the machine identity rides beside it without touching it.
    """
    a = stub_factory(models=[])
    cfg = _cfg(tmp_path, [host_config("A", a.url, node_id=a.state.node_id)])
    harness = await ripple_factory(cfg)
    host = harness.host("A")

    assert host.healthy and host.identity_ok
    assert host.node_id_seen == a.state.node_id
    assert host.identity_seen == M5_HASH            # the stub's owner_hash
    row = host_row(await harness.healthz(), "A")
    assert row["node_id"] == a.state.node_id
    assert row["identity_seen"] == M5_HASH


async def test_a_foreign_machine_behind_the_address_is_still_refused(
        stub_factory, ripple_factory, tmp_path):
    """The one thing the old gate did right: a *wrong* id is still a mismatch."""
    a = stub_factory(models=[])
    cfg = _cfg(tmp_path, [host_config("A", a.url, node_id=M5_NODE_ID)])
    harness = await ripple_factory(cfg)
    host = harness.host("A")

    assert not host.healthy
    assert "identity_mismatch" in (host.last_error or "")
    assert not host.identity_ok


# ---------------------------------------------------------------------------
# 7. The engine, on its own
# ---------------------------------------------------------------------------
def test_adopt_moves_by_association_and_never_by_guess():
    store = engine.Calibration(path=None)
    engine.record(store, M5_NODE_ID, [(111.6, 24.7), (453.6, 131.0)],
                  by="dashboard", when="2026-11-15T01:03:00+01:00", models=["a", "b"])

    assert engine.adopt(store, host="A", identity=None, legacy=[M5_NODE_ID]) == []
    assert M5_NODE_ID in store.nodes                 # unknown identity: no touch

    assert engine.adopt(store, host="B", identity=M5_HASH, legacy=[]) == []
    assert M5_NODE_ID in store.nodes                 # not B's entry: no touch

    assert engine.adopt(store, host="A", identity=M5_HASH, legacy=[M5_NODE_ID]) \
        == [M5_NODE_ID]
    assert M5_NODE_ID not in store.nodes
    assert store.nodes[M5_HASH]["host"] == "A"
    assert store.nodes[M5_HASH]["samples"] == [(111.6, 24.7), (453.6, 131.0)]


def test_adopt_merges_two_measurements_of_the_same_machine():
    store = engine.Calibration(path=None)
    engine.record(store, M5_HASH, [(111.6, 20.0)], by="dashboard",
                  when="2026-12-01T10:00:00+01:00", models=["a"], host="A")
    engine.record(store, M5_NODE_ID, [(111.6, 24.7), (453.6, 131.0)], by="dashboard",
                  when="2026-11-15T01:03:00+01:00", models=["a", "b"])

    engine.adopt(store, host="A", identity=M5_HASH, legacy=[M5_NODE_ID])

    entry = store.nodes[M5_HASH]
    # The same size keeps the *slower* sample: a curve may err long, never short.
    assert (111.6, 24.7) in entry["samples"]
    assert (453.6, 131.0) in entry["samples"]
    assert entry["calibrated_at"] == "2026-12-01T10:00:00+01:00"


def test_collisions_names_every_identity_reported_twice():
    assert engine.collisions({"A": M5_HASH, "B": M3_HASH}) == {}
    assert engine.collisions({"A": M5_HASH, "B": M5_HASH}) == {M5_HASH: ["A", "B"]}
    assert engine.collisions({"A": M5_HASH, "B": "", "C": M5_HASH}) == \
        {M5_HASH: ["A", "C"]}
