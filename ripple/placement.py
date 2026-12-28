"""Binding and admission (FA-2, FA-5, FA-12, FA-18, FA-19; §6.1).

Two decisions are kept apart on purpose:

* **Binding** — *where to*: which node gets a new thread. Deficit rule,
  consistency hash or least threads. Happens once per thread.
* **Admission** — *whether at all*: may this node take it right now. Slots,
  capacity, residency, health. Re-checked before every dispatch, each gate with
  a veto.

Both use `HostRuntime.in_pool` as the only health predicate: a host that missed
one or two probes (`degraded`) is still usable, and the decision then carries the
reason `degraded_host` so the fallback is never silent. Only `down` excludes.

A veto does not abort the request, it moves on to the next candidate; only when
every candidate vetoes is the request rejected. A thread that is already bound
is never rebound because of a veto — moving it would cost the prefix cache,
which is exactly what this architecture exists to prevent.

One veto is not negotiable: a **locked model** (issue #21) is never evicted, so a
host that would have to drop one is out of the candidate set entirely, and the
request is only refused when no host is left — with the reason `model_locked`,
which names the model and the host it protects.

The one thing that is *not* a veto is fullness (GitHub #55, issue #203). The
guard above answers "does this load fit at all"; between that and "the node is
nearly full" the preferred host used to keep taking cold loads until it sat at
`hard_threshold`. `hosts[].memory_pressure` is the optional share from which a
host stops attracting new bytes: `choose()` then prefers a roomier candidate
**of the same tier**, which keeps the tier order (an unmarked `evict_idle` never
beats a marked `cold_load`) and stays independent of the binding strategy. It
only ever moves a placement between equals — when every host is above its line,
the ordering decides exactly as before.

A third decision lives here since issue #80: `plan_rebind` is the **optimizer's**
verdict about moving an *idle* thread between hosts. It is not taken in the
request path — the thread a request is being admitted for is busy by definition,
so a move there either throws its work away or blocks it. It is asked on a timer
(`placement.optimizer`) and decides on measured numbers: the host with the highest
relative load gives, the host with the highest `Δtotal` takes, and a curve with no
point at all is the only thing that cannot be priced (issue #218).

A fourth decision lives here since issue #95: `decide_migration` is asked at the
**arrival** of a turn, before the prompt is prefilled anywhere. The sweep only
ever sees idle threads; the arriving turn is the one moment a move can still be
paid for, so the same two numbers are weighed against the turns that will follow
(`turns_left × gain_per_turn > cost × safety_factor + band`). It is a pure
function — no clock, no I/O, no logging — and the three hysteresis mechanisms
that keep it from thrashing (an observed band, a return factor, a per-thread
pin) are all inside it, each with the reason it exists written where it lives.
"""

from __future__ import annotations

import hashlib
import math
import time
from dataclasses import dataclass, field
from typing import Callable

from .backends import ModelInfo
from .config import Config
from .hosts import Fleet, HostRuntime
from .registry import Thread, ThreadRegistry

# Admission tiers (FA-18)
TIER_RESIDENT = 1
TIER_COLD_LOAD = 2
TIER_EVICT_IDLE = 3
TIER_CONFLICT = 4
TIER_NO_SLOT = 5
TIER_FULL = 6

#: Prefill headroom oMLX needs per prompt token, measured 2026-12-10 on
#: alpha (issue #327): the guard asked for 13.97 GB of reserve for a
#: 213,270-token prompt and evicted the RIPPLE-locked DeepSeek for it.
#: 13.97 GiB / 213,270 = 70,335 B/token (the issue's "65.6 KB/token" reads the
#: same quotient as decimal GB).
#:
#: oMLX's own predictor is not a per-prompt rate: `Scheduler.
#: _predicted_chunk_transient()` prices `per_token × requested`, where
#: `per_token` is the model's static profile or its measured EWMA and
#: `requested` is the next prefill chunk (at most `prefill_step_size`), and
#: neither number is published by `/health`, `/v1/models/status` or
#: `/admin/api/global-settings`. A per-prompt linear reserve is therefore the
#: observable equivalent: it reproduces the measured incident and it is the
#: only form the node's numbers support. See `docs/manual-en.md` §6.2.
PREFILL_BYTES_PER_TOKEN = 70_335

#: oMLX prints its memory numbers in GiB (`/ 1024**3`), and the 2026-12-10
#: incident is quoted in that unit; the new sentences print the same way so an
#: operator can compare them with the node's own log line.
_GIB = 1024 ** 3

TIER_REASON = {
    TIER_RESIDENT: "resident",
    TIER_COLD_LOAD: "cold_load",
    TIER_EVICT_IDLE: "evict_idle",
    TIER_CONFLICT: "conflict",
    TIER_NO_SLOT: "no_slot",
    TIER_FULL: "max_inflight",
}


@dataclass
class Candidate:
    host: HostRuntime
    tier: int
    evicts: list[str] = field(default_factory=list)
    note: str | None = None
    # Models this placement would evict that the operator locked (issue #21).
    # Non-empty means the host is *out*, not that it is a last resort: a locked
    # model is never evicted, so the tier is `conflict` whatever else is true.
    locked: list[str] = field(default_factory=list)
    # A finished conversation on this host that may give up its slot for the
    # request in hand. Never a thread with a request in flight.
    evict_thread: Thread | None = None
    # Measured-plus-new bytes over the ceiling, when the host declares
    # `memory_pressure` and this request would cross it (issue #203). A *ratio*,
    # not a verdict: the candidate stays in the tier it earned and `choose()`
    # only prefers a roomier host of the same tier. None = no opinion.
    pressure: float | None = None
    # The prompt's prefill reserve does not fit under this host's admission
    # target (issue #327). Like `locked`, true means the host is *out*: oMLX's
    # prefill guard would evict a resident model to find the transient room.
    # `headroom_bytes` is `target − Σ resident_size(loaded engines)` and
    # `reserve_bytes` is what the prompt needs (`prefill_reserve`).
    prefill: bool = False
    headroom_bytes: int | None = None
    reserve_bytes: int | None = None

    @property
    def reason(self) -> str:
        return TIER_REASON.get(self.tier, "unknown")


@dataclass
class Decision:
    host: HostRuntime | None
    reason: str
    candidates: list[Candidate] = field(default_factory=list)
    error_status: int | None = None
    error_message: str | None = None
    note: str | None = None
    evict_thread: Thread | None = None
    # The prefill bias actually applied in this decision, per host, in slots
    # (only hosts that were penalised appear). None = no bias was in play.
    bias: dict[str, float] | None = None


# --------------------------------------------------------------------------
# The routing ladder (issue #243)
# --------------------------------------------------------------------------
def routing_level(*, resident: int, eligible: int, locked: bool,
                  loadable_anywhere: bool | None) -> str | None:
    """The seven levels of `docs/routing-state.md`, derived and never stored.

    `resident` is the number of nodes that hold the weights **now**, `eligible`
    the number that could carry the model at all (enabled, in the pool, a
    readable model list, and the dispatch predicate true), and `locked` the
    model's lock state. `loadable_anywhere` is the fleet's answer to "could one
    of those eligible nodes load it **now**, without evicting anything":
    `True` / `False` when they answered, `None` when nobody was asked (guard
    off, no ceiling, no resident size) — and `None` is *not* `False`, the
    rule the whole ladder follows. Three measured numbers and one operator
    decision; the level follows from them and is recomputed on every read, so a
    stored badge cannot drift away from the numbers it was made of.

    ===========  ==================  =======================================================
    level        condition           what an operator may conclude
    ===========  ==================  =======================================================
    `resilient`  n ≥ 2, locked       two nodes serve it and RIPPLE will not unload either
                                     copy — it survives the loss of a node without a load
    `redundant`  n ≥ 2               either node can serve it, but a memory-hungry
                                     neighbour may take one copy
    `pinned`     n = 1, locked       one copy, protected by RIPPLE; that node is a single
                                     point of failure
    `single`     n = 1               one copy and nothing protects it
    `cold`       n = 0, m ≥ 1,       nothing resident, and a node *could* load it: the
                 loadable ≠ False    first request pays that load
    `blocked`    n = 0, m ≥ 1,       nothing resident, and no eligible node can load it now
                 loadable = False    — the request cannot be served at all until the fleet
                                     makes room (unlock, evict, another node)
    `None`       m = 0               no row for this node: it is not offered there
    ===========  ==================  =======================================================

    `blocked` is a measurement and not a preference — measured 2026-12-12 on the
    real fleet (a throwaway instance on :8011 against the live hosts):

        GLM-5.2-oQ4              n=0  m=1  loadable=False (alpha)
        Qwen3.5-122B-A10B-4bit   n=0  m=2  loadable=False (beta, alpha)

    Both rows used to read `cold` — "the first request pays a load" — and that
    load was the one thing that could not happen on any eligible node. The same
    sentence had already been caught on 2026-12-09 (a locked model holding the
    memory the load needed, `docs/routing-state.md`); #243 step 1b made it a
    level instead of leaving it as a comment. So `cold` is narrowed to what it
    always meant: nothing resident *and* somebody could load it.

    `locked` means **only** "RIPPLE does not unload this copy". Since the
    2026-12-10 measurement that is the whole promise: oMLX' prefill guard took a
    copy RIPPLE had locked (14 GB of reserve for a 213 270-token request, #247)
    and an operator load through oMLX' own admin API took three more (#249). The
    robustness against that pressure is `usable` (#248), an indicator orthogonal
    to this ladder — a `pinned` copy can be usable, a `redundant` one unusable on
    one node and usable on the other. `resilient` and `pinned` therefore say
    "RIPPLE-side protection", never "nothing can take it away".

    `resident > eligible` cannot happen where the caller counts as this contract
    says (every resident host is an eligible host); the arithmetic does not
    depend on it, so a caller that gets it wrong still gets a label rather than
    an exception.
    """
    if eligible <= 0:
        return None
    if resident >= 2:
        return "resilient" if locked else "redundant"
    if resident == 1:
        return "pinned" if locked else "single"
    # Nothing resident. `blocked` only when the fleet said so — a `None` is
    # "nobody asked", and unknown is never a no.
    if loadable_anywhere is False:
        return "blocked"
    return "cold"


# --------------------------------------------------------------------------
# Prefill headroom (issue #327)
# --------------------------------------------------------------------------
def prefill_reserve(prompt_tokens: int) -> int:
    """Bytes of prefill transient this prompt needs — the observable equivalent.

    Measured 2026-12-10: 13.97 GiB of reserve for 213,270 tokens (the log line
    `needs prefill headroom before throttling`). oMLX's own predictor prices one
    chunk, not the prompt (`PREFILL_BYTES_PER_TOKEN` says why this is the form
    the node's numbers support); 0 tokens is "size unknown" and reserves
    nothing.
    """
    if prompt_tokens <= 0:
        return 0
    return int(prompt_tokens) * PREFILL_BYTES_PER_TOKEN


def _engine_groups(host: HostRuntime,
                   loaded: list[ModelInfo]) -> dict[str, list[ModelInfo]]:
    """Loaded rows grouped by engine: one engine, counted once (GitHub #48).

    oMLX lists every warm profile row (`X:agent`, `X:think-1m`, …) as its own
    loaded model carrying the base engine's *full* estimated size and naming
    the engine it belongs to in `source_model_id` (issue #195). Summing rows
    forecast one whale five times: 565 GiB against a 242 GiB ceiling while the
    node honestly reported 81.8 GiB used, so a 0.665 GiB embedding request
    "would evict the pinned engine", every host answered `conflict`, and
    nothing could cold-load anywhere until the node was reloaded by hand. The
    forecast owes the reader the arithmetic the measured sum learned in #195.
    """
    groups: dict[str, list[ModelInfo]] = {}
    for m in loaded:
        groups.setdefault(m.source_model_id or m.id, []).append(m)
    return groups


def _engine_size(host: HostRuntime, rows: list[ModelInfo]) -> int:
    """The bytes one engine group holds: the base row's resident size.

    The base row is the one that points at no other engine; a profile row
    carries the engine's own size, so either one answers the question.
    """
    base = next((r for r in rows if not r.source_model_id), rows[0])
    return host.resident_size(base.id).bytes or 0


def resident_engine_bytes(host: HostRuntime) -> int | None:
    """Σ `resident_size()` over the loaded engines, or None without a forecast.

    The sum `headroom = target − Σ resident_size` needs, with the same engine
    grouping `residency_tier()` and `HostRuntime._forecast()` use. None when
    the node does not report the inputs (`guard_enabled`, a ceiling, the
    `residency` capability) — unknown is not zero.
    """
    if not host.has("residency") or not host.guard_enabled or not host.ceiling_bytes:
        return None
    loaded = [m for m in host.models.values() if m.loaded]
    groups = _engine_groups(host, loaded)
    return sum(_engine_size(host, rows) for rows in groups.values())


