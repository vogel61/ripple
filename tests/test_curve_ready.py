"""Migration readiness (issue #210): one answer for `/healthz` and `doctor`.

The optimizer's price is read off the measured curve at four levels —
`rate_h(n)`, `rate_h(n − 1)`, `rate_h(m)`, `rate_h(m + 1)` — and a level without
a point makes `placement._delta_total` answer `no_curve` instead of a number.
That is honest and useless: the feature is on, nothing raises, and no thread
ever moves. This module pins the readiness contract that makes the state
visible:

* which hosts are candidates at all (enabled, in the pool, identity verified,
  model offered *and resident*), and that a model on one host needs no curve;
* which levels the floor and the pairs that can actually occur demand;
* the three verdicts `none` / `partial` / `ready`, and the sentence that names
  what is missing and how to fix it;
* the invariant that carries the whole point: **a fleet at `ready` cannot answer
  `no_curve`** for the thread state it was measured on — asserted against the
  real `decide_migration` and `plan_rebind`, not against a copy of the rule.

The fake fleet here is duck-typed on purpose: readiness reads `cfg`, `in_pool`,
`identity_ok`, `models`, `model_available()` and `curve()`, nothing else, and a
test that needed a live `HostRuntime` to ask that question would be testing the
host, not the contract. The invariant test builds real hosts because the two
placement functions are the subject there.
"""

from __future__ import annotations

import time

import pytest

from ripple.backends import ModelInfo
from ripple.config import (AffinityConfig, CurveConfig, HostConfig, MigrateConfig,
                           PlacementConfig, RebindConfig)
from ripple.curve import CurveStore, curve_readiness
from ripple.hosts import HostRuntime
from ripple.placement import (ThreadState, decide_migration, fleet_view,
                              plan_rebind)
from ripple.registry import Thread, ThreadRegistry

from tests.support import StubModel, host_config, make_config

MODEL = "m1"
FULL = {1: 60.0, 2: 40.0, 3: 30.0, 4: 22.0}


# ---------------------------------------------------------------------------
# The fleet and registry as readiness reads them
# ---------------------------------------------------------------------------
class _Host:
    """A node with just the facts `curve_readiness` asks for."""

    def __init__(self, name: str, *, models: dict[str, bool] | None = None,
                 curves: dict[str, dict[int, float]] | None = None,
                 enabled: bool = True, in_pool: bool = True,
                 identity_ok: bool = True,
                 types: dict[str, str] | None = None) -> None:
        self.cfg = HostConfig(name=name, addresses=[f"http://{name}.test:8000"],
                              enabled=enabled)
        self.in_pool = in_pool
        self.identity_ok = identity_ok
        self.models = {model: ModelInfo(id=model, loaded=loaded)
                       for model, loaded in (models or {}).items()}
        self._curves = {model: {float(level): rate for level, rate in curve.items()}
                        for model, curve in (curves or {}).items()}
        self._types = dict(types or {})

    def model_available(self, model: str) -> bool:
        return model in self.models

    def model_type(self, model: str) -> str:
        return self._types.get(model, "")

    def curve(self, window_s: float | None = None,
              model: str | None = None) -> dict[float, float]:
        return dict(self._curves.get(model, {}))


class _Fleet:
    def __init__(self, hosts: list[_Host]) -> None:
        self.hosts = hosts


class _Slots:
    """A registry that only counts: `slots(host, model)` is the whole question."""

    def __init__(self, counts: dict[tuple[str, str], int] | None = None) -> None:
        self._counts = dict(counts or {})

    def slots(self, host: str, model: str) -> int:
        return int(self._counts.get((host, model), 0))


def config(*, levels: int = 4, rebind: bool = True):
    return make_config([], placement=PlacementConfig(
        curve=CurveConfig(levels=levels),
        rebind=RebindConfig(enabled=rebind),
        migrate=MigrateConfig()))


