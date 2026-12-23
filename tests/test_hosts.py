"""A node that was updated and came back: the facts are read again (issue #86).

The version used to be read in exactly one place, `resolve()`. A node that is
updated and restarted cleanly is back within seconds — too short for the flap
guard to ever call it `down` — so `resolve()` never ran again and `/healthz`, the
fleet card and `docs/measurements.md` kept reporting the old engine (`0.8.0rc1`
while the node ran `0.8.0`).

What this file measures is the pair of properties that make the fix right rather
than merely louder:

- **the transition** — `down`/`degraded`/`loading` → `healthy` re-reads what the
  node says (version, model list, capabilities, memory), so the change is visible
  within one discovery interval, without restarting RIPPLE;
- **not the poll** — a node that stays healthy is *not* re-read, because that
  would be a request per node per interval for data that changes when an operator
  updates a machine. The counts below are the whole point of the second half.
"""

from __future__ import annotations

import logging
import time

import pytest

from ripple.config import HostConfig, PlacementConfig
from ripple.curve import CurveStore
from ripple.hosts import (CURVE_FLUSH_SECONDS, CURVE_MIN_BUCKETS,
                          OFFLOAD_REFRESH_SECONDS, PHASE_PP, PHASE_TG,
                          RATE_MAX_AGE_SECONDS, HostRuntime)
from ripple.sizes import SizeEstimate
from ripple.stats import series_entry, series_path

from tests.support import (StubModel, closed_port, host_config, host_row,
                           make_config, stub_model_loaded)

OLD = "0.8.0rc1"
NEW = "0.8.0"


def _one_host(stub, **placement) -> object:
    return make_config(
        [host_config("A", stub.url, node_id=stub.state.node_id)],
        placement=PlacementConfig(**placement) if placement else None)


# ---------------------------------------------------------------------------
# 1. The transition that never reaches `down` (the reported case)
# ---------------------------------------------------------------------------
async def test_a_clean_restart_updates_the_version_without_a_resolve(
        stub_factory, ripple_factory):
    """One failed probe, then healthy again: `degraded` → `healthy`, no `down`.

    This is the shape of a node update — the service is gone for a few seconds,
    so the flap guard never fires and `resolve()` never runs. The version must
    follow anyway, in `/healthz` (which is what the fleet card renders).
    """
    a = stub_factory(models=[stub_model_loaded("m1")])
    harness = await ripple_factory(_one_host(a))
    host = harness.host("A")

    assert host.version == OLD
    assert host_row(await harness.healthz(), "A")["version"] == OLD

    a.state.health_status = "error"           # the node goes away ...
    await host.refresh()
    assert host.status == "degraded"          # ... but not far enough to be `down`
    assert host.version == OLD

    a.state.version = NEW                     # ... and comes back updated
    a.state.health_status = "healthy"
    await host.refresh()

    assert host.status == "healthy"
    assert host.version == NEW
    assert host_row(await harness.healthz(), "A")["version"] == NEW


# ---------------------------------------------------------------------------
# 2. The other path: `down` → healthy, so `resolve()` and the transition agree
# ---------------------------------------------------------------------------
async def test_a_node_that_was_down_reports_the_version_it_came_back_with(
        stub_factory, ripple_factory):
    a = stub_factory(models=[stub_model_loaded("m1")])
    harness = await ripple_factory(_one_host(a, flap_guard_failures=2))
    host = harness.host("A")
    assert host.version == OLD

    a.state.health_status = "error"
    await host.refresh()
    await host.refresh()                      # the flap guard has now said `down`
    assert host.status == "down"

    a.state.version = NEW
    a.state.health_status = "healthy"
    await host.refresh()

    assert host.status == "healthy"
    assert host.version == NEW
    assert host_row(await harness.healthz(), "A")["version"] == NEW


# ---------------------------------------------------------------------------
# 3. A change is one log line, both values, once
# ---------------------------------------------------------------------------
async def test_a_version_change_is_logged_once_with_both_values(
        stub_factory, ripple_factory, caplog):
    a = stub_factory(models=[stub_model_loaded("m1")])
    harness = await ripple_factory(_one_host(a))
    host = harness.host("A")

    a.state.health_status = "error"
    await host.refresh()

    caplog.clear()
    with caplog.at_level(logging.INFO, logger="ripple.hosts"):
        a.state.version = NEW
        a.state.health_status = "healthy"
        await host.refresh()
        # A node that stays on the new version must not repeat it.
        await host.refresh()

    lines = [r.getMessage() for r in caplog.records
             if r.getMessage().startswith("version host=")]
    assert lines == [f"version host=A old={OLD} new={NEW}"]


# ---------------------------------------------------------------------------
# 4. The other half: a node that stays healthy is not re-read
# ---------------------------------------------------------------------------
async def test_a_node_that_stays_healthy_is_not_re_read(stub_factory, ripple_factory):
    """Three intervals, no transition: the counts must not move.

    `/api/status` (where `version()` reads from) and `/v1/models` are the
    two requests the re-read costs. Over three intervals of a node that stays
    healthy, neither may grow — and `/v1/models/status`, which the probe loop
    reads on every tick anyway, may grow by exactly one per tick, so a re-read
    hidden inside the steady path would still show up here.
    """
    a = stub_factory(models=[stub_model_loaded("m1")])
    harness = await ripple_factory(_one_host(a))
    host = harness.host("A")

    before = {name: a.state.count(name) for name in ("identity", "models", "status")}
    for _ in range(3):
        await host.refresh()
    after = {name: a.state.count(name) for name in ("identity", "models", "status")}

    assert after["identity"] == before["identity"]      # no version request
    assert after["models"] == before["models"]          # no /v1/models request
    assert after["status"] == before["status"] + 3      # exactly one per tick
    assert host.version == OLD


# ---------------------------------------------------------------------------
# 5. The model list follows the node too, not only on a `resolve()`
# ---------------------------------------------------------------------------
async def test_the_model_list_is_re_read_on_the_transition(stub_factory, ripple_factory):
    """A node that comes back with one model fewer reports the new list.

    `models_read_at` is asserted as well: the list has to be read on the
    transition even though it was read successfully before and never produced an
    error — that is the condition the old code keyed on.
    """
    a = stub_factory(models=[stub_model_loaded("m1"), stub_model_loaded("m2")])
    harness = await ripple_factory(_one_host(a))
    host = harness.host("A")
    assert set(host.models) == {"m1", "m2"}
    read_at = host.models_read_at

    a.state.health_status = "error"
    await host.refresh()

    a.state.models = [stub_model_loaded("m1")]     # the update dropped one
    a.state.health_status = "healthy"
    await host.refresh()

    assert set(host.models) == {"m1"}
    assert host.models_read_at > read_at
    assert host.model_available("m1") is True
    assert host.model_available("m2") is False
    row = host_row(await harness.healthz(), "A")
    assert row["models_available"] == 1
    assert row["models_loaded"] == ["m1"]


# ---------------------------------------------------------------------------
# 6. And the capabilities, which were only ever probed at start-up
# ---------------------------------------------------------------------------
async def test_the_capabilities_are_re_read_on_the_transition(stub_factory,
                                                             ripple_factory):
    """A node whose admin key arrives late gains `residency` on its next transition.

    Before issue #86 the capability set was probed once (`Fleet.start()`), so a
    node that was updated — or one that got its oMLX admin key after RIPPLE
    started — stayed "cannot report residency" for the lifetime of the process,
    and FA-18 stayed switched off fleet-wide.
    """
    a = stub_factory(models=[stub_model_loaded("m1")], models_status_code=401)
    harness = await ripple_factory(_one_host(a))
    host = harness.host("A")
    assert "residency" not in host.capabilities
    assert host.model_list_unreadable is True

    a.state.models_status_code = 200          # the key is there now
    a.state.health_status = "error"
    await host.refresh()
    a.state.health_status = "healthy"
    await host.refresh()

    assert "residency" in host.capabilities
    assert host.model_list_unreadable is False
    assert host_row(await harness.healthz(), "A")["capabilities"] == \
        sorted(host.capabilities)


# ---------------------------------------------------------------------------
# The concurrency curve per model (issue #80)
# ---------------------------------------------------------------------------
def _bare_host() -> HostRuntime:
    cfg = HostConfig(name="N", addresses=["http://n.test:8000"])
    h = HostRuntime(cfg=cfg, client=None)
    h.healthy = True
    h.status = "healthy"
    h.identity_ok = True
    return h


def _seed(h: HostRuntime, model: str, points: dict[int, float], *, base: float) -> None:
    step = 0
    for n, rate in sorted(points.items()):
        for _ in range(CURVE_MIN_BUCKETS):
            h.series_ring.add(model, float(n), rate, now=base - 600 + step * 5)
            step += 1


def test_the_curve_is_per_model_and_does_not_mix_two_speeds() -> None:
    """One box, two models, two very different rates.

    A 400 GB DeepSeek and a 9B Qwen on the same host do not share a curve: the
    mean over both describes neither, so the decision asks for the model it is
    about. Without a model the answer stays the node's own (the `/healthz` view),
    which is the old behaviour and must not change.
    """
    import time
    h = _bare_host()
    base = time.time()
    _seed(h, "deepseek", {1: 12.0, 2: 11.0}, base=base)
    _seed(h, "qwen", {1: 77.4, 2: 60.0}, base=base)

    assert h.curve(model="qwen") == {1.0: 77.4, 2.0: 60.0}
    assert h.curve(model="deepseek") == {1.0: 12.0, 2.0: 11.0}
    # Across all models: the mean of both, which is exactly the number nobody
    # should decide on.
    assert h.curve()[1.0] == 44.7


def test_relative_load_per_model_uses_that_models_own_rate() -> None:
    """`relative_load(model)` = 1 − that model's EMA / that model's capability.

    The M5 case from the issue: 77.4 tok/s alone, 64.7 now → 0.164. The other
    model on the same box is untouched by that, and its own load is its own.
    """
    import time
    h = _bare_host()
    base = time.time()
    _seed(h, "qwen", {1: 77.4}, base=base)
    _seed(h, "deepseek", {1: 12.0}, base=base)
    h.metrics["qwen"] = {"tg_tps": 64.7, "tg_samples": 5}
    h.metrics["deepseek"] = {"tg_tps": 6.0, "tg_samples": 5}

    assert h.relative_load("qwen") == 0.1641
    assert h.relative_load("deepseek") == 0.5
    assert h.capability_rate("qwen") == 77.4
    # Without a model the old behaviour is unchanged, and this is what it costs:
    # the denominator is the mean of both curves (44.7) and the numerator the
    # served model's EMA (deepseek, 6.0) — a ratio between two different models.
    # Nothing breaks because of it; the optimizer just must not decide on it.
    assert h.relative_load() == 0.8658


