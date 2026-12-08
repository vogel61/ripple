"""The optimizer's decision (issue #80): relative load picks the source, Δtotal
picks the destination.

The two halves of the operator's question are answered by two different numbers,
and this file pins both:

* **who gives** — the host with the highest `relative_load(model)` that still
  holds an idle thread. Not the requesting thread (it is busy by definition),
  not "the other host".
* **who takes** — the host with the highest `Δtotal`, computed from the measured
  concurrency curves of the two hosts, on the model the thread carries. With
  three nodes the pairwise answer is simply wrong.

`Δtotal` is the fleet's aggregate decode rate after the move minus before it, so
batching is inside the number: a host that lost per-stream speed while gaining in
aggregate is loaded correctly and the optimizer stays quiet. That is the
counter-case below, and it is the reason the ratio alone never decides.

Numbers are the ones measured on 18.11.2026 (issue #80): M5 delivers 60.2 tok/s
on one stream and 18.3 per stream on five (91.5 in aggregate, 1.52× the
single-stream rate), M3 43.5 alone.
"""

from __future__ import annotations

import time

from ripple.backends import ModelInfo
from ripple.config import (AffinityConfig, Config, HostConfig, MigrateConfig,
                           PlacementConfig, RebindConfig)
from ripple.hosts import CURVE_MIN_BUCKETS, HostRuntime
from ripple.placement import (MigrateFleet, MigrateHost, ThreadState, _curve_rate,
                              _delta_total, admit, choose, decide_migration,
                              effective_streams, fleet_view, plan_rebind,
                              priced_streams)
from ripple.registry import Thread, ThreadRegistry

from tests.support import make_config

MODEL = "m1"

# Measured 18.11.2026. The M5 batches: five streams deliver 91.5 in aggregate,
# 1.52× what one stream gets, although each stream is three times slower.
M5_CURVE = {1: 60.2, 2: 38.0, 3: 28.0, 4: 22.0, 5: 18.3}
M3_CURVE = {1: 43.5, 2: 31.6, 3: 24.0}


class _FakeFleet:
    def __init__(self, hosts: list[HostRuntime]) -> None:
        self.hosts = hosts

    def get(self, name: str) -> HostRuntime | None:
        for h in self.hosts:
            if h.cfg.name == name:
                return h
        return None


def seed_curve(host: HostRuntime, points: dict[int, float], *, model: str = MODEL,
               now: float | None = None) -> None:
    """Give the host a measured curve: `CURVE_MIN_BUCKETS` clean buckets per level.

    One bucket is an anecdote and `curve()` refuses it (that rule is the whole
    point of the minimum), so a test that wants a point has to write as many as
    production would.
    """
    base = time.time() if now is None else now
    # One sample per bucket: a bucket holds *one* concurrency level, so three
    # buckets at the same level need three different 5 s slots.
    step = 0
    for n, rate in sorted(points.items()):
        for _ in range(CURVE_MIN_BUCKETS):
            host.series_ring.add(model, float(n), rate, now=base - 600 + step * 5)
            step += 1


def host(name: str, *, curve: dict[int, float] | None = None, tg: float | None = None,
         pp: float = 1000.0, loaded: bool = True, inflight: int = 0,
         spill: int = 4, max_threads: int = 20) -> HostRuntime:
    cfg = HostConfig(name=name, addresses=[f"http://{name}.test:8000"], weight=1.0,
                     pp_tps=pp, tg_tps=tg, spill_threshold=spill,
                     max_threads=max_threads)
    h = HostRuntime(cfg=cfg, client=None)      # no HTTP on the decision path
    h.healthy = True
    h.status = "healthy"
    h.identity_ok = True
    h.inflight = inflight
    if loaded:
        h.models[MODEL] = ModelInfo(id=MODEL, available=True, loaded=True)
    if curve:
        seed_curve(h, curve)
        # The current per-stream rate: what the node is delivering *now*, which is
        # the numerator of the relative load.
        h.metrics[MODEL] = {"tg_tps": tg if tg is not None else curve[min(curve)],
                            "tg_samples": 9}
    return h


def registry_with(*threads: Thread) -> ThreadRegistry:
    reg = ThreadRegistry(AffinityConfig())
    for t in threads:
        reg.threads[t.key] = t
    return reg


def idle_thread(key: str, on: str, *, tokens: int = 4_000, turns: int = 3,
                idle: float = 60.0, model: str = MODEL, kind: str = "interactive",
                active: int = 0, last_rebind: float = 0.0) -> Thread:
    now = time.time()
    return Thread(key=key, model=model, host=on, prefix="p", source="fingerprint",
                  created=now - 3600, last_seen=now - idle, turns=turns,
                  holds_slot=True, kind=kind, active=active,
                  last_prompt_tokens=tokens, last_rebind=last_rebind)


def cfg(**rebind) -> Config:
    return make_config([], placement=PlacementConfig(
        thread_decay_seconds=300.0, rebind=RebindConfig(**rebind)))