def prefill_headroom(host: HostRuntime) -> int | None:
    """`target − Σ resident_size(loaded engines)` in bytes, or None.

    `target` is `hard_threshold × ceiling_bytes` — the admission line this
    module already prices against (FA-18). oMLX's own prefill peak target is
    `min(scheduler_ceiling × tier headroom, abort cap)` (`Scheduler.
    _prefill_peak_target`), i.e. `0.97 × (ceiling − hot-cache reservation)` on
    the `aggressive` tier; neither the tier's factor nor the hot-cache
    reservation is published by any endpoint. On alpha the two lines sit
    0.5 GB apart in 460 (0.95 × today's 519.24 GB ceiling = 459.36 against the
    459.84 the log printed). The admission target is therefore the observable
    equivalent, and it is the same line `residency_tier()` and `_forecast()`
    use — one arithmetic, not a second one. The prompt's side is
    `prefill_reserve()`.
    """
    resident = resident_engine_bytes(host)
    if resident is None or not host.cfg.hard_threshold:
        return None
    return int(host.cfg.hard_threshold * host.ceiling_bytes) - resident


def prefill_veto(host: HostRuntime, prompt_tokens: int) -> str | None:
    """The sentence when this prompt's prefill has no room on `host`, else None.

    Unknown is never a veto: a host that does not report the inputs (guard
    off, no ceiling, no residency) answers None and the request proceeds.
    """
    if prompt_tokens <= 0:
        return None
    headroom = prefill_headroom(host)
    if headroom is None:
        return None
    reserve = prefill_reserve(prompt_tokens)
    if headroom >= reserve:
        return None
    return (f"prefill of {prompt_tokens} tokens needs {reserve / _GIB:.1f} GB, "
            f"{host.cfg.name} has {headroom / _GIB:.1f} GB headroom")


# --------------------------------------------------------------------------
# Residency and eviction forecast (FA-12, FA-18)
# --------------------------------------------------------------------------
def residency_tier(host: HostRuntime, model: str, cfg: Config,
                   registry: ThreadRegistry,
                   prompt_tokens: int = 0) -> Candidate:
    """Forecast what oMLX would do, using its own arithmetic — not the measured
    usage: `resident_size()` is what oMLX itself plans to hold resident (#319).

    A resident model is tier `resident` only while the host's FA-12 preference
    is on. With `hosts[].prefer_resident: false` the host keeps taking part, but
    as an ordinary cold-load candidate: being warm is then not a reason to send
    the request there, and the deficit decides. The model is already loaded, so
    no bytes have to be found for it and no eviction is forecast — the guard
    below stays exactly as it is for every other host.

    Since issue #203 a cold-load candidate may also carry `pressure`: the
    measured-plus-new share of the ceiling, when the host declares
    `memory_pressure` and this request would cross it. It is an opinion for
    `choose()` to weigh within the tier, never a tier and never a refusal.

    Since issue #327 the forecast also prices the **prefill**. oMLX's prefill
    guard evicts a resident model when `current + predicted > target`, and it
    never reads RIPPLE's lock; the 2026-12-10 incident took the locked DeepSeek
    for 13.97 GB of reserve. `prompt_tokens` sizes that reserve
    (`prefill_reserve`), and a host where `forecast + reserve > target` is
    `conflict` with `prefill=True` — out, exactly as a host that would evict a
    locked model is out. `prompt_tokens = 0` (the default) is "size unknown"
    and changes nothing: every caller that predates #327 reads what it read
    before.
    """
    info = host.models.get(model)
    resident = info is not None and info.loaded
    loaded = [m for m in host.models.values() if m.loaded]
    groups = _engine_groups(host, loaded)

    def engine_size(rows: list[ModelInfo]) -> int:
        return _engine_size(host, rows)

    def prefill_short(cand: Candidate, forecast_bytes: int,
                      target: float) -> Candidate:
        """`cand` as the prefill veto, when this prompt's reserve does not fit.

        `headroom` is `target − forecast`: the `target − Σ resident_size` the
        issue names, with the new model's own bytes included when it is not
        loaded yet. Only a host that would have taken the request without an
        eviction is vetoed here — a cold load that already has to unload an
        idle model is oMLX's own decision, priced by the tiers below, and its
        eviction was the operator's bargain.
        """
        reserve = prefill_reserve(prompt_tokens)
        if reserve <= 0 or not target:
            return cand
        if forecast_bytes + reserve <= target:
            return cand
        headroom = int(target - forecast_bytes)
        return Candidate(
            host=host, tier=TIER_CONFLICT, evicts=cand.evicts, prefill=True,
            headroom_bytes=headroom, reserve_bytes=reserve,
            note=(f"prefill {prompt_tokens} tokens needs {reserve / _GIB:.1f} GB, "
                  f"headroom {headroom / _GIB:.1f} GB "
                  f"(target {target / _GIB:.1f} GB, "
                  f"loaded {forecast_bytes / _GIB:.1f} GB)"))

    if resident and host.cfg.prefer_resident:
        forecast = sum(engine_size(rows) for rows in groups.values())
        target = host.cfg.hard_threshold * (host.ceiling_bytes or 0)
        return prefill_short(Candidate(host=host, tier=TIER_RESIDENT),
                             forecast, target)
    if resident:
        forecast = sum(engine_size(rows) for rows in groups.values())
        target = host.cfg.hard_threshold * (host.ceiling_bytes or 0)
        return prefill_short(
            Candidate(host=host, tier=TIER_COLD_LOAD,
                      note="resident_not_preferred"), forecast, target)

    # Without residency/capacity signals there is no forecast — say so by
    # staying on the availability tier instead of pretending.
    if not host.has("residency") or not host.guard_enabled:
        return Candidate(host=host, tier=TIER_COLD_LOAD,
                         note="no_eviction_forecast")
    size = host.resident_size(model)
    if size.bytes is None:
        return Candidate(host=host, tier=TIER_COLD_LOAD, note="size_unknown")
    if not host.ceiling_bytes:
        return Candidate(host=host, tier=TIER_COLD_LOAD, note="no_ceiling")

    target = host.cfg.hard_threshold * host.ceiling_bytes

    forecast = sum(engine_size(rows) for rows in groups.values())
    # A profile of an engine that is already warm borrows its memory: those
    # bytes are resident, and the request adds none of its own.
    adds_bytes = (info.source_model_id or info.id) not in groups
    if adds_bytes:
        forecast += size.bytes

    # Memory pressure (issue #203) — a preference about *new* bytes, never a
    # veto. The basis is `used_bytes`, oMLX's own `current_model_memory`: still
    # an estimate, and it holds no wired pages, no compressor and no desktop
    # apps, so this is not OOM protection — it only asks whether a node that is
    # already this full should attract one more load. (`used_bytes_measured` is
    # the other base and must not be mixed in: docs/dashboard-design.md §5.)
    #
    # Measured *plus* the new bytes: at 73.6 % a measured-only check still lets
    # the stack grow one small load at a time, which is the reported bug. A
    # profile of a warm engine adds no bytes at all and therefore gets no
    # opinion — the very condition the forecast uses, so the #195 double count
    # cannot come back in through this door.
    pressure: float | None = None
    if (adds_bytes and host.cfg.memory_pressure is not None
            and host.used_bytes is not None):
        ratio = (host.used_bytes + size.bytes) / host.ceiling_bytes
        if ratio >= host.cfg.memory_pressure:
            pressure = ratio

    def mark(cand: Candidate) -> Candidate:
        """Carry the pressure opinion on the candidate, with its sentence.

        The candidate keeps the tier it earned: the mark is read by `choose()`
        inside that tier and nowhere else, so it can never turn into the veto
        this issue forbids.
        """
        if pressure is not None:
            cand.pressure = pressure
            sentence = f"pressure {pressure:.2f} >= {host.cfg.memory_pressure:.2f}"
            cand.note = f"{cand.note}; {sentence}" if cand.note else sentence
        return cand

    if forecast <= target:
        cand = prefill_short(Candidate(host=host, tier=TIER_COLD_LOAD),
                             forecast, target)
        return cand if cand.prefill else mark(cand)

    # Which engines would oMLX evict? LRU by the engine's last touch: an engine
    # unloads as a unit, so its warm profiles go with it and a group is only as
    # idle as its most recently used member.
    ordered = sorted(groups.values(),
                     key=lambda rows: max(r.last_access or 0.0 for r in rows))
    evicts: list[str] = []
    remaining = forecast
    for rows in ordered:
        if remaining <= target:
            break
        evicts.extend(r.id for r in rows)
        remaining -= engine_size(rows)
    evicted = [m for rows in ordered for m in rows if m.id in evicts]

    # The lock (issue #21) comes before every other veto: a locked model is not
    # a preference that another candidate can outbid, it is a promise that
    # RIPPLE will not take that memory away. The host is therefore unusable for
    # *this* model, and `choose()` only reports it if no host is left.
    locked = [m.id for m in evicted
              if host.policy is not None and host.policy.locked(m.id)]
    if locked:
        return Candidate(host=host, tier=TIER_CONFLICT, evicts=evicts,
                         locked=locked,
                         note=f"would evict locked {', '.join(locked)}")

    for m in evicted:
        # Two kinds of work make a model busy, and only one of them holds a slot
        # (issue #193): a one-shot request — and, from the utility class on,
        # every embedding and rerank — reserves nothing in the registry but is
        # still generating on the node. The phase bookkeeping knows it per
        # (host, model), set after `acquire()` and cleared at release, so it
        # cannot outlive the request. Reading `slots()` alone forecast such a
        # model as `evict_idle` and would have unloaded it mid-request;
        # `model_inflight` is the number `/healthz` reports, so the forecast and
        # the page answer the same question.
        busy = (registry.slots(host.cfg.name, m.id) > 0
                or host.model_inflight(m.id) > 0)
        if m.pinned or busy:
            return Candidate(host=host, tier=TIER_CONFLICT, evicts=evicts,
                             note=f"would evict {'pinned' if m.pinned else 'active'} {m.id}")
    return mark(Candidate(host=host, tier=TIER_EVICT_IDLE, evicts=evicts))


# --------------------------------------------------------------------------
# Binding
# --------------------------------------------------------------------------
def _deficit(cand: Candidate, cfg: Config, registry: ThreadRegistry,
             model: str, fleet: Fleet, currency: str = "slots") -> float:
    """How far below its target share a host is, in slots — with running work
    counted for as long as it runs (issue #14).

    `currency` is the **load key** the share is measured in:
    `slots` is the hand-written weight, `pp` the prefill key and `tg` the decode
    key (`Config.target_share`). The caller picks it by request class —
    `choose()` passes `pp` for utility work and `tg` for chat — because the two
    keys are different ratios on the same machines: measured 13.12.2026,
    embedding prefill runs 3.92 : 1 and chat decode 1.32 : 1. A single weight
    can only be right for one of them. `slots` stays the default so a caller
    that predates the keys reads exactly what it read before.

    The share is read **for `model`**, not for the node: the rates are measured
    per (node, model) and a share derived from another model's number would be
    the mixing this change exists to remove. A model without a rate of its own
    falls back to its node's, and a node without one to its weight — both
    inside `target_share`, on every call, so a rate that an estimator replaced a
    second ago is the one this decision uses.

    Two corrections to the plain thread count:

    * **Running work is load.** `inflight` and not only the slot/ephemeral
      count: an ephemeral request leaves the 60 s window while it is still
      generating, and a 225 s generation on the weak node then looked like an
      idle host — so the *next* request went there too, and the weak node
      collected conversations it could not serve in time. `max` and not `+`:
      a bound thread with a request in flight is already 1.0 in
      `weighted_slots`, and the same work must not be counted twice. `inflight`
      is per host, not per model: a host that is busy with another model is
      busy for this one too — the GPU is the shared resource.
    * **Utility work is load on the same GPU** (issue #282). An embedding or a
      rerank increments `inflight_utility`, never `inflight` (`hosts.py`
      `acquire`), and a utility request is deliberately not ephemeral — so the
      two counters are disjoint and their **sum** is the node's real
      concurrency. Reading `inflight` alone made every embedding look like an
      idle node: the scores of two resident hosts came out equal and the
      tie-break `-c.host.cfg.weight` pinned a whole ingest to the heavier one
      until its `utility_budget` was spent (measured: 573 of 573 requests on
      alpha, 0 on beta). The class is not asked here on purpose — the
      deficit prices a *node*, and a node at work is at work for either class.
      This does mean a chat turn is placed away from a node that is embedding
      and vice versa; that is the intent, not a side effect.
    * **One decision places one thread.** A host that is many threads behind
      may claim at most one thread's worth of deficit
      (`on_node + 1.0`): one placement closes one thread, and a host that is
      far behind must not outbid a faster idle one by more than that. With the
      two hosts of this fleet the cap never changes the outcome — the algebra
      shows a host can only exceed one slot of deficit when the other host's
      score is already negative — but the share term must not be able to grow
      without bound as threads accumulate on the other node.
    """
    host = cand.host
    decay = cfg.placement.thread_decay_seconds
    active = 0.0
    on_node = 0.0
    for h in fleet.hosts:
        # Idle threads fade out (weighted_slots): a conversation that has been
        # silent for minutes must not keep pulling new threads onto the other
        # host. Ephemeral short requests count fully inside their 60 s window.
        slots = (registry.weighted_slots(h.cfg.name, model, decay)
                 + registry.ephemeral_count(h.cfg.name, model))
        # Chat and utility requests are counted in separate counters and both
        # hold the node (issue #282); a bound thread is already in `slots`, so
        # `max` keeps one request from being charged twice.
        slots = max(slots, float(h.inflight) + float(h.inflight_utility))
        active += slots
        if h.cfg.name == host.cfg.name:
            on_node = slots
    share = cfg.target_share(host.cfg, currency, model)
    claim = min(share * (active + 1), on_node + 1.0)
    return claim - on_node