def test_a_model_without_a_curve_has_no_load_and_no_capability() -> None:
    """No measurement is `None`, never a guessed rate — the optimizer's rule."""
    import time
    h = _bare_host()
    _seed(h, "qwen", {2: 60.0}, base=time.time())   # no n = 1 point
    h.metrics["qwen"] = {"tg_tps": 30.0, "tg_samples": 5}

    assert h.capability_rate("qwen") is None
    assert h.relative_load("qwen") is None
    assert h.curve(model="deepseek") == {}


# ---------------------------------------------------------------------------
# The curve survives a restart (issue #210)
#
# The ring is an hour of memory; a restart empties it, and `decide_migration`
# then had no `rate_h(5)` to price a move with — `no_curve src n=5`, for as long
# as it took the node to run the same model three times at the same concurrency.
# The store fills that hole, and these tests pin the two halves of the promise:
# the merge is live-first, and a fresh process prices from the file.
# ---------------------------------------------------------------------------
def test_the_curve_merges_the_ring_over_the_persisted_store(tmp_path):
    """Live wins per level, the file fills the rest — and only for that model."""
    import time
    store = CurveStore(tmp_path / "curve.json")
    store.record("N", "qwen", 1, 60.0, 9)       # stale: the ring knows better now
    store.record("N", "qwen", 5, 30.0, 3)       # the ring never saw n = 5
    h = _bare_host()
    h.curve_store = store
    _seed(h, "qwen", {1: 77.4}, base=time.time())

    assert h.curve(model="qwen") == {1.0: 77.4, 5.0: 30.0}
    assert h.curve_levels("qwen") == [1, 5]
    # A model the store says nothing about stays empty: the merge must not leak
    # one model's price into another's decision.
    assert h.curve(model="deepseek") == {}
    assert h.curve_levels("deepseek") == []


def test_without_a_model_the_persisted_curve_means_across_models(tmp_path):
    """The node's own answer stays what `/healthz` always reported: a mean.

    A level the ring has no point for is filled from the file, and the file
    knows two models there — so the level is the plain mean of both, exactly the
    way the live curve means buckets of different models. A level the ring *did*
    measure stays the ring's answer: the merge adds levels, it does not rewrite
    the ones the live curve already reports.
    """
    import time
    store = CurveStore(tmp_path / "curve.json")
    store.record("N", "qwen", 1, 77.4, 3)
    store.record("N", "deepseek", 1, 12.0, 3)
    h = _bare_host()
    h.curve_store = store
    _seed(h, "qwen", {2: 60.0}, base=time.time())

    assert h.curve() == {1.0: 44.7, 2.0: 60.0}
    assert h.curve_levels() == [1, 2]


def test_capability_rate_survives_a_restart(tmp_path):
    """A new process, an empty ring, and the file still prices the node.

    This is the reported failure: `relative_load` divides by `rate_h(1)`, and
    after a restart that denominator was `None` until the node had decoded again.
    The fresh `HostRuntime` below shares nothing with the one that measured —
    only the file.
    """
    path = tmp_path / "curve.json"
    before = CurveStore(path)
    before.record("N", "qwen", 1, 77.4, 6)
    assert before.save() is True

    h = _bare_host()                    # a fresh process: empty ring, same file
    h.curve_store = CurveStore.load(path)
    h.metrics["qwen"] = {"tg_tps": 64.7, "tg_samples": 5}

    assert h.series_ring.points() == []
    assert h.capability_rate("qwen") == 77.4
    assert h.relative_load("qwen") == 0.1641


def test_the_curve_names_the_newest_stamp_of_the_levels_in_force(tmp_path):
    """#223: one scalar — the newest `measured_at` behind the levels, or `None`.

    The card prints `1–4 parallel` and, after a restart, "no measurement since
    the restart": without an age the operator cannot tell a five-minute curve
    from a two-day one. The answer is the newest stamp of the levels `curve()`
    has, never the per-level rates — `/healthz` is polled every 2 s and does
    not need the store.
    """
    path = tmp_path / "curve.json"
    before = CurveStore(path)
    before.record("N", "qwen", 1, 77.4, 6, measured_at="2026-12-05T09:00:00Z")
    before.record("N", "qwen", 2, 60.0, 6, measured_at="2026-12-05T10:00:00Z")
    assert before.save() is True

    h = _bare_host()                    # a fresh process: empty ring, same file
    h.curve_store = CurveStore.load(path)

    assert h.curve_levels() == [1, 2]
    assert h.curve_measured_at() == "2026-12-05T10:00:00Z"
    # per model: the same question about that model's levels alone
    assert h.curve_measured_at("qwen") == "2026-12-05T10:00:00Z"
    assert h.curve_measured_at("deepseek") is None


def test_without_a_curve_the_stamp_is_none_and_not_a_made_up_now():
    """No curve, no date: `None`, not the moment the question was asked.

    The page draws no sub-label for `None`, and an invented "now" would claim a
    measurement that does not exist — the same rule as `capability_rate`.
    """
    h = _bare_host()

    assert h.curve_levels() == []
    assert h.curve_measured_at() is None


def test_a_tick_files_the_rings_curve_into_the_store(tmp_path):
    """The feedback loop: what the ring measures reaches the file, by itself.

    Without this the store would only ever be filled by a calibration run, and
    the live curve — the one the optimizer is supposed to decide on — would
    still die with the process.
    """
    import time
    path = tmp_path / "curve.json"
    h = _bare_host()
    h.curve_store = CurveStore(path)
    base = time.time()
    _seed(h, "qwen", {1: 77.4, 2: 60.0}, base=base)
    h.metrics["qwen"] = {"tg_tps": 77.4, "tg_samples": 5}
    h.phases["qwen"] = {"tg": 1}

    h._sample_series(now=base)

    points = h.curve_store.points("N", "qwen")
    assert points[1.0].rate == 77.4
    assert points[1.0].samples == CURVE_MIN_BUCKETS + 1   # the tick's own bucket
    assert points[2.0].rate == 60.0
    assert path.is_file()


def test_a_second_tick_inside_the_minute_records_nothing(tmp_path):
    """The throttle is per (host, model): a 5 s bucket is not worth a write."""
    import time
    path = tmp_path / "curve.json"
    h = _bare_host()
    h.curve_store = CurveStore(path)
    clock = [1_000.0]
    h.monotonic = lambda: clock[0]
    # A minute in the past: the ring's window ends at the wall clock, and a
    # bucket stamped in the future is not in it yet.
    base = time.time() - 60
    _seed(h, "qwen", {1: 77.4}, base=base)
    h.metrics["qwen"] = {"tg_tps": 77.4, "tg_samples": 5}
    h.phases["qwen"] = {"tg": 1}
    h._sample_series(now=base)

    # A level the ring learns about after the first flush, one second later.
    for step in range(CURVE_MIN_BUCKETS):
        h.series_ring.add("qwen", 3.0, 45.0, now=base + 10 + step * 5)
    clock[0] += 1.0
    h._sample_series(now=base + 1)
    assert 3.0 not in h.curve_store.points("N", "qwen")

    # Past the window the same level is filed.
    clock[0] += CURVE_FLUSH_SECONDS
    h._sample_series(now=base + 25)
    assert h.curve_store.points("N", "qwen")[3.0].rate == 45.0


def test_a_stable_level_is_not_rewritten(tmp_path):
    """Only news is recorded: a level that did not move is already on disk."""
    import time
    h = _bare_host()
    h.curve_store = CurveStore(tmp_path / "curve.json")
    clock = [1_000.0]
    h.monotonic = lambda: clock[0]
    base = time.time() - 120
    _seed(h, "qwen", {1: 77.4}, base=base)
    h.metrics["qwen"] = {"tg_tps": 77.4, "tg_samples": 5}
    h.phases["qwen"] = {"tg": 1}
    h._sample_series(now=base)
    first = h.curve_store.points("N", "qwen")[1.0]

    # The next tick a minute later adds one more bucket at the same rate: the
    # level is visible to the ring, and the flush still has nothing new to say.
    clock[0] += CURVE_FLUSH_SECONDS
    h._sample_series(now=base + 60)
    again = h.curve_store.points("N", "qwen")[1.0]

    # Same measurement, so neither the rate nor the sample count moved — a
    # second record would claim a `measured_at` for a number nobody re-measured.
    assert again.rate == first.rate
    assert again.samples == first.samples
    assert again.measured_at == first.measured_at


async def test_the_fleet_hands_its_one_store_to_every_host():
    """One store, one file: two writers would each drop the other's nodes.

    The wiring is the feature — a host without the store is a host whose curve
    still dies with the process — so it is asserted where it is made.
    """
    from pathlib import Path

    from ripple.hosts import Fleet
    from ripple.stats import Stats

    cfg = make_config([host_config("A", "http://127.0.0.1:1"),
                       host_config("B", "http://127.0.0.1:2")])
    fleet = Fleet(cfg, Stats())
    try:
        assert fleet.curves.path == Path(cfg.placement.curve_file).expanduser()
        assert [h.curve_store for h in fleet.hosts] == [fleet.curves, fleet.curves]
    finally:
        await fleet.client.aclose()


# ---------------------------------------------------------------------------
# 7. The fleet's intersection follows the node (issue #88)
#
# #86 taught a node to re-read its capabilities on the transition into
# `healthy`. The node's own view followed; the *fleet's* did not — `Fleet
# .capabilities` (the intersection every routing decision is checked against)
# was computed in `start()` and `add()` only, so a node that lost or gained
# `residency` on an update left the fleet on the old set until RIPPLE restarted.
# The two tests below hold both directions, and the third holds the price: the
# change is reported on the transition, not bought with a request per poll.
# ---------------------------------------------------------------------------
async def test_a_node_that_loses_residency_takes_it_out_of_the_fleet(
        stub_factory, ripple_factory, caplog):
    a = stub_factory(models=[stub_model_loaded("m1")])
    harness = await ripple_factory(_one_host(a))
    host = harness.host("A")
    assert "residency" in harness.ripple.fleet.capabilities
    assert (await harness.healthz())["capabilities"]["residency"] is True

    caplog.clear()
    with caplog.at_level(logging.INFO, logger="ripple.hosts"):
        a.state.models_status_code = 401      # the update came back without the key
        a.state.health_status = "error"
        await host.refresh()
        a.state.health_status = "healthy"
        await host.refresh()                  # the transition re-reads the node
        await host.refresh()                  # a steady tick must not repeat it

    assert "residency" not in host.capabilities
    assert "residency" not in harness.ripple.fleet.capabilities
    caps = (await harness.healthz())["capabilities"]
    assert caps["residency"] is False
    assert caps["eviction_guard"] is False
    lines = [r.getMessage() for r in caplog.records
             if r.getMessage().startswith("capabilities changed")]
    assert lines == ["capabilities changed host=A availability=off "
                     "prefix_cache=off residency=off"]


