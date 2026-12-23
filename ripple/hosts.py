"""Host resolution and live state (FA-21, layer B of §5.1).

A host is only considered resolved once its **identity** is confirmed: the
`node_id` from `GET /api/cluster/node_id` must match the configuration.
Reachability alone is not enough — addresses are not an identity marker (RB-9).
Slot counting and affinity hang off the `name`, never off the address.

Two things decide whether a host may carry traffic, and they are not the same
question:

* `in_pool` — the one placement predicate. Only `down` leaves the pool.
* `healthy` — the verdict of the *last* probe, kept because the operator asks for
  it, not because placement should act on a single sample.

A probe failure is therefore not automatically a verdict. A failure that proves
the node is gone (a refused connect, an unusable protocol, an identity mismatch)
drops the host at once; an ambiguous one (a read timeout, an answered but
unhealthy body) only counts toward `placement.flap_guard_failures`. The incident
of 14.11.2026 was a *read timeout* inside a 111 GB cold load: one such probe used
to make the host unusable for the request that came right after the load.
"""

from __future__ import annotations

import asyncio
import logging
import socket
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Sequence
from urllib.parse import urlparse

import httpx

from .backends import (Backend, CacheSettings, Capacity, Hardware, Health, ModelInfo,
                       OmlxBackend, OpenAICompatibleBackend, SchedulerLimits,
                       empty_hardware_dict, empty_scheduler_dict, probe_capabilities)
from .calibration import (Calibration, adopt as adopt_calibration, collisions,
                          estimate, load as load_calibration, save as save_calibration)
from .config import DEFAULT_MAX_INFLIGHT, Config, HostConfig, PlacementConfig
from .curve import SAMPLE_CAP, CurveStore, _utc_stamp
from .model_policy import HIDING_LEVELS, ModelPolicy
from .sizes import OffloadInfo, SizeEstimate, derive_resident_size
from .stats import (BUCKET_SECONDS, SERIES_BUCKETS, SERIES_WINDOW_SECONDS, Bucket,
                    Stats, bucket_index, node_series, series_entry, series_points)
from .utility import is_utility_type

log = logging.getLogger("ripple.hosts")

# The two phases a request is in (issue #18): between dispatch and the first
# token it is prefilling (`pp`), from the first token on it is generating
# (`tg`). `None` means nothing runs. The names are the ones `/healthz` carries
# and the ones the dashboard's CSS hangs its two animations on.
PHASE_PP = "pp"
PHASE_TG = "tg"

# The `engine_type` values oMLX uses for what is **not** a model but a builtin:
# a tool that is resident without occupying weights (MarkItDown, the document
# converter). Issue #118: the list is oMLX's own vocabulary, not a list of model
# ids — a hand-maintained id list is what once put `*-drafter` entries into
# client configs, and it would have to be edited on every rename. A builtin is
# always locked (see `ripple/proxy.py:_builtin`) and never unlockable.
VIRTUAL_ENGINES = frozenset({"markitdown"})

# Placeholder load rate: the worst slope measured on the AS-5 night run,
# 0.311 s per GB (docs/loading-state.md §3). It is the same for every host,
# which is wrong for a node whose storage path differs — the calibration engine
# (wave W3) replaces it with a per-node curve.
DEFAULT_LOAD_SECONDS_PER_GB = 0.311
# Too long is harmless (probes stay off a little longer), too short is not: the
# floor keeps a tiny model from getting an ETA that a real load always beats.
MIN_LOAD_ESTIMATE_SECONDS = 10.0

# The `source` values that mean **RIPPLE started this load**: `dispatch`
# (`ripple/proxy.py:4393`), `preload` (`ripple/hosts.py:3169`), `calibration`
# and `calibration_restore` (`ripple/calibration_api.py:857`, `:369`). Every
# other value is foreign by construction — `_note_external_load()` writes
# `omlx` for a load it only observed (`ripple/hosts.py:1685`). A value nobody
# here knows counts as foreign too, because the honest direction is "we did not
# start it": oMLX has an admin API of its own (issue #249), and a source string
# added there must never be mistaken for our own load.
RIPPLE_LOAD_SOURCES = frozenset({"dispatch", "preload", "calibration",
                                "calibration_restore"})

# How many clean buckets a concurrency level needs before it is a point of
# `rate_h(n)` (issue #80). Two buckets are a coincidence, one is an anecdote;
# the optimizer may only divide by a number that was measured more than once.
CURVE_MIN_BUCKETS = 3

# How often one (host, model) may file its ring curve into the persisted store
# (issue #210). The ring holds an hour of 5 s buckets; a level that moved inside
# a minute is not worth a write, and the store is one file for the whole fleet.
CURVE_FLUSH_SECONDS = 60.0

# A level is only rewritten when its rate moved more than this fraction. A
# stable curve is already on disk; rewriting the same number every minute is
# churn, and it would make the file's `measured_at` claim a freshness that the
# measurement does not have.
CURVE_FLUSH_MOVE = 0.02

# How many checkpoints of the tg time integral one model keeps (issue #332).
# A checkpoint is appended on every phase change, and the per-request sample
# channel reads a mark from the recent past (a non-streaming decode start is
# derived from its `generation_duration` or its prefill deadline). The deque is
# bounded so a long-running model cannot grow it without end.
TG_POINT_CAP = 512

# How old `metrics[model]["tg_tps"]` may be and still count as a measurement of
# the current 5 s bucket (issue #211). The EMA is fed once per request, at its
# completion, so a model that is decoding a 68-minute generation has a rate from
# the *last finished* request — or from before it started. Filing that as a live
# sample drew a curve level nobody measured, and since #210 that level was
# persisted with `source=live` and became the price of a move. `n` alone is
# still a sample; the rate is not.
RATE_MAX_AGE_SECONDS = 60.0

# How often a node's hardware is re-read (issue hw-card). It is a constant of the
# machine — a chip, its cores, its memory — so once at start-up is almost
# enough; the interval exists for the two cases that need a second look: a node
# that was unreachable when RIPPLE started, and a machine that was swapped
# without its name changing (the `owner_hash` in `/healthz` is what makes that
# visible). Ten minutes is far below "the operator notices" and far above the
# 10 s probe interval, so the two extra requests do not ride on every tick.
HARDWARE_REFRESH_SECONDS = 600.0

# How often a node's offload metadata is re-read (issue #318). `GET
# /admin/api/models` is ~105 KB on the M5 (measured 2026-12-21), so it must not
# ride the 10 s probe tick; the table bytes and the settings behind them change
# when the operator changes model settings, which a minute catches well enough.
OFFLOAD_REFRESH_SECONDS = 60.0

# Exception names that prove the node is gone. `Backend.health()` answers an
# exception as `Health(healthy=False, error="<ExceptionName>: …")`, so the class
# name in that string is the only trace of what happened — backends.py belongs to
# another wave. Everything not listed here is soft by default: a failure we do not
# recognise is not evidence that the machine is gone.
_HARD_PROBE_FAILURES = frozenset({
    "ConnectError",          # connection refused / unreachable
    "ConnectTimeout",        # TCP handshake never completed
    "UnsupportedProtocol",   # the address is not an HTTP endpoint at all
    "OSError",               # socket-level failure below httpx
})


def _hard_failure(health: Health) -> bool:
    """Does this failed probe prove the node is gone (drop it now)?"""
    name = (health.error or "").split(":", 1)[0].strip()
    return name in _HARD_PROBE_FAILURES


def _model_list_error(exc: Exception) -> str:
    """Why a model list could not be read, short enough for a 503 message.

    `str(HTTPStatusError)` carries the whole request URL; the status and its
    reason phrase are the part an operator can act on — "401 Unauthorized" says
    the key is wrong, the URL only says which node.
    """
    if isinstance(exc, httpx.HTTPStatusError):
        phrase = exc.response.reason_phrase or ""
        return f"{exc.response.status_code} {phrase}".strip()
    return f"{type(exc).__name__}: {exc}"


def epoch_seconds(value: object, now: float, horizon: float) -> float | None:
    """oMLX's `loading_started_at` as a usable epoch, or None.

    Measured live on 15.11.2026 on beta: oMLX reports a **monotonic clock
    value** there (158021.3 s after boot), not a Unix timestamp, and the value
    does not change while a load runs. Read as epoch it is ~57 years in the past,
    which clamps every ETA to the floor and would make a calibration store a
    sample of 1.8 billion seconds.

    So the field is used only when it looks like an epoch — within `horizon`
    seconds of now. Otherwise the caller falls back to its own clock, which is
    the honest thing: our observation is at most one probe interval late, and the
    ceiling covers the rest.
    """
    try:
        candidate = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    age = now - candidate
    if age < -60.0 or age > max(60.0, float(horizon)):
        return None
    return candidate


