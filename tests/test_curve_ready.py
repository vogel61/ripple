"""The curve is a seed, not a gate (issue #218).

`curve_readiness` used to answer "is the fleet's curve complete enough that a
move can be *priced*?" and demanded `rate_h(n)`, `rate_h(n − 1)`, `rate_h(m)`
and `rate_h(m + 1)` at every level a pair could occur at. On a fresh install
nothing was measured, the banner said so, and the optimizer answered `no_curve`
for ever — a decision that depended on a number it could not derive and could
not obtain.

`placement._curve_rate` now reads the curve as a **total** and prices any
concurrency (isotonic repair, interpolation, saturation, clamp), so the only
thing left worth reporting is the inventory: which levels the store holds per
host and model, and whether the file could be read at all. That is
`curve.seed_report`, and it is informational by construction — no `ready`, no
`missing`, no `enabled`, no advice.

The last test is the guard against the loop returning: with **no curve file**
and a single measured level per node, both decisions still produce a price.
Zero tests in this file may depend on a level existing.
"""

from __future__ import annotations

import time

from ripple.backends import ModelInfo
from ripple.config import (AffinityConfig, CurveConfig, HostConfig, MigrateConfig,
                           PlacementConfig, RebindConfig)
from ripple.curve import CurveStore, seed_report
from ripple.hosts import CURVE_MIN_BUCKETS, HostRuntime
from ripple.placement import (ThreadState, decide_migration, fleet_view,
                              plan_rebind)
from ripple.registry import Thread, ThreadRegistry

from tests.support import StubModel, host_config, make_config

MODEL = "m1"
FULL = {1: 60.0, 2: 40.0, 3: 30.0, 4: 22.0}


# ---------------------------------------------------------------------------
# The fleet as `seed_report` reads it
# ---------------------------------------------------------------------------
class _Host:
    """A node with just the facts the inventory asks for."""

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
    def __init__(self, hosts: list[_Host], curves: CurveStore | None = None) -> None:
        self.hosts = hosts
        self.curves = curves


def config(*, levels: int = 4, rebind: bool = True, curve_file: str | None = None):
    curve = CurveConfig(levels=levels)
    rebind_cfg = RebindConfig(enabled=rebind)
    placement = PlacementConfig(curve=curve, rebind=rebind_cfg,
                                migrate=MigrateConfig())
    if curve_file is not None:
        placement = PlacementConfig(curve=curve, curve_file=curve_file,
                                    rebind=rebind_cfg, migrate=MigrateConfig())
    return make_config([], placement=placement)


def measured(name: str, curve: dict[int, float] | None = None, **kw) -> _Host:
    return _Host(name, models={MODEL: True},
                 curves={MODEL: FULL if curve is None else curve}, **kw)


# ---------------------------------------------------------------------------
# 1. The inventory
# ---------------------------------------------------------------------------
def test_the_report_lists_the_levels_per_host_and_model() -> None:
    report = seed_report(_Fleet([measured("M5"),
                                 measured("M3", {1: 43.5, 2: 31.6})]),
                         config())

    assert report == {"levels": {"M5": {MODEL: [1, 2, 3, 4]},
                                 "M3": {MODEL: [1, 2]}},
                      "file_error": None}


def test_the_report_is_informational_and_has_no_verdict_keys() -> None:
    """The shape *is* the contract: nothing here can be read as a gate."""
    report = seed_report(_Fleet([measured("M5", {})]), config())

    assert set(report) == {"levels", "file_error"}
    assert report["levels"] == {"M5": {MODEL: []}}, "an empty curve is a count of 0"


def test_a_utility_model_is_not_inventoried() -> None:
    """An embedding carries no thread and no decode curve — nothing to list."""
    fleet = _Fleet([_Host("M5", models={MODEL: True, "embed": True},
                          curves={MODEL: FULL}, types={"embed": "embedding"})])

    report = seed_report(fleet, config())

    assert report["levels"]["M5"] == {MODEL: [1, 2, 3, 4]}


def test_a_disabled_host_and_an_unloaded_model_are_not_listed() -> None:
    fleet = _Fleet([measured("M5"), measured("M3", enabled=False),
                    _Host("M2", models={MODEL: False}, curves={MODEL: FULL})])

    report = seed_report(fleet, config())

    assert set(report["levels"]) == {"M5", "M2"}, "a disabled node is not a node"
    assert report["levels"]["M2"] == {}, "a model that is not resident has no curve"