async def test_a_node_that_gains_residency_gives_it_back_to_the_fleet(
        stub_factory, ripple_factory, caplog):
    """The other direction: the key arrives late, the fleet gains the capability.

    Same shape as `test_the_capabilities_are_re_read_on_the_transition` above,
    one level up: not the host row but the intersection `/healthz` reports and
    placement checks.
    """
    a = stub_factory(models=[stub_model_loaded("m1")], models_status_code=401)
    harness = await ripple_factory(_one_host(a))
    host = harness.host("A")
    assert "residency" not in harness.ripple.fleet.capabilities

    caplog.clear()
    with caplog.at_level(logging.INFO, logger="ripple.hosts"):
        a.state.models_status_code = 200
        a.state.health_status = "error"
        await host.refresh()
        a.state.health_status = "healthy"
        await host.refresh()

    assert "residency" in harness.ripple.fleet.capabilities
    caps = (await harness.healthz())["capabilities"]
    assert caps["residency"] is True
    assert caps["eviction_guard"] is True
    lines = [r.getMessage() for r in caplog.records
             if r.getMessage().startswith("capabilities changed")]
    assert lines == ["capabilities changed host=A availability=on "
                     "prefix_cache=on residency=on"]


def test_the_change_line_names_the_capability_and_the_direction(caplog) -> None:
    """One line, with the capability and the direction (the format #88 asks for).

    `capabilities changed host=M5 residency=on` — not a diff, not a repeat. The
    first read of a node is not a change (there is nothing to compare it
    against), and a set that stays as it is says nothing.
    """
    h = HostRuntime(cfg=HostConfig(name="M5", addresses=["http://m5.test:8000"]),
                    client=None)
    with caplog.at_level(logging.INFO, logger="ripple.hosts"):
        h._note_capabilities(frozenset({"residency", "capacity"}))   # first read
        h._note_capabilities(frozenset({"residency", "capacity"}))   # unchanged
        h._note_capabilities(frozenset({"capacity"}))                # lost
        h._note_capabilities(frozenset({"capacity"}))                # still lost
        h._note_capabilities(frozenset({"capacity", "residency"}))   # gained

    lines = [r.getMessage() for r in caplog.records
             if r.getMessage().startswith("capabilities changed")]
    assert lines == ["capabilities changed host=M5 residency=off",
                     "capabilities changed host=M5 residency=on"]


async def test_a_steady_state_does_not_probe_the_capabilities(
        stub_factory, ripple_factory):
    """Three ticks without a transition: not one request more than before #88.

    `/v1/models` is the request a capability probe costs (`probe_capabilities`
    reads the list to decide `availability`); it must not move. `/v1/models
    /status` is the poll's own read and moves by exactly one per tick.
    """
    a = stub_factory(models=[stub_model_loaded("m1")])
    harness = await ripple_factory(_one_host(a))
    host = harness.host("A")
    caps, fleet_caps = set(host.capabilities), set(harness.ripple.fleet.capabilities)

    before = {n: a.state.count(n) for n in ("identity", "models", "status")}
    for _ in range(3):
        await host.refresh()
    after = {n: a.state.count(n) for n in ("identity", "models", "status")}

    assert after["models"] == before["models"]           # no capability probe
    assert after["identity"] == before["identity"]       # no re-read of the version
    assert after["status"] == before["status"] + 3       # exactly one per tick
    assert set(host.capabilities) == caps
    assert set(harness.ripple.fleet.capabilities) == fleet_caps



# ---------------------------------------------------------------------------
# One reporting state (issue #90)
# ---------------------------------------------------------------------------
async def test_the_reporting_state_has_one_order(stub_factory, ripple_factory):
    """A drain outranks a disable, which outranks a window, which outranks the probe.

    `reporting_state()` is the only place this order is written down: `/healthz`
    reads it through `to_dict()` and the admin maintenance view calls it directly,
    so the two cannot drift apart. The probe verdict stays in `status`.
    """
    a = stub_factory(models=[stub_model_loaded("m1")])
    harness = await ripple_factory(_one_host(a))
    host = harness.host("A")
    assert host.reporting_state() == "healthy"

    host.maintenance = {"node": "A", "until": None}
    assert host.reporting_state() == "maintenance"

    host.cfg.enabled = False
    assert host.reporting_state() == "disabled"

    host.begin_drain(30)
    assert host.reporting_state() == "draining"
    assert host.status == "healthy"          # the probe verdict is never overwritten
    host.end_drain()


# ---------------------------------------------------------------------------
# 12. A capability note that does not change is not repeated (issue #170)
# ---------------------------------------------------------------------------
async def test_an_unchanged_capability_note_is_logged_once(
        stub_factory, ripple_factory, caplog, monkeypatch):
    """The same unreadable model list was logged on every refresh.

    Measured in an `init` check on 23.11.: two identical pairs of
    `capability host=… availability missing` / `residency missing` lines for one
    node, because `_read_capabilities` logged its notes unconditionally while
    `_note_model_list` had logged on the transition all along.
    """
    from ripple import hosts as hosts_module

    a = stub_factory(models=[stub_model_loaded("m1")])
    harness = await ripple_factory(_one_host(a))
    host = harness.host("A")
    notes = ["availability missing: /v1/models unreadable (HTTPStatusError)",
             "residency missing: no loaded models with size readable"]

    async def fake_probe(backend, *, health=None):
        return frozenset(), list(notes), []

    monkeypatch.setattr(hosts_module, "probe_capabilities", fake_probe)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="ripple.hosts"):
        await host._read_capabilities()
        await host._read_capabilities()
        await host._read_capabilities()

    lines = [r.getMessage() for r in caplog.records
             if r.getMessage().startswith("capability host=")]
    assert len(lines) == len(notes), lines
    assert all(host.cfg.name in line for line in lines)


# ---------------------------------------------------------------------------
# 13. A node that only resolves after start-up joins the intersection (#190)
# ---------------------------------------------------------------------------
async def test_a_node_that_resolves_late_joins_the_fleet_intersection(
        stub_factory, ripple_factory, caplog):
    """The start-up read is a node's first read *and* the fleet's only chance.

    Measured on the live instance 24.11.2026: neither node was resolvable when
    the process started (oMLX was still coming up, `unresolved host=… node_id
    unreadable`), so `_resolve_all()` built an empty intersection. Both nodes
    resolved minutes later and reported all six capabilities — and the fleet
    stayed empty for ever, because the first read of a node was "not a change"
    and never told the fleet. `/healthz` then showed `capabilities.*: false`
    while every host row listed six: FA-18 off, RB-9 unverified, no restart
    that would fix it short of one that is not allowed to happen.
    """
    a = stub_factory(models=[stub_model_loaded("m1")])
    cfg = make_config([host_config("A", f"http://127.0.0.1:{closed_port()}",
                                   node_id=a.state.node_id)])
    harness = await ripple_factory(cfg)
    host = harness.host("A")

    # At start-up there is nothing to intersect: the node never answered.
    assert host.backend is None
    assert harness.ripple.fleet.capabilities == frozenset()
    assert (await harness.healthz())["capabilities"]["residency"] is False

    caplog.clear()
    with caplog.at_level(logging.INFO, logger="ripple.hosts"):
        host.cfg.addresses[:] = [a.url]      # the node answers from now on
        await host.refresh()                 # no restart, one discovery tick

    assert host.status == "healthy"
    assert "residency" in host.capabilities
    assert set(harness.ripple.fleet.capabilities) == set(host.capabilities)
    caps = (await harness.healthz())["capabilities"]
    assert caps["residency"] is True
    assert caps["eviction_guard"] is True
    # The first read is still not a *change*: the fleet hears about it, the
    # operator does not get a "changed" line for a set that never changed.
    lines = [r.getMessage() for r in caplog.records
             if r.getMessage().startswith("capabilities changed")]
    assert lines == []


async def test_a_re_resolve_does_not_open_a_hole_in_the_intersection(
        stub_factory, ripple_factory, monkeypatch):
    """A second `resolve()` swaps in a backend that knows no capability yet.

    `Backend.capabilities` starts empty on a fresh object, so in the window
    between the swap and the re-read the host answers `frozenset()` — and any
    other node that recomputes in that window (a capability change, an `add()`,
    the `_resolve_all()` pass itself) pulls the fleet's intersection down to
    nothing and logs `fleet_capabilities lost=…` about a node that can do
    everything. The set the node last reported therefore travels into the new
    backend (issue #190).
    """
    a = stub_factory(models=[stub_model_loaded("m1")])
    harness = await ripple_factory(_one_host(a))
    host = harness.host("A")
    fleet = harness.ripple.fleet
    before = set(fleet.capabilities)
    assert "residency" in before
    old = host.backend

    # Observe the window between the swap and the re-read: what a concurrent
    # recompute would have intersected, and what it would have left behind.
    real = host._read_capabilities
    seen: list[frozenset[str]] = []

    async def spy(health=None):
        seen.append(host.capabilities)
        fleet._recompute_capabilities()
        seen.append(fleet.capabilities)
        await real(health)

    monkeypatch.setattr(host, "_read_capabilities", spy)
    await host.reinit()                      # drop the resolution, probe again

    assert host.backend is not old
    assert seen[0] == frozenset(before)      # the fresh backend is not empty
    assert seen[1] == frozenset(before)      # … and the fleet keeps the set
    assert set(fleet.capabilities) == before


# ---------------------------------------------------------------------------
# 3. A profile is not a second engine (issue #195)
# ---------------------------------------------------------------------------
GB = 10**9


async def test_a_profile_row_does_not_add_memory_twice(
        stub_factory, ripple_factory):
    """One 112 GB engine with two profiles is 112 GB, not 336 GB.

    oMLX builds a profile row (`X:agent`, `X:think-1m`) as a copy of the source
    model's status, `actual_size` included, so summing every resident row
    charged the engine once per profile. The user saw 449.6 GB against a
    260.4 GB ceiling (172.7 %) while oMLX's own `current_model_memory` said
    40 %. The payload's `source_model_id` is the only marker: the row is a view
    of a model already counted.
    """
    a = stub_factory(
        models=[
            stub_model_loaded("X", estimated_size=112 * GB),
            stub_model_loaded("X:agent", estimated_size=112 * GB,
                              source_model_id="X"),
            stub_model_loaded("X:think-1m", estimated_size=112 * GB,
                              source_model_id="X"),
        ],
        final_ceiling=260_400_000_000,
    )
    harness = await ripple_factory(_one_host(a))
    host = harness.host("A")

    assert host.used_bytes_measured() == 112 * GB
    row = host_row(await harness.healthz(), "A")
    assert row["used_bytes_measured"] == 112 * GB
    # The card's percentage is measured against the ceiling; before the fix it
    # read 129 %, which is the number the user reported.
    assert row["used_bytes_measured"] / row["ceiling_bytes"] < 1.0