def _local_source_ip(host: str, port: int) -> str | None:
    """Which local address is used to reach `host`? Plain UDP connect, no
    packet is sent."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(0.5)
            s.connect((host, port))
            return s.getsockname()[0]
    except OSError:
        return None


def _same_24(a: str, b: str) -> bool:
    return a.rsplit(".", 1)[0] == b.rsplit(".", 1)[0]


def _directly_connected(address: str) -> bool:
    """Is the target address on one of our own interfaces? Heuristic via the
    source address: same /24 as the address we use to reach it."""
    parsed = urlparse(address)
    host = parsed.hostname or ""
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if host in ("localhost", "127.0.0.1", "::1"):
        return True
    try:
        socket.inet_aton(host)
    except OSError:
        try:
            host = socket.gethostbyname(host)
        except OSError:
            return False
    src = _local_source_ip(host, port)
    if not src:
        return False
    return _same_24(src, host)


def ordered_addresses(addresses: Sequence[str]) -> list[str]:
    """The probing order (FA-21 rule 1): on-link addresses first, config order kept.

    One definition, because two orders would mean two answers: the proxy resolves
    the address it will use through this, and `ripple doctor` reports the site of
    that same address (issue #67).
    """
    direct = [a for a in addresses if _directly_connected(a)]
    rest = [a for a in addresses if a not in direct]
    return direct + rest


@dataclass
class SeriesRing:
    """The tachograph's memory: 5 s buckets per (host, model), 720 of them.

    In memory only — a restart clears it, and that is the contract, not an
    oversight: the chart is a view of the recent past, the ledger keeps what
    matters for billing (issue #83). Oldest falls out; nothing grows.

    `Bucket` (in `stats.py`) does the averaging inside one bucket, so two
    samples 2 s apart are a mean and not "whatever came last". A bucket that
    never got a sample is simply absent here and becomes `null` in the digest —
    the gap the renderer breaks the line at.
    """

    bucket_s: int = BUCKET_SECONDS
    buckets: int = SERIES_BUCKETS
    _by_model: dict[str, deque[Bucket]] = field(default_factory=dict, repr=False)
    # The wall-clock time of the newest sample that was *kept* (issue #237). One
    # float for the whole ring, because "how old is the newest measurement" is a
    # question about the node, not about a model — the aggregate's `age_s` reads
    # it. `max()` on write, so a wall clock that steps back cannot shorten an age.
    last_at: float | None = None

    def add(self, model: str, n: float, rate: float | None, *,
            held: bool = False, now: float | None = None) -> None:
        """Fold one sample into the bucket `now` falls in.

        `rate=None` is a sample that measured no rate (nothing ran); `Bucket.add`
        keeps it out of the rate mean instead of reading it as 0 tok/s.

        `held=True` is a rate the sampler carried over from an earlier
        measurement while a stream is still running (issue #219). It is a real
        number and belongs in the bucket, but the bucket remembers that it was
        not measured here — see `Bucket.held`.
        """
        moment = time.time() if now is None else float(now)
        index = bucket_index(moment, self.bucket_s)
        ring = self._by_model.get(model)
        if ring is None:
            ring = deque(maxlen=self.buckets)
            self._by_model[model] = ring
        last = ring[-1] if ring else None
        if last is not None and index < last.index:
            # The wall clock stepped back (an NTP correction). Folding the sample
            # into a bucket that is already closed would put a later measurement
            # before an earlier one; the sample is dropped and said out loud once.
            log.debug("series_clock_back host_model=%s index=%d last=%d",
                      model, index, last.index)
            return
        # The sample is kept — folded into the open bucket or opening a new one.
        # Recorded before the write so a same-bucket fold moves it too; a dropped
        # sample above must not, and `max()` keeps a stepped-back clock honest.
        self.last_at = moment if self.last_at is None else max(self.last_at, moment)
        if last is not None and last.index == index:
            last.add(n, rate, held=held)
            return
        ring.append(Bucket(index=index).add(n, rate, held=held))

    def window_of(self, window_s: float | None = None) -> int:
        """The window the digest covers, in seconds — the same clamp `digest` applies.

        Exposed because a caller that builds an aggregate over the digest has to
        state the window the arrays actually cover: `?window=100000` over a ring
        that holds 3 600 s must not claim 100 000. The empty ring has a window
        too, which is why this is a method and not a read of the last entry.
        """
        window = SERIES_WINDOW_SECONDS if window_s is None else window_s
        return min(series_points(window, self.bucket_s), self.buckets) * self.bucket_s

    def digest(self, window_s: float = SERIES_WINDOW_SECONDS, *,
               now: float | None = None) -> list[dict]:
        """The served window, oldest first — one entry per model with samples.

        Only the window, never the ring: 180 points by default against 720 held,
        because `/healthz` is polled every 2 s and the payload has to stay small.
        A model with no bucket inside the window gets **no entry at all** — an
        all-`null` line is noise, not information. Buckets older than the ring
        are pruned here as well, so the dict cannot keep a model that stopped
        running for ever.
        """
        moment = time.time() if now is None else float(now)
        window = self.window_of(window_s)
        points = window // self.bucket_s
        end = bucket_index(moment, self.bucket_s)
        start = end - points + 1
        ring_start = end - self.buckets + 1
        entries: list[dict] = []
        for model in sorted(self._by_model):
            ring = self._by_model[model]
            while ring and ring[0].index < ring_start:
                ring.popleft()
            if not ring:
                del self._by_model[model]
                continue
            if ring[-1].index < start:
                continue
            filled = {bucket.index: bucket for bucket in ring if bucket.index >= start}
            counts: list = []
            rates: list = []
            helds: list = []
            for index in range(start, end + 1):
                bucket = filled.get(index)
                counts.append(None if bucket is None else bucket.n)
                rates.append(None if bucket is None else bucket.rate)
                helds.append(False if bucket is None else bucket.held)
            entries.append(series_entry(model, counts, rates, held=helds,
                                        bucket_s=self.bucket_s,
                                        window_s=window))
        return entries

    def models(self) -> list[str]:
        """The models the ring currently holds a bucket for (oldest name first)."""
        return sorted(self._by_model)

    def points(self, window_s: float = SERIES_WINDOW_SECONDS, *,
               now: float | None = None) -> list[tuple[str, float, float]]:
        """Every bucket inside the window that measured a rate: `(model, n, rate)`.

        The read side of the ring for everything that is **not** the chart: the
        concurrency curve (issue #80) and the relative load are computed from
        these, so neither has to know how the ring is stored. A bucket without a
        rate is not in here — `n` alone says nothing about `rate_h(n)`, and a
        made-up zero would be a point in its own right.

        A **held** bucket is not in here either (issue #219): its rate was
        carried over from an earlier measurement because the only request on the
        model is still decoding, so it is not a measurement of this level. The
        chart draws it (that is what holding is for), the curve does not — the
        curve is the price of a move and must stay what was measured (#211).

        Read-only on purpose: the pruning that `digest()` does belongs to the
        payload path, and a measurement query must not shrink the ring.
        """
        return [(model, n, rate)
                for model, n, rate, _index in self.points_since(window_s, now=now)]

    def points_since(self, window_s: float = SERIES_WINDOW_SECONDS, *,
                     now: float | None = None
                     ) -> list[tuple[str, float, float, int]]:
        """`points()` with the bucket index — for the incremental curve flush.

        The flush submits only buckets it has not submitted before (issue #330),
        so it needs to know which 5 s bucket each row belongs to. One definition
        of a clean, rate-carrying, non-held bucket serves both readers.
        """
        moment = time.time() if now is None else float(now)
        count = min(series_points(window_s, self.bucket_s), self.buckets)
        end = bucket_index(moment, self.bucket_s)
        start = end - count + 1
        rows: list[tuple[str, float, float, int]] = []
        for model in sorted(self._by_model):
            for bucket in self._by_model[model]:
                if bucket.index < start or bucket.index > end:
                    continue
                rate = bucket.rate
                if rate is None or bucket.held:
                    continue
                rows.append((model, bucket.n, rate, bucket.index))
        return rows


@dataclass
class MemberState:
    """One machine of a cluster host (issue #194) — one declared address.

    A cluster host is *one* logical node that happens to answer on several
    machines, so the host keeps its single verdict, its single slot account and
    its single capacity, and this is the per-machine detail beside it: who
    answered, whether that was the id the configuration declared for it, whether
    it is reachable, and whether it says it runs a distributed engine.

    The declaration is the contract, the answer is the evidence. `node_id` is
    what the operator wrote for this address (`cfg.member_ids[address]`, falling
    back to the host's own `node_id`); `node_id_seen` is what the machine
    actually said. They may differ only in a mismatch, which is exactly what
    `identity_ok = False` and `last_error` report — never silently.

    `distributed` holds the models this member reports as a distributed engine,
    i.e. the models it coordinates (`ModelInfo.distributed` is a coordinator
    statement, a worker reports `false`). It is a set and not a flag because a
    deployment record exists per model, and it is the first evidence
    `HostRuntime.serving_member` uses to decide which machine is the one to
    talk to.
    """

    address: str
    node_id: str | None
    node_id_seen: str | None = None
    identity_ok: bool = True
    reachable: bool = False
    last_error: str | None = None
    distributed: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class _LoadForecast:
    """One answer from `HostRuntime._forecast`: what a load costs here.

    The single arithmetic behind both projections (issue #251). `evicts` is the
    LRU list the load would displace (empty when nothing has to go), `refusal`
    is the sentence the dashboard and the log show when the load cannot be
    made, and `unknown` says the question was not answered at all — no ceiling,
    guard off, no resident size, or a cluster engine whose shard is not a
    model size. `unknown` is what `preload_forecast()` collapses into
    `([], None)` and what `loadable()` reports as `None`: today both "it fits"
    and "nobody asked" look identical through the tuple, and
    `docs/routing-state.md:107` is explicit that guard off means the question
    is **unanswered**, not "yes".

    `refusal` and `unknown` are not exclusive: a cluster engine carries its
    sentence *and* is unknown here, because "would it fit without evicting
    anything" is not a question one machine's ceiling can answer for a shard.
    """

    evicts: list[str] = field(default_factory=list)
    refusal: str | None = None
    unknown: bool = False


@dataclass
class HostRuntime:
    cfg: HostConfig
    client: httpx.AsyncClient
    backend: Backend | None = None
    resolved_address: str | None = None
    resolved_at: float | None = None
    healthy: bool = False
    status: str = "unknown"          # unknown | healthy | loading | degraded | down
    last_seen: float | None = None
    last_error: str | None = None
    consecutive_failures: int = 0
    node_id_seen: str | None = None
    #: Which **machine** this is (issue #284): the `owner_hash` from
    #: `/admin/api/device-info`, a hardware fingerprint with no version and no
    #: install id in it. Kept apart from `node_id_seen` on purpose — that one is
    #: the *cluster's* id, and it is what a declared `node_id:` is compared
    #: against (`_declared_id`) and what picks the coordinator. Answering the hash
    #: from `identity()` would turn every host that declares a `node_id:` into an
    #: `identity_mismatch` and stop the coordinator from ever matching. This one
    #: is what RB-9 needs and what the calibration is keyed by, and it is
    #: reachable without the cluster feature. `None` while unknown; a failed read
    #: never clears it, because a 401 is not a different machine.
    identity_seen: str | None = None
    version: str | None = None
    #: What machine this is (issue hw-card): chip, variant, GPU cores, memory and
    #: the slope its own measurements produced. None until the node answered —
    #: an older oMLX without `/admin/api/device-info` never does, and the card
    #: then shows `—` rather than a guess. Re-read on the healthy transition and
    #: every `HARDWARE_REFRESH_SECONDS`, never on every poll: hardware changes
    #: when someone swaps a machine, not between two probes.
    hardware: Hardware | None = None
    #: When `hardware` was last *asked* for (a failed ask counts: a node without
    #: the admin route must not be re-asked on every tick either).
    hardware_at: float | None = None
    #: Per-model SSD-offload facts from `/admin/api/models` (issue #318): the
    #: table bytes, forced/requested flags and settings that decide the planned
    #: resident size. Refreshed on `_relearn()` and every
    #: `OFFLOAD_REFRESH_SECONDS`, never on every tick: the list is ~105 KB on
    #: the M5 and its numbers change when the operator changes model settings.
    #: A failed read keeps this map (the last known plan) and sets
    #: `offload_state = "unavailable"`.
    offload_info: dict[str, OffloadInfo] = field(default_factory=dict)
    #: `available` (list read, offload fields present), `absent` (list read, no
    #: offload fields — an older oMLX) or `unavailable` (401/timeout/404).
    offload_state: str = "unavailable"
    #: When `offload_info` was last *asked* for; a failed ask counts, so a node
    #: without the route is not re-asked on every tick.
    offload_at: float | None = None
    #: What the node's **own** scheduler admits (issue omlx-limits): its
    #: `max_concurrent_requests` — the admission cap in effect unless the file
    #: overrides it — and its `embedding_batch_size`, which `/healthz` publishes
    #: so a client can respect it. `None` until the node answered; a node that
    #: never answers (an older oMLX, a foreign backend) leaves it `None` and
    #: `max_inflight` falls back to `DEFAULT_MAX_INFLIGHT`. Re-read on **every**
    #: healthy tick, unlike the machine: this is an operator knob and a change has
    #: to apply on the next probe, not after a restart.
    limits: SchedulerLimits | None = None
    #: What the node's **cache** is (issue #286): `enabled`, hot cache size and
    #: SSD cache size/dir from the `cache` block of the same
    #: `/admin/api/global-settings` answer. A property of the machine, not of a
    #: model — read on every healthy tick beside `limits`, never on the slow
    #: hardware interval. `None` until the node answered; an absent `enabled`
    #: stays `None`, never `False`.
    cache: CacheSettings | None = None
    ceiling_bytes: int | None = None
    used_bytes: int | None = None
    # Consecutive answers that said 0 bytes while `used_bytes` holds a non-zero
    # value. See `_apply_used_bytes()`.
    used_bytes_zero_ticks: int = 0
    guard_enabled: bool = False
    models: dict[str, ModelInfo] = field(default_factory=dict)
    # What `/v1/models` said each id is (`model_type`: `llm`, `embedding`,
    # `vlm`…), captured from the list `probe_capabilities()` already reads.
    # `models` is replaced by the `/v1/models/status` answer on every probe, and
    # that endpoint does not carry the field — without this map the type would
    # be lost the moment a model is resident (issue #193). Rewritten on every
    # probe; an absent id means the node did not say.
    listed_types: dict[str, str] = field(default_factory=dict)
    # When `models` was last read from the node, and why the last attempt failed
    # (issue #53). An empty `models` alone cannot tell "the node does not carry
    # the model" from "the node never told us": the first is a permanent 404 for
    # the client, the second an operator problem that has to read as a
    # retryable 503. See `model_list_unreadable`.
    models_read_at: float | None = None
    models_error: str | None = None
    # The next healthy verdict owes a re-read of everything the node says —
    # version, model list, capabilities, memory (issue #86). Set on the
    # transition, cleared by `_relearn()`; never set by a steady state, so a node
    # that stays healthy is not re-read on every poll.
    relearn_due: bool = True
    rtt_ms: float | None = None
    inflight: int = 0
    #: The same count for utility traffic — embeddings and reranks (issue #193).
    #: Two counters, not one: `inflight` is what a conversation competes for, and
    #: a bulk ingest filling it is the 503 the split budget exists to stop. Kept
    #: beside `inflight` because `acquire()`/`release()` move one or the other,
    #: never both.
    inflight_utility: int = 0
    requests_total: int = 0
    errors_total: int = 0
    http_507_total: int = 0
    capability_notes: list[str] = field(default_factory=list)
    # The capability set this node reported the last time it was asked, or None
    # while it has never answered. The comparison for a change runs against this
    # and not against `self.capabilities`: `resolve()` swaps the backend object,
    # so the set the old one held is gone by the time the new one answered
    # (issue #88).
    capabilities_seen: frozenset[str] | None = None
    # The fleet this node is a member of, if any. `Fleet.capabilities` is the
    # intersection over all nodes, and a node that re-reads its own set is the
    # only one that knows it changed — so it tells the fleet instead of the
    # fleet asking every node on every poll (issue #88). None keeps a bare host
    # constructible in a test and outside a fleet.
    fleet: "Fleet | None" = None
    metrics: dict[str, dict[str, float]] = field(default_factory=dict)
    addr_switches: int = 0
    identity_ok: bool = True
    #: The machines of a cluster host (issue #194), one entry per declared
    #: address in **config order**; empty for a single-machine host, which is
    #: what keeps its behaviour byte-identical to before. Filled by `resolve()`
    #: from the identity probes it runs anyway, and refreshed on every probe
    #: tick (`_refresh_members`).
    members: list[MemberState] = field(default_factory=list)
    #: The backend object per member address. Kept so that adopting another
    #: member as the serving one hands over the object the identity probe
    #: already built — a fresh one would start with an empty capability set and
    #: answer "can do nothing" for one tick (the same window `#190` closed).
    _backends: dict[str, Backend] = field(default_factory=dict, repr=False)
    # The two knobs the state machine needs from the config (ceiling, flap
    # guard). A default instance keeps a host constructible in a test without a
    # Fleet.
    placement: PlacementConfig = field(default_factory=PlacementConfig)
    # The fleet's counters (`probes_skipped`). Optional for the same reason.
    stats: Stats | None = None
    # This node's measured load curve (docs/loading-state.md §6.5). None keeps the
    # placeholder slope, which is what a bare host in a test wants.
    calibration: Calibration | None = None
    # The load this host is running, if RIPPLE caused it:
    # {"model", "size_gb", "started_at", "eta_seconds", "source"}.
    loading: dict | None = None
    # The preload pass this host owes (issue #119): a locked or pinned model is
    # loaded without a request having to arrive first, once per healthy
    # transition. Set on the transition, on the end of a maintenance window and
    # at start-up; cleared by the tick that schedules the pass. A *failed*
    # preload is a recorded state (`preloads`) and not a new flag — there is no
    # retry loop, so a pin that cannot fit is reported once per transition.
    preload_due: bool = True
    # The last preload attempt per model (issue #119):
    # {model: {"model", "state", "reason", "size_gb", "started_at",
    #          "finished_at", "displaced", "evicts", "by"}}.
    # `state` is `loading`, `loaded` or `failed`; `reason` is the operator's
    # sentence for a failure ("does not fit: …"), None otherwise.
    preloads: dict[str, dict] = field(default_factory=dict)
    # Models that left this node without RIPPLE unloading them: {model: {"by",
    # "at", "reason"}}. Kept until the model is resident again, so the node's
    # model view can say why it is gone instead of just showing it cold.
    #
    # Two shapes, one reader. A preload of ours (`#119`) writes `by=<model>`,
    # `reason="preload"`; a disappearance nobody here caused (`#247`: oMLX's
    # prefill guard, the oMLX UI, a client on :8000) writes `by=None`,
    # `source="external"` and, when the node said one, `reason=<its sentence>`.
    displaced: dict[str, dict] = field(default_factory=dict)
    # Operator-declared maintenance window (`ripple/maintenance.py`), or None.
    # Not a health verdict: `status` keeps saying what the probes saw, and only
    # `in_pool` and the reporting `state` change.
    maintenance: dict | None = None
    # The fleet's model policy (`ripple/model_policy.py`). The same store object
    # is shared by every host, so a change through the admin endpoints is in
    # force on the next request without an apply step. None keeps a bare host in
    # a test constructible — and then nothing is switched off.
    policy: ModelPolicy | None = None
    # Requests in flight per model, split into the phase they are in (issue #18).
    # `{"pp": n, "tg": n}` — counts, not flags: two conversations can prefill the
    # same model at once, and the phase is over only when the last one left it.
    # An entry disappears when both counts are 0, so this never grows with every
    # model the node has ever served.
    phases: dict[str, dict[str, int]] = field(default_factory=dict)
    # Every model this host has run (issue #237). Filled in `begin_phase`, never
    # pruned: a model the host ran once is a model *of this host*, and the
    # sampler needs it after `phases` and `metrics` have both forgotten it — a
    # first request that failed before reporting a rate would otherwise leave its
    # last bucket `n > 0, total = None` for the whole window, and the card would
    # read "working" on an idle node. Sampling it at `n = 0` costs one addition.
    _seen: set[str] = field(default_factory=set, repr=False)
    # Models this host took a *utility* request for (`/v1/embeddings`,
    # `/v1/rerank`), noted at the dispatch site by the proxy (issue #237). The
    # second source beside the model type: the dispatcher classifies by path or
    # type, and an empty type is not utility — so the type alone cannot say.
    _utility_models: set[str] = field(default_factory=set, repr=False)
    # When each still-prefilling request stops being a prefill (issue #211): one
    # monotonic deadline per `pp` request that was dispatched with an estimate
    # (`begin_phase(model, prefill_seconds)`). Counts alone cannot say this — a
    # request that never reports a first token stays `pp` in `phases` until it
    # ends, and a 68-minute generation would blink yellow for an hour. The list
    # is kept exactly as long as the requests it describes: `note_first_token`
    # and `end_phase` each drop one, and the entry goes with the last one.
    _prefill_deadlines: dict[str, list[float]] = field(default_factory=dict, repr=False)
    # How often a model's phase changed on this node (idle→pp, pp→tg, tg→idle).
    # Cheap (one comparison per transition) and the only way to see from outside
    # whether the dots are actually moving or the state got stuck.
    phase_switches: int = 0
    # A removal (or a disable) that stopped new traffic and is waiting for
    # `inflight` to reach 0 (issue #70). Not a health state and not a maintenance
    # window: the node is leaving, and the countdown is the operator's to watch.
    # While it is set the host is out of the pool, so placement already sends
    # elsewhere — that is what makes the wait finite.
    draining: bool = False
    drain_started_at: float | None = None
    drain_deadline: float | None = None
    # The tachograph (issue #83): 5 s buckets of `(n, rate)` per model, one hour
    # deep, in memory only. Filled by `_sample_series()` on every refresh tick —
    # no second loop and no extra request to the node, because both numbers are
    # already in RIPPLE's own bookkeeping.
    series_ring: SeriesRing = field(default_factory=SeriesRing)
    # The fleet's persisted curve (`ripple/curve.py`, issue #210): what the ring
    # above measured before the last restart. One store for the whole fleet — the
    # file is one document, and two writers would each drop the other's nodes —
    # so this is a shared reference and not a per-host copy. None keeps a bare
    # host in a test constructible, and then the curve is the ring's alone.
    curve_store: CurveStore | None = None
    # When the ring curve of each model was last filed into the store, read on
    # the monotonic clock. Per model, because a node that runs two models
    # measures two curves and they move independently.
    _curve_flushed: dict[str, float] = field(default_factory=dict, repr=False)
    # The newest ring bucket index already submitted to the store, per model
    # (issue #330). `_flush_curve` used to re-submit the whole 900 s ring every
    # minute, so the same 5 s buckets were counted again and again; the index
    # makes the flush incremental.
    _curve_submitted: dict[str, int] = field(default_factory=dict, repr=False)
    # The tg time integral per model (issue #332): ∫ tg_eff dt on the monotonic
    # clock, where `tg_eff` is the `tg` count plus the `pp` requests whose
    # prefill estimate has already passed (the non-streaming promotion, #211).
    # Advanced whenever the phase bookkeeping changes; a per-request sample
    # reads it at decode start and at completion. `_tg_points` keeps a bounded
    # checkpoint history so a non-streaming decode start — derived after the
    # fact from `generation_duration` or the prefill deadline — can be read.
    _tg_integral: dict[str, float] = field(default_factory=dict, repr=False)
    _tg_integral_at: dict[str, float] = field(default_factory=dict, repr=False)
    _tg_points: dict[str, deque] = field(default_factory=dict, repr=False)
    # Per-request curve samples (issue #332): `(at, level, rate, seq)` per
    # model, appended at request completion when the decode rate is known. The
    # `n` is the mean in-flight `tg` count over that request's decode interval,
    # rounded to the integer level the curve is keyed by. Bounded by
    # `SAMPLE_CAP`; `_request_submitted` tracks the newest sequence number the
    # store has seen so the flush stays incremental.
    request_samples: dict[str, deque] = field(default_factory=dict, repr=False)
    _request_seq: dict[str, int] = field(default_factory=dict, repr=False)
    _request_submitted: dict[str, int] = field(default_factory=dict, repr=False)
    # The clock seam for that throttle — `time.monotonic`, never `time.time`: a
    # wall-clock step (NTP) must not silence the flush for an hour.
    monotonic: Any = time.monotonic

    # -- placement predicate ------------------------------------------------
    @property
    def in_pool(self) -> bool:
        """May placement hand this host a request? (contract §3.2)

        `down` is the only *health* state that says no. `degraded` means "the last
        probe failed, but not often enough to give up on the host", and `loading`
        is not a health verdict at all — a loading host keeps its last known health
        and stays in the pool by design. `unknown` is a host that was never
        resolved and has no backend to talk to.

        A maintenance window says no for a different reason: the operator took the
        node out (an update, a reboot). Running requests are unaffected; a bound
        thread falls back to the other host through the FA-11 path, because a host
        outside the pool is exactly what that path is for.

        A draining host (issue #70) says no for the same reason and with the same
        consequence — that is the whole mechanism of a drain: new work goes
        elsewhere while the running requests finish, so `inflight` can reach 0.
        A disabled host says no because the operator turned it off, whether or
        not it is still in the fleet list.
        """
        return (self.maintenance is None and not self.draining and self.cfg.enabled
                and self.status in ("healthy", "loading", "degraded"))

    # -- capabilities ------------------------------------------------------
    @property
    def capabilities(self) -> frozenset[str]:
        return self.backend.capabilities if self.backend else frozenset()

    def has(self, capability: str) -> bool:
        return capability in self.capabilities

    # -- address order (FA-21 rule 1) --------------------------------------
    def ordered_addresses(self) -> list[str]:
        return ordered_addresses(self.cfg.addresses)

    def _make_backend(self, address: str) -> Backend:
        if self.cfg.backend == "openai_compatible":
            return OpenAICompatibleBackend(address, self.cfg.api_key, client=self.client)
        return OmlxBackend(address, self.cfg.api_key, client=self.client)

    # -- cluster (issue #194) ----------------------------------------------
    def _declared_id(self, address: str) -> str | None:
        """Which `node_id` the configuration expects from this address.

        A cluster declares one id per member (`cfg.member_ids`), because the
        second Mac answers with its own id and not the coordinator's. Everywhere
        else there is one machine behind the address list, so the host's own
        `node_id` is the only declaration there is — and `member_ids` is empty
        for such a host, which keeps the answer byte-identical to before.
        """
        return self.cfg.member_ids.get(address) or self.cfg.node_id

    @property
    def serving_member(self) -> MemberState | None:
        """The one member that may carry this host's traffic (issue #194).

        Three rules, in this order, and each of them is evidence and not a
        preference:

        1. the member that reports a distributed engine — the deployment record
           lives only on rank 0, so `distributed` names the coordinator;
        2. the member whose `node_id_seen` is the declared coordinator
           (`cfg.node_id`) — the configuration's own claim, used before a
           deployment is visible at all;
        3. the first reachable member, which is only reached when neither the
           node nor the declaration says anything (a plain host list that was
           declared as a cluster).

        A member with a broken identity is never a candidate: it answered with
        an id no declaration covers, so nothing it says can be trusted to be
        about this host.

        **This is the whole safety property of the step.** A worker's own
        `:8000` server would load the *whole* checkpoint if a request reached
        it, so there is exactly one serving member and it does not move because
        another member happens to answer — `resolve()` and `_refresh_once()`
        hand the host's verdict and capacity to this member and to nobody else.
        """
        candidates = [m for m in self.members if m.identity_ok]
        for member in candidates:
            if member.distributed:
                return member
        if self.cfg.node_id:
            for member in candidates:
                if member.node_id_seen == self.cfg.node_id:
                    return member
        for member in candidates:
            if member.reachable:
                return member
        return None

    @property
    def world_size(self) -> int | None:
        """How many machines oMLX says the deployment runs on — context, not capacity.

        Read from the serving member's own `cluster` records, never summed or
        guessed: it is the number the dashboard shows beside a cluster row so
        that "one node" does not hide "two machines". None when nothing is
        distributed — a host that is merely declared as a cluster runs whole
        models like any other.
        """
        serving = self.serving_member
        if serving is None:
            return None
        sizes: list[int] = []
        for model in serving.distributed:
            info = self.models.get(model)
            record = info.cluster if info is not None else None
            size = record.get("world_size") if isinstance(record, dict) else None
            if isinstance(size, int):
                sizes.append(size)
        return max(sizes) if sizes else None

    def _note_members(self, answers: dict[str, tuple[Backend, str | None, str | None]]) -> None:
        """Fold one round of identity probes into the member rows.

        `answers` is address → `(backend, node_id, error)` exactly as
        `_identity_probe()` returned it, so this is the same evidence the
        single-machine walk uses — only kept per address instead of collapsed
        into one verdict.

        A failed answer is *not* evidence that the member changed its id or lost
        its deployment: `node_id_seen` and `distributed` keep their last known
        value, and only `reachable`/`last_error` follow the failure. Clearing
        them would make an unreachable coordinator look like "no coordinator
        here" and hand the host to the next member — the exact failover this
        step exists to prevent.
        """
        by_address = {m.address: m for m in self.members}
        for address in self.cfg.addresses:
            member = by_address.get(address)
            if member is None:
                member = MemberState(address=address, node_id=self._declared_id(address))
                self.members.append(member)
                by_address[address] = member
            backend, nid, error = answers.get(address, (None, None, None))
            if backend is not None:
                self._backends[address] = backend
            if error is None:
                member.reachable = True
                member.identity_ok = True
                member.last_error = None
                if nid:
                    member.node_id_seen = nid
                continue
            member.reachable = False
            member.last_error = error
            # Only a *wrong* id is an identity failure. A refused connect says
            # nothing about who the machine is, and the host keeps the benefit
            # of the doubt the same way it always has.
            member.identity_ok = not error.startswith("identity_mismatch")

    def _note_member_distributed(self) -> None:
        """Record which models the serving member reports as distributed engines.

        Free: `self.models` is the residency answer the probe tick already read
        from that member, and `distributed` is a field of it. A read that failed
        leaves `self.models` as it was, and the last known answer stands — a
        failed read is not evidence that a deployment ended.
        """
        serving = self.serving_member
        if serving is None:
            return
        serving.distributed = {mid for mid, info in self.models.items() if info.distributed}

    async def _refresh_members(self) -> None:
        """Refresh reachability and the deployment record of every other member.

        The serving member's numbers come from the host's own probe in the same
        tick (`self.models`, `_apply_health`), so it is skipped here. Every other
        member costs one identity request and one residency read: two requests
        per machine per interval, which is what makes the `members` row in
        `/healthz` a statement about now instead of about the last resolve.

        Both phases are gathered for the same reason `resolve()` gathers them
        (issue #117): a blackholed address costs its whole connect timeout, and
        a member list walked one by one would hold the tick for the sum of them.
        """
        serving = self.serving_member
        others = [m for m in self.members
                  if serving is None or m.address != serving.address]
        if not others:
            return
        answers = await asyncio.gather(*(self._identity_probe(m.address) for m in others))
        readable: list[tuple[MemberState, Backend]] = []
        for member, (backend, nid, error) in zip(others, answers):
            self._backends[member.address] = backend
            if error is not None:
                member.reachable = False
                member.last_error = error
                member.identity_ok = not error.startswith("identity_mismatch")
                continue
            member.reachable = True
            member.last_error = None
            member.identity_ok = True
            if nid:
                member.node_id_seen = nid
            readable.append((member, backend))
        if not readable:
            return
        residencies = await asyncio.gather(
            *(backend.residency() for _, backend in readable),
            return_exceptions=True)
        for (member, _), residency in zip(readable, residencies):
            # A failed read is not an answer: the last known deployment record
            # stands, because "unreadable" is not "no longer distributed".
            if isinstance(residency, dict):
                member.distributed = {mid for mid, info in residency.items()
                                      if info.distributed}

    async def _adopt_serving_member(self) -> None:
        """Point the host at the member that serves — and never at another one.

        Called from the probe tick after the members were refreshed. A switch
        happens only when the evidence moved the role (a deployment appeared on
        another member, or the declared coordinator came back), never because
        the current one stopped answering: the health verdict of an unreachable
        serving member is `degraded`/`down` through the existing flap guard, and
        that is the honest answer. A worker would answer a request by loading
        the whole checkpoint, which is worse than an outage.
        """
        serving = self.serving_member
        if serving is None:
            return
        if serving.address == self.resolved_address and self.backend is not None:
            self.node_id_seen = serving.node_id_seen or self.node_id_seen
            return
        if self.loading is not None:
            # A load is running on the member we talk to; swapping the address
            # under it would leave a load nobody polls. The next tick retries.
            return
        backend = self._backends.get(serving.address) or self._make_backend(serving.address)
        self._backends[serving.address] = backend
        old = self.resolved_address
        self.backend = backend
        self.resolved_address = serving.address
        self.resolved_at = time.time()
        self.node_id_seen = serving.node_id_seen
        if old and old != serving.address:
            self.addr_switches += 1
            log.warning("serving_member host=%s old=%s new=%s node_id=%s",
                        self.cfg.name, old, serving.address, serving.node_id_seen)
        # The new address is a different machine: its version, model list,
        # capabilities and memory are not the ones the old member answered.
        self.relearn_due = True
        if old and old != serving.address:
            # Nor is its chip (issue hw-card) — the re-read below asks the new
            # member for its own, and a member that does not answer leaves the
            # field empty instead of inheriting the old machine's.
            self._forget_hardware()
        await self._relearn()

    # -- resolution --------------------------------------------------------
    async def _identity_probe(self, address: str) -> tuple[Backend, str | None, str | None]:
        """Ask one address who it is. No health probe, no state written.

        Returns `(backend, node_id, error)`; `error` is the sentence that would
        land in `last_error` if this address is not usable. A separate step
        because the walk asks every address at once (issue #117).

        The id is compared against the declaration *for this address*
        (`_declared_id`): one machine behind several addresses expects the same
        id on all of them, a cluster expects each member's own. An id that
        matches no declaration is a mismatch in both cases — that is the gate
        `resolve()` has always had, kept exactly, only asked per address.
        """
        backend = self._make_backend(address)
        if self.cfg.backend != "omlx":
            return backend, None, None
        expected = self._declared_id(address)
        try:
            nid = await backend.identity()
        except (httpx.HTTPError, ValueError, OSError) as exc:
            return backend, None, f"{address}: {type(exc).__name__}: {exc}"
        if expected and nid and nid != expected:
            return backend, nid, (f"identity_mismatch: {address} reports {nid}, "
                                  f"expected {expected}")
        if expected and nid is None:
            # The declaration could not be verified (issue #284). This used to be
            # fatal, and with the cluster feature switched off it would be fatal
            # on *every* host that declares a `node_id:` — the route answers 404
            # on both nodes, so nothing can ever be compared again and the whole
            # fleet would read as unusable over a route that no longer exists.
            #
            # The declaration stays a claim, not evidence: `node_id_seen` stays
            # empty, `/healthz` shows `node_id: null` beside `node_id_expected`,
            # and RB-9 is carried by the machine identity (`owner_hash`), which
            # does not need the cluster. A *wrong* id is still refused above —
            # that answer exists, and it contradicts the config.
            #
            # A cluster keeps the old strictness: there the id is the only thing
            # that tells one member from another, so an unverifiable member is
            # not a member.
            if self.cfg.cluster:
                return backend, None, f"{address}: node_id unreadable"
            log.info("node_id_unverified host=%s addr=%s declared=%s — the cluster "
                     "route did not answer; the machine identity carries RB-9",
                     self.cfg.name, address, expected)
        return backend, nid, None

    async def _health_probe(self, backend: Backend) -> "Health | str":
        """One health request. The exception comes back as the sentence, not as
        a raise — the walk reports it and moves on."""
        try:
            return await backend.health()
        except (httpx.HTTPError, ValueError, OSError) as exc:
            return f"{backend.base_url}: {type(exc).__name__}: {exc}"

    async def resolve(self) -> bool:
        """Ask every address who it is, then take the first usable one in order.

        Both probes run **concurrently**, and the walk keeps the configured
        order when it picks the winner: which address wins is decided by
        `ordered_addresses()`, not by which answer arrives first (FA-21 rule 1).
        Sequentially, an unreachable address costs its whole connect timeout
        before the next one is even tried — measured 20.11.2026: 5.00 s per
        blackholed address, 15 s per pass over the four alpha addresses, and
        the startup walked the list twice (issue #117: the HTTP server accepted
        no connection for 30 s while oMLX on the M5 was off).

        A probe that fails with a read timeout still answers `identity() ==
        None`, so the second phase cannot be skipped for it: both phases are
        gathered, otherwise a silent address would pay the read timeout once
        more in the health step.
        """
        # A host that had to be re-resolved is not loading: whatever was running
        # on the old address is not running on the new one (contract §4). Logged
        # like any other end, because a vanished state in the log is a mystery.
        self.end_loading("resolved")
        old = self.resolved_address
        addresses = self.ordered_addresses()
        probes = await asyncio.gather(*(self._identity_probe(a) for a in addresses))
        if self.cfg.cluster:
            return await self._resolve_cluster(addresses, probes, old)
        usable: list[tuple[str, Backend, str | None]] = []
        for address, (backend, nid, error) in zip(addresses, probes):
            if error is not None:
                if error.startswith("identity_mismatch"):
                    self.identity_ok = False
                    log.error("identity_mismatch host=%s addr=%s expected=%s seen=%s",
                              self.cfg.name, address, self.cfg.node_id, nid)
                self.last_error = error
                continue
            usable.append((address, backend, nid))
        healths = await asyncio.gather(*(self._health_probe(b) for _, b, _ in usable))
        for idx, ((address, backend, nid), health) in enumerate(zip(usable, healths)):
            if isinstance(health, str):
                self.last_error = health
                continue
            if not health.healthy:
                self.last_error = f"{address}: {health.error or 'not healthy'}"
                continue

            if nid:
                self.node_id_seen = nid
                self.identity_ok = True
            if self.capabilities_seen is not None:
                # The set this node last reported stands until the new backend
                # has answered (issue #190): `Backend.capabilities` starts empty,
                # so in the window between the swap and the re-read below the
                # host would answer "can do nothing" — and a fleet recompute in
                # that window (another node's change, an `add()`, the
                # `_resolve_all()` pass itself) intersects the fleet down to
                # nothing. `reinit()` drops the backend before it gets here, so
                # the set has to come from the host and not from the old object.
                backend.capabilities = self.capabilities_seen  # type: ignore[misc]
            self.backend = backend
            self.resolved_address = address
            self.resolved_at = time.time()
            self._apply_health(health)
            if old and old != address:
                # The machine behind this host changed: what we knew about the
                # old one is not this address's (issue hw-card). Cleared *before*
                # the re-read below, which asks the new address for its own.
                self._forget_hardware()
            # The single reader for the version, the model list, the capabilities
            # and the memory (issue #86). `resolve()` is the rare path; the other
            # one is the transition into a healthy verdict (`_apply_health`).
            await self._relearn(health)
            if old and old != address:
                self.addr_switches += 1
                log.warning("addr_switch host=%s old=%s new=%s", self.cfg.name, old, address)
            else:
                log.info("resolved host=%s addr=%s node_id=%s index=%d",
                         self.cfg.name, address, self.node_id_seen, idx)
            return True

        log.error("unresolved host=%s last_error=%s", self.cfg.name, self.last_error)
        self.status = "down"
        self.healthy = False
        return False

    async def _resolve_cluster(self, addresses: list[str],
                               probes: Sequence[tuple[Backend, str | None, str | None]],
                               old: str | None) -> bool:
        """Resolve a cluster host: every member is asked, exactly one is used.

        The walk is the same as for a single machine — all addresses at once, in
        configured order — but the outcome differs in the two ways this step is
        about:

        * every answer is kept per member instead of collapsing into one verdict,
          so the host's `identity_ok` means "every member answered with the id
          declared for it" and one wrong id is reported without making the
          others unusable;
        * the health probe and everything after it run on the **serving member
          only** (`serving_member`). No other member is ever tried: a worker
          answering `/health` says nothing about the deployment, and a request
          that reached it would load the whole checkpoint.

        A serving member that does not answer therefore makes the host `down`
        instead of a host on its backup member. That is the deliberate trade:
        an outage is recoverable, a 400 GB load on the wrong machine is not.
        """
        self._note_members(dict(zip(addresses, probes)))
        self.identity_ok = all(m.identity_ok for m in self.members)
        for member in self.members:
            if member.last_error:
                log.error("member_unusable host=%s addr=%s cause=%s",
                          self.cfg.name, member.address, member.last_error)
        serving = self.serving_member
        backend = self._backends.get(serving.address) if serving is not None else None
        if serving is None or backend is None or serving.last_error is not None:
            if serving is None:
                self.last_error = "no member answered with a declared node_id"
            else:
                self.last_error = serving.last_error or f"{serving.address}: unusable"
            log.error("serving_member_unavailable host=%s addr=%s cause=%s",
                      self.cfg.name, serving.address if serving is not None else "-",
                      self.last_error)
            self.status = "down"
            self.healthy = False
            return False
        health = await self._health_probe(backend)
        if isinstance(health, str) or not health.healthy:
            self.last_error = (health if isinstance(health, str)
                               else f"{serving.address}: {health.error or 'not healthy'}")
            log.error("serving_member_unhealthy host=%s addr=%s cause=%s",
                      self.cfg.name, serving.address, self.last_error)
            self.status = "down"
            self.healthy = False
            return False

        if self.capabilities_seen is not None:
            # Same window as in the single-machine path (issue #190): the set
            # this host last reported stands until the backend has answered.
            backend.capabilities = self.capabilities_seen  # type: ignore[misc]
        self.backend = backend
        self.resolved_address = serving.address
        self.resolved_at = time.time()
        self.node_id_seen = serving.node_id_seen
        self._apply_health(health)
        await self._relearn(health)
        if old and old != serving.address:
            self.addr_switches += 1
            log.warning("addr_switch host=%s old=%s new=%s", self.cfg.name, old,
                        serving.address)
        else:
            log.info("resolved host=%s addr=%s node_id=%s members=%d", self.cfg.name,
                     serving.address, self.node_id_seen, len(self.members))
        return True

    async def reinit(self) -> bool:
        """Deliberate switch: drop the resolution and probe again (FA-21 rule 4).
        Slot counting and bindings hang off the name and survive."""
        self.resolved_address = None
        self.backend = None
        return await self.resolve()

    # -- health / discovery ------------------------------------------------
    def _apply_used_bytes(self, used: int | None) -> None:
        """Fold a memory answer into `used_bytes` without letting one 0 erase it.

        oMLX answers `current_model_memory: 0` for a tick right after a load
        finishes — measured on the second cold-load test (15.11.2026): `/healthz`
        said `used=0.0 GB` for the M3 right after a 453,6 GB load, and the correct
        111,6 GB a minute later. That 0 means "no answer yet", not "the node is
        empty", and writing it empties the dashboard's memory bar for a tick.

        So one 0 against a known non-zero value is *held*; the second one in a
        row is taken as the truth, because a node that keeps answering 0 really
        is empty (a model unloaded in the oMLX UI). A node that never reported a
        non-zero value has nothing to hold — its honest 0/None stays.

        `end_loading()` restarts the count: the answers before and after a load
        are separated by a gap (the probes are suspended), so they must not add
        up to "the node insists on 0". That gap is exactly where the incident
        of the second cold-load test sat.

        `None` is a failed probe, not an answer: it stays unknown and `refresh()`
        re-asks the capacity endpoint for it.
        """
        if used is None:
            self.used_bytes = None
            self.used_bytes_zero_ticks = 0
            return
        if used == 0 and self.used_bytes:
            self.used_bytes_zero_ticks += 1
            if self.used_bytes_zero_ticks < 2:
                log.debug("memory_zero host=%s held=%d tick=%d", self.cfg.name,
                          self.used_bytes, self.used_bytes_zero_ticks)
                return
        self.used_bytes = used
        self.used_bytes_zero_ticks = 0

    def _apply_health(self, health: Health) -> None:
        """Fold one probe result into the host state.

        A failure is not one thing. A *hard* one (refused connect, unusable
        protocol, socket failure) proves the node is gone and drops it at once —
        AS-5 depends on that: a stopped node must lose its traffic on the first
        probe. Everything else is ambiguous — a read timeout, a read error, an
        answered but unhealthy body — and only counts toward
        `placement.flap_guard_failures`. Until that count is reached the host
        reports `degraded` and keeps serving.

        The *transition* into a healthy verdict marks `relearn_due`: a node that
        was updated and restarted is back within seconds, too short for the flap
        guard to ever call it `down`, so this is the only moment its version,
        model list, capabilities and memory are read again (issue #86).
        """
        was_healthy = self.healthy
        self.healthy = health.healthy
        self.rtt_ms = health.rtt_ms
        self.ceiling_bytes = health.ceiling_bytes
        # One 0 after a load is "no answer yet", not "the node is empty"
        # (`_apply_used_bytes`).
        self._apply_used_bytes(health.used_bytes)
        # guard_enabled: if the memory guard is off, the eviction forecast is
        # meaningless — the real risk is then a jetsam kill.
        self.guard_enabled = bool(health.ceiling_bytes and health.ceiling_bytes > 0)
        if health.healthy:
            self.last_seen = time.time()
            self.last_error = None
            self.consecutive_failures = 0
            if not was_healthy:
                # `down`/`loading`/`degraded` → healthy: everything the node can
                # tell us is re-read, once (`_relearn`). The same moment is when
                # a locked model has to be there again (issue #119): after an
                # oMLX restart the node is healthy and empty, and the first
                # thread would pay the cold load the lock exists to avoid.
                self.relearn_due = True
                self.preload_due = True
            # `healthy` is the verdict of the last probe; `loading` is reported on
            # top of it for the operator and never replaces the verdict.
            self.status = "loading" if self.loading is not None else "healthy"
            return
        self.consecutive_failures += 1
        if health.error:
            self.last_error = health.error
        limit = max(1, self.placement.flap_guard_failures)
        if _hard_failure(health) or self.consecutive_failures >= limit:
            self.status = "down"
        else:
            self.status = "degraded"

    async def refresh(self) -> None:
        """One probe tick — and one tachograph sample taken from its numbers.

        The sample rides on this tick on purpose (issue #83): `n` and `rate` are
        RIPPLE's own counters (`phases`, `metrics`), already in memory, so the
        series costs the node no request and needs no sampling loop of its own.
        It is taken in `finally` so that a tick that ends early — a host in a
        cold load, an unreachable one — still contributes what it knows.
        """
        try:
            await self._refresh_once()
        finally:
            self._sample_series()

    async def _refresh_once(self) -> None:
        if self.backend is None:
            if not await self.resolve():
                return
        assert self.backend is not None
        if self.loading is not None:
            # Probe suppression (contract §4). `/health` is exactly the endpoint a
            # loading engine answers late, so probing it here would turn the load
            # into the health verdict — the defect this state exists to prevent.
            # The counter keeps a suspended host from hiding behind silence.
            # `ceiling_bytes`/`used_bytes` keep their last known value: a
            # suspended probe is not an answer, and a 0 written here would say
            # "empty node" about a node that is loading 453,6 GB.
            if self.stats is not None:
                self.stats.probes_skipped += 1
            await self._poll_loading()
            return
        if self.members:
            # A cluster (issue #194): the members that are not serving are asked
            # on every tick, and the role is decided *before* the health probe —
            # so that probe always measures the machine the host would route to.
            # The serving member is skipped there; its numbers come from this
            # tick's own probe below.
            await self._refresh_members()
            await self._adopt_serving_member()
            self.identity_ok = all(m.identity_ok for m in self.members)
        try:
            health = await self.backend.health()
        except (httpx.HTTPError, ValueError, OSError) as exc:
            health = Health(healthy=False, error=f"{type(exc).__name__}: {exc}")
        self._apply_health(health)

        if not health.healthy:
            if self.status == "down":
                # FA-21 rule 3: re-resolve only when needed — on a hard failure at
                # once, on a soft one only after the flap guard said `down`.
                log.warning("unhealthy host=%s failures=%d → re-probing address list",
                            self.cfg.name, self.consecutive_failures)
                await self.resolve()
            return

        if self.relearn_due:
            # The node answered healthy again after being `down`, `degraded` or
            # `loading`: read everything it can tell us once — the version it
            # runs, the model list with `loaded` and size, the capabilities, the
            # memory (issue #86). Not on every poll: these change rarely.
            residency = await self._relearn(health)
        else:
            residency = await self._read_models()
            # What the node's scheduler admits (issue omlx-limits) — one GET, on
            # every healthy tick, because this is an operator knob and a change on
            # the node has to reach admission on the next probe, not after a
            # restart. Never a second probe cycle: it rides this one.
            await self._read_limits()
            # The machine's description, on its own slow interval (issue hw-card):
            # a node that stays healthy is otherwise never asked again, and a
            # swap under an unchanged name would go unnoticed for ever.
            if self._hardware_due():
                await self._read_hardware()
            # The per-model offload facts, on their own slow interval (issue
            # #318): the admin list is ~105 KB on the M5 and changes when the
            # operator changes model settings, not between two 10 s probes.
            if self._offload_due():
                await self._read_offload_metadata()
        if residency is not None:
            # §5 signal 2: a load that oMLX started without us (the UI, a client
            # talking to :8000 directly). Without it the state would only ever
            # cover loads RIPPLE caused itself.
            self._note_external_load(residency)
        if self.preload_due and self.fleet is not None:
            # Issue #119: the node is back and the model list is fresh — the one
            # moment a locked model may be loaded on it. Scheduled, never
            # awaited: a 432 GB warm load inside the probe tick would be the
            # startup block of #117 at a larger scale.
            self.preload_due = False
            self.fleet.schedule_preload(self)
        if self.ceiling_bytes is None or self.used_bytes is None:
            try:
                cap: Capacity | None = await self.backend.capacity()
            except (httpx.HTTPError, ValueError, OSError):
                cap = None
            if cap:
                self.ceiling_bytes = cap.ceiling_bytes
                self._apply_used_bytes(cap.used_bytes)
        if not self.guard_enabled and self.loading is None:
            # Reported, not fatal: without a ceiling the eviction forecast is off,
            # which is a warning for the operator and not a pool decision. The
            # `loading is None` guard matters: an external load discovered in this
            # same tick has already set `status = "loading"`, and overwriting it
            # here would hide the state the dashboard is meant to show.
            self.status = "degraded"

    def _note_model_list(self, error: str | None) -> None:
        """Record the outcome of the last model-list attempt (issue #53).

        Logged on the transition only: a node that lost its admin key would
        otherwise repeat the same warning on every probe interval, and the
        moment it starts or stops working is the part the operator needs.
        """
        if error is None:
            if self.models_error is not None:
                log.info("models_read host=%s models=%d after=%s",
                         self.cfg.name, len(self.models), self.models_error)
            self.models_error = None
            self.models_read_at = time.time()
            return
        if self.models_error != error:
            log.warning("models_unreadable host=%s cause=%s", self.cfg.name, error)
        self.models_error = error

    async def _read_models(self) -> dict[str, ModelInfo] | None:
        """Read the model list — with `loaded` and the size of each model — and
        fold it in. Returns the residency answer when the node gave one.

        Two sources, because they say different things: `/v1/models/status` is the
        only one carrying `loaded`, `actual_size` and `is_loading` (what placement
        and the eviction guard need), `/v1/models` the fallback for a node that
        does not serve it. The return value is the residency dict, not `models`:
        `refresh()` uses it for the external-load signal (§5 signal 2) and must not
        read the list a second time.
        """
        assert self.backend is not None
        # The list as it stood before this read (issue #247): the replacement
        # below drops it, and the pair old/new is the only moment a model that
        # left the node can be seen at all.
        before = self.models
        try:
            residency = await self.backend.residency()
        except (httpx.HTTPError, ValueError, OSError):
            residency = None
        if residency is not None:
            self.models = residency
            self._note_gone(before, residency)
            # Which models this member coordinates (issue #194) — a field of the
            # answer just read, so it costs nothing and is never a guess.
            self._note_member_distributed()
            # A model that is resident again is not a displaced one any more
            # (issue #119): the note says why it went, not that it is gone.
            for gone in [m for m in self.displaced
                         if (residency.get(m) is not None and residency[m].loaded)]:
                self.displaced.pop(gone, None)
            # The same for the sentence the Fleet tab shows (issue #217): the
            # preload record outlives the displacement it describes, so a model
            # that is back has to leave the record too — otherwise a page about
            # 13:02 is still on screen at 14:20 while the node carries the model.
            for record in self.preloads.values():
                listed = record.get("displaced") or []
                if not listed:
                    continue
                still = [m for m in listed
                         if not (residency.get(m) is not None and residency[m].loaded)]
                if len(still) != len(listed):
                    record["displaced"] = still
            self._note_model_list(None)
            return residency
        try:
            listed = await self.backend.models()
        except (httpx.HTTPError, ValueError, OSError) as exc:
            # The node did not say what it carries — a 401 from a missing admin
            # key, a timeout, a broken body. `models` keeps whatever it had, so
            # its content is not evidence of absence: recorded here so placement
            # can answer 503 instead of 404 (issue #53).
            self._note_model_list(_model_list_error(exc))
            return None
        if listed:
            self.models = {m.id: m for m in listed}
        self._note_model_list(None)
        return None

    def _note_gone(self, before: dict[str, ModelInfo],
                   residency: dict[str, ModelInfo]) -> None:
        """A model that was resident and is not any more — and not our doing (#247).

        On 10.12.2026 oMLX on alpha needed 13.97 GB of prefill reserve for a
        213 270-token prompt and evicted the idle DeepSeek to get it, while
        DeepSeek was **locked** in RIPPLE: the lock is a veto against RIPPLE's own
        unloads and says nothing to oMLX's guard. Between 14:36 and 14:38 the page
        read `loaded: false` with no cause anywhere — one warning line here is the
        whole record of it.

        The test is the pair of lists, and the one exclusion is RIPPLE's own
        removal, which is a *load*: `_preload_one` starts it with
        `begin_loading(..., source="preload")` and settles what it displaced
        itself, against its forecast — so while that state stands this says
        nothing and the preload path keeps its own attribution (`#119`, `#217`).
        `ripple/calibration_api.py` is the only code that calls
        `backend.unload()` at all; it runs outside this state and is the one
        removal this note cannot tell from a foreign one.

        Recorded in `displaced` — the same dict the preload note uses, so
        `/healthz` and the page read one field — with `by=None` and
        `source="external"`: the model that took it is unknown, and naming one
        would be a guess. `reason` stays None because `/v1/models/status` carries
        no eviction reason (`ripple/backends.py`, `ModelInfo`): the node did not
        say why, so there is no sentence to repeat.
        """
        if self.loading is not None and self.loading.get("source") == "preload":
            # A preload of ours is running: the models it costs are its business
            # and `_preload_one` reports them with the preload's name attached.
            return
        for mid, was in before.items():
            if not was.loaded:
                continue
            now = residency.get(mid)
            if now is not None and now.loaded:
                continue
            if mid in self.displaced:
                # Already noted (the model came back and went again, or the
                # preload path wrote first): the older note describes the same
                # absence and is not overwritten on every read.
                continue
            self.displaced[mid] = {"by": None, "source": "external",
                                   "at": time.time(), "reason": None}
            # Once per transition, not once per probe: a node that keeps the
            # model cold would otherwise repeat this line every interval.
            log.warning("model_gone host=%s model=%s source=external size_gb=%s",
                        self.cfg.name, mid,
                        round((was.estimated_size or 0) / 1e9, 2) or None)

    async def _read_capabilities(self, health: Health | None = None) -> None:
        """Ask the node what it can do and keep the notes (FA-23).

        `health` is the probe answer the caller already holds — see
        `probe_capabilities()`.

        A set that differs from the last one this node reported is news, and it
        is the node that has to say so: `Fleet.capabilities` is an intersection
        over all nodes, and nothing in the fleet knows about the change until
        the node that re-read its own set speaks up (`_note_capabilities`).
        """
        if self.backend is None:
            return
        # What the hardware read on this same relearn already answered (issue
        # #284): the `owner_hash` is the machine identity the `identity`
        # capability is decided on, and `/admin/api/device-info` is the route both
        # of them come from. Handing it over here is what keeps that route at one
        # request per relearn instead of two; the probe asks on its own only for a
        # backend nobody told.
        if self.identity_seen:
            self.backend.machine_identity_seen = self.identity_seen
        caps, notes, listed = await probe_capabilities(self.backend, health=health)
        # Which machine answered (issue #284) — and `None` (a 401, a timeout)
        # leaves the last known identity standing, because unknown is not
        # "a different machine".
        self._note_identity(getattr(self.backend, "machine_identity_seen", None))
        # The list probe_capabilities() has just read is the only place the node
        # says what each id *is* (`model_type`), and it used to be discarded
        # right here. `models` is replaced by the residency answer on this same
        # probe, and that answer does not carry the field — keeping the map is
        # what lets `model_type()` answer without a second list request per
        # probe (issue #193). Replaced wholesale: a type that disappeared from
        # the node's list must not linger.
        self.listed_types = {m.id: m.model_type for m in listed}
        previous = set(self.capability_notes)
        self.backend.capabilities = caps  # type: ignore[misc]
        self.capability_notes = notes
        # Only a note that was not there before is news (issue #170). A node whose
        # model list stays unreadable would otherwise repeat the same two lines on
        # every refresh — `_note_model_list` has logged on the transition all
        # along, and the operator saw the pair twice in one `init` check.
        for note in notes:
            if note not in previous:
                log.warning("capability host=%s %s", self.cfg.name, note)
        self._note_capabilities(caps)

    def _note_identity(self, identity: str | None) -> None:
        """Keep which machine answered, and let the fleet follow it (issue #284).

        `identity` is the `owner_hash` the capability probe just read. Three
        cases, and only the third is news:

        * `None` — an unreadable `device-info` (a 401 after an admin key
          rotation, a timeout, an older oMLX without the route). The identity is
          **unknown**, not different: the last known value stands, exactly as
          `node_id_seen` does, and nothing about the calibration is touched.
        * the same value — nothing to say.
        * a different value — a hardware fingerprint that moved. Logged, because
          it is the one event that would orphan a measured curve, and handed to
          the fleet, which carries the entries to the new key (`adopt`).
        """
        if identity is not None:
            identity = str(identity).strip() or None
        if not identity:
            return
        if self.identity_seen and identity != self.identity_seen:
            log.warning("identity_changed host=%s old=%s new=%s — carrying the "
                        "calibration to the new key", self.cfg.name,
                        self.identity_seen[:12], identity[:12])
        self.identity_seen = identity
        if self.fleet is not None:
            self.fleet._adopt_calibration(self)

    def calibration_key(self) -> str | None:
        """The FA-21 key for this machine: the identity first (issue #284).

        The `owner_hash` is the machine, so it is the key. The cluster ids follow
        as fallbacks and only as fallbacks: a host that declares a `node_id:` and
        whose `device-info` is unreadable still finds the curve it was measured
        under, and an entry that has not been carried over yet is still found
        under the id it carries. Preferring the declared id — which is what this
        used to do — would have left every carried-over entry unreadable for
        exactly the hosts that declare one, which is both live nodes.
        """
        return self.identity_seen or self.cfg.node_id or self.node_id_seen

    def _note_capabilities(self, caps: frozenset[str]) -> None:
        """One line per change; the fleet recomputes on every read (#88, #190).

        `Fleet.capabilities` is the intersection every routing decision is
        checked against, and it used to be computed in `start()` and `add()` only.
        A node that lost or gained a capability on an update — the case that
        matters is `residency`, because #80's eviction builds on it — therefore
        left the fleet on the old set until RIPPLE restarted.

        The fleet is told from here, on the read and not on the poll: the node
        has just answered, so this costs no request and no extra tick.

        **Every** read tells the fleet, the first one included (issue #190). A
        node that was unresolvable when the process started never took part in
        the intersection `_resolve_all()` built, so its first read is the moment
        it becomes a member — and "the first read is not a change" left the fleet
        empty for ever: both live nodes reported all six capabilities while
        `/healthz` said `capabilities.*: false`, FA-18 off and RB-9 unverified.

        Only the *line* stays bound to a real change: a node that keeps its set
        says nothing, so a quiet fleet does not write on every transition.
        """
        before = self.capabilities_seen
        after = frozenset(caps)
        self.capabilities_seen = after
        if before is not None and before != after:
            changed = " ".join(f"{c}={'on' if c in after else 'off'}"
                               for c in sorted(before ^ after))
            log.warning("capabilities changed host=%s %s", self.cfg.name, changed)
        if self.fleet is not None:
            self.fleet._recompute_capabilities()

    def _note_version(self, version: str | None) -> None:
        """Keep the version the node reports, and say so when it changes (#86).

        The version is the one field that says which engine a measurement was
        taken against (`docs/measurements.md`), so a change is news: one line,
        both values, once. A node that stays on the new version must not repeat
        it on every interval, and an unreadable version is not a change — it
        keeps the last known value.
        """
        if not version or version == self.version:
            return
        old = self.version
        self.version = version
        if old is None:
            log.info("version host=%s old=- new=%s", self.cfg.name, version)
        else:
            log.warning("version host=%s old=%s new=%s", self.cfg.name, old, version)

    # -- hardware (issue hw-card) ----------------------------------------------
    def _hardware_due(self, now: float | None = None) -> bool:
        """Is the machine's description older than `HARDWARE_REFRESH_SECONDS`?

        `hardware_at` is set by a *failed* read too, so a node without the admin
        route (an older oMLX, a foreign backend) is asked once per interval and
        not on every tick.
        """
        if self.hardware_at is None:
            return True
        moment = time.time() if now is None else now
        return moment - self.hardware_at >= HARDWARE_REFRESH_SECONDS

    def _forget_hardware(self) -> None:
        """Drop what was known about the machine — it belongs to the *address*.

        Called when the host moved to another address (a cluster member took
        over, an address list resolved differently). Keeping the old chip would
        be a statement about a machine we no longer talk to.
        """
        self.hardware = None
        self.hardware_at = None
        # The cache is a property of that same machine (issue #286).
        self.cache = None
        # The offload table is that node's model settings too (issue #318); the
        # `_relearn()` that follows asks the new address, and a failed read must
        # not keep the old machine's plan.
        self.offload_info = {}
        self.offload_state = "unavailable"
        self.offload_at = None

    async def _read_hardware(self) -> None:
        """Ask the node what machine it is — at start, then rarely (issue hw-card).

        Not a probe cycle of its own: it hangs off `_relearn()` (the start and
        the transition into a healthy verdict, the same path the version and the
        model list take) and off the interval check in `_refresh_once()`. Two
        requests with a short timeout, and **every** failure is a missing field,
        never a verdict: the host keeps its health and its last known answer, and
        the card shows `—`.
        """
        self.hardware_at = time.time()
        backend = self.backend
        if backend is None:
            return
        try:
            hardware = await backend.hardware()
        except (httpx.HTTPError, ValueError, OSError) as exc:
            log.debug("hardware_unreadable host=%s cause=%s: %s",
                      self.cfg.name, type(exc).__name__, exc)
            return
        if hardware is None:
            return
        self._note_hardware(hardware)

    def _note_hardware(self, hardware: Hardware) -> None:
        """Keep the machine's facts, and say so when the machine changed.

        The host name is not an identity — alpha was cloned from beta and
        both machines still call themselves `MacStudio-von-the operator.local`. A
        different `owner_hash` under an unchanged name is therefore the one trace
        a hardware swap leaves, and it is worth a warning line.
        """
        before = self.hardware
        self.hardware = hardware
        # The `owner_hash` in the very same answer *is* the machine identity
        # (issue #284): the capability probe and the calibration key are built on
        # it, and this is where it is read. Doing it here and not in a probe of
        # its own is what keeps `/admin/api/device-info` at one request per
        # relearn — the route was already being asked for the chip.
        self._note_identity(hardware.owner_hash)
        if before is None:
            log.info("hardware host=%s chip=%s memory_gb=%s gpu_cores=%s rate_gbs=%s",
                     self.cfg.name, hardware.chip_name, hardware.memory_gb,
                     hardware.gpu_cores, hardware.load_rate_gbs)
            return
        if (before.owner_hash and hardware.owner_hash
                and before.owner_hash != hardware.owner_hash):
            log.warning("hardware_swapped host=%s old=%s new=%s chip=%s",
                        self.cfg.name, before.owner_hash[:8], hardware.owner_hash[:8],
                        hardware.chip_name)

    def hardware_dict(self) -> dict:
        """`/healthz → hosts[].hardware` — the same keys, all None when unknown.

        The cache block (issue #286) rides here because it is a property of the
        machine like the chip; it is `None` (not a dict of `None`s) when the
        node did not say.
        """
        out = (self.hardware.as_dict() if self.hardware is not None
               else empty_hardware_dict())
        out["cache"] = self.cache.as_dict() if self.cache is not None else None
        return out

    # -- model offload metadata (issue #318) ------------------------------------
    def _offload_due(self, now: float | None = None) -> bool:
        """Is the admin offload list older than `OFFLOAD_REFRESH_SECONDS`?

        `offload_at` is set by a *failed* read too, so a node without the route
        (an older oMLX, a foreign backend) is asked once per interval and not on
        every tick.
        """
        if self.offload_at is None:
            return True
        moment = time.time() if now is None else now
        return moment - self.offload_at >= OFFLOAD_REFRESH_SECONDS

    async def _read_offload_metadata(self) -> None:
        """Read the per-model offload facts — on `_relearn()` and the slow interval.

        One GET (`/admin/api/models`) with its own short timeout. A failed read
        keeps the last map and marks the host `unavailable`: the row falls back
        to `estimated_size` only when there is no last map, never by throwing a
        known plan away over one timeout (issue #318).
        """
        self.offload_at = time.time()
        backend = self.backend
        if backend is None:
            self.offload_state = "unavailable"
            return
        try:
            metadata = await backend.offload_metadata()
        except (httpx.HTTPError, ValueError, OSError) as exc:
            log.debug("offload_unreadable host=%s cause=%s: %s",
                      self.cfg.name, type(exc).__name__, exc)
            metadata = None
        if metadata is None:
            self.offload_state = "unavailable"
            return
        self.offload_info = metadata
        self.offload_state = ("available" if any(info.present for info in metadata.values())
                              else "absent")

    # -- the node's own scheduler limits (issue omlx-limits) --------------------
    @property
    def max_inflight(self) -> int:
        """The admission cap **in effect** — never `None`, never 0.

        Three sources, in this order, and the order is the whole point:

        1. `config.yaml → hosts[].max_inflight`. An explicit statement about this
           machine, so it wins: an operator who wrote 6 meant 6, and a node that
           reports 16 must not silently raise it.
        2. The node's own `scheduler.max_concurrent_requests`, read on the probe
           tick. Without this the hand-written number was a guess that happened
           to be right: below oMLX's cap RIPPLE throws half the machine away,
           above it RIPPLE overbooks the node and earns `503`s it cannot explain
           to itself.
        3. `DEFAULT_MAX_INFLIGHT` (8) — the number RIPPLE hard-coded before, kept
           for a node that says nothing: an older oMLX without the admin route, a
           foreign backend, a timeout.

        `None` never reaches a comparison: this property is the one place the
        "not set" state is resolved, and every reader (admission, the 503 path,
        `/healthz`) goes through it.
        """
        if self.cfg.max_inflight is not None:
            return self.cfg.max_inflight
        limits = self.limits
        if limits is not None and limits.max_concurrent_requests is not None:
            return limits.max_concurrent_requests
        return DEFAULT_MAX_INFLIGHT

    @property
    def max_inflight_source(self) -> str:
        """Where `max_inflight` came from: `config`, `node` or `default`.

        In `/healthz` so the payload can tell an override from an agreement with
        the machine — two nodes showing 8 are not the same statement when one
        file says 8 and the other node says 8.
        """
        if self.cfg.max_inflight is not None:
            return "config"
        limits = self.limits
        if limits is not None and limits.max_concurrent_requests is not None:
            return "node"
        return "default"

    @property
    def utility_budget(self) -> int:
        """The cap utility traffic is admitted against — a budget of its own.

        `max_inflight_utility` when the file names one (that is the whole point
        of issue #193: a bulk ingest must not be able to hold every slot a
        conversation needs), else the cap in effect — the *node's* number when
        the file stays silent, not the old default.
        """
        if self.cfg.max_inflight_utility is not None:
            return self.cfg.max_inflight_utility
        return self.max_inflight

    @property
    def embedding_batch_size(self) -> int | None:
        """How many texts the node's embedding engine takes in one pass."""
        return self.limits.embedding_batch_size if self.limits is not None else None

    def scheduler_dict(self) -> dict:
        """`/healthz → hosts[].scheduler` — the node's numbers, all None when unknown."""
        return (self.limits.as_dict() if self.limits is not None
                else empty_scheduler_dict())

    async def _read_limits(self) -> None:
        """Ask the node what its scheduler admits and what its cache is.

        One GET (`/admin/api/global-settings`), its own short timeout and its own
        try block, hung off the probe path that already reads the model list:
        no second probe cycle, and a node in a cold load cannot hold the tick
        over it. Every failure is a **missing field, never a verdict** — the last
        known answer stays (a transient timeout must not re-open a node that
        admits 4 to RIPPLE's default 8 for one tick), the host keeps its health,
        and `max_inflight` keeps resolving exactly as it did before. The `cache`
        block rides the same body (issue #286) and follows the same rule: a
        failed read keeps the last known cache, never turns it into `False`.

        The cadence is the tick, not `HARDWARE_REFRESH_SECONDS`: a chip does not
        change between two probes, this number does — the operator sets oMLX to
        16 and expects RIPPLE to see it on the next tick, not ten minutes later.
        """
        backend = self.backend
        if backend is None:
            return
        try:
            limits, cache = await backend.node_settings()
        except (httpx.HTTPError, ValueError, OSError) as exc:
            log.debug("limits_unreadable host=%s cause=%s: %s",
                      self.cfg.name, type(exc).__name__, exc)
            return
        if limits is not None:
            self._note_limits(limits)
        if cache is not None:
            self._note_cache(cache)

    def _note_cache(self, cache: CacheSettings) -> None:
        """Keep the node's cache answer; the payload reads it from `hardware_dict`."""
        self.cache = cache

    def _note_limits(self, limits: SchedulerLimits) -> None:
        """Keep the node's answer, and log the moment the cap in effect moves.

        One line, and only on a change: the operator's edit on the node is the
        news, not the same 8 arriving every ten seconds. `source` says whether
        the number that moved is the node's or the file's — when the file
        overrides, a new node number changes nothing and logs nothing.

        A cap that lands **below** `spill_threshold` is said out loud once, with
        the cap change it arrived with: the parser can only check that pair when
        the file names both (issue omlx-limits), and a spill threshold above the
        node's cap is a knob that never fires — admission refuses first. Reported,
        not corrected: `spill_threshold` stays what the operator wrote.
        """
        before = self.max_inflight
        self.limits = limits
        after = self.max_inflight
        if after != before:
            log.info("max_inflight host=%s old=%d new=%d source=%s",
                     self.cfg.name, before, after, self.max_inflight_source)
            if self.cfg.spill_threshold > after:
                log.warning("spill_threshold host=%s threshold=%d above max_inflight=%d "
                            "source=%s — the host counts as full at the cap, not at "
                            "the threshold", self.cfg.name, self.cfg.spill_threshold,
                            after, self.max_inflight_source)

    async def _relearn(self, health: Health | None = None) -> dict[str, ModelInfo] | None:
        """Re-read everything the node can tell us — on the transition, not the poll.

        A node that was updated and restarted is `healthy` again within seconds:
        too short for the flap guard to ever declare it `down`, so `resolve()` —
        the only place that used to read the version — never ran again, and
        `/healthz` and the fleet card kept reporting the old engine (issue #86).
        The same shape of staleness applied to the capability set, and one step
        softer to the model list.

        So the *transition* into a healthy verdict re-reads all of it, and so does
        `resolve()`, so the two paths agree. Not on every poll: that would be a
        handful of requests per node per interval for data that changes when an
        operator updates a machine, which is what `relearn_due` exists to avoid.

        A failing read here is not a verdict on the node — the probe just said it
        is healthy. The old value stays, the reason is logged, and the next
        transition tries again.

        `health` is this tick's probe answer. The ceiling and the memory in use
        come from it (`_apply_health` has just folded them in), so this costs no
        second `/health` request.
        """
        self.relearn_due = False
        backend = self.backend
        if backend is None:
            return None
        if isinstance(backend, OmlxBackend):
            try:
                version = await backend.version()
            except (httpx.HTTPError, ValueError, OSError) as exc:
                log.warning("version_unreadable host=%s cause=%s: %s",
                            self.cfg.name, type(exc).__name__, exc)
                version = None
            self._note_version(version)
        # The model list first, before anything that is merely nice to know: a
        # request that arrives while this runs is refused with `model list
        # unreadable`, so every read that comes *before* it widens the window in
        # which the node cannot be routed to. Hardware and scheduler limits have
        # a two-second timeout each; behind the list they cost nothing that
        # matters, in front of it they cost a routable node.
        residency = await self._read_models()
        # The machine itself (issue hw-card), *before* the capability set: the
        # same `/admin/api/device-info` answer carries the `owner_hash`, and that
        # is the machine identity the `identity` capability is decided on (issue
        # #284). Reading it first is what keeps the route at one request per
        # relearn instead of two — the capability probe then takes the value
        # from the host instead of asking again.
        await self._read_hardware()
        await self._read_capabilities(health)
        # ... and what its scheduler admits (issue omlx-limits), so the very first
        # `/healthz` after start already carries the node's own cap and batch size
        # instead of RIPPLE's fallback.
        await self._read_limits()
        # ... and the per-model offload facts (issue #318), so the first
        # `/healthz` after a transition already carries the planned resident
        # size instead of the full checkpoint estimate.
        await self._read_offload_metadata()
        return residency

    # -- loading state (docs/loading-state.md §4) --------------------------
    def begin_loading(self, model: str, *, size_gb: float | None,
                      eta_seconds: float, source: str,
                      started_at: float | None = None,
                      seen_loading: bool = False) -> None:
        """Record that this host is loading `model`.

        The newer load is the truth, so an existing entry is overwritten. The
        state changes neither `healthy` nor the pool membership: setting
        `healthy = False` here would reproduce the original defect with a
        different label.

        `started_at` is oMLX's own timestamp when the load was not started by
        RIPPLE (signal 2 of §5); the ceiling then counts from the real start
        instead of from our first observation of it.
        """
        if not self.placement.loading.enabled:
            return
        self.loading = {"model": model, "size_gb": size_gb,
                        "started_at": float(started_at) if started_at is not None
                        else time.time(),
                        "eta_seconds": float(eta_seconds), "source": source,
                        # True only when the node itself reported this load as
                        # running (signal 2). A load we dispatched is unobserved
                        # until oMLX lists it, and `is_loading: false` before that
                        # means "not started", not "finished".
                        "seen_loading": bool(seen_loading),
                        # One tick of "not loading, not loaded" is not a verdict
                        # yet (`_poll_loading`).
                        "idle_unloaded": False}
        if self.status != "down":
            self.status = "loading"
        log.info("loading_start host=%s model=%s size_gb=%s eta=%.0fs source=%s",
                 self.cfg.name, model, size_gb, eta_seconds, source)

    def end_loading(self, reason: str) -> None:
        """Leave the loading state; idempotent.

        Three signals end a load and the first one wins — oMLX says it is done,
        the request that caused it returned, or the ceiling expired. The others
        are silent no-ops, which is why this must not log or count twice.
        """
        entry = self.loading
        if entry is None:
            return
        self.loading = None
        # A load is a gap in the memory answers: whatever the node said about
        # `used_bytes` before it is not evidence about the node after it, so the
        # tolerance of `_apply_used_bytes()` starts again with this load's end.
        self.used_bytes_zero_ticks = 0
        limit = max(1, self.placement.flap_guard_failures)
        # A host that was `down` when the load began stays `down`: the load was
        # never a health verdict, and ending it is not evidence either.
        if self.status != "down":
            if self.healthy:
                self.status = "healthy"
                # `loading` → `healthy` is a transition too, and the load changed
                # the model list: the next probe re-reads what the node says
                # (issue #86), instead of trusting the list from before the load.
                self.relearn_due = True
            elif self.consecutive_failures >= limit:
                self.status = "down"
            else:
                self.status = "degraded"
        started = float(entry.get("started_at") or time.time())
        log.info("loading_end host=%s model=%s reason=%s seconds=%.1f",
                 self.cfg.name, entry.get("model"), reason,
                 max(0.0, time.time() - started))
        # A preload that oMLX queued (the `/load` call returned before the model
        # was resident) is settled here, where the residency answer that ended
        # the state is already in `models` (issue #119). A load that ends
        # without the model — oMLX dropped it, the ceiling expired, the address
        # was re-resolved — is a failure with a reason, never a silent retry.
        record = self.preloads.get(str(entry.get("model")))
        if record is not None and record.get("state") == "loading":
            info = self.models.get(str(entry.get("model")))
            if info is not None and info.loaded:
                record.update(state="loaded", finished_at=time.time(), reason=None)
            else:
                record.update(state="failed", finished_at=time.time(),
                              reason=f"the load ended without the model ({reason})")

    def loading_expired(self, now: float | None = None) -> bool:
        """Has the load outlived `placement.loading.max_seconds`?

        The ceiling is the only protection against a hung load suspending that
        host's probes for ever.
        """
        entry = self.loading
        if entry is None:
            return False
        now = time.time() if now is None else now
        started = float(entry.get("started_at") or now)
        return now - started >= self.placement.loading.max_seconds

    def load_note(self) -> dict | None:
        """The running load as `/healthz → hosts[].load` states it (issue #249).

        `self.loading` is the **probe** state: it also carries what the
        scheduler needs (`seen_loading`, `idle_unloaded`, `eta_seconds`) and it
        is written by four different callers. This is the operator-facing half
        of the same record, reduced to the one question the page has to answer
        — did *we* start this load, or did it arrive without us?

        That distinction exists because oMLX has an admin API of its own (the
        web UI, the menubar, a script with the main key): a load started there
        never passes through RIPPLE. `_note_external_load()` only *observes* it
        and records `source="omlx"` (`ripple/hosts.py:1685`), which is why
        `foreign` is derived from the source and not from who called
        `begin_loading()`.

        `None` while nothing loads. `eta_s` is RIPPLE's own estimate
        (`estimate_load_seconds`), never a figure oMLX reported; `size_gb` is
        `None` when the node did not say how large the model is, and the page
        prints `—` rather than a guess.
        """
        entry = self.loading
        if entry is None:
            return None
        source = str(entry.get("source") or "")
        return {
            "model": entry.get("model"),
            "source": source,
            # An unknown source counts as foreign: we cannot prove we started
            # it, so the page must not claim we did.
            "foreign": source not in RIPPLE_LOAD_SOURCES,
            "size_gb": entry.get("size_gb"),
            "started_at": entry.get("started_at"),
            "eta_s": entry.get("eta_seconds"),
        }

    def _note_load_failed(self, entry: dict, reason: str) -> None:
        """A supervised load ended without the model being resident (§12.1).

        `end_loading()` cannot tell a load that produced a model from one that
        did not — both clear the state, and `/stats` used to report every one of
        them as successful. Counted here, once per load: the caller ends the state
        right after, so no second poll can see the entry.
        """
        if self.stats is not None:
            self.stats.loads_failed += 1
        started = float(entry.get("started_at") or time.time())
        log.warning("loading_failed host=%s model=%s reason=%s source=%s seconds=%.1f",
                    self.cfg.name, entry.get("model"), reason, entry.get("source"),
                    max(0.0, time.time() - started))

    async def _poll_loading(self) -> None:
        """Ask `/v1/models/status` — and only that — whether the load is over.

        `is_loading is None` means the node does not report the field, which is
        *unknown*, not "done": the state then ends on the request returning or on
        the ceiling. A model that vanished from the node cannot be loading, so
        that ends the state too.

        Two of these ends are not successes. oMLX can stop reporting the load and
        leave the model at `loaded: false`, or drop the model from the list
        altogether — a load that returned without a resident model. Both are
        counted (`stats.loads_failed`) and logged once, because "the load is
        over" and "the model is there" are different statements.
        """
        entry = self.loading
        if entry is None or self.backend is None:
            return
        # The same pair as in `_read_models()` (issue #247): this tick replaces
        # the list too, and a model that went cold *during* a foreign load would
        # otherwise be invisible — the next read would compare the new list with
        # itself.
        before = self.models
        try:
            residency = await self.backend.residency()
        except (httpx.HTTPError, ValueError, OSError):
            residency = None
        if residency is not None:
            self.models = residency
            self._note_gone(before, residency)
            info = residency.get(entry["model"])
            if info is None:
                # Not listed at all — so certainly not resident.
                self._note_load_failed(entry, "model_gone")
                self.end_loading("model_gone")
                return
            if info.is_loading is True:
                # The node confirms the load. Only from here on does `false`
                # mean "finished" — before the first `true` it means "oMLX has
                # not started it yet", and ending the state on that would put a
                # probe back inside the load this state exists to protect.
                entry["seen_loading"] = True
                entry["idle_unloaded"] = False
            elif info.is_loading is False and entry.get("seen_loading"):
                if info.loaded:
                    self.end_loading("omlx_idle")
                    return
                if not entry.get("idle_unloaded"):
                    # One tick of "not loading and not loaded" is not a verdict
                    # yet — the same rule `_apply_used_bytes()` applies to a
                    # single 0. The next poll decides, and staying in the state
                    # one tick longer only keeps a probe out of a load.
                    entry["idle_unloaded"] = True
                    log.debug("loading_unconfirmed host=%s model=%s",
                              self.cfg.name, entry.get("model"))
                else:
                    self._note_load_failed(entry, "omlx_idle")
                    self.end_loading("omlx_idle")
                    return
        if self.loading_expired():
            # The ceiling is our own verdict, not the node's: the model may well
            # still be loading, so this ends the state without counting a failure.
            self.end_loading("ceiling")

    def _note_external_load(self, residency: dict[str, ModelInfo]) -> None:
        """Signal 2 of §5: a load RIPPLE did not cause (oMLX UI, a client on :8000).

        Without this the state would only ever cover loads RIPPLE started itself,
        and a load started in the oMLX UI would hit exactly the defect of
        14.11.2026: a probe landing inside it. The ETA is what is left of the
        estimate, counted from oMLX's own start timestamp.
        """
        if not self.placement.loading.enabled:
            return
        running = [(mid, info) for mid, info in residency.items()
                   if info.is_loading is True]
        if not running:
            return
        model, info = max(running, key=lambda item: item[1].estimated_size or 0)
        if self.loading is not None and self.loading.get("model") == model:
            return
        size_gb = round((info.estimated_size or 0) / 1e9, 2) or None
        started = epoch_seconds(info.loading_started_at, time.time(),
                                self.placement.loading.max_seconds)
        elapsed = max(0.0, time.time() - started) if started is not None else 0.0
        budget = self.estimate_load_seconds(size_gb)
        remaining = budget - elapsed
        if remaining < MIN_LOAD_ESTIMATE_SECONDS:
            # The estimate is already exceeded (a queued load, or a node whose
            # storage is slower than the curve says). The only honest upper bound
            # left is the ceiling — reporting the floor would look like "almost
            # done" for minutes.
            remaining = max(MIN_LOAD_ESTIMATE_SECONDS,
                            self.placement.loading.max_seconds - elapsed)
        log.info("loading_external host=%s model=%s size_gb=%s started=%s", self.cfg.name,
                 model, size_gb, "omlx" if started is not None else "our clock")
        self.begin_loading(model, size_gb=size_gb, eta_seconds=remaining,
                           source="omlx", started_at=started,
                           # We are looking at the node while it reports the
                           # load, so `false` from here on means "finished".
                           seen_loading=True)

    def estimate_load_seconds(self, size_gb: float | None) -> float:
        """How long a load of `size_gb` may take on this host, in seconds.

        With a calibration attached this is the node's own measured curve
        (`ripple/calibration.py`), keyed by `node_id` so a renamed host keeps it;
        the safety factor and the clamp come from `placement.loading` and are the
        same either way. Without one — a bare host in a test, or a fleet whose
        store could not be read — the worst slope measured on the AS-5 night run
        (0.311 s/GB, docs/loading-state.md §3) is applied to every host, which is
        wrong for a node whose storage path differs. Either way the estimate may
        be too long (probes stay off a little longer), never too short.
        """
        ld = self.placement.loading
        if self.calibration is not None:
            return estimate(self.calibration, self.calibration_key(),
                            size_gb, safety_factor=ld.safety_factor,
                            max_seconds=ld.max_seconds, host=self.cfg.name)
        seconds = max(0.0, float(size_gb or 0.0)) * DEFAULT_LOAD_SECONDS_PER_GB
        seconds *= ld.safety_factor
        return float(min(max(seconds, MIN_LOAD_ESTIMATE_SECONDS), ld.max_seconds))

    # -- live counters -----------------------------------------------------
    def acquire(self, is_utility: bool = False) -> bool:
        """Take a place in this request's own budget (issue #193).

        Two budgets, two counters. `is_utility` is the class the caller already
        decided (`is_utility_path()` / `is_utility_type()`), so this method does
        not classify — it only counts, and refuses when the class's cap is spent.

        The caps come through `max_inflight` / `utility_budget`, which resolve the
        three sources once (the file's override, the node's own
        `max_concurrent_requests`, RIPPLE's default) and never return `None`. The
        "not set" state is resolved in that one property, so no comparison here
        can read it as 0 (a node that takes nothing) or as unlimited.
        """
        if is_utility:
            if self.inflight_utility >= self.utility_budget:
                return False
            self.inflight_utility += 1
            return True
        if self.inflight >= self.max_inflight:
            return False
        self.inflight += 1
        return True

    def release(self, is_utility: bool = False) -> None:
        """Give the place back to the budget it came from — never below zero."""
        if is_utility:
            self.inflight_utility = max(0, self.inflight_utility - 1)
            return
        self.inflight = max(0, self.inflight - 1)

    # -- drain (issue #70) --------------------------------------------------
    def begin_drain(self, seconds: float) -> None:
        """Leave the pool and start the countdown for the removal.

        `in_pool` turns False here, which is the *only* thing that makes a drain
        terminate: placement stops handing the node work, so `inflight` can only
        fall. `drain_deadline` is wall clock on purpose — `/healthz` shows the
        remaining seconds against `server_time`, so the page can count down
        without asking again.
        """
        now = time.time()
        self.draining = True
        self.drain_started_at = now
        self.drain_deadline = now + max(0.0, float(seconds))
        log.warning("drain_begin host=%s inflight=%d deadline_in=%.0fs",
                    self.cfg.name, self.inflight, max(0.0, float(seconds)))

    def end_drain(self) -> None:
        """The drain is over (the node left, or the operator put it back)."""
        if not self.draining:
            return
        self.draining = False
        self.drain_started_at = None
        self.drain_deadline = None

    @property
    def drain_remaining_seconds(self) -> float | None:
        if self.drain_deadline is None:
            return None
        return round(max(0.0, self.drain_deadline - time.time()), 2)

    def running_models(self) -> list[dict[str, Any]]:
        """What is still in flight, per model — the answer a timed-out drain gives.

        Read from the phase bookkeeping (issue #18), which is per (host, model)
        and updated on the request path: `pp` is a request between dispatch and
        its first token, `tg` one that is streaming. `inflight` alone would only
        say how many; a removal that has to give up must say *what* it is
        waiting for, or the operator cannot tell a stuck request from a busy one.
        """
        rows: list[dict[str, Any]] = []
        for model in sorted(self.phases):
            slot = self.phases[model] or {}
            prefill = int(slot.get(PHASE_PP, 0))
            decode = int(slot.get(PHASE_TG, 0))
            if prefill + decode <= 0:
                continue
            rows.append({"model": model, "inflight": prefill + decode,
                         "prefill": prefill, "decode": decode})
        return rows

    # -- request phase (issue #18) -----------------------------------------
    def model_phase(self, model: str) -> str | None:
        """What this node is doing with `model` right now: `pp`, `tg` or nothing.

        Read from RIPPLE's own bookkeeping of the requests it is running — the
        proxy marks the dispatch, the first token and the end. No probe, no
        extra call to oMLX: a node in a 26 s prefill looks exactly like an idle
        one over the network, which is the whole reason this state exists.

        `pp` only while a running request is still *inside* its prefill estimate
        (issue #211). A non-streaming request never reports a first token, so
        without the estimate it counted as prefill for its whole life — an hour
        of yellow blink for a request oMLX had long been decoding. A request
        without an estimate keeps the old meaning: `pp` until it ends.
        """
        slot = self.phases.get(model)
        if not slot:
            return None
        if slot.get(PHASE_PP) and self._prefilling(model):
            return PHASE_PP
        if slot.get(PHASE_PP) or slot.get(PHASE_TG):
            return PHASE_TG
        return None

    def _phase_clock(self) -> float:
        """The clock a prefill estimate is measured on.

        `time.monotonic`, never `time.time`: a wall-clock step (NTP) must not
        move a deadline by an hour, in either direction. `self.monotonic` is the
        seam — the same one the curve flush is throttled on, so a test drives
        both with one clock.
        """
        return float(self.monotonic())

    def _prefilling(self, model: str) -> bool:
        """Is at least one running `pp` request still before its estimate?

        One deadline per `pp` request that came with an estimate, so the ones
        without one are `pp` minus the list: they never expire, which is exactly
        the behaviour `begin_phase(model)` always had. A deadline in the future
        is a prefill; one at or past the clock is a request that is decoding
        without RIPPLE being able to see its first token.
        """
        slot = self.phases.get(model) or {}
        pending = int(slot.get(PHASE_PP, 0))
        deadlines = self._prefill_deadlines.get(model) or []
        if pending <= 0:
            return False
        if not deadlines:
            return True
        now = self._phase_clock()
        fresh = sum(1 for deadline in deadlines if deadline > now)
        return pending - len(deadlines) + fresh > 0

    def model_inflight(self, model: str) -> int:
        """Requests RIPPLE has in flight for `model` on this node — nothing else.

        `inflight` is the node's slot count: it says that *something* runs here,
        not what. The phase bookkeeping is per (host, model) — `begin_phase`
        runs right after `acquire()` and `end_phase` at the same release — so
        `pp + tg` is exactly this node's in-flight requests for one model. This
        is the number `/healthz` reports as `models[].hosts[].inflight`.

        A preload asks it to leave a serving model alone (issue #193): the
        host-wide counter would make every preload refuse while any other
        request runs, which is the opposite of a preload's job.
        """
        slot = self.phases.get(model) or {}
        return int(slot.get(PHASE_PP, 0)) + int(slot.get(PHASE_TG, 0))

    @property
    def phase(self) -> str | None:
        """The node's aggregate: prefill if any model prefills, else decode.

        Prefill wins because it is the phase an operator waits on and the one
        that produces no tokens at all — a node that is prefilling one model and
        decoding another is, from the outside, a node that is not answering.
        """
        decode = False
        for model in self.phases:
            phase = self.model_phase(model)
            if phase == PHASE_PP:
                return PHASE_PP
            if phase == PHASE_TG:
                decode = True
        return PHASE_TG if decode else None

    def begin_phase(self, model: str, prefill_seconds: float | None = None) -> str | None:
        """A request was dispatched: this model is prefilling from now on.

        `prefill_seconds` is RIPPLE's own estimate of how long *this* request
        will prefill (`prompt_tokens / pp_tps`, issue #211). With it the request
        stops counting as prefill once that estimate has passed, even if no
        first token was ever reported — the only honest way to describe a
        non-streaming generation RIPPLE cannot watch. Without it (the default)
        nothing changes: `pp` lasts until `note_first_token` or `end_phase`.

        A non-positive estimate is treated as no estimate at all: "prefills for
        zero seconds" would reclassify the request at the very first read, and a
        `pp` that never shows is worse than the old behaviour.
        """
        before = self.model_phase(model)
        now = self._tg_sync(model)
        self._seen.add(model)
        slot = self.phases.setdefault(model, {"pp": 0, "tg": 0})
        slot["pp"] += 1
        if prefill_seconds is not None and float(prefill_seconds) > 0:
            self._prefill_deadlines.setdefault(model, []).append(
                self._phase_clock() + float(prefill_seconds))
        self._note_phase(model, before)
        self._tg_checkpoint(model, now)
        return before

    def note_first_token(self, model: str) -> str | None:
        """The first token went out: this request is generating, not prefilling."""
        before = self.model_phase(model)
        now = self._tg_sync(model)
        slot = self.phases.setdefault(model, {"pp": 0, "tg": 0})
        if slot["pp"]:
            slot["pp"] -= 1
            self._drop_deadline(model)
        slot["tg"] += 1
        self._note_phase(model, before)
        self._tg_checkpoint(model, now)
        return before

    def end_phase(self, model: str, phase: str) -> str | None:
        """A request that was in `phase` is over (or went away).

        Idempotent in the sense that matters: a counter never goes below 0, and
        an unknown model is a no-op. The entry is dropped when the last request
        leaves, so `phases` holds only what is running.

        A request that was reclassified by its prefill estimate (issue #211) is
        still counted in `pp`, so the proxy keeps calling `end_phase(model,
        PHASE_PP)` for it and the count comes back to zero — the deadline is
        dropped with the same step, so nothing is left behind either.
        """
        before = self.model_phase(model)
        now = self._tg_sync(model)
        slot = self.phases.get(model)
        if slot is not None:
            key = PHASE_TG if phase == PHASE_TG else PHASE_PP
            if slot[key]:
                slot[key] -= 1
                if key == PHASE_PP:
                    self._drop_deadline(model)
            if not slot["pp"] and not slot["tg"]:
                self.phases.pop(model, None)
                self._prefill_deadlines.pop(model, None)
            self._tg_checkpoint(model, now)
        self._note_phase(model, before)
        return before

    # -- tg integral and per-request samples (issue #332) -------------------
    def _tg_sync(self, model: str, now: float | None = None) -> float:
        """Advance the tg time integral of `model` to `now` and return the time.

        `tg_eff(t)` is the `tg` count plus every `pp` request whose prefill
        estimate has passed (`_prefill_deadlines`, the same rule `_prefilling`
        reports): a non-streaming request is decoding from its deadline on even
        though its counter still sits in `pp`. Over `(base, now]` the integral
        therefore grows by `tg · (now - base)` plus, for each deadline `d`,
        `now - max(base, d)` when that is positive. Exact, no sampling tick.
        """
        moment = self._phase_clock() if now is None else float(now)
        base = self._tg_integral_at.get(model)
        if base is None:
            self._tg_integral_at[model] = moment
            self._tg_integral.setdefault(model, 0.0)
            return moment
        if moment > base:
            slot = self.phases.get(model) or {}
            tg = int(slot.get(PHASE_TG, 0))
            total = tg * (moment - base)
            for deadline in self._prefill_deadlines.get(model) or []:
                start = base if float(deadline) <= base else float(deadline)
                if moment > start:
                    total += moment - start
            self._tg_integral[model] = self._tg_integral.get(model, 0.0) + total
            self._tg_integral_at[model] = moment
        return self._tg_integral_at[model]

    def _tg_checkpoint(self, model: str, now: float) -> None:
        """Record the state at `now` so a past instant can be integrated later.

        Between two checkpoints no phase event happened, so the effective count
        is `tg` plus the deadlines that have passed since — the deadlines are
        stored with the checkpoint because the list is mutated by later events
        (`_drop_deadline`) and the past must not change with it.
        """
        slot = self.phases.get(model) or {}
        points = self._tg_points.get(model)
        if points is None:
            points = deque(maxlen=TG_POINT_CAP)
            self._tg_points[model] = points
        elif points and now < points[-1][0]:
            return                              # a stepped-back clock: keep order
        points.append((float(now), self._tg_integral.get(model, 0.0),
                       int(slot.get(PHASE_TG, 0)),
                       tuple(float(d) for d in self._prefill_deadlines.get(model) or ())))

    def _tg_integral_before(self, model: str, moment: float) -> float:
        """∫ tg_eff dt up to `moment` (monotonic), from the checkpoint history."""
        points = self._tg_points.get(model)
        if not points:
            return 0.0
        chosen = None
        for point in points:
            if point[0] <= moment:
                chosen = point
            else:
                break
        if chosen is None:
            # Before this host saw the model: nothing ran yet.
            return points[0][1]
        at, integral, tg, deadlines = chosen
        value = integral + tg * (moment - at)
        for deadline in deadlines:
            start = at if deadline <= at else deadline
            if moment > start:
                value += moment - start
        return value

    def decode_mark(self, model: str) -> tuple[float, float]:
        """The tg integral at the moment a request starts decoding (issue #332).

        Called by the stream path right after `note_first_token`: from here on
        the request itself is one of the `tg` streams, so the mean over its
        decode interval is `(I(now) - I(mark)) / (now - mark_t)`.
        """
        now = self._tg_sync(model)
        self._tg_checkpoint(model, now)
        return now, self._tg_integral.get(model, 0.0)

    def _drop_deadline(self, model: str) -> None:
        """Forget one prefill estimate — the oldest, i.e. the request that left.

        Deadlines are appended at dispatch, so index 0 is the request that has
        been running longest and the one whose estimate is nearest. Which one
        leaves does not change the answer to "is anything still prefilling":
        the list shrinks by one either way, and no request's deadline outlives
        the counter it belongs to.
        """
        deadlines = self._prefill_deadlines.get(model)
        if not deadlines:
            return
        deadlines.pop(0)
        if not deadlines:
            self._prefill_deadlines.pop(model, None)

    def _note_phase(self, model: str, before: str | None) -> None:
        after = self.model_phase(model)
        if after == before:
            return
        self.phase_switches += 1
        log.debug("phase host=%s model=%s %s->%s", self.cfg.name, model,
                  before or "idle", after or "idle")

    def record_tps(self, model: str, completion_tokens: int, seconds: float,
                   **timing: Any) -> None:
        """Decode rate, exponentially smoothed.

        One request is a noisy sample — a single long prefill or a burst of
        concurrent streams swings it by a factor of four (measured: the M3
        reported 3.9 tok/s while idle at 43.5). The rebind cost model decides
        with this number, so it must not jump on one request.

        `timing` is passed through to `record_rate` for the per-request curve
        sample (issue #332): the same completion, the same sample channel.
        """
        if completion_tokens <= 0 or seconds <= 0:
            return
        self.record_rate(model, completion_tokens / seconds, **timing)

    def record_rate(self, model: str, rate: float, *,
                    mark: tuple[float, float] | None = None,
                    decode_seconds: float | None = None,
                    duration_seconds: float | None = None,
                    prefill_seconds: float | None = None) -> None:
        """Record a decode rate that was measured elsewhere (oMLX reports one).

        Beside the EMA, the completion files one per-request curve sample
        (issue #332) when it knows the request's decode interval: `mark` is
        the `decode_mark()` captured at the first token (streaming), else
        `decode_seconds` is `usage.generation_duration` and the interval is
        read back from the tg integral's checkpoint history, else the prefill
        deadline (`duration_seconds`, `prefill_seconds`) is the decode start.
        Without any of them the EMA is updated exactly as before and no
        sample is filed — the ring stays the fallback for that level.
        """
        if rate <= 0:
            return
        m = self.metrics.setdefault(model, {})
        prev = m.get("tg_tps")
        m["tg_tps"] = round(rate, 1) if prev is None else round(prev + (rate - prev) * 0.3, 1)
        m["tg_samples"] = m.get("tg_samples", 0) + 1
        m["measured_at"] = round(time.time(), 1)
        self._record_request_sample(model, float(rate), mark=mark,
                                    decode_seconds=decode_seconds,
                                    duration_seconds=duration_seconds,
                                    prefill_seconds=prefill_seconds)

    def _record_request_sample(self, model: str, rate: float, *,
                               mark: tuple[float, float] | None = None,
                               decode_seconds: float | None = None,
                               duration_seconds: float | None = None,
                               prefill_seconds: float | None = None) -> int | None:
        """File one `(n_during_decode, rate)` sample at request completion.

        `n_during_decode` is the mean in-flight `tg` count over this request's
        decode interval — the integral of `tg_eff` across that interval divided
        by its length. The level is the rounded mean, at least 1: the curve is
        keyed by integer concurrency (`placement._curve_rate` reads `int(level)`),
        and a request that decoded is itself one stream even if the mean rounds
        below it. Returns the level, or None when no interval could be formed.
        """
        if self.is_utility_model(model):
            return None
        now = self._tg_sync(model)
        integral_now = self._tg_integral.get(model, 0.0)
        n_mean: float | None = None
        if mark is not None:
            started, start_integral = mark
            span = now - started
            if span > 0:
                n_mean = (integral_now - start_integral) / span
        elif decode_seconds is not None and decode_seconds > 0:
            started = now - float(decode_seconds)
            base = self._tg_integral_before(model, started)
            uncounted = 0.0
            if prefill_seconds is not None and duration_seconds is not None:
                # The request itself decoded in [started, now] even while the
                # phase counters still had it in `pp` (its estimate had not
                # expired): add the part of the interval the integral missed.
                own_deadline = now - float(duration_seconds) + float(prefill_seconds)
                uncounted = max(0.0, min(now, own_deadline) - started)
            n_mean = (integral_now - base + uncounted) / float(decode_seconds)
        elif (prefill_seconds is not None and duration_seconds is not None
              and duration_seconds > prefill_seconds):
            started = now - float(duration_seconds) + float(prefill_seconds)
            span = now - started
            base = self._tg_integral_before(model, started)
            n_mean = (integral_now - base) / span
        if n_mean is None or n_mean <= 0:
            return None
        level = max(1, int(n_mean + 0.5))
        ring = self.request_samples.get(model)
        if ring is None:
            ring = deque(maxlen=SAMPLE_CAP)
            self.request_samples[model] = ring
        seq = self._request_seq.get(model, 0) + 1
        self._request_seq[model] = seq
        ring.append((time.time(), level, round(rate, 1), seq))
        self._flush_curve(model)
        return level

    def _rate_age(self, model: str, moment: float) -> float | None:
        """Seconds since this model's rate was measured; `None` when unknown.

        `measured_at` is written by `record_rate` on the wall clock, so `moment`
        is a wall-clock reading too (unlike the phase estimate, which is
        monotonic). A stamp in the future — a test driving `now` against the
        real clock, or an NTP step back — gives a negative age and is therefore
        not stale: the comparison is `>`.
        """
        stamp = (self.metrics.get(model) or {}).get("measured_at")
        if stamp is None:
            return None
        return moment - float(stamp)

    def _rate_is_fresh(self, model: str, moment: float) -> bool:
        """Is this model's rate still a measurement of the bucket at `moment`?

        Unknown counts as fresh: a metrics dict that never carried a stamp (a
        test fixture, a counter restored by hand) has no age to judge, and
        reading it as stale would silently empty the chart for it. Only a stamp
        that is *older than `RATE_MAX_AGE_SECONDS`* says "this number belongs to
        a request that is over, or to one that has been decoding unmeasured ever
        since" (issue #211).
        """
        age = self._rate_age(model, moment)
        return age is None or age <= RATE_MAX_AGE_SECONDS

    # -- tachograph (issue #83) ---------------------------------------------
    def _model_streams(self, model: str) -> int:
        """How many of RIPPLE's streams this model is running on this node now.

        Read from the phase bookkeeping (issue #18), the same source the
        dashboard's dots use: `pp` counts requests between dispatch and their
        first token, `tg` those that are streaming. A request is a stream in
        both phases — it is the client waiting either way — so the sum is what
        the tachograph's `n` means.
        """
        slot = self.phases.get(model) or {}
        return int(slot.get(PHASE_PP, 0)) + int(slot.get(PHASE_TG, 0))

    def stream_counts(self) -> dict[str, int]:
        """Streams per model now, for the ledger's `stream_seconds` (#146).

        Same candidates and rules as `_sample_series`: `metrics ∪ phases ∪
        `_seen`, utility models skipped, a host whose last probe said `down`
        reports nothing. Only models with n > 0 are returned — a model at 0
        adds no bucket to the ledger.
        """
        if self.status == "down":
            return {}
        candidates = set(self.metrics) | set(self.phases) | self._seen
        out: dict[str, int] = {}
        for model in sorted(candidates):
            if self.is_utility_model(model):
                continue
            count = self._model_streams(model)
            if count > 0:
                out[model] = count
        return out

    def _sample_series(self, now: float | None = None) -> None:
        """Take one sample per model this host has seen (issue #83, #237).

        `n` is the stream count above, `rate` the decode rate the model last
        measured (`tg_tps`, already smoothed by `record_rate`). Both come from
        this process, so a sample is free.

        Three rules, and all of them are about not drawing what we do not know:

        * A model that has streams but **no rate yet** is sampled with `n` and
          `rate=None` — it ran, and `total = None` says "working, rate unknown"
          instead of inventing a number (issue #237; `series_entry` has carried
          that branch all along). `self.metrics` only gets a key in
          `record_rate`, so a model on its **first** request has streams in
          `phases` and nothing in `metrics`; the candidates are
          `metrics ∪ phases ∪ _seen`.
        * A host whose last probe said `down` samples nothing: the node is gone,
          and a 0 would draw it as idle instead of as absent. The line ends
          there, which is what the `null` is for.
        * A utility model — an embedding, a rerank — is not a chat thread and
          never enters the series. `begin_phase` runs for it too (the phase
          bookkeeping is not skipped), so it would otherwise sit there as a
          busy-unmeasured stream for as long as ingestion runs.

        `_seen` is what makes the unmeasured state **end**. A model that ran once
        without ever producing a rate — a cancelled or failed first request —
        leaves `phases` at `end_phase` and was never in `metrics`, so without it
        no further sample would be taken and its last bucket would stay `n > 0,
        total = None` for the whole window: the card would read "working" on an
        idle node for up to fifteen minutes. `_seen` is never pruned, and a
        model that is idle is sampled at `n = 0` — a real measurement of
        "nothing ran", one addition per tick.

        `n = 0` *is* sampled: a tick with nothing running is a real measurement
        (`total = 0` by the formula), and skipping it would leave the chart
        empty for sporadic traffic, where most buckets hold no stream. But it is
        sampled with `n` alone: `tg_tps` is an EMA that outlives the request that
        fed it, so passing it along at `n = 0` would file the rate of a *finished*
        stream into a bucket in which nothing ran (issue #83: `n=0` beside
        `per_thread=55.5`). The rate goes in only when a stream was running —
        `series_entry` enforces the same rule at the payload, this is where the
        lie would otherwise enter the mean.

        And a stream that *is* running is not enough on its own (issue #211):
        the EMA may be older than `RATE_MAX_AGE_SECONDS`, because the only
        request on the model is a non-streaming generation that has not finished
        yet. `n` alone is then the honest sample — the same rule as `n = 0`,
        applied to the case the old one missed.

        **A stale rate with a running stream is held, not dropped** (issue
        #219). While one turn decodes, nothing completes, so `tg_tps` keeps the
        last *measured* rate for the whole generation; past the window every
        tick would be rate-less, and a turn longer than a minute — most agent
        turns — was drawn as a hole exactly where one saturated stream is the
        news. `n` is measured, so `n · rate` with the last measured rate is a
        lower bound worth drawing: the sample goes in as `held`, `total` keeps
        the line solid, `per_thread` stays a gap, and the payload says the
        point was not measured here. The curve is untouched: `points()` leaves
        held buckets out, so a held rate never becomes a `rate_h(n)`.

        `now` is a test seam; the default is the wall clock.

        Since issue #332 the ring is the **chart's** store and the curve's
        fallback: a completed request files a per-request sample
        (`(n_during_decode, rate)`, `record_rate`) and `curve()` /
        `_flush_curve()` read that channel first, using these EMA buckets only
        for a level no request sample exists for.
        """
        if self.status == "down":
            return
        moment = time.time() if now is None else float(now)
        candidates = set(self.metrics) | set(self.phases) | self._seen
        for model in sorted(candidates):
            if self.is_utility_model(model):
                continue
            streams = self._model_streams(model)
            rate = (self.metrics.get(model) or {}).get("tg_tps")
            if not rate or rate <= 0:
                if streams > 0:
                    self.series_ring.add(model, streams, None, now=moment)
                    # The store files what a bucket **measured**; a sample
                    # without a rate measured nothing, so `points()` (which
                    # skips rate-less buckets anyway) has nothing new to say.
                    self._flush_curve(model)
                else:
                    self.series_ring.add(model, 0, None, now=moment)
                continue
            fresh = self._rate_is_fresh(model, moment)
            self.series_ring.add(model, streams,
                                 rate if streams > 0 else None,
                                 held=streams > 0 and not fresh,
                                 now=moment)
            # The ring is memory and dies with the process; the store is what
            # the next process prices a move with (issue #210).
            self._flush_curve(model)

    def _flush_curve(self, model: str) -> None:
        """File what the ring measured into the store — rarely, and only news.

        Three rules, and all of them are about the file being one document
        shared by the whole fleet:

        * at most once per `CURVE_FLUSH_SECONDS` per (host, model). The ring
          already holds an hour, and a single 5 s bucket does not need a write.
        * **only buckets not submitted yet** (issue #330): the ring keeps 900 s
          of 5 s buckets and re-submitting all of them every minute counted the
          same measurement over and over (`samples=150,616` on M5 level 1).
          The last submitted bucket index per model makes the flush
          incremental; a level's window count still has to pass
          `CURVE_MIN_BUCKETS` before any of its new buckets is recorded.
        * inside that, only a level whose rate moved more than
          `CURVE_FLUSH_MOVE` is recorded. A stable curve is already on disk; the
          file would otherwise claim a `measured_at` for a number nobody
          re-measured.

        `last_sample_at` is the newest submitted bucket's window, not the write
        moment. The store's own save is throttled globally (5 s), so a fleet
        whose hosts tick together writes once, not once per host. When that
        write is skipped the stamp is cleared again: the points are still in
        memory, and the next tick carries them instead of waiting a full minute.

        Since issue #332 the **per-request samples** are submitted first, one
        observation per completed request at its rounded mean decode level;
        ring buckets at a level a request sample covers are skipped (the EMA
        fallback only fills levels no request sample exists for).
        """
        store = self.curve_store
        if store is None:
            return
        clock = float(self.monotonic())
        last = self._curve_flushed.get(model)
        if last is not None and clock - last < CURVE_FLUSH_SECONDS:
            return
        self._curve_flushed[model] = clock
        node = self.curve_key()
        rows = self._curve_rows(SERIES_WINDOW_SECONDS, model)
        counts: dict[float, int] = {}
        for _row_model, level, _rate, _index in rows:
            counts[level] = counts.get(level, 0) + 1
        submitted = self._curve_submitted.get(model)
        newest = submitted if submitted is not None else -1
        fresh: dict[float, list[tuple[float, int]]] = {}
        for _row_model, level, rate, index in rows:
            if submitted is not None and index <= submitted:
                continue
            if index > newest:
                newest = index
            fresh.setdefault(level, []).append((rate, index))
        known = store.points(node, model)
        recorded = False
        # Issue #332: the request samples are the primary channel. Levels that
        # have one in the window are priced from them alone; the ring's EMA
        # buckets are the fallback only for a level no request sample covers.
        request_rows = self._request_rows(SERIES_WINDOW_SECONDS, model)
        levels_with_requests = {level for _m, level, _r, _a, _s in request_rows}
        submitted_seq = self._request_submitted.get(model, 0)
        new_seq = submitted_seq
        fresh_requests: dict[int, list[tuple[float, float]]] = {}
        cutoff = time.time() - SERIES_WINDOW_SECONDS
        for _row_model, level, rate, at, seq in request_rows:
            if seq > new_seq:
                new_seq = seq
            if seq <= submitted_seq or at < cutoff:
                continue
            fresh_requests.setdefault(level, []).append((rate, at))
        for level, items in sorted(fresh_requests.items()):
            rate = sum(item_rate for item_rate, _at in items) / len(items)
            old = known.get(float(level))
            if (old is not None and old.rate > 0
                    and abs(rate - old.rate) <= CURVE_FLUSH_MOVE * old.rate):
                continue
            newest_at = max(at for _rate, at in items)
            store.record(node, model, int(level), rate, len(items),
                         source="live", last_sample_at=_utc_stamp(newest_at))
            recorded = True
        self._request_submitted[model] = new_seq
        for level, items in fresh.items():
            if level in levels_with_requests:
                continue
            if counts.get(level, 0) < CURVE_MIN_BUCKETS:
                continue
            rate = sum(item_rate for item_rate, _index in items) / len(items)
            old = known.get(level)
            if (old is not None and old.rate > 0
                    and abs(rate - old.rate) <= CURVE_FLUSH_MOVE * old.rate):
                continue
            newest_sample = max(index for _rate, index in items)
            store.record(node, model, int(level), rate, len(items), source="live",
                         last_sample_at=_utc_stamp(
                             newest_sample * self.series_ring.bucket_s))
            recorded = True
        self._curve_submitted[model] = newest
        if recorded or store.dirty:
            if not store.save(now=clock) and store.dirty:
                self._curve_flushed.pop(model, None)

    def series_bundle(self, window_s: float | None = None) -> tuple[list[dict], dict]:
        """The served series and the node aggregate over it — one call, one clock.

        `SeriesRing.digest()` reads the wall clock itself, so two calls in one
        request can land in different buckets: `series` and `series_node` in one
        payload would then be one index apart and the card would read a rate out
        of the wrong bucket of the arrays it draws. Both therefore come from
        **one** `digest()` with one `now`, and the aggregate states the window
        the arrays actually cover — the clamped one (`window_of`), never the raw
        `?window=` argument, which `digest` reduces to `points · bucket_s`.

        `rate_ages` arrives as data because `measured_at` lives in `metrics` and
        not in the ring: `stats.node_series` stays pure, and this host is the
        only place that holds both halves. The ages are measured against the same
        `now` the buckets were cut with.

        The derivation (`total = n · per_thread`, the four-state partition) lives
        in `stats.series_entry` / `stats.node_series`, not here.
        """
        now = time.time()
        entries = self.series_ring.digest(
            SERIES_WINDOW_SECONDS if window_s is None else window_s, now=now)
        node = node_series(entries, window_s=self.series_ring.window_of(window_s),
                           bucket_s=self.series_ring.bucket_s, now=now,
                           last_at=self.series_ring.last_at,
                           rate_ages={m: self._rate_age(m, now)
                                      for m in self.series_ring.models()})
        return entries, node

    # -- concurrency curve and relative load (issue #80) ---------------------
    def curve(self, window_s: float | None = None,
              model: str | None = None) -> dict[float, float]:
        """`rate_h(n)`: the measured per-stream rate at concurrency `n`.

        Since issue #332 the primary source is the **per-request sample
        channel**: every completed request files one `(n_during_decode, rate)`
        at the rounded mean `tg` concurrency it decoded through, so the level is
        the concurrency of the decode interval and not whatever `n` happened to
        be at the completion instant. The ring below is the **fallback** for a
        level no request sample covers yet.

        Grouped from the ring by `n`, `rate` is the mean of the per-thread rates
        of the buckets at that `n`. Only **clean** buckets are measurement
        points:

        * `n >= 1` — a bucket in which nothing ran has no per-stream rate; its
          `n = 0` is a statement about the host being idle, not about `rate_h`.
        * `n == round(n)` — a bucket whose 5 s window held one idle and one busy
          tick has a mean count of, say, 1.5. That is an artefact of the bucket
          width, not a concurrency level the node ever ran at, so it is not a
          point either.

        And a point exists only once at least `CURVE_MIN_BUCKETS` clean buckets
        agree on that `n`: one bucket is an anecdote, and the optimizer must not
        divide by an anecdote. Fewer than that and the level is simply absent
        from the dict — the honest answer is "not measured yet".

        The default window is the one `/healthz` serves (`SERIES_WINDOW_SECONDS`);
        the ring holds an hour, so a caller may ask for more.

        `model=None` is the node's own answer, across every model it ran: one
        curve per host, which is what `/healthz` reports. A node serves models of
        very different speeds (a 400 GB DeepSeek and a 9B Qwen on the same box),
        and their curves are not comparable — a mean over both would describe
        neither. So a caller that decides about *one* model passes it, and gets
        that model's curve alone (issue #80); the level is then simply absent
        until that model has been measured.

        Since issue #210 the answer is a **merge**: the ring's live points win
        per level, and the persisted store (`ripple/curve.py`) fills the levels
        the ring has none for. That is what lets a restart keep its price list —
        before it, an empty ring meant `no_curve` until the node had run a model
        three times at the same concurrency. The merge changes no rule above: a
        level the ring measured still needs its `CURVE_MIN_BUCKETS` buckets, and
        a level only the file knows is still a measurement, just an older one.
        """
        window = SERIES_WINDOW_SECONDS if window_s is None else window_s
        live = {level: round(mean, 1)
                for level, (mean, _count) in
                self._request_curve(window, model).items()}
        for level, (mean, _count) in self._ring_curve(window, model).items():
            live.setdefault(level, round(mean, 1))
        persisted = self._persisted_curve(model)
        if persisted:
            # Live wins at a level both know: it is the same machine *now*.
            persisted.update(live)
            return dict(sorted(persisted.items()))
        return dict(sorted(live.items()))

    def _request_rows(self, window: float, model: str | None = None
                      ) -> list[tuple[str, int, float, float, int]]:
        """Per-request samples inside the window: `(model, level, rate, at, seq)`.

        The channel beside the 5 s ring (issue #332): a completed request is one
        observation at the mean concurrency it decoded through, not an average
        over a bucket. `at` is the wall-clock completion, the same clock the
        ring's window is cut on.
        """
        cutoff = time.time() - float(window)
        rows: list[tuple[str, int, float, float, int]] = []
        for row_model in sorted(self.request_samples):
            if model is not None and row_model != model:
                continue
            for at, level, rate, seq in self.request_samples[row_model]:
                if at < cutoff:
                    continue
                rows.append((row_model, level, rate, at, seq))
        return rows

    def _request_curve(self, window: float, model: str | None
                       ) -> dict[float, tuple[float, int]]:
        """`rate_h(n)` from the per-request samples: mean rate and sample count.

        One completed request is already a measurement of its decode interval
        (unlike a 5 s bucket, which needs `CURVE_MIN_BUCKETS` of them), so a
        level exists as soon as one request decoded at it. The mean is over
        the requests that landed on that integer level.
        """
        grouped: dict[int, list[float]] = {}
        for _row_model, level, rate, _at, _seq in self._request_rows(window, model):
            grouped.setdefault(level, []).append(rate)
        return {float(level): (sum(rates) / len(rates), len(rates))
                for level, rates in grouped.items()}

    def _curve_rows(self, window: float, model: str | None) -> list[tuple[str, float, float, int]]:
        """Clean rate-carrying buckets of the ring, with their bucket index.

        One definition of what a clean bucket is for both `curve()` and the
        incremental flush (issue #330): `n >= 1`, an integer `n`, a measured
        (non-held) rate. There is deliberately no read-time freshness gate
        here: a 60 s gap without a completion used to wipe the whole 900 s ring
        because the *model's* EMA aged, even though every bucket in the ring
        was a real measurement. The sample side already refuses a stale rate
        (filing it as `held`), and `SeriesRing.points()` leaves held buckets
        out.
        """
        rows: list[tuple[str, float, float, int]] = []
        for row_model, n, rate, index in self.series_ring.points_since(window):
            if model is not None and row_model != model:
                continue
            if n < 1 or n != round(n):
                continue
            rows.append((row_model, float(round(n)), rate, index))
        return rows

    def _ring_curve(self, window: float,
                    model: str | None) -> dict[float, tuple[float, int]]:
        """The ring's own `rate_h(n)`: the mean rate and the buckets behind it.

        Split out of `curve()` for the flush (issue #210): the store needs the
        bucket count as `samples` for its weighted mean, and recomputing the
        grouping there would be the second place that decides what a clean
        bucket is.

        Held buckets are not measurements and are already excluded by
        `SeriesRing.points()`; the read-time freshness filter that used to sit
        here (#211) was per model, not per bucket, and is gone (#330).
        """
        grouped: dict[float, list[float]] = {}
        for _row_model, level, rate, _index in self._curve_rows(window, model):
            grouped.setdefault(level, []).append(rate)
        return {n: (sum(rates) / len(rates), len(rates))
                for n, rates in grouped.items()
                if len(rates) >= CURVE_MIN_BUCKETS}

    def curve_weights(self, model: str | None = None) -> dict[float, float]:
        """How many samples stand behind each level of `curve()` — PAV weights.

        The same merge `curve()` does: the ring's live bucket count wins per
        level, the store's `samples` fills the levels the ring has none for.
        With `model=None` the weights are summed across models, matching the
        mean `curve()` reports there. Used by `placement._curve_rate` so its
        isotonic repair is sample-weighted: a level backed by 3 buckets does
        not outvote one backed by 300.
        """
        live = {level: float(count)
                for level, (_mean, count) in
                self._request_curve(SERIES_WINDOW_SECONDS, model).items()}
        for level, (_mean, count) in self._ring_curve(SERIES_WINDOW_SECONDS, model).items():
            live.setdefault(level, float(count))
        store = self.curve_store
        if store is None:
            return dict(sorted(live.items()))
        node = self.curve_key()
        if model is not None:
            persisted = {level: float(point.samples)
                         for level, point in store.points(node, model).items()}
        else:
            grouped: dict[float, list[float]] = {}
            for name in store.models(node):
                for level, point in store.points(node, name).items():
                    grouped.setdefault(level, []).append(float(point.samples))
            persisted = {level: sum(weights) for level, weights in grouped.items()}
        if persisted:
            persisted.update(live)
            return dict(sorted(persisted.items()))
        return dict(sorted(live.items()))

    def _persisted_curve(self, model: str | None) -> dict[float, float]:
        """The store's levels for this node, as `curve()` would report them.

        `model=None` is the node's answer across every model, the same question
        the ring answers without a model: the level is the plain mean of the
        models' persisted rates, exactly as the live curve means buckets of
        different models. It is the number nobody should decide on, but it is
        the number `/healthz` has always shown for that question.
        """
        store = self.curve_store
        if store is None:
            return {}
        node = self.curve_key()
        if model is not None:
            return {level: point.rate
                    for level, point in store.points(node, model).items()}
        grouped: dict[float, list[float]] = {}
        for name in store.models(node):
            for level, point in store.points(node, name).items():
                grouped.setdefault(level, []).append(point.rate)
        return {level: round(sum(rates) / len(rates), 1)
                for level, rates in grouped.items()}

    def curve_key(self) -> str:
        """The store key for this node: its verified `node_id`, else its name.

        The id is what survives a rename and what a second instance of RIPPLE
        would also read off the node; a host that never answered identity has
        only the name the operator gave it, and a name is still better than a
        curve filed under nothing.
        """
        return self.cfg.node_id or self.node_id_seen or self.cfg.name

    def curve_levels(self, model: str | None = None) -> list[int]:
        """The integer concurrency levels the merged curve has a point for.

        Exactly the keys of `curve()`: a level the ring has lost but the store
        remembers is still a level the optimizer may divide by, and `/healthz`
        (wave 3) reports this list instead of re-deriving it.

        A level the ring only knows from a held bucket is not one of them: the
        sample side files a stale EMA as `held`, and `SeriesRing.points()`
        leaves held buckets out — "not measured now" rather than a number
        carried over from a request that ended an hour ago (issue #211). The
        read side does not re-judge a bucket by the model's current EMA age
        (#330): three clean buckets are a measurement even if no completion
        followed for a minute.
        """
        return [int(level) for level in self.curve(model=model)]

    def curve_measured_at(self, model: str | None = None) -> str | None:
        """The newest `measured_at` behind the levels in force (issue #223).

        The card said `1–4 parallel` next to a rate cell that read "no
        measurement", and both were true: the levels come from the curve store,
        which survives a restart, while the series ring starts empty in every
        process. One scalar is all the page needs to say which is which — the
        newest stamp among the levels `curve()` has, never the per-level rates
        (`/healthz` is polled every 2 s and does not need the store).

        `None` when there is no curve at all, and also for a level the ring has
        measured but the store has not stamped yet (the flush writes it on the
        next tick): "not dated" is the honest answer there, not a made-up
        "now". The store writes one fixed shape (`2026-12-05T10:00:00Z`), so
        the string maximum is the time maximum.
        """
        levels = self.curve(model=model)
        store = self.curve_store
        if not levels or store is None:
            return None
        node = self.curve_key()
        names = [model] if model is not None else store.models(node)
        stamps = [point.measured_at
                  for name in names
                  for level, point in store.points(node, name).items()
                  if level in levels]
        return max(stamps) if stamps else None

    def capability_rate(self, model: str | None = None) -> float | None:
        """The single-stream rate `rate_h(1)` — the denominator of the load.

        `None` when the curve has no measured `n = 1` point yet. A fresh process
        (or a node that has not decoded anything since the restart) answers
        `None` here, and every caller must treat that as "not measurable" rather
        than as zero: there is nothing to divide by. `model` is passed through to
        `curve()`; without it the answer is the node's, across all models.
        """
        return self.curve(model=model).get(1.0)

    def relative_load(self, model: str | None = None) -> float | None:
        """How loaded this host is, as `1 − per_request_rate / capability_rate`.

        `per_request_rate` is the current EMA (`metrics[model]["tg_tps"]`) of the
        model this host **serves** — the one with the most rate-carrying buckets
        in the window (ties broken by name, so the answer is stable). The
        capability rate is the host's own single-stream rate from `curve()[1]`.

        The ratio is `0` at no load and approaches `1` as the stream slows toward
        the rate a single stream gets: 77.4 tok/s alone against 64.7 tok/s now is
        `1 − 64.7 / 77.4 = 0.164`, i.e. about 16 % of the headroom is gone.

        `None` whenever either number is missing — no curve, no measured rate on
        the served model — because there is nothing honest to report then, and
        certainly nothing to divide by.

        With `model`, the ratio is that model's alone: its curve is the
        denominator and its own EMA the numerator, no "served model" guess. The
        optimizer asks this way, because a thread carries a model and a move is
        decided on the curve of *that* model (issue #80).

        The result is **clamped to 0..1**: an EMA can sit briefly above the
        single-stream rate (one fast request, or a bucket that averaged a lull
        into the capability point), and a negative "load" would read as spare
        capacity that does not exist. Over 1 is equally meaningless — the
        formula's ceiling is "no faster than one stream".
        """
        curve = self.curve(model=model)
        capability = curve.get(1.0)
        if not capability or capability <= 0:
            return None
        if model is not None:
            rate = float((self.metrics.get(model) or {}).get("tg_tps") or 0.0)
            if rate <= 0:
                return None
            return round(min(1.0, max(0.0, 1.0 - rate / float(capability))), 4)
        buckets: dict[str, int] = {}
        for row_model, _n, _rate in self.series_ring.points():
            buckets[row_model] = buckets.get(row_model, 0) + 1
        served = sorted(((count, model) for model, count in buckets.items()
                         if (self.metrics.get(model) or {}).get("tg_tps")),
                        key=lambda item: (-item[0], item[1]))
        if not served:
            return None
        rate = float((self.metrics.get(served[0][1]) or {}).get("tg_tps") or 0.0)
        if rate <= 0:
            return None
        return round(min(1.0, max(0.0, 1.0 - rate / float(capability))), 4)

    def model_policy_state(self, model: str) -> str:
        """The one state of this (host, model) pair — four values, one decision.

        A rule in the store wins (``policy_source == "store"``); otherwise the
        seed decides: a host whose `config.yaml` list names the model is
        ``in_service``, one whose list does not is ``unlisted``
        (``policy_source == "seed"``). A host with **no** seed — an empty
        `hosts.<n>.models` — leaves everything it offers in service, which is
        what that list has always meant; `ripple doctor` warns about it, because
        such a node approves a model nobody wrote down (issue #257).

        This is the whole routing rule: ``permitted == (state == "in_service")``.
        There is no second list to AND it with any more — #256's allow-list and
        the rule were two controls with the same effect, and this method is the
        one place that answers either of them.
        """
        if self.policy is not None:
            rule = self.policy.rule(self.cfg.name, model)
            if rule is not None:
                return rule.level
        if not self.cfg.models or model in self.cfg.models:
            return "in_service"
        return "unlisted"

    def policy_source(self, model: str) -> str:
        """Where `model_policy_state()` got its answer: `store` or `seed`.

        `/healthz` reports this next to the state, so a page can say why a model
        reads as `unlisted` without re-deriving the precedence: `store` means
        somebody decided this pair, `seed` means nobody did and
        `config.yaml → hosts.<n>.models` answered.
        """
        if self.policy is not None and self.policy.rule(self.cfg.name, model) is not None:
            return "store"
        return "seed"

    def model_hidden(self, model: str) -> bool:
        """Is `model` kept out of `/v1/models` on this host — `hidden`/`unlisted`?

        The state question, asked where the answer is about a host (issue #257):
        `ModelPolicy.hides()` can only speak for a stored rule, and an
        `unlisted` model the seed denies has no rule at all.
        """
        return self.model_policy_state(model) in HIDING_LEVELS

    def model_permitted(self, model: str) -> bool:
        """Is this model permitted on this host at all — `state == in_service`?

        One gate, not two (issue #257): the allow-list and the rule are the same
        decision now, and `model_policy_state()` is where it is made. Not the
        node's own list — that is `model_available()`'s second gate, and the two
        are asked separately where the difference decides the answer (issue #53:
        an unreadable list is a 503, a model the node does not carry a 404).
        """
        return self.model_policy_state(model) == "in_service"

    def model_available(self, model: str) -> bool:
        """May RIPPLE dispatch `model` to this host?

        Two gates: the policy state (``in_service`` — see
        `model_policy_state()`) and whether oMLX actually lists the model here.
        """
        return self.model_permitted(model) and model in self.models

    def model_routable(self, model: str) -> bool:
        """Can this host serve `model` *right now* — the availability column?

        A different question from `model_available()`, and the difference is the
        whole of issue #116: `model_available()` answers "would RIPPLE send a
        request here", which includes a cold load (placement accepts a host that
        lists the model and has room — `placement.rebind` adds the residency
        gate itself). The page's availability column claims something stronger:
        that this node holds the model. A listed-but-cold entry therefore read as
        routable next to a `loaded: false` in the residency column — and for a
        several-hundred-GB model that claim is the difference between a rebind
        and a cold load.

        Three gates, all of them facts about *now*: the dispatch predicate, the
        node's own `loaded` flag, and a readable model list (issue #53 — a list
        that could not be read says nothing about residency, and "unknown" is not
        "yes").

        The eviction lock (issue #21) is deliberately **not** an input. A lock is
        a veto on an unload, never evidence that something is loaded; reading it
        here would make a locked, cold model look resident, which is exactly the
        report this predicate exists to answer.
        """
        if not self.model_available(model):
            return False
        if self.model_list_unreadable:
            return False
        info = self.models.get(model)
        return bool(info is not None and info.loaded)

    def model_builtin(self, model: str) -> bool:
        """Is `model` an oMLX builtin rather than a model — a virtual engine?

        Derived from what the node itself reports (`/v1/models/status` →
        `engine_type`, kept on `ModelInfo`), never from a list of ids in this
        repository (issue #118). MarkItDown is the only such engine today: it is
        resident everywhere, occupies no weights, is in no allow-list, and no
        request is ever routed to it.

        Three consequences, all of them elsewhere: it is reported as locked
        everywhere without an entry in the policy file, `DELETE
        /admin/models/{model}/lock` refuses with `409 lock_builtin`, and the
        dashboard disables its padlock and offers no policy control for it.

        An empty `engine_type` is "the node did not say", so a node whose model
        list could not be read reports nothing as a builtin — the same honest
        "unknown" the rest of this class uses for an unreadable list.
        """
        info = self.models.get(model)
        return bool(info is not None
                    and info.engine_type.strip().lower() in VIRTUAL_ENGINES)

    def model_type(self, model: str) -> str:
        """What the node says `model` is: `llm`, `embedding`, `vlm`… (issue #193).

        Two sources, one fact, and a fixed precedence: a fresh `ModelInfo` wins,
        the list map is the fallback. The order is not cosmetic — `models` is
        replaced by the `/v1/models/status` answer on every probe, and that
        endpoint does not carry `model_type`, so the map is what keeps the type
        alive once a model is resident. On a version whose status answer *does*
        carry it, the map is simply never consulted.

        Both are rewritten on every probe, so neither can outlive the answer it
        came from. An empty string is "the node did not say" — never a guess at
        `llm`.
        """
        info = self.models.get(model)
        if info is not None and info.model_type:
            return info.model_type
        return self.listed_types.get(model, "")

    def resident_size(self, model: str) -> SizeEstimate:
        """The bytes oMLX plans to hold resident for `model` on this node (#318).

        `self.models` carries the status answer (`loaded`, `estimated_size`,
        `resident_estimated_size`); `offload_info` carries the admin table
        bytes and settings. A profile row repeats its base model's size fields
        and has no engine of its own, so its offload metadata is the base
        model's — looking the profile up under its own id would miss the table
        bytes. A model the node does not list is `unknown`, never a guess.
        """
        info = self.models.get(model)
        if info is None:
            return SizeEstimate(bytes=None, source="unknown", uncertain=False)
        offload = self.offload_info.get(model)
        if info.source_model_id:
            offload = self.offload_info.get(info.source_model_id, offload)
        return derive_resident_size(info, offload)

    # -- what is not a chat thread (issue #237) ------------------------------
    def note_utility(self, model: str) -> None:
        """Remember that this host took a utility request for `model`.

        Written at the dispatch site, right before `begin_phase`, because only
        then is there a host: placement has run and a retry hop has landed. The
        host that served the call is the host whose series must not see it.
        """
        self._utility_models.add(model)

    def is_utility_model(self, model: str) -> bool:
        """Whether `model` on this host is utility work, not a chat thread.

        Two sources, because the dispatcher classifies a request by **path or by
        any host's model type** and neither alone is enough here: an embeddings
        call to a model the node calls `llm` is utility by path only (that is
        `note_utility`), and a model the node types `embedding` is utility even
        if no request has been noted yet. An empty type is "the node did not
        say", never utility — `is_utility_type` says so.
        """
        return model in self._utility_models or is_utility_type(self.model_type(model))

    # -- preload forecast (issue #119) --------------------------------------
    def _forecast(self, model: str) -> _LoadForecast:
        """The one arithmetic: what loading `model` here costs (issue #251).

        Every question about a load that has not happened is answered here and
        nowhere else — `preload_forecast()` and `loadable()` are projections of
        this object, so the lock view, the preload and the `loadable` column can
        never disagree about the same node (`ripple/proxy.py:1339`).

        The arithmetic is oMLX's own (`placement.residency_tier`, FA-18): the
        `resident_size()` of everything resident plus the model, against
        `hard_threshold × ceiling`, evicting in LRU order until it fits. A
        preload of a *locked* model is allowed to displace an unlocked one —
        that is the operator's intent, the lock is the promise that the model is
        there — but a second locked or pinned model is never taken for it, and
        neither is one that is serving a request (issue #193): unloading a model
        mid-request is not a cost the operator agreed to when the lock was set.

        The in-flight test is per model (`model_inflight`), not the node's
        `inflight`: a preload on a node that happens to be answering a request
        for some *other* model is exactly the case a preload exists for.

        A model the serving member reports as a distributed engine is refused
        outright (issue #194): its shard is not a model size, and pricing it
        against one machine's ceiling would be arithmetic about the wrong
        object. A load there is oMLX's job — the deployment is activated in the
        engine, not by a request. It is refused *and* `unknown`, because "does
        it fit without evicting anything" is not a question this machine can
        answer about a shard.

        Three outcomes, and the caller picks the projection: `refusal` set (the
        load cannot be made), `unknown` set (no resident size, no ceiling,
        guard off — nobody asked, see `docs/routing-state.md:107`), or a plain
        `evicts` list (it fits, evicting those first, possibly none).
        """
        serving = self.serving_member
        if serving is not None and model in serving.distributed:
            machines = self.world_size or len(self.members)
            return _LoadForecast(
                refusal=(f"cluster: {model} runs as a deployment over {machines} "
                         "machines; RIPPLE cannot load it"), unknown=True)
        size = self.resident_size(model)
        if size.bytes is None:
            return _LoadForecast(unknown=True)
        if not self.ceiling_bytes or not self.guard_enabled:
            return _LoadForecast(unknown=True)
        target = self.cfg.hard_threshold * self.ceiling_bytes
        loaded = [m for m in self.models.values() if m.loaded and m.id != model]

        # One engine, counted once (GitHub #48, issue #195). oMLX lists every
        # warm profile row (`X:agent`, `X:think-1m`, …) as its own loaded model
        # carrying the base engine's *full* estimated size and naming the engine
        # it belongs to in `source_model_id`. Summing rows forecast one whale
        # five times: 565 GiB against a 242 GiB ceiling while the node honestly
        # reported 81.8 GiB used, so a 0.665 GiB embedding request "would evict
        # the pinned engine" and nothing could cold-load anywhere (#195). The
        # forecast owes the reader the arithmetic `placement.py:171-186` already
        # does — the same grouping, so the two forecasts price one node alike.
        groups: dict[str, list[ModelInfo]] = {}
        for m in loaded:
            groups.setdefault(m.source_model_id or m.id, []).append(m)

        def engine_size(rows: list[ModelInfo]) -> int:
            # The base row is the one that points at no other engine; a profile
            # row carries the engine's own size, so either one answers.
            base = next((r for r in rows if not r.source_model_id), rows[0])
            return self.resident_size(base.id).bytes or 0

        resident = sum(engine_size(rows) for rows in groups.values())
        # A profile of an engine that is already warm borrows its memory: those
        # bytes are resident and the load adds none of its own, so it displaces
        # nothing — the very rule `residency_tier()` uses for `adds_bytes`
        # (`ripple/placement.py:184`). Asking the eviction question here would
        # let a request for `X:agent` evict the `X` it runs on.
        info = self.models.get(model)
        if (info.source_model_id or info.id) in groups:
            return _LoadForecast()
        needed = resident + size.bytes
        if needed <= target:
            return _LoadForecast()

        evicts: list[str] = []
        blocked_locked: list[str] = []
        blocked_pinned: list[str] = []
        blocked_busy: list[str] = []
        remaining = needed
        # Per engine, coldest first: a profile row's bytes belong to its base
        # engine, so the group's most recent use is the engine's (`max`, as
        # `placement.py:227` reads it) and only a whole group can be unloaded.
        for rows in sorted(groups.values(),
                           key=lambda rows: max(r.last_access or 0.0 for r in rows)):
            if remaining <= target:
                break
            locked = [r.id for r in rows
                      if self.policy is not None and self.policy.locked(r.id)]
            if locked:
                blocked_locked.extend(locked)
                continue
            pinned = [r.id for r in rows if r.pinned]
            if pinned:
                blocked_pinned.extend(pinned)
                continue
            busy = [r.id for r in rows if self.model_inflight(r.id) > 0]
            if busy:
                # The model is answering right now (issue #193). A lock may cost
                # an idle model its residency, never a request its stream.
                blocked_busy.extend(busy)
                continue
            evicts.extend(r.id for r in rows)
            remaining -= engine_size(rows)
        if remaining <= target:
            return _LoadForecast(evicts=evicts)
        # Everything that can go is gone and the model still does not fit. The
        # number an operator can act on is what would be left for it.
        free = max(0, target - (remaining - size.bytes))
        reason = (f"does not fit: {size.bytes / 1e9:.1f} GB needed, "
                  f"{free / 1e9:.1f} GB free")
        if evicts:
            reason += f" after evicting {', '.join(evicts)}"
        if blocked_locked:
            reason += f"; {', '.join(blocked_locked)} is locked and cannot be evicted"
        if blocked_pinned:
            reason += f"; {', '.join(blocked_pinned)} is pinned on the node"
        if blocked_busy:
            reason += f"; {', '.join(blocked_busy)} is serving a request"
        return _LoadForecast(evicts=evicts, refusal=reason)

    def preload_forecast(self, model: str) -> tuple[list[str], str | None]:
        """What loading `model` here would displace — or why it cannot fit.

        Returns `(evicts, None)` when the load fits (evicting `evicts` first),
        `([], None)` when there is no forecast to make (unknown size, no ceiling,
        guard off — the node then decides), and `([...], reason)` when it does
        not fit, with the sentence the dashboard and the log show.

        This tuple is the shape the two callers have always read — the lock view
        (`ripple/proxy.py:1369`) and the preload itself (`ripple/hosts.py:3132`)
        — and it deliberately does **not** grow a third state: `([], None)`
        covers both "it fits" and "nobody asked", because a caller that treats
        "no forecast" as a warning would warn on every guardless node. The
        arithmetic lives in `_forecast()`; a caller that has to tell the two
        apart asks `loadable()`, which is the same answer without the
        collapse.
        """
        forecast = self._forecast(model)
        if forecast.refusal is not None:
            return forecast.evicts, forecast.refusal
        if forecast.unknown:
            return [], None
        return forecast.evicts, None

    def loadable(self, model: str) -> bool | None:
        """Does `model` fit on this host **without evicting anything**?

        `True` when it does, `False` when it does not — including when it would
        fit after an eviction: the question is "does it fit as the node is", not
        "can room be made", because the second answer costs a resident model its
        residency and that is a decision only the preload path makes. `None`
        when there is no forecast at all: guard off, no ceiling, no resident
        size, or a cluster engine whose shard is not a model size
        (`_forecast`, `ripple/hosts.py:2516`). Guard off means the question is
        unanswered, not yes (`docs/routing-state.md:107`).

        The difference to `preload_forecast()` is exactly that last case: the
        tuple folds "it fits" and "no forecast" into `([], None)` for the two
        callers that must not care, while this method keeps them apart — issue
        #243 needs the distinction to paint a `loadable` column that says
        "unknown" where the node would in fact check nothing before loading.
        Both read one arithmetic (`_forecast()`), so they cannot contradict each
        other; they only differ in what they report when nobody asked.
        """
        forecast = self._forecast(model)
        if forecast.unknown:
            return None
        return forecast.refusal is None and not forecast.evicts

    def note_preload(self, model: str, *, state: str, reason: str | None = None,
                     size_gb: float | None = None, evicts: list[str] | None = None,
                     displaced: list[str] | None = None, by: str = "preload") -> dict:
        """Record one preload attempt for the dashboard and the log (issue #119).

        One entry per model, the newer attempt replacing the older one: a page
        that showed every attempt of the day would bury the one that matters.
        `state` is `loading`, `loaded` or `failed`; a failure carries the
        sentence the operator acts on, and there is no retry — the next attempt
        is the next healthy transition, not a loop.
        """
        record = self.preloads.get(model) or {"model": model, "started_at": time.time(),
                                              "finished_at": None, "reason": None,
                                              "displaced": [], "evicts": [],
                                              "size_gb": None}
        record.update(state=state, by=by)
        # A new attempt starts without the sentence of the last one: a failure
        # text left over from an earlier transition would read as if this load
        # had already failed.
        record["reason"] = reason
        if size_gb is not None:
            record["size_gb"] = size_gb
        if evicts is not None:
            record["evicts"] = list(evicts)
        if displaced is not None:
            record["displaced"] = list(displaced)
        if state in ("loaded", "failed"):
            record["finished_at"] = time.time()
        self.preloads[model] = record
        return record

    @property
    def model_list_unreadable(self) -> bool:
        """Is the node's model list unusable as evidence of what it carries?

        True when it was never read or when the last attempt failed (issue #53):
        `models` is then empty or stale, and "not in it" says nothing about the
        node. `model_available()` still answers False for such a host — dispatch
        must not start on a guess — but placement reports a 503 with the cause
        instead of the 404 that means "this model does not exist".
        """
        return self.models_read_at is None or self.models_error is not None

    def used_bytes_measured(self) -> int | None:
        """Sum of `actual_size` over the resident models — the measured base.

        The second base next to `used_bytes`, never mixed with it
        (`docs/dashboard-design.md` §5): `used_bytes` is oMLX's own
        `engine_pool.current_model_memory` from `/health`, i.e. the sum of the
        *estimated* sizes, and it is what the guard, placement and eviction
        decide on. This one is the sum of what `/v1/models/status` reports as
        `actual_size` after the load — the number the card shows, because it is
        the only one that was measured rather than configured.

        A row with a `source_model_id` is a *profile* of another model
        (`X:agent`, `X:think-1m`): oMLX builds it as a copy of the source
        model's status, so it repeats that engine's `actual_size` while
        occupying no memory of its own. Counting it would charge one engine
        once per profile and could put the card above the ceiling while
        oMLX's own number sat at 40 % (issue #195). Only the payload's field
        decides this — never the id's shape.

        A model without an `actual_size` contributes nothing (it is skipped, not
        counted as zero), and a reported zero *is* a contribution: a resident
        model that occupies nothing (a tokenizer-only entry) must not make the
        sum look unknown. `None` when no resident model reports a size at all —
        that is "not measured", not "empty", and the caller falls back to
        `used_bytes`.
        """
        sizes = [m.actual_size for m in self.models.values()
                 if m.loaded and m.actual_size is not None
                 and not m.source_model_id]
        if not sizes:
            return None
        return sum(sizes)

    def locked_loaded(self) -> list[str]:
        """Locked models this node has resident right now (issue #21).

        The one predicate the three unload paths share: a dispatch that would
        evict one of these, a calibration run on this node and a replication to
        it all take memory away from it — so all three refuse while the list is
        not empty. Empty also when no policy is attached (a bare host in a
        test), which is the same as "nothing is locked".
        """
        if self.policy is None:
            return []
        return sorted(m.id for m in self.models.values()
                      if m.loaded and self.policy.locked(m.id))

    def reporting_state(self) -> str:
        """The one word the page shows: what the operator did, else the probe.

        Order matters. A drain is a removal in progress and a disable is a
        decision that outlives the process, so both outrank a maintenance window,
        which in turn outranks the probe verdict (`status`). The probe verdict is
        never overwritten — `status` keeps saying what the last health check saw.

        The single implementation of that rule: `/healthz` reads it through
        `to_dict()` and the admin views read it directly. Two answers about one
        node in one moment must not be able to disagree (issue #90), so nobody
        re-derives the order anywhere else.
        """
        if self.draining:
            return "draining"
        if not self.cfg.enabled:
            return "disabled"
        if self.maintenance:
            return "maintenance"
        return self.status

    def to_dict(self, *, target_threads: float = 0.0, slots: int = 0,
                target_share: float = 0.0,
                target_share_pp: float | None = None,
                target_share_tg: float | None = None) -> dict:
        loaded = sorted(m.id for m in self.models.values() if m.loaded)
        used_ratio = None
        if self.ceiling_bytes and self.used_bytes is not None:
            used_ratio = round(self.used_bytes / self.ceiling_bytes, 4)
        return {
            "name": self.cfg.name,
            "role": self.cfg.role,
            "site": self.cfg.site,
            "weight": self.cfg.weight,
            "target_share": round(target_share, 4),
            # The other two keys: the share of prefill-bound and of
            # decode-bound work this node would get, derived from its measured
            # `pp_tps` / `tg_tps`. `None` means the fleet is not calibrated in
            # that currency — the share in force is then `target_share` above,
            # and a page must not print a number it does not have.
            "target_share_pp": (round(target_share_pp, 4)
                                if target_share_pp is not None else None),
            "target_share_tg": (round(target_share_tg, 4)
                                if target_share_tg is not None else None),
            # The measurements the two shares are made of, `null` when this node
            # was never measured. A rate is not a load: `/healthz` carries the
            # configured number here, the live one per model below.
            "pp_tps": self.cfg.pp_tps,
            "tg_tps": self.cfg.tg_tps,
            "enabled": self.cfg.enabled,
            # Which of the two sources declared this machine (issue #70): the
            # operator's own `config.yaml` or the overlay he added it to. The
            # page shows it, so "why is this node not in my file?" has an answer.
            "source": self.cfg.source,
            "address": self.resolved_address,
            "addresses": self.cfg.addresses,
            # `state` is `status` under its reporting name (contract §8);
            # `status` stays for the clients that already read it. A maintenance
            # window is the one place where they differ: `status` keeps the probe
            # verdict, `state` says what the operator did. A drain and a disable
            # are operator states too, and they win over the probe verdict for
            # the same reason — the page must not show a healthy node that is
            # on its way out.
            "state": self.reporting_state(),
            "status": self.status,
            # Whether placement may hand this host work right now — the same
            # predicate, reported. `state` says *why* it may not; this says
            # whether, so a page does not have to re-derive the rule.
            "in_pool": self.in_pool,
            # The drain's countdown (issue #70), for the page to render against
            # `server_time`: None when the node is not leaving.
            "draining": self.draining,
            "drain_started_at": self.drain_started_at,
            "drain_deadline": self.drain_deadline,
            "drain_remaining_seconds": self.drain_remaining_seconds,
            "maintenance": dict(self.maintenance) if self.maintenance is not None else None,
            "loading": dict(self.loading) if self.loading is not None else None,
            # Who started the running load (issue #249). `loading` stays the
            # full probe record for the page's countdown; `load` is the same
            # load said in the operator's terms, and `foreign: true` is the one
            # fact oMLX's own admin API makes necessary: a load started there
            # is in no RIPPLE lock and behind no RIPPLE decision, and the page
            # must say so while it runs. `None` when nothing loads.
            "load": self.load_note(),
            # The last preload attempt per model (issue #119) — the dashboard
            # line that says "preload failed: does not fit …" instead of leaving
            # the operator with a cold locked model and no reason.
            "preloads": [dict(record) for _, record in sorted(self.preloads.items())],
            # Models a preload displaced here, and which preload did it. The
            # model view reads the same note (`models[].hosts[].evicted_by`).
            "displaced": {mid: dict(note) for mid, note in sorted(self.displaced.items())},
            "healthy": self.healthy,
            "node_id": self.node_id_seen,
            "node_id_expected": self.cfg.node_id,
            # Which machine this is (issue #284): the `owner_hash` from
            # `/admin/api/device-info`. It is a separate field and not `node_id`
            # on purpose — `node_id` is the cluster's id, `None` now that the
            # cluster feature is off, and `node_id_expected` is what the config
            # declares. This is the one identity that survives all three: a
            # rename, a re-address and a cluster that is switched off. `None`
            # while unknown (a 401 on the admin route is not a verdict).
            "identity_seen": self.identity_seen,
            "identity_ok": self.identity_ok,
            # The cluster view (issue #194): one logical node, several machines.
            # `cluster` is the declaration, `world_size` what oMLX reports for
            # the deployment, `members` one row per declared address. Always
            # present — a single-machine host answers false / null / [] — because
            # the shape is what a dashboard child is coded against, and a key
            # that only appears for a cluster would be a second shape.
            "cluster": self.cfg.cluster,
            "world_size": self.world_size,
            "members": [{"address": m.address,
                         # The declared id: `identity_ok` and `error` are what
                         # say whether the machine answered with it.
                         "node_id": m.node_id,
                         "identity_ok": m.identity_ok,
                         "reachable": m.reachable,
                         "error": m.last_error} for m in self.members],
            "version": self.version,
            # What machine this is (issue hw-card): chip, variant, GPU cores,
            # memory and the load rate the node measured for itself. Always
            # present and always the same keys — `None` where the node did not
            # say (an older oMLX without the admin route), which the card prints
            # as `—`. `owner_hash` rides along for one reason: a hardware swap
            # under an unchanged name (both machines are called
            # `MacStudio-von-the operator.local`) leaves no other trace.
            "hardware": self.hardware_dict(),
            # The host's offload-metadata state (issue #318): `available` (the
            # admin list carried offload fields), `absent` (list read, older
            # oMLX without the keys) or `unavailable` (401/timeout/404). The
            # per-model number lives on the model row as `resident_size`.
            "offload_metadata": self.offload_state,
            "guard_enabled": self.guard_enabled,
            "hard_threshold": self.cfg.hard_threshold,
            "ceiling_bytes": self.ceiling_bytes,
            "used_bytes": self.used_bytes,
            # The measured base beside the estimated one (§5): the card shows
            # this, the guard decides on `used_bytes`. None = not measured.
            "used_bytes_measured": self.used_bytes_measured(),
            "used_ratio": used_ratio,
            "inflight": self.inflight,
            # The other budget (issue #193): what a 503 naming
            # `max_inflight_utility` is about, and the number that shows a
            # backfill running beside a conversation instead of instead of it.
            "inflight_utility": self.inflight_utility,
            # What the node is doing right now (issue #18): `pp` between dispatch
            # and the first token, `tg` while tokens stream, None when idle. The
            # aggregate over this node's models — prefill wins over decode.
            "phase": self.phase,
            "phase_switches": self.phase_switches,
            # The cap in effect (issue omlx-limits): the operator's override, the
            # node's own `scheduler.max_concurrent_requests`, or RIPPLE's default 8
            # — always a number, never null. `max_inflight_source` says which of
            # the three, because two nodes showing 8 are not the same statement.
            "max_inflight": self.max_inflight,
            "max_inflight_source": self.max_inflight_source,
            # What the node's scheduler admits, beside the hardware (issue
            # omlx-limits): `embedding_batch_size` is what a client (the ingest)
            # must stay under to keep the engine in one pass. Always the same two
            # keys, `None` where the node did not say — the card prints `—`, and a
            # missing number is never a 0.
            "scheduler": self.scheduler_dict(),
            "spill_threshold": self.cfg.spill_threshold,
            "thread_slots": slots,
            "max_threads": self.cfg.max_threads,
            "target_threads": round(target_threads, 2),
            "rtt_ms": self.rtt_ms,
            "errors_total": self.errors_total,
            "http_507_total": self.http_507_total,
            "requests_total": self.requests_total,
            "last_error": self.last_error,
            "last_seen": self.last_seen,
            "models_available": len(self.models),
            # Whether the count above is evidence (issue #53): `models_read_at`
            # None or `models_error` set means the node never told us what it
            # carries, so a 0 here is "not known", not "carries nothing".
            "models_read_at": self.models_read_at,
            "models_error": self.models_error,
            "models_loaded": loaded,
            "capabilities": sorted(self.capabilities),
            "capability_notes": self.capability_notes,
            "addr_switches": self.addr_switches,
            "metrics": self.metrics,
        }


class HostUnresolved(Exception):
    """A host could not be inserted into the fleet (issue #70).

    Carries the `HostRuntime` that failed, because the answer an operator needs
    is the one the resolution already wrote down (`last_error`: a refused
    connect, an identity mismatch, an unreadable `node_id`) — not a generic
    "could not add host".
    """

    def __init__(self, host: "HostRuntime") -> None:
        super().__init__(host.last_error or "unresolved")
        self.host = host


class Fleet:
    """All hosts, their capabilities and the background refresh."""

    def __init__(self, cfg: Config, stats: Stats,
                 client: httpx.AsyncClient | None = None,
                 policy: ModelPolicy | None = None) -> None:
        self.cfg = cfg
        self.stats = stats
        self.client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(connect=cfg.discovery.timeout_seconds,
                                  read=cfg.discovery.timeout_seconds,
                                  write=cfg.discovery.timeout_seconds,
                                  pool=cfg.discovery.timeout_seconds),
            limits=httpx.Limits(max_connections=64, max_keepalive_connections=32),
        )
        # One store for the whole fleet, read once at start-up: the curve is
        # written by the calibration job (wave W3) and read on every estimate.
        self.calibration = load_calibration(cfg.placement.loading.calibration_file)
        # The persisted concurrency curve (issue #210): one store for the whole
        # fleet — the file is one document — read once here and written by the
        # hosts' own ticks. Missing or corrupt is an empty store, so the fleet
        # starts and measures again instead of refusing to run on a bad file.
        self.curves = CurveStore.load(cfg.placement.curve_file)
        # The operator's model policy, shared with every host so that
        # `model_available()` — the one predicate placement, admission and rebind
        # all ask — sees a change without an apply step.
        self.policy = policy if policy is not None else ModelPolicy()
        self.hosts: list[HostRuntime] = [
            HostRuntime(cfg=h, client=self.client,
                        placement=cfg.placement, stats=stats,
                        calibration=self.calibration, policy=self.policy,
                        curve_store=self.curves,
                        # The back-reference the intersection needs (issue #88):
                        # a node that re-reads its capabilities tells the fleet.
                        fleet=self)
            for h in cfg.enabled_hosts()]
        self.capabilities: frozenset[str] = frozenset()
        self.capability_notes: list[str] = []
        self._task: asyncio.Task | None = None
        self._warmup_task: asyncio.Task | None = None
        # The background resolution of a non-blocking `start()` (issue #117).
        self._start_task: asyncio.Task | None = None
        # The in-flight preloads (issue #119), keyed by task name — one pass per
        # host plus one task per (host, model). Kept so `await_preloads()` can
        # wait for them deterministically instead of a test sleeping.
        self._preload_tasks: dict[str, asyncio.Task] = {}

    # -- views -------------------------------------------------------------
    def get(self, name: str) -> HostRuntime | None:
        for h in self.hosts:
            if h.cfg.name == name:
                return h
        return None

    def healthy_hosts(self) -> list[HostRuntime]:
        """The hosts in the pool. The name is older than `in_pool`: a degraded or
        loading host is in it, only a `down` one is not."""
        return [h for h in self.hosts if h.in_pool]

    def entry_host(self) -> HostRuntime | None:
        for h in self.hosts:
            if h.cfg.role == "entry" and h.in_pool:
                return h
        return self.healthy_hosts()[0] if self.healthy_hosts() else None

    # -- lifecycle ---------------------------------------------------------
    async def start(self, *, warmup: bool = True, blocking: bool = True) -> None:
        """Resolve the fleet, then start the background loops.

        `blocking=False` hands the resolution to a background task and returns
        at once. The HTTP server must accept connections and serve the dashboard
        before any node has answered: measured 20.11.2026, with oMLX on the M5
        switched off, the synchronous walk held uvicorn's startup for 30 s and
        the GUI appeared only once a reachable node existed (issue #117).

        The default stays blocking because that is what `--check` and
        `--reinit` want: they exist to print the answer, not to serve a page.
        """
        if blocking:
            await self._resolve_all()
        else:
            self._start_task = asyncio.create_task(self._resolve_all(),
                                                   name="ripple-resolve")
        self._task = asyncio.create_task(self._refresh_loop(), name="ripple-refresh")
        if warmup:
            self._warmup_task = asyncio.create_task(self._warmup(), name="ripple-warmup")

    async def _resolve_all(self) -> None:
        """One resolution pass over the fleet, then the capability intersection.

        The refresh runs for the hosts that answered only: a host whose
        `resolve()` just failed has no backend, and `_refresh_once()` would
        resolve it a second time — that is half of the startup blocking in
        issue #117, and it doubled the `unresolved` line in the log.
        """
        await asyncio.gather(*(h.resolve() for h in self.hosts))
        await asyncio.gather(*(h.refresh() for h in self.hosts if h.backend is not None))

        # The intersection over the nodes that have a voice — the same
        # computation `add()`, `remove()` and a node's own capability change run
        # (issue #88), so there is one rule and not three.
        for h in self.hosts:
            if h.backend is not None:
                await h._read_capabilities()
        self._recompute_capabilities()
        if "residency" not in self.capabilities:
            log.warning("eviction_guard: false — FA-18 is switched off because at least "
                        "one host delivers no residency signals")
        if "identity" not in self.capabilities:
            log.warning("identity: false — address counts as identity (RB-9 violated)")

    async def stop(self) -> None:
        for t in (self._task, self._warmup_task, self._start_task):
            if t:
                t.cancel()
        for t in list(self._preload_tasks.values()):
            t.cancel()
        await self.client.aclose()

    async def _refresh_loop(self) -> None:
        interval = self.cfg.discovery.interval_seconds
        while True:
            try:
                await asyncio.sleep(interval)
                await asyncio.gather(*(h.refresh() for h in self.hosts),
                                     return_exceptions=True)
            except asyncio.CancelledError:
                return
            except Exception:  # noqa: BLE001 — the loop must never die
                log.exception("refresh_loop error")

    async def _warmup(self) -> None:
        """FA-16 is optional and **not implemented**: NZ-4 forbids RIPPLE to load
        models, and the only two exceptions are an operator-initiated calibration
        (`ripple/calibration_api.py`) and the preload of a *locked* model
        (`schedule_preload`, issue #119). The `warmup:` key is accepted and warned
        about in `config.py`; nothing may act on it here."""
        return

    # -- preload of locked models (issue #119) -------------------------------
    def request_preload(self, host: HostRuntime) -> asyncio.Task | None:
        """This host owes a preload pass — start it now if a loop is running.

        The second trigger beside the healthy transition: a maintenance window
        that ends hands the machine back (`proxy._apply_windows`), and a locked
        model must be resident again without waiting for the next probe to decide
        the node "became" healthy — it was healthy the whole time. Without a
        running loop (the constructor) the flag stays set and the first probe
        tick picks it up.
        """
        host.preload_due = True
        return self.schedule_preload(host)

    def schedule_preload(self, host: HostRuntime) -> asyncio.Task | None:
        """Start the preload pass for one host as a named background task.

        Never awaited by the caller: the probe tick and the lifespan must not
        wait for a load that takes minutes (`#117` was exactly that mistake at
        the startup). One pass per host at a time — a second request while one
        runs returns the running task instead of stacking a second pass.
        """
        name = f"ripple-preload-{host.cfg.name}"
        running = self._preload_tasks.get(name)
        if running is not None and not running.done():
            return running
        self._prune_preloads()
        try:
            task = asyncio.create_task(self._preload_host(host), name=name)
        except RuntimeError:
            # No running loop (a bare `Fleet` built in a test, the constructor):
            # `preload_due` keeps the debt and the next refresh pays it.
            return None
        self._preload_tasks[name] = task
        return task

    async def await_preloads(self, timeout: float | None = None) -> None:
        """Wait for every in-flight preload — the deterministic seam for tests.

        The alternative is a `sleep` long enough for a 432 GB load, which is
        either flaky or slow. The pass is a task and it awaits its own per-model
        tasks, so gathering what is pending and repeating until nothing is left
        covers both. `timeout` turns a stuck load into an assertion instead of a
        hung test.
        """
        async def _drain() -> None:
            while True:
                pending = [t for t in self._preload_tasks.values() if not t.done()]
                if not pending:
                    return
                await asyncio.gather(*pending, return_exceptions=True)
                self._prune_preloads()

        if timeout is None:
            await _drain()
        else:
            await asyncio.wait_for(_drain(), timeout)

    def preload_tasks(self) -> dict[str, asyncio.Task]:
        """The in-flight preloads, by name — for a test that wants to look."""
        return {name: t for name, t in self._preload_tasks.items() if not t.done()}

    def _prune_preloads(self) -> None:
        for name in [n for n, t in self._preload_tasks.items() if t.done()]:
            self._preload_tasks.pop(name, None)

    async def _await_preload_settled(self, host: HostRuntime, model: str) -> None:
        """Wait until the loading state this preload started is over.

        oMLX's `/load` blocks until the model is resident on the instances
        measured so far, but a queued load answers at once — and then the state
        machine (`_poll_loading`) is the only thing that knows when it ended. The
        backoff is the point: a 432 GB load takes minutes, and polling the node
        every 50 ms for it would cost thousands of requests for one answer.
        """
        delay = 0.05
        while host.loading is not None and host.loading.get("model") == model:
            await asyncio.sleep(delay)
            delay = min(5.0, delay * 2)
            if host.loading is None or host.loading.get("model") != model:
                return
            await host._poll_loading()

    async def _preload_host(self, host: HostRuntime) -> None:
        """One preload pass over a host's locked and pinned models — #119, D4.

        Triggered by the transition into a healthy verdict, by the end of a
        maintenance window and once at start-up. The gates, in this order: the
        node has to be an oMLX one that answers, no other load may be running,
        the model has to be locked *or pinned on the node* (`pin` in oMLX means
        "keep it resident", so RIPPLE preloads it the way it preloads a lock —
        D4, decided 2026-11-24), on the node, permitted by the allow-list and
        the policy, not a builtin, not resident and not already loading. Then the
        forecast decides whether it fits; a model that does not fit is a recorded
        failure and **not** an attempt.

        Sequential on purpose: two 400 GB models do not fit on one 512 GB host,
        and starting both at once would make oMLX thrash instead of reporting
        which one lost.
        """
        try:
            await self._preload_pass(host)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — a background task must not die silently
            log.exception("preload_pass_error host=%s", host.cfg.name)

    async def _preload_pass(self, host: HostRuntime) -> None:
        backend = host.backend
        if backend is None or not host.healthy:
            return
        if not isinstance(backend, OmlxBackend):
            # An `openai_compatible` node has no lifecycle route to call; a
            # preload there would be a request to an endpoint that does not exist.
            return
        if host.loading is not None:
            # A load is already running on this node (a dispatch, a calibration,
            # a load started in the oMLX UI). Stacking a second one on top of it
            # is what the loading state exists to prevent.
            return
        if host.maintenance is not None:
            # The operator took the machine (an update, a reboot): loading 400 GB
            # into it is the opposite of what the window is for. The end of the
            # window is its own trigger (`proxy._apply_windows`).
            return
        # Fresh residency: the pass also runs when nothing was re-read (the end
        # of a maintenance window), and "loaded" from ten minutes ago is not
        # evidence about the node that was just handed back.
        await host._read_models()
        # Locks ∪ pins (D4): a lock is the operator's promise in RIPPLE's own
        # file, a pin is oMLX's own "keep it resident" — both mean the model has
        # to be there without a request. Read from the answer just fetched, so a
        # pin cleared in oMLX is not acted on from memory.
        wanted = set(self.policy.locked_models())
        wanted.update(mid for mid, info in host.models.items() if info.pinned)
        for model in sorted(wanted):
            if host.loading is not None:
                break
            info = host.models.get(model)
            if info is None:
                # This node does not carry the model — the allow-list question,
                # not a preload failure. The model view already says so.
                continue
            if host.model_builtin(model):
                # A builtin has no weights and is resident without a load.
                continue
            if info.loaded or info.is_loading is True:
                continue
            if not host.model_permitted(model):
                # Not in the seed, or the operator switched this (host, model)
                # pair off: loading 400 GB for a model RIPPLE will never dispatch
                # here is the opposite of the intent.
                continue
            size_gb = round((info.estimated_size or 0) / 1e9, 2) or None
            evicts, refusal = host.preload_forecast(model)
            if refusal is not None:
                host.note_preload(model, state="failed", reason=refusal,
                                  size_gb=size_gb, evicts=[])
                log.warning("preload_refused host=%s model=%s reason=%s",
                            host.cfg.name, model, refusal)
                continue
            name = f"ripple-preload-{host.cfg.name}-{model}"
            task = asyncio.create_task(
                self._preload_one(host, model, size_gb=size_gb, evicts=evicts),
                name=name)
            self._preload_tasks[name] = task
            try:
                await task
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — one model must not stop the pass
                log.exception("preload_error host=%s model=%s", host.cfg.name, model)

    async def _preload_one(self, host: HostRuntime, model: str, *,
                           size_gb: float | None, evicts: list[str]) -> None:
        """Load one locked or pinned model, report what it displaced, settle the state.

        The load itself is oMLX's `POST /v1/models/{id}/load`, which blocks until
        the model is resident on the instances measured so far. What it *does*
        not tell us is whom it displaced — oMLX evicts in LRU order on its own —
        so the answer is read back: the models that were resident before and are
        not after it are exactly the price of the promise, and they are logged
        and recorded rather than silently dropped.
        """
        backend = host.backend
        if backend is None:
            return
        before = {mid for mid, info in host.models.items() if info.loaded}
        record = host.note_preload(model, state="loading", size_gb=size_gb,
                                   evicts=evicts)
        record["started_at"] = time.time()
        host.begin_loading(model, size_gb=size_gb,
                           eta_seconds=host.estimate_load_seconds(size_gb),
                           source="preload")
        log.info("preload_start host=%s model=%s size_gb=%s evicts=%s",
                 host.cfg.name, model, size_gb, ",".join(evicts) or "-")
        ok = await backend.load(model, timeout=max(60.0, float(
            host.placement.loading.max_seconds)))
        await host._read_models()
        info = host.models.get(model)
        gone = sorted(before - {mid for mid, entry in host.models.items()
                                if entry.loaded})
        # A disappearance is only ours when the forecast said this load had to
        # make room for it (issue #217). A load that fits evicts nothing, so a
        # model that leaves the node inside its window was taken by somebody
        # else — another client, a manual load, a maintenance switch. Calling
        # that "displaced" sends the operator after a cause that does not exist,
        # and the dashboard keeps the sentence long after the model is back.
        forecast = set(evicts)
        displaced = [mid for mid in gone if mid in forecast]
        unattributed = [mid for mid in gone if mid not in forecast]
        if unattributed:
            # Not a warning: nothing was lost to *this* preload, and the log
            # line is the only place the observation survives. The forecast is
            # in the line so a later reader can tell "no room was needed" from
            # "the forecast was not made at all".
            log.info("preload_gone_unattributed host=%s model=%s gone=%s forecast_evicts=%s",
                     host.cfg.name, model, ", ".join(unattributed),
                     ", ".join(evicts) or "-")
        record["displaced"] = displaced
        for gone_id in displaced:
            host.displaced[gone_id] = {"by": model, "at": time.time(),
                                       "reason": "preload"}
        if displaced:
            # The lock wins the eviction — that is the operator's decision — but
            # a model that vanishes without a line in the log is a mystery, so
            # this is a warning and not an info.
            log.warning("preload_evict host=%s model=%s displaced=%s",
                        host.cfg.name, model, ", ".join(displaced))
        if info is not None and info.loaded:
            host.note_preload(model, state="loaded", size_gb=size_gb,
                              evicts=evicts, displaced=displaced)
            host.end_loading("preload")
            return
        if info is not None and info.is_loading is True:
            # oMLX queued it and the call returned: the load is not over. The
            # same reconciliation the probe tick runs decides when it is
            # (`_poll_loading`), so this waits for that verdict instead of
            # inventing a second one — and it is bounded by the ceiling.
            log.info("preload_queued host=%s model=%s", host.cfg.name, model)
            await self._await_preload_settled(host, model)
            return
        reason = ("the node refused the load" if not ok
                  else "the node answered the load but did not load the model")
        host.note_preload(model, state="failed", reason=reason, size_gb=size_gb,
                          evicts=evicts, displaced=displaced)
        entry = host.loading
        if entry is not None:
            host._note_load_failed(entry, "preload")
        host.end_loading("preload")
        log.warning("preload_failed host=%s model=%s reason=%s",
                    host.cfg.name, model, reason)

    async def reinit(self) -> dict[str, str | None]:
        old = {h.cfg.name: h.resolved_address for h in self.hosts}
        await asyncio.gather(*(h.reinit() for h in self.hosts), return_exceptions=True)
        changed = {h.cfg.name: h.resolved_address for h in self.hosts
                   if h.resolved_address != old.get(h.cfg.name)}
        if changed:
            self.stats.addr_switches += len(changed)
        return changed

    # -- runtime fleet (issue #70) ------------------------------------------
    async def add(self, host_cfg: HostConfig, *, refresh: bool = True) -> HostRuntime:
        """Insert a host into the running fleet — the one write path.

        The node is *resolved before it is inserted*: a host that cannot be
        reached or whose `node_id` does not match is not a fleet member, it is an
        error for the caller to report. So the fleet never holds a host that was
        never seen, and `POST /admin/nodes` cannot half-add one.

        `resolve()` reads `/api/cluster/node_id`, which is the identity slots and
        affinity hang off; `refresh()` then reads the model list and the memory
        ceiling, so placement can use the node on the very next tick and
        `/healthz` shows its models without waiting for the probe loop.
        """
        host = HostRuntime(cfg=host_cfg, client=self.client, placement=self.cfg.placement,
                           stats=self.stats, calibration=self.calibration,
                           policy=self.policy, curve_store=self.curves, fleet=self)
        if not await host.resolve():
            # Not a fleet member: the fleet never holds a host that was never
            # seen, so `POST /admin/nodes` cannot half-add one.
            raise HostUnresolved(host)
        if not host_cfg.node_id and host.node_id_seen:
            # The identity is what slots, affinity and the calibration curve hang
            # off. Read it once here and keep it, so every later resolve verifies
            # the same machine instead of trusting the address (RB-9).
            host_cfg.node_id = host.node_id_seen
        if refresh:
            await host.refresh()
        await self._probe_capabilities(host)
        self.hosts.append(host)
        # `Config.hosts` is what `target_share` and `/healthz → threads.target`
        # divide by, so the two lists must not drift apart. Same object, not a
        # copy: the caller's `HostConfig` is the fleet's.
        if not any(h is host_cfg for h in self.cfg.hosts):
            self.cfg.hosts.append(host_cfg)
        self._recompute_capabilities()
        log.warning("fleet_add host=%s source=%s address=%s node_id=%s models=%d",
                    host.cfg.name, host.cfg.source, host.resolved_address,
                    host.node_id_seen, len(host.models))
        return host

    def remove(self, name: str) -> HostRuntime | None:
        """Take a host out of the fleet and out of the config's host list.

        No drain here on purpose: this is the mechanical half, and it must not
        be reachable without the wait. The API drains first and calls this only
        when `inflight == 0`; a caller that skips the drain is a caller that
        drops requests, and that decision belongs in one place (`proxy.py`).
        """
        host = self.get(name)
        if host is None:
            return None
        self.hosts = [h for h in self.hosts if h.cfg.name != name]
        self.cfg.hosts = [h for h in self.cfg.hosts if h.name != name]
        self._recompute_capabilities()
        log.warning("fleet_remove host=%s source=%s inflight=%d",
                    name, host.cfg.source, host.inflight)
        return host

    async def drain(self, name: str, *, timeout: float | None = None) -> dict[str, Any]:
        """Stop routing to a host and wait until nothing runs on it.

        The wait is the whole point: a removal that pulls the `HostRuntime` out
        from under a streaming request kills that request, and the client sees a
        truncated answer instead of an error. So the host leaves the *pool* at
        once (`begin_drain` → `in_pool` False → placement sends elsewhere) and
        leaves the *fleet* only when `inflight` reaches 0.

        `timeout` is the deadline; the default is `fleet.drain_seconds`. On
        expiry nothing is removed: the answer carries what is still running, and
        the caller decides (disable the node and keep the entry, or try again).
        """
        host = self.get(name)
        if host is None:
            raise KeyError(name)
        limit = self.cfg.fleet.drain_seconds if timeout is None else max(0.0, float(timeout))
        poll = max(0.01, float(self.cfg.fleet.drain_poll_seconds))
        host.begin_drain(limit)
        started = time.monotonic()
        while host.inflight > 0 and (time.monotonic() - started) < limit:
            await asyncio.sleep(min(poll, max(0.0, limit - (time.monotonic() - started))))
        waited = time.monotonic() - started
        drained = host.inflight <= 0
        if drained:
            log.warning("drain_done host=%s waited=%.2fs", name, waited)
        else:
            log.warning("drain_timeout host=%s inflight=%d waited=%.2fs models=%s",
                        name, host.inflight, waited,
                        ",".join(r["model"] for r in host.running_models()) or "-")
        return {"drained": drained, "waited_seconds": round(waited, 3),
                "inflight": host.inflight, "models": host.running_models(),
                "deadline_seconds": round(limit, 3)}

    # -- capabilities -------------------------------------------------------
    async def _probe_capabilities(self, host: HostRuntime) -> None:
        """Ask one host what it can do and keep the notes (as `start()` does)."""
        await host._read_capabilities()

    def _adopt_calibration(self, host: HostRuntime) -> None:
        """Carry this host's calibration to the machine identity it reports.

        Called from `HostRuntime._note_identity()` the moment an identity is read
        (issue #284), and it is the whole of guard 1: the `owner_hash` belongs to
        oMLX and may change (another oMLX version, a reinstall, a logic board), so
        an entry that stayed under the old key would be a measured curve nobody
        reads any more — silently, which is the part that matters.

        The store is written only when something actually moved, and the file
        write is the only side effect: a store without a path (a test fixture, a
        fleet built in memory) keeps the change in memory and says so instead of
        pretending it persisted it.
        """
        store = self.calibration
        if store is None or not host.identity_seen:
            # No identity means unknown, not "a different machine": nothing is
            # moved and nothing is deleted (guard 3).
            return
        legacy = [k for k in (host.cfg.node_id, host.node_id_seen) if k]
        # Whether another *configured* host reports the same hash. Only the fleet
        # can answer this, and it is the difference between "this entry was
        # measured for a name I no longer use" (a rename, the entry follows) and
        # "another machine claims the same fingerprint" (a collision, the entry
        # stays with the host that measured it).
        owned_elsewhere = any(other is not host
                              and other.identity_seen == host.identity_seen
                              for other in self.hosts)
        moved = adopt_calibration(store, host=host.cfg.name,
                                  identity=host.identity_seen, legacy=legacy,
                                  owned_elsewhere=owned_elsewhere,
                                  configured=[h.cfg.name for h in self.hosts])
        if not moved:
            return
        log.warning("calibration_adopted host=%s identity=%s keys=%s",
                    host.cfg.name, host.identity_seen[:12], ",".join(moved))
        if store.path is None:
            log.warning("calibration_not_saved host=%s — the store has no file",
                        host.cfg.name)
            return
        try:
            save_calibration(store.path, store)
        except OSError as exc:
            log.warning("calibration_save_failed path=%s error=%s — the entries "
                        "are carried in memory, the file keeps the old key",
                        store.path, exc)

    def _identity_notes(self) -> list[str]:
        """Two hosts on one machine identity is not a normal state (issue #284).

        oMLX hashes the IOPlatformUUID with the chip, the GPU cores and the
        memory, so two identically cloned machines answer the same hash — and
        these two were born as clones. The consequence is not cosmetic: RB-9 then
        sees one machine where there are two, and the calibration of one is read
        for the other. Reported as a warning, never smoothed over, and never
        "fixed" by moving an entry that belongs to the other host.
        """
        shared = collisions({h.cfg.name: h.identity_seen or "" for h in self.hosts})
        return [f"identity collision: {', '.join(names)} report the same "
                f"owner_hash {identity[:12]}… — RB-9 and FA-21 cannot tell them "
                f"apart"
                for identity, names in sorted(shared.items())]

    def _recompute_capabilities(self) -> None:
        """The fleet's capabilities are the *intersection* — recompute them.

        A new node that cannot report residency switches FA-18 off fleet-wide,
        and a removed node that was the one holding a capability back gives it
        back. Either way the number the dashboard shows must follow the fleet,
        not the fleet that existed at start-up.

        Called from `start()`, `add()`, `remove()` — and from a node that has
        just re-read its own set (`HostRuntime._note_capabilities`, issue #88).
        That last caller is what makes a capability gained or lost on an update
        show up in `/healthz` within one interval: the intersection is recomputed
        when a node says its set changed, never on the poll.
        """
        caps: set[str] | None = None
        for h in self.hosts:
            if h.backend is None:
                continue
            caps = set(h.capabilities) if caps is None else caps & set(h.capabilities)
        before = self.capabilities
        self.capabilities = frozenset(caps or ())
        before_notes = list(self.capability_notes)
        self.capability_notes = [n for h in self.hosts for n in h.capability_notes]
        # Two hosts on one machine identity (issue #284) is a fleet-level finding,
        # so it is added here rather than on a host row: the note is about the
        # pair. Only a note that was not there before is logged.
        for note in self._identity_notes():
            if note not in before_notes:
                log.warning("%s", note)
            self.capability_notes.append(note)
        lost = before - self.capabilities
        if lost:
            log.warning("fleet_capabilities lost=%s — the fleet no longer agrees on them",
                        ",".join(sorted(lost)))