def _ring_position(key: str) -> int:
    return int(hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()[:8], 16)


def _policy_decision(model: str, blocked: list[HostRuntime]) -> Decision:
    """503 for a model the operator switched off on every host that offers it.

    Not a 404: the model exists and `/v1/models` may still list it (a `disabled`
    model is deliberately still offered). Not `no_healthy_host` either — every
    host here is healthy; the operator said no. The message has to be one a
    human can act on, so it names the hosts, their states and the endpoint that
    undoes it.

    Only `disabled` and `hidden` reach this: an `unlisted` pair is "not
    permitted here", which the old allow-list answered with a 404 and which must
    keep answering that way (issue #257).
    """
    detail = ", ".join(
        f"{h.cfg.name}={h.model_policy_state(model)}" for h in blocked)
    hidden_everywhere = all(h.model_hidden(model) for h in blocked)
    reason = "model_hidden" if hidden_everywhere else "model_disabled"
    return Decision(
        host=None, reason=reason, error_status=503,
        error_message=(f"model {model!r} is switched off by the operator on every host "
                       f"that offers it ({detail}); re-enable it with "
                       f"DELETE /admin/nodes/<node>/models/{model}"))


def _locked_decision(model: str, cands: list[Candidate]) -> Decision:
    """503 for a request whose only hosts would have to evict a locked model.

    Not `conflict`: the operator did not ask for this request to fail, they asked
    for one model to stay resident, and the message has to say which model on
    which host is holding the memory — plus the endpoint that releases it. This
    is the only path that can produce `model_locked`, and it is only reached
    after every other host was tried (`choose()` drops a locked host before it
    ranks the rest).
    """
    detail = "; ".join(
        f"{', '.join(c.locked)} on {c.host.cfg.name}" for c in cands if c.locked)
    locked_names = sorted({name for c in cands for name in c.locked})
    undo = ", ".join(f"DELETE /admin/models/{name}/lock" for name in locked_names)
    return Decision(
        host=None, reason="model_locked", candidates=cands, error_status=503,
        error_message=(f"model {model!r} needs memory that is held by a locked model "
                       f"({detail}); no other host can take it without evicting one. "
                       f"Unlock it with {undo}"))


def _prefill_decision(model: str, cands: list[Candidate],
                      prompt_tokens: int) -> Decision:
    """503 for a prompt whose prefill no host has room for (issue #327).

    oMLX's prefill guard evicts a resident model when `current + predicted >
    target`, and it never reads RIPPLE's lock — measured 2026-12-10: 13.97 GB
    of reserve for 213,270 tokens took the locked DeepSeek. A host where
    `target − Σ resident_size` is below `prefill_reserve(prompt_tokens)` is
    therefore out, exactly as a host that would evict a locked model is out,
    and this is the refusal when every candidate was out for that reason.

    The message carries the numbers the operator can act on — the prompt size,
    the reserve, each host's headroom and its loaded/target split — because
    the fix is either a shorter prompt or memory on a node, and neither is
    guessable from the token alone.
    """
    detail = "; ".join(
        f"{c.host.cfg.name} has {(c.headroom_bytes or 0) / _GIB:.1f} GB headroom"
        + (f" ({c.note})" if c.note else "")
        for c in cands)
    reserve = prefill_reserve(prompt_tokens)
    return Decision(
        host=None, reason="prefill_headroom", candidates=cands, error_status=503,
        error_message=(f"model {model!r} with a {prompt_tokens}-token prompt needs "
                       f"{reserve / _GIB:.1f} GB of prefill headroom that no host "
                       f"has ({detail}); oMLX would evict a resident model for it. "
                       f"Send a shorter prompt or free memory on a node."))


def prefill_refusal(fleet: Fleet, cfg: Config, registry: ThreadRegistry,
                    model: str, host: HostRuntime,
                    prompt_tokens: int) -> Decision:
    """The `prefill_headroom` refusal for a bound thread (issue #327).

    The bound host is the one that was vetoed; `residency_tier()` with the
    prompt gives the candidate the message needs (`headroom_bytes`,
    `reserve_bytes`, the loaded/target split). If the forecast does not
    reproduce the veto — the host is not the one `admit()` asked about, or the
    model is not in its list — the numbers are built from `prefill_headroom()`
    directly, so the refusal still names them.
    """
    cand = residency_tier(host, model, cfg, registry, prompt_tokens=prompt_tokens)
    if not cand.prefill:
        cand = Candidate(host=host, tier=TIER_CONFLICT, prefill=True,
                         headroom_bytes=prefill_headroom(host),
                         reserve_bytes=prefill_reserve(prompt_tokens))
    return _prefill_decision(model, [cand], prompt_tokens)


def _prefill_bias(cand: Candidate, considered: list[Candidate], cfg: Config,
                  prompt_tokens: int, model: str | None = None) -> float:
    """What the cold prefill of *this* prompt would cost on `cand`, in slots.

    Decode is 1,3 : 1 between the two Macs and already sits in the weights;
    prefill is 3,6–4,0 : 1 and sits nowhere. So a long context placed on the
    weaker node pays minutes of prefill that the deficit never saw:

        t_h     = prompt_tokens / pp_tps_h
        bias_h  = −min(max_slots, max(0, t_h − t_fastest) / slot_seconds)

    Only the fastest candidate of the set actually under consideration gets 0.0.
    The bias is never positive (no host is ever rewarded for being fast), never
    applies with fewer than two known prefill rates (a single known rate has
    nothing to be relative to), and is 0.0 for a host without a prefill rate —
    unknown is not the same as fast. The rate of a candidate is the same chain
    `proxy._pp_price` prices a rebind with (#341): the model's **size curve**
    at `prompt_tokens`, else the persisted scalar (the model's rate, the node's
    `pp_tps` as fallback). Measured rates: `docs/measurements.md`.
    """
    pb = cfg.placement.prefill_bias
    if not pb.enabled or prompt_tokens < pb.min_prompt_tokens:
        return 0.0
    if pb.slot_seconds <= 0:
        return 0.0

    def rate(c: Candidate) -> float | None:
        if model:
            curve = cfg.load_key_curve(c.host.cfg, model)
            if curve:
                at, _provenance = _pp_rate_at(curve, prompt_tokens)
                if at is not None:
                    return float(at)
        return cfg.load_key_rate(c.host.cfg, "pp", model)

    own = rate(cand)
    rates = [r for c in considered if (r := rate(c))]
    if not own or len(rates) < 2:
        return 0.0
    fastest = min(prompt_tokens / float(r) for r in rates if r)
    extra = prompt_tokens / own - fastest
    if extra <= 0:
        return 0.0
    return -min(pb.max_slots, extra / pb.slot_seconds)


def _consistent_hash_choice(cands: list[Candidate], thread_key: str) -> Candidate:
    ring: list[tuple[int, int]] = []
    for idx, c in enumerate(cands):
        for v in range(160):
            h = hashlib.sha256(f"{c.host.cfg.name}:{v}".encode()).hexdigest()[:8]
            ring.append((int(h, 16), idx))
    if not ring:
        return cands[0]
    ring.sort()
    pos = _ring_position(thread_key)
    for point, idx in ring:
        if point >= pos:
            return cands[idx]
    return cands[ring[0][1]]


def imbalance(cands: list[Candidate], registry: ThreadRegistry, cfg: Config,
              model: str) -> dict:
    """Hysteresis check (FA-2): two thresholds, both must be exceeded.

    In v1 this is a *reported* measure, not a gate: binding only ever places
    **new** threads, and the deficit rule must run for every new thread or the
    distribution would freeze at the start state (5 threads → 3:2 only if every
    new thread is placed by deficit). Re-placement of bound threads — what the
    hysteresis from vllm-router actually protects — does not exist here.
    """
    norm = []
    for c in cands:
        h = c.host
        load = (registry.slots(h.cfg.name, model)
                + registry.ephemeral_count(h.cfg.name, model))
        weight = h.cfg.weight or 1.0
        norm.append(load / weight)
    if len(norm) < 2:
        return {"imbalanced": False, "spread": 0.0, "ratio": 1.0}
    lo, hi = min(norm), max(norm)
    spread = hi - lo
    ratio = (hi / lo) if lo > 0 else float("inf")
    imbalanced = (spread > cfg.placement.balance_abs_threshold
                  and ratio > cfg.placement.balance_rel_threshold)
    return {"imbalanced": imbalanced, "spread": round(spread, 3),
            "ratio": (round(ratio, 3) if ratio != float("inf") else None)}


def _admin_key_hint(hosts: list[HostRuntime]) -> str:
    """The one operator fix behind an unreadable list that answered 401/403.

    Only appended for an auth failure: a timeout or a broken body has a
    different cause, and pointing at the key there would send the operator to
    the wrong place.
    """
    if any((h.models_error or "").startswith(("401", "403")) for h in hosts):
        return "; check replication.admin_key"
    return ""


def _admission_load(host: HostRuntime, is_utility: bool) -> tuple[int, int]:
    """The counter and the cap that decide one request class (issue #193).

    Two budgets, two counters: `inflight` counts chat, `inflight_utility`
    counts embeddings and reranks. One number cannot say which class holds it,
    so a shared counter would either let a bulk ingest fill the chat budget or
    let chat eat the utility one — both are the 503 this split exists to stop.

    The cap is read through `HostRuntime.utility_budget` / `HostRuntime.max_inflight`,
    never through the file: those resolve the three sources of the admission
    limit once (the operator's override, the node's own
    `scheduler.max_concurrent_requests`, RIPPLE's default 8) and never return
    `None`, so a host that declares nothing is still bounded — and a node that
    admits 4 is not admitted to 8 (issue omlx-limits).
    """
    if is_utility:
        return host.inflight_utility, host.utility_budget
    return host.inflight, host.max_inflight


def _at_cap(host: HostRuntime, is_utility: bool) -> bool:
    """Whether this request's own budget is spent on the host."""
    used, cap = _admission_load(host, is_utility)
    return used >= cap