async def test_two_different_models_still_add_up(stub_factory, ripple_factory):
    """The guard against over-correcting: only a profile row is skipped.

    A second engine is a real resident model and must keep its `actual_size` in
    the sum, even when both rows are loaded side by side.
    """
    a = stub_factory(models=[
        stub_model_loaded("m1", estimated_size=112 * GB),
        stub_model_loaded("m2", estimated_size=8 * GB),
    ])
    harness = await ripple_factory(_one_host(a))
    host = harness.host("A")

    assert host.used_bytes_measured() == 120 * GB


# ---------------------------------------------------------------------------
# 4. The cluster facts reach the payload (issue #194)
# ---------------------------------------------------------------------------
DEPLOYMENT = {
    "deployment_id": "dep-194",
    "world_size": 2,
    "tensor_parallel_size": 2,
    "pipeline_stages": 1,
    "strategy": "tensor_parallel",
    "backend": "mlx",
    "target_context_tokens": 131072,
    "profile": "cluster",
}


def _model_host_row(health: dict, model_id: str, name: str) -> dict:
    """The per-host row of one model in `/healthz → models[]`."""
    for entry in health["models"]:
        if entry["id"] != model_id:
            continue
        for row in entry["hosts"]:
            if row["host"] == name:
                return row
    raise AssertionError(f"model {model_id!r} is missing host {name!r} in /healthz")


async def test_healthz_reports_a_coordinators_cluster_facts(
        stub_factory, ripple_factory):
    """A stub that says `distributed: true` shows both fields in `/healthz`.

    The fields are per node, not per model: only the coordinator holds the
    deployment record, so the row that carries it is `models[].hosts[]` — the
    same place `actual_size` and `routable` live (issue #194).
    """
    a = stub_factory(models=[
        stub_model_loaded("big", distributed=True, cluster=DEPLOYMENT),
    ])
    harness = await ripple_factory(_one_host(a))

    row = _model_host_row(await harness.healthz(), "big", "A")
    assert row["distributed"] is True
    assert row["cluster"] == DEPLOYMENT


async def test_healthz_says_false_and_null_without_a_deployment(
        stub_factory, ripple_factory):
    """A plain node answers `false`/`null` — the measured 25.11.2026 shape.

    The keys are always present in the payload so a client never has to tell
    "absent" from "not a coordinator"; only the *values* differ.
    """
    a = stub_factory(models=[stub_model_loaded("big")])
    harness = await ripple_factory(_one_host(a))

    row = _model_host_row(await harness.healthz(), "big", "A")
    assert row["distributed"] is False
    assert row["cluster"] is None



# ---------------------------------------------------------------------------
# 5. A cluster is one logical node (issue #194, steps 3-5)
# ---------------------------------------------------------------------------
def _cluster_config(*stubs, declared: dict[str, str] | None = None) -> HostConfig:
    """One cluster host over several stubs, in the order given.

    `declared` is what the operator would write in `member_ids`; the default is
    the honest one (every stub under its own id). `node_id` is the coordinator's
    — the machine the deployment activates on, and the one the host serves
    through until a `distributed` flag says otherwise.
    """
    addresses = [s.url for s in stubs]
    ids = declared if declared is not None else {s.url: s.state.node_id for s in stubs}
    return host_config("C", addresses, node_id=stubs[0].state.node_id,
                       cluster=True, member_ids=ids)


async def test_two_machines_behind_one_host_resolve_as_one_node(stub_factory,
                                                               ripple_factory):
    """Two ids, two addresses, one host — and one row in `/healthz`.

    This is the gate `resolve()` used to close on every second machine: an
    address answering with a foreign `node_id` was `identity_mismatch`. A
    cluster declares one id per address instead, so both answers are the truth
    the configuration predicted.
    """
    a = stub_factory(models=[stub_model_loaded("big")])
    b = stub_factory(models=[stub_model_loaded("big")])
    harness = await ripple_factory(make_config([_cluster_config(a, b)]))
    host = harness.host("C")

    assert [m.address for m in host.members] == [a.url, b.url]
    assert [m.node_id for m in host.members] == [a.state.node_id, b.state.node_id]
    assert [m.node_id_seen for m in host.members] == [a.state.node_id, b.state.node_id]
    assert all(m.identity_ok for m in host.members)
    assert host.identity_ok is True
    assert host.status == "healthy"
    assert host.in_pool is True

    # One logical node: the fleet has one row, not two.
    assert [row["name"] for row in (await harness.healthz())["hosts"]] == ["C"]


async def test_an_id_no_declaration_covers_is_still_an_identity_mismatch(
        stub_factory, ripple_factory):
    """A third address is not a member just because it answers.

    `member_ids` covers two addresses; the third falls back to the host's own
    `node_id` and answers with something else, which is exactly the gate RB-9
    is about. The host keeps serving through its declared coordinator — a
    stranger must not make the cluster unusable — but it says so, per member and
    on the host.
    """
    a = stub_factory(models=[stub_model_loaded("big")])
    b = stub_factory(models=[stub_model_loaded("big")])
    stranger = stub_factory(models=[stub_model_loaded("big")])
    cfg = _cluster_config(a, b, stranger,
                          declared={a.url: a.state.node_id, b.url: b.state.node_id})
    harness = await ripple_factory(make_config([cfg]))
    host = harness.host("C")

    assert [m.identity_ok for m in host.members] == [True, True, False]
    assert host.identity_ok is False
    third = host.members[2]
    assert third.reachable is False
    assert third.last_error.startswith("identity_mismatch")
    assert stranger.state.node_id in third.last_error

    assert host.resolved_address == a.url
    assert host.status == "healthy"


async def test_the_member_that_reports_the_deployment_is_the_serving_one(
        stub_factory, ripple_factory):
    """`distributed` outranks the declared coordinator — it is the evidence.

    The deployment record exists only on rank 0, so a member that says
    `distributed: true` for a model is the one that can answer for it. The host
    adopts that member's backend, and only that one.
    """
    first = stub_factory(models=[stub_model_loaded("big")])
    second = stub_factory(models=[stub_model_loaded("big", distributed=True,
                                                   cluster=DEPLOYMENT)])
    harness = await ripple_factory(make_config([_cluster_config(first, second)]))
    host = harness.host("C")

    serving = host.serving_member
    assert serving is not None
    assert serving.address == second.url
    assert serving.distributed == {"big"}
    assert host.backend.base_url == second.url
    assert host.resolved_address == second.url
    assert host.world_size == 2


async def test_a_serving_member_that_stops_answering_takes_the_host_down(
        stub_factory, ripple_factory):
    """No failover to a worker: an outage beats a 400 GB load on the wrong Mac.

    The worker is reachable and healthy the whole time and is still not used —
    its own `:8000` server would load the whole checkpoint if a request reached
    it, which is the hazard this step removes. The host's own verdict goes
    `down` through the flap guard (a refused connect is a hard failure), and the
    address it talks to does not move.
    """
    coordinator = stub_factory(models=[stub_model_loaded("big", distributed=True,
                                                        cluster=DEPLOYMENT)])
    worker = stub_factory(models=[stub_model_loaded("big")])
    harness = await ripple_factory(make_config([_cluster_config(coordinator, worker)]))
    host = harness.host("C")
    assert host.resolved_address == coordinator.url
    assert host.in_pool is True

    coordinator.stop()
    await host.refresh()

    assert host.status == "down"
    assert host.healthy is False
    assert host.in_pool is False
    # The worker is still there, still healthy — and still not a target.
    assert worker.running
    assert host.members[1].reachable is True
    assert host.resolved_address == coordinator.url
    assert host.backend.base_url == coordinator.url


async def test_a_member_that_goes_away_is_reported_without_taking_the_host_down(
        stub_factory, ripple_factory):
    """The `members` row is a statement about now, not about the last resolve.

    A worker that disappears is not a deployment problem: the coordinator still
    serves, so the host stays in the pool and only that member turns
    `reachable: false` with the reason.
    """
    coordinator = stub_factory(models=[stub_model_loaded("big", distributed=True,
                                                        cluster=DEPLOYMENT)])
    worker = stub_factory(models=[stub_model_loaded("big")])
    harness = await ripple_factory(make_config([_cluster_config(coordinator, worker)]))
    host = harness.host("C")
    assert host.members[1].reachable is True

    worker.stop()
    await host.refresh()

    assert host.status == "healthy"
    assert host.members[0].reachable is True
    assert host.members[1].reachable is False
    assert host.members[1].last_error
    assert host.members[1].identity_ok is True     # not a wrong id, just gone


async def test_a_deployment_is_not_priced_against_one_machine(stub_factory,
                                                             ripple_factory):
    """A shard is not a model size — the forecast names the cluster instead.

    Pricing a 422 GB shard against one machine's ceiling answers a question
    nobody asked (the deployment does not load from here at all), so the
    refusal says what it is and leaves the arithmetic alone.
    """
    coordinator = stub_factory(models=[
        stub_model_loaded("big", estimated_size=422 * GB, distributed=True,
                          cluster=DEPLOYMENT)])
    worker = stub_factory(models=[stub_model_loaded("big", estimated_size=422 * GB)])
    harness = await ripple_factory(make_config([_cluster_config(coordinator, worker)]))
    host = harness.host("C")

    evicts, reason = host.preload_forecast("big")
    assert evicts == []
    assert reason is not None
    assert reason.startswith("cluster:")
    assert "big" in reason
    assert "2 machines" in reason
    assert "GB needed" not in reason
    # ... and no `loadable` verdict either (issue #251): one machine's ceiling
    # cannot answer "does the shard fit without evicting anything".
    assert host.loadable("big") is None