def measured(name: str, curve: dict[int, float] | None = None, **kw) -> _Host:
    return _Host(name, models={MODEL: True},
                 curves={MODEL: FULL if curve is None else curve}, **kw)


# ---------------------------------------------------------------------------
# 1. The three verdicts
# ---------------------------------------------------------------------------
def test_a_measured_fleet_is_ready() -> None:
    readiness = curve_readiness(_Fleet([measured("M5"), measured("M3")]),
                                config(), _Slots())

    assert readiness["ready"] == "ready"
    assert readiness["enabled"] is True
    assert readiness["missing"] == {}
    assert "a move can be priced" in readiness["reason"]
    assert len(readiness["reason"]) <= 140


def test_a_fresh_fleet_is_none_and_the_sentence_names_the_fix() -> None:
    """No level anywhere is `none`, not `partial`: nothing has been measured."""
    readiness = curve_readiness(_Fleet([measured("M5", {}), measured("M3", {})]),
                                config(), _Slots())

    assert readiness["ready"] == "none"
    assert readiness["enabled"] is True
    assert readiness["missing"] == {"M5": {MODEL: [1, 2, 3, 4]},
                                    "M3": {MODEL: [1, 2, 3, 4]}}
    assert "M5 is missing levels 1-4 of 4 for m1" in readiness["reason"]
    assert "ripple calibrate --curve" in readiness["reason"]
    assert len(readiness["reason"]) <= 140


def test_a_utility_model_never_asks_for_a_curve() -> None:
    """An embedding carries no thread, so a move never prices its rate.

    Found on the live fleet on 05.12.2026: with the chat models complete, the
    readiness stayed `partial` because the node's embedding and reranker were
    counted as candidates — a banner that could never be turned off. The
    dispatcher's own classifier decides, not a list in this module.
    """
    fleet = _Fleet([
        _Host("M5", models={MODEL: True, "embed": True},
              curves={MODEL: FULL}, types={"embed": "embedding"}),
        _Host("M3", models={MODEL: True, "embed": True},
              curves={MODEL: FULL}, types={"embed": "embedding"}),
    ])

    readiness = curve_readiness(fleet, config(), _Slots())

    assert readiness["ready"] == "ready"
    assert readiness["missing"] == {}
    assert "embed" not in readiness["reason"]


def test_a_partly_measured_host_is_partial_and_names_the_highest_level() -> None:
    readiness = curve_readiness(
        _Fleet([measured("M5"), measured("M3", {1: 43.5, 2: 31.6})]),
        config(), _Slots())

    assert readiness["ready"] == "partial"
    assert readiness["missing"] == {"M3": {MODEL: [3, 4]}}
    # The first host *with a gap* is named, and its gap ends at the highest
    # missing level — not "M5, which is fine".
    assert "M3 is missing levels 3-4 of 4 for m1" in readiness["reason"]
    assert "ripple calibrate --curve" in readiness["reason"]


def test_the_floor_follows_the_configured_level_count() -> None:
    readiness = curve_readiness(_Fleet([measured("M5", {}), measured("M3", {})]),
                                config(levels=6), _Slots())

    assert readiness["missing"]["M5"][MODEL] == [1, 2, 3, 4, 5, 6]
    assert "levels 1-6 of 6" in readiness["reason"]


# ---------------------------------------------------------------------------
# 2. What the pairs that can occur demand, beyond the floor
# ---------------------------------------------------------------------------
def test_threads_add_the_levels_the_pairs_need() -> None:
    """Five streams on M5 and three on M3: a move reads 6/5 and 4/3 too.

    With `levels: 2` the floor is only 1-2, so every extra level in `missing`
    comes from the pair rule — `_delta_total` would answer `no_curve` without
    them, which is exactly what this contract is for.
    """
    readiness = curve_readiness(
        _Fleet([measured("M5", {1: 60.0, 2: 40.0}),
                measured("M3", {1: 43.5, 2: 31.6})]),
        config(levels=2),
        _Slots({("M5", MODEL): 5, ("M3", MODEL): 3}))

    # M5 gives (n = 5 → 5, 4) and receives (m = 5 → 6, 5);
    # M3 receives (m = 3 → 4, 3) and gives (n = 3 → 3, 2).
    assert readiness["missing"] == {"M5": {MODEL: [4, 5, 6]},
                                    "M3": {MODEL: [3, 4]}}
    assert readiness["ready"] == "partial"
    assert "M5 is missing levels 4-6 for m1" in readiness["reason"]