def choose(fleet: Fleet, cfg: Config, registry: ThreadRegistry, model: str, *,
           thread_key: str = "", exclude: frozenset[str] = frozenset(),
           kind: str | None = None, holds_slot: bool = True,
           prompt_tokens: int = 0, is_utility: bool = False) -> Decision:
    """Pick a host for a new thread (binding) or a request (admission).

    `kind` is the traffic class of the calling key and only changes *whom* an
    eviction takes: an interactive request (a person waiting) drops a finished
    batch thread before it drops another conversation. `holds_slot=False` (a
    one-shot request) skips the slot gate entirely — such a request never takes a
    slot, so a full host is not full for it and nothing has to be evicted.

    `prompt_tokens` is the size of *this* request's prompt (estimated by the
    caller). It only feeds the prefill bias of the deficit rule: a long context
    is charged the extra cold prefill it would need on a slower host. 0 — the
    default — means "size unknown" and changes nothing.

    `is_utility` is the request's class (issue #193), decided once by the
    caller: an embedding or a rerank is admitted against its own budget, so a
    bulk ingest never makes the host look full to a conversation. The same flag
    must reach `admit()` — two predicates would answer two different things
    about one host. It also picks the **load key** the deficit is measured in:
    utility work in the prefill key `pp`, chat in the decode key `tg`; see the
    comment at the scores below for why chat is a whole-class choice and what
    that means for long prompts.
    """
    # The policy state is part of the contract, not decoration (§5.1): a host may
    # only serve the models it is permitted for, otherwise the eviction
    # forecast from FA-18 is built on a model it was never meant to hold.
    offered = [h for h in fleet.hosts if h.cfg.enabled and h.model_available(model)]
    if not offered:
        # The operator switched the model off (issue #11). That is neither a
        # health problem nor an unknown model: the model exists, it is on
        # purpose not being served. `hidden` and `disabled` both reach here
        # because `model_available()` is the one predicate for both — the
        # difference is only what `/v1/models` shows and which reason the
        # client gets. An `unlisted` pair is *not* this case: "not permitted
        # here" is what the old allow-list answered with a 404, and it keeps
        # that answer (issue #257).
        switched_off = [h for h in fleet.hosts
                        if h.cfg.enabled and model in h.models
                        and h.model_policy_state(model) in ("disabled", "hidden")]
        if switched_off:
            return _policy_decision(model, switched_off)
        unhealthy = [h for h in fleet.hosts
                     if not h.in_pool or not h.identity_ok]
        if unhealthy:
            detail = ", ".join(f"{h.cfg.name}={h.status}"
                               + ("" if h.identity_ok else "/identity_mismatch")
                               for h in unhealthy)
            return Decision(host=None, reason="no_healthy_host", error_status=503,
                            error_message=f"model {model!r} is not available: {detail}")
        # No host offers it — but that is only a fact about the model where a
        # host actually read its list (issue #53). A node that could not tell us
        # what it carries (a 401 from a missing admin key, a timeout) is not a
        # node that lacks the model, and a 404 would tell the client the model
        # does not exist: a permanent answer to an operator problem, so clients
        # give up instead of retrying after the key is fixed.
        unreadable = [h for h in fleet.hosts
                      if h.cfg.enabled and h.model_permitted(model)
                      and h.model_list_unreadable]
        if unreadable:
            detail = "; ".join(
                f"{h.cfg.name}'s model list is unreadable "
                f"({h.models_error or 'never read'})" for h in unreadable)
            return Decision(host=None, reason="model_list_unavailable",
                            error_status=503,
                            error_message=f"model {model!r} cannot be placed: {detail}"
                                          + _admin_key_hint(unreadable))
        return Decision(host=None, reason="unknown_model", error_status=404,
                        error_message=f"model {model!r} is not offered by any host")

    pool = [h for h in offered if h.in_pool and h.cfg.name not in exclude]
    if not pool:
        if exclude:
            return Decision(host=None, reason="no_candidate", error_status=503,
                            error_message="no further host available for retry")
        return Decision(host=None, reason="no_healthy_host", error_status=503,
                        error_message=f"no healthy host offers {model!r}")

    cands: list[Candidate] = []
    for h in pool:
        cand = residency_tier(h, model, cfg, registry,
                              prompt_tokens=prompt_tokens)
        if cand.tier < TIER_CONFLICT:
            # A one-shot request (`holds_slot=False`) reserves nothing: the slot
            # limit does not apply to it and nothing is dropped for it. Only
            # max_inflight can still say no.
            if holds_slot and registry.slots_on_host(h.cfg.name) >= h.cfg.max_threads:
                # All slots taken — by whom? A slot belongs to the **host**, not
                # to a model: `slots_on_host()` counts every bound thread on the
                # node, whatever model it holds. So the thread that gives up its
                # slot is the oldest one that is not running, of **any** model.
                # Filtering the candidate by the requested model (as this call
                # did until #239) left a fleet full of idle conversations
                # refusing every request for another model for the whole TTL —
                # measured: 20/20 slots on both nodes, `inflight 0`, and a 503
                # for a model whose own slots were free.
                #
                # `max_inflight` stays the limit on work; `max_threads` is the
                # limit on remembered conversations, and a remembered one yields.
                # A thread with a request in flight is never a candidate, so no
                # running request loses its prefix cache.
                #
                # Among the idle ones the class still orders first (FA-18: a
                # person waiting takes a finished batch thread's slot before
                # another conversation's, because nobody waits for a batch
                # thread's cache); pure age decides within a class.
                spare = registry.evictable(
                    h.cfg.name, None,
                    prefer_kind="batch" if kind == "interactive" else None)
                if spare is None:
                    cand = Candidate(host=h, tier=TIER_NO_SLOT,
                                     note=f"{registry.slots_on_host(h.cfg.name)}/{h.cfg.max_threads} slots")
                else:
                    cand = Candidate(host=h, tier=cand.tier, evicts=cand.evicts,
                                     evict_thread=spare,
                                     note=(f"slots full ({registry.slots_on_host(h.cfg.name)}"
                                           f"/{h.cfg.max_threads}), evicts idle {spare.label}"))
            elif _at_cap(h, is_utility):
                # The class's own counter against its own cap (issue #193): a
                # host whose utility budget is spent is still open for chat.
                used, cap = _admission_load(h, is_utility)
                cand = Candidate(host=h, tier=TIER_FULL, note=f"{used}/{cap}")
        cands.append(cand)

    usable = [c for c in cands if c.tier < TIER_CONFLICT]
    # Eviction is the last resort, not the first choice: a host that can take the
    # thread without dropping anything wins, even if that means a cold load on
    # another node (FA-12 keeps its meaning — a warm node with a free slot beats a
    # heavier cold one). Only when *every* candidate would have to drop a thread
    # is one dropped, instead of answering 503.
    free = [c for c in usable if c.evict_thread is None]
    if free:
        usable = free
    if not usable:
        # A locked model is the one refusal that is not a "no host can take it
        # right now": the operator ruled the eviction out. Reported by its own
        # reason, before the generic conflict, so the client and `/stats` can
        # tell "everything is busy" from "a promise is in the way".
        locked_hits = [c for c in cands if c.locked]
        if locked_hits:
            return _locked_decision(model, locked_hits)
        # Issue #327: the prompt's own prefill is the obstacle. Same refusal as
        # the lock — a host that would evict to find the transient is out —
        # but the sentence names the numbers the operator can act on: how much
        # headroom the host has, how much this prompt needs.
        prefill_hits = [c for c in cands if c.prefill]
        if prefill_hits:
            return _prefill_decision(model, prefill_hits, prompt_tokens)
        # Every candidate is merely at its cap — nothing is in the way but the
        # budget itself. Name that budget the way `admit()` does (issue #193),
        # so one condition reads as one sentence whichever path answered it.
        if cands and all(c.tier == TIER_FULL for c in cands):
            budget = "max_inflight_utility" if is_utility else "max_inflight"
            detail = "; ".join(f"{c.host.cfg.name} at {budget} ({c.note})"
                               for c in cands)
            return Decision(host=None, reason="conflict", candidates=cands,
                            error_status=503,
                            error_message=f"no host can take {model!r}: {detail}")
        detail = "; ".join(
            f"{c.host.cfg.name}: {c.reason}"
            + (f" ({c.note})" if c.note else "")
            + (f" would evict {', '.join(c.evicts)}" if c.evicts else "")
            for c in cands)
        status = 503
        return Decision(host=None, reason="conflict", candidates=cands,
                        error_status=status,
                        error_message=f"no host can take {model!r} without evicting a running "
                                      f"thread — {detail}")

    # Memory pressure is a preference, never a veto (issue #203).
    #
    # It is deliberately *not* a new tier between `cold_load` and `evict_idle`:
    # `choose()` keeps only the best tier a few lines below, so a new constant
    # would turn "this host is nearly full" into "this host is out" — the very
    # veto the issue forbids — and it would need `_needs_cold_load` extended or
    # a cold load would run without its probe suspension (the 14.11. incident).
    # Nor is it a `_deficit` offset: the deficit returns 0.1–0.8 slots, so a
    # 10:1 weight would decide every placement, and `consistent_hash`/
    # `least_threads` ignore the deficit entirely.
    #
    # So: narrow *within* the winning tier, before the spill narrowing and
    # before the strategy runs. An unmarked `evict_idle` still loses to a marked
    # `cold_load` (tier semantics stay), and `if roomy` is the "never a veto"
    # clause — when every host of that tier is under pressure, nothing is
    # dropped and the existing ordering decides.
    pressure_skipped: list[Candidate] = []
    all_pressured = bool(usable) and all(c.pressure for c in usable)
    if any(c.pressure for c in usable):
        best_any = min(c.tier for c in usable)
        same = [c for c in usable if c.tier == best_any]
        roomy = [c for c in same if not c.pressure]
        if roomy and len(roomy) < len(same):
            pressure_skipped = [c for c in same if c.pressure]
            usable = [c for c in usable if c.tier != best_any] + roomy

    # FA-5: prefer hosts below the spill threshold; if none is, take the one
    # with the largest relative headroom (inflight+1)/weight.
    open_cands = [c for c in usable if c.host.inflight < c.host.cfg.spill_threshold]
    spill = False
    if open_cands:
        considered = open_cands
    else:
        spill = True
        best = min(usable, key=lambda c: (c.host.inflight + 1) / (c.host.cfg.weight or 1.0))
        considered = [best]

    # Admission tiers stay authoritative: a resident node beats a cold one.
    best_tier = min(c.tier for c in considered)
    considered = [c for c in considered if c.tier == best_tier]

    strategy = cfg.placement.binding_strategy
    biases: dict[str, float] = {}
    if strategy == "consistent_hash" and thread_key:
        chosen = _consistent_hash_choice(considered, thread_key)
    elif strategy == "least_threads":
        chosen = min(considered, key=lambda c: (
            registry.slots(c.host.cfg.name, model)
            + registry.ephemeral_count(c.host.cfg.name, model),
            -c.host.cfg.weight, c.host.inflight))
    else:
        # Which load key the deficit is measured in. Utility work —
        # an embedding, a rerank — is pure prefill, so its share is
        # `pp_tps / Σ pp_tps`; chat is priced in the decode key, `tg_tps`.
        #
        # Chat gets `tg` wholesale, and that is a known approximation, not an
        # oversight: a chat request is *both*, one prefill of the whole prompt
        # and then a decode of the answer, and the mix moves with the prompt
        # length (a 200 k-token prompt is almost all prefill, a four-word
        # question almost all decode). The keys are a per-node property and the
        # deficit is a per-request decision, so a correct answer would need a
        # third currency computed from this request's prompt size and its
        # `max_tokens` — a model of the turn, not a measurement. What the fleet
        # does have for that case is `_prefill_bias` below: a long prompt is
        # charged its extra cold prefill on the slower node, in slots, on top of
        # this share. So the long-prompt end is covered by a term that prices
        # exactly the part the decode key ignores, and the decode key covers the
        # steady state (many short turns on a warm prefix) that the weights were
        # never able to express. Without a calibration both are the weight
        # quotient, i.e. the behaviour before this change.
        currency = "pp" if is_utility else "tg"
        scores = {c.host.cfg.name: _deficit(c, cfg, registry, model, fleet, currency)
                  for c in considered}
        # The prefill bias belongs to the deficit only: consistent_hash and
        # least_threads do not weigh the deficit at all, so a penalty in slots
        # would mean nothing to them.
        biases = {c.host.cfg.name: _prefill_bias(c, considered, cfg, prompt_tokens,
                                                 model=model)
                  for c in considered}
        for name, penalty in biases.items():
            scores[name] += penalty
        chosen = max(considered, key=lambda c: (
            scores[c.host.cfg.name], c.host.cfg.weight, -c.host.inflight))

    note = None
    if spill:
        note = "all hosts at spill_threshold"
    if chosen.tier == TIER_EVICT_IDLE:
        note = (note + "; " if note else "") + f"evicts idle {', '.join(chosen.evicts)}"
    if pressure_skipped:
        # Issue #203: the operator must see that a host was passed over for
        # being nearly full — the candidate's own note carries the ratio.
        note = (note + "; " if note else "") + "skipped " + ", ".join(
            f"{c.host.cfg.name} above memory_pressure "
            f"({c.pressure:.2f} >= {c.host.cfg.memory_pressure:.2f})"
            for c in pressure_skipped)
    if all_pressured and chosen.pressure is not None:
        # Every candidate is over its own line: the preference had nobody to
        # steer to, so the existing ordering decided. Say so, never silently.
        note = (note + "; " if note else "") + "all candidates above memory_pressure"
    applied = {name: round(penalty, 2) for name, penalty in biases.items() if penalty}
    if applied:
        # FA-14: a placement that was decided by prefill cost must say so.
        note = (note + "; " if note else "") + "prefill bias " + ", ".join(
            f"{name} {penalty:.2f}" for name, penalty in sorted(applied.items()))
    reason = chosen.reason
    if chosen.evict_thread is not None:
        # FA-14: the operator must see that a conversation was dropped for this.
        reason = "slot_evict"
    if len(offered) == 1 and chosen.tier == TIER_RESIDENT and chosen.evict_thread is None:
        # FA-4/AS-8: a model only one host offers is pinned there by definition
        reason = "model_pinned"
    if (chosen.host.status == "degraded" and not chosen.host.healthy
            and reason not in ("slot_evict", "model_pinned")):
        # The host missed one or two probes but is still in the pool. Serving
        # from it is the point of the flap guard, so the fallback must not be
        # silent: `slot_evict`/`model_pinned` win because they say something
        # stronger about *this* request. A host whose only degradation is the
        # switched-off eviction guard (`healthy` true) is not this case — that is
        # a reporting note, not a failed probe.
        reason = "degraded_host"
        fleet.stats.degraded_pool_decisions += 1
    return Decision(host=chosen.host, reason=reason, candidates=cands, note=note,
                    evict_thread=chosen.evict_thread, bias=applied or None)


# --------------------------------------------------------------------------
# A weight change and the threads already running (issue #78)
# --------------------------------------------------------------------------
def _live_threads(registry: ThreadRegistry) -> list[Thread]:
    """The threads a restart or a re-placement would actually disturb.

    Expired threads are skipped because they are about to be purged anyway;
    `lookup` removes them on the next request, so counting them here would name
    conversations that no longer exist.
    """
    return [t for t in list(registry.threads.values())
            if t.host and not registry.expired(t)]


def _selection(fleet: Fleet, cfg: Config, registry: ThreadRegistry,
               threads: list[Thread]) -> dict[str, str | None]:
    """Where the selection function would place each of these conversations now.

    One call of `choose` per thread, with the thread's own key so a
    `consistent_hash` fleet answers with the same host it would have given the
    conversation in the first place. `None` means "no host could take it".
    """
    out: dict[str, str | None] = {}
    for t in threads:
        decision = choose(fleet, cfg, registry, t.model, thread_key=t.key,
                          kind=t.kind, holds_slot=t.holds_slot,
                          prompt_tokens=t.last_prompt_tokens)
        out[t.key] = decision.host.cfg.name if decision.host is not None else None
    return out