async def test_capacity_is_the_serving_members_and_never_a_sum(stub_factory,
                                                              ripple_factory):
    """One ceiling, one used figure — the coordinator's.

    Two machines do not add their memory up for a deployment: the model is
    sharded over them, so a sum would describe a machine that does not exist and
    the guard would price against it.
    """
    coordinator = stub_factory(
        models=[stub_model_loaded("big", estimated_size=100 * GB, distributed=True,
                                  cluster=DEPLOYMENT)],
        final_ceiling=487 * GB)
    worker = stub_factory(models=[stub_model_loaded("big", estimated_size=300 * GB)],
                          final_ceiling=200 * GB)
    harness = await ripple_factory(make_config([_cluster_config(coordinator, worker)]))
    host = harness.host("C")

    assert host.ceiling_bytes == 487 * GB
    assert host.used_bytes == 100 * GB
    row = host_row(await harness.healthz(), "C")
    assert row["ceiling_bytes"] == 487 * GB
    assert row["used_bytes"] == 100 * GB


async def test_healthz_carries_the_cluster_shape(stub_factory, ripple_factory):
    """The three keys the dashboard child is coded against, for a cluster.

    `cluster` is the declaration, `world_size` what oMLX says the deployment
    runs on, `members` one row per declared address with the fixed five keys.
    """
    coordinator = stub_factory(models=[stub_model_loaded("big", distributed=True,
                                                        cluster=DEPLOYMENT)])
    worker = stub_factory(models=[stub_model_loaded("big")])
    harness = await ripple_factory(make_config([_cluster_config(coordinator, worker)]))

    row = host_row(await harness.healthz(), "C")
    assert row["cluster"] is True
    assert row["world_size"] == 2
    assert [m["address"] for m in row["members"]] == [coordinator.url, worker.url]
    for member in row["members"]:
        assert set(member) == {"address", "node_id", "identity_ok", "reachable", "error"}
    assert row["members"][0]["node_id"] == coordinator.state.node_id
    assert row["members"][0]["reachable"] is True
    assert row["members"][0]["identity_ok"] is True
    assert row["members"][0]["error"] is None


async def test_healthz_says_false_null_and_empty_for_a_plain_host(
        stub_factory, ripple_factory):
    """A single-machine host answers the same three keys, empty.

    The shape is fixed so a client never has to tell "absent" from "not a
    cluster"; the behaviour of such a host is unchanged.
    """
    a = stub_factory(models=[stub_model_loaded("m1")])
    harness = await ripple_factory(_one_host(a))

    row = host_row(await harness.healthz(), "A")
    assert row["cluster"] is False
    assert row["world_size"] is None
    assert row["members"] == []
    assert row["identity_ok"] is True


async def test_healthz_carries_the_age_of_the_curve(
        stub_factory, ripple_factory):
    """#223: the host row names when its levels were measured — `null` without one.

    Two states, because the page draws nothing in the second: a node whose store
    holds levels answers the newest `measured_at` (ISO 8601, one scalar), a node
    without a curve answers `null` rather than a stamp it did not measure. The
    row carries no per-level rates — `/healthz` is polled every 2 s.
    """
    a = stub_factory(models=[stub_model_loaded("m1")])
    harness = await ripple_factory(_one_host(a))
    host = harness.host("A")

    row = host_row(await harness.healthz(), "A")
    assert row["curve_levels"] == []
    assert row["curve_measured_at"] is None

    harness.ripple.fleet.curves.record(
        host.curve_key(), "m1", 1, 41.0, 4, measured_at="2026-12-05T10:00:00Z")

    row = host_row(await harness.healthz(), "A")
    assert row["curve_levels"] == [1]
    assert row["curve_measured_at"] == "2026-12-05T10:00:00Z"


# ---------------------------------------------------------------------------
# 8. A non-streaming request leaves `pp` when its prefill is over (issue #211)
#
# Measured on 05.12.2026: a client sent five non-streaming requests with a tiny
# prompt and `max_tokens` set to the whole context window. Each ran for ~68
# minutes. RIPPLE reported `pp` for all of it — the dashboard blinked the model
# cell yellow for an hour while oMLX decoded at 73 tok/s — because the only end
# of `pp` was a first token, and a non-streaming request never reports one.
#
# The phase now carries an estimate (`prompt_tokens / pp_tps`, with a fallback):
# once it has passed, the request is decoding, whatever the transport says. The
# counters are untouched, so `end_phase(model, PHASE_PP)` still balances them.
# ---------------------------------------------------------------------------
def _clocked_host(start: float = 1_000.0) -> tuple[HostRuntime, list[float]]:
    """A bare host whose monotonic clock a test moves by hand."""
    h = _bare_host()
    clock = [start]
    h.monotonic = lambda: clock[0]
    return h, clock


def test_a_non_streaming_request_reports_tg_once_its_prefill_estimate_passed() -> None:
    """Past the estimate the request is decoding — no first token needed."""
    h, clock = _clocked_host()
    h.begin_phase("qwen", prefill_seconds=4.0)

    assert h.model_phase("qwen") == PHASE_PP
    assert h._model_streams("qwen") == 1

    clock[0] += 3.9
    assert h.model_phase("qwen") == PHASE_PP, "still inside its estimate"

    clock[0] += 0.2
    assert h.model_phase("qwen") == PHASE_TG, "the estimate is over: decoding"
    # The stream count is the request count in both phases — it is the client
    # waiting either way, and the tachograph's `n` must not drop to 0.
    assert h._model_streams("qwen") == 1
    assert h.model_inflight("qwen") == 1

    # The proxy keeps calling `end_phase(model, PHASE_PP)` for a non-streaming
    # request (proxy.py), so that call has to balance a reclassified counter.
    h.end_phase("qwen", PHASE_PP)
    assert h.model_phase("qwen") is None
    assert h.phases == {}
    assert h._prefill_deadlines == {}


def test_a_request_inside_its_estimate_still_reports_pp_until_it_ends() -> None:
    """The short request is unchanged: `pp`, then nothing."""
    h, clock = _clocked_host()
    h.begin_phase("qwen", prefill_seconds=4.0)
    clock[0] += 1.0
    assert h.model_phase("qwen") == PHASE_PP
    h.end_phase("qwen", PHASE_PP)
    assert h.model_phase("qwen") is None

    # Without an estimate the old meaning holds for as long as the request
    # runs: `begin_phase(model)` is the pre-#211 call and must not change.
    h.begin_phase("qwen")
    clock[0] += 3600.0
    assert h.model_phase("qwen") == PHASE_PP
    h.end_phase("qwen", PHASE_PP)
    assert h.model_phase("qwen") is None


def test_a_streaming_request_still_hands_over_on_its_first_token() -> None:
    """The estimate is a ceiling, not a replacement: a first token wins."""
    h, clock = _clocked_host()
    h.begin_phase("qwen", prefill_seconds=30.0)
    clock[0] += 1.0
    assert h.model_phase("qwen") == PHASE_PP
    h.note_first_token("qwen")
    assert h.model_phase("qwen") == PHASE_TG
    clock[0] += 300.0                       # long decode: nothing to expire
    assert h.model_phase("qwen") == PHASE_TG
    h.end_phase("qwen", PHASE_TG)
    assert h.model_phase("qwen") is None
    assert h.phases == {} and h._prefill_deadlines == {}


def test_the_phase_counters_do_not_leak_over_many_cycles() -> None:
    """Every deadline dies with its request: 500 begin/end cycles leave nothing.

    A leak here would be the worst kind — an entry in `phases` keeps a model on
    the dashboard for ever, and an entry in `_prefill_deadlines` would make a
    later request report `tg` before it ever ran.
    """
    h, clock = _clocked_host()
    for i in range(500):
        h.begin_phase("qwen", prefill_seconds=0.5)
        clock[0] += 1.0
        assert h.model_phase("qwen") == PHASE_TG
        h.end_phase("qwen", PHASE_PP)

    # A mixed cycle: two requests, one streaming, one reclassified, both ended
    # in the phase they were counted in.
    h.begin_phase("qwen", prefill_seconds=0.5)
    h.begin_phase("qwen", prefill_seconds=60.0)
    h.note_first_token("qwen")              # the oldest deadline leaves here
    clock[0] += 120.0
    assert h.model_phase("qwen") == PHASE_TG
    h.end_phase("qwen", PHASE_TG)
    h.end_phase("qwen", PHASE_PP)

    assert h.phases == {}
    assert h._prefill_deadlines == {}
    assert h.model_phase("qwen") is None
    assert h.model_inflight("qwen") == 0


# ---------------------------------------------------------------------------
# 9. The ring files only fresh rates — held, never claimed as measured (#211)
#
# `tg_tps` is an EMA fed at completion. A model running one long non-streaming
# generation has a rate from the last *finished* request, and `_sample_series`
# filed it every tick as if it were a measurement of this bucket — three clean
# buckets made it a level, and since #210 `_flush_curve()` persisted it with
# `source=live`. Since #211 the rate counts as a measurement only while it is
# younger than `RATE_MAX_AGE_SECONDS`; since #219 a stale one is not dropped
# while a stream runs but filed as *held*, so the chart draws it and the curve
# still does not.
# ---------------------------------------------------------------------------
def test_a_stale_ema_is_held_and_never_a_measurement() -> None:
    """A stale EMA beside a running stream: `n` **and** a held rate (issue #219).

    Until #219 this test asserted the opposite — "`n = 1`, no rate, and no level
    in the store" — because a rate older than `RATE_MAX_AGE_SECONDS` is not a
    measurement, and dropping it was the honest answer while the chart had no
    way to say "carried over". It does now (`held`), and the hole it drew was
    the defect of #219: a 90 s turn — most agent turns — vanished from the
    solid line for as long as it ran. #211's claim is kept by the *mark*, not
    by the gap: `total` is drawn as a lower bound, `per_thread` stays `None`,
    and no level reaches the curve or the store.
    """
    import time

    h = _bare_host()
    base = time.time()
    h.metrics["qwen"] = {"tg_tps": 25.0, "tg_samples": 9,
                         "measured_at": base - RATE_MAX_AGE_SECONDS - 1}
    h.phases["qwen"] = {"pp": 1}

    h._sample_series(now=base)

    entry = h.series_ring.digest(10, now=base)[0]
    assert entry["n"][-1] == 1, "the stream is real and must be drawn"
    assert entry["total"][-1] == 25.0, "n · the last measured rate — a lower bound"
    assert entry["held"][-1] is True, "and the payload says it was not measured here"
    assert entry["per_thread"][-1] is None, "a per-stream rate needs a completion"
    assert h.curve_levels("qwen") == []
    assert h.series_ring.points(10, now=base) == []

    # Just inside the bound the same EMA is still a measurement — in its own
    # bucket, so the mark is the freshness and not a mean of the two samples.
    h.metrics["qwen"]["measured_at"] = base + 6 - (RATE_MAX_AGE_SECONDS - 1)
    h._sample_series(now=base + 6)
    entry = h.series_ring.digest(10, now=base + 6)[0]
    assert entry["per_thread"][-1] == 25.0
    assert entry["held"][-1] is False