def test_a_level_above_the_floor_is_required_once_a_thread_runs_there() -> None:
    """The same fleet is ready with two streams and partial with five."""
    two = curve_readiness(
        _Fleet([measured("M5", {1: 60.0, 2: 40.0}),
                measured("M3", {1: 43.5, 2: 31.6})]),
        config(levels=2), _Slots({("M5", MODEL): 2}))
    assert two["ready"] == "ready"

    five = curve_readiness(
        _Fleet([measured("M5", {1: 60.0, 2: 40.0}),
                measured("M3", {1: 43.5, 2: 31.6})]),
        config(levels=2), _Slots({("M5", MODEL): 5}))
    assert five["ready"] == "partial"
    assert five["missing"]["M5"][MODEL] == [4, 5]


# ---------------------------------------------------------------------------
# 3. When no curve is needed at all
# ---------------------------------------------------------------------------
def test_a_model_on_one_host_needs_no_curve() -> None:
    """The second host lists the model but does not hold it: nothing to move."""
    readiness = curve_readiness(
        _Fleet([measured("M5", {}),
                _Host("M3", models={MODEL: False})]),
        config(), _Slots())

    assert readiness["enabled"] is False
    assert readiness["ready"] == "none"
    assert readiness["missing"] == {}
    assert "two hosts" in readiness["reason"]


def test_a_host_out_of_the_pool_is_not_a_candidate() -> None:
    readiness = curve_readiness(
        _Fleet([measured("M5", {}), measured("M3", {}, in_pool=False)]),
        config(), _Slots())

    assert readiness["enabled"] is False
    assert readiness["ready"] == "none"


def test_rebinding_off_is_not_enabled_and_suppresses_the_banner() -> None:
    """`enabled: false` is what the page keys on — the banner must not show."""
    readiness = curve_readiness(_Fleet([measured("M5", {}), measured("M3", {})]),
                                config(rebind=False), _Slots())

    assert readiness["enabled"] is False
    assert readiness["ready"] == "none"
    assert readiness["missing"] == {}
    assert "rebind" in readiness["reason"]


# ---------------------------------------------------------------------------
# 4. The invariant: ready means no pair can answer `no_curve`
# ---------------------------------------------------------------------------
def real_host(name: str, levels: set[int], *, tg: float = 50.0,
              pp: float = 1000.0) -> HostRuntime:
    """A `HostRuntime` whose merged curve has exactly `levels` (store only)."""
    cfg = HostConfig(name=name, addresses=[f"http://{name}.test:8000"],
                     pp_tps=pp, tg_tps=tg, spill_threshold=4, max_threads=20)
    host = HostRuntime(cfg=cfg, client=None)     # no HTTP on the decision path
    host.healthy = True
    host.status = "healthy"
    host.identity_ok = True
    host.inflight = 0
    host.models[MODEL] = ModelInfo(id=MODEL, available=True, loaded=True)
    host.metrics[MODEL] = {"tg_tps": tg}
    store = CurveStore()
    for level in sorted(levels):
        store.record(host.curve_key(), MODEL, level, 60.0 - level, 3)
    host.curve_store = store
    return host