# ---------------------------------------------------------------------------
# 1. The source is the relatively loaded host, and an *idle* thread leaves it
# ---------------------------------------------------------------------------
def test_five_requests_on_one_host_and_the_other_idle_moves_an_idle_thread() -> None:
    """The case from the issue: M5 at five streams, M3 idle.

    Δtotal = [1·rate_M3(1) + 4·rate_M5(4)] − [5·rate_M5(5)]
           = [43.5 + 4·22.0] − [5·18.3] = 131.5 − 91.5 = +40.0 tok/s

    The fleet gains 40 tok/s in aggregate, so one thread goes — the idle one, and
    the report carries the number.

    `idle=1.0` is what makes this *five streams*: since issue #218 the price is
    the streams that are running, weighted by `weighted_slots`, and five
    conversations that went quiet a minute ago fade to 3.2 and price as four
    (see `test_five_quiet_threads_price_the_source_at_their_decayed_count`).
    """
    m5 = host("M5", curve=M5_CURVE, tg=18.3)      # 18.3 of 60.2 → load 0.70
    m3 = host("M3", curve=M3_CURVE, tg=43.5)      # idle: 43.5 of 43.5 → load 0.0
    reg = registry_with(*[idle_thread(f"t{i}", "M5", idle=1.0) for i in range(5)])

    plan = plan_rebind(_FakeFleet([m5, m3]), cfg(), reg)

    assert plan.moves, plan.reason
    assert plan.src == "M5", "the relatively loaded host is the source"
    assert plan.dst == "M3"
    assert plan.delta_total == 40.0
    assert plan.reason == "ok"
    moved = plan.thread
    assert moved is not None and moved.host == "M5" and moved.active == 0
    assert "40.0" in (plan.detail or "") or plan.delta_total == 40.0


def test_five_quiet_threads_price_the_source_at_their_decayed_count() -> None:
    """A bound thread that went quiet is not a running stream (issue #218).

    Five conversations idle for a minute on a 300 s decay weigh
    `5 · (1 − 60/300)² = 3.2` streams, so the source is priced at `n = 4`, not at
    the five `registry.slots` reports. That is the whole point of the change: a
    node carrying the operator's own quiet sessions was priced at a concurrency
    it never reached, every move onto it looked like a loss, and the fleet
    compounded its own idleness into a reason not to move.

    Δtotal = [1·43.5 + 3·28.0] − [4·22.0] = 127.5 − 88.0 = +39.5 tok/s
    """
    m5 = host("M5", curve=M5_CURVE, tg=18.3)
    m3 = host("M3", curve=M3_CURVE, tg=43.5)
    reg = registry_with(*[idle_thread(f"t{i}", "M5") for i in range(5)])   # idle=60

    assert priced_streams(0, 3.2) == (4, 3), "ceil(3.2) = 4 with the thread, 3 without"

    plan = plan_rebind(_FakeFleet([m5, m3]), cfg(), reg)

    assert plan.moves, plan.reason
    assert plan.delta_total == 39.5


def test_the_source_is_the_host_with_the_higher_relative_load() -> None:
    """Two hosts hold idle threads; the more relatively loaded one gives.

    M5 delivers 18.3 of its 60.2 single-stream rate (load 0.70), M3 its full 43.5
    (load 0.0) — so M5 is the source even though M3 is the faster machine alone.
    """
    m5 = host("M5", curve=M5_CURVE, tg=18.3)
    m3 = host("M3", curve=M3_CURVE, tg=43.5)
    reg = registry_with(*[idle_thread(f"t{i}", "M5", idle=1.0) for i in range(5)],
                        idle_thread("on_m3", "M3", idle=1.0))

    plan = plan_rebind(_FakeFleet([m5, m3]), cfg(), reg)

    assert plan.src == "M5", "0.70 > 0.00"
    assert plan.moves, plan.reason
    # n = 5, m = 0 → [1·43.5 + 4·22.0] − [5·18.3] = 131.5 − 91.5 = +40.0
    assert plan.delta_total == 40.0
    assert plan.dst == "M3"


def test_a_thread_with_a_request_in_flight_never_moves() -> None:
    """The candidate list is idle threads: a running request is work, not a price."""
    m5 = host("M5", curve=M5_CURVE, tg=18.3)
    m3 = host("M3", curve=M3_CURVE, tg=43.5)
    reg = registry_with(idle_thread("busy", "M5", active=1))

    plan = plan_rebind(_FakeFleet([m5, m3]), cfg(), reg)

    assert not plan.moves
    assert plan.reason == "no_target", "the busy thread is not even a candidate"


# ---------------------------------------------------------------------------
# 2. No curve, no move — an *empty* curve is the only refusal left
# ---------------------------------------------------------------------------
def test_a_destination_without_a_curve_is_no_curve() -> None:
    """M3 has no concurrency curve **at all**: the move cannot be priced.

    The rate is *not* guessed from `tg_tps` (the old rule did exactly that, and
    migrated a thread onto an idle M3 that then delivered 3.9 tok/s). One
    measured level is enough (issue #218); nothing at all is not.
    """
    m5 = host("M5", curve=M5_CURVE, tg=18.3)
    m3 = host("M3", curve=None, tg=43.5)
    reg = registry_with(idle_thread("t0", "M5"))

    plan = plan_rebind(_FakeFleet([m5, m3]), cfg(), reg)

    assert not plan.moves
    assert plan.reason == "no_curve"
    assert plan.delta_total is None
    assert "dst" in (plan.detail or ""), "the empty curve is named, not a level"