def test_a_stale_ema_is_held_and_cannot_become_a_curve_level(tmp_path) -> None:
    """The sample side refuses a stale rate; the read side no longer re-judges.

    Issue #330: the read-time gate in `_ring_curve` was per model, not per
    bucket, so 60 s without a completion wiped the whole 900 s ring and
    `curve()` fell back to the store. The sample side already files a stale
    EMA as `held`, and `SeriesRing.points()` leaves held buckets out — so a
    stale EMA sampled into the ring is still never a level or a file point.
    """
    import time

    path = tmp_path / "curve.json"
    h = _bare_host()
    h.curve_store = CurveStore(path)
    clock = [1_000.0]
    h.monotonic = lambda: clock[0]
    base = time.time()
    h.metrics["qwen"] = {"tg_tps": 25.0, "tg_samples": 9,
                         "measured_at": base - 3600}
    h.phases["qwen"] = {"tg": 1}

    for tick in TICKS:
        h._sample_series(now=base + tick)

    # Every sampled bucket is held, so there is no measurement to price or file.
    assert h.series_ring.points(95, now=base + 90) == []
    assert h.curve(model="qwen") == {}
    assert h.curve_levels("qwen") == []
    assert h.curve_store.points("N", "qwen") == {}


def test_the_ring_survives_sixty_seconds_without_a_completion(tmp_path) -> None:
    """Three clean buckets stay a measurement while the model's EMA ages.

    This is the #330 failure: one minute without a completion dropped the
    whole 900 s ring because the freshness gate looked at the model's current
    `measured_at`, not at each bucket.
    """
    import time

    path = tmp_path / "curve.json"
    h = _bare_host()
    h.curve_store = CurveStore(path)
    base = time.time()
    _seed(h, "qwen", {1: 77.4}, base=base)
    h.metrics["qwen"] = {"tg_tps": 77.4, "tg_samples": 9,
                         "measured_at": base - 3600}

    assert h.curve(model="qwen") == {1.0: 77.4}
    assert h.curve_levels("qwen") == [1]
    # A tick 61 s later with no stream running adds only the idle bucket; the
    # clean buckets from the ring are still the measurement they were.
    h._sample_series(now=base + 61)
    assert h.curve(model="qwen") == {1.0: 77.4}
    assert h.curve_weights("qwen") == {1.0: float(CURVE_MIN_BUCKETS)}


def test_the_flush_submits_each_bucket_once(tmp_path) -> None:
    """An incremental flush: the ring is visible every minute, but only the
    buckets that arrived since the last flush are filed.

    Before #330 the whole 900 s ring was re-submitted each minute, so the same
    5 s bucket was counted again and again (`samples=150,616`).
    """
    import time

    h = _bare_host()
    h.curve_store = CurveStore(tmp_path / "curve.json")
    clock = [1_000.0]
    h.monotonic = lambda: clock[0]
    base = time.time() - 120
    _seed(h, "qwen", {1: 77.4}, base=base)       # three clean buckets

    h._flush_curve("qwen")
    first = h.curve_store.points("N", "qwen")[1.0]
    assert first.samples == CURVE_MIN_BUCKETS

    # One more clean bucket a minute later: the ring still holds all four, but
    # only the new one is submitted.
    h.series_ring.add("qwen", 1.0, 80.0, now=base + 60)
    clock[0] += CURVE_FLUSH_SECONDS
    h._flush_curve("qwen")
    again = h.curve_store.points("N", "qwen")[1.0]
    assert again.samples == CURVE_MIN_BUCKETS + 1
    assert again.rate == round((77.4 * 3 + 80.0) / 4, 1)
    assert again.last_sample_at != first.last_sample_at

    # No new bucket, no new sample — and the old ones are not re-counted.
    clock[0] += CURVE_FLUSH_SECONDS
    h._flush_curve("qwen")
    assert h.curve_store.points("N", "qwen")[1.0].samples == CURVE_MIN_BUCKETS + 1


def test_a_fresh_rate_is_still_sampled_and_still_priced() -> None:
    """The guard must not cost the normal case: a fresh EMA is a measurement."""
    import time

    h = _bare_host()
    base = time.time()
    _seed(h, "qwen", {1: 77.4}, base=base)
    h.metrics["qwen"] = {"tg_tps": 77.4, "tg_samples": 9,
                         "measured_at": base - 1}
    h.phases["qwen"] = {"tg": 1}

    h._sample_series(now=base)

    entry = h.series_ring.digest(10, now=base)[0]
    assert entry["per_thread"][-1] == 77.4
    assert h.curve_levels("qwen") == [1]


# ---------------------------------------------------------------------------
# 10. A stream longer than the rate window holds its last rate (issue #219)
#
# `tg_tps` is fed at completion, so one turn decodes for minutes without
# measuring a rate. Past `RATE_MAX_AGE_SECONDS` every tick was rate-less and
# `series_entry` turned that into `total = null`: the solid line tore for 215 s
# on alpha and 285 s on beta on 2026-12-07, each hole ending exactly when
# the stream did. `n` is measured the whole time, so `n · the last measured
# rate` is a lower bound the operator can act on — `total` is drawn and marked
# held, `per_thread` stays a gap (a per-stream rate without a completion is a
# claim nobody can make), and the curve ignores the held buckets.
# ---------------------------------------------------------------------------
TICKS = range(0, 91, 10)          # the shipped probe: every 10 s into 5 s buckets


def test_a_ninety_second_stream_leaves_no_hole_in_total() -> None:
    """The reported picture: one 90 s turn, and the solid line holds.

    Sampled the way the shipped tick samples it, with the last measurement
    taken just before the stream started: the first six probes are fresh
    measurements, the last four are held. `total` carries every bucket the
    probe filled, so `series_path` draws one unbroken line; `per_thread` is a
    gap after the rate goes stale, and that gap is longer than the renderer's
    hold, so the dashed line still ends where the claim would have to be made.
    """
    import time

    h = _bare_host()
    base = time.time()
    h.metrics["qwen"] = {"tg_tps": 41.0, "tg_samples": 9, "measured_at": base - 1}
    h.phases["qwen"] = {"tg": 1}
    for tick in TICKS:
        h._sample_series(now=base + tick)

    entry = h.series_ring.digest(95, now=base + 90)[0]
    counts = entry["n"]
    filled = [i for i, count in enumerate(counts) if count is not None]
    assert filled == [0, 2, 4, 6, 8, 10, 12, 14, 16, 18], "one probe per 10 s"

    # No hole in `total` — and the last four points are the same number held,
    # which is what the payload says about them.
    assert [entry["total"][i] for i in filled] == [41.0] * len(filled)
    assert entry["held"] == [i % 2 == 0 and i >= 12 for i in range(19)]

    # The dashed line keeps tearing: measured up to bucket 10, then a gap.
    assert entry["per_thread"][:11:2] == [41.0] * 6
    assert all(value is None for value in entry["per_thread"][11:])

    x, y = (lambda i: float(i)), (lambda v: float(v))
    solid = series_path(entry["total"], x, y)
    dashed = series_path(entry["per_thread"], x, y)
    assert solid.count("M") == 1 and solid.count("L") == len(filled) - 1
    assert dashed.count("M") == 1 and dashed.count("L") == 5


def test_a_held_rate_is_drawn_but_never_priced(tmp_path) -> None:
    """The curve is the price of a move: it stays what was measured (#211).

    Three held buckets at `n = 1` would have been a level — and since #210 a
    level that is flushed into `curve.json` as `source=live`. `points()` leaves
    held buckets out, so the chart shows the running stream while the optimizer
    still knows nothing it did not measure.
    """
    import time

    path = tmp_path / "curve.json"
    h = _bare_host()
    h.curve_store = CurveStore(path)
    clock = [1_000.0]
    h.monotonic = lambda: clock[0]
    base = time.time()
    h.metrics["qwen"] = {"tg_tps": 25.0, "tg_samples": 9,
                         "measured_at": base - 3600}
    h.phases["qwen"] = {"tg": 1}
    for tick in TICKS:
        h._sample_series(now=base + tick)

    assert h.series_ring.digest(95, now=base + 90)[0]["held"][-1] is True
    assert h.series_ring.points(95, now=base + 90) == []
    assert h.curve(model="qwen") == {}
    assert h.curve_levels("qwen") == []
    assert h.curve_store.points("N", "qwen") == {}


def test_an_idle_bucket_is_still_a_zero_and_never_held() -> None:
    """#83 and #211 must survive: `n = 0` is 0.0 tok/s, not a held rate.

    The stale EMA belongs to a request that has *ended*; holding it beside
    `n = 0` would say "nothing ran here at 25 tok/s", the lie #83 removed.
    """
    import time

    h = _bare_host()
    base = time.time()
    h.metrics["qwen"] = {"tg_tps": 25.0, "tg_samples": 9,
                         "measured_at": base - 3600}
    h._sample_series(now=base)

    entry = h.series_ring.digest(5, now=base)[0]
    assert entry["n"] == [0]
    assert entry["total"] == [0.0]
    assert entry["per_thread"] == [None]
    assert entry["held"] == [False]


def test_series_entry_marks_a_held_point_and_leaves_per_thread_a_gap() -> None:
    """The payload half of #219: `held` is a mark on `total`, not a third line.

    A held bucket keeps `total = n · rate` (a lower bound) and drops
    `per_thread`; `n = 0` wins over a held flag, so an idle bucket stays the
    zero of #83. All four arrays are built in one pass and cannot drift apart.
    """
    entry = series_entry("m", [1, 2, 0], [30.0, 31.0, 30.0],
                         held=[True, False, True])

    assert entry["total"] == [30.0, 62.0, 0.0]
    assert entry["per_thread"] == [None, 31.0, None]
    assert entry["held"] == [True, False, False]
    assert (len(entry["held"]) == len(entry["n"]) == len(entry["total"])
            == len(entry["per_thread"]) == 3)


def test_series_entry_refuses_a_held_array_of_another_length() -> None:
    """A ragged mark would be attributed to the wrong bucket — refuse it."""
    with pytest.raises(ValueError):
        series_entry("m", [1, 2], [30.0, 31.0], held=[True])


# ---------------------------------------------------------------------------
# 10. The cache is a property of the machine (issue #286)
# ---------------------------------------------------------------------------
CACHE = {"enabled": True, "hot_cache_max_size": "15GB",
         "ssd_cache_dir": "/Volumes/CACHE/.omlx/cache",
         "ssd_cache_max_size": "133GB"}


