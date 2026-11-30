"""Memory pressure is a preference, never a veto (GitHub #55, internal #203).

The eviction guard (FA-18) forecasts `estimated_size` sums against
`hard_threshold × ceiling` and only refuses when a locked, pinned or busy model
would be the victim. Between "the forecast fits" and "the node is nearly full"
there is a wide band in which the *preferred* node keeps accepting cold loads:
a whale resident at 74 % of the ceiling still took every 21 GiB model because
the forecast said it fit, and the fleet ended up with one node at 95 % while
the other idled.

`hosts[].memory_pressure` closes that band as a **preference**: a candidate
whose measured-plus-new bytes cross the declared share stops attracting *new*
bytes, and `choose()` prefers a roomier host **of the same tier**. It is not a
tier of its own (a new constant between `cold_load` and `evict_idle` would be
dropped by `choose()`'s `min(tier)` filter — the veto this issue forbids) and
it is not a `_deficit` offset (the deficit returns 0.1–0.8 slots, so a 10:1
weight would outbid it, and `consistent_hash`/`least_threads` ignore the
deficit entirely).

What these tests pin:

* off, nothing changes — over a matrix of shapes, weights and all three
  binding strategies;
* the reported shape: a 21 GiB model goes to the roomier node, a 0.7 GiB model
  still co-locates on the preferred one;
* the mark works under every strategy, not only under the deficit;
* a marked candidate is never refused — when everybody is above the line the
  existing ordering decides and the decision says so;
* a profile of an already-warm engine adds no bytes and gets no opinion (the
  #195 trap), and neither does a host without a measured usage;
* an unmarked `evict_idle` still loses to a marked `cold_load`: tier semantics
  are untouched.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ripple.backends import ModelInfo
from ripple.config import AffinityConfig, HostConfig, PlacementConfig
from ripple.hosts import HostRuntime
from ripple.placement import (TIER_COLD_LOAD, TIER_CONFLICT, TIER_EVICT_IDLE,
                              choose, residency_tier)
from ripple.registry import ThreadRegistry

from tests.support import (StubModel, chat_body, host_config, make_config,
                           prompt_for)

GIB = 1024 ** 3
# Two identical machines: 200 GiB of model memory each.
CEILING = 200 * GIB
WHALE = "Qwen3.8-Flash-Next-oQ4e-mtp"
BIG = "Qwen3.6-35B-A3B-oQ4e-mtp"          # 21 GiB, the load from the report
SMALL = "Qwen3-Embedding-0.6B-oQ8e"       # 0.7 GiB
WHALE_SIZE = 148 * GIB                    # 74 % of the ceiling
BIG_SIZE = 21 * GIB
SMALL_SIZE = int(0.7 * GIB)
LINE = 0.75                               # the operator's memory_pressure


class _Capabilities:
    """Only the capability set matters on the decision path."""

    capabilities = frozenset({"residency", "models", "slots"})


def _model(model_id: str, *, size: int = 0, loaded: bool = False,
           pinned: bool = False, last_access: float = 1_000.0,
           source: str = "") -> ModelInfo:
    return ModelInfo(id=model_id, available=True, loaded=loaded,
                     estimated_size=size, actual_size=size, pinned=pinned,
                     last_access=last_access, source_model_id=source)


def _host(name: str, *, models: tuple[ModelInfo, ...] = (), weight: float = 1.0,
          used: int | None = 0, pressure: float | None = None,
          hard_threshold: float = 0.95, max_threads: int = 20,
          prefer_resident: bool = True) -> HostRuntime:
    cfg = HostConfig(name=name, addresses=[f"http://{name}.test:8000"],
                     weight=weight, max_threads=max_threads,
                     prefer_resident=prefer_resident)
    cfg.hard_threshold = hard_threshold
    cfg.memory_pressure = pressure
    host = HostRuntime(cfg=cfg, client=None)
    host.healthy = True
    host.status = "healthy"
    host.identity_ok = True
    host.ceiling_bytes = CEILING
    host.guard_enabled = True
    host.used_bytes = used
    host.backend = _Capabilities()  # type: ignore[assignment]
    for m in models:
        host.models[m.id] = m
    return host


def _decide(hosts: list[HostRuntime], model: str, *, strategy: str = "deficit",
            key: str = "thread-1"):
    """One `choose()` over a bare fleet — no HTTP, no clocks."""
    cfg = make_config([h.cfg for h in hosts],
                      placement=PlacementConfig(binding_strategy=strategy))
    fleet = SimpleNamespace(hosts=list(hosts),
                            stats=SimpleNamespace(degraded_pool_decisions=0))
    return choose(fleet, cfg, ThreadRegistry(AffinityConfig()), model,
                  thread_key=key)


def _candidate(decision, name: str):
    for cand in decision.candidates:
        if cand.host.cfg.name == name:
            return cand
    raise AssertionError(f"{name} is missing from the candidate set")


def _repro_fleet(*, pressure: float | None = LINE) -> list[HostRuntime]:
    """The reported shape: `a` holds the whale at 74 %, `b` is nearly empty.

    `a` carries ten times `b`'s weight, so without the preference every cold
    load goes to `a` — which is exactly the bug: the forecast fits, so the
    guard never objects.
    """
    return [
        _host("a", weight=10.0, used=WHALE_SIZE, pressure=pressure, models=(
            _model(WHALE, size=WHALE_SIZE, loaded=True),
            _model(BIG, size=BIG_SIZE),
            _model(SMALL, size=SMALL_SIZE),
        )),
        _host("b", weight=1.0, used=20 * GIB, pressure=pressure, models=(
            _model(WHALE, size=WHALE_SIZE),
            _model(BIG, size=BIG_SIZE),
            _model(SMALL, size=SMALL_SIZE),
        )),
    ]


# ---------------------------------------------------------------------------
# 1. The reported shape
# ---------------------------------------------------------------------------
def test_a_big_load_goes_to_the_roomier_node():
    """21 GiB against 148 GiB used is 84.5 % — over the line on `a`, not on `b`."""
    hosts = _repro_fleet()

    decision = _decide(hosts, BIG)

    assert decision.host is hosts[1], decision.note
    assert decision.reason == "cold_load"
    # The preferred node was passed over for one reason, and it is on the record.
    skipped = _candidate(decision, "a")
    assert skipped.tier == TIER_COLD_LOAD
    assert skipped.pressure == pytest.approx((WHALE_SIZE + BIG_SIZE) / CEILING)
    assert skipped.note == "pressure 0.84 >= 0.75"
    assert "skipped a above memory_pressure (0.84 >= 0.75)" in (decision.note or "")


def test_a_small_load_still_colocates_on_the_preferred_node():
    """0.7 GiB is 74.4 % — under the line, so weight decides and `a` keeps it.

    This is the half of the issue that a measured-only check would get wrong in
    the other direction: the preference must not push every request off the
    preferred node, only the ones that cross the declared share.
    """
    hosts = _repro_fleet()

    decision = _decide(hosts, SMALL)

    assert decision.host is hosts[0], decision.note
    assert _candidate(decision, "a").pressure is None
    assert "memory_pressure" not in (decision.note or "")


# ---------------------------------------------------------------------------
# 2. Off is today, over the whole matrix
# ---------------------------------------------------------------------------
def _shape(name: str, *, weight_a: float) -> tuple[list[HostRuntime], str]:
    """One of the four candidate shapes, both hosts offering the model."""
    if name == "resident":
        hosts = [
            _host("a", weight=weight_a, used=int(0.1 * CEILING), models=(
                _model(BIG, size=BIG_SIZE, loaded=True),)),
            _host("b", weight=1.0, used=int(0.1 * CEILING), models=(
                _model(BIG, size=BIG_SIZE),)),
        ]
        return hosts, BIG
    if name == "cold":
        hosts = [
            _host("a", weight=weight_a, used=int(0.1 * CEILING), models=(
                _model(BIG, size=BIG_SIZE),)),
            _host("b", weight=1.0, used=int(0.1 * CEILING), models=(
                _model(BIG, size=BIG_SIZE),)),
        ]
        return hosts, BIG
    if name == "evict_idle":
        # `a` holds a whale it would have to unload for the 21 GiB request.
        hosts = [
            _host("a", weight=weight_a, used=int(0.1 * CEILING), models=(
                _model(WHALE, size=180 * GIB, loaded=True),
                _model(BIG, size=BIG_SIZE),)),
            _host("b", weight=1.0, used=int(0.1 * CEILING), models=(
                _model(BIG, size=BIG_SIZE),)),
        ]
        return hosts, BIG
    if name == "conflict":
        # The same eviction, but the whale is pinned: `a` is out.
        hosts = [
            _host("a", weight=weight_a, used=int(0.1 * CEILING), models=(
                _model(WHALE, size=180 * GIB, loaded=True, pinned=True),
                _model(BIG, size=BIG_SIZE),)),
            _host("b", weight=1.0, used=int(0.1 * CEILING), models=(
                _model(BIG, size=BIG_SIZE),)),
        ]
        return hosts, BIG
    raise AssertionError(name)


SHAPES = ("resident", "cold", "evict_idle", "conflict")
WEIGHTS = (1.0, 10.0)
STRATEGIES = ("deficit", "consistent_hash", "least_threads")


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("weight_a", WEIGHTS)
@pytest.mark.parametrize("strategy", STRATEGIES)
def test_the_knob_off_is_the_decision_of_today(shape, weight_a, strategy):
    """Same fleet twice: without the knob, and with it declared but not crossed.

    Both runs must answer with the same host and the same reason — a knob that
    is merely present may not move a single placement. (`used_bytes` is 10 % in
    every shape, so no candidate reaches the line; the tiers decide as they
    always did.)
    """
    off, model = _shape(shape, weight_a=weight_a)
    on, _ = _shape(shape, weight_a=weight_a)
    for host in on:
        host.cfg.memory_pressure = LINE

    before = _decide(off, model, strategy=strategy)
    after = _decide(on, model, strategy=strategy)

    assert after.host is not None and before.host is not None
    assert after.host.cfg.name == before.host.cfg.name
    assert after.reason == before.reason
    assert all(c.pressure is None for c in after.candidates)
    assert "memory_pressure" not in (after.note or "")


def test_the_knob_off_leaves_the_fleet_alone_even_when_the_host_is_full():
    """`None` is off, not "line at zero": the repro fleet places as before."""
    hosts = _repro_fleet(pressure=None)

    decision = _decide(hosts, BIG)

    assert decision.host is hosts[0]
    assert all(c.pressure is None for c in decision.candidates)


# ---------------------------------------------------------------------------
# 3. Every strategy, not only the deficit
# ---------------------------------------------------------------------------
def test_a_marked_candidate_loses_under_the_deficit():
    hosts = _repro_fleet()

    assert _decide(hosts, BIG).host is hosts[1]


def test_a_marked_candidate_loses_under_consistent_hash():
    """The ring is built from host names, so a key that lands on `a` exists.

    Found by asking the unmarked fleet, not by hard-coding a hash: the test is
    about the preference, not about one SHA-256 prefix.
    """
    off = _repro_fleet(pressure=None)
    key = next(k for k in (f"thread-{i}" for i in range(500))
               if _decide(off, BIG, strategy="consistent_hash", key=k).host is off[0])

    on = _repro_fleet()
    decision = _decide(on, BIG, strategy="consistent_hash", key=key)

    assert decision.host is on[1], decision.note


def test_a_marked_candidate_loses_under_least_threads():
    """No thread is open, so the tie-break is the weight — 10:1 for `a`."""
    off = _repro_fleet(pressure=None)
    assert _decide(off, BIG, strategy="least_threads").host is off[0]

    on = _repro_fleet()
    decision = _decide(on, BIG, strategy="least_threads")

    assert decision.host is on[1], decision.note


# ---------------------------------------------------------------------------
# 4. Never a veto
# ---------------------------------------------------------------------------
def test_all_candidates_above_the_line_still_place_with_a_note():
    """Nobody is roomier, so the existing ordering decides — and says why."""
    hosts = _repro_fleet()
    for host in hosts:
        host.used_bytes = WHALE_SIZE          # both at 74 %

    decision = _decide(hosts, BIG)

    assert decision.host is hosts[0]          # the 10:1 weight, unchanged
    assert decision.error_status is None
    assert all(c.pressure is not None for c in decision.candidates)
    assert "all candidates above memory_pressure" in (decision.note or "")


def test_a_lone_marked_candidate_is_placed_not_refused():
    """A single host over its own line is still the only host there is."""
    hosts = [_host("a", used=WHALE_SIZE, pressure=LINE, models=(
        _model(WHALE, size=WHALE_SIZE, loaded=True),
        _model(BIG, size=BIG_SIZE),))]

    decision = _decide(hosts, BIG)

    assert decision.host is hosts[0]
    assert decision.error_status is None
    assert _candidate(decision, "a").pressure is not None
    assert "all candidates above memory_pressure" in (decision.note or "")


# ---------------------------------------------------------------------------
# 5. What adds no bytes gets no opinion
# ---------------------------------------------------------------------------
def test_a_profile_of_a_warm_engine_is_not_marked():
    """The #195 condition, reused: the engine is warm, the profile adds nothing.

    Summing the request's own `estimated_size` here would forecast a second
    whale that does not exist — the double count #195 removed from the guard.
    """
    host = _host("a", used=WHALE_SIZE, pressure=LINE, models=(
        _model(WHALE, size=WHALE_SIZE, loaded=True),
        _model(f"{WHALE}:agent", size=WHALE_SIZE, loaded=True, source=WHALE,
               last_access=1_100.0),
        _model(f"{WHALE}:think-1m", size=WHALE_SIZE, source=WHALE),
    ))

    cand = residency_tier(host, f"{WHALE}:think-1m", None, ThreadRegistry(AffinityConfig()))

    assert cand.tier == TIER_COLD_LOAD
    assert cand.pressure is None
    assert "pressure" not in (cand.note or "")
    # …and `choose()` agrees: no note, no skipped host.
    decision = _decide([host], f"{WHALE}:think-1m")
    assert decision.host is host
    assert "memory_pressure" not in (decision.note or "")


def test_without_a_measured_usage_there_is_no_opinion():
    """`used_bytes is None` is "not measured", never "empty": no mark, no note."""
    host = _host("a", used=None, pressure=LINE, models=(
        _model(WHALE, size=WHALE_SIZE, loaded=True),
        _model(BIG, size=BIG_SIZE),))

    cand = residency_tier(host, BIG, None, ThreadRegistry(AffinityConfig()))

    assert cand.tier == TIER_COLD_LOAD
    assert cand.pressure is None
    assert cand.note is None


# ---------------------------------------------------------------------------
# 6. Tier semantics are untouched
# ---------------------------------------------------------------------------
def test_an_evict_idle_candidate_is_demoted_only_within_its_tier():
    """Two hosts that both have to evict: the roomier one wins.

    Same tier, so the preference applies; the marked candidate keeps its tier
    and simply stops being preferred.
    """
    hosts = [
        _host("a", weight=10.0, used=WHALE_SIZE, pressure=LINE, models=(
            _model(WHALE, size=180 * GIB, loaded=True),
            _model(BIG, size=BIG_SIZE),)),
        _host("b", weight=1.0, used=int(0.3 * CEILING), pressure=LINE, models=(
            _model(WHALE, size=180 * GIB, loaded=True),
            _model(BIG, size=BIG_SIZE),)),
    ]

    decision = _decide(hosts, BIG)

    assert _candidate(decision, "a").tier == TIER_EVICT_IDLE
    assert _candidate(decision, "a").pressure is not None
    assert _candidate(decision, "b").tier == TIER_EVICT_IDLE
    assert _candidate(decision, "b").pressure is None
    assert decision.host is hosts[1], decision.note
    assert decision.reason == "evict_idle"


def test_an_unmarked_evict_idle_never_beats_a_marked_cold_load():
    """The trap: tier precedence survives the preference.

    `a` would only have to load (marked, over its line); `b` would have to
    evict an idle model (unmarked only because nobody measured its memory).
    Letting `b` win would be worse than the bug — a cold load beats an
    eviction, whatever the pressure says.
    """
    hosts = [
        _host("a", used=160 * GIB, pressure=LINE, models=(
            _model(WHALE, size=160 * GIB, loaded=True),
            _model(BIG, size=BIG_SIZE),)),
        _host("b", used=None, pressure=LINE, models=(
            _model(WHALE, size=190 * GIB, loaded=True),
            _model(BIG, size=BIG_SIZE),)),
    ]

    decision = _decide(hosts, BIG)

    assert _candidate(decision, "a").tier == TIER_COLD_LOAD
    assert _candidate(decision, "a").pressure is not None
    assert _candidate(decision, "b").tier == TIER_EVICT_IDLE
    assert decision.host is hosts[0], decision.note


def test_a_conflict_is_not_rescued_by_the_preference():
    """A locked/pinned host is out for the same reason it always was."""
    hosts = [
        _host("a", used=WHALE_SIZE, pressure=LINE, models=(
            _model(WHALE, size=180 * GIB, loaded=True, pinned=True),
            _model(BIG, size=BIG_SIZE),)),
        _host("b", used=WHALE_SIZE, pressure=LINE, models=(
            _model(BIG, size=BIG_SIZE),)),
    ]

    decision = _decide(hosts, BIG)

    assert _candidate(decision, "a").tier == TIER_CONFLICT
    assert decision.host is hosts[1]


# ---------------------------------------------------------------------------
# 7. The same shape over the wire
# ---------------------------------------------------------------------------
async def test_the_reported_shape_through_the_proxy(stub_factory, ripple_factory):
    """`used_bytes` is oMLX's `current_model_memory`, so the fleet must carry it.

    The unit tests set `used_bytes` by hand; this one lets the probe read it off
    a stub node, so a wiring mistake between `/health` and the forecast cannot
    pass unnoticed.
    """
    a = stub_factory(models=[StubModel(id=WHALE, loaded=True, estimated_size=WHALE_SIZE),
                             StubModel(id=BIG, estimated_size=BIG_SIZE)],
                     final_ceiling=CEILING, current_model_memory=WHALE_SIZE)
    b = stub_factory(models=[StubModel(id=WHALE, estimated_size=WHALE_SIZE),
                             StubModel(id=BIG, estimated_size=BIG_SIZE)],
                     final_ceiling=CEILING, current_model_memory=20 * GIB)
    harness = await ripple_factory(make_config([
        host_config("a", a.url, node_id=a.state.node_id, weight=10,
                    memory_pressure=LINE),
        host_config("b", b.url, node_id=b.state.node_id, weight=1,
                    memory_pressure=LINE),
    ]))

    resp = await harness.ok(chat_body(BIG, prompt_for(0), turns=2))

    assert resp.headers["x-ripple-host"] == "b"
    assert resp.headers["x-ripple-reason"] == "cold_load"
    assert a.state.chat_calls == 0