def test_a_source_without_a_curve_is_no_curve() -> None:
    m5 = host("M5", curve=None, tg=18.3)
    m3 = host("M3", curve=M3_CURVE, tg=43.5)
    reg = registry_with(idle_thread("t0", "M5"))

    plan = plan_rebind(_FakeFleet([m5, m3]), cfg(), reg)

    assert not plan.moves
    assert plan.reason == "no_curve"


def test_a_level_above_the_measured_one_is_saturated_not_refused() -> None:
    """M3's curve stops at n = 1; `rate_M3(2)` is `T(1)/2`, not a refusal.

    Issue #218: a level above the highest measured one is bandwidth-bound, so
    the aggregate is held and the per-stream rate is `T(k_max)/k`. Conservative
    — it never claims a gain the node was not measured to deliver — and still a
    number, which is the difference between "no" and "not measured".
    """
    m5 = host("M5", curve=M5_CURVE, tg=18.3)
    m3 = host("M3", curve={1: 43.5}, tg=43.5, inflight=1)
    # One request *running* on M3 → m = 1 → the move needs rate_M3(2).
    reg = registry_with(idle_thread("t0", "M5"), idle_thread("on_m3", "M3"))

    plan = plan_rebind(_FakeFleet([m5, m3]), cfg(), reg)

    assert plan.reason != "no_curve", plan
    assert plan.delta_total is not None
    # n = 1, m = 1: [2·(43.5/2) + 0] − [1·43.5 + 1·60.2] = 43.5 − 103.7
    assert plan.delta_total == -60.2


# ---------------------------------------------------------------------------
# 3. Δtotal ≤ 0 → no move, and the reason names the number
# ---------------------------------------------------------------------------
def test_delta_non_positive_keeps_a_correctly_loaded_host_working() -> None:
    """The counter-case the issue demands: no move even though the split looks
    lopsided.

    M5 at five streams delivers 91.5 tok/s in aggregate; its fifth stream still
    *adds* 91.5 − 4·19.0 = 15.5 tok/s to the fleet, because the weights are read
    once for all five streams. An idle node whose first stream gets 10.0 tok/s
    cannot replace that:

    Δtotal = [1·10.0 + 4·19.0] − [5·18.3] = 86.0 − 91.5 = −5.5 tok/s

    The ratio (0.70) proposed M5 as the source — that is all it is allowed to do.
    The number decides, and it decides nothing.
    """
    m5 = host("M5", curve={1: 60.2, 4: 19.0, 5: 18.3}, tg=18.3)
    weak = host("M3", curve={1: 10.0, 2: 11.0}, tg=10.0)
    reg = registry_with(*[idle_thread(f"t{i}", "M5", idle=1.0) for i in range(5)])

    plan = plan_rebind(_FakeFleet([m5, weak]), cfg(), reg)

    assert not plan.moves
    assert plan.reason == "delta_non_positive"
    assert plan.delta_total == -5.5
    assert "-5.5" in (plan.detail or ""), "the report names the number"


# ---------------------------------------------------------------------------
# 4. The cheapest candidate first
# ---------------------------------------------------------------------------
def test_the_cheap_thread_moves_before_the_expensive_one() -> None:
    """A 3-turn thread with a small prompt beats a 500-turn thread with a huge one.

    Turns are not the price; `last_prompt_tokens` is. The 500-turn conversation
    went through compression and still carries 200k tokens — moving it costs
    200 s of prefill on the destination, the 3-turn one 4 s.
    """
    m5 = host("M5", curve=M5_CURVE, tg=18.3)
    m3 = host("M3", curve=M3_CURVE, tg=43.5, pp=1000.0)
    cheap = idle_thread("cheap", "M5", tokens=4_000, turns=3)
    dear = idle_thread("dear", "M5", tokens=200_000, turns=500)
    # The source is genuinely loaded: three more streams, priced above the cheap one.
    rest = [idle_thread(f"t{i}", "M5", tokens=6_000, turns=40) for i in range(3)]
    reg = registry_with(dear, cheap, *rest)      # insertion order must not matter

    plan = plan_rebind(_FakeFleet([m5, m3]), cfg(), reg)

    assert plan.moves
    assert plan.thread_key == "cheap"
    assert plan.cost_seconds == 4.0       # 4 000 / 1 000 tok/s


def test_a_thread_without_a_recorded_prompt_size_is_not_moved() -> None:
    """`last_prompt_tokens == 0` = price unknown. A price of 0 would look free."""
    m5 = host("M5", curve=M5_CURVE, tg=18.3)
    m3 = host("M3", curve=M3_CURVE, tg=43.5)
    reg = registry_with(idle_thread("unknown", "M5", tokens=0))

    plan = plan_rebind(_FakeFleet([m5, m3]), cfg(), reg)

    assert not plan.moves
    assert plan.reason == "price_unknown"