def _settings_with_cache(**cache) -> dict:
    """A `global-settings` body with the `cache` block beside the scheduler."""
    return {"scheduler": {"max_concurrent_requests": 8, "embedding_batch_size": 32},
            "cache": dict(CACHE, **cache)}


async def test_the_cache_block_lands_on_the_host_and_in_healthz(
        stub_factory, ripple_factory):
    """`global-settings → cache` becomes `/healthz → hosts[].hardware.cache`.

    The sizes arrive as strings ("15GB", "133GB") and are published as GB
    numbers; the cache rides the same tick as the scheduler limits.
    """
    a = stub_factory(models=[stub_model_loaded("m1")])
    a.state.global_settings = _settings_with_cache()
    harness = await ripple_factory(_one_host(a))
    host = harness.host("A")

    assert host.cache is not None
    assert host.cache.enabled is True
    assert host.cache.hot_cache_max_size_gb == 15.0
    assert host.cache.ssd_cache_max_size_gb == 133.0
    assert host.cache.ssd_cache_dir == "/Volumes/CACHE/.omlx/cache"

    row = host_row(await harness.healthz(), "A")["hardware"]["cache"]
    assert row == {"enabled": True, "hot_cache_max_size_gb": 15.0,
                   "ssd_cache_max_size_gb": 133.0,
                   "ssd_cache_dir": "/Volumes/CACHE/.omlx/cache"}


async def test_a_node_without_a_cache_block_reports_null_not_false(
        stub_factory, ripple_factory):
    """An absent `cache` block is `null` in the payload, never `false`.

    "off" and "unknown" are different statements: the dashboard prints `—` for
    unknown and `Cache off` only when the node really said `enabled: false`.
    """
    a = stub_factory(models=[stub_model_loaded("m1")])
    # The stub's default `global_settings` carries `scheduler` only.
    harness = await ripple_factory(_one_host(a))
    host = harness.host("A")

    assert host.cache is None
    row = host_row(await harness.healthz(), "A")["hardware"]
    assert row["cache"] is None


async def test_a_cache_block_without_enabled_stays_unknown_not_off(
        stub_factory, ripple_factory):
    """A missing `enabled` field is `None`, never read as `False`."""
    a = stub_factory(models=[stub_model_loaded("m1")])
    a.state.global_settings = {
        "scheduler": {"max_concurrent_requests": 8, "embedding_batch_size": 32},
        "cache": {"hot_cache_max_size": "15GB", "ssd_cache_max_size": "133GB"},
    }
    harness = await ripple_factory(_one_host(a))
    host = harness.host("A")

    assert host.cache is not None
    assert host.cache.enabled is None
    assert host.cache.hot_cache_max_size_gb == 15.0
    row = host_row(await harness.healthz(), "A")["hardware"]["cache"]
    assert row["enabled"] is None
    assert row["hot_cache_max_size_gb"] == 15.0


async def test_a_cache_change_applies_on_the_next_tick(stub_factory, ripple_factory):
    """The cache is an operator knob like the scheduler: next tick, no restart."""
    a = stub_factory(models=[stub_model_loaded("m1")])
    a.state.global_settings = _settings_with_cache()
    harness = await ripple_factory(_one_host(a))
    host = harness.host("A")
    assert host.cache.enabled is True

    a.state.global_settings = _settings_with_cache(enabled=False)
    await host.refresh()
    assert host.cache.enabled is False
    assert host_row(await harness.healthz(), "A")["hardware"]["cache"]["enabled"] is False


async def test_a_foreign_backend_without_global_settings_keeps_hardware_working(
        stub_factory, ripple_factory):
    """No `/admin/api/global-settings` is no cache and no failure.

    A foreign backend never asked for the route; `hosts[].hardware` keeps its
    shape with `cache: null`, the host stays healthy, and no global-settings
    request is made.
    """
    a = stub_factory(models=[stub_model_loaded("m1")])
    cfg = make_config([host_config("A", a.url, node_id=a.state.node_id,
                                   backend="openai_compatible")])
    harness = await ripple_factory(cfg)
    host = harness.host("A")

    assert host.cache is None
    # degraded only because FA-18 is off for a foreign backend; the probe itself
    # still answered healthy and the hardware shape stayed intact.
    assert host.healthy is True
    row = host_row(await harness.healthz(), "A")
    assert row["healthy"] is True
    assert row["hardware"]["cache"] is None
    assert "chip" in row["hardware"] and "chip_name" in row["hardware"]
    assert a.state.count("global_settings") == 0


# ---------------------------------------------------------------------------
# 11. The planned resident size and the admin offload metadata (issue #318)
# ---------------------------------------------------------------------------
def _offload_row(*, supported: bool = True, forced: bool = False,
                 requested: bool = False, resident: int = 453_635_136_603,
                 mmap: int = 324_640_852_235) -> dict:
    """One `/admin/api/models` row with the measured offload fields."""
    return {
        "deepseek_v41_engram_ssd_offload_supported": supported,
        "deepseek_v41_engram_ssd_offload_forced": forced,
        "deepseek_v41_engram_resident_bytes": resident if supported else 0,
        "deepseek_v41_engram_mmap_bytes": mmap if supported else 0,
        "qwen4_ple_ssd_offload_supported": False,
        "qwen4_ple_ssd_offload_forced": False,
        "qwen4_ple_resident_bytes": 0,
        "qwen4_ple_mmap_bytes": 0,
        "hy4_engram_ssd_offload_supported": False,
        "moe_expert_offload_supported": True,
        "moe_offload_allows_mtp": True,
        "settings": {
            "deepseek_v41_engram_ssd_offload": requested,
            "qwen4_ple_ssd_offload": False,
            "hy4_engram_ssd_offload": False,
            "moe_expert_offload_enabled": False,
            "moe_expert_offload_resident_fraction": 0.25,
            "mtp_enabled": True,
        },
    }


def _model_host_row(health: dict, model: str, host_name: str = "A") -> dict:
    for entry in health["models"]:
        if entry["id"] != model:
            continue
        for row in entry["hosts"]:
            if row["host"] == host_name:
                return row
    raise AssertionError(f"model {model!r} on {host_name!r} is missing from /healthz")


def test_offload_due_uses_the_slow_interval() -> None:
    """The admin list is ~105 KB on the M5: never on every 10 s tick (#318)."""
    host = _bare_host()
    assert host._offload_due(now=1000.0) is True       # never read yet
    host.offload_at = 1000.0
    assert host._offload_due(now=1000.0 + OFFLOAD_REFRESH_SECONDS - 1) is False
    assert host._offload_due(now=1000.0 + OFFLOAD_REFRESH_SECONDS) is True


async def test_offload_metadata_is_read_at_start_and_exposed_in_healthz(
        stub_factory, ripple_factory):
    """An unloaded v41 model with `forced=true` reads the mmap table bytes.

    The host row carries the metadata state and the model row the number with
    its source; `estimated_size` and `actual_size` stay untouched.
    """
    a = stub_factory(models=[StubModel(
        id="big", loaded=False, estimated_size=453_635_136_603,
        offload=_offload_row(forced=True))])
    harness = await ripple_factory(_one_host(a))
    host = harness.host("A")

    assert host.offload_state == "available"
    health = await harness.healthz()
    assert host_row(health, "A")["offload_metadata"] == "available"
    row = _model_host_row(health, "big")
    assert row["resident_size"] == 324_640_852_235
    assert row["size_source"] == "offload"
    assert row["size_uncertain"] is False
    assert row["estimated_size"] == 453_635_136_603
    assert row["actual_size"] == 453_635_136_603


async def test_a_requested_table_without_forced_also_uses_mmap_bytes(
        stub_factory, ripple_factory):
    """The setting alone requests offload; `forced` is not required (#318)."""
    a = stub_factory(models=[StubModel(
        id="big", loaded=False, estimated_size=453_635_136_603,
        offload=_offload_row(forced=False, requested=True))])
    harness = await ripple_factory(_one_host(a))
    row = _model_host_row(await harness.healthz(), "big")
    assert row["resident_size"] == 324_640_852_235
    assert row["size_source"] == "offload"


async def test_a_supported_table_with_offload_off_uses_resident_bytes(
        stub_factory, ripple_factory):
    a = stub_factory(models=[StubModel(
        id="big", loaded=False, estimated_size=453_635_136_603,
        offload=_offload_row(forced=False, requested=False))])
    harness = await ripple_factory(_one_host(a))
    row = _model_host_row(await harness.healthz(), "big")
    assert row["resident_size"] == 453_635_136_603
    assert row["size_source"] == "offload"


async def test_offload_metadata_absent_on_an_older_omlx(stub_factory, ripple_factory):
    """A readable admin list with no offload keys is `absent`, not unavailable.

    The model row falls back to the full estimate with no uncertainty.
    """
    a = stub_factory(models=[StubModel(id="m1", loaded=False,
                                       estimated_size=100 * 10**9)])
    harness = await ripple_factory(_one_host(a))
    host = harness.host("A")

    assert host.offload_state == "absent"
    health = await harness.healthz()
    assert host_row(health, "A")["offload_metadata"] == "absent"
    row = _model_host_row(health, "m1")
    assert row["resident_size"] == 100 * 10**9
    assert row["size_source"] == "estimate"
    assert row["size_uncertain"] is False


async def test_a_failed_offload_read_keeps_the_last_map_and_marks_unavailable(
        stub_factory, ripple_factory):
    """A 401 on a later refresh is not a reason to forget the known plan."""
    a = stub_factory(models=[StubModel(
        id="big", loaded=False, estimated_size=453_635_136_603,
        offload=_offload_row(forced=True))])
    harness = await ripple_factory(_one_host(a))
    host = harness.host("A")
    assert host.offload_state == "available"

    a.state.admin_models_status = 401
    host.offload_at = time.time() - OFFLOAD_REFRESH_SECONDS - 1
    await host.refresh()

    assert host.offload_state == "unavailable"
    assert "big" in host.offload_info
    assert host_row(await harness.healthz(), "A")["offload_metadata"] == "unavailable"
    row = _model_host_row(await harness.healthz(), "big")
    assert row["resident_size"] == 324_640_852_235
    assert row["size_source"] == "offload"


async def test_an_unreadable_admin_list_falls_back_to_the_estimate(
        stub_factory, ripple_factory):
    """Admin unreadable from the start: unavailable, estimate, no crash."""
    a = stub_factory(models=[StubModel(id="m1", loaded=False,
                                       estimated_size=100 * 10**9)],
                     admin_models_status=401)
    harness = await ripple_factory(_one_host(a))
    host = harness.host("A")

    assert host.offload_state == "unavailable"
    assert host.healthy is True
    health = await harness.healthz()
    assert host_row(health, "A")["offload_metadata"] == "unavailable"
    row = _model_host_row(health, "m1")
    assert row["resident_size"] == 100 * 10**9
    assert row["size_source"] == "estimate"
    assert row["size_uncertain"] is False