def threads_that_would_move(fleet: Fleet, cfg: Config, registry: ThreadRegistry,
                            weights: dict[str, float]) -> int:
    """How many live conversations a weight change would place differently.

    The issue's own argument for asking first: a weight that shifts under a
    running thread pulls it away from its prefix cache. Existing threads are
    never moved by a weight change — they keep their host until they end — so
    the honest number to show before the click is the counterfactual: *if the
    new split were applied to the conversations running now, how many would
    land somewhere else?*

    `weights` maps host name to the weight it would have; every other host keeps
    the weight in force. The comparison is `choose` under the current weights
    against `choose` under the new ones, for the same load — the deficit maths,
    the strategy, the tiers and the gates are the selection function's, not a
    second copy of them here. A thread counts only when both answers exist and
    differ: a conversation no host could take is not moved by a weight.

    The weights are swapped on the live `HostConfig`s for the duration of one
    synchronous pass and restored in a `finally`. `choose` is synchronous and
    the event loop does not interleave it, so no request ever observes the
    intermediate state.
    """
    threads = _live_threads(registry)
    if not threads:
        return 0
    hosts = {h.cfg.name: h.cfg for h in fleet.hosts}
    before = _selection(fleet, cfg, registry, threads)
    # `choose` counts a degraded pick on the fleet's stats; a preview must not.
    degraded = fleet.stats.degraded_pool_decisions
    previous: dict[str, float] = {}
    try:
        for name, weight in weights.items():
            host = hosts.get(name)
            if host is not None:
                previous[name] = host.weight
                host.weight = float(weight)
        after = _selection(fleet, cfg, registry, threads)
    finally:
        for name, weight in previous.items():
            hosts[name].weight = weight
        fleet.stats.degraded_pool_decisions = degraded
    return sum(1 for key, host in after.items()
               if host is not None and before.get(key) is not None and host != before[key])


# --------------------------------------------------------------------------
# The optimizer's decision (issue #80)
# --------------------------------------------------------------------------
@dataclass
class RebindPlan:
    """Which idle thread moves where, what it buys, and what it costs.

    `delta_total` is the fleet-wide verdict in tok/s (`None` only when a curve
    is empty — every other curve can be priced, issue #218),
    `gain_seconds`/`cost_seconds` are the per-thread seconds that the guards
    compare. `reason` is the decision's word; `ok` means a move.
    """

    src: str | None = None
    dst: str | None = None
    thread_key: str | None = None
    model: str | None = None
    delta_total: float | None = None
    gain_seconds: float = 0.0
    cost_seconds: float = 0.0
    #: The prefill rate and its provenance the move was priced with (issue
    #: #290): `pp_source` is `curve`, `calibration`, `estimated`, `operator`,
    #: `ledger` or `default` — the same vocabulary `Ripple._pp_price` returns.
    pp_rate: float | None = None
    pp_source: str | None = None
    reason: str = "no_target"
    detail: str | None = None
    # The thread itself, so the caller can move it without a second lookup.
    thread: Thread | None = None

    @property
    def moves(self) -> bool:
        return self.dst is not None and self.thread_key is not None


def _isotonic_totals(points: dict[int, float],
                     weights: dict[float, float] | None = None
                     ) -> list[tuple[int, float]]:
    """Sample-weighted PAV on `T(k) = k · r(k)` — non-decreasing totals.

    Pool adjacent violators (issue #330): walk the levels in ascending `k`,
    keep each as its own block, and while the previous block's mean total is
    above the current one's, pool them. Each block's value is the
    **weighted** mean of its totals; `weights` are the sample counts behind
    each level (the ring's bucket count / the store's `samples`). Without
    weights every level counts once.

    The old repair was a running maximum: one upward outlier at level 6
    (`M5 r(6)=33.0`) lifted the floor for every higher level permanently. PAV
    pools the outlier with its neighbours instead, and a level backed by a
    handful of buckets cannot outvote one backed by hundreds.
    """
    blocks: list[list] = []          # [weight, weighted_total, [levels]]
    for n in sorted(points):
        weight = 1.0
        if weights:
            try:
                candidate = float(weights.get(n, 1.0))
            except (TypeError, ValueError):
                candidate = 1.0
            if math.isfinite(candidate) and candidate > 0.0:
                weight = candidate
        total = n * points[n]
        blocks.append([weight, weight * total, [n]])
        while (len(blocks) >= 2
               and blocks[-2][1] / blocks[-2][0] > blocks[-1][1] / blocks[-1][0]):
            last = blocks.pop()
            prev = blocks[-1]
            prev[0] += last[0]
            prev[1] += last[1]
            prev[2].extend(last[2])
    out: list[tuple[int, float]] = []
    for weight, weighted_total, levels in blocks:
        fitted = weighted_total / weight
        for n in levels:
            out.append((n, fitted))
    return out


def _curve_rate(curve: dict[float, float], k: int, *,
                weights: dict[float, float] | None = None
                ) -> tuple[float | None, str]:
    """`rate_h(k)` for **any** k, and the provenance of the number (issue #218).

    The old lookup answered only at the levels it had measured and made every
    other level `no_curve`. That is honest and useless: the fleet then never
    moves, and the only way out was a calibration run that must be repeated for
    every stream count. A decision may not depend on a number it can neither
    derive from what it measured nor obtain by measuring, so the curve is read
    as a **total**: `T(k) = k · r(k)` is the node's aggregate decode rate with
    `k` streams, and that is the quantity batching actually bounds.

    The four steps, in this order:

    *a) Isotonic repair.* Throughput does not fall when a stream is added —
      the weights are read once and shared — so `T(k)` must be non-decreasing in
      `k`. Where a measurement says otherwise, the measurement is wrong (a
      contention spike, a thermal dip, a level measured under a different
      prompt length). Sample-weighted PAV repairs it (issue #330): adjacent
      violating levels are pooled into one block whose total is their weighted
      mean, and the rates are recomputed as `T/k`. The operator's own M3 curve
      (DeepSeek) is the fixture: 47.0, 33.7, 15.8, 13.3 at k = 1..4 are totals
      47, 67.4, 47.4, 53.2 and repair to 47, 56, 56, 56 — rates 47, 28, 18.7,
      14. An outlier backed by few samples no longer drags every higher level.

    *b) Between measured levels* the total is interpolated linearly and the rate
      is `T/k`. Decode throughput between two measured stream counts is smooth;
      the per-stream rate is not (it is `1/k`-shaped by construction).

    *c) Above `k_max`* the total is held at `T(k_max)` — bandwidth-bound decode
      saturates — so `r(k) = T(k_max)/k`. Conservative: it never claims a gain
      the node was not measured to deliver.

    *d) Below `k_min`* the rate is clamped to `r(k_min)`. That understates an
      idle node and therefore understates the gain of moving onto it — the
      conservative direction, because the first stream is never slower than the
      mean of the first `k_min`.

    Provenance is `measured` (an exact level, after repair), `interpolated`,
    `saturated` or `clamped`. `(None, "empty")` only when the curve holds no
    usable point at all — a rate of zero or below, a level below 1 or a
    non-finite number is not a measurement.

    `weights` (optional) maps a level to how many samples stand behind it;
    without it each level has equal weight.
    """
    points: dict[int, float] = {}
    for level, rate in curve.items():
        try:
            n = int(level)
            value = float(rate)
        except (TypeError, ValueError):
            continue
        if n < 1 or not math.isfinite(value) or value <= 0.0:
            continue
        points[n] = value
    if not points:
        return None, "empty"

    # (a) Isotonic repair on the aggregate: sample-weighted PAV of `k·r(k)`.
    totals = _isotonic_totals(points, weights)
    rates = {n: total / n for n, total in totals}

    level = int(k)
    if level in rates:
        return rates[level], "measured"
    lowest, highest = totals[0][0], totals[-1][0]
    if level < lowest:
        # (d) An idle host: its one-stream rate, never a better one.
        return rates[lowest], "clamped"
    if level > highest:
        # (c) Bandwidth-bound: the aggregate stays, the per-stream rate falls.
        return totals[-1][1] / level, "saturated"
    # (b) Between two measured levels: interpolate the total, not the rate.
    for (lo, total_lo), (hi, total_hi) in zip(totals, totals[1:]):
        if lo < level < hi:
            total = total_lo + (total_hi - total_lo) * (level - lo) / (hi - lo)
            return total / level, "interpolated"
    return rates[highest], "saturated"          # pragma: no cover - defensive


def _curve_rates(curve: dict[float, float],
                 levels: tuple[int, ...],
                 weights: dict[float, float] | None = None
                 ) -> tuple[dict[int, float] | None, int | None]:
    """The curve's rates at these levels — always a number for a non-empty curve.

    A thin wrapper over `_curve_rate`, kept because two callers want a map.
    The second element is `None` always and stays in the signature for
    compatibility; a level is no longer a reason to refuse (issue #218).
    """
    rates: dict[int, float] = {}
    for level in levels:
        rate, _provenance = _curve_rate(curve, level, weights=weights)
        if rate is None:
            return None, level
        rates[int(level)] = rate
    return rates, None


def _pp_rate_at(curve: dict, tokens: int) -> tuple[float | None, str]:
    """The prefill rate of a **size curve** at `tokens`, and its provenance (#290).

    A prefill size curve is `prompt_tokens → tok/s` (not a concurrency curve):
    each point is already a per-token rate, so the decode rule `T(k) = k·rate(k)`
    does not apply — holding `T` constant above `k_max` would make a 135k price
    quadratic (67 s instead of 34 s). The five rules, in order:

    *a) Isotonic repair.* Prefill rate grows with prompt size (fixed overhead
      amortises, batching kicks in), so a larger prompt is never prefilled
      slower per token than a smaller one; a dip is noise. A running maximum of
      the **rate** over ascending size repairs it.
    *b) Below the smallest measured size* the rate is clamped to that point's
      rate — the curve cannot support a number for a smaller prompt.
    *c) Above the largest measured size* the rate is held constant
      (`saturated`), so cost stays linear in tokens and a 135k move is priced
      from the 64k point.
    *d) An exact measured size* returns that point (`measured`).
    *e) Between two measured sizes* the **rate** is interpolated linearly
      (`interpolated`).

    `(None, "empty")` when the curve holds no usable point at all: a size below
    1, a rate of zero or below, a non-finite number or a non-numeric key is not
    a measurement.
    """
    points: dict[int, float] = {}
    for size, rate in (curve or {}).items():
        try:
            n = int(str(size).strip())
            value = float(rate)
        except (TypeError, ValueError):
            continue
        if n < 1 or not math.isfinite(value) or value <= 0.0:
            continue
        points[n] = value
    if not points:
        return None, "empty"

    ordered: list[tuple[int, float]] = []
    running = 0.0
    for n in sorted(points):
        running = max(running, points[n])
        ordered.append((n, running))

    level = int(tokens)
    lowest, highest = ordered[0][0], ordered[-1][0]
    if level < lowest:
        return ordered[0][1], "clamped"
    if level > highest:
        return ordered[-1][1], "saturated"
    for n, rate in ordered:
        if n == level:
            return rate, "measured"
    for (lo, rate_lo), (hi, rate_hi) in zip(ordered, ordered[1:]):
        if lo < level < hi:
            rate = rate_lo + (rate_hi - rate_lo) * (level - lo) / (hi - lo)
            return rate, "interpolated"
    return ordered[-1][1], "saturated"          # pragma: no cover - defensive


def _delta_total(src_curve: dict[float, float], dst_curve: dict[float, float],
                 n: int, m: int,
                 src_weights: dict[float, float] | None = None,
                 dst_weights: dict[float, float] | None = None
                 ) -> tuple[float | None, str | None]:
    """`[(m+1)·rate_dst(m+1) + (n−1)·rate_src(n−1)] − [m·rate_dst(m) + n·rate_src(n)]`.

    Both sides are the fleet's **aggregate** decode rate before and after one
    thread moves, so batching is in the number: a host that loses per-stream
    speed while gaining in aggregate is not overloaded, and the formula says so.

    `n` is the source's streams including the thread that would leave, `m` the
    destination's before it arrives. Every rate is `_curve_rate`'s — measured,
    interpolated, saturated or clamped — so the only `None` left is an **empty**
    curve (`no_curve src` / `no_curve dst`): a curve with one point can price
    every move, and that is the whole point of issue #218. `src_weights` /
    `dst_weights` are the sample counts behind each level for the PAV repair.
    """
    # A level at which **no** stream runs contributes `0 · rate` and needs no
    # point: `m = 0` is an idle destination, not a missing measurement, and the
    # same holds for `n = 1` (the host empties).
    src_levels = (n, n - 1) if n > 1 else (n,)
    src_rates, _missing_src = _curve_rates(src_curve, src_levels,
                                           weights=src_weights)
    if src_rates is None:
        return None, "no_curve src"
    dst_levels = (m, m + 1) if m > 0 else (m + 1,)
    dst_rates, _missing_dst = _curve_rates(dst_curve, dst_levels,
                                           weights=dst_weights)
    if dst_rates is None:
        return None, "no_curve dst"
    before = (m * dst_rates[m] if m > 0 else 0.0) + n * src_rates[n]
    after = ((m + 1) * dst_rates[m + 1]
             + ((n - 1) * src_rates[n - 1] if n > 1 else 0.0))
    return round(after - before, 1), None