# ---------------------------------------------------------------------------
# 5. Three hosts: the destination is the highest Δtotal, not the first other
# ---------------------------------------------------------------------------
def test_three_hosts_pick_the_best_delta_not_the_first_other() -> None:
    """A weak idle node sits before the strong one in the fleet list.

    Both can take the thread; the weak one gains 1·25.0, the strong one 1·43.5
    against the source's 4·22.0. The strong node wins on Δtotal even though it is
    the *second* other host.
    """
    m5 = host("M5", curve=M5_CURVE, tg=18.3)
    weak = host("M3", curve={1: 25.0, 2: 26.0}, tg=25.0)
    strong = host("M2", curve={1: 50.0, 2: 34.0}, tg=50.0)
    reg = registry_with(*[idle_thread(f"t{i}", "M5", idle=1.0) for i in range(5)])

    plan = plan_rebind(_FakeFleet([m5, weak, strong]), cfg(), reg)

    assert plan.moves, plan.reason
    assert plan.src == "M5"
    assert plan.dst == "M2", "the highest Δtotal, not the first other host"
    # [1·50.0 + 4·22.0] − [5·18.3] = 138.0 − 91.5 = +46.5
    assert plan.delta_total == 46.5


# ---------------------------------------------------------------------------
# The formula itself
# ---------------------------------------------------------------------------
def test_delta_total_matches_the_contract_formula() -> None:
    """`[(m+1)·rate_dst(m+1) + (n−1)·rate_src(n−1)] − [m·rate_dst(m) + n·rate_src(n)]`."""
    src = {1.0: 60.0, 2.0: 40.0, 3.0: 30.0, 4.0: 24.0}
    dst = {1.0: 45.0, 2.0: 32.0, 3.0: 25.0}
    # n = 4, m = 1 → after = 2·32.0 + 3·30.0 = 154.0 ; before = 1·45.0 + 4·24.0 = 141.0
    assert _delta_total(src, dst, 4, 1) == (13.0, None)


def test_delta_total_needs_no_point_at_zero_streams() -> None:
    """`m = 0` is an idle destination: `0 · rate` contributes nothing, so no
    `rate(0)` is invented or required."""
    src = {1.0: 60.0, 2.0: 40.0}
    dst = {1.0: 45.0}
    # n = 2, m = 0 → after = 1·45.0 + 1·60.0 = 105.0 ; before = 2·40.0 = 80.0
    assert _delta_total(src, dst, 2, 0) == (25.0, None)


def test_delta_total_is_none_only_when_a_curve_is_empty() -> None:
    """A missing level is priced, not refused (issue #218).

    `src` has only `rate(1)` and is asked for `rate(3)` — the aggregate is held
    at `T(1)` and the rate is `60/3 = 20`; `dst` has only `rate(1)` and is asked
    for `rate(2)` — `45/2 = 22.5`. Only an **empty** curve has no number to
    derive one from.
    """
    assert _delta_total({}, {1.0: 45.0, 2.0: 30.0}, 3, 1) == (None, "no_curve src")
    assert _delta_total({1.0: 60.0, 2.0: 40.0}, {}, 2, 1) == (None, "no_curve dst")
    # One point is enough: 2·30.0 + 2·30.0 − (1·45.0 + 3·20.0) = 15.0
    assert _delta_total({1.0: 60.0}, {1.0: 45.0, 2.0: 30.0}, 3, 1) == (15.0, None)


# ---------------------------------------------------------------------------
# The lookup itself: isotonic repair, interpolation, saturation, clamp
# ---------------------------------------------------------------------------
# The operator's own M3 curve (DeepSeek): 47.0, 33.7, 15.8, 13.3 at k = 1..4.
# The aggregate is 47, 67.4, 47.4, 53.2 — it *falls* at k = 3, which no
# additional stream can do to a shared set of weights. The repair makes the
# aggregate non-decreasing and recomputes the rates.
M3_BETA = {1.0: 47.0, 2.0: 33.7, 3.0: 15.8, 4.0: 13.3}


def rate_at(curve: dict[float, float], k: int) -> float:
    """`_curve_rate`'s number, with the `None` case asserted away."""
    rate, _provenance = _curve_rate(curve, k)
    assert rate is not None
    return rate


def test_the_isotonic_repair_fixes_the_measured_curve() -> None:
    """Throughput does not fall when a stream is added; where it does, the
    measurement is wrong and the repair is the curve."""
    rates = [round(rate_at(M3_BETA, k), 1) for k in (1, 2, 3, 4)]

    assert rates == [47.0, 33.7, 22.5, 16.9]
    # The aggregate is non-decreasing after the repair — the property, not the
    # arithmetic, is what the decision relies on.
    totals = [round(rate_at(M3_BETA, k) * k, 1) for k in (1, 2, 3, 4)]
    assert totals == [47.0, 67.4, 67.4, 67.4]
    assert totals == sorted(totals)