def test_a_damaged_file_is_the_one_finding() -> None:
    store = CurveStore()
    store.error = "~/.ripple/curve.json is unreadable (ValueError: boom)"

    report = seed_report(_Fleet([measured("M5")], curves=store), config())

    assert report["file_error"] == store.error


# ---------------------------------------------------------------------------
# 2. `/healthz` carries the report and no migration object
# ---------------------------------------------------------------------------
async def test_healthz_reports_the_seed_and_no_readiness_object(
        stub_factory, ripple_factory) -> None:
    stub = stub_factory(models=[StubModel(id=MODEL, loaded=True)])
    cfg = make_config([host_config("A", stub.url, node_id=stub.state.node_id)])
    harness = await ripple_factory(cfg)

    payload = await harness.healthz()

    assert "migration" not in payload, "the readiness gate is gone (issue #218)"
    seed = payload["seed"]
    assert set(seed) == {"levels", "file_error"}
    assert seed["levels"] == {"A": {MODEL: []}}, "one node, nothing measured yet"
    assert seed["file_error"] is None


# ---------------------------------------------------------------------------
# 3. The guard: no curve file, one measured level, still a price
# ---------------------------------------------------------------------------
def real_host(name: str, *, rate: float, tg: float, pp: float = 1000.0) -> HostRuntime:
    """A host whose only measured level is `rate_h(1)` — nothing else on disk."""
    cfg = HostConfig(name=name, addresses=[f"http://{name}.test:8000"],
                     pp_tps=pp, tg_tps=tg, spill_threshold=4, max_threads=20)
    host = HostRuntime(cfg=cfg, client=None)     # no HTTP on the decision path
    host.healthy = True
    host.status = "healthy"
    host.identity_ok = True
    host.inflight = 0
    host.models[MODEL] = ModelInfo(id=MODEL, available=True, loaded=True)
    host.metrics[MODEL] = {"tg_tps": tg}
    # An **empty** store: no `curve.json` was ever written.
    host.curve_store = CurveStore()
    now = time.time()
    for age in (15.0, 10.0, 5.0):
        host.series_ring.add(MODEL, 1.0, rate, now=now - age)
    assert len(host.series_ring.points()) >= CURVE_MIN_BUCKETS
    return host


def idle_thread(key: str, host: str) -> Thread:
    now = time.time()
    return Thread(key=key, model=MODEL, host=host, prefix="p",
                  source="fingerprint", created=now - 3600,
                  last_seen=now - 60.0, turns=3, holds_slot=True,
                  kind="interactive", active=0, last_prompt_tokens=4_000,
                  last_rebind=0.0)


def test_no_curve_file_still_prices_both_decisions(tmp_path) -> None:
    """The loop must not return: one level is enough to price any stream count.

    `curve.json` is absent (`tmp_path/"absent.json"` was never written) and each
    node measured exactly `rate_h(1)`. Both decisions reach the arithmetic:
    `plan_rebind` reports a `Δtotal` instead of `no_curve`, and
    `decide_migration` prices the move instead of refusing for a missing level.
    """
    cfg = config(curve_file=str(tmp_path / "absent.json"))
    m5 = real_host("M5", rate=60.2, tg=18.3)
    m3 = real_host("M3", rate=43.5, tg=43.5)
    fleet = _Fleet([m5, m3])
    registry = ThreadRegistry(AffinityConfig())
    for i in range(5):
        registry.threads[f"a{i}"] = idle_thread(f"a{i}", "M5")

    plan = plan_rebind(fleet, cfg, registry, now=time.time())

    assert plan.reason != "no_curve", plan
    assert plan.delta_total is not None, "a single level must price a move"

    view = fleet_view(fleet, cfg, registry, MODEL)
    for thread in registry.threads.values():
        state = ThreadState(host=thread.host, turns=thread.turns,
                            created=thread.created, last_turn_at=thread.last_seen,
                            ttl_remaining_s=1800.0)
        decision = decide_migration(cfg=cfg, thread_state=state, fleet=view,
                                    prompt_tokens=4_000, now_s=time.time())
        assert decision.reason != "no_curve", decision
        assert "delta_total" in decision.priced, decision
