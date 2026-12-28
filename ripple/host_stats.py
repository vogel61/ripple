"""Per-host ledger: what each node did since RIPPLE started (issue #33).

Three questions, and where the answer comes from — none of them is guessed:

* **How long was a node idle, loading, prefilling, decoding?** Not derivable
  from RIPPLE's own bookkeeping: two requests overlap, a node is idle between
  them, and a load RIPPLE did not cause is invisible from here. So the node is
  asked — `GET /admin/api/activity` once per probe tick — and every tick maps to
  exactly **one** of five exclusive states. `loading` is a state of its own on
  purpose: a 453 GB cold load takes about two minutes and is neither idle nor
  decode. The five states add up to the sampled window (`sampled_seconds`);
  time a host spends in an operator-declared maintenance window is booked as
  `maintenance_seconds` instead of a state and counted in that window too
  (issue #330).
* **How much prefill and decode time did it really spend?** oMLX measures it
  itself and returns it in `usage` on every response, streamed or not:
  `prompt_eval_duration` is the prefill, `generation_duration` the decode. The
  ledger only sums what it is told. A response without those fields is counted
  in `requests_without_usage` and its split stays **unknown** — never estimated
  from `prompt_chars` (a real run estimated 25 000 tokens against 82 510
  actual).
* **What did the client wait for?** `client_seconds` is RIPPLE's own wall clock
  from dispatch to the last byte. It is not the node's time: a request that sat
  in a queue waited longer than the node worked, and the two numbers are kept
  apart for exactly that reason.

Beside the prompt tokens the ledger counts `cached_tokens` (issue #285): the
part of the prompt the node served from its prefix cache. It is the one fact
that says whether a prefill rate measured the machine or a cache hit — oMLX
reports the prompt in full but its evaluation time only for the uncached
remainder, so a minute with a hit yields a rate no machine can deliver. The
readers that price a prefill (`proxy.cold_pp_tps`, `estimator.minute_rates`)
take the same rule from here (`is_cold_prompt`).

A second dimension was added in issue #208: the same work counters, per client
key. Only the name of the key is kept — never its value — and only the work
half: the five states are states of a *node*, and a node's idle time has no
author to charge it to.

Issue #259 adds the third dimension — per model — and the period the whole
block reads over. The three tables used to answer for different spans: per node
and per key read the cumulative counters, per model read a 900 s in-memory
series, and the operator compared 1 180 103 501 tokens per key with 213 777 per
model in the same block. So every row now carries two sparse bucket maps beside
its counters (per minute for 24 h, per hour for 30 d), and one `period` chooses
the span for all three tables: 15m, 24h, 7d, 30d, or `reset` (the cumulative
counters, the behaviour the block had). The buckets are persisted with the
counters, pruned on flush, and zeroed by a reset like everything else. A file
written before they existed still loads: both sections are optional and the
version stays 1.

Issue #265 adds the fleet row. `/stats` reported six counters that belong to the
process rather than to a node — the 503s and 507s the proxy answered itself, the
thread cache's hits, new threads, evictions and rebinds — and the page printed
them under the node cards, beside a block that answers for a period. They now
have a row of their own with the same two bucket maps, fed by a **delta sampler**
on the probe tick: the counters in `Stats` are monotonic, so each tick stores
`value - last_seen` into the bucket that contains it. The first tick after a
start records nothing (as the state sampler does), a counter below its last seen
value means the process restarted under a persisted ledger and is recorded as 0
and re-baselined — never as a negative. The baseline itself stays in memory: a
persisted one would charge the previous process's work to this one. `requests`
and `errors` in the fleet row are taken from the host total, so the row and
`load.total` cannot disagree about a number the ledger already counts.

The fourth dimension is the **pair** (node, model), added for the load-key
estimator (`ripple/estimator.py`): `hosts[]` answers for the machine and
`models[]` for the model across the fleet, and neither can say what one model
did on one node. A host row therefore carries two more sparse maps,
`models_m` / `models_h`, holding the same work fields per model on that node.
They are nested one level deeper than the row's own maps and are charged from
the *same* delta as the row (`HostStats.record` hands the delta on), so the
per-model numbers of a node can never add up to something else than the node's
own. The reason the pair matters: a prefill rate is a property of the engine
and the batch size, so a model switch on a node must not mix into that node's
rate for up to 24 h. A file written before this section existed still loads —
missing means empty, no warning, no version bump.

Issue #343 adds the cumulative half of that pair: `HostCounters.models_cum`
counts the work per model since the last reset. The bucket maps answer a window
and lose their slots to pruning, while "seit Reset" needs a number that outlives
them. `HostStats.models_since` says when those counters began, and `snapshot()`
serves both as `load.hosts[].models` and `load.models_since`, so the dashboard's
§2 and §2.1 read one span from one block.

The ledger is persisted (`stats.file`, atomic write: `.tmp` + `rename`) and can
be zeroed from the dashboard (`POST /admin/stats/reset`). It survives a restart;
`reset_at` says when it was last zeroed, `started_at` when this process started.

The nodes' own SQLite usage (`GET /admin/api/usage?range=today`) is carried
beside it as a **cross-check**, not as a second ledger: the gap between the two
is the traffic that went past RIPPLE, which is the point of showing it.
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Iterable, cast

log = logging.getLogger("ripple")

# The five exclusive states a tick can be in. Order is display order: `mixed`
# sits between the two states it combines, so the bar reads as one movement —
# idle, loading, prefill, prefill+decode, decode — instead of ending in a
# leftover sliver at the right edge.
STATES = ("idle", "loading", "prefill", "mixed", "decode")

# The work counters. `requests` counts answers the node gave RIPPLE (a failed
# connect is an `errors` entry and no request: the node never saw it).
# `cached_tokens` (issue #285) is the part of `prompt_tokens` the node served
# from its prefix cache: without it the ledger cannot tell a minute that
# measured the machine from one that measured a cache hit.
WORK = ("requests", "errors", "prompt_tokens", "cached_tokens",
        "completion_tokens", "prefill_seconds", "generation_seconds",
        "client_seconds", "requests_without_usage")

# The work fields that are whole counts, as opposed to the three second sums.
# Named once because `add_work`, `as_dict`, `from_dict` and both row classes
# have to agree about it, and four copies of the same tuple drift.
COUNTED_WORK = ("requests", "errors", "prompt_tokens", "cached_tokens",
                "completion_tokens", "requests_without_usage")

# -- a cold prompt is the only one that measures the machine (#98, #285) -----
# oMLX reports `prompt_tokens` in full but `prompt_eval_duration` only for the
# part it actually evaluated. A minute with prefix-cache hits therefore yields a
# rate that is not capacity: measured 14.12.2026 on M5, one real ledger minute
# read 514 111 prompt tokens against 1.52 s of prefill — 338 000 tok/s against
# the 3 900 the node delivers.
#
# The rule lives here, once, and both places that price a prefill read it:
# `proxy.cold_pp_tps` (#98, the rebind decision) and `estimator.minute_rates`
# (#285, the load keys). It is not in `proxy` because `proxy` imports
# `estimator`, and a second predicate with its own numbers is exactly how the
# two readings drift apart.
COLD_PP_CACHE_RATIO = 0.02
COLD_PP_MIN_TOKENS = 256


def is_cold_prompt(prompt_tokens: Any, cached_tokens: Any) -> bool:
    """Whether one observation may be read as a **cold** prefill rate.

    Cold means: the prompt was long enough for the rate not to be dominated by
    the fixed cost around it (`COLD_PP_MIN_TOKENS`), and the node evaluated
    essentially all of it — `cached_tokens` within `COLD_PP_CACHE_RATIO` of the
    prompt, with a tolerance of one token for a block boundary.

    `cached_tokens` of `None` — the field absent, or a row that never stated it
    — counts as cold: a server that reports no cache also prices the whole
    prompt, so its rate *is* the cold rate. A stated hit never counts, whatever
    its rate.

    Anything unreadable (a string, a negative number) is not a measurement and
    therefore not cold.
    """
    prompt = _number(prompt_tokens)
    if prompt is None or prompt < COLD_PP_MIN_TOKENS:
        return False
    if cached_tokens is None:
        return True
    cached = _number(cached_tokens)
    if cached is None:
        return False
    return cached <= max(1.0, COLD_PP_CACHE_RATIO * prompt)


# -- a warm prompt is a latency, not a rate (issue #288) ---------------------
# The same rule read the other way round. A minute whose prompt came (mostly)
# from the prefix cache measures the cache, not the machine: measured 14.12.2026
# on M5, the same 4 540-token prompt took 1.23 s cold and 0.11 s warm with 4 538
# of 4 540 tokens cached. `4540 / 0.11` would read 41 000 tok/s and
# `(4540-4538) / 0.11` reads 18 tok/s — both are overhead, not throughput, and
# neither may ever be printed as a rate. What the cache buys is **time to the
# first token**, so that is what a warm minute is read for.
#
# Half the prompt is the threshold, not 2 %: below it the minute mixes two
# measurements and its duration belongs to neither.
WARM_CACHE_SHARE = 0.5


def _median(values: list[float]) -> float:
    """The median of a non-empty list — sorted in place, no new import."""
    values.sort()
    middle = len(values) // 2
    if len(values) % 2:
        return float(values[middle])
    return (float(values[middle - 1]) + float(values[middle])) / 2.0



# The fleet counters (issue #265): the row's key in the payload, and the
# attribute of `Stats` it is read from on the probe tick. Two names because the
# payload answers "http_503 in this period" while `Stats` has always called the
# process-lifetime number `http_503_total` — renaming that would break `/stats`,
# and serving `_total` here would claim a span the number does not have.
FLEET_COUNTERS = (
    ("http_503", "http_503_total"),
    ("http_507", "http_507_total"),
    ("thread_hits", "thread_hits"),
    ("threads_new", "threads_new"),
    ("threads_evicted", "threads_evicted"),
    ("threads_rebind", "threads_rebound"),
)
FLEET_FIELDS = tuple(key for key, _ in FLEET_COUNTERS)
# The row the snapshot serves: the six above, plus the two the ledger already
# counts per host and that the fleet row therefore only *reads* from `total`.
FLEET_ROW = ("requests", "errors") + FLEET_FIELDS

# The three fields of the node's own count that are comparable with the ledger.
CROSS_FIELDS = ("requests", "prefill_seconds", "generation_seconds")

# The bucket maps (issue #259). Every row keeps the work fields per minute and
# per hour beside its cumulative counters, so the same ledger can answer for a
# 15-minute span. A minute map holds 24 h, an hour map 30 d; a window ≤ 24 h
# sums minutes, a longer one hours. Nothing is written for a slot where no work
# happened — 1440 + 720 empty dicts per row would be most of the file.
MINUTE = 60
HOUR = 3600
MINUTE_SLOTS = 24 * 60           # 1440 minute buckets = 24 h
HOUR_SLOTS = 30 * 24             # 720 hour buckets = 30 d
MINUTE_RETENTION = MINUTE_SLOTS * MINUTE
HOUR_RETENTION = HOUR_SLOTS * HOUR

#: The span the warm prefill median is taken over (issue #288): the same 24 h the
#: minute grid holds, so the answer can never outlive the data it rests on.
WARM_WINDOW_SECONDS = MINUTE_RETENTION
BUCKET_MAPS = ("buckets_m", "buckets_h")

# The per-(node, model) maps on a host row. Same two grids, one level deeper:
# `{model: {slot: {field: value}}}`. They are kept apart from `BUCKET_MAPS`
# because their shape differs — a shared name tuple would make `_buckets_in`
# read a model name as a slot number.
MODEL_BUCKET_MAPS = ("models_m", "models_h")

# The cumulative per-(node, model) counter (issue #343): work per model since
# the last reset, `{model: {field: value}}`. Named once because `zero`,
# `as_stored`, `from_dict` and `HostStats.load` all have to agree about it.
MODEL_CUMULATIVE = "models_cum"

# The period tokens `/healthz?period=` accepts, and the span each one names.
# `reset` is the cumulative counters, which is what the block showed before
# issue #259 — and the default, so an old page keeps its old numbers.
PERIODS = {"15m": 15 * MINUTE, "24h": 24 * HOUR, "7d": 7 * 24 * HOUR,
           "30d": 30 * 24 * HOUR}
PERIOD_RESET = "reset"
DEFAULT_PERIOD = PERIOD_RESET

# What a bucket may carry: the work fields on every row, the five states and
# `sampled_seconds` on a host row only, the six fleet counters on the fleet row
# only. Validated on load so a damaged file cannot inject a column the payload
# never reads.
BUCKET_FIELD_NAMES = (frozenset(WORK) | frozenset(STATES)
                      | {"sampled_seconds", "maintenance_seconds"})

# What a per-(node, model) bucket may carry: the work fields plus the stream
# time (#146). `stream_seconds` is the sum of n * dt over the probe ticks of
# that minute/hour — n being RIPPLE's own streams (pp + tg) — so the mean
# concurrency is `stream_seconds / sampled_seconds` for the same slot.
MODEL_BUCKET_FIELD_NAMES = frozenset(WORK) | {"stream_seconds"}

# Every bucket value that is a whole count, in either kind of row: written as an
# int and read back with `_count`, so `3.0` never enters the file.
COUNTED_BUCKET_FIELDS = frozenset(COUNTED_WORK) | frozenset(FLEET_FIELDS)


def period_seconds(period: str) -> float:
    """The nominal span of a period token; `reset` has none (0.0).

    Raises `ValueError` for anything else — the endpoint turns that into the
    400 the page needs, and a caller that guessed a token gets told which ones
    exist instead of silently reading zeros.
    """
    if period == PERIOD_RESET:
        return 0.0
    try:
        return float(PERIODS[period])
    except (KeyError, TypeError):
        known = ", ".join(list(PERIODS) + [PERIOD_RESET])
        raise ValueError(f"unknown period {period!r} — one of {known}") from None


# The node's own `GET /admin/api/usage` knows three spans — `today`, `7d`,
# `30d` — and answers 422 for `1h` and `24h` (issue #268). Only a period the
# node can answer for the *same* span may be read against the block: `today`
# begins at midnight, is neither rolling nor the reset instant, and therefore
# compares to none of the five. One table, no chain of ifs: the value is the
# `?range=` the node must be asked for; `None` means "there is nothing to ask".
NODE_RANGES = {"15m": None, "24h": None, "7d": "7d", "30d": "30d",
               "reset": None}

# Why a `cross` block cannot be read against the block: one token per state.
# A token, not a sentence — the page owns the words (issue #268).
#
# `no_node_range`: the node has no span for this period (`15m`, `24h`, `reset`).
# `ledger_shorter`: the node's span is real, but the ledger's own history begins
# inside the window (issue #269). The bucket maps started when the feature
# landed, and a reset moves `data_since` without touching the node's database —
# so the node counts 168 h while the block counts 4.2 h. Same spans, different
# books: the difference is missing history, not traffic that went past RIPPLE.
CROSS_REASON_NO_RANGE = "no_node_range"
CROSS_REASON_LEDGER_SHORTER = "ledger_shorter"


def node_range(period: str) -> str | None:
    """The `?range=` the node must be asked for `period`, or `None`.

    `None` is an answer, not a failure: the node has no span for this period,
    so there is nothing to compare it with. An unknown token raises `KeyError`
    — the endpoint has already validated it, and a silent `None` would turn a
    typo into "the node cannot answer this", which is a different statement
    (issue #268).
    """
    return NODE_RANGES[period]


def cross_tolerance(period: str) -> float:
    """One bucket of the grid `period` reads — the slack on the coverage check.

    `data_since` is the *start* of a bucket, so it can lie up to one bucket
    before the first second the ledger really holds. Without the slack the
    boundary bucket would flip `comparable` on and off twice a minute for a
    reason that is not a change in the data (issue #269). Same grid as
    `snapshot`: minutes up to 24 h, hours beyond.
    """
    return MINUTE if period_seconds(period) <= MINUTE_RETENTION else HOUR


def _number(value: Any) -> float | None:
    """A finite non-negative number, or None. `bool` is not a number here."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or value < 0:      # NaN or negative
        return None
    return float(value)


def _count(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 0 else None


def _non_empty(value: Any) -> bool:
    return isinstance(value, list) and len(value) > 0


def state_from_activity(payload: Any) -> str | None:
    """The one state a node is in, read from `GET /admin/api/activity`.

    The node reports per model which requests are prefilling and which are
    generating; the state is the node's, so a node that prefills one request
    while another generates is `mixed`. Anything else — no model loaded, no
    request anywhere — is `idle`; a model that is still being loaded is
    `loading`, which is why that check comes before `idle`.

    `None` means the answer could not be read: an unparsable body or a missing
    `active_models` is not a statement about the node, and the tick then
    contributes to no state at all rather than to a guessed one.
    """
    if not isinstance(payload, dict):
        return None
    active = payload.get("active_models")
    if not isinstance(active, dict):
        return None
    models = active.get("models")
    if models is None:
        models = []
    if not isinstance(models, list):
        return None
    rows = [m for m in models if isinstance(m, dict)]
    prefilling = any(_non_empty(m.get("prefilling")) for m in rows)
    generating = any(_non_empty(m.get("generating")) for m in rows)
    loading = any(bool(m.get("is_loading")) for m in rows)
    if prefilling and generating:
        return "mixed"
    if prefilling:
        return "prefill"
    if generating:
        return "decode"
    if loading:
        return "loading"
    return "idle"


def cross_from_usage(payload: Any) -> dict[str, int | float] | None:
    """The three comparable numbers of `GET /admin/api/usage`, or None.

    Tolerant on purpose: the shape is the node's own (`totals` plus a range),
    and a field the node does not report stays 0 instead of failing the whole
    cross-check.
    """
    if not isinstance(payload, dict):
        return None
    totals = payload.get("totals")
    if not isinstance(totals, dict):
        return None
    out: dict[str, int | float] = {}
    for key in CROSS_FIELDS:
        value = totals.get(key)
        number = _count(value) if key == "requests" else _number(value)
        out[key] = number if number is not None else (0 if key == "requests" else 0.0)
    return out


def _cached_tokens(usage: dict[str, Any] | None) -> int | None:
    """The prompt tokens the node served from its prefix cache, or `None`.

    Read from both shapes the server has been seen to send it in — inside
    `prompt_tokens_details` (the OpenAI shape, measured live on
    `DeepSeek-V4.1-Flash-1017-oQ4e-mtp`) and at the top of `usage` — nested
    first, exactly like `stats.usage_observation`. `None` means the row does not
    state it, and a row that does not state it counts as cold
    (`is_cold_prompt`): a server that never reports a cache also prices the
    whole prompt.
    """
    if not isinstance(usage, dict):
        return None
    details = usage.get("prompt_tokens_details")
    if isinstance(details, dict):
        cached = _count(details.get("cached_tokens"))
        if cached is not None:
            return cached
    return _count(usage.get("cached_tokens"))


def work_delta(*, usage: dict[str, Any] | None, client_seconds: float,
               ok: bool = True) -> dict[str, float]:
    """What one answered request adds, before it is added anywhere.

    One function, so the cumulative counters and the two bucket maps cannot
    disagree about what a request *is*: the same dict is applied to both.
    `requests` counts answers the node gave RIPPLE (a failed connect is an
    `errors` entry and no request: the node never saw it).
    """
    delta: dict[str, float] = {"requests": 1}
    if not ok:
        delta["errors"] = 1
    waited = _number(client_seconds)
    if waited is not None:
        delta["client_seconds"] = waited
    usage = usage if isinstance(usage, dict) else None
    prompt = _count(usage.get("prompt_tokens")) if usage else None
    completion = _count(usage.get("completion_tokens")) if usage else None
    # The cache hit is part of the token count, not of the split: it is charged
    # even for a response whose durations are missing (#285).
    cached = _cached_tokens(usage)
    if prompt is not None:
        delta["prompt_tokens"] = prompt
    if cached is not None:
        delta["cached_tokens"] = cached
    if completion is not None:
        delta["completion_tokens"] = completion
    prefill = _number(usage.get("prompt_eval_duration")) if usage else None
    generation = _number(usage.get("generation_duration")) if usage else None
    if prefill is None or generation is None:
        # The tokens may be known, the split is not: an OpenAI-compatible
        # backend answers plain usage, a client abort answers nothing. Count it
        # and leave the split alone — the point of the number is that the ledger
        # does not shrink silently.
        delta["requests_without_usage"] = 1
        return delta
    delta["prefill_seconds"] = prefill
    delta["generation_seconds"] = generation
    return delta


def _drop_before(buckets: dict[int, dict[str, float]], oldest_kept: int) -> None:
    """Delete every slot below `oldest_kept`; the map keeps its last N slots."""
    for slot in [s for s in buckets if s < oldest_kept]:
        del buckets[slot]


def _buckets_out(buckets: dict[int, dict[str, float]]) -> dict[str, dict[str, Any]]:
    """One bucket map as the file holds it: string slots, rounded seconds.

    JSON object keys are strings anyway; writing them as such keeps the file
    readable without a decoder in between. Counts stay whole, the three second
    sums keep three decimals like the cumulative row they sit beside.
    """
    out: dict[str, dict[str, Any]] = {}
    for slot in sorted(buckets):
        out[str(slot)] = {
            key: (int(value) if key in COUNTED_BUCKET_FIELDS
                  else round(float(value), 3))
            for key, value in sorted(buckets[slot].items())
        }
    return out


def _model_buckets_out(buckets: dict[str, dict[int, dict[str, float]]]
                       ) -> dict[str, dict[str, dict[str, Any]]]:
    """The per-(node, model) map as the file holds it: `{model: {slot: row}}`.

    The model comes first so the file can be read one model at a time — the
    estimator asks for one pair, and a reader that has to walk 1 440 slots of
    every model to find one is the shape that made this section necessary.
    """
    return {model: _buckets_out(slots) for model, slots in sorted(buckets.items())}


def _fill_bucket(buckets: dict[int, dict[str, float]], slot: Any, entry: Any,
                 allowed: frozenset[str]) -> None:
    """Read one slot of one bucket map into `buckets`, skipping what is damaged.

    A slot key that is not a number, a negative slot, an entry that is not an
    object and a field the row's payload never reads are all dropped here rather
    than carried into the snapshot — the file is written by one version and read
    by the next, and neither may fail on the other's leftovers.
    """
    try:
        key = int(slot)
    except (TypeError, ValueError):
        return
    if key < 0 or not isinstance(entry, dict):
        return
    bucket = buckets.setdefault(key, {})
    for field_name, value in entry.items():
        if field_name not in allowed:
            continue
        number = (_count(value) if field_name in COUNTED_BUCKET_FIELDS
                  else _number(value))
        if number is not None:
            bucket[field_name] = bucket.get(field_name, 0) + number


def _buckets_in(row: Any, raw: Any, allowed: frozenset[str]) -> None:
    """Read both bucket maps of `raw` into `row`, skipping whatever is damaged.

    Shared by every row that carries the maps, so a file written by one version
    and read by the next cannot be accepted by one row class and rejected by the
    other. A field name the row's payload never reads is dropped here rather
    than carried into the snapshot.
    """
    if not isinstance(raw, dict):
        return
    for attr in BUCKET_MAPS:
        raw_map = raw.get(attr)
        if not isinstance(raw_map, dict):
            continue
        buckets = getattr(row, attr)
        for slot, entry in raw_map.items():
            _fill_bucket(buckets, slot, entry, allowed)


def _model_buckets_in(row: Any, raw: Any) -> None:
    """Read the two per-model maps of a host row; a missing section is empty.

    Optional on purpose, like `keys` and `models` were when they landed: a file
    written before the pair existed is not broken, it simply has no per-model
    work yet and starts bucketing from the next request on.
    """
    if not isinstance(raw, dict):
        return
    for attr in MODEL_BUCKET_MAPS:
        raw_map = raw.get(attr)
        if not isinstance(raw_map, dict):
            continue
        buckets = getattr(row, attr)
        for model, slots in raw_map.items():
            if not isinstance(model, str) or not model or not isinstance(slots, dict):
                continue
            per_model = buckets.setdefault(model, {})
            for slot, entry in slots.items():
                _fill_bucket(per_model, slot, entry, MODEL_BUCKET_FIELD_NAMES)


def _slot_totals(buckets: dict[int, dict[str, float]], *, start: float,
                 end: float, minutes: bool) -> dict[str, float]:
    """Sum the slots of one map that overlap `[start, end]`.

    `minutes` chooses the grid the caller's span is served from — minutes up
    to 24 h, hours beyond it. A slot is included whole even when the span
    starts inside it; that is the resolution the map offers, and
    `data_since`/`since` say where the reading begins.

    Shared by the row's own maps and the per-(node, model) maps (issue #343),
    so the node row and its model rows are summed over the same window by the
    same rule.
    """
    width = MINUTE if minutes else HOUR
    first, last = int(start) // width, int(end) // width
    out: dict[str, float] = {}
    for slot, row in buckets.items():
        if slot < first or slot > last:
            continue
        for key, value in row.items():
            out[key] = out.get(key, 0) + value
    return out


def _slot_sums(buckets: dict[int, dict[str, float]]) -> dict[str, float]:
    """Every slot of one map added up, no span — the migration seed (#343)."""
    out: dict[str, float] = {}
    for row in buckets.values():
        for key, value in row.items():
            out[key] = out.get(key, 0) + value
    return out


def _work_row(values: dict[str, float]) -> dict[str, Any]:
    """One WORK row as the payload holds it: counts whole, seconds rounded.

    The field set of a `load.models[]` row without its `name`. Shared by the
    cumulative and the windowed per-(node, model) rows (issue #343) so the two
    can never serve different columns.
    """
    return {key: (int(values.get(key, 0)) if key in COUNTED_WORK
                  else round(float(values.get(key, 0)), 3))
            for key in WORK}


def _models_cum_out(cum: dict[str, dict[str, float]]
                    ) -> dict[str, dict[str, Any]]:
    """The cumulative per-(node, model) counter as the file holds it (#343).

    `{model: {field: value}}`, counts whole and seconds to three decimals like
    the bucket rows beside it.
    """
    return {model: {key: (int(value) if key in COUNTED_BUCKET_FIELDS
                          else round(float(value), 3))
                    for key, value in sorted(row.items())}
            for model, row in sorted(cum.items())}


def _models_cum_in(raw: Any) -> dict[str, dict[str, float]]:
    """Read the cumulative per-model counter; missing or damaged means empty.

    Optional like the two per-model maps: a file written before the section
    existed loads without it — no warning, no version bump — and
    `HostStats.load` seeds it from the bucket maps (issue #343).
    """
    out: dict[str, dict[str, float]] = {}
    if not isinstance(raw, dict):
        return out
    for model, row in raw.items():
        if not isinstance(model, str) or not model or not isinstance(row, dict):
            continue
        for field_name, value in row.items():
            if field_name not in WORK:
                continue
            number = (_count(value) if field_name in COUNTED_WORK
                      else _number(value))
            if number is not None:
                out.setdefault(model, {})[field_name] = number
    return out


def _seed_models_cum(row: "HostCounters") -> dict[str, dict[str, float]]:
    """Seed a host's cumulative per-model counter from its bucket maps (#343).

    An old file has no `models_cum`; its two per-model maps are the only
    per-model numbers it holds. The hour map is the superset — 30 days against
    the minute map's 24 h, and every request lives in both while its minute slot
    survives — so seeding from both would count the last day twice. A model that
    only appears in the minute map (a half-written or hand-edited file) still
    seeds from there. Only work fields are taken: `stream_seconds` is an
    observation of the streams, not part of a request's delta.
    """
    seeded: dict[str, dict[str, float]] = {}
    for model, slots in row.models_h.items():
        totals = {key: value for key, value in _slot_sums(slots).items()
                  if key in WORK}
        if totals:
            seeded[model] = totals
    for model, slots in row.models_m.items():
        if model in seeded:
            continue
        totals = {key: value for key, value in _slot_sums(slots).items()
                  if key in WORK}
        if totals:
            seeded[model] = totals
    return seeded


class _BucketMaps:
    """The two sparse bucket maps and the arithmetic over them (issue #259).

    Deliberately **not** a dataclass: every row declares its own counters and
    its own two maps, so the field order of `WorkCounters` — which the file,
    `as_dict` and `from_dict` all read — cannot be changed by a shared base
    class. What is shared is the arithmetic: a slot is a minute or an hour, and
    one `add_to_buckets` serves every row that has something to charge.
    """

    buckets_m: dict[int, dict[str, float]]
    buckets_h: dict[int, dict[str, float]]

    # -- buckets (issue #259) ----------------------------------------------
    def add_to_buckets(self, values: dict[str, float], *,
                       at: float | None = None) -> None:
        """Charge `values` to the minute and the hour that contain `at`.

        One request is exactly one slot in each map: the same instant picks
        both, so the minute sum and the hour sum of a day cannot drift apart.
        """
        moment = time.time() if at is None else float(at)
        for buckets, slot in ((self.buckets_m, int(moment) // MINUTE),
                              (self.buckets_h, int(moment) // HOUR)):
            row = buckets.get(slot)
            if row is None:
                row = buckets[slot] = {}
            for key, value in values.items():
                row[key] = row.get(key, 0) + value

    def bucket_totals(self, *, start: float, end: float,
                      minutes: bool) -> dict[str, float]:
        """Sum the slots that overlap `[start, end]`, from one map.

        `minutes` chooses the map the caller's span is served from — minutes up
        to 24 h, hours beyond it. A slot is included whole even when the span
        starts inside it; that is the resolution the map offers, and
        `data_since`/`since` say where the reading begins.
        """
        buckets = self.buckets_m if minutes else self.buckets_h
        return _slot_totals(buckets, start=start, end=end, minutes=minutes)

    def oldest_bucket(self, *, minutes: bool) -> float | None:
        """The start of the oldest slot in the map, or None when it is empty."""
        buckets = self.buckets_m if minutes else self.buckets_h
        if not buckets:
            return None
        return min(buckets) * (MINUTE if minutes else HOUR)

    def prune(self, *, now: float) -> None:
        """Drop slots outside the retention of each map; never a counter.

        The cumulative counters are the `reset` answer and outlive every
        window, so pruning touches the two maps only. Called from `flush()`:
        the file and the maps age together.

        The per-(node, model) maps of a host row age with them (same two grids),
        and a model whose map has gone empty is dropped entirely: the pair is
        created on first work, and a fleet that served a model once must not
        carry an empty name for ever.
        """
        moment = int(now)
        oldest_m = moment // MINUTE - MINUTE_SLOTS + 1
        oldest_h = moment // HOUR - HOUR_SLOTS + 1
        _drop_before(self.buckets_m, oldest_m)
        _drop_before(self.buckets_h, oldest_h)
        for attr, oldest in zip(MODEL_BUCKET_MAPS, (oldest_m, oldest_h)):
            per_model = getattr(self, attr, None)
            if not isinstance(per_model, dict):
                continue
            for model in list(per_model):
                _drop_before(per_model[model], oldest)
                if not per_model[model]:
                    del per_model[model]


@dataclass
class WorkCounters(_BucketMaps):
    """What a row answered and what it cost — the half every row shares.

    The same measurement, taken at the same place, is asked for per node
    (issue #33), per client key (issue #208) and per model (issue #259). One
    class and one `add_work()` for all three: copies would let the tables
    disagree about what a request *is*, and the operator reads them side by side.

    Beside the cumulative counters sit two sparse bucket maps (issue #259): the
    same work fields per minute (`buckets_m`, 24 h) and per hour (`buckets_h`,
    30 d). The counters answer `period=reset`; the maps answer the four windows.
    Both are fed from the same `work_delta`, so the two can never disagree about
    a request — only about the span they describe.

    `requests` counts answers the node gave RIPPLE (a failed connect is an
    `errors` entry and no request: the node never saw it).
    """

    requests: int = 0
    errors: int = 0
    prompt_tokens: int = 0
    #: The part of `prompt_tokens` the node served from its prefix cache
    #: (issue #285). A file written before the field existed loads as 0, which
    #: reads as "no cache was reported" — the same meaning an absent field has
    #: in `usage`, and the reason no version bump is needed.
    cached_tokens: int = 0
    completion_tokens: int = 0
    prefill_seconds: float = 0.0
    generation_seconds: float = 0.0
    client_seconds: float = 0.0
    requests_without_usage: int = 0
    buckets_m: dict[int, dict[str, float]] = field(default_factory=dict)
    buckets_h: dict[int, dict[str, float]] = field(default_factory=dict)

    def zero(self) -> None:
        """Every counter to zero, both bucket maps and the per-model counter
        emptied (a reset)."""
        for f in fields(self):
            if (f.name in BUCKET_MAPS or f.name in MODEL_BUCKET_MAPS
                    or f.name == MODEL_CUMULATIVE):
                getattr(self, f.name).clear()
                continue
            setattr(self, f.name, 0 if f.name in COUNTED_WORK else 0.0)

    def add_work(self, *, usage: dict[str, Any] | None, client_seconds: float,
                 ok: bool = True, at: float | None = None) -> dict[str, float]:
        """One answered request, cumulative and bucketed by the same delta.

        Returns the delta it charged, so a caller that has to feed a second
        dimension applies exactly the numbers this row got — `HostStats.record`
        hands it to `HostCounters.add_model_work` for the (node, model) pair.
        Recomputing it there would be a second reading of the same `usage`, and
        two readings can disagree (a field one call treats as absent and the
        other as zero).
        """
        delta = work_delta(usage=usage, client_seconds=client_seconds, ok=ok)
        for key, value in delta.items():
            setattr(self, key, getattr(self, key) + value)
        self.add_to_buckets(delta, at=at)
        return delta

    def as_dict(self, name: str | None = None) -> dict[str, Any]:
        """The work fields; `name` only when the caller has one to give.

        The read shape of every payload row. The bucket maps are deliberately
        absent: they are the file's business, and a payload carrying 2 160
        slots per row would be unreadable for the operator it is for.
        """
        row: dict[str, Any] = {}
        if name is not None:
            row["name"] = name
        for key in WORK:
            value = getattr(self, key)
            row[key] = value if key in COUNTED_WORK else round(value, 3)
        return row

    def as_stored(self, name: str | None = None) -> dict[str, Any]:
        """The file's shape: the read row plus both bucket maps."""
        row = self.as_dict(name)
        row["buckets_m"] = _buckets_out(self.buckets_m)
        row["buckets_h"] = _buckets_out(self.buckets_h)
        return row

    @classmethod
    def from_dict(cls, raw: Any) -> "WorkCounters":
        out = cls()
        if not isinstance(raw, dict):
            return out
        for key in WORK:
            value = raw.get(key)
            number = _count(value) if key in COUNTED_WORK else _number(value)
            if number is not None:
                setattr(out, key, number)
        _buckets_in(out, raw, BUCKET_FIELD_NAMES)
        return out


@dataclass
class HostCounters(WorkCounters):
    """One row of the node table: the shared work counters plus five states."""

    idle: float = 0.0
    loading: float = 0.0
    prefill: float = 0.0
    decode: float = 0.0
    mixed: float = 0.0
    # The window this row's five states and its maintenance time add up to.
    # Equal to the ledger's own `sampled_seconds` as long as the node answered
    # every tick; a tick the node did not answer is in no state, so the row's
    # window can be smaller.
    sampled_seconds: float = 0.0
    # The part of `sampled_seconds` the node was in an operator-declared
    # maintenance window (issue #330): charged instead of a state, so a later
    # reader can subtract it from the window to get the available time.
    maintenance_seconds: float = 0.0
    # The same work fields per model **on this node** (the load-key estimator).
    # `{model: {slot: {field: value}}}`, minutes and hours like the row's own
    # maps. The pair is what a prefill rate belongs to: the engine and the batch
    # size decide it, so a model switch must not mix into the node's rate.
    models_m: dict[str, dict[int, dict[str, float]]] = field(default_factory=dict)
    models_h: dict[str, dict[int, dict[str, float]]] = field(default_factory=dict)
    # The cumulative work per model on this node since the last reset (issue
    # #343): `{model: {field: value}}`, the same fields the delta of
    # `add_model_work` carries. The two maps above answer a window and lose
    # their slots to pruning; "seit Reset" needs a number that outlives them.
    models_cum: dict[str, dict[str, float]] = field(default_factory=dict)

    def add_state(self, state: str, seconds: float, *,
                  at: float | None = None) -> None:
        """Charge `seconds` to one state, cumulatively and in both maps.

        The bucket gets the state and `sampled_seconds` together, so the claim
        that the five states add up to the window holds per bucket too — the
        per-node table in a 15-minute period would otherwise print a request
        count for 15 minutes beside a state time since the last reset.
        """
        if state not in STATES or seconds <= 0:
            return
        setattr(self, state, getattr(self, state) + seconds)
        self.sampled_seconds += seconds
        self.add_to_buckets({state: seconds, "sampled_seconds": seconds}, at=at)

    def add_maintenance(self, seconds: float, *,
                        at: float | None = None) -> None:
        """Charge `seconds` of maintenance to the row and both maps (#330).

        The bucket gets `maintenance_seconds` and `sampled_seconds` together,
        exactly like `add_state` charges a state and the window together, so
        the five states plus the maintenance time add up to `sampled_seconds`
        per bucket too. A reader that wants the time the node was observed and
        available subtracts `maintenance_seconds` from `sampled_seconds`.
        """
        if seconds <= 0:
            return
        self.maintenance_seconds += seconds
        self.sampled_seconds += seconds
        self.add_to_buckets({"maintenance_seconds": seconds,
                             "sampled_seconds": seconds}, at=at)

    def add_stream_seconds(self, model: str, seconds: float, *,
                           at: float | None = None) -> None:
        """Charge stream-seconds to the (node, model) pair (#146).

        `seconds` is n * dt for one probe interval: n streams observed at the
        previous tick, held for dt seconds (left Riemann, like the states).
        One slot in each grid, the same instant as the state sampler, so a
        minute's `stream_seconds / sampled_seconds` is the mean concurrency of
        that minute and `completion_tokens / generation_seconds` in the same
        row is its per-stream decode rate.
        """
        if not model or seconds <= 0:
            return
        moment = time.time() if at is None else float(at)
        for buckets, slot in ((self.models_m, int(moment) // MINUTE),
                              (self.models_h, int(moment) // HOUR)):
            per_model = buckets.setdefault(model, {})
            row = per_model.get(slot)
            if row is None:
                row = per_model[slot] = {}
            row["stream_seconds"] = row.get("stream_seconds", 0.0) + seconds

    def add_model_work(self, model: str, delta: dict[str, float], *,
                       at: float | None = None) -> None:
        """Charge one request's delta to the (node, model) pair as well.

        `delta` is the dict `add_work` just applied to the row, not a second
        reading of `usage` — see `WorkCounters.add_work`. One slot in each grid,
        the same instant, so the pair's minute sums and the node's cannot drift.
        The same delta also feeds the cumulative per-model counter (issue #343),
        so `models` under `reset` and the node's own counters read one request.
        """
        if not model or not delta:
            return
        cum = self.models_cum.setdefault(model, {})
        for key, value in delta.items():
            cum[key] = cum.get(key, 0) + value
        moment = time.time() if at is None else float(at)
        for buckets, slot in ((self.models_m, int(moment) // MINUTE),
                              (self.models_h, int(moment) // HOUR)):
            per_model = buckets.setdefault(model, {})
            row = per_model.get(slot)
            if row is None:
                row = per_model[slot] = {}
            for key, value in delta.items():
                row[key] = row.get(key, 0) + value

    def model_totals(self, *, start: float, end: float,
                     minutes: bool) -> dict[str, dict[str, float]]:
        """Per-model work summed over `[start, end]` from the minute or hour map.

        The grid rule is the node row's (`snapshot`): minutes up to 24 h, hours
        beyond. A model whose slots in the span hold nothing but `stream_seconds`
        is left out — a stream observation is not a request (issue #343).
        """
        source = self.models_m if minutes else self.models_h
        out: dict[str, dict[str, float]] = {}
        for model, slots in source.items():
            totals = _slot_totals(slots, start=start, end=end, minutes=minutes)
            if any(key in WORK for key in totals):
                out[model] = totals
        return out

    def model_cum_rows(self) -> dict[str, dict[str, Any]]:
        """The cumulative per-model counter as `load.hosts[].models` serves it.

        Every row carries the full WORK field set, zeros included, so the page
        reads one shape per model whatever it has done so far (issue #343).
        """
        return {model: _work_row(values)
                for model, values in sorted(self.models_cum.items())}

    def model_minutes(self, model: str, *, start: float, end: float
                      ) -> list[dict[str, float]]:
        """One dict per minute this model worked on this node, oldest first.

        Per minute, not summed: the load-key estimator takes a quantile of the
        minute rates, because a sum over a busy hour prices the node's queue
        and not its speed (`ripple/estimator.py`). A slot outside the span is
        left out whole; the maps are the resolution, and a caller that wants a
        finer edge is asking for a number the ledger does not have.
        """
        slots = self.models_m.get(model) or {}
        first, last = int(start) // MINUTE, int(end) // MINUTE
        return [dict(row, slot=slot) for slot, row in sorted(slots.items())
                if first <= slot <= last]

    def warm_prefill(self, model: str, *, start: float, end: float
                     ) -> dict[str, Any] | None:
        """The warm latency of one `(node, model)` pair, or `None` (issue #288).

        `ttft_s` is the **median** `prompt_eval_duration` of the minutes whose
        prompt came mostly from the prefix cache (`WARM_CACHE_SHARE`), and the
        minute's own duration is `prefill_seconds / requests` — the ledger keeps
        the sum per minute, not the individual observations, so the minute's
        mean is the finest resolution it has. A median over minutes, not a sum
        over the window: the sum would report the node's queue.

        `cached` and `prompt` are the sums of the warm minutes, so the sentence
        beside the number can say how much of the prompt the cache held. They
        are the same rows `ttft_s` rests on — never a second selection.

        `None` means there was no warm minute, which is the honest answer for a
        pair nobody has asked twice: a cold minute is not a warm one and must
        not stand in as one. A minute without `cached_tokens` was written before
        the counter existed and is skipped, exactly like `estimator.minute_rates`
        does for the cold side (issue #289).
        """
        durations: list[float] = []
        cached_total = 0.0
        prompt_total = 0.0
        for row in self.model_minutes(model, start=start, end=end):
            if "cached_tokens" not in row:
                continue
            prompt = row.get("prompt_tokens") or 0.0
            cached = row.get("cached_tokens") or 0.0
            requests = row.get("requests") or 0.0
            seconds = row.get("prefill_seconds") or 0.0
            if prompt <= 0 or requests <= 0 or seconds <= 0:
                continue
            if cached / prompt < WARM_CACHE_SHARE:
                continue
            durations.append(seconds / requests)
            cached_total += cached
            prompt_total += prompt
        if not durations:
            return None
        return {"ttft_s": round(_median(durations), 3), "minutes": len(durations),
                "cached": int(round(cached_total)), "prompt": int(round(prompt_total))}

    def as_dict(self, name: str | None = None) -> dict[str, Any]:
        row = super().as_dict(name)
        for key in STATES:
            row[key] = round(getattr(self, key), 3)
        row["sampled_seconds"] = round(self.sampled_seconds, 3)
        row["maintenance_seconds"] = round(self.maintenance_seconds, 3)
        return row

    def as_stored(self, name: str | None = None) -> dict[str, Any]:
        """The file's shape: the read row, the two maps, and the two per model."""
        row = super().as_stored(name)
        row["models_m"] = _model_buckets_out(self.models_m)
        row["models_h"] = _model_buckets_out(self.models_h)
        row[MODEL_CUMULATIVE] = _models_cum_out(self.models_cum)
        return row

    @classmethod
    def from_dict(cls, raw: Any) -> "HostCounters":
        out = cast("HostCounters", super().from_dict(raw))
        if not isinstance(raw, dict):
            return out
        for key in STATES:
            number = _number(raw.get(key))
            if number is not None:
                setattr(out, key, number)
        window = _number(raw.get("sampled_seconds"))
        if window is not None:
            out.sampled_seconds = window
        maintenance = _number(raw.get("maintenance_seconds"))
        if maintenance is not None:
            out.maintenance_seconds = maintenance
        _model_buckets_in(out, raw)
        out.models_cum = _models_cum_in(raw.get(MODEL_CUMULATIVE))
        return out


@dataclass
class KeyCounters(WorkCounters):
    """One row of the per-token table (issue #208): work, and no state.

    `idle`, `loading` and the rest are states of a *node* over time, and a
    node's idle time has no author to charge it to. Only the work counters are
    attributable, because an answer was measured per request and a request has
    a key.
    """

    def as_dict(self, name: str | None = None) -> dict[str, Any]:
        """Always carries `name`, `None` included.

        The row for requests that came without a key is a row like any other;
        leaving its name out would make it indistinguishable from a malformed
        row in the file and from the total row in the payload.
        """
        return {"name": name, **super().as_dict()}


@dataclass
class ModelCounters(WorkCounters):
    """One row of the per-model table (issue #259): work, and no state.

    The third dimension of the same counters, beside node (#33) and key
    (#208). Only an answered request is attributed to a model: a failed
    connect (`HostStats.error`) never reached one, exactly as it never reaches
    a key row, so the three tables can still be compared line by line.
    """

    def as_dict(self, name: str | None = None) -> dict[str, Any]:
        return {"name": name, **super().as_dict()}


@dataclass
class FleetCounters(_BucketMaps):
    """The fleet's own counters, bucketed like every other row (issue #265).

    Six numbers that belong to the process, not to a node: the 503s and 507s
    the proxy answered itself, the thread cache's hits, new threads, evictions
    and rebinds. `/stats` printed them under the node cards, beside a block that
    answers for a period — so they read as that period's numbers. This row
    gives them the same two sparse maps, and `snapshot()` serves it as
    `load.fleet` for the selected span.

    It is fed by a delta sampler on the probe tick (`HostStats.sample_fleet`),
    never from the request path: the counters in `Stats` are already
    process-lifetime, and a second increment at each call site would be a second
    place to forget one.

    `requests` and `errors` are deliberately **not** fields here. The snapshot
    takes them from the host total, so the fleet row and `load.total` cannot
    disagree about a number the ledger already counts per node, per key and per
    model.
    """

    http_503: int = 0
    http_507: int = 0
    thread_hits: int = 0
    threads_new: int = 0
    threads_evicted: int = 0
    threads_rebind: int = 0
    buckets_m: dict[int, dict[str, float]] = field(default_factory=dict)
    buckets_h: dict[int, dict[str, float]] = field(default_factory=dict)

    def zero(self) -> None:
        """Every counter to zero and both maps emptied (a reset)."""
        for key in FLEET_FIELDS:
            setattr(self, key, 0)
        self.buckets_m.clear()
        self.buckets_h.clear()

    def add(self, values: dict[str, float], *, at: float | None = None) -> None:
        """Charge one tick's deltas to the counters and to both maps.

        A value of 0 is charged like any other: the tick after a restart writes
        the 0 the sampler decided on, so the file says "nothing was added here"
        instead of leaving the slot looking unmeasured. Fields the row does not
        have are ignored — the sampler owns the mapping, and a stray key must
        not invent a column.
        """
        clean = {key: value for key, value in values.items() if key in FLEET_FIELDS}
        for key, value in clean.items():
            setattr(self, key, getattr(self, key) + value)
        if clean:
            self.add_to_buckets(clean, at=at)

    def as_dict(self) -> dict[str, Any]:
        """The six counters, whole numbers, no `name`: the fleet is one row."""
        return {key: int(getattr(self, key)) for key in FLEET_FIELDS}

    def as_stored(self) -> dict[str, Any]:
        """The file's shape: the counters plus both bucket maps."""
        row = self.as_dict()
        row["buckets_m"] = _buckets_out(self.buckets_m)
        row["buckets_h"] = _buckets_out(self.buckets_h)
        return row

    @classmethod
    def from_dict(cls, raw: Any) -> "FleetCounters":
        out = cls()
        if not isinstance(raw, dict):
            return out
        for key in FLEET_FIELDS:
            number = _count(raw.get(key))
            if number is not None:
                setattr(out, key, number)
        _buckets_in(out, raw, frozenset(FLEET_FIELDS))
        return out


class HostStats:
    """The ledger: one row per host, per client key, per model, plus a `total`.

    The three tables answer three halves of the operator's question (issues
    #208, #259). Per host: what the node did with its time, states included.
    Per key: what that caller's traffic cost, states deliberately left out.
    Per model: what the model answered, the same work fields again. All are
    persisted, all are zeroed by `reset()`, and all answer for the one `period`
    the snapshot is asked for.

    Beside them sits the fleet row (issue #265): the six process counters
    `/stats` reports, with the same two bucket maps and the same `period`. It is
    the one row nobody increments per request — `Stats` already counts them, and
    `sample_fleet()` turns the difference between two probe ticks into a bucket.

    And a host row carries the same work per **model on that node**
    (`models_m` / `models_h`), the dimension the load-key estimator reads: the
    node table says what the machine did, the model table what the model did
    across the fleet, and only the pair says what one model did on one machine.
    """

    def __init__(self, names: list[str] | tuple[str, ...] = (), *,
                 path: str | Path | None = None, persist: bool = True,
                 flush_seconds: float = 30.0) -> None:
        self.path: Path | None = Path(path).expanduser() if path else None
        self.persist = bool(persist and self.path is not None)
        self.flush_seconds = max(0.0, float(flush_seconds))
        self.started_at: float = time.time()
        self.reset_at: float | None = None
        # When the per-(node, model) cumulative counters began (issue #343). A
        # fresh ledger starts them with the process; `load` keeps the file's
        # value or, for a file that never wrote one, the bound its bucket maps
        # still cover; `reset` moves it to the reset instant like `reset_at`.
        self.models_since: float | None = self.started_at
        self.sampled_seconds: float = 0.0
        self.hosts: dict[str, HostCounters] = {name: HostCounters() for name in names}
        # The per-token table (issue #208), keyed by the key's *name* — the
        # value never enters this process's ledger, and `None` is a row of its
        # own for requests that came without one (loopback).
        self.keys: dict[str | None, KeyCounters] = {}
        # The per-model table (issue #259): the same work counters, keyed by
        # the model id the request named. Rows stay after a reset, like the
        # key rows — a zeroed row says "this model has done nothing since".
        self.models: dict[str, ModelCounters] = {}
        # The fleet row (issue #265): the six process counters of `/stats`,
        # bucketed like every other row. One row, no name.
        self.fleet = FleetCounters()
        # The counters as the previous tick saw them, and nothing on disk:
        # a persisted baseline would charge the work of the *previous* process
        # to this one after a restart. `None` means "no tick yet" — the first
        # tick records nothing, like the state sampler's first tick.
        self._fleet_seen: dict[str, int] | None = None
        # The fleet the ledger was built for. A host that the file still knows
        # but the configuration no longer has keeps its numbers on disk and is
        # not shown: the page shows the fleet, not the history of a rename.
        self._fleet: list[str] = list(names)
        self._order: list[str] = list(names)
        # The state observed at the previous tick per host, and when that tick
        # was: the elapsed interval is charged to the state that held *during*
        # it, not to the one that happened to be seen at its end.
        self._observed: dict[str, str] = {}
        self._last_tick: float | None = None
        # The streams observed at the previous tick per host (#146), and when
        # that tick was: the same left-Riemann rule as the states, kept apart
        # from `_observed` because a host that did not answer a tick drops out
        # instead of holding its last count.
        self._stream_seen: dict[str, dict[str, int]] = {}
        self._last_stream_tick: float | None = None
        self._last_flush: float = 0.0
        self.dirty = False
        self.cross: dict[str, dict[str, Any]] = {}
        # ^ one blob per node range (`7d`, `30d`), written by `set_cross` and
        #   chosen by `cross_view(period)`: a look at 30 d must not discard the
        #   7 d read, and a period the node cannot answer for has no blob at
        #   all (issue #268).

    # -- rows --------------------------------------------------------------
    def host(self, name: str) -> HostCounters:
        """The row for `name`, created on first use and kept in display order."""
        if name not in self.hosts:
            self.hosts[name] = HostCounters()
            self._order.append(name)
        return self.hosts[name]

    @property
    def names(self) -> list[str]:
        return list(self._order)

    def warm_report(self, *, now: float | None = None,
                    window: float = WARM_WINDOW_SECONDS
                    ) -> dict[str, dict[str, dict[str, Any]]]:
        """The warm prefill latency of every `(model, node)` pair that has one.

        `{model: {host: {"ttft_s", "minutes", "cached", "prompt"}}}` — the shape
        `/healthz → threads.warm_pp` serves (issue #288). Only pairs with at
        least one warm minute appear; a pair without one is *absent*, not zero,
        because "no warm minute in the window" and "0 s to the first token" are
        different claims and the page has to be able to tell them apart.

        Read straight off the minute grid, nothing is written and no row is
        created — a model that a node never served costs one dict lookup.
        """
        at = time.time() if now is None else float(now)
        out: dict[str, dict[str, dict[str, Any]]] = {}
        for name in self._order:
            row = self.hosts.get(name)
            if row is None:
                continue
            for model in row.models_m:
                summary = row.warm_prefill(model, start=at - float(window), end=at)
                if summary is not None:
                    out.setdefault(model, {})[name] = summary
        return out

    def add_host(self, name: str) -> None:
        """A node joined the fleet at runtime (issue #70).

        The ledger was built for the fleet that existed at start-up (`_fleet`
        decides which rows `snapshot()` shows); a node added at the page has to
        appear there too, from the next tick on.
        """
        self.host(name)
        if name not in self._fleet:
            self._fleet.append(name)

    def forget_host(self, name: str) -> None:
        """A node left the fleet. Its numbers stay in `hosts`, off the page.

        Same rule the class already had for a rename: the file keeps the history,
        the page shows the fleet. Nothing is deleted from disk here — a node that
        comes back under the same name finds its counters again.
        """
        self._fleet = [n for n in self._fleet if n != name]
        self._order = [n for n in self._order if n != name]

    # -- work counters -----------------------------------------------------
    def key(self, name: str | None) -> KeyCounters:
        """The row for a key's name, created on first use.

        `None` gets a row of its own rather than being folded into a neighbour:
        a request without a key is not an unknown key, and hiding it would make
        `sum(keys.requests)` smaller than the host total by exactly the loopback
        traffic — the one comparison the table exists for.
        """
        if name not in self.keys:
            self.keys[name] = KeyCounters()
        return self.keys[name]

    def _keys_by_name(self) -> list[tuple[str | None, KeyCounters]]:
        """File order: by name, the row without a key last.

        `sort_keys=True` sorts inside a JSON object and never a list, so the
        list carries its own order; a file that reorders itself on every flush
        cannot be diffed.
        """
        return sorted(self.keys.items(), key=lambda kv: (kv[0] is None, kv[0] or ""))

    def model(self, name: str) -> ModelCounters:
        """The row for a model id, created on first use (issue #259)."""
        if name not in self.models:
            self.models[name] = ModelCounters()
        return self.models[name]

    def record(self, name: str, *, usage: dict[str, Any] | None,
               client_seconds: float, ok: bool = True,
               key_name: str | None = None, model: str | None = None,
               at: float | None = None) -> None:
        """One request the node answered (streamed or not).

        Counted four times on purpose (issues #208, #259, and the (node, model)
        pair the load-key estimator reads): once on the node that did the work,
        once on the key that asked for it, once on the model it named, once on
        the pair. The caller resolves key and model once per request, so one
        answered request is exactly one row in each table and the tables can be
        compared. The pair is charged from the *same* delta the node row got —
        one `work_delta`, not a second reading of `usage`. `at` is the instant
        the buckets are charged to; production leaves it out and the ledger
        reads the clock.
        """
        host_row = self.host(name)
        delta = host_row.add_work(usage=usage, client_seconds=client_seconds,
                                  ok=ok, at=at)
        self.key(key_name).add_work(usage=usage, client_seconds=client_seconds,
                                    ok=ok, at=at)
        if model:
            self.model(model).add_work(usage=usage, client_seconds=client_seconds,
                                       ok=ok, at=at)
            host_row.add_model_work(model, delta, at=at)
        self.dirty = True

    def error(self, name: str, *, at: float | None = None) -> None:
        """A request that never reached the node: an error, and no request.

        Charged to both the cumulative counter and the two bucket maps at the
        same instant, so a windowed period counts it exactly as `reset` does.
        `requests` stays untouched: the node never saw it. `at` is the instant
        the buckets are charged to; production leaves it out and the ledger
        reads the clock.
        """
        row = self.host(name)
        row.errors += 1
        row.add_to_buckets({"errors": 1}, at=at)
        self.dirty = True

    # -- state sampling ----------------------------------------------------
    def sample(self, states: dict[str, str], *, now: float | None = None,
               maintenance: Iterable[str] = ()) -> None:
        """One probe tick: `states` is host → state, for the hosts that answered.

        The interval since the previous tick is charged to the state that was
        observed *at* that previous tick (a left Riemann sum: what was seen then
        is what held in between) — but only for a host that answered this tick
        as well. A host missing from `states` is dropped from the observation:
        it is charged nothing for the interval and nothing after it, so the
        five states add up to the time the host was actually observed, not to
        the wall clock since the start (issue #330). A host that has never
        answered is in no state and contributes nothing.

        `maintenance` names the hosts in an operator-declared maintenance window
        at this tick. Their interval is charged to `maintenance_seconds`
        instead of a state (and to `sampled_seconds` with it), and they are
        dropped from the observed states, so the state seen before the window
        does not leak across it. Maintenance time is therefore part of the
        sampled window, not a column beside it: the five states plus
        `maintenance_seconds` add up to `sampled_seconds`.

        The very first tick after a start or a reset has nothing to charge, so it
        only records the observation.
        """
        now = time.time() if now is None else float(now)
        previous = self._last_tick
        self._last_tick = now
        maintained = {name for name in maintenance
                      if isinstance(name, str) and name}
        observed = {name: state for name, state in states.items()
                    if state in STATES and name not in maintained}
        if previous is not None:
            delta = max(0.0, now - previous)
            if delta > 0:
                charged = False
                for name, state in self._observed.items():
                    if name not in observed:
                        continue
                    self.host(name).add_state(state, delta, at=now)
                    charged = True
                for name in maintained:
                    self.host(name).add_maintenance(delta, at=now)
                    charged = True
                if charged:
                    self.sampled_seconds += delta
                    self.dirty = True
        self._observed = observed

    def sample_streams(self, streams: dict[str, dict[str, int]], *,
                       now: float | None = None) -> None:
        """One probe tick: `streams` is host → {model: n}, for hosts that answered.

        The interval since the previous tick is charged to the streams observed
        *at* that previous tick (the same left-Riemann rule as `sample`):
        `n * delta` seconds go into `models_m[model][minute]` and
        `models_h[model][hour]` as `stream_seconds`. A host missing from this
        tick is not remembered for the next one, so a missing answer charges
        nothing new; a host that has never answered contributes nothing, and a
        model with n = 0 creates no bucket. The first tick after a start or a
        reset only records the observation.
        """
        now = time.time() if now is None else float(now)
        previous = self._last_stream_tick
        self._last_stream_tick = now
        if previous is not None:
            delta = max(0.0, now - previous)
            if delta > 0:
                for name, per_model in self._stream_seen.items():
                    row = self.host(name)
                    for model, count in per_model.items():
                        if count > 0:
                            row.add_stream_seconds(model, count * delta, at=now)
                if self._stream_seen:
                    self.dirty = True
        self._stream_seen = {
            name: {model: int(count)
                   for model, count in (per_model or {}).items()
                   if isinstance(count, (int, float)) and not isinstance(count, bool)
                   and count > 0}
            for name, per_model in streams.items()
            if isinstance(name, str) and isinstance(per_model, dict)
        }

    def forget_tick(self) -> None:
        """Drop the sampling clocks (after a reset: nothing before it counts).

        Both clocks: the state sampler's and the fleet sampler's. A reset
        zeroes the fleet row, so the baseline that fed it describes work that
        has just been declared gone — the next tick re-baselines and charges
        nothing, exactly as the first tick after a start does.
        """
        self._observed = {}
        self._last_tick = None
        self._stream_seen = {}
        self._last_stream_tick = None
        self._fleet_seen = None

    # -- fleet counters (issue #265) ---------------------------------------
    def sample_fleet(self, counters: Any, *, now: float | None = None) -> None:
        """One probe tick's worth of the fleet counters of `Stats`.

        `counters` is anything carrying the six attributes named in
        `FLEET_COUNTERS` (`Stats` does). They are process-lifetime and monotonic,
        so the tick stores what changed since the previous one into the minute
        and the hour that contain this tick — the same instant the states are
        charged to. Two rules make that honest:

        * the first tick after a start records nothing: there is no interval to
          charge, and the counters are already where the process began;
        * a counter **below** its last seen value means the process restarted
          under a persisted ledger. That tick records 0 and re-baselines; the
          lost tail is not a negative delta, and it must not shrink a period
          the operator is reading.

        The baseline is `_fleet_seen`, in memory only. Nothing about it is
        written to `host_stats.json`: after a restart the sampler must begin
        from "no tick yet", not from the previous process's numbers.
        """
        moment = time.time() if now is None else float(now)
        current: dict[str, int] = {}
        for key, attr in FLEET_COUNTERS:
            value = getattr(counters, attr, None)
            if isinstance(value, bool) or not isinstance(value, int):
                continue
            current[key] = value
        previous, self._fleet_seen = self._fleet_seen, current
        if previous is None:
            return
        delta: dict[str, float] = {}
        for key, value in current.items():
            last = previous.get(key)
            if last is None:
                continue
            if value < last:
                delta[key] = 0.0        # restarted: 0, never a negative
            elif value > last:
                delta[key] = float(value - last)
        if not delta:
            return
        self.fleet.add(delta, at=moment)
        self.dirty = True

    # -- cross-check -------------------------------------------------------
    def set_cross(self, rows: list[dict[str, Any]], *,
                  range_name: str, at: float | None = None,
                  error: str | None = None) -> None:
        """Store the nodes' own count for one node range — never inside the ledger.

        One blob per range (issue #268): the page may look at 7 d and then at
        30 d, and the second read must not throw the first away.
        """
        total: dict[str, Any] = {key: 0 for key in CROSS_FIELDS}
        clean: list[dict[str, Any]] = []
        for row in rows:
            entry: dict[str, Any] = {"name": str(row.get("name") or "")}
            for key in CROSS_FIELDS:
                value = row.get(key)
                number = _count(value) if key == "requests" else _number(value)
                entry[key] = number if number is not None else 0
                total[key] += entry[key]
            clean.append(entry)
        self.cross[range_name] = {
            "hosts": clean, "total": total,
            "at": round(time.time() if at is None else at, 3),
            "error": error,
        }

    def cross_view(self, period: str, *, now: float | None = None,
                   data_since: float | None = None,
                   window_seconds: float | None = None) -> dict[str, Any]:
        """`/healthz → load.cross` for `period`, in one of three states.

        **Comparable** (`7d`, `30d`, ledger at least as old as the window):
        `range` names the `?range=` the node was asked, `hosts` and `total` are
        its answer, and the page may read the row against the block — same
        span, two books.

        **Ledger shorter** (`7d`, `30d`, `data_since` inside the window): the
        node's span is the whole window, the ledger's is not (issue #269).
        `reason` is `ledger_shorter`, `coverage_seconds` is what the ledger
        really covers and `window_seconds` the nominal span; `hosts` and
        `total` still carry the node's answer for the whole span, because that
        answer is real — it is the *reading against the block* that is not.

        **Not comparable** (`15m`, `24h`, `reset`): `range` is `None` and
        `reason` says why. `hosts` stays an empty list and `total` zeros, so
        no reader can mistake a zero for a count; `error` stays `None`,
        because an unavailable span is not a failed read. A comparable range
        that has not been read yet has `at: None` and no rows — "not read",
        which is again not an error (issue #268).

        `comparable` is the conjunction of the two questions: does the node
        have this span, *and* does the ledger cover it? `now`, `data_since`
        and `window_seconds` come from `snapshot` when it has them, so the
        cross-check and the block answer from one clock and one `data_since`;
        called on its own it derives them the same way `snapshot` does.
        """
        at = time.time() if now is None else float(now)
        if window_seconds is None:
            window_seconds = (max(0.0, at - (self.reset_at or self.started_at))
                              if period == PERIOD_RESET else period_seconds(period))
        window = max(0.0, float(window_seconds))
        if data_since is None:
            if period == PERIOD_RESET:
                data_since = self.reset_at or self.started_at
            else:
                data_since = (self._oldest_bucket(minutes=window <= MINUTE_RETENTION)
                              or self.started_at)
        since = min(float(data_since), at)
        coverage = round(max(0.0, min(at - since, window)), 3)
        spans = {"coverage_seconds": coverage, "window_seconds": round(window, 3)}

        rng = node_range(period)
        if rng is None:
            return {
                "period": period,
                "range": None,
                "comparable": False,
                "reason": CROSS_REASON_NO_RANGE,
                "hosts": [],
                "total": {key: 0 for key in CROSS_FIELDS},
                "at": None,
                "error": None,
                **spans,
            }
        blob = self.cross.get(rng)
        # The ledger covers the span when its oldest bucket reaches back to the
        # window's start — one bucket of slack, because `data_since` is a bucket
        # start and the boundary slot must not decide the answer twice a minute.
        shorter = since > at - window + cross_tolerance(period)
        return {
            "period": period,
            "range": rng,
            "comparable": not shorter,
            "reason": CROSS_REASON_LEDGER_SHORTER if shorter else None,
            "hosts": [dict(row) for row in (blob or {}).get("hosts", [])],
            "total": dict((blob or {}).get("total")
                          or {key: 0 for key in CROSS_FIELDS}),
            "at": (blob or {}).get("at"),
            "error": (blob or {}).get("error"),
            **spans,
        }

    # -- reset -------------------------------------------------------------
    def reset(self, *, now: float | None = None) -> float:
        """Zero every counter, set `reset_at` and `models_since`, and persist at once.

        The file on disk holds zeros when this returns — that is the promise the
        endpoint makes, so a crash right after the click cannot resurrect the
        old numbers.
        """
        at = time.time() if now is None else float(now)
        for row in self.hosts.values():
            row.zero()
        # The key rows too (issue #208). They stay in the table after the reset
        # — a zeroed token row says "this caller exists and has done nothing
        # since", which is what the operator just asked for; deleting them would
        # make the table forget which keys the fleet has seen.
        for row in self.keys.values():
            row.zero()
        # …and the model rows (issue #259), which stay for the same reason.
        for row in self.models.values():
            row.zero()
        # …and the fleet row (issue #265). It stays too: a zeroed fleet row is
        # what every period has to answer from until the next tick charges it.
        self.fleet.zero()
        self.sampled_seconds = 0.0
        self.reset_at = at
        self.models_since = at
        self.forget_tick()
        self.dirty = True
        self.flush(force=True, now=at)
        return at

    # -- persistence -------------------------------------------------------
    def load(self, *, now: float | None = None) -> None:
        """Read the file. Missing or unparseable means zeros, never a crash.

        `now` is the clock the migration bound of `models_since` is read
        against (issue #343); production leaves it out.
        """
        if self.path is None or not self.persist:
            return
        at = time.time() if now is None else float(now)
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            # A missing ledger on the first start is the normal case, not a
            # finding (issue #175): a fresh install should not open with a warning.
            log.info("host_stats: no ledger at %s — starting from zero", self.path)
            return
        except (OSError, ValueError) as exc:
            log.warning("host_stats: ledger at %s unreadable (%s) — starting from zero",
                        self.path, exc)
            return
        if not isinstance(raw, dict):
            log.warning("host_stats: ledger at %s is not an object — starting from zero",
                        self.path)
            return
        started = _number(raw.get("started_at"))
        if started is not None and started > 0:
            # The file's start is older than this process: the ledger spans a
            # restart, which is the whole reason it is on disk.
            self.started_at = started
        reset = _number(raw.get("reset_at"))
        self.reset_at = reset if reset else None
        # When the per-(node, model) cumulative counters began (issue #343). A
        # file that never wrote the field is an upgrade: the earliest instant
        # its per-model maps can still cover is the start of the hour map's 30
        # days. With a reset younger than that the bound is `reset_at` itself,
        # so the seeded numbers are exactly "since reset".
        since = _number(raw.get("models_since"))
        if since is not None and since > 0:
            self.models_since = since
        else:
            self.models_since = max(self.reset_at or self.started_at,
                                    at - HOUR_RETENTION)
        window = _number(raw.get("sampled_seconds"))
        if window is not None:
            self.sampled_seconds = window
        rows = raw.get("hosts")
        if isinstance(rows, dict):
            rows = [{"name": name, **(value if isinstance(value, dict) else {})}
                    for name, value in rows.items()]
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict):
                    continue
                name = row.get("name")
                if not isinstance(name, str) or not name:
                    continue
                host = HostCounters.from_dict(row)
                if MODEL_CUMULATIVE not in row:
                    # An old file (issue #343): no cumulative per-model counter
                    # was written, so seed it from the bucket maps the file does
                    # hold. The next flush writes the section like any other.
                    host.models_cum = _seed_models_cum(host)
                self.hosts[name] = host
                if name not in self._order:
                    self._order.append(name)
        # The per-token table (issue #208). Optional on purpose: a file written
        # before this section existed is not broken, and its absence means an
        # empty key table — no warning, no version bump, no migration. The
        # numbers start at zero and count forward.
        keys = raw.get("keys")
        if isinstance(keys, list):
            for row in keys:
                if not isinstance(row, dict):
                    continue
                name = row.get("name")
                if name is not None and not isinstance(name, str):
                    continue
                self.keys[name] = cast("KeyCounters", KeyCounters.from_dict(row))
        # The per-model table (issue #259), optional for the same reason: a
        # file written before it existed keeps its counters and starts
        # bucketing; no version bump, no migration.
        models = raw.get("models")
        if isinstance(models, list):
            for row in models:
                if not isinstance(row, dict):
                    continue
                name = row.get("name")
                if not isinstance(name, str) or not name:
                    continue
                self.models[name] = cast("ModelCounters", ModelCounters.from_dict(row))
        # The fleet row (issue #265), optional like the two sections above: a
        # file written before it existed loads with an empty fleet row, and the
        # next tick starts bucketing. The delta baseline is *not* read from the
        # file even when the row is there — it belongs to the process.
        fleet = raw.get("fleet")
        if isinstance(fleet, dict):
            self.fleet = FleetCounters.from_dict(fleet)
        self.dirty = False

    def flush(self, *, force: bool = False, now: float | None = None) -> None:
        """Write the ledger if it changed and the flush interval has passed."""
        if not self.persist or self.path is None:
            return
        at = time.time() if now is None else float(now)
        if not force and not self.dirty:
            return
        if not force and at - self._last_flush < self.flush_seconds:
            return
        # Age the bucket maps before they are written: a slot past 24 h (minute)
        # or 30 d (hour) is gone from the file, and the cumulative counters are
        # never touched (issue #259).
        for row in (list(self.hosts.values()) + list(self.keys.values())
                    + list(self.models.values()) + [self.fleet]):
            row.prune(now=at)
        payload = {
            "version": 1,
            "started_at": round(self.started_at, 3),
            "reset_at": round(self.reset_at, 3) if self.reset_at else None,
            # When the per-(node, model) cumulative counters began (issue #343),
            # top-level like `reset_at`: one instant for the whole ledger.
            "models_since": round(self.models_since, 3) if self.models_since else None,
            "sampled_seconds": round(self.sampled_seconds, 3),
            "hosts": [self.hosts[n].as_stored(n) for n in self._order],
            # The per-token table (issue #208) beside the nodes, never inside a
            # row: it is a second dimension of the same work counters, and a
            # file the next start reads has to give both back unchanged.
            "keys": [row.as_stored(name) for name, row in self._keys_by_name()],
            # The per-model table (issue #259): the third dimension, written
            # the same way so one restart keeps all three tables.
            "models": [row.as_stored(name) for name, row in sorted(self.models.items())],
            # The fleet row (issue #265): one object, not a list — the fleet is
            # a single row. The delta baseline is deliberately absent.
            "fleet": self.fleet.as_stored(),
        }
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n",
                           encoding="utf-8")
            # Atomic: a reader sees the old file or the new one, never half.
            os.replace(tmp, self.path)
        except OSError as exc:
            log.warning("host_stats: cannot write %s (%s)", self.path, exc)
            return
        self._last_flush = at
        self.dirty = False

    # -- view --------------------------------------------------------------
    @staticmethod
    def _column_sum(rows: list[dict[str, Any]],
                    names: tuple[str, ...]) -> dict[str, Any]:
        """The total row: one column sum, no name to carry."""
        out = {key: 0 for key in names}
        for row in rows:
            for key in names:
                out[key] += row.get(key, 0)
        return {key: (out[key] if key in COUNTED_WORK else round(float(out[key]), 3))
                for key in names}

    @staticmethod
    def _bucket_row(row: WorkCounters, name: str | None, names: tuple[str, ...], *,
                    start: float, end: float, minutes: bool) -> dict[str, Any]:
        """One row's fields summed over the slots the span covers.

        Always carries `name`: every row of every table has one, and the key
        row for unkeyed traffic is `None` like in the cumulative read.
        """
        totals = row.bucket_totals(start=start, end=end, minutes=minutes)
        out: dict[str, Any] = {"name": name}
        for key in names:
            value = totals.get(key, 0)
            out[key] = int(value) if key in COUNTED_WORK else round(float(value), 3)
        return out

    @staticmethod
    def _fleet_row(total: dict[str, Any],
                   counters: dict[str, Any]) -> dict[str, Any]:
        """The fleet row: `requests`/`errors` from the total, the rest bucketed.

        `requests` and `errors` are the two numbers the ledger already counts
        per node, per key and per model. Copying them from `total` — instead of
        keeping a seventh counter that is incremented on the request path —
        makes it impossible for `load.fleet.requests` to disagree with
        `load.total.requests`, whatever period is asked for.

        The six fleet counters are the row's own; a field it does not have is 0,
        never missing, so the page reads one fixed shape in every period.
        """
        row: dict[str, Any] = {
            "requests": int(total.get("requests", 0)),
            "errors": int(total.get("errors", 0)),
        }
        for key in FLEET_FIELDS:
            row[key] = int(counters.get(key, 0))
        return row

    def _oldest_bucket(self, *, minutes: bool) -> float | None:
        """The earliest instant any row's bucket map can answer for."""
        oldest: float | None = None
        for row in (list(self.hosts.values()) + list(self.keys.values())
                    + list(self.models.values()) + [self.fleet]):
            moment = row.oldest_bucket(minutes=minutes)
            if moment is not None and (oldest is None or moment < oldest):
                oldest = moment
        return oldest

    def snapshot(self, *, now: float | None = None,
                 period: str = DEFAULT_PERIOD) -> dict[str, Any]:
        """The read shape of `/stats → host_stats` and `/healthz → load`.

        `period` chooses the span for all three tables (issue #259): `reset`
        reads the cumulative counters (the block's behaviour before the
        periods, and still the default), the four windows sum the bucket maps —
        minutes up to 24 h, hours beyond that. `window_seconds` is the nominal
        length of the selected period (900, 86400, 604800, 2592000; for
        `reset`, the seconds since it) and `since` its start. `data_since` is
        the earliest instant any bucket holds, so a fresh install can be read
        as "24 h selected, data since 10:04" instead of claiming a day of
        history it does not have.

        `sampled_seconds` is the time the states were actually sampled over —
        they differ from the window when a node did not answer a tick, and the
        page shows both instead of pretending the five states cover a window
        they do not. `maintenance_seconds` is the part of that time the node
        was in an operator-declared maintenance window, charged instead of a
        state, so the five states plus `maintenance_seconds` add up to
        `sampled_seconds`.

        `keys` (issue #208) and `models` (issue #259) are the same work
        counters per client key and per model, sorted by `requests` descending
        — the operator reads them as rankings. `keys_total` and `models_total`
        are the column sums, no name, so the page can print a total row without
        adding floats itself. The three tables answer the same span, which is
        the whole point: they are read side by side.

        `fleet` (issue #265) is the one row that is not a table: the six process
        counters `/stats` reports, for the same span. Its `requests` and
        `errors` are copied from `total` — not summed again from a second
        source — so a page that prints both cannot show two numbers for one
        thing. The other six come from the fleet row, cumulative under `reset`
        and summed from its buckets in a window.

        Every host row carries `models` (issue #343): the work per model on that
        node for the same span — the cumulative per-model counter under
        `reset`, the per-model bucket maps summed over the window otherwise. It
        is the same field set a `models[]` row carries, without the `name`, and
        an empty object for a node with no per-model work. `models_since` is
        the instant those cumulative counters began (top-level, beside
        `data_since`): equal to `reset_at` after a reset, and the start of the
        hour map's 30 days on a file upgraded from a version that had no
        per-model counters — the earliest instant the seeded numbers can cover.
        """
        at = time.time() if now is None else float(now)
        span = period_seconds(period)      # ValueError for an unknown token
        shown = self._fleet or self._order
        host_fields = WORK + STATES + ("sampled_seconds", "maintenance_seconds")
        if period == PERIOD_RESET:
            since = self.reset_at or self.started_at
            data_since = since
            host_rows = []
            for name in shown:
                if name not in self.hosts:
                    continue
                row = self.hosts[name]
                entry = row.as_dict(name)
                entry["models"] = row.model_cum_rows()
                host_rows.append(entry)
            total = self._column_sum(host_rows, host_fields)
            keys = sorted(self.keys.items(), key=lambda kv: -kv[1].requests)
            key_rows = [row.as_dict(name) for name, row in keys]
            model_items = sorted(self.models.items(),
                                 key=lambda kv: (-kv[1].requests, kv[0]))
            model_rows = [row.as_dict(name) for name, row in model_items]
            sampled = self.sampled_seconds
            fleet = self._fleet_row(total, self.fleet.as_dict())
        else:
            minutes = span <= MINUTE_RETENTION
            # The selected span is the nominal one; `data_since` says how far
            # back the buckets actually reach, so a fresh install can be read
            # as "24 h selected, data since 10:04" instead of pretending the
            # window was covered.
            since = at - span
            data_since = self._oldest_bucket(minutes=minutes) or self.started_at
            host_rows = []
            for name in shown:
                if name not in self.hosts:
                    continue
                row = self.hosts[name]
                entry = self._bucket_row(row, name, host_fields,
                                         start=since, end=at, minutes=minutes)
                entry["models"] = {
                    model: _work_row(totals) for model, totals in
                    row.model_totals(start=since, end=at, minutes=minutes).items()}
                host_rows.append(entry)
            total = self._column_sum(host_rows, host_fields)
            # One clock, not one per node: every observed host is charged the
            # same interval, so the largest row is the wall clock the sampler
            # actually covered. The `total` row keeps the sum of the rows.
            sampled = max((row["sampled_seconds"] for row in host_rows), default=0.0)
            key_rows = [self._bucket_row(row, name, WORK, start=since, end=at,
                                         minutes=minutes)
                        for name, row in self.keys.items()]
            key_rows.sort(key=lambda r: (-r["requests"], r["name"] or ""))
            model_rows = [self._bucket_row(row, name, WORK, start=since, end=at,
                                           minutes=minutes)
                          for name, row in self.models.items()]
            model_rows.sort(key=lambda r: (-r["requests"], r["name"] or ""))
            fleet = self._fleet_row(
                total, {key: int(value) for key, value in self.fleet.bucket_totals(
                    start=since, end=at, minutes=minutes).items()})
        window = round(max(0.0, at - since), 3)
        return {
            "period": period,
            "started_at": round(self.started_at, 3),
            "reset_at": round(self.reset_at, 3) if self.reset_at else None,
            "since": round(since, 3),
            "data_since": round(data_since, 3),
            # When the per-(node, model) cumulative counters began (issue
            # #343), beside `data_since`: the page prints "seit Reset" beside
            # these numbers and has to know when that span really starts.
            "models_since": (round(self.models_since, 3)
                             if self.models_since else None),
            "window_seconds": window,
            "sampled_seconds": round(sampled, 3),
            "hosts": host_rows,
            "total": total,
            # The fleet counters (issue #265), the same span as `total`: the
            # page prints them beside the node cards and must not mix a period
            # with a process-lifetime number.
            "fleet": fleet,
            "keys": key_rows,
            "keys_total": self._column_sum(key_rows, WORK),
            "models": model_rows,
            "models_total": self._column_sum(model_rows, WORK),
            "cross": self.cross_view(period, now=at, data_since=data_since,
                                     window_seconds=window),
        }