def test_above_the_highest_level_the_total_is_held() -> None:
    """Bandwidth-bound decode: `r(k) = T(k_max)/k`, never an invented gain."""
    rate, provenance = _curve_rate(M3_BETA, 8)

    assert provenance == "saturated"
    assert round(rate_at(M3_BETA, 8), 3) == round(67.4 / 8, 3)


def test_below_the_lowest_level_the_rate_is_clamped() -> None:
    """A curve that starts at k = 2 says nothing about k = 1 — so it is the
    `rate(2)` that is used, which understates an idle node by direction."""
    rate, provenance = _curve_rate({2.0: 40.0, 4.0: 30.0}, 1)

    assert provenance == "clamped"
    assert rate == 40.0


def test_between_two_levels_the_total_is_interpolated() -> None:
    """`T` is smooth in k; `r` is not. So `T(2) = (47 + 60)/2 = 53.5`."""
    rate, provenance = _curve_rate({1.0: 47.0, 3.0: 20.0}, 2)

    assert provenance == "interpolated"
    assert round(rate_at({1.0: 47.0, 3.0: 20.0}, 2), 3) == round(53.5 / 2, 3)


def test_every_rate_carries_its_provenance() -> None:
    curve = {1.0: 47.0, 3.0: 20.0}
    assert _curve_rate(curve, 1)[1] == "measured"
    assert _curve_rate(curve, 3)[1] == "measured"
    assert _curve_rate(curve, 2)[1] == "interpolated"
    assert _curve_rate(curve, 9)[1] == "saturated"
    assert _curve_rate({3.0: 20.0}, 1)[1] == "clamped"
    assert _curve_rate({}, 1) == (None, "empty")


def test_effective_streams_counts_what_is_running() -> None:
    """Seven bound threads with two running: two streams, not seven.

    The five idle ones still count *a little* — `weighted_slots` fades them
    quadratically — but once they have faded the answer is the running two. The
    old rule (`registry.slots`) said seven, which priced the node at a rate it
    only reaches under seven concurrent decodes.
    """
    assert effective_streams(2, 2.0) == 2
    assert effective_streams(2, 7.0) == 7, "a thread that answered a second ago still counts"
    assert effective_streams(0, 0.0) == 1, "an idle node is priced at rate_h(1)"
    assert effective_streams(0, 0.0, arriving=1) == 1
    assert effective_streams(3, 1.0, arriving=1) == 4


# ---------------------------------------------------------------------------
# 6. The arriving turn (issue #95): price stay against move, then amortise it
# ---------------------------------------------------------------------------
# The same two measured numbers as the sweep, asked at the one moment a move can
# still be paid for: the prompt is about to be prefilled in full. The decision
# is `turns_left × gain_per_turn > cost × safety_factor + band`, and every test
# below is pure — a fixed `NOW`, plain values, no sleeps, no clock.
NOW = 1_000_000.0

# M3 alone 43.5 tok/s (the level the source runs at in most cases below); the
# deeper levels exist so a source with streams can be priced too.
M3_CURVE = {1: 43.5, 2: 31.6, 3: 24.0, 4: 19.0}

# Δtotal has not moved for five scans: the band is 0 s, so the arithmetic below
# is the contract's, with nothing hidden in a deadband.
STEADY = (16.7, 16.7, 16.7, 16.7, 16.7)


def migrate_cfg(**migrate) -> Config:
    return make_config([], placement=PlacementConfig(
        rebind=RebindConfig(safety_factor=1.5, min_gain_seconds=2.0,
                            per_thread_cooldown_seconds=600.0,
                            assumed_completion_tokens=400),
        migrate=MigrateConfig(**migrate)))


def mhost(name: str, *, curve: dict[int, float] | None = None, pp: float = 1000.0,
          threads: int = 0, on_host: int | None = None, capacity: int = 20,
          inflight: int = 0, spill: int = 4, in_pool: bool = True,
          resident: bool = True) -> MigrateHost:
    return MigrateHost(name=name, pp_tps=pp,
                       curve={float(k): v for k, v in (curve or {}).items()},
                       threads=threads,
                       on_host=threads if on_host is None else on_host,
                       capacity=capacity, inflight=inflight, spill_threshold=spill,
                       in_pool=in_pool, resident=resident)


def two_nodes(*, curve: dict[int, float] | None = None, **dst) -> MigrateFleet:
    """A one-stream M3 and an idle M5 that is 38 % faster on one stream."""
    return MigrateFleet(hosts={"M3": mhost("M3", curve=M3_CURVE, threads=1),
                               "M5": mhost("M5", curve=M5_CURVE if curve is None else curve,
                                           **dst)},
                        delta_history=STEADY)


def tstate(*, turns: int, host: str = "M3", interval: float = 60.0,
           ttl: float | None = 3600.0, **kw) -> ThreadState:
    """A conversation that has run `turns` turns, one every `interval` seconds."""
    return ThreadState(host=host, turns=turns, created=NOW - turns * interval,
                       ttl_remaining_s=ttl, **kw)