def plan_rebind(fleet: Fleet, cfg: Config, registry: ThreadRegistry, *,
                now: float | None = None,
                pp_tps_of: Callable[[HostRuntime, str, int],
                                    tuple[float | None, str | None] | float | None]
                           | None = None,
                ) -> RebindPlan:
    """Which idle thread should move, and where to — the fleet-wide question.

    Not "may *this* thread move" any more: the requesting thread is busy by
    definition, so a decision in the request path either threw its work away or
    blocked it. This runs on a timer (`placement.optimizer`) and answers the two
    halves of the operator's question:

    * **source** — the host with the highest `relative_load(model)` that still
      holds idle threads. Scored on the model of its *cheapest* idle thread,
      because that is the thread it would give away first; a host whose model has
      no curve cannot be scored and is not a source.
    * **destination** — the host with the highest `Δtotal`, not "the other one".
      With three nodes a pairwise rule picks the wrong machine, and the marginal
      question is what the number answers.

    The candidate is the cheapest idle thread first (`registry.idle_threads`
    orders by prompt size, then turns): a move costs one full re-prefill, so the
    cheap one is tried first and an expensive one only when the cheap ones cannot
    move the fleet forward.
    A thread whose prompt size was never recorded is not moved (`price_unknown`)
    — a price of 0 would look free.

    Every guard stays: per-thread cooldown and hourly budget from
    `placement.rebind`, `min_gain_seconds`, `safety_factor`, no cold load on the
    destination, `inflight < spill_threshold`, free slots, and a priceable
    `pp_tps` on the destination (#81: a host without one is never a destination).
    `Δtotal ≤ 0` is a decision too, and the reason names the number.

    `pp_tps_of(host, model, tokens)` is the **one** prefill-price chain (issues
    #218, #290): the size curve at the thread's `prompt_tokens` → the persisted
    scalar rate → the configured default → the ledger's cold measurement → a
    probe that is being run. The proxy passes its own resolver in, so this
    function never grows a second copy of that order; without one, the config's
    size curve, its scalar rate and `rebind.default_pp_tps` are the whole chain.
    """
    rb = cfg.placement.rebind
    opt = cfg.placement.optimizer
    now = now if now is not None else time.time()
    if pp_tps_of is None:
        def _configured_pp_tps(host: HostRuntime, model: str, tokens: int
                               ) -> tuple[float | None, str | None]:
            curve = cfg.load_key_curve(host.cfg, model)
            if curve:
                rate, _prov = _pp_rate_at(curve, tokens)
                if rate is not None:
                    return float(rate), "curve"
            persisted = cfg.load_key_rate(host.cfg, "pp", model)
            if persisted:
                return (float(persisted),
                        cfg.load_key_source(host.cfg, "pp", model) or "operator")
            if rb.default_pp_tps:
                return float(rb.default_pp_tps), "default"
            return None, None
        resolve_pp = _configured_pp_tps
    else:
        resolve_pp = pp_tps_of
    if not opt.enabled:
        return RebindPlan(reason="disabled", detail="placement.optimizer.enabled is false")
    if not rb.enabled:
        return RebindPlan(reason="disabled", detail="placement.rebind.enabled is false")
    used = registry.rebinds_last_hour(now)
    if rb.max_per_hour and used >= rb.max_per_hour:
        return RebindPlan(reason="budget", detail=f"{used}/{rb.max_per_hour} per hour")

    cooldown = rb.per_thread_cooldown_seconds
    min_idle = (rb.min_idle_seconds if rb.min_idle_seconds is not None
                else cfg.placement.thread_decay_seconds)

    # -- the source: the most relatively loaded host that has something to give.
    scored: list[tuple[float, HostRuntime, list[Thread]]] = []
    for host in fleet.hosts:
        if not host.cfg.enabled or not host.in_pool:
            continue
        idle = registry.idle_threads(host.cfg.name, now, cooldown_seconds=cooldown)
        if not idle:
            continue
        load = host.relative_load(idle[0].model)
        if load is None:
            continue
        scored.append((load, host, idle))
    if not scored:
        # Either nothing is idle anywhere, or no host that has an idle thread has
        # a measured curve. Both are "no move", and the reason says which.
        idle_anywhere = any(
            registry.idle_threads(h.cfg.name, now, cooldown_seconds=cooldown)
            for h in fleet.hosts if h.cfg.enabled and h.in_pool)
        if idle_anywhere:
            return RebindPlan(reason="no_curve",
                              detail="no host with idle threads has a measured curve")
        # Nothing movable, but why: a batch thread is throughput without anyone
        # waiting for its prefix cache, and `rebind` is off for it everywhere.
        batch = [t for t in registry.threads.values()
                 if t.holds_slot and t.kind == "batch" and t.active == 0
                 and not registry.expired(t, now)]
        if batch:
            return RebindPlan(reason="batch_no_rebind",
                              detail="only batch threads are idle")
        return RebindPlan(reason="no_target", detail="no idle thread anywhere")

    # Highest load wins; fleet order breaks a tie, so two scans of the same fleet
    # decide the same way.
    scored.sort(key=lambda row: -row[0])
    _load, src, candidates = scored[0]

    reason = "no_target"
    detail: str | None = None
    # The last Δtotal that was actually computed, so a refusal can name its
    # number instead of staying silent (`Δtotal ≤ 0` is a measurement).
    verdict: float | None = None
    for thread in candidates:
        model = thread.model
        if thread.kind == "batch":
            reason, detail = "batch_no_rebind", "batch TTL too short to amortise a prefill"
            continue
        if thread.active > 0:
            reason, detail = "in_flight", "a request of this thread is running"
            continue
        idle = now - thread.last_seen
        if idle < min_idle:
            reason, detail = "too_recent", f"idle {idle:.0f}s < {min_idle:.0f}s"
            continue
        if thread.last_rebind and now - thread.last_rebind < cooldown:
            reason, detail = "cooldown", f"moved {now - thread.last_rebind:.0f}s ago"
            continue
        tokens = int(thread.last_prompt_tokens or 0)
        if tokens <= 0:
            reason, detail = "price_unknown", "no recorded prompt size"
            continue

        src_curve = src.curve(model=model)
        src_weights = src.curve_weights(model=model)
        decay = cfg.placement.thread_decay_seconds
        n, _ = priced_streams(src.inflight,
                              registry.weighted_slots(src.cfg.name, model, decay))
        remaining = registry.ttl_of(thread) - idle

        best: tuple[float, HostRuntime, float, float, float, str | None] | None = None
        for host in fleet.hosts:
            if host.cfg.name == src.cfg.name or not host.cfg.enabled:
                continue
            if not host.in_pool or not host.identity_ok:
                continue
            if not host.model_available(model):
                continue
            info = host.models.get(model)
            if info is None or not info.loaded:
                # A cold load on top of the prefill never pays — and #81's rule
                # holds unchanged: only a resident model is a destination.
                continue
            if host.inflight >= host.cfg.spill_threshold:
                continue
            if registry.slots_on_host(host.cfg.name) >= host.cfg.max_threads:
                continue
            priced = resolve_pp(host, model, tokens)
            if isinstance(priced, tuple):
                pp_tps, pp_source = priced
            else:
                pp_tps, pp_source = priced, None
            if not pp_tps:
                # No price model *yet* — the chain has asked the node to
                # measure one (issue #218). An unmeasured prefill cannot be
                # repaid, and "0 tok/s" would read as infinite cost.
                continue
            cost = tokens / float(pp_tps)
            if cost > remaining:
                reason = "cost_exceeds_ttl"
                detail = f"cost {cost:.1f}s > {remaining:.0f}s left on the slot"
                continue
            _, m = priced_streams(host.inflight,
                                  registry.weighted_slots(host.cfg.name, model, decay))
            dst_curve = host.curve(model=model)
            dst_weights = host.curve_weights(model=model)
            delta, why = _delta_total(src_curve, dst_curve, n, m,
                                      src_weights, dst_weights)
            if delta is None:
                reason, detail = "no_curve", why
                continue
            if verdict is None:
                verdict = delta
            if delta <= 0:
                reason = "delta_non_positive"
                detail = f"delta_total {delta:+.1f} tok/s"
                continue
            # What the move buys *this* thread's next answer: its own rate on
            # both machines, at the concurrency each would run.
            src_rates, _ = _curve_rates(src_curve, (n,), weights=src_weights)
            dst_rates, _ = _curve_rates(dst_curve, (m + 1,), weights=dst_weights)
            assert src_rates is not None and dst_rates is not None  # Δ was evaluable
            gain = rb.assumed_completion_tokens * (
                1.0 / src_rates[n] - 1.0 / dst_rates[m + 1])
            if gain < rb.min_gain_seconds:
                reason = "min_gain"
                detail = f"gain {gain:.1f}s < {rb.min_gain_seconds:.1f}s"
                continue
            if gain < cost * rb.safety_factor:
                reason = "cost_not_repaid"
                detail = f"gain {gain:.1f}s < {cost:.1f}s × {rb.safety_factor:g}"
                continue
            if best is None or delta > best[0]:
                best = (delta, host, gain, cost, float(pp_tps), pp_source)

        if best is None:
            continue
        delta, dst, gain, cost, pp_rate, pp_source = best
        return RebindPlan(src=src.cfg.name, dst=dst.cfg.name, thread_key=thread.key,
                          model=model, delta_total=delta,
                          gain_seconds=round(gain, 1), cost_seconds=round(cost, 1),
                          pp_rate=pp_rate, pp_source=pp_source,
                          reason="ok", detail=f"{src.cfg.name}->{dst.cfg.name}",
                          thread=thread)

    return RebindPlan(reason=reason, detail=detail, delta_total=verdict)



def cold_copy_elsewhere(fleet: Fleet, host: HostRuntime, model: str) -> str | None:
    """Does another node hold `model` while this one does not? Name it, or None.

    Issue #250: a thread is bound to a node, oMLX takes that node's copy away
    (`A.models[m1].loaded is False`), and the next turn used to be admitted
    anyway — `admit()` asked `model_available()` (`ripple/hosts.py:2412`),
    which answers "would RIPPLE dispatch here", cold load included. For a
    400 GB model that is a cold start the fleet could have avoided, because
    the other node had the weights resident.

    The predicate is deliberately narrow, so that the answer is a fact and not
    a preference:

    * `host.model_routable(model)` (`ripple/hosts.py:2422`: offered, list
      readable, `loaded`) → None. A node that holds the model needs no rescue.
    * no *other* node that is `enabled`, `in_pool` and `model_routable` → None.
      On a cold fleet the cold load is the correct answer, and a veto there
      would only turn a working request into a 503.
    * otherwise the first such node in sorted order, as one sentence naming
      both sides — the caller puts it in the reason and the log line.

    An unreadable model list is "unknown", not "gone": `model_routable()`
    returns False for it, so the other node's list decides. If that is
    unreadable too, nothing is known and no veto is issued — the same
    asymmetry `model_available()` documents for #53 (a list that could not be
    read must not be read as absence).

    Two callers, one predicate: `admit()` below vetoes with it, and the
    request path in `ripple/proxy.py` reuses the same string for the reason
    token. A second predicate would eventually answer differently about the
    same host.
    """
    if host.model_routable(model):
        return None
    for other in sorted(fleet.hosts, key=lambda h: h.cfg.name):
        if other is host or not other.cfg.enabled or not other.in_pool:
            continue
        if other.model_routable(model):
            return (f"{model} is not resident on {host.cfg.name}; "
                    f"resident on {other.cfg.name}")
    return None


def admit(fleet: Fleet, host: HostRuntime, model: str,
          is_utility: bool = False, prompt_tokens: int = 0) -> tuple[bool, str | None]:
    """Admission for an already bound thread (§6.1): health and hard capacity.
    No rebinding — a veto here means 503 or fallback, never a move.

    The cold-copy veto (#250) is the one gate that *is* about another node:
    `model_available()` lets a bound thread through on a node that would have
    to load the weights, even when a different node holds them. `admit()` is a
    veto, not a planner — it cannot move the thread; `choose()`
    (`ripple/placement.py:470`) does that, and the request path falls back to
    it when this returns False (`ripple/proxy.py`, the FA-11 branch).

    `is_utility` is the request's class (issue #193), computed once by the
    caller and shared with `choose()`: an embedding or a rerank is measured
    against `inflight_utility` / `max_inflight_utility`, chat against
    `inflight` / `max_inflight`. The reason names the budget that refused, so
    an operator can tell which ingest filled which cap.

    `prompt_tokens` is this request's prompt (issue #327). A bound node whose
    `target − Σ resident_size` is below the prompt's prefill reserve is
    vetoed with `prefill_veto()`'s sentence: oMLX's prefill guard would evict a
    resident model to find the transient, and RIPPLE's lock never reaches it.
    0 — the default — is "size unknown" and leaves the gate exactly as before.
    """
    if not host.cfg.enabled:
        return False, "host disabled"
    if not host.in_pool:
        return False, "host not in pool"
    if not host.model_available(model):
        # The policy (issue #11) is part of `model_available()`; say which one it
        # was, because "not offered" reads like an oMLX fact and a disabled model
        # is an operator decision.
        level = host.policy.level(host.cfg.name, model) if host.policy else None
        if level:
            return False, f"model {model!r} is {level} on {host.cfg.name}"
        return False, f"model not offered by {host.cfg.name}"
    cold = cold_copy_elsewhere(fleet, host, model)
    if cold is not None:
        # A load of several hundred GB is not "capacity": the node cannot serve
        # this turn with what it holds (#250), and the node that can is one
        # `choose()` away.
        return False, cold
    short = prefill_veto(host, prompt_tokens)
    if short is not None:
        # Issue #327: the prompt's prefill does not fit the node's headroom.
        # `choose()` on the other hosts is what the caller falls back to; this
        # is not "saturated", so the caller must not wait on it.
        return False, short
    if _at_cap(host, is_utility):
        used, cap = _admission_load(host, is_utility)
        budget = "max_inflight_utility" if is_utility else "max_inflight"
        return False, f"{host.cfg.name} at {budget} ({used}/{cap})"
    return True, None