async def test_offload_metadata_refreshes_on_relearn_and_slow_interval_only(
        stub_factory, ripple_factory):
    """Steady ticks leave `/admin/api/models` alone; the 60 s interval and the
    healthy transition read it."""
    a = stub_factory(models=[StubModel(
        id="m1", loaded=True, estimated_size=100 * 10**9,
        offload=_offload_row(forced=True, resident=100 * 10**9,
                             mmap=50 * 10**9))])
    harness = await ripple_factory(_one_host(a))
    host = harness.host("A")
    assert a.state.count("admin_models") == 1            # _relearn at start

    for _ in range(3):
        await host.refresh()
    assert a.state.count("admin_models") == 1            # not on every tick

    host.offload_at = time.time() - OFFLOAD_REFRESH_SECONDS - 1
    await host.refresh()
    assert a.state.count("admin_models") == 2            # the slow interval

    a.state.health_status = "error"
    await host.refresh()
    a.state.health_status = "healthy"
    await host.refresh()
    assert a.state.count("admin_models") == 3            # _relearn on transition


async def test_resident_size_loaded_uses_the_runtime_plan(stub_factory,
                                                           ripple_factory):
    """A loaded model reads `resident_estimated_size` with source runtime.

    The runtime plan wins over the admin table, which here would say 50 GB.
    """
    a = stub_factory(models=[StubModel(
        id="whale", loaded=True, estimated_size=187 * 10**9,
        resident_estimated_size=79 * 10**9,
        offload=_offload_row(forced=True, resident=187 * 10**9,
                             mmap=50 * 10**9))])
    harness = await ripple_factory(_one_host(a))
    row = _model_host_row(await harness.healthz(), "whale")
    assert row["resident_size"] == 79 * 10**9
    assert row["size_source"] == "runtime"
    assert row["size_uncertain"] is False


async def test_resident_size_unloaded_uses_a_differing_runtime_plan_only(
        stub_factory, ripple_factory):
    """An unloaded row's repeated estimate is not a runtime plan (#6669)."""
    a = stub_factory(models=[
        StubModel(id="planned", loaded=False, estimated_size=100 * 10**9,
                  resident_estimated_size=45 * 10**9,
                  offload=_offload_row(forced=True, resident=100 * 10**9,
                                       mmap=50 * 10**9)),
        StubModel(id="repeated", loaded=False, estimated_size=100 * 10**9,
                  resident_estimated_size=100 * 10**9,
                  offload=_offload_row(forced=True, resident=100 * 10**9,
                                       mmap=50 * 10**9)),
    ])
    harness = await ripple_factory(_one_host(a))
    health = await harness.healthz()

    planned = _model_host_row(health, "planned")
    assert planned["resident_size"] == 45 * 10**9
    assert planned["size_source"] == "runtime"

    repeated = _model_host_row(health, "repeated")
    assert repeated["resident_size"] == 50 * 10**9
    assert repeated["size_source"] == "offload"


async def test_resident_size_profile_row_uses_the_base_models_metadata(
        stub_factory, ripple_factory):
    """A profile row has no offload entry of its own; the base model's applies.

    The row reports the base's plan once — the same bytes, never doubled.
    """
    a = stub_factory(models=[
        StubModel(id="X", loaded=False, estimated_size=453_635_136_603,
                  offload=_offload_row(forced=True)),
        StubModel(id="X:agent", loaded=False, estimated_size=453_635_136_603,
                  source_model_id="X"),
    ])
    harness = await ripple_factory(_one_host(a))
    host = harness.host("A")

    assert host.resident_size("X") == SizeEstimate(bytes=324_640_852_235,
                                                   source="offload",
                                                   uncertain=False)
    assert host.resident_size("X:agent") == SizeEstimate(bytes=324_640_852_235,
                                                         source="offload",
                                                         uncertain=False)


async def test_resident_size_expert_only_offload_is_uncertain(stub_factory,
                                                              ripple_factory):
    """MoE expert offload without a table family: estimate, flagged uncertain."""
    a = stub_factory(models=[StubModel(
        id="moe", loaded=False, estimated_size=100 * 10**9,
        offload={
            "deepseek_v41_engram_ssd_offload_supported": False,
            "qwen4_ple_ssd_offload_supported": False,
            "moe_expert_offload_supported": True,
            "settings": {"moe_expert_offload_enabled": True},
        })])
    harness = await ripple_factory(_one_host(a))
    row = _model_host_row(await harness.healthz(), "moe")
    assert row["resident_size"] == 100 * 10**9
    assert row["size_source"] == "estimate"
    assert row["size_uncertain"] is True


async def test_resident_size_hy4_offload_is_uncertain(stub_factory, ripple_factory):
    """hy4 publishes only a support flag: requested means active, no bytes."""
    a = stub_factory(models=[StubModel(
        id="hy4", loaded=False, estimated_size=100 * 10**9,
        offload={
            "hy4_engram_ssd_offload_supported": True,
            "settings": {"hy4_engram_ssd_offload": True},
        })])
    harness = await ripple_factory(_one_host(a))
    row = _model_host_row(await harness.healthz(), "hy4")
    assert row["resident_size"] == 100 * 10**9
    assert row["size_source"] == "estimate"
    assert row["size_uncertain"] is True


def test_resident_size_of_an_unknown_model_is_unknown() -> None:
    host = _bare_host()
    assert host.resident_size("nope") == SizeEstimate(bytes=None, source="unknown",
                                                      uncertain=False)


# ---------------------------------------------------------------------------
# 12. Forecasts price the planned resident size (issue #319)
# ---------------------------------------------------------------------------
async def test_forecast_prices_a_cold_offloaded_model_at_its_resident_plan(
        stub_factory, ripple_factory):
    """443.0 GB checkpoint, 230.1 GB forced plan, 263.9 GB ceiling: loadable.

    The acceptance case of #319: with the full estimate the forecast refused a
    load oMLX admits offloaded.
    """
    a = stub_factory(models=[StubModel(
        id="big", loaded=False, estimated_size=443_000_000_000,
        offload=_offload_row(forced=True, resident=443_000_000_000,
                             mmap=230_100_000_000))],
        final_ceiling=263_900_000_000)
    harness = await ripple_factory(_one_host(a))
    host = harness.host("A")

    assert host.loadable("big") is True
    assert host.preload_forecast("big") == ([], None)


async def test_forecast_counts_a_loaded_offloaded_model_at_its_runtime_plan(
        stub_factory, ripple_factory):
    """A loaded offloaded model is over-counted by its full estimate no more.

    79.5 GB runtime plan + 300 GB cold load fits the 487.7 GB ceiling; the
    187 GB checkpoint would forecast evicting the whale.
    """
    a = stub_factory(models=[
        StubModel(id="whale", loaded=True, estimated_size=187_000_000_000,
                  resident_estimated_size=79_500_000_000,
                  offload=_offload_row(forced=True, resident=187_000_000_000,
                                       mmap=50_000_000_000)),
        StubModel(id="cold", loaded=False, estimated_size=300_000_000_000),
    ])
    harness = await ripple_factory(_one_host(a))
    host = harness.host("A")

    assert host.loadable("cold") is True
    assert host.preload_forecast("cold") == ([], None)


async def test_forecast_keeps_the_full_estimate_when_offload_is_uncertain(
        stub_factory, ripple_factory):
    """`size_uncertain` stays conservative: the full estimate is what is priced.

    Expert offload without a byte figure publishes no plan; the forecast must
    keep using `estimated_size`, exactly as it did before #319.
    """
    a = stub_factory(models=[
        StubModel(id="pinned", loaded=True, pinned=True,
                  estimated_size=150_000_000_000),
        StubModel(id="moe", loaded=False, estimated_size=100_000_000_000,
                  offload={
                      "deepseek_v41_engram_ssd_offload_supported": False,
                      "qwen4_ple_ssd_offload_supported": False,
                      "moe_expert_offload_supported": True,
                      "settings": {"moe_expert_offload_enabled": True},
                  }),
    ], final_ceiling=200_000_000_000)
    harness = await ripple_factory(_one_host(a))
    host = harness.host("A")

    assert host.resident_size("moe").uncertain is True
    assert host.loadable("moe") is False
    evicts, reason = host.preload_forecast("moe")
    assert evicts == []
    assert "100.0 GB needed" in (reason or "")


async def test_refusal_names_the_resident_plan_not_the_checkpoint(
        stub_factory, ripple_factory):
    """The refusal sentence carries the bytes oMLX would actually need."""
    a = stub_factory(models=[
        StubModel(id="pinned", loaded=True, pinned=True,
                  estimated_size=50_000_000_000),
        StubModel(id="big", loaded=False, estimated_size=443_000_000_000,
                  offload=_offload_row(forced=True, resident=443_000_000_000,
                                       mmap=230_100_000_000)),
    ], final_ceiling=263_900_000_000)
    harness = await ripple_factory(_one_host(a))
    host = harness.host("A")

    evicts, reason = host.preload_forecast("big")

    assert evicts == []
    assert reason is not None
    assert "230.1 GB needed" in reason
    assert "443.0" not in reason


# ---------------------------------------------------------------------------
# 13. The version without the cluster feature (issue #321)
# ---------------------------------------------------------------------------
async def test_the_version_is_read_while_the_cluster_switch_is_off(
        stub_factory, ripple_factory):
    """Both live nodes answer 404 on `/api/cluster/node_id` since 2026-12-14.

    The version has to come from `/api/status`, which is registered whether the
    cluster feature is on or off — otherwise the fleet card shows `—`.
    """
    a = stub_factory(models=[stub_model_loaded("m1")])
    a.state.cluster_node_id_status = 404
    harness = await ripple_factory(_one_host(a))
    host = harness.host("A")

    assert host.version == OLD
    assert host_row(await harness.healthz(), "A")["version"] == OLD
    assert a.state.count("api_status") >= 1


async def test_a_node_without_a_key_falls_back_to_the_cluster_probe(
        stub_factory, ripple_factory):
    """A 401 on `/api/status` is not a version-less node.

    The cluster probe still carries the version — that is what the fallback is
    for (a node whose key RIPPLE does not have).
    """
    a = stub_factory(models=[stub_model_loaded("m1")])
    a.state.api_status_code = 401
    harness = await ripple_factory(_one_host(a))
    host = harness.host("A")

    assert host.version == OLD