def decide(cfg: Config, state: ThreadState, fleet: MigrateFleet,
           tokens: int = 20_000, **kw):
    return decide_migration(cfg=cfg, thread_state=state, fleet=fleet,
                            prompt_tokens=tokens, now_s=NOW, **kw)


def test_the_arriving_turn_is_priced_with_hand_computed_numbers() -> None:
    """The arithmetic, spelled out — every number below is asserted.

    M3 delivers 43.5 tok/s on one stream, the idle M5 60.2, so one 400-token
    answer is `400·(1/43.5 − 1/60.2) = 2.551 s` faster on the M5. The prompt is
    20 000 tokens and the M5 prefills at 1 000 tok/s: `cost = 20 s`, and the
    threshold is `20 × 1.5 + 0 = 30 s`. Twelve turns repay `12 × 2.551 = 30.61 s`,
    which is over 30 and therefore a move; the band is 0 s because Δtotal has
    been steady for five scans, and Δtotal itself is `60.2 − 43.5 = +16.7 tok/s`.
    """
    d = decide(migrate_cfg(), tstate(turns=12), two_nodes())

    assert d.moves, d.detail
    assert d.host == "M5"
    assert d.priced["cost_s"] == 20.0
    assert d.priced["gain_per_turn_s"] == 2.551
    assert d.priced["turns_left"] == 12.0
    assert d.priced["threshold_s"] == 30.0
    assert d.priced["benefit_s"] == 30.61
    assert d.priced["delta_total"] == 16.7
    assert d.priced["band_s"] == 0.0 and d.priced["band"] == "iqr"


def test_a_short_turn_on_a_long_prompt_is_not_repaid() -> None:
    """The prefill storm: one turn, 40 k tokens, 40 s of prefill.

    The move buys 2.55 s once and costs 40 s — `no_repayment`, and the same
    answer for every single-turn request whatever the fleet says. This is the
    case the multiplication exists for.
    """
    d = decide(migrate_cfg(), tstate(turns=1), two_nodes(), tokens=40_000)

    assert not d.moves
    assert d.reason == "no_repayment"
    assert d.host == "M3"
    assert d.priced["cost_s"] == 40.0
    assert d.priced["turns_left"] == 1.0
    assert d.priced["benefit_s"] == 2.55


def test_the_boundary_between_a_move_and_no_repayment_is_one_turn() -> None:
    """Twelve turns repay 30.61 s > 30 s; eleven repay 28.06 s and do not.

    Same fleet, same prompt, same curves — only `turns` changes. This is the
    number the whole amortisation argument turns on, so it is pinned to a turn.
    """
    fleet = two_nodes()

    moved = decide(migrate_cfg(), tstate(turns=12), fleet)
    refused = decide(migrate_cfg(), tstate(turns=11), fleet)

    assert moved.moves and moved.priced["benefit_s"] == 30.61
    assert not refused.moves
    assert refused.reason == "no_repayment"
    assert refused.priced["benefit_s"] == 28.06
    assert refused.priced["threshold_s"] == 30.0


def test_the_band_is_the_observed_spread_and_a_gain_under_it_is_refused() -> None:
    """Mechanism (a): five Δtotal samples spanning 10…18 tok/s → IQR 4.0 s.

    The threshold becomes `20 × 1.5 + 4.0 = 34 s`. Twelve turns give 30.61 s:
    over the cost (30), under the noise (34) → `gain_below_band`. Fourteen turns
    give 35.71 s and clear both.
    """
    fleet = MigrateFleet(hosts=two_nodes().hosts,
                         delta_history=(10.0, 12.0, 14.0, 16.0, 18.0))

    below = decide(migrate_cfg(), tstate(turns=12), fleet)
    above = decide(migrate_cfg(), tstate(turns=14), fleet)

    assert below.priced["band_s"] == 4.0 and below.priced["band"] == "iqr"
    assert below.priced["threshold_s"] == 34.0
    assert not below.moves
    assert below.reason == "gain_below_band", "clears the cost, not the noise"
    assert above.moves and above.priced["benefit_s"] == 35.71


def test_two_samples_are_not_a_band_and_the_floor_stands_in() -> None:
    """The band cannot speak early: `band="unavailable"`, `min_gain_seconds` 2.0.

    Two scans give no spread worth trusting, so the decision says so in `priced`
    rather than inventing one, and the constant floor makes the threshold
    `20 × 1.5 + 2.0 = 32 s`. Twelve turns (30.61 s) then fall short — a refusal
    that would not have happened with a measured band of 0.
    """
    fleet = MigrateFleet(hosts=two_nodes().hosts, delta_history=(10.0, 18.0))

    d = decide(migrate_cfg(), tstate(turns=12), fleet)

    assert d.priced["band"] == "unavailable"
    assert d.priced["band_s"] == 2.0
    assert d.priced["threshold_s"] == 32.0
    assert not d.moves and d.reason == "gain_below_band"