# --------------------------------------------------------------------------
# The arriving turn (issue #95, §6.4)
# --------------------------------------------------------------------------
# The sweep above asks a fleet-wide question on a timer and only about threads
# nobody is waiting for. The turn that is arriving now is the other half of the
# question, and the only moment its answer can still be acted on: the prompt is
# about to be prefilled in full, wherever it lands, and `prompt_tokens` is in
# hand. So the same two numbers are asked here — `_delta_total` for the fleet
# verdict, `prompt_tokens / pp_tps(dst)` for the prefill — and the prefill is
# amortised over the turns that will follow:
#
#     turns_left × gain_per_turn > cost × safety_factor + band
#
# Without the multiplication every short turn looks like a win and the fleet
# re-prefills 40 k-token contexts for one answer each. With it the shape of the
# conversation decides, which is why `turns_left` is the number to distrust.
#
# Everything below is pure: the caller passes the clock (`now_s`) and plain
# values, and nothing here reads a curve, a file, a registry or a log.


@dataclass(frozen=True)
class MigrateHost:
    """One node as the arriving-turn decision sees it — numbers, not objects.

    A pure decision cannot ask a live host for its curve or a registry for its
    stream count, so those answers are collected once, by `fleet_view`, and the
    decision reads nothing else. `threads` is `m` in the sweep's arithmetic (the
    streams of **this model** already on the node), `on_host` the node's whole
    thread count, which is what `hosts[].max_threads` limits.
    """

    name: str
    pp_tps: float = 0.0            # prefill price; 0 = not measured (yet), never infinite
    #: Where the prefill price came from (issue #290): `curve`, `calibration`,
    #: `estimated`, `operator`, `ledger`, `default` or `None`.
    pp_source: str | None = None
    tg_tps: float = 0.0            # what the node delivers now, for the log line
    curve: dict[float, float] = field(default_factory=dict)   # rate_h(n), this model
    #: How many samples stand behind each level of `curve` (issue #330) — the
    #: PAV repair in `_curve_rate` is sample-weighted with these. Empty means
    #: equal weights, which is what a hand-built `MigrateHost` gets.
    curve_weights: dict[float, float] = field(default_factory=dict)
    threads: int = 0               # `m`: effective streams of this model here,
                                   # the arriving request included (see fleet_view)
    on_host: int = 0               # every thread on the node, any model
    capacity: int = 0              # `hosts[].max_threads`; 0 = no limit known
    inflight: int = 0
    spill_threshold: int = 0       # 0 = no spill limit
    in_pool: bool = True           # healthy, identity verified, model offered
    resident: bool = True          # the model is loaded here: a cold load never pays

    # -- memory headroom (issue #246) ---------------------------------------
    # Copied from the host's admission forecast, never recomputed here: a second
    # arithmetic is exactly how the badge and the dispatcher drift apart
    # (`docs/routing-state.md`). `hard_threshold == 0.0` is the guard off — oMLX
    # then checks nothing before loading, so the question is **unanswered**, not
    # answered with "yes", and the decision must not read it as a veto either.
    ceiling_bytes: int | None = None   # the node's memory ceiling; None = not measured
    used_bytes: int | None = None      # what is resident now; None = not measured
    hard_threshold: float = 0.0        # share of the ceiling oMLX admits to; 0 = guard off


@dataclass(frozen=True)
class MigrateFleet:
    """The fleet, as values, plus the `Δtotal` samples the band is measured on.

    `delta_history` is the recent history of the same `Δtotal` the sweep
    computes — the fleet-wide verdict in tok/s, one sample per scan, oldest
    first. It is an argument and not a store on purpose: the band is a property
    of the measurements, and a pure function cannot go looking for them.
    """

    hosts: dict[str, MigrateHost] = field(default_factory=dict)
    delta_history: tuple[float, ...] = ()


@dataclass(frozen=True)
class ThreadState:
    """The conversation, as values: where it is, how long it has run, what it has
    already spent on moves.

    `last_turn_at` is the arrival time of the previous turn when the caller has
    it; `created` is the fallback that makes a mean interval computable at all.
    `ttl_remaining_s` is `registry.ttl_of(thread)` minus the time already idle —
    the slot's remaining life, which is the horizon `turns_left` is bounded by.
    """

    host: str
    turns: int = 1
    created: float | None = None
    last_turn_at: float | None = None
    ttl_remaining_s: float | None = None
    moved_from: str | None = None
    moved_at: float = 0.0
    pinned_until: float = 0.0
    move_count: int = 0
    kind: str = "interactive"


@dataclass(frozen=True)
class MigrationDecision:
    """`host` is where the arriving turn should go: the destination when the
    reason is `moved`, the current host in every other case (a refusal does not
    move anything). `priced` carries the numbers the decision used, so a log
    line and a test can both show the arithmetic instead of the verdict alone.
    """

    host: str
    reason: str
    priced: dict[str, float | str | None] = field(default_factory=dict)
    detail: str | None = None

    @property
    def moves(self) -> bool:
        return self.reason == "moved"


#: How informative a refusal is when several candidates refused for different
#: reasons. The first one that got furthest into the arithmetic is reported: a
#: candidate that failed on price says more than one that had no curve at all —
#: except for a physical veto, which says more than any arithmetic: a node that
#: cannot hold the model is refused before a single number is priced
#: (issue #246, rank 0).
_REFUSAL_RANK = {
    "no_headroom": 0,
    "cost_exceeds_ttl": 1,
    "no_repayment": 2,
    "cooldown": 3,
    "gain_below_band": 4,
    "delta_non_positive": 5,
    "no_curve": 6,
    # No prefill price *yet* and a probe is running: the least informative
    # refusal, because the next scan will have the number (issue #218).
    "measuring": 7,
}


def _percentile(values: list[float], p: float) -> float:
    """Linear-interpolated percentile of a small sample (no numpy here).

    `p` in [0, 1]; position `(n−1)·p` between the sorted neighbours, which is
    the definition every statistics package uses by default and the only one
    that needs no assumption about the distribution.
    """
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    pos = (len(ordered) - 1) * p
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    if lo == hi:
        return ordered[lo]
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def _band_seconds(history: tuple[float, ...], band_samples: int,
                  fallback_s: float) -> tuple[float, str]:
    """The deadband in seconds, and where it came from — mechanism (a).

    *Why it exists.* `Δtotal` is a difference of two **fitted** curves at
    neighbouring levels: measured, not exact, and no constant is right for every
    model pair. A move must beat `cost × safety_factor` by more than the width
    of that noise, or the decision is reading the fit, not the fleet.

    *Why the interquartile range and not 2σ.* The samples are a difference of
    fits, so a single bad scan is ordinary; a standard deviation squares it, so
    one outlier widens the band until nothing ever moves — the failure mode of a
    guard that is supposed to be sensitive. The IQR discards the tails and
    reports the width of the ordinary noise, which is exactly the quantity the
    band wants. With `band_samples: 5` both are defined; only one survives an
    outlier.

    *Why it cannot speak early.* Before `band_samples` samples exist there is no
    spread to measure, and inventing one would be worse than a constant: the
    decision falls back to `min_gain_seconds` and says `band="unavailable"` in
    `priced`, so a log line never claims a measured band it did not have.
    """
    samples = list(history or ())
    if band_samples > 0:
        samples = samples[-band_samples:]
    if band_samples <= 0 or len(samples) < band_samples or len(samples) < 2:
        return float(fallback_s), "unavailable"
    iqr = _percentile(samples, 0.75) - _percentile(samples, 0.25)
    return max(0.0, round(iqr, 2)), "iqr"


def _turns_left(state: ThreadState, now_s: float) -> tuple[int, float | None]:
    """How many turns a move can still repay — **the weakest number here**.

    It is an estimate, and the only one in the decision that is not measured, so
    it is bounded three ways and the smallest bound wins:

    1. **the thread's history** — `turns` turns have happened. Assuming more
       remain than have happened is invention, and this bound alone is what
       makes a first or second turn almost never worth a move.
    2. **the pace** — `(now − created) / turns` is the mean interval between
       turns (the wait for the first turn included, so it errs long, which errs
       *towards* moving). The slot can only hold `ttl_remaining / interval`
       more turns at that pace.
    3. **the TTL remainder** — the horizon bound 2 divides by. A slot that
       expires in 90 s cannot repay ten turns at 60 s each, whatever the history
       says; a slot that outlives the conversation does not raise bound 1.

    The floor is 1: the arriving turn is the one that is certain, and a move
    that cannot repay even that is refused by `no_repayment` — a named number —
    rather than by a count of zero.
    """
    turns = max(int(state.turns), 1)
    start = state.created if state.created is not None else state.last_turn_at
    interval: float | None = None
    if start is not None and now_s > start:
        interval = (now_s - start) / turns
    bounds = [turns]
    if interval and interval > 0 and state.ttl_remaining_s is not None:
        bounds.append(int(max(0.0, state.ttl_remaining_s) / interval))
    return max(1, min(bounds)), interval


def effective_streams(inflight: int, weighted: float, arriving: int = 0) -> int:
    """How many streams a node is **running**, for pricing a move (issue #218).

    `registry.slots()` counts bound threads, and a bound thread that has been
    idle for half an hour still counts — so a host with one running request and
    six idle sessions was priced as seven streams, at a rate the curve only
    reaches when seven requests are actually decoding. Every move onto it then
    looked like a loss, and the fleet compounded its own idleness into a reason
    not to move.

    Three numbers, the largest wins, never below one:

    * `inflight` — requests running on the node right now. This is the truth.
    * `arriving` — the request being priced, when it is not in `inflight` yet
      (the arriving-turn path: the turn has not been dispatched).
    * `ceil(weighted)` — `registry.weighted_slots()`, which fades an idle thread
      to zero over `thread_decay_seconds`. It is the number binding uses, and it
      is here so that a thread that answered a second ago still counts; the
      quadratic fade keeps the long-idle tail out.

    The floor of one is what `rate_h(1)` measures: a node with nothing running
    is priced at its single-stream rate, not at zero (which would read as
    infinite throughput).
    """
    return max(1, int(inflight) + int(arriving), int(math.ceil(weighted)))


def priced_streams(inflight: int, weighted: float) -> tuple[int, int]:
    """`(n, m)` for one node: the count **with** the priced thread, and without.

    One expression, two readings, so the two decision paths cannot drift apart
    (issue #218). `_delta_total` defines `n` as the source's streams *including*
    the thread that would leave, and `m` as the destination's *before* it
    arrives — a node can be the source in one decision and the destination in
    the next, so the number it contributes must not depend on which.

    * `n` — what the node would run if the thread stayed: `inflight + 1`, because
      the thread is about to run there (arriving turn) or would run again if it
      were not moved (idle rebind).
    * `m` — what it runs now: the same count minus that one, floored at zero so
      an idle node is `m = 0` and not a phantom stream.
    """
    with_thread = effective_streams(inflight, weighted, arriving=1)
    return with_thread, max(0, with_thread - 1)


