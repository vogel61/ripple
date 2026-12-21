"""Admin surface for per-node load calibration (docs/loading-state.md §6.2/§6.3).

Mounted from `proxy.py` in the foundation wave (W0) so that `proxy.py` never has
to change again: the router exists once and the dashboard can call it from the
day it is written. W3 fills in the bodies.

Three endpoints, all admin-key protected:

* ``POST /admin/nodes/{name}/calibrate[?force=1][&what=load|curve|both]`` —
  start the job, answer 202 with the models it will load, the resident ones it
  has to unload first, and the models oMLX may evict. A 453 GB load takes
  minutes, so the job runs as its own task and the HTTP call never waits for
  it. `what` picks the half: `load` (the default, so every existing button and
  script keeps its behaviour) measures load times, `curve` runs the decode
  sweep that fills the concurrency curve (issue #210, part 3), `both` runs the
  load calibration and then the sweep under one job.
* ``POST /admin/nodes/{name}/calibrate/cancel`` — stop the running sweep. A
  cancelled run writes nothing to the curve file; a load calibration is not
  cancellable, because it unloads models and has to put them back.
* ``GET /admin/nodes/{name}/calibration`` — the stored load curve, the fit, the
  persisted decode curve, the job state and a dry-run `plan`. The plan exists
  because the dashboard's confirmation dialog must name what will be loaded and
  what may be evicted *before* the operator confirms; it is computed by the same
  function as the POST, so the dialog cannot promise something the job would not
  do. `threads` names the conversations bound to the node (issue #220): they do
  not block the job — nothing is running — but the load cycles models under them
  and costs each its prefix cache, so the dialog prices that too.

The calibration engine itself lives in `ripple/calibration.py` (pure logic and
storage, no FastAPI, no network); this module owns the conversation with the
node — which models, when a load counts as done, what has to be unloaded again.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import calibration as engine
from .backends import ModelInfo
from .curve import SOURCE_CALIBRATION
from .hosts import epoch_seconds
from .prefill_tour import TOUR_DEADLINE_SECONDS, has_prefill
from .sizes import derive_resident_size

log = logging.getLogger("ripple.calibration_api")

# oMLX's own resolution for the residency poll (§6.3.3). A load shorter than this
# is not worth a curve: startup and materialisation dominate it anyway.
POLL_SECONDS = 0.5
# The unload is a 3 s operation for 453 GB (§3), so this is generous; it is a
# bound, not an expectation.
UNLOAD_TIMEOUT_SECONDS = 15.0
# Largest and smallest must differ by this factor, or the two samples say nothing
# about the slope (§6.3.2).
MIN_SIZE_RATIO = 3.0
# The reload call blocks until the model is resident (oMLX), so this only has to
# catch a node that answered ok and then dropped the model again — it is a
# verification window, not a load ceiling.
RELOAD_VERIFY_SECONDS = 15.0

# The decode sweep (issue #210, part 3). A stream that has not finished by then
# is a hung node, not a slow one: `max_tokens` at even 5 tok/s fits easily, and
# `proxy_client` has no read timeout of its own (FA-9), so the sweep has to
# bound it or one stuck request would hold the job forever.
STREAM_TIMEOUT_FLOOR = 60.0
STREAM_TOKENS_PER_SECOND_FLOOR = 5.0
# How long the cancel endpoint waits for the job's cleanup before answering.
# The sweep itself holds nothing but its own streams, so this is generous.
CANCEL_SETTLE_SECONDS = 10.0

_TRUE = frozenset({"1", "true", "yes", "on"})
#: What `?what=` accepts. The default stays `load`, so every existing button and
#: script keeps its behaviour.
_WHAT = frozenset({"load", "curve", "both"})


class _CalibrationFailed(Exception):
    """A job that cannot finish for a reason the operator can read."""


class _LoadRefused(_CalibrationFailed):
    """The node refuses to load this model on its own (oMLX answers 409).

    Skippable: a drafter or a broken model file in the allow-list must not take
    the whole calibration down. Verified live on 15.11.2026 with
    `Qwen3.8-Flash-Next-DFlash2` ("81 parameters not in model")."""


@dataclass
class Plan:
    """What a POST would do: what it unloads, what it loads, what may go.

    `models` are the loads to be measured, `unloads` the subset that is resident
    now and has to make room for its own measurement first, `evicts` what oMLX
    may drop on the way. `note` is for the log, not for the JSON: the wire shape
    is models/evicts/error plus `unloads` (added with issue #4; the three
    original keys keep their meaning, contract §7).
    """

    models: list[ModelInfo] = field(default_factory=list)
    evicts: list[str] = field(default_factory=list)
    unloads: list[str] = field(default_factory=list)
    error: str | None = None
    note: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"models": [m.id for m in self.models],
                "evicts": list(self.evicts),
                "unloads": list(self.unloads),
                "error": self.error}


# ---------------------------------------------------------------------------
# Helpers: identity, sizes, time
# ---------------------------------------------------------------------------
def _node_id(host) -> str | None:
    """The FA-21 key: the machine identity, then the cluster ids (issue #284).

    `owner_hash` is the machine — it survives a rename, a re-address and a
    cluster that is switched off — so it is the key. The declared `node_id` and
    the cluster id the node reported stay as fallbacks: while `device-info` is
    unreadable the identity is unknown, and a curve measured under the old key
    must still be found instead of silently reading as "never calibrated".
    """
    return host.identity_seen or host.cfg.node_id or host.node_id_seen


def _resident_bytes(host, info: ModelInfo) -> int:
    """The planned resident bytes for `info` on `host` (issue #319).

    One call to the host's accessor — the same number `placement.residency_tier`
    and `HostRuntime._forecast` use — so calibration never grows a second size
    rule. A test double without a `HostRuntime` still uses the canonical rule
    with no offload metadata.
    """
    accessor = getattr(host, "resident_size", None)
    if accessor is not None:
        return accessor(info.id).bytes or 0
    return derive_resident_size(info, None).bytes or 0


def _size_gb(host, info: ModelInfo) -> float:
    """Planned resident size in GB — the same number placement prices (#319)."""
    return round(float(_resident_bytes(host, info)) / 1e9, 2)


def _now_iso() -> str:
    """ISO-8601 with the local offset, the shape the calibration file stores."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


async def _residency(host) -> dict[str, ModelInfo]:
    """The node's current view, fetched fresh where the backend allows it.

    `host.models` is only as fresh as the last refresh tick (10 s live, an hour
    in a test), and the model choice depends on what is loaded *now*.
    """
    if host.backend is None:
        return dict(host.models or {})
    try:
        residency = await host.backend.residency()
    except (httpx.HTTPError, ValueError, OSError) as exc:
        log.warning("calibration_residency_failed node=%s error=%s", host.cfg.name, exc)
        residency = None
    if residency is None:
        return dict(host.models or {})
    host.models = residency
    return residency


# ---------------------------------------------------------------------------
# Model choice (§6.3.2) and the eviction forecast (§6.3.5)
# ---------------------------------------------------------------------------
def _size_ratio(host, models: list[ModelInfo]) -> float:
    """Largest / smallest resident size in a candidate set (>= 1.0)."""
    sizes = [float(_resident_bytes(host, m)) for m in models]
    if len(sizes) < 2:
        return 0.0
    smallest, largest = min(sizes), max(sizes)
    return largest / smallest if smallest > 0 else 0.0


def _pick_models(host, residency: dict[str, ModelInfo], entry_loaded: set[str],
                 wanted: int) -> Plan:
    """Largest and smallest usable model on this node, plus one in between.

    Candidates are the node's allow-list (everything it reports when the list is
    empty) minus models with no size, because the curve is seconds per GB.

    A *resident* model is not a candidate while two models that are not loaded
    span the range: measuring it means unloading it first, and that takes the
    residency away from the node for the length of the job. When nothing else is
    left — the M5's allow-list holds exactly two models and both are normally
    resident, so the plan used to answer 409 and the operator had to unload by
    hand (the live evidence from the loading-state work) — such a model is taken
    anyway: the job unloads it, measures the load and puts it back (`_reload`).

    The entry host's models are dropped where that still leaves two: those carry
    the operator's session, and loading one on this node is the cheapest way to
    evict it. A preference, not a rule — a fleet with two nodes and one session
    model still needs a calibration.
    """
    allow = host.cfg.models
    usable = [m for m in residency.values()
              if (not allow or m.id in allow) and _resident_bytes(host, m) > 0]
    # Size first, so largest/smallest are the extremes; `loaded` only breaks a
    # tie in favour of the model the job does not have to unload.
    usable.sort(key=lambda m: (_resident_bytes(host, m), m.loaded))
    fresh = [m for m in usable if not m.loaded]
    pool = (fresh if len(fresh) >= 2 and _size_ratio(host, fresh) >= MIN_SIZE_RATIO
            else usable)
    if len(pool) < 2:
        return Plan(error=(f"{host.cfg.name} offers {len(pool)} usable model(s); "
                           f"a calibration needs at least two"))
    if len(pool) >= 2 and entry_loaded:
        # The entry host's models carry the operator's session, so they are the
        # ones we would rather not load. But the preference must not destroy the
        # spread: on beta it removed the only small model (6,5 GB, resident on
        # the M5) and left 111,6 vs 159,2 GB — a 1,4× range, which says nothing
        # about the slope. Drop them only while what remains still spans 3×.
        preferred = [m for m in pool if m.id not in entry_loaded]
        if len(preferred) >= 2 and _size_ratio(host, preferred) >= MIN_SIZE_RATIO:
            pool = preferred
    smallest, largest = pool[0], pool[-1]
    ratio = _size_ratio(host, pool)
    if ratio < MIN_SIZE_RATIO:
        return Plan(error=(f"the usable models on {host.cfg.name} differ by only "
                           f"{ratio:.1f}× in size; a calibration needs at least "
                           f"{MIN_SIZE_RATIO:.0f}×"))

    chosen = [largest, smallest]
    note = None
    if wanted >= 3 and len(pool) > 2:
        # The geometric mean is the size where a fixed cost would show up: it is
        # the middle of the curve, not the middle of the range.
        middle = math.sqrt(float(_resident_bytes(host, smallest)) *
                           float(_resident_bytes(host, largest)))
        rest = [m for m in pool if m.id not in (smallest.id, largest.id)]
        chosen.append(min(rest,
                          key=lambda m: abs(float(_resident_bytes(host, m)) - middle)))
    elif wanted >= 3:
        note = (f"only two usable models on {host.cfg.name}: measuring two sizes "
                f"instead of {wanted}")
    unloads = [m.id for m in chosen if m.loaded]
    if unloads:
        note = ((note + "; ") if note else "") + \
            f"resident and unloaded for the measurement: {', '.join(unloads)}"
    return Plan(models=chosen, unloads=unloads,
                evicts=_forecast_evicts(host, residency, chosen, unloads),
                note=note)


def _forecast_evicts(host, residency: dict[str, ModelInfo], chosen: list[ModelInfo],
                     unloads: list[str] | None = None) -> list[str]:
    """What oMLX would drop to fit the calibration models — read-only.

    Same arithmetic as `placement.residency_tier` (FA-18): oMLX's own
    `resident_size()` of everything loaded plus the models we are about to load,
    against `hard_threshold × ceiling`, evicting in LRU order until it fits.
    Nothing is evicted by us; the job only *reports* what actually disappeared.

    Models in `unloads` leave residency before the first load, so they do not
    count against the ceiling twice — the forecast would otherwise predict an
    eviction that the job's own unload has already made unnecessary.
    """
    ceiling = host.ceiling_bytes
    if not ceiling:
        return []
    gone = set(unloads or ())
    loaded = [m for m in residency.values() if m.loaded and m.id not in gone]
    target = host.cfg.hard_threshold * ceiling
    remaining = sum(_resident_bytes(host, m) for m in loaded)
    remaining += sum(_resident_bytes(host, m) for m in chosen)
    if remaining <= target:
        return []
    evicts: list[str] = []
    for m in sorted(loaded, key=lambda m: m.last_access or 0.0):
        if remaining <= target:
            break
        evicts.append(m.id)
        remaining -= _resident_bytes(host, m)
    return evicts


# ---------------------------------------------------------------------------
# The job (§6.3)
# ---------------------------------------------------------------------------
async def _measure(host, model: str, max_seconds: float) -> float:
    """Seconds this node needed for one load.

    oMLX's `/v1/models/{id}/load` blocks until the model is resident, so the wall
    time of the call *is* the load time — and on the instances measured on
    15.11.2026 that is the only usable source: `loading_started_at` there carries
    a monotonic clock value (158021.3 s after boot on beta), not an epoch, and
    it does not move while the load runs. Read as epoch it would store a sample of
    ~1.8 billion seconds. When the field *is* an epoch it is preferred, because it
    excludes our own request latency (`ripple.hosts.epoch_seconds` decides).
    """
    started = time.time()
    # The client timeout must not be shorter than the ceiling the job waits for,
    # or a slow load would be reported as a refusal while it is still running.
    ok = await host.backend.load(model, timeout=max(600.0, float(max_seconds)))
    if not ok:
        raise _LoadRefused(f"the node refused to load {model}")
    deadline = time.monotonic() + max(1.0, float(max_seconds))
    omlx_started: float | None = None
    while True:
        residency = await host.backend.residency()
        now = time.time()
        if residency is not None:
            info = residency.get(model)
            if info is None:
                raise _CalibrationFailed(f"{model} disappeared from the node while loading")
            if omlx_started is None:
                omlx_started = epoch_seconds(info.loading_started_at, now, max_seconds)
            if info.loaded:
                if omlx_started is not None:
                    return round(max(0.0, now - omlx_started), 1)
                log.info("calibration_timestamp_unusable node=%s model=%s — measuring "
                         "from the load call", host.cfg.name, model)
                # From issuing the call to the first sighting of `loaded`. This is
                # right whether the load call blocks (oMLX does) or returns as soon
                # as the load is queued — the wall time of the call alone would be
                # 0 in the second case.
                return round(max(0.0, now - started), 1)
        if time.monotonic() >= deadline:
            raise _CalibrationFailed(f"load of {model} did not finish within "
                                     f"{float(max_seconds):.0f} s")
        await asyncio.sleep(POLL_SECONDS)


async def _restore(host, models: list[str]) -> list[str]:
    """Unload every calibration model and verify. Returns what would not go.

    A model the job did not load is never touched: the previous loaded set is
    restored "as far as it can" (§9) — bringing back a model oMLX evicted would
    be a load RIPPLE causes for no request, which NZ-4 forbids.
    """
    if host.backend is None or not models:
        return list(models)
    for model in models:
        try:
            await host.backend.unload(model)
        except (httpx.HTTPError, ValueError, OSError) as exc:
            log.warning("calibration_unload_failed node=%s model=%s error=%s",
                        host.cfg.name, model, exc)
    deadline = time.monotonic() + UNLOAD_TIMEOUT_SECONDS
    while True:
        residency = await host.backend.residency()
        if residency is not None:
            host.models = residency
            still = [m for m in models
                     if residency.get(m) is not None and residency[m].loaded]
            if not still:
                return []
        else:
            still = list(models)
        if time.monotonic() >= deadline:
            return still
        await asyncio.sleep(POLL_SECONDS)


async def _reload(host, models: list[str], max_seconds: float) -> list[str]:
    """Load back the models the job unloaded before measuring. Returns failures.

    The mirror image of `_restore`: a model that was resident when the job
    started has to be resident when it ends, or the calibration left the node
    worse than it found it. It is only ever called for models this job unloaded
    itself — `plan.unloads` — never for one oMLX evicted on its own.

    Each load is supervised like the measured ones (`begin_loading`): the node is
    loading a 453 GB model, and that is exactly the state the loading flag and
    the suspended probes exist for.
    """
    if host.backend is None or not models:
        return list(models)
    failed: list[str] = []
    for model in models:
        info = (host.models or {}).get(model)
        size_gb = _size_gb(host, info) if info is not None else None
        host.begin_loading(model, size_gb=size_gb,
                           eta_seconds=host.estimate_load_seconds(size_gb),
                           source="calibration_restore")
        try:
            ok = await host.backend.load(model, timeout=max(600.0, float(max_seconds)))
        except (httpx.HTTPError, ValueError, OSError) as exc:
            log.warning("calibration_reload_failed node=%s model=%s error=%s",
                        host.cfg.name, model, exc)
            ok = False
        finally:
            host.end_loading("calibration_restore_done")
        if not ok:
            failed.append(model)
            continue
        log.info("calibration_reload node=%s model=%s", host.cfg.name, model)

    # The load call blocks on oMLX, but a node that answered ok and then dropped
    # the model again must not be reported as restored: verify like `_restore`.
    deadline = time.monotonic() + max(1.0, min(float(max_seconds), RELOAD_VERIFY_SECONDS))
    while True:
        residency = await host.backend.residency()
        missing = [m for m in models if m not in failed]
        if residency is not None:
            host.models = residency
            missing = [m for m in missing
                       if residency.get(m) is None or not residency[m].loaded]
        if not missing:
            return failed
        if time.monotonic() >= deadline:
            log.warning("calibration_reload_incomplete node=%s models=%s",
                        host.cfg.name, ",".join(missing))
            return failed + missing
        await asyncio.sleep(POLL_SECONDS)


# ---------------------------------------------------------------------------
# The decode sweep (issue #210, part 3)
# ---------------------------------------------------------------------------
#: One word per token is close enough for a fixed prompt size: what has to be
#: comparable across runs is the *size*, not an exact count (the sweep never
#: reads a tokenizer, and the node's own `prompt_tokens` is the truth anyway).
_FILLER = (
    "the", "fleet", "measures", "decode", "throughput", "on", "a", "quiet",
    "node", "while", "every", "other", "stream", "waits", "for", "its", "turn",
    "and", "the", "scheduler", "keeps", "the", "batch", "full", "so", "that",
    "each", "token", "costs", "what", "it", "costs",
)


class _ModelGone(Exception):
    """The node no longer serves the model (404 / `model_not_found`)."""


def _calibration_prompt(cfg, *, level: int, round_index: int, nonce: str) -> str:
    """A deterministic prompt of about `cfg.curve.prompt_tokens` tokens.

    The first words carry the run's nonce, the level and the round, so no two
    requests of a run share a prefix. Without that, a node that caches prefixes
    would answer the second round (and every level after the first) out of the
    cache and the sweep would measure the cache instead of the decode. The
    filler is a fixed word list, so the size is the same in every run.
    """
    words = f"[calibration {nonce} level {level} round {round_index}]".split()
    target = max(1, int(cfg.prompt_tokens))
    while len(words) < target:
        words.append(_FILLER[len(words) % len(_FILLER)])
    return " ".join(words)


def _sse_payload(event: bytes) -> dict[str, Any] | None:
    """The JSON object of one SSE event, or None for `[DONE]`/non-JSON events."""
    for line in event.split(b"\n"):
        if not line.startswith(b"data:"):
            continue
        raw = line[5:].strip()
        if not raw or raw == b"[DONE]":
            continue
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


async def _one_stream(client, host, model: str, prompt: str,
                      cfg) -> float | None:
    """One streaming completion, measured from its own first-to-last token.

    The rate is `(completion_tokens - 1) / (t_last - t_first)` — the decode
    span of this stream, never the wall time of the call: prefill is the part a
    concurrency curve must not include, and a 512-token prompt prefills for
    longer than it decodes at low concurrency.

    Returns None when the stream produced fewer than two tokens (nothing to
    divide). Raises `_ModelGone` when the node says the model is no longer
    there; every other failure is raised too, and the caller counts it as a
    lost sample.

    The client is the proxy's own (`ripple.proxy_client`), so the sweep speaks
    to the node exactly as a client request would — same address, same key,
    same SSE framing — without going through placement, the thread registry or
    the ledger: it is the operator's measurement, not a request to serve.
    """
    url = f"{host.resolved_address}/v1/chat/completions"
    body: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": True,
        # The node reports the completion it actually produced; without it the
        # rate would count our deltas, which is the same number only by luck.
        "stream_options": {"include_usage": True},
        "max_tokens": int(cfg.max_tokens),
        "temperature": 0.0,
    }
    headers = {"content-type": "application/json", "accept": "text/event-stream"}
    api_key = host.cfg.api_key
    if api_key:
        headers["authorization"] = f"Bearer {api_key}"
    limit = max(STREAM_TIMEOUT_FLOOR,
                float(cfg.max_tokens) / STREAM_TOKENS_PER_SECOND_FLOOR * 2.0)
    req = client.build_request("POST", url, json=body, headers=headers,
                               timeout=httpx.Timeout(limit, connect=10.0))
    resp = await client.send(req, stream=True)
    first: float | None = None
    last: float | None = None
    deltas = 0
    completion: int | None = None
    try:
        if resp.status_code >= 400:
            detail, kind = "", ""
            try:
                raw = await resp.aread()
                payload = json.loads(raw or b"{}")
                err = payload.get("error") if isinstance(payload, dict) else None
                if isinstance(err, dict):
                    detail = str(err.get("message") or err.get("type") or "")
                    kind = str(err.get("type") or "")
                elif err:
                    detail = str(err)
            except (ValueError, httpx.HTTPError, OSError):
                pass
            message = f"{model}: HTTP {resp.status_code} {detail}".strip()
            if (resp.status_code == 404 or kind in ("model_not_found", "not_found_error")
                    or "not found" in detail.lower()):
                raise _ModelGone(message)
            raise RuntimeError(message)

        buf = b""
        async for chunk in resp.aiter_raw():
            buf += chunk
            while True:
                idx = buf.find(b"\n\n")
                if idx < 0:
                    break
                event, buf = buf[:idx], buf[idx + 2:]
                payload = _sse_payload(event)
                if payload is None:
                    continue
                usage = payload.get("usage")
                if isinstance(usage, dict) and usage.get("completion_tokens") is not None:
                    try:
                        completion = int(usage["completion_tokens"])
                    except (TypeError, ValueError):
                        pass
                for choice in payload.get("choices") or []:
                    if not isinstance(choice, dict):
                        continue
                    delta = choice.get("delta")
                    if not isinstance(delta, dict):
                        continue
                    # A reasoning model decodes into `reasoning_content` and may
                    # never write `content` inside the budget (#215): measured on
                    # the live fleet, 128 completion tokens of which 128 were
                    # reasoning and 0 content — the sweep counted no token, called
                    # every level "no sample", and left the curve empty while the
                    # node was decoding. The span is what a rate needs, whichever
                    # of the two fields carries the text.
                    text = delta.get("content") or delta.get("reasoning_content")
                    if not text:
                        continue
                    moment = time.perf_counter()
                    if first is None:
                        first = moment
                    last = moment
                    deltas += 1
    finally:
        try:
            await resp.aclose()
        except (httpx.HTTPError, OSError):
            pass

    tokens = completion if completion is not None else deltas
    if first is None or last is None or tokens < 2 or last <= first:
        return None
    return (tokens - 1) / (last - first)


def _settle_job(job: dict[str, Any], error: str | None, cancelled: bool,
                restore_error: str | None = None) -> None:
    """Write the job's final verdict. The one place `state`/`step` are set.

    `restore_error` is a report about the node, not about the measurement: a
    job whose measurement succeeded is `done` even when a model would not come
    back, and the sentence travels in `error` so the operator sees it.
    """
    if error is None:
        job["state"] = "done"
        job["step"] = "done"
        job["error"] = restore_error
    else:
        job["state"] = "failed"
        job["step"] = "cancelled" if cancelled else "failed"
        job["error"] = f"{error} ({restore_error})" if restore_error else error


def _curve_job_block(levels: int) -> dict[str, Any]:
    """The progress block the job carries while (and after) a sweep runs.

    `levels` is one row per concurrency level in the order they are measured;
    `current` counts the levels that are finished (done or skipped), so a
    progress bar is `current / total` whatever the run did. `models` is filled
    by the POST, `model` by the job as it moves through them — one sweep per
    (node, model), because two models on one node have two curves.

    `levels` describes the model the job is on *now*; `results` keeps every
    point measured so far, per model, so a sweep over two models does not lose
    the first one's progress when the second one starts (and a reader can tell
    a level that was skipped from one that was measured and then replaced).
    """
    return {
        "models": [],
        "model": None,
        "levels": [{"level": level, "state": "pending", "rate": None, "samples": 0}
                   for level in range(1, max(1, int(levels)) + 1)],
        "current": 0,
        "total": max(1, int(levels)),
        "reason": None,
        "results": {},
    }


async def _run_curve_job(ripple, host, name: str, job: dict[str, Any],
                         models: list[str]) -> None:
    """Stream `samples_per_level × n` requests per level and store the means.

    Nothing is written until the whole run is finished: the points are buffered
    in memory and `store.record`/`store.save(force=True)` run once at the end.
    That is what makes the issue's invariant true — a cancelled run, or one
    whose model disappeared, leaves the curve file exactly as it found it, and
    only complete levels are ever in the buffer.

    The node is taken out of the pool for the run (an in-memory maintenance
    window, like the load job): a request the operator's traffic adds at the
    same time would be one more stream than the level says, and the measured
    rate would describe neither.
    """
    ccfg = ripple.cfg.placement.curve
    progress = job.get("curve") or _curve_job_block(ccfg.levels)
    job["curve"] = progress
    store = ripple.fleet.curves
    buffered: dict[str, dict[int, tuple[float, int]]] = {}
    nonce = str(job.get("id", ""))[:8] or "run"
    error: str | None = None
    cancelled = False
    written = 0
    operator_window = host.maintenance
    if operator_window is None:
        ripple.maintenance.set(name, by="calibration", note=f"job {job.get('id', '')}")
        ripple._apply_windows()
        log.info("calibration_curve_maintenance node=%s (out of service for the sweep)",
                 name)
    try:
        if host.backend is None:
            raise _CalibrationFailed("the node has no backend (it is not resolved)")
        if not host.resolved_address:
            raise _CalibrationFailed("the node has no resolved address to stream from")
        if store is None:
            raise _CalibrationFailed("no curve store is loaded")
        if not models:
            raise _CalibrationFailed("no resident model the plan would use; "
                                     "a decode sweep measures a model that is loaded")
        client = ripple.proxy_client
        for model in models:
            progress["model"] = model
            progress["current"] = 0
            for entry in progress["levels"]:
                entry.update(state="pending", rate=None, samples=0)
            per_level: dict[int, tuple[float, int]] = {}
            gone: str | None = None
            for entry in progress["levels"]:
                level = int(entry["level"])
                entry["state"] = "running"
                job["step"] = f"curve {model} n={level}"
                rates: list[float] = []
                for round_index in range(int(ccfg.samples_per_level)):
                    prompt = _calibration_prompt(ccfg, level=level,
                                                 round_index=round_index, nonce=nonce)
                    results = await asyncio.gather(*[
                        _one_stream(client, host, model, prompt, ccfg)
                        for _ in range(level)], return_exceptions=True)
                    for result in results:
                        if isinstance(result, _ModelGone):
                            gone = str(result)
                        elif isinstance(result, BaseException):
                            log.warning("calibration_curve_sample_failed node=%s "
                                        "model=%s level=%d error=%s",
                                        name, model, level, result)
                        elif result is not None:
                            rates.append(result)
                    if gone is not None:
                        break
                if gone is not None:
                    # The model left the node mid-level: the level is partial,
                    # so it is not a point, and nothing after it can be taken.
                    entry["state"] = "skipped"
                    break
                if not rates:
                    entry["state"] = "skipped"
                    progress["current"] += 1
                    log.warning("calibration_curve_level_skipped node=%s model=%s "
                                "level=%d reason=no sample", name, model, level)
                    continue
                mean = sum(rates) / len(rates)
                entry["rate"] = round(mean, 1)
                entry["samples"] = len(rates)
                entry["state"] = "done"
                per_level[level] = (mean, len(rates))
                progress.setdefault("results", {}).setdefault(model, {})[str(level)] = {
                    "rate": round(mean, 1), "samples": len(rates)}
                progress["current"] += 1
                log.info("calibration_curve_point node=%s model=%s level=%d "
                         "rate=%.1f samples=%d", name, model, level, mean, len(rates))
            buffered[model] = per_level
            if gone is not None:
                progress["reason"] = gone
                for entry in progress["levels"]:
                    if entry["state"] in ("pending", "running"):
                        entry["state"] = "skipped"
                progress["current"] = progress["total"]
                log.warning("calibration_curve_model_gone node=%s model=%s reason=%s "
                            "levels_kept=%d", name, model, gone, len(per_level))

        if not any(buffered.values()):
            raise _CalibrationFailed(
                progress.get("reason") or
                "no concurrency level produced a decode rate")

        # The only write of the run, and there is no `await` in it: a cancel
        # cannot land between the records and the save.
        node_key = host.curve_key()
        for model, per_level in buffered.items():
            for level, (rate, samples) in sorted(per_level.items()):
                store.record(node_key, model, level, rate, samples,
                             source=SOURCE_CALIBRATION)
                written += 1
        store.save(force=True)
        ripple.stats.calibrations_ok += 1
        log.info("calibration_curve_done node=%s key=%s models=%s points=%d",
                 name, node_key, ",".join(buffered), written)
    except _CalibrationFailed as exc:
        error = str(exc)
        log.warning("calibration_curve_failed node=%s error=%s", name, exc)
    except asyncio.CancelledError:
        cancelled = True
        error = "cancelled"
        log.info("calibration_curve_cancelled node=%s points_dropped=%d",
                 name, sum(len(v) for v in buffered.values()))
        raise
    except Exception as exc:  # noqa: BLE001 — a job must never take the loop down
        log.exception("calibration_curve_crashed node=%s", name)
        error = f"{type(exc).__name__}: {exc}"
    finally:
        if operator_window is None and ripple.maintenance.clear(name):
            ripple._apply_windows()
            log.info("calibration_curve_maintenance_clear node=%s", name)
        _settle_job(job, error, cancelled)


async def _run_both(ripple, host, name: str, job: dict[str, Any],
                    plan: Plan) -> None:
    """`what=both`: the load calibration, then the decode sweep, one job.

    The sweep runs on the models the plan names that were resident when the
    POST arrived — the load job unloads a resident model only to measure its
    load and puts it back, so by the time the sweep starts they are resident
    again. A load half that fails stops the run: there is no point sweeping a
    node whose calibration just told the operator it cannot load.
    """
    try:
        error, restore_error = await _run_job(ripple, host, name, job, plan,
                                              settle=False)
        if error is not None:
            _settle_job(job, error, job.get("step") == "cancelled", restore_error)
            return
        job["step"] = "curve"
        await _run_curve_job(ripple, host, name, job, list(job["curve"]["models"]))
        # The sweep's settle writes the final `error`; the load half's restore
        # report is still a fact about the node and must not be lost with it.
        if restore_error and job.get("state") == "done" and not job.get("error"):
            job["error"] = restore_error
    except asyncio.CancelledError:
        # The sweep settles itself; this is the load half being cancelled
        # before it could. Same verdict either way.
        _settle_job(job, "cancelled", True)
        raise


async def _run_job(ripple, host, name: str, job: dict[str, Any],
                   plan: Plan, *, settle: bool = True
                   ) -> tuple[str | None, str | None]:
    """Load each chosen model, measure it, unload, store. Never raises.

    The job owns the node for its duration: one at a time per node, and the
    host's probes are suspended for each load exactly like a cold load RIPPLE
    caused itself, because that is what it is.

    A model that is already resident cannot be measured — it would take zero
    seconds — so it is unloaded first and loaded back once the curve is written
    (`plan.unloads`, issue #4). That is the only case in which this job takes a
    model out of a node without a request having asked for it, which is why
    `restore_failed` exists: whatever does not come back is reported in the job
    and in the log, and the node's residency is part of the job's result.

    `settle=False` leaves `state`/`step`/`error` alone and returns
    `(error, restore_error)` instead: `what=both` runs this half and then the
    decode sweep under one job, and only the second half may declare it
    finished.
    """
    ld = ripple.cfg.placement.loading
    chosen = [m.id for m in plan.models]
    # Only what this job actually asked the node to load is ever unloaded again.
    attempted: list[str] = []
    # Models that were resident when the job started and had to go for their own
    # measurement. They are loaded back in the `finally` block, after the curve
    # is stored and before the node leaves the maintenance window.
    unloaded_before: list[str] = []
    before: set[str] = set()
    # `ok` is the measurement, `error` the job's verdict: the job is only
    # settled after its cleanup, so both are read there, not in the handlers.
    ok = False
    error: str | None = None
    restore_error: str | None = None
    cancelled = False
    samples: list[tuple[float, float]] = []
    measured: list[str] = []          # the models behind `samples`, same order
    node_id = _node_id(host)
    # The job owns the node: while it runs, no new work may be routed here. That
    # is the operator's maintenance flag, set in memory only — a window the
    # operator declared stays untouched, and this one never reaches the file
    # (`save()` skips `by="calibration"`), so a crash cannot leave the node out.
    operator_window = host.maintenance
    if operator_window is None:
        ripple.maintenance.set(name, by="calibration", note=f"job {job.get('id', '')}")
        ripple._apply_windows()
        log.info("calibration_maintenance node=%s (out of service for the job)", name)
    try:
        if host.backend is None:
            raise _CalibrationFailed("the node has no backend (it is not resolved)")
        store = ripple.fleet.calibration
        if store is None:
            raise _CalibrationFailed("no calibration store is loaded")
        if plan.note:
            log.warning("calibration_models node=%s note=%s", name, plan.note)
        # The plan is a snapshot from the POST; the job asks the node once more,
        # because a model may have been loaded or evicted in between and
        # "resident right now" is what decides whether it has to be unloaded
        # before it can be measured.
        residency = await _residency(host)
        resident_now = {m.id for m in residency.values() if m.loaded}
        before = set(resident_now)
        for info in plan.models:
            size_gb = _size_gb(host, info)
            if info.id in resident_now:
                # A resident model measures zero seconds: it has to leave the
                # node before the load that is to be timed. `_reload` brings it
                # back, so the node ends up as resident as it was found.
                job["step"] = f"unload {info.id}"
                left = await _restore(host, [info.id])
                if left:
                    raise _CalibrationFailed(
                        f"could not unload {', '.join(left)} before measuring it")
                resident_now.discard(info.id)
                unloaded_before.append(info.id)
                log.info("calibration_unload_before node=%s model=%s", name, info.id)
            job["step"] = f"load {info.id}"
            attempted.append(info.id)
            host.begin_loading(info.id, size_gb=size_gb,
                               eta_seconds=host.estimate_load_seconds(size_gb),
                               source="calibration")
            try:
                seconds = await _measure(host, info.id, ld.max_seconds)
            except _LoadRefused as exc:
                # A model the node will not load on its own (a drafter, a broken
                # file) is skipped, not fatal: the sizes that do load still make a
                # curve, and aborting would waste the loads already paid for.
                host.end_loading("calibration_skipped")
                job["skipped"].append({"model": info.id, "reason": str(exc)})
                log.warning("calibration_model_skipped node=%s model=%s reason=%s",
                            name, info.id, exc)
                continue
            except BaseException:
                host.end_loading("calibration_failed")
                raise
            host.end_loading("calibration_done")
            samples.append((size_gb, seconds))
            measured.append(info.id)
            log.info("calibration_sample node=%s model=%s size_gb=%.2f seconds=%.1f",
                     name, info.id, size_gb, seconds)
            # Free the node before the next candidate is tried (#304): a node
            # whose largest model nearly fills it refuses every load that
            # follows, so the sweep would measure only one model even when two
            # are measurable. Each load then also starts from the same
            # residency, which is the honest measurement. `attempted` already
            # names this model, so the final `_restore` still verifies it.
            job["step"] = f"unload {info.id}"
            left = await _restore(host, [info.id])
            if left:
                raise _CalibrationFailed(
                    "could not unload " + ", ".join(left) + " after measuring it")

        job["step"] = "unload"
        leftovers = await _restore(host, attempted)
        if leftovers:
            raise _CalibrationFailed("could not unload " + ", ".join(leftovers))
        if len(samples) < 2:
            detail = ("; skipped: " + ", ".join(s["model"] for s in job["skipped"])
                      if job["skipped"] else "")
            raise _CalibrationFailed(
                f"only {len(samples)} load(s) could be measured; a curve needs two{detail}")

        # Samples and their model names must stay aligned: the GET maps them by
        # index, and a skipped model must not shift the table.
        pairs = sorted(zip(samples, measured), key=lambda item: item[0][0])
        # Re-read the file before writing: another instance (a second RIPPLE on
        # the same machine, or a hand edit) may have calibrated a different node
        # since this process started, and saving our in-memory copy would drop it.
        path = ripple.cfg.placement.loading.calibration_file
        fresh = engine.load(path)
        if fresh is not None and fresh is not store:
            store.nodes.update(fresh.nodes)
        engine.record(store, str(node_id), [pair for pair, _ in pairs],
                      by="dashboard", when=_now_iso(),
                      models=[model for _, model in pairs], host=name)
        engine.save(path, store)
        ripple.stats.calibrations_ok += 1
        # `state` and `step` are set at the end of the `finally` block: the job
        # is not done while the models it unloaded are still coming back.
        ok = True
        log.info("calibration_done node=%s node_id=%s samples=%d models=%s",
                 name, node_id, len(samples), ",".join(chosen))
    except _CalibrationFailed as exc:
        error = str(exc)
        log.warning("calibration_failed node=%s error=%s", name, exc)
    except asyncio.CancelledError:
        cancelled = True
        error = "cancelled"
        raise
    except Exception as exc:  # noqa: BLE001 — a job must never take the loop down
        log.exception("calibration_crashed node=%s", name)
        error = f"{type(exc).__name__}: {exc}"
    finally:
        try:
            host.end_loading("calibration_done")   # idempotent
            if not ok and host.backend is not None:
                try:
                    leftovers = await _restore(host, attempted)
                except Exception:  # noqa: BLE001 — cleanup must not mask the reason
                    log.warning("calibration_restore_failed node=%s", name)
                    leftovers = list(attempted)
                if leftovers:
                    # A model that would not unload keeps occupying the node, and
                    # the operator has to know — the job's own error is already set.
                    job["restore_failed"] = leftovers
                    restore_error = f"could not unload: {', '.join(leftovers)}"
            # What the job took out of residency goes back in, before the node
            # leaves the maintenance window: no request may land while a 453 GB
            # model is still loading. A failure here does not undo the
            # measurement — the curve is already stored — but it is reported,
            # because the node is not what it was.
            if unloaded_before and host.backend is not None:
                if ok:
                    job["step"] = "restore"
                try:
                    reload_failed = await _reload(host, unloaded_before, ld.max_seconds)
                except Exception:  # noqa: BLE001 — cleanup must not mask the reason
                    log.warning("calibration_reload_crashed node=%s", name)
                    reload_failed = list(unloaded_before)
                if reload_failed:
                    job["restore_failed"] = list(dict.fromkeys(
                        [*(job.get("restore_failed") or []), *reload_failed]))
                    note = f"could not reload: {', '.join(reload_failed)}"
                    restore_error = f"{restore_error} ({note})" if restore_error else note
                    log.warning("calibration_restore_failed node=%s models=%s",
                                name, ",".join(reload_failed))
            # Back into service — unless the operator had already taken the node
            # out for a reason of their own, in which case that window stays.
            if operator_window is None and ripple.maintenance.clear(name):
                ripple._apply_windows()
                log.info("calibration_maintenance_clear node=%s", name)
            after = {m.id for m in (host.models or {}).values() if m.loaded}
            # What the forecast did not predict: loaded before the job, gone
            # after it, and not one of the models we unloaded ourselves.
            job["evicted_observed"] = sorted(before - after - set(chosen))
        finally:
            # The job is settled only when its cleanup is: a GET must not report
            # `done` while the node is still restoring its residency, and it must
            # not report `failed` while a model is still being loaded back.
            # A failed restore does not fail the job — the curve is measured and
            # stored — but it is reported in `restore_failed` and here.
            if settle:
                _settle_job(job, error, cancelled, restore_error)
    return error, restore_error


# ---------------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------------
def build_router(ripple) -> APIRouter:
    """`ripple` is the `Ripple` instance: it carries fleet, cfg, registry, stats."""
    router = APIRouter()
    # One job per node: `jobs` keeps the last job (the GET reports it after the
    # fact too), `tasks` only the running one.
    jobs: dict[str, dict[str, Any]] = {}
    tasks: dict[str, asyncio.Task] = {}

    def _conflict(message: str) -> JSONResponse:
        return JSONResponse({"error": {"message": message}}, status_code=409)

    def _unknown(name: str) -> JSONResponse:
        return JSONResponse({"error": {"message": f"unknown node {name!r}"}},
                            status_code=404)

    async def _plan_for(host) -> Plan:
        if host.backend is None:
            return Plan(error=f"{host.cfg.name} is not resolved; there is nothing "
                              f"to load on")
        residency = await _residency(host)
        entry = ripple.fleet.entry_host()
        entry_loaded = {m.id for m in (entry.models or {}).values() if m.loaded} \
            if entry is not None else set()
        return _pick_models(host, residency, entry_loaded,
                            ripple.cfg.placement.loading.samples)

    @router.post("/admin/nodes/{name}/calibrate")
    async def calibrate(name: str, request: Request) -> JSONResponse:
        denied = ripple._require_admin(request)
        if denied is not None:
            return denied
        host = ripple.fleet.get(name)
        if host is None:
            return _unknown(name)

        # `what` selects the half: the load calibration (`load`, the default —
        # every button and script written before #210 keeps its behaviour), the
        # decode sweep (`curve`), or both in one job. An unknown value is a
        # client error, not a silent fallback to `load`: a typo must not start a
        # 453 GB load.
        what = (request.query_params.get("what") or "load").strip().lower()
        if what not in _WHAT:
            return JSONResponse(
                {"error": {"message": f"what must be one of "
                                      f"{', '.join(sorted(_WHAT))}; got {what!r}"}},
                status_code=400)
        force = (request.query_params.get("force") or "").strip().lower() in _TRUE
        # `force` only ever overrides the in-flight check (§9). Saying so in the
        # refusal keeps the operator from trying it again for the wrong reason.
        not_overridable = (" (force=1 was given but does not override this)"
                           if force else "")
        running = tasks.get(name)
        if running is not None and not running.done():
            # Keyed on the task, not on the state string: the job sets
            # `state = "done"` before its cleanup runs, so a second POST could
            # otherwise start while the first one is still unloading models.
            return _conflict(f"a calibration is already running on {name}"
                             f"{not_overridable}")
        if not host.in_pool:
            return _conflict(f"{name} is not in the pool (state {host.status}); "
                             f"calibrating a node that carries no traffic measures "
                             f"a machine that may be gone{not_overridable}")
        if not host.healthy:
            # §6.3.1: an unreachable or unhealthy node measures nothing but its
            # own failure. `healthy` is the last probe verdict and stays true for
            # a host whose eviction guard is off.
            return _conflict(f"{name} is not healthy (last error: "
                             f"{host.last_error or 'unknown'}); a calibration on a "
                             f"node that cannot answer is not a measurement"
                             f"{not_overridable}")
        # A *bound* conversation is not a running request (issue #220): the
        # thread holds its slot, its answer was sent, and a load costs it only
        # the prefix cache it rebuilds on its next turn. What a load must not do
        # is cycle models under a request that is being answered right now, so
        # the guard reads the runtime's own in-flight counter — not
        # `registry.slots_on_host`, which says how much *capacity* is reserved.
        # Keyed on `slots_on_host` the endpoint refused a node that was doing
        # nothing at all (measured: both nodes `thread_slots 1`, `inflight 0`,
        # bound thread idle), and `force=1` was the only way through.
        in_flight = host.inflight
        if in_flight > 0 and not force:
            return _conflict(f"{name} has {in_flight} request(s) in flight; pass "
                             f"force=1 to calibrate anyway (that request may lose "
                             f"its prefix cache)")
        # The model lock (issue #21): a load calibration loads models on purpose,
        # and the load would take a locked model's memory away. Checked here,
        # before the plan touches the node and long before the job unloads
        # anything, and not overridable by `force` — that flag is about a prefix
        # cache.
        #
        # A decode sweep is not that job (#213): it loads nothing and unloads
        # nothing, it streams requests at models that are already resident, and
        # its own candidate filter below decides which ones. Refusing the node
        # here made the curve unreachable on exactly the fleet that locks its
        # models to keep them resident — the curve stays empty, the migration
        # banner never goes away, and the only advice left is to unlock a 400 GB
        # model. The lock is about eviction; a sweep does not evict.
        if what != "curve":
            locked = host.locked_loaded()
            if locked:
                return _conflict(engine.lock_refusal(name, locked) + not_overridable)

        plan = await _plan_for(host)
        if plan.error:
            return _conflict(plan.error)

        # The sweep only measures what is already there: it loads nothing and
        # unloads nothing, so a model that is not resident is not a candidate
        # (measuring it would be the load job's business, and loading it here
        # would evict whatever oMLX picks). A locked model *is* a candidate
        # (#213): the lock keeps it resident, and measuring it takes nothing
        # away — those are the models that carry the traffic, so they are the
        # ones whose curve matters.
        #
        # The candidate list comes from residency, not from `plan.models`
        # (#214): the plan is what a *load* calibration would fetch, and it
        # prefers models that are not loaded (that is the point of a load
        # measurement). On a fleet that keeps its models resident, intersecting
        # the two lists therefore left nothing at all — the curve could not be
        # filled and the banner could not go away, on exactly the fleet that
        # runs this proxy for a living.
        curve_models: list[str] = []
        if what in ("curve", "both"):
            residency = await _residency(host)
            allow = host.cfg.models
            # Same chat-capable classifier as the prefill tour: utility engines
            # (`embedding`, `reranker`) and converters (`markitdown`) have no
            # decode rate to sweep, while an empty type is "the node did not
            # say" and stays a candidate.
            curve_models = sorted(
                m.id for m in residency.values()
                if m.loaded and (not allow or m.id in allow)
                and has_prefill(host, m.id))
            if what == "curve" and not curve_models:
                return _conflict(
                    f"no resident model on {name} is one the fleet would serve; "
                    f"a decode sweep measures a model that is already loaded")

        job: dict[str, Any] = {
            "id": str(uuid.uuid4()),
            "state": "running",
            "step": "starting",
            "started_at": _now_iso(),
            "error": None,
            # What this job does: `load`, `curve`, `both`. The load keys keep
            # their meaning; for a sweep they name the models it measured.
            "what": what,
            "models": ([m.id for m in plan.models] if what != "curve"
                       else list(curve_models)),
            # A sweep loads and unloads nothing, so its forecast is empty — the
            # plan's `evicts`/`unloads` describe the load half and would be a
            # lie about this job.
            "evicts": [] if what == "curve" else list(plan.evicts),
            # Resident models the job takes out of the node to measure them; it
            # loads them back, and what will not come back lands in
            # `restore_failed` (issue #4).
            "unloads": [] if what == "curve" else list(plan.unloads),
            "restore_failed": [],
            "evicted_observed": [],
            # Models the node refused to load on its own; the job continues
            # without them and the operator sees why.
            "skipped": [],
            # Progress of the decode sweep, one row per level. `None` for a
            # `load`-only job, so the dashboard can tell the two apart without
            # reading `what`.
            "curve": None,
        }
        if what in ("curve", "both"):
            job["curve"] = _curve_job_block(ripple.cfg.placement.curve.levels)
            job["curve"]["models"] = list(curve_models)
        jobs[name] = job
        ripple.stats.calibrations_started += 1
        if force and in_flight > 0:
            ripple.stats.calibrations_forced += 1
            log.warning("calibration_forced node=%s inflight=%d", name, in_flight)
        if what == "curve":
            task = asyncio.create_task(
                _run_curve_job(ripple, host, name, job, curve_models),
                name=f"ripple-calibrate-curve-{name}")
        elif what == "both":
            task = asyncio.create_task(
                _run_both(ripple, host, name, job, plan),
                name=f"ripple-calibrate-both-{name}")
        else:
            task = asyncio.create_task(
                _run_job(ripple, host, name, job, plan),
                name=f"ripple-calibrate-{name}")
        tasks[name] = task
        task.add_done_callback(lambda _t, n=name: tasks.pop(n, None))
        log.info("calibration_started node=%s job=%s what=%s models=%s unloads=%s "
                 "evicts=%s curve_models=%s", name, job["id"], what,
                 ",".join(job["models"]), ",".join(job["unloads"]),
                 ",".join(job["evicts"]), ",".join(curve_models))
        return JSONResponse({"job": job["id"], "node": name,
                             "node_id": _node_id(host),
                             "models": list(job["models"]),
                             "unloads": list(job["unloads"]),
                             "evicts": list(job["evicts"])}, status_code=202)

    @router.post("/admin/nodes/{name}/calibrate/cancel")
    async def cancel(name: str, request: Request) -> JSONResponse:
        """Stop the running decode sweep; a cancelled run writes nothing.

        The sweep buffers its points in memory and writes once at the end, so
        cancelling it cannot leave a partial file — that is the invariant the
        issue asks for, and it is why this endpoint has no "rollback" of its
        own. A load calibration is not cancellable here: it unloads models and
        has to put them back, and interrupting that would leave the node worse
        than it found it.
        """
        denied = ripple._require_admin(request)
        if denied is not None:
            return denied
        host = ripple.fleet.get(name)
        if host is None:
            return _unknown(name)
        task = tasks.get(name)
        job = jobs.get(name)
        if task is None or task.done():
            return JSONResponse(
                {"error": {"message": f"no calibration is running on {name}"}},
                status_code=409)
        what = (job or {}).get("what")
        if what not in ("curve", "both"):
            return JSONResponse(
                {"error": {"message": f"the running job on {name} is a load "
                                      f"calibration; only a decode sweep can be "
                                      f"cancelled"}},
                status_code=409)
        task.cancel()
        # Wait for the job's own cleanup (maintenance window, job verdict) so
        # the answer describes a settled job instead of a race the caller would
        # have to poll for. `wait` never re-raises the task's CancelledError.
        await asyncio.wait({task}, timeout=CANCEL_SETTLE_SECONDS)
        if job is not None and job.get("state") == "running":
            # The task was cancelled before its first step ran, so its own
            # `finally` never will: a job cancelled in the microsecond after
            # the POST must not sit at `running` forever.
            _settle_job(job, "cancelled", True)
        log.info("calibration_cancel node=%s job=%s", name, (job or {}).get("id"))
        return JSONResponse({"node": name, "job": (job or {}).get("id"),
                             "cancelled": True,
                             "state": (job or {}).get("state")}, status_code=202)

    @router.get("/admin/nodes/{name}/calibration")
    async def calibration(name: str, request: Request) -> JSONResponse:
        denied = ripple._require_admin(request)
        if denied is not None:
            return denied
        host = ripple.fleet.get(name)
        if host is None:
            return _unknown(name)

        store = ripple.fleet.calibration
        node_id = _node_id(host)
        # The entry, not the key: while `device-info` is unreadable the identity
        # is unknown and the key falls back to the cluster id, so the association
        # (`host`) is what still finds a curve that was already carried over
        # (issue #284).
        entry: dict[str, Any] = (engine.entry_for(store, node_id, name)
                                 if store is not None else None) or {}
        source = (engine.source_for(store, node_id, name)
                  if store is not None else "default")

        samples: list[dict[str, Any]] = []
        stored = entry.get("samples") or []
        if stored:
            models = [str(m) for m in (entry.get("models") or [])]
            samples = [{"model": models[i] if i < len(models) else None,
                        "size_gb": round(float(size), 2),
                        "seconds": round(float(seconds), 1)}
                       for i, (size, seconds) in enumerate(stored)]
        elif store is not None:
            # Uncalibrated: show the curve that is actually in force, so the
            # operator sees what `source: default` means instead of an empty table.
            samples = [{"model": None, "size_gb": round(float(size), 2),
                        "seconds": round(float(seconds), 1)}
                       for size, seconds in engine.samples_for(store, None)]

        curve = engine.samples_for(store, node_id) if store is not None else []
        # The persisted decode curve (issue #210): one point per (model, level),
        # straight from the store — the truth the optimizer reads, labelled with
        # where it came from (`calibration` for a sweep, `live` for a host tick).
        curves: dict[str, dict[str, dict[str, Any]]] = {}
        curve_store = ripple.fleet.curves
        if curve_store is not None:
            key = host.curve_key()
            for model in curve_store.models(key):
                curves[model] = {str(int(level)): point.as_dict()
                                 for level, point
                                 in sorted(curve_store.points(key, model).items())}
        plan = await _plan_for(host)
        job = jobs.get(name)
        # The conversations bound to this node (issue #220). They do not block a
        # calibration — nothing is running — but the load cycles models under
        # them, so each one pays its prefix cache. The dashboard's confirmation
        # names them next to `plan.models`/`plan.evicts`, from the same registry
        # the guard reads and only the live ones (an expired thread holds no slot
        # and has no cache left to lose).
        bound = [{"key": t.label, "model": t.model}
                 for t in sorted(ripple.registry.bound_on_host(name),
                                 key=lambda t: t.last_seen, reverse=True)]
        return JSONResponse({
            "node": name,
            "node_id": node_id,
            "source": source,
            "samples": samples,
            "fit": engine.fit(curve),
            "calibrated_at": entry.get("calibrated_at"),
            "calibrated_by": entry.get("calibrated_by"),
            "curve": curves,
            "job": dict(job) if job is not None else None,
            "plan": plan.as_dict(),
            "threads": bound,
        })

    # -- the prefill tour (issue #291) --------------------------------------
    @router.post("/admin/prefill-tour")
    async def prefill_tour_start(request: Request) -> JSONResponse:
        """Start the tour, or answer the pairs it *would* visit (`dry_run=1`).

        Fleet-wide, not per node: the whole point is that the nodes are visited
        in one order with one prompt size, so a per-node route would leave the
        comparability of the ratios to the caller. `nodes` narrows the visit
        (repeatable), `allow_load=1` lifts the residency rule, `deadline` bounds
        the run in seconds. A dry run sends nothing to any node — it answers the
        same selection the run would use.
        """
        denied = ripple._require_admin(request)
        if denied is not None:
            return denied
        params = request.query_params
        nodes = [name for name in params.getlist("nodes") if name]
        if not nodes:
            nodes = [name for name in params.getlist("node") if name]
        unknown = [name for name in nodes if ripple.fleet.get(name) is None]
        if unknown:
            return _unknown(unknown[0])
        allow_load = (params.get("allow_load") or "").strip().lower() in _TRUE
        dry_run = (params.get("dry_run") or "").strip().lower() in _TRUE
        try:
            deadline = float(params.get("deadline") or TOUR_DEADLINE_SECONDS)
        except ValueError:
            return JSONResponse(
                {"error": {"message": f"deadline must be a number of seconds; "
                                      f"got {params.get('deadline')!r}"}},
                status_code=400)
        if deadline < 0:
            return JSONResponse(
                {"error": {"message": "deadline must not be negative"}},
                status_code=400)
        if dry_run:
            return JSONResponse(ripple.prefill_tour_plan(nodes=nodes or None,
                                                         allow_load=allow_load))
        try:
            view = ripple.start_prefill_tour(nodes=nodes or None,
                                             allow_load=allow_load,
                                             deadline=deadline)
        except RuntimeError as exc:
            return _conflict(str(exc))
        return JSONResponse(view, status_code=202)

    @router.get("/admin/prefill-tour")
    async def prefill_tour_state(request: Request) -> JSONResponse:
        """Progress (`n/m`), the visited rates and the summary of the last tour."""
        denied = ripple._require_admin(request)
        if denied is not None:
            return denied
        return JSONResponse(ripple.prefill_tour_view())

    @router.post("/admin/calibration/decline")
    async def calibration_decline(request: Request) -> JSONResponse:
        """Record that this pair's calibration is declined (issue #292).

        A decline is a record, not a silence: the pair keeps its missing price
        and `ripple doctor` keeps naming it, but the dashboard banner stops
        asking. `DELETE` on the same path clears the flag and the offer returns.
        """
        denied = ripple._require_admin(request)
        if denied is not None:
            return denied
        try:
            body = await request.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        host, model = str(body.get("host") or ""), str(body.get("model") or "")
        if not host or not model:
            return JSONResponse(
                {"error": {"message": "host and model are required"}},
                status_code=400)
        try:
            return JSONResponse(ripple.decline_calibration(host, model))
        except KeyError:
            return _unknown(host)

    @router.delete("/admin/calibration/decline")
    async def calibration_allow(request: Request) -> JSONResponse:
        """Clear one decline — the offer returns on the next `/healthz` poll."""
        denied = ripple._require_admin(request)
        if denied is not None:
            return denied
        params = request.query_params
        host, model = (params.get("host") or "").strip(), (params.get("model") or "").strip()
        if not host or not model:
            return JSONResponse(
                {"error": {"message": "host and model are required"}},
                status_code=400)
        try:
            return JSONResponse(ripple.allow_calibration(host, model))
        except KeyError:
            return _unknown(host)

    return router