def required_by_contract(slots: dict[str, int], levels: int) -> dict[str, set[int]]:
    """The contract's requirement, written independently of the implementation.

    Floor, then every ordered pair: the source needs `n` and `n − 1`, the
    destination `m + 1` and `m` (when `m > 0`). If readiness ever demanded less
    than this, the test would see `no_curve`; if it demanded more, the fleet
    would not be `ready` and the first assertion would say so.
    """
    need = {name: set(range(1, levels + 1)) for name in slots}
    for src, n in slots.items():
        if n < 1:
            continue
        need[src].add(n)
        if n > 1:
            need[src].add(n - 1)
        for dst, m in slots.items():
            if dst == src:
                continue
            need[dst].add(m + 1)
            if m > 0:
                need[dst].add(m)
    return need


def idle_thread(key: str, host: str) -> Thread:
    now = time.time()
    return Thread(key=key, model=MODEL, host=host, prefix="p",
                  source="fingerprint", created=now - 3600,
                  last_seen=now - 60.0, turns=3, holds_slot=True,
                  kind="interactive", active=0, last_prompt_tokens=4_000,
                  last_rebind=0.0)


@pytest.mark.parametrize("slots", [{"M5": 3, "M3": 1}, {"M5": 1, "M3": 2}])
def test_ready_means_no_pair_can_answer_no_curve(slots: dict[str, int]) -> None:
    """The contract's promise, checked against the real placement functions.

    The curves are seeded with *exactly* the levels the contract requires for
    this thread state and no more — a fleet that is `ready` and still answers
    `no_curve` is the bug this whole function exists to prevent.
    """
    levels = 2
    cfg = config(levels=levels)
    need = required_by_contract(slots, levels)
    m5 = real_host("M5", need["M5"], tg=55.0)
    m3 = real_host("M3", need["M3"], tg=40.0)
    fleet = _Fleet([m5, m3])
    registry = ThreadRegistry(AffinityConfig())
    for i in range(slots["M5"]):
        registry.threads[f"a{i}"] = idle_thread(f"a{i}", "M5")
    for i in range(slots["M3"]):
        registry.threads[f"b{i}"] = idle_thread(f"b{i}", "M3")

    readiness = curve_readiness(fleet, cfg, registry)
    assert readiness["ready"] == "ready", readiness
    assert readiness["missing"] == {}

    plan = plan_rebind(fleet, cfg, registry, now=time.time())
    assert plan.reason != "no_curve", plan

    view = fleet_view(fleet, cfg, registry, MODEL)
    for thread in registry.threads.values():
        state = ThreadState(host=thread.host, turns=thread.turns,
                            created=thread.created, last_turn_at=thread.last_seen,
                            ttl_remaining_s=1800.0)
        decision = decide_migration(cfg=cfg, thread_state=state, fleet=view,
                                    prompt_tokens=4_000, now_s=time.time())
        assert decision.reason != "no_curve", decision


# ---------------------------------------------------------------------------
# 5. `/healthz` carries the answer (issue #210, part 4)
# ---------------------------------------------------------------------------
async def test_healthz_reports_curve_levels_and_the_migration_object(
        stub_factory, ripple_factory, tmp_path) -> None:
    """A one-node fleet: `curve_levels` per row, `enabled: false` fleet-wide.

    The single node is the case the banner must stay quiet on — there is no
    destination, so a missing curve is not a finding. The shape is asserted so
    a later wave cannot rename a key the page already reads.
    """
    stub = stub_factory(models=[StubModel(id=MODEL, loaded=True)])
    cfg = make_config([host_config("A", stub.url, node_id=stub.state.node_id)])
    harness = await ripple_factory(cfg)

    payload = await harness.healthz()

    row = payload["hosts"][0]
    assert row["curve_levels"] == []          # nothing measured yet
    migration = payload["migration"]
    assert set(migration) == {"ready", "reason", "enabled", "missing"}
    assert migration["enabled"] is False
    assert migration["ready"] == "none"
    assert migration["missing"] == {}
    assert "two hosts" in migration["reason"]