def _price_move(*, src: MigrateHost, dst: MigrateHost, tokens: int, turns_left: int,
                band_s: float, safety_factor: float, return_factor: float,
                ttl_remaining: float | None,
                assumed_completion_tokens: int) -> tuple[str | None, str | None, dict]:
    """Price one destination. `(None, None, priced)` means the move passes.

    The arithmetic is the sweep's, unchanged: `cost = prompt_tokens / pp_tps(dst)`
    and `gain_per_turn = 1/rate_src(n) − 1/rate_dst(m+1)` at
    `assumed_completion_tokens`. What is new is the multiplier — the benefit is
    earned on every turn that follows, so it is `turns_left × gain_per_turn`
    against a threshold that carries the band and, for a return, the factor.

    *Why the headroom veto comes first* (issue #246). A node that cannot hold the
    model needs no measurement: pricing it would fire a prefill probe for a
    destination that is refused anyway, and the numbers it produced would only
    make the refusal look arguable. The gate is the host's own admission numbers
    read as values — `used_bytes` against `hard_threshold × ceiling_bytes`, the
    expression `HostRuntime.preload_forecast()` prices against, not a second
    arithmetic (`docs/routing-state.md`) — and `>=` is
    deliberate: the incident of 2026-12-10 sat exactly on the line (497.6 GB
    against a 497.3 GB target) and oMLX evicted the model fifteen minutes later
    to make room for a prefill, so the thread paid 79.7 s of reload. Unknown
    numbers are not a veto: `None` (not measured) and `hard_threshold == 0.0`
    (guard off, the node decides) both leave the question unanswered, and an
    unanswered question must not become a "no".
    """
    priced: dict[str, float | str | None] = {
        "dst": dst.name,
        "pp_rate": float(dst.pp_tps) if dst.pp_tps > 0 else None,
        "pp_source": dst.pp_source,
    }
    if (dst.ceiling_bytes and dst.used_bytes is not None and dst.hard_threshold > 0):
        target = dst.hard_threshold * dst.ceiling_bytes
        if dst.used_bytes >= target:
            used_gb = dst.used_bytes / 1e9
            target_gb = target / 1e9
            # The ratio is against the *admission target*, not the ceiling: 1.0
            # is the line this refusal fires on, so a log line and a test read
            # the same number as the verdict.
            priced.update({"used_gb": round(used_gb, 1),
                           "target_gb": round(target_gb, 1),
                           "used_ratio": round(dst.used_bytes / target, 4)})
            return ("no_headroom",
                    f"{dst.name} at {round(100 * dst.used_bytes / target)}% of its "
                    f"admission target: {used_gb:.1f} GB of {target_gb:.1f} GB",
                    priced)
    if dst.pp_tps <= 0:
        # The pp_tps chain ended without a number and asked the node to measure
        # one (issue #218): the move is not unevaluable, it is being measured.
        # `no pp_tps` stays in the sentence because that is what the operator
        # reads while the probe runs.
        return "measuring", f"no pp_tps on {dst.name} — probe scheduled", priced
    cost = tokens / float(dst.pp_tps)
    priced["cost_s"] = round(cost, 2)
    if ttl_remaining is not None and cost > ttl_remaining:
        return ("cost_exceeds_ttl",
                f"cost {cost:.1f}s > {ttl_remaining:.0f}s left on the slot", priced)

    # The streams that are *running*, not the threads that are bound: `n` is the
    # source's, this thread included (it is idle now but would run again); `m`
    # the destination's before the arrival. `MigrateHost.threads` counts the
    # arriving request at every host, so a destination subtracts that one — an
    # idle destination is `m = 0`, not one phantom stream.
    n, _ = priced_streams(src.inflight, src.threads)
    _, m = priced_streams(dst.inflight, dst.threads)
    delta, why = _delta_total(src.curve, dst.curve, n, m,
                              src.curve_weights, dst.curve_weights)
    if delta is None:
        return "no_curve", why, priced
    priced["delta_total"] = delta
    if delta <= 0:
        # The fleet verdict is not a gain for the fleet, whatever this one thread
        # would gain: batching is inside `Δtotal` and it says so.
        return "delta_non_positive", f"delta_total {delta:+.1f} tok/s", priced

    src_rates, _ = _curve_rates(src.curve, (n,), weights=src.curve_weights)
    dst_rates, _ = _curve_rates(dst.curve, (m + 1,), weights=dst.curve_weights)
    assert src_rates is not None and dst_rates is not None   # Δtotal was evaluable
    gain = assumed_completion_tokens * (1.0 / src_rates[n] - 1.0 / dst_rates[m + 1])
    priced["gain_per_turn_s"] = round(gain, 3)
    if gain <= 0:
        return "no_repayment", f"no gain: {gain:+.2f}s per answer", priced

    benefit = turns_left * gain
    base = cost * safety_factor + band_s
    threshold = base * return_factor
    priced.update({"benefit_s": round(benefit, 2), "threshold_s": round(threshold, 2),
                   "band_s": round(band_s, 2), "turns_left": float(turns_left),
                   "return_factor": return_factor})
    if benefit <= cost * safety_factor:
        return ("no_repayment",
                f"{turns_left} turns × {gain:.2f}s = {benefit:.1f}s < "
                f"{cost:.1f}s × {safety_factor:g}", priced)
    if benefit <= threshold:
        if return_factor > 1.0:
            # Mechanism (b) refused it: the bar was raised because this is a
            # move back to the host the thread just left. The vocabulary has no
            # `return_factor` reason, and `cooldown` is what the raised bar is:
            # the same move inside the cooldown window, priced higher.
            return ("cooldown",
                    f"back to {dst.name}: {benefit:.1f}s < {base:.1f}s × "
                    f"{return_factor:g}", priced)
        # Mechanism (a) refused it: it clears the cost, not the noise.
        return ("gain_below_band",
                f"{benefit:.1f}s < {cost:.1f}s × {safety_factor:g} + band "
                f"{band_s:.1f}s", priced)
    return None, None, priced


def decide_migration(*, cfg: Config, thread_state: ThreadState, fleet: MigrateFleet,
                     prompt_tokens: int, now_s: float,
                     assumed_completion_tokens: int = 400,
                     moves_last_hour: int = 0,
                     max_moves_per_hour: int = 0) -> MigrationDecision:
    """Should the arriving turn stay on `thread_state.host`, or move — and where?

    Pure: `now_s` is an argument, `fleet` and `thread_state` are values, nothing
    is written and nothing is logged. The same inputs decide the same way twice,
    which is what makes the numbers in `priced` testable.

    The guards run in the order that lets the reason name the real obstacle:

    1. `disabled` / `batch_no_rebind` / `budget` — the decision is not allowed to
       run at all (the fleet budget is passed in: `rebind.max_per_hour` bounds
       the fleet, the pin below bounds the conversation).
    2. `pinned` — mechanism (c): this conversation has already spent its moves.
    3. per candidate: `no_headroom` (the node cannot hold the model — a physical
       veto, asked before anything is priced) → `measuring` (no prefill price yet
       — a probe is running) → `cost_exceeds_ttl` → `no_curve` (only an empty
       curve) → `delta_non_positive` → `no_repayment` →
       `cooldown`/`gain_below_band`.
    4. `moved` — the highest `Δtotal` among those that cleared every gate.

    `assumed_completion_tokens` is the default 400 from the contract; a caller
    that knows the request's `max_tokens` may pass it, as the sweep does.
    """
    mc = cfg.placement.migrate
    rb = cfg.placement.rebind
    state = thread_state
    tokens = max(0, int(prompt_tokens or 0))

    if not mc.enabled:
        return MigrationDecision(host=state.host, reason="disabled",
                                 detail="placement.migrate.enabled is false")
    if state.kind == "batch":
        # A batch TTL is too short to amortise a prefill, and nobody waits for
        # its prefix cache — the same rule the sweep applies.
        return MigrationDecision(host=state.host, reason="batch_no_rebind",
                                 detail="batch TTL too short to amortise a prefill")
    if max_moves_per_hour and moves_last_hour >= max_moves_per_hour:
        return MigrationDecision(host=state.host, reason="budget",
                                 priced={"moves_last_hour": float(moves_last_hour)},
                                 detail=f"{moves_last_hour}/{max_moves_per_hour} per hour")

    window = float(mc.window_seconds)
    # Mechanism (c): the pin. `pinned_until` is the explicit answer and wins; a
    # thread that has spent `max_moves_per_thread` moves inside a window that is
    # still running is pinned for the rest of *that* window, which the caller
    # then writes back (`priced["pin_until"]`). The count resets with the
    # window: two moves last Tuesday do not pin today.
    if now_s < float(state.pinned_until or 0.0):
        return MigrationDecision(host=state.host, reason="pinned",
                                 priced={"pinned_until": float(state.pinned_until)},
                                 detail=f"pinned for {state.pinned_until - now_s:.0f}s more")
    count = (int(state.move_count)
             if state.moved_at > 0 and (now_s - state.moved_at) < window else 0)
    if count >= mc.max_moves_per_thread:
        derived = state.moved_at + window
        return MigrationDecision(host=state.host, reason="pinned",
                                 priced={"pinned_until": derived,
                                         "move_count": float(count)},
                                 detail=f"{count} moves inside {window:.0f}s")

    src = fleet.hosts.get(state.host)
    if src is None:
        return MigrationDecision(host=state.host, reason="no_curve",
                                 detail=f"host {state.host!r} not in the fleet view")

    turns_left, interval = _turns_left(state, now_s)
    band_s, band_note = _band_seconds(tuple(fleet.delta_history or ()),
                                      mc.band_samples, rb.min_gain_seconds)
    cooldown = float(rb.per_thread_cooldown_seconds)
    # Mechanism (b), the first half: was there a move recently, and does this
    # candidate undo it? Only a return is priced up — a move to a *third* host
    # inside the cooldown is refused outright, because it has no direction the
    # factor could weigh.
    recently_moved = state.moved_at > 0 and (now_s - state.moved_at) < cooldown

    shared: dict[str, float | str | None] = {
        "turns_left": float(turns_left),
        "interval_s": None if interval is None else round(interval, 1),
        "band": band_note,
        "band_s": round(band_s, 2),
        "safety_factor": rb.safety_factor,
        "samples": float(len(fleet.delta_history or ())),
    }

    best: tuple[float, str, dict] | None = None
    refusal: tuple[int, str, str | None, dict] | None = None
    for name, host in sorted(fleet.hosts.items()):
        if name == state.host:
            continue
        if not host.in_pool or not host.resident:
            continue
        if host.spill_threshold and host.inflight >= host.spill_threshold:
            continue
        if host.capacity and host.on_host >= host.capacity:
            continue
        if recently_moved and name != state.moved_from:
            reason, detail, priced = ("cooldown",
                                      f"moved {now_s - state.moved_at:.0f}s ago; "
                                      f"{name} is not where it came from", {})
        else:
            returning = bool(recently_moved and name == state.moved_from)
            reason, detail, priced = _price_move(
                src=src, dst=host, tokens=tokens, turns_left=turns_left,
                band_s=band_s, safety_factor=rb.safety_factor,
                return_factor=(mc.return_factor if returning else 1.0),
                ttl_remaining=state.ttl_remaining_s,
                assumed_completion_tokens=assumed_completion_tokens)
        if reason is None:
            if best is None or priced["delta_total"] > best[0]:
                best = (float(priced["delta_total"]), name, priced)
            continue
        rank = _REFUSAL_RANK.get(reason, 99)
        if refusal is None or rank < refusal[0]:
            refusal = (rank, reason, detail, priced)

    if best is not None:
        delta, name, priced = best
        priced = {**shared, **priced}
        # The move that spends the last of the budget pins the thread for the
        # rest of the window; the caller writes `pin_until` back onto the thread.
        if count + 1 >= mc.max_moves_per_thread:
            priced["pin_until"] = now_s + window
        return MigrationDecision(
            host=name, reason="moved", priced=priced,
            detail=(f"{state.host}->{name}: {turns_left} turns × "
                    f"{priced['gain_per_turn_s']:.2f}s = {priced['benefit_s']:.1f}s > "
                    f"{priced['threshold_s']:.1f}s (Δtotal {delta:+.1f} tok/s)"))

    if refusal is not None:
        _rank, reason, detail, priced = refusal
        return MigrationDecision(host=state.host, reason=reason,
                                 priced={**shared, **priced}, detail=detail)
    return MigrationDecision(host=state.host, reason="no_target",
                             priced=shared,
                             detail="no other host can take the thread")


def fleet_view(fleet: Fleet, cfg: Config, registry: ThreadRegistry, model: str, *,
               delta_history: tuple[float, ...] = ()) -> MigrateFleet:
    """Collect the numbers `decide_migration` needs — the decision's only seam.

    No clock is read and nothing is written: a live `Fleet` and a
    `ThreadRegistry` are read once, into plain values, so the decision never
    holds an object that could change under it between two lines. The gates a
    destination must pass to be a destination at all are `plan_rebind`'s — in
    the pool with identity verified, the model offered and **resident** (a cold
    load on top of a prefill never pays), a free slot, no spill — and a host
    that fails one stays in the view with `in_pool`/`resident` false, so the
    decision can name it instead of pretending it does not exist.

    `threads` is `effective_streams()` — the streams **running**, weighted by
    `registry.weighted_slots()`, not `registry.slots()`' bound threads
    (issue #218: an idle session priced as a running stream is what made every
    move look like a loss). It counts the arriving request at **every** host,
    because the view answers "what would this node run if the turn landed
    here"; `_price_move` subtracts that one from a destination to get `m`, and
    reads the source's count as `n` unchanged (the thread itself is already
    part of it).

    `ceiling_bytes` / `used_bytes` / `hard_threshold` are copied verbatim from
    the host's admission forecast (issue #246): the decision asks whether the
    node can hold the model, and it asks with the numbers `preload_forecast()`
    already uses, not with a second arithmetic of its own. `None` stays `None`
    — "not measured" is a state the view must not turn into a zero.
    """
    rb = cfg.placement.rebind
    decay = cfg.placement.thread_decay_seconds
    hosts: dict[str, MigrateHost] = {}
    for host in fleet.hosts:
        info = host.models.get(model)
        inflight = int(host.inflight or 0)
        weighted = registry.weighted_slots(host.cfg.name, model, decay)
        hosts[host.cfg.name] = MigrateHost(
            name=host.cfg.name,
            pp_tps=float(host.cfg.pp_tps or rb.default_pp_tps or 0.0),
            pp_source=("operator" if host.cfg.pp_tps
                       else ("default" if rb.default_pp_tps else None)),
            tg_tps=float((host.metrics.get(model) or {}).get("tg_tps") or 0.0),
            curve=dict(host.curve(model=model)),
            curve_weights=dict(host.curve_weights(model=model)),
            threads=effective_streams(inflight, weighted, arriving=1),
            on_host=registry.slots_on_host(host.cfg.name),
            capacity=int(host.cfg.max_threads or 0),
            inflight=int(host.inflight or 0),
            spill_threshold=int(host.cfg.spill_threshold or 0),
            in_pool=bool(host.cfg.enabled and host.in_pool and host.identity_ok
                         and host.model_available(model)),
            resident=bool(info is not None and info.loaded),
            ceiling_bytes=host.ceiling_bytes,
            used_bytes=host.used_bytes,
            hard_threshold=float(host.cfg.hard_threshold),
        )
    return MigrateFleet(hosts=hosts,
                        delta_history=tuple(float(x) for x in delta_history))