def test_a_move_back_needs_twice_the_gain_and_the_factor_is_what_stops_it() -> None:
    """Mechanism (b): A→B, then B→A one minute later.

    The thread sits on a five-stream M5 (18.3 tok/s) having just come from the
    M3 (43.5 alone): three turns buy `3 × 12.663 = 37.99 s` against a cost of
    20 s × 1.5 = 30 s, so the plain calculus says move back. With
    `return_factor` 2.0 the bar is 60 s and it is refused (`cooldown`); with
    1.0 the same attempt moves — which is what makes the factor, not the
    arithmetic, the thing that stopped it.
    """
    fleet = MigrateFleet(hosts={"M5": mhost("M5", curve=M5_CURVE, threads=5),
                                "M3": mhost("M3", curve=M3_CURVE, threads=0)},
                         delta_history=STEADY)
    state = tstate(turns=3, host="M5", moved_from="M3", moved_at=NOW - 60)

    guarded = decide(migrate_cfg(), state, fleet)
    plain = decide(migrate_cfg(return_factor=1.0), state, fleet)

    assert guarded.priced["delta_total"] == 40.0
    assert guarded.priced["benefit_s"] == 37.99
    assert not guarded.moves and guarded.reason == "cooldown"
    assert guarded.priced["threshold_s"] == 60.0
    assert plain.moves, "the counter-test: the same attempt, no factor"
    assert plain.priced["threshold_s"] == 30.0
    assert plain.priced["return_factor"] == 1.0


def test_a_thread_that_spent_its_moves_is_pinned_until_the_window_passes() -> None:
    """Mechanism (c): two moves inside the hour pin the conversation.

    The same inputs that move an unpinned thread (`test_the_arriving_turn_…`)
    are refused with `pinned` while the count stands, and the pin the caller has
    to write back is named: the last move plus the window. Once the window has
    passed the count resets and the thread moves again — and the move that
    spends the last of the budget carries its own `pin_until`.
    """
    fleet = two_nodes()
    spent = tstate(turns=12, move_count=2, moved_at=NOW - 100)

    pinned = decide(migrate_cfg(), spent, fleet)
    after = decide(migrate_cfg(), tstate(turns=12, move_count=2, moved_at=NOW - 3700), fleet)
    # One move 700 s ago: outside the 600 s cooldown, inside the 3 600 s window.
    last = decide(migrate_cfg(), tstate(turns=12, move_count=1, moved_at=NOW - 700), fleet)
    explicit = decide(migrate_cfg(),
                      tstate(turns=12, pinned_until=NOW + 500), fleet)

    assert not pinned.moves and pinned.reason == "pinned"
    assert pinned.priced["pinned_until"] == NOW - 100 + 3600.0
    assert not explicit.moves and explicit.reason == "pinned"
    assert after.moves, "the window has passed: the count resets"
    assert last.moves and last.priced["pin_until"] == NOW + 3600.0


def test_disabled_never_moves() -> None:
    d = decide(migrate_cfg(enabled=False), tstate(turns=12), two_nodes())

    assert not d.moves
    assert d.reason == "disabled"
    assert d.host == "M3"


def test_every_other_reason_names_the_obstacle() -> None:
    """The rest of the vocabulary, each on the input that produces it."""
    # The slot expires before the prefill is done: 20 s of cost, 10 s of TTL.
    ttl = decide(migrate_cfg(), tstate(turns=12, ttl=10.0), two_nodes())
    # A destination without a curve cannot be priced.
    no_curve = decide(migrate_cfg(), tstate(turns=12),
                      two_nodes(curve={}))
    # Equal curves: the fleet gains nothing, whatever one thread would.
    flat = decide(migrate_cfg(), tstate(turns=12),
                  MigrateFleet(hosts={"M3": mhost("M3", curve=M3_CURVE, threads=1),
                                      "M5": mhost("M5", curve={1: 43.5})},
                               delta_history=STEADY))
    # The fleet's hourly budget, passed in from `placement.rebind`.
    budget = decide(migrate_cfg(), tstate(turns=12), two_nodes(),
                    moves_last_hour=4, max_moves_per_hour=4)
    # A batch TTL is too short to amortise a prefill.
    batch = decide(migrate_cfg(), tstate(turns=12, kind="batch"), two_nodes())
    # No other host at all.
    alone = decide(migrate_cfg(), tstate(turns=12),
                   MigrateFleet(hosts={"M3": mhost("M3", curve=M3_CURVE, threads=1)}))

    assert ttl.reason == "cost_exceeds_ttl"
    assert no_curve.reason == "no_curve"
    assert flat.reason == "delta_non_positive"
    assert budget.reason == "budget"
    assert batch.reason == "batch_no_rebind"
    assert alone.reason == "no_target"
    for d in (ttl, no_curve, flat, budget, batch, alone):
        assert not d.moves and d.host == "M3"


def test_the_view_collects_the_fleet_without_touching_the_decision() -> None:
    """`fleet_view` is the only seam: live objects in, plain values out.

    The stream count on each node comes from the registry, the curve from the
    host for **this** model, and the decision over the view answers exactly as
    it does over a hand-built one.
    """
    now = time.time()
    m3 = host("M3", curve=M3_CURVE, tg=43.5, pp=1000.0)
    m5 = host("M5", curve=M5_CURVE, tg=18.3)
    thread = Thread(key="t", model=MODEL, host="M3", prefix="p", source="fingerprint",
                    created=now - 720, last_seen=now - 1, turns=12,
                    last_prompt_tokens=20_000)
    reg = registry_with(thread)

    view = fleet_view(_FakeFleet([m3, m5]), migrate_cfg(), reg, MODEL,
                      delta_history=STEADY)
    d = decide_migration(cfg=migrate_cfg(),
                         thread_state=ThreadState(host="M3", turns=12,
                                                  created=now - 720,
                                                  ttl_remaining_s=3600.0),
                         fleet=view, prompt_tokens=20_000, now_s=now)

    # The view counts the arriving request at every host (it answers "what
    # would this node run if the turn landed here"), so an idle M5 is 1 and the
    # destination's `m` is that minus one.
    assert view.hosts["M3"].threads == 1 and view.hosts["M5"].threads == 1
    assert view.hosts["M5"].curve[1.0] == 60.2
    assert view.hosts["M5"].pp_tps == 1000.0
    assert d.moves and d.host == "M5"


# -- two budgets, two counters (issue #193, step 10) ------------------------
#
# `inflight` mixes every class, so a split budget cannot be derived from it: the
# counters have to be kept apart. These two tests pin the split on the host and
# the consequence on both admission paths — a utility burst may spend its own
# budget to the last slot without a conversation seeing a full host.

def utility_host(name: str = "M5", *, max_inflight: int = 4,
                 utility: int | None = 2) -> HostRuntime:
    """A loaded host with a utility budget smaller than its chat cap."""
    cfg = HostConfig(name=name, addresses=[f"http://{name}.test:8000"], weight=1.0,
                     max_inflight=max_inflight, max_inflight_utility=utility,
                     spill_threshold=max_inflight)
    h = HostRuntime(cfg=cfg, client=None)
    h.healthy = True
    h.status = "healthy"
    h.identity_ok = True
    h.models[MODEL] = ModelInfo(id=MODEL, available=True, loaded=True)
    return h


def test_the_two_counters_move_independently():
    """`acquire(is_utility=True)` spends the utility budget and nothing else.

    The chat cap is never charged for an embedding, the utility cap is never
    charged for a chat turn, and `release()` cannot drive either counter below
    zero — a double release after a failed dispatch must not hand out capacity
    that was never taken.
    """
    h = utility_host(max_inflight=4, utility=2)

    assert h.acquire() and h.inflight == 1 and h.inflight_utility == 0
    assert h.acquire(is_utility=True) and h.inflight == 1 and h.inflight_utility == 1

    h.release(is_utility=True)
    assert (h.inflight, h.inflight_utility) == (1, 0)
    h.release(is_utility=True)                       # already zero: stays zero
    assert (h.inflight, h.inflight_utility) == (1, 0)

    h.release()
    assert (h.inflight, h.inflight_utility) == (0, 0)
    h.release()
    assert (h.inflight, h.inflight_utility) == (0, 0)

    # The caps are the class's own: two embeddings fill the utility budget
    # while four chat slots stay free, and the third embedding is refused.
    assert h.acquire(is_utility=True) and h.acquire(is_utility=True)
    assert not h.acquire(is_utility=True)
    assert h.inflight_utility == 2 and h.inflight == 0
    for _ in range(4):
        assert h.acquire()
    assert not h.acquire()


def test_a_utility_burst_does_not_refuse_a_chat_thread():
    """The reason this budget exists: a backfill must not 503 a conversation.

    Two embeddings hold the whole utility budget on the only host; the third is
    refused with the budget named, while `admit()` and `choose()` still hand the
    same host to a chat thread — its counter is untouched.
    """
    h = utility_host(max_inflight=4, utility=2)
    cfg = make_config([h.cfg])
    fleet = _FakeFleet([h])
    reg = ThreadRegistry(AffinityConfig())

    assert h.acquire(is_utility=True) and h.acquire(is_utility=True)

    ok, why = admit(fleet, h, MODEL, is_utility=True)
    assert not ok and why is not None
    assert "at max_inflight" in why, why
    assert "max_inflight_utility (2/2)" in why, why

    # A chat turn is admitted: its own counter is empty.
    assert admit(fleet, h, MODEL) == (True, None)
    decision = choose(fleet, cfg, reg, MODEL, thread_key="conversation",
                      prompt_tokens=100)
    assert decision.host is h, decision.error_message

    # And the utility path through `choose()` refuses the same host, so both
    # admission paths answer from the same predicate.
    burst = choose(fleet, cfg, reg, MODEL, thread_key="ingest", is_utility=True)
    assert burst.host is None
    assert "at max_inflight_utility (2/2)" in (burst.error_message or ""), burst.error_message
