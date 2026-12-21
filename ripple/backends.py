"""Backend adapter contract (§6.2, FA-23).

RIPPLE does not talk to oMLX directly but through one adapter per backend
type. Every adapter declares what it can really do; capabilities are probed
**against the running backend** at startup, not against the configuration. If a
capability is missing, the requirement depending on it switches off visibly —
no silent degradation.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any, Iterable

import httpx

from .sizes import OffloadInfo

ALL_CAPABILITIES = ("availability", "residency", "capacity", "lifecycle",
                    "identity", "prefix_cache")

#: How long a *connect* may take before an address counts as unreachable.
#: A refused connect answers at once; a blackholed one costs the whole timeout,
#: and `HostRuntime.resolve()` walks the address list — measured 20.11.2026:
#: 5.00 s per unreachable address, i.e. 15 s per pass over the four alpha
#: addresses (issue #117). A LAN connect is milliseconds, so the cap is the
#: difference between "unreachable" and "slow" and nothing else; the *read*
#: timeout keeps `timeout`, because a node in a cold load answers late.
CONNECT_TIMEOUT_SECONDS = 1.5

#: The read budget of the hardware probe (`/admin/api/device-info` and the
#: slope in `/v1/models/status`). Short on purpose: the answer is a constant of
#: the machine, it rides on the probe tick, and a node in a cold load must not
#: be able to hold that tick for the ordinary read budget over a figure that
#: changes once in a machine's life. A timeout costs one field, not the node.
HARDWARE_TIMEOUT_SECONDS = 2.0


#: The read budget of the scheduler-settings probe (`/admin/api/global-settings`).
#: Short for the same reason as the hardware probe: it rides the probe tick, it
#: is one small GET, and a node in a cold load must not be able to hold the tick
#: over a number that only changes when the operator changes it. A timeout costs
#: the number, never the node.
SCHEDULER_TIMEOUT_SECONDS = 2.0


#: The read budget of the offload-metadata probe (`/admin/api/models`). Short
#: for the same reason as the hardware probe: the list is ~105 KB on the M5
#: (measured 2026-12-21) and rides the probe path, so a node in a cold load
#: must not be able to hold the tick over it. A timeout costs the metadata
#: (the host keeps its last map and marks it `unavailable`), never the node.
OFFLOAD_TIMEOUT_SECONDS = 3.0


@dataclass
class Health:
    healthy: bool
    version: str | None = None
    ceiling_bytes: int | None = None
    used_bytes: int | None = None
    loaded_count: int | None = None
    model_count: int | None = None
    rtt_ms: float | None = None
    error: str | None = None


@dataclass
class ModelInfo:
    id: str
    available: bool = True
    loaded: bool = False
    pinned: bool = False
    estimated_size: int | None = None
    # oMLX's planned resident size from `/v1/models/status` (issue #318). None
    # when the node did not publish it — absent stays None, never 0, because a
    # missing measurement is not an empty model.
    resident_estimated_size: int | None = None
    actual_size: int | None = None
    context_len: int | None = None
    vision: bool = False
    # oMLX's own word for what serves the id (`/v1/models/status`): `llm`, `vlm`,
    # `markitdown`… Kept raw and uninterpreted — the transport parses, the fleet
    # decides what an engine type means (`Host.model_builtin`, issue #118). An
    # empty string is "the node did not say", never "an ordinary model".
    engine_type: str = ""
    # What the node says the id *is*, from `/v1/models` (`llm`, `embedding`,
    # `vlm`…). Kept apart from `engine_type` on purpose: `engine_type` names the
    # engine that serves the id, `model_type` the request class — and a model is
    # routed as a utility model by the latter (issue #193). Empty is "the node
    # did not say", never "an ordinary llm".
    model_type: str = ""
    last_access: float | None = None
    # oMLX's own loading signals (`/v1/models/status`). None = the backend does
    # not report them, which is not the same as "not loading" — a caller must
    # treat None as "unknown", never as false.
    is_loading: bool | None = None
    loading_started_at: float | None = None   # epoch seconds, oMLX's clock
    # The model this row is a *profile* of (`X:agent`, `X:think-1m`). oMLX
    # builds a profile row by copying the source model's status dict, so the
    # row repeats the base engine's `actual_size` although it occupies no
    # memory of its own — the measured sum has to know which rows are real
    # (issue #195). Empty means "a real engine": only the payload's own field
    # is trusted, never the id's shape.
    source_model_id: str = ""
    # oMLX's statement that **this node is the coordinator** of a parallel
    # deployment (issue #194). The deployment record exists only on rank 0 and
    # is never replicated to peers, so a worker reports `false` for the very
    # same model — the flag says "coordinator here", never "no deployment
    # anywhere". Measured 25.11.2026 on oMLX 0.8.3: every row was false.
    distributed: bool = False
    # oMLX's own `cluster` object from `/v1/models/status`: `deployment_id`,
    # `world_size`, `tensor_parallel_size`, `pipeline_stages`, `strategy`,
    # `backend`, `target_context_tokens`, `profile`. Passed through untouched —
    # the keys are the engine's vocabulary, and renaming one here would make
    # this no longer "what the node said". None = the node did not report it.
    cluster: dict | None = None


@dataclass
class Capacity:
    ceiling_bytes: int
    used_bytes: int
    model_count: int | None = None
    loaded_count: int | None = None


@dataclass(frozen=True)
class Hardware:
    """What machine a node is — read once, rarely, and never guessed.

    Two endpoints, two questions: `GET /admin/api/device-info` knows the chip
    (`chip_name` + `chip_variant` = "M5 Ultra"), the GPU cores, the memory and
    an `owner_hash`; `GET /v1/models/status` carries
    `load_seconds_per_gb_estimate`, the rate the node measured for reading
    weights off its own storage.

    Every field is `None` when the node did not say — an older oMLX without the
    admin route, a foreign backend, a timeout. That is a **missing measurement**,
    not a zero: the page prints `—` for it, and `load_rate_gbs` is derived only
    from a positive slope (a `0` there would be an infinite rate, not a fast
    one).

    `owner_hash` is not shown anywhere (it is an identifier, not a value) but it
    travels in `/healthz`: a changed hash on an unchanged name is the one trace
    a hardware swap leaves, and a node that was cloned keeps the name of its
    origin (`MacStudio-von-the operator.local` on both machines).
    """

    chip: str | None = None
    variant: str | None = None
    gpu_cores: int | None = None
    memory_gb: float | None = None
    load_seconds_per_gb: float | None = None
    owner_hash: str | None = None

    @property
    def chip_name(self) -> str | None:
        """`chip_name` and `chip_variant` as one label: "M5 Ultra".

        `None` only when the node reported neither; one of the two alone is
        printed as it came ("M5"), never completed with a guess.
        """
        parts = [p for p in (self.chip, self.variant) if p]
        return " ".join(parts) if parts else None

    @property
    def load_rate_gbs(self) -> float | None:
        """The measured slope as a rate: `1 / seconds_per_gb`, one decimal.

        `None` for a missing or non-positive slope — `0.0 s/GB` would divide by
        zero, and a rate of `inf GB/s` is not a measurement.
        """
        slope = self.load_seconds_per_gb
        if slope is None or slope <= 0:
            return None
        return round(1.0 / slope, 1)

    def as_dict(self) -> dict[str, Any]:
        """The shape `/healthz → hosts[].hardware` carries.

        Always the same keys, `None` where the node did not say: the page is
        coded against the shape, and a key that appears only on a new oMLX
        would be a second shape.
        """
        return {
            "chip": self.chip,
            "variant": self.variant,
            "chip_name": self.chip_name,
            "gpu_cores": self.gpu_cores,
            "memory_gb": self.memory_gb,
            "load_seconds_per_gb": self.load_seconds_per_gb,
            "load_rate_gbs": self.load_rate_gbs,
            # An identifier, never shown on the page — it is here so that a
            # hardware swap on an unchanged name can be seen in the payload.
            "owner_hash": self.owner_hash,
            # The node's cache (issue #286) is a property of the machine too,
            # but it is read from `/admin/api/global-settings` on every tick and
            # stored on the host beside the scheduler limits. `Hardware` itself
            # never carries it; the host fills the key in `hardware_dict()`.
            # Always present, `None` when the node did not say.
            "cache": None,
        }


def empty_hardware_dict() -> dict[str, Any]:
    """`hardware` for a node that never answered — the same keys, all `None`."""
    return Hardware().as_dict()


@dataclass(frozen=True)
class SchedulerLimits:
    """What the node's **own** scheduler admits — read from the node, not declared.

    `GET /admin/api/global-settings` (the same Bearer key as `/v1/models`)
    answers with a `scheduler` block::

        {"scheduler": {"max_concurrent_requests": 8, "embedding_batch_size": 32,
                       "chunked_prefill": true, ...}}

    Two numbers RIPPLE must not invent for itself:

    `max_concurrent_requests` is the node's own admission cap. A hand-written
    `max_inflight` below it throws away half the machine; one above it overbooks
    the node and earns `503`s RIPPLE cannot classify, because it never knew the
    limit it was crossing. The number therefore belongs to the *node*
    (`HostRuntime.max_inflight`), and `config.yaml` stays an override.

    `embedding_batch_size` is how many texts the embedding engine takes in one
    pass. Anything above it is split into several passes internally, which costs
    throughput — so the number is published in `/healthz` where a client (the
    ingest) can respect it.

    Every field is `None` when the node did not say: an older oMLX without the
    route, a foreign backend, a timeout. A **missing measurement, never a zero** —
    `0` concurrent requests would be a node that serves nothing and a `0` batch an
    engine that cannot embed, so the parser drops a non-positive value instead of
    carrying it.
    """

    max_concurrent_requests: int | None = None
    embedding_batch_size: int | None = None

    def as_dict(self) -> dict[str, Any]:
        """The shape `/healthz → hosts[].scheduler` carries — always both keys."""
        return {
            "max_concurrent_requests": self.max_concurrent_requests,
            "embedding_batch_size": self.embedding_batch_size,
        }


def empty_scheduler_dict() -> dict[str, Any]:
    """`scheduler` for a node that never answered — the same keys, all `None`."""
    return SchedulerLimits().as_dict()


@dataclass(frozen=True)
class CacheSettings:
    """What the node's own cache is — a property of the machine (issue #286).

    `GET /admin/api/global-settings` carries a `cache` block beside the
    `scheduler` block RIPPLE already reads::

        {"cache": {"enabled": true, "hot_cache_max_size": "15GB",
                   "ssd_cache_dir": "/Volumes/CACHE/.omlx/cache",
                   "ssd_cache_max_size": "133GB", ...}}

    That is the answer to "why does this node answer the same prompt in 0.11 s
    instead of 1.23 s": the hot cache is the machine's, not the model's. Sizes
    are parsed to GB (`15GB` → `15.0`).

    Every field is `None` when the node did not say — an older oMLX without the
    block, a foreign backend, a timeout. In particular an absent `enabled` is
    `None`, never `False`: "off" and "unknown" are different statements.
    """

    enabled: bool | None = None
    hot_cache_max_size_gb: float | None = None
    ssd_cache_max_size_gb: float | None = None
    ssd_cache_dir: str | None = None

    def as_dict(self) -> dict[str, Any]:
        """The shape `/healthz → hosts[].hardware.cache` carries."""
        return {
            "enabled": self.enabled,
            "hot_cache_max_size_gb": self.hot_cache_max_size_gb,
            "ssd_cache_max_size_gb": self.ssd_cache_max_size_gb,
            "ssd_cache_dir": self.ssd_cache_dir,
        }


class Backend:
    """The contract from §6.2. Every method may return None."""

    name: str = "backend"
    capabilities: frozenset[str] = frozenset()

    def __init__(self, base_url: str, api_key: str = "", *,
                 client: httpx.AsyncClient, timeout: float = 5.0,
                 connect_timeout: float | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.client = client
        self.timeout = timeout
        # One cap for every adapter: the connect is the phase an unreachable
        # address burns, and the resolution pays it once per address in the
        # list (issue #117).
        cap = CONNECT_TIMEOUT_SECONDS if connect_timeout is None else connect_timeout
        self.connect_timeout = min(float(timeout), float(cap))
        #: The machine identity the last capability probe read (issue #284), or
        #: None while none was readable. Kept on the adapter because
        #: `probe_capabilities()` is the one place that asks (it needs the answer
        #: for the `identity` capability anyway), and the host that owns this
        #: adapter reads it back from here instead of paying a second request.
        #: A failed read never clears it: unknown is not "a different machine".
        self.machine_identity_seen: str | None = None

    # -- helpers -----------------------------------------------------------
    def _headers(self) -> dict[str, str]:
        h = {"accept": "application/json"}
        if self.api_key:
            h["authorization"] = f"Bearer {self.api_key}"
        return h

    async def _get(self, path: str, timeout: float | None = None) -> Any:
        limit = timeout or self.timeout
        # Connect capped, read at `limit`: an unreachable address must cost the
        # cap and not the whole probe budget (issue #117).
        r = await self.client.get(self.base_url + path, headers=self._headers(),
                                  timeout=httpx.Timeout(limit, connect=self.connect_timeout))
        r.raise_for_status()
        return r.json()

    def has(self, capability: str) -> bool:
        return capability in self.capabilities

    # -- contract ----------------------------------------------------------
    async def health(self) -> Health:
        raise NotImplementedError

    async def models(self) -> list[ModelInfo]:
        raise NotImplementedError

    async def residency(self) -> dict[str, ModelInfo] | None:
        return None

    async def capacity(self) -> Capacity | None:
        return None

    async def identity(self) -> str | None:
        return None

    async def machine_identity(self) -> str | None:
        """Which *machine* answers here — the `owner_hash`, not the cluster id.

        Two concepts, kept apart on purpose (issue #284): `identity()` answers
        the cluster's `node_id`, which is what a declared `node_id:` is compared
        against and what picks the coordinator; this answers the hardware
        fingerprint, which is what RB-9 and the calibration key hang off. They
        used to be one route, and the cluster feature took both with it when it
        was switched off.

        Default None: a foreign backend has no `/admin/api/device-info`, and a
        machine whose identity is unknown must read as unknown — never as the
        address, which is the one thing RB-9 says is not an identity.
        """
        return None

    async def hardware(self) -> Hardware | None:
        """What machine this is, or None when the backend cannot say.

        Default None: a foreign backend has no `/admin/api/device-info`, and a
        node whose hardware is unknown must read as unknown (a `—` on the card),
        never as an invented chip.
        """
        return None

    async def offload_metadata(self) -> dict[str, OffloadInfo] | None:
        """Per-model SSD-offload facts, or None when the backend cannot say.

        Default None: a foreign backend has no `/admin/api/models`, and a node
        whose offload metadata is unknown must not invent a table (issue #318).
        """
        return None

    async def scheduler_limits(self) -> SchedulerLimits | None:
        """What the node's own scheduler admits, or None when it cannot say.

        Default None: a foreign backend has no `/admin/api/global-settings`, and
        a node whose limit is unknown must read as unknown — the caller then
        falls back to its own default rather than inventing a number about a
        machine it never asked.
        """
        return None

    async def node_settings(self) -> tuple[SchedulerLimits | None, CacheSettings | None]:
        """The scheduler limits and cache block of one `global-settings` read.

        Default `(None, None)`: a foreign backend has no
        `/admin/api/global-settings`. Reading both from the same response is the
        point — the call already exists on the probe tick, and a second GET per
        tick for a block that rides the same body would be pure waste. A backend
        that only knows the older `scheduler_limits()` keeps working: it is asked
        through that method and simply has no cache block.
        """
        return await self.scheduler_limits(), None

    async def load(self, model_id: str, *, timeout: float = 600.0) -> bool:
        return False

    async def unload(self, model_id: str) -> bool:
        return False


class OmlxBackend(Backend):
    """oMLX 0.8.x — all six capabilities, verified against the live instance."""

    name = "omlx"

    async def health(self) -> Health:
        t0 = time.perf_counter()
        try:
            data = await self._get("/health")
        except (httpx.HTTPError, ValueError) as exc:
            return Health(healthy=False, error=f"{type(exc).__name__}: {exc}")
        rtt = (time.perf_counter() - t0) * 1000.0
        pool = (data or {}).get("engine_pool") or {}
        return Health(
            healthy=str((data or {}).get("status", "")).lower() == "healthy",
            ceiling_bytes=_as_int(pool.get("final_ceiling")),
            used_bytes=_as_int(pool.get("current_model_memory")),
            loaded_count=_as_int(pool.get("loaded_count")),
            model_count=_as_int(pool.get("model_count")),
            rtt_ms=round(rtt, 2),
        )

    async def models(self) -> list[ModelInfo]:
        data = await self._get("/v1/models")
        out: list[ModelInfo] = []
        for m in (data or {}).get("data") or []:
            if not isinstance(m, dict) or not m.get("id"):
                continue
            out.append(ModelInfo(
                id=str(m["id"]),
                available=True,
                context_len=_as_int(m.get("max_model_len")),
                vision=str(m.get("model_type", "")).lower() in ("vlm", "vision"),
                engine_type=str(m.get("engine_type") or ""),
                model_type=str(m.get("model_type") or ""),
            ))
        return out

    async def residency(self) -> dict[str, ModelInfo] | None:
        """`/v1/models/status` is the only source carrying `estimated_size`,
        `pinned` and `last_access` together (note: the key is `models`, not
        `data` — a wrong key looks like "nothing loaded")."""
        try:
            data = await self._get("/v1/models/status")
        except (httpx.HTTPError, ValueError):
            return None
        models = (data or {}).get("models")
        if not isinstance(models, list):
            return None
        out: dict[str, ModelInfo] = {}
        for m in models:
            if not isinstance(m, dict) or not m.get("id"):
                continue
            out[str(m["id"])] = ModelInfo(
                id=str(m["id"]),
                available=True,
                loaded=bool(m.get("loaded")),
                pinned=bool(m.get("pinned")),
                estimated_size=_as_int(m.get("estimated_size")),
                resident_estimated_size=_as_int(m.get("resident_estimated_size")),
                actual_size=_as_int(m.get("actual_size")),
                context_len=_as_int(m.get("max_context_window") or m.get("model_context_length")),
                vision=str(m.get("engine_type", "")).lower() in ("vlm", "vision")
                or str(m.get("model_type", "")).lower() in ("vlm", "vision"),
                engine_type=str(m.get("engine_type") or ""),
                # Some oMLX versions carry the field here too. When they do,
                # this is the fresher answer and `Host.model_type()` prefers it;
                # when they do not, the list map kept by the host still answers
                # (issue #193).
                model_type=str(m.get("model_type") or ""),
                last_access=_as_float(m.get("last_access")),
                is_loading=_as_bool_opt(m.get("is_loading")),
                loading_started_at=_as_float(m.get("loading_started_at")),
                # Only a profile row carries this; a real engine does not
                # (issue #195).
                source_model_id=str(m.get("source_model_id") or ""),
                # `/v1/models/status` is the only endpoint that carries the
                # cluster facts, so they are read here and nowhere else
                # (issue #194). A missing flag is not a coordinator, and a
                # `cluster` that is not an object is no cluster at all —
                # both stay at their defaults instead of guessing.
                distributed=bool(m.get("distributed")),
                cluster=(m.get("cluster")
                         if isinstance(m.get("cluster"), dict) else None),
            )
        return out

    async def capacity(self) -> Capacity | None:
        h = await self.health()
        if h.ceiling_bytes is None or h.used_bytes is None:
            return None
        return Capacity(ceiling_bytes=h.ceiling_bytes, used_bytes=h.used_bytes,
                        model_count=h.model_count, loaded_count=h.loaded_count)

    async def identity(self) -> str | None:
        """The **cluster** node id (`/api/cluster/node_id`), or None.

        None is a normal answer and not a fault (issue #284): the cluster
        feature can be switched off, and with it the route answers 404. It stays
        what `_declared_id` is compared against and what picks the coordinator —
        the machine identity is a different question and has its own accessor.
        """
        try:
            data = await self._get("/api/cluster/node_id")
        except (httpx.HTTPError, ValueError):
            return None
        if isinstance(data, dict):
            nid = data.get("node_id")
            return str(nid) if nid else None
        return None

    async def machine_identity(self) -> str | None:
        """The machine: `owner_hash` from `/admin/api/device-info` (issue #284).

        oMLX builds it as `SHA-256(IOPlatformUUID + chip_name + gpu_cores +
        memory_gb)` plus a verify character — a hardware fingerprint with no
        version and no install id in it, so it survives a restart, an update and
        a rename, and it is reachable without the cluster feature. It is the one
        thing that separates the two cloned Mac Studios, whose mDNS name and
        address aliases are identical.

        Read with the hardware probe's short timeout: this rides the capability
        probe, and a node in a cold load must not be able to hold the tick over
        an identifier that changes when someone swaps a logic board.

        None for a 401 (an admin key rotation), a 404 (an older oMLX without the
        route), a timeout or an answer without the field. **None means unknown,
        never "a different machine"** — the caller keeps the last known value,
        because that is what makes a key rotation cost nothing.
        """
        try:
            info = await self._get("/admin/api/device-info",
                                   timeout=HARDWARE_TIMEOUT_SECONDS)
        except (httpx.HTTPError, ValueError):
            return None
        if not isinstance(info, dict):
            return None
        owner = str(info.get("owner_hash") or "").strip()
        return owner or None

    async def version(self) -> str | None:
        """The engine's version, from a route that exists without the cluster.

        `/api/status` carries it and is always registered (it needs the API
        key, which `_headers()` sends). The cluster probe
        `/api/cluster/node_id` is only registered while
        `server.distributed_inference_enabled` is on — with the switch off it
        answers 404 (issue #284) — and it used to be the only source, so the
        fleet card showed `—` on both nodes once the switch was off (issue
        #321). It stays as the fallback for a node without a key for
        `/api/status`.
        """
        for path in ("/api/status", "/api/cluster/node_id"):
            try:
                data = await self._get(path)
            except (httpx.HTTPError, ValueError):
                continue
            if isinstance(data, dict) and data.get("version"):
                return str(data["version"])
        return None

    async def hardware(self) -> Hardware | None:
        """Chip, GPU cores, memory and the measured load rate (issue hw-card).

        Two endpoints, because neither carries the whole answer:
        `/admin/api/device-info` the machine, `/v1/models/status` the slope its
        own measurements produced (`load_seconds_per_gb_estimate`).

        Read with a **short timeout** and two separate try blocks: this runs on
        the probe path, and a node that is busy loading must not be able to hold
        the tick for the ordinary read budget over a figure that changes once in
        a machine's life. A 404 (an older oMLX without the admin route) or a
        timeout leaves the field `None` — the caller keeps whatever it knew and
        the card shows `—`.

        The device answer is the gate: without it there is no hardware, and the
        rate alone would be a number about a machine nobody named.
        """
        try:
            info = await self._get("/admin/api/device-info",
                                   timeout=HARDWARE_TIMEOUT_SECONDS)
        except (httpx.HTTPError, ValueError):
            return None
        if not isinstance(info, dict):
            return None
        chip = str(info.get("chip_name") or "").strip() or None
        variant = str(info.get("chip_variant") or "").strip() or None
        owner = str(info.get("owner_hash") or "").strip() or None
        if not any((chip, variant, info.get("memory_gb"), info.get("gpu_cores"))):
            # An object with nothing in it is not an answer about a machine.
            return None
        try:
            status = await self._get("/v1/models/status",
                                     timeout=HARDWARE_TIMEOUT_SECONDS)
        except (httpx.HTTPError, ValueError):
            status = None
        slope = _as_float((status or {}).get("load_seconds_per_gb_estimate")) \
            if isinstance(status, dict) else None
        return Hardware(chip=chip, variant=variant,
                        gpu_cores=_as_int(info.get("gpu_cores")),
                        memory_gb=_as_float(info.get("memory_gb")),
                        load_seconds_per_gb=slope if slope and slope > 0 else None,
                        owner_hash=owner)

    async def offload_metadata(self) -> dict[str, OffloadInfo] | None:
        """The per-model SSD-offload facts from `GET /admin/api/models` (#318).

        The list is ~105 KB on the M5 (measured 2026-12-21), so the host reads
        it on its slow interval (`OFFLOAD_REFRESH_SECONDS`) and on `_relearn()`,
        never on every 10 s tick. Read with a short timeout for the same reason
        as `hardware()`: it rides the probe path and a node in a cold load must
        not be able to hold the tick over it.

        None means the list was unreadable — a 401 (admin key rotation), a 404
        (older oMLX), a timeout or a malformed body. A map whose rows all have
        `present=False` means the list was read and carried no offload keys
        (an older oMLX); the host tells the two apart with `offload_state`.
        """
        try:
            data = await self._get("/admin/api/models",
                                   timeout=OFFLOAD_TIMEOUT_SECONDS)
        except (httpx.HTTPError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        models = data.get("models")
        if not isinstance(models, list):
            return None
        out: dict[str, OffloadInfo] = {}
        for m in models:
            if not isinstance(m, dict) or not m.get("id"):
                continue
            out[str(m["id"])] = _offload_from_model(m)
        return out

    async def scheduler_limits(self) -> SchedulerLimits | None:
        """The node's own admission cap and embedding batch size.

        One endpoint, `GET /admin/api/global-settings`, one `scheduler` block
        inside it. Read on **every** healthy tick — unlike the hardware, which is
        a constant of the machine and is re-read every ten minutes: this is an
        operator knob, and "set oMLX to 16" has to reach RIPPLE on the next probe
        instead of ten minutes later or after a restart.

        Read with a short timeout and its own try block (it rides the probe tick,
        and a node in a cold load must not be able to hold that tick over it). A
        404 (an older oMLX without the route), a 401, a timeout or a body without
        a `scheduler` object leaves every field `None`: the caller then keeps what
        it knew and falls back to its own default. A non-positive value is dropped
        for the same reason — `max_concurrent_requests: 0` is not "unlimited", it
        is a node that serves nothing, and RIPPLE must never read it as either.
        """
        limits, _ = await self.node_settings()
        return limits

    async def node_settings(self) -> tuple[SchedulerLimits | None, CacheSettings | None]:
        """The `scheduler` and `cache` blocks of one `global-settings` read.

        Both ride the same `GET /admin/api/global-settings` body (issue #286),
        read with the same short timeout and its own try block. The two blocks
        are parsed independently: a body without `scheduler` still yields its
        `cache` and vice versa, and every failure leaves the affected side
        `None` — a missing field, never a false or a zero.
        """
        try:
            data = await self._get("/admin/api/global-settings",
                                   timeout=SCHEDULER_TIMEOUT_SECONDS)
        except (httpx.HTTPError, ValueError):
            return None, None
        if not isinstance(data, dict):
            return None, None
        return _scheduler_from_settings(data), _cache_from_settings(data)

    async def load(self, model_id: str, *, timeout: float = 600.0) -> bool:
        try:
            r = await self.client.post(f"{self.base_url}/v1/models/{model_id}/load",
                                       headers=self._headers(), timeout=timeout)
            return r.status_code < 400
        except httpx.HTTPError:
            return False

    async def unload(self, model_id: str) -> bool:
        try:
            r = await self.client.post(f"{self.base_url}/v1/models/{model_id}/unload",
                                       headers=self._headers(), timeout=120.0)
            return r.status_code < 400
        except httpx.HTTPError:
            return False

    async def lifecycle_available(self) -> bool:
        """Check whether the load route exists without loading a model: OPTIONS
        on an existing route answers 405 (Method Not Allowed), on a missing one
        404."""
        try:
            r = await self.client.request("OPTIONS",
                                          f"{self.base_url}/v1/models/x/load",
                                          headers=self._headers(), timeout=self.timeout)
        except httpx.HTTPError:
            return False
        return r.status_code != 404


class OpenAICompatibleBackend(Backend):
    """Proves the boundary: `availability` only, everything else explicitly not.

    It exists not to be used but to make FA-23 measurable — RIPPLE must run
    without oMLX signals and must then also say so.
    """

    name = "openai_compatible"

    async def health(self) -> Health:
        t0 = time.perf_counter()
        try:
            await self._get("/v1/models")
        except (httpx.HTTPError, ValueError) as exc:
            return Health(healthy=False, error=f"{type(exc).__name__}: {exc}")
        return Health(healthy=True, rtt_ms=round((time.perf_counter() - t0) * 1000.0, 2))

    async def models(self) -> list[ModelInfo]:
        data = await self._get("/v1/models")
        out: list[ModelInfo] = []
        for m in (data or {}).get("data") or []:
            if isinstance(m, dict) and m.get("id"):
                out.append(ModelInfo(id=str(m["id"]), available=True,
                                     context_len=_as_int(m.get("max_model_len"))))
        return out


async def probe_capabilities(backend: Backend, *,
                             health: Health | None = None
                             ) -> tuple[frozenset[str], list[str], list[ModelInfo]]:
    """Probe capabilities against the running backend (FA-23).

    Returns (capabilities, notes, models). `notes` are the visible reasons for
    missing capabilities — they end up in the log and in /healthz.

    `health` is the answer the caller already holds for this tick. The capacity
    probe would otherwise ask `/health` a second time, and the caller of the
    healthy-transition re-read (issue #86) has just probed it — two probes for one
    answer, on a path that exists to avoid exactly that.
    """
    notes: list[str] = []
    caps: set[str] = set()

    models: list[ModelInfo] = []
    try:
        models = await backend.models()
        if models:
            caps.add("availability")
        else:
            notes.append("availability missing: /v1/models returned no models")
    except (httpx.HTTPError, ValueError) as exc:
        notes.append(f"availability missing: /v1/models unreadable ({type(exc).__name__})")

    try:
        residency = await backend.residency()
    except (httpx.HTTPError, ValueError):
        residency = None
    if residency is not None:
        caps.add("residency")
        caps.add("prefix_cache")
    else:
        notes.append("residency missing: no loaded models with size readable "
                     "→ FA-18 (eviction guard) is switched off")

    if health is not None:
        cap = (Capacity(ceiling_bytes=health.ceiling_bytes, used_bytes=health.used_bytes,
                        model_count=health.model_count, loaded_count=health.loaded_count)
               if health.ceiling_bytes is not None and health.used_bytes is not None
               else None)
    else:
        try:
            cap = await backend.capacity()
        except (httpx.HTTPError, ValueError):
            cap = None
    if cap is not None and cap.ceiling_bytes > 0:
        caps.add("capacity")
    else:
        notes.append("capacity missing: final_ceiling/usage unreadable "
                     "→ no eviction forecast")

    # The machine identity (issue #284): RB-9 is about "which machine is this",
    # and the cluster's `node_id` answered that only as long as the cluster
    # feature existed. `owner_hash` is the hardware fingerprint, so it is the
    # right evidence — and the `node_id` stays a fallback for a node without the
    # admin route, because a verified cluster id was never a bad answer either,
    # only a borrowed one.
    #
    # `machine_identity_seen` is what the host already read on this relearn: the
    # hardware probe parses the very same `/admin/api/device-info` answer, so
    # asking again here would be two requests for one figure (issue hw-card's
    # request budget). Only a caller nobody told (a backend probed on its own)
    # asks.
    mid: str | None = backend.machine_identity_seen
    if mid is None:
        try:
            mid = await backend.machine_identity()
        except (httpx.HTTPError, ValueError):
            mid = None
        if mid:
            backend.machine_identity_seen = mid
    try:
        nid = await backend.identity()
    except (httpx.HTTPError, ValueError):
        nid = None
    if mid or nid:
        caps.add("identity")
    else:
        notes.append("identity missing: no owner_hash (device-info) and no node_id "
                     "→ address counts as identity (RB-9)")

    if isinstance(backend, OmlxBackend):
        try:
            if await backend.lifecycle_available():
                caps.add("lifecycle")
            else:
                notes.append("lifecycle missing: no load/unload route")
        except (httpx.HTTPError, ValueError):
            notes.append("lifecycle missing: load/unload route not probeable")

    return frozenset(caps), notes, models


def merge_capabilities(backends: Iterable[Backend]) -> frozenset[str]:
    """Fleet capabilities: a requirement is only armed when **every** active
    host can satisfy it — otherwise the protection would be incomplete."""
    caps: set[str] | None = None
    for b in backends:
        caps = set(b.capabilities) if caps is None else caps & set(b.capabilities)
    return frozenset(caps or ())


def _as_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_positive_int(value: Any) -> int | None:
    """An `int` above zero, or None — for a number that is a *capacity*.

    `0` and negatives are not measurements of a capacity: a node with
    `max_concurrent_requests: 0` would be one that serves nothing, and reading it
    as "unlimited" (or as the caller's own default) would hide the fact that the
    node said something RIPPLE cannot use.
    """
    number = _as_int(value)
    return number if number is not None and number > 0 else None


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


_SIZE_UNITS_GB = {"B": 1e-9, "KB": 1e-6, "MB": 1e-3, "GB": 1.0, "TB": 1e3,
                  "KIB": 1024 * 1e-9, "MIB": 1024 ** 2 * 1e-9,
                  "GIB": 1024 ** 3 * 1e-9, "TIB": 1024 ** 4 * 1e-9}
_SIZE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([A-Za-z]*)\s*$")


def _as_gb(value: Any) -> float | None:
    """A size as GB: `"15GB"` → `15.0`, `"512MB"` → `0.512`.

    A bare number is taken as GB (oMLX names the unit in its strings today).
    Anything unreadable, negative or a bool is `None` — unknown, not zero.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return round(number, 3) if number >= 0 else None
    if not isinstance(value, str):
        return None
    match = _SIZE_RE.match(value)
    if not match:
        return None
    number = float(match.group(1))
    unit = match.group(2).upper() or "GB"
    factor = _SIZE_UNITS_GB.get(unit)
    if factor is None:
        return None
    return round(number * factor, 3)


def _scheduler_from_settings(data: dict) -> SchedulerLimits | None:
    block = data.get("scheduler")
    if not isinstance(block, dict):
        return None
    limits = SchedulerLimits(
        max_concurrent_requests=_as_positive_int(block.get("max_concurrent_requests")),
        embedding_batch_size=_as_positive_int(block.get("embedding_batch_size")),
    )
    if limits.max_concurrent_requests is None and limits.embedding_batch_size is None:
        # An object that names neither number is not an answer.
        return None
    return limits


def _cache_from_settings(data: dict) -> CacheSettings | None:
    """The `cache` block of `global-settings`, or None when the node has none."""
    block = data.get("cache")
    if not isinstance(block, dict):
        return None
    enabled = _as_bool_opt(block.get("enabled"))
    hot = _as_gb(block.get("hot_cache_max_size"))
    ssd = _as_gb(block.get("ssd_cache_max_size"))
    raw_dir = block.get("ssd_cache_dir")
    ssd_dir = raw_dir.strip() if isinstance(raw_dir, str) and raw_dir.strip() else None
    if enabled is None and hot is None and ssd is None and ssd_dir is None:
        # An object that names nothing is not an answer.
        return None
    return CacheSettings(enabled=enabled, hot_cache_max_size_gb=hot,
                         ssd_cache_max_size_gb=ssd, ssd_cache_dir=ssd_dir)


def _as_bool_opt(value: Any) -> bool | None:
    """Tri-state: True / False / None (= the field was not reported at all).

    oMLX reports `is_loading` as a real boolean, but a version without the field
    must not be read as "not loading": that would make RIPPLE believe a running
    load had ended and re-enable probes in the middle of it.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("true", "1", "yes", "on"):
        return True
    if text in ("false", "0", "no", "off"):
        return False
    return None


#: Every offload key `/admin/api/models` publishes on a model row (issue #318).
#: The list is only a presence test: an older oMLX carries none of them, and
#: the host reports that as `offload_state = "absent"`, not `"unavailable"`.
_OFFLOAD_ROW_KEYS = (
    "deepseek_v41_engram_ssd_offload_supported",
    "deepseek_v41_engram_ssd_offload_forced",
    "deepseek_v41_engram_resident_bytes",
    "deepseek_v41_engram_mmap_bytes",
    "qwen4_ple_ssd_offload_supported",
    "qwen4_ple_ssd_offload_forced",
    "qwen4_ple_resident_bytes",
    "qwen4_ple_mmap_bytes",
    "hy4_engram_ssd_offload_supported",
    "moe_expert_offload_supported",
    "moe_offload_allows_mtp",
)

_OFFLOAD_SETTING_KEYS = (
    "deepseek_v41_engram_ssd_offload",
    "qwen4_ple_ssd_offload",
    "hy4_engram_ssd_offload",
    "moe_expert_offload_enabled",
    "moe_expert_offload_resident_fraction",
    "mtp_enabled",
)


def _offload_from_model(model: dict) -> OffloadInfo:
    """One `/admin/api/models` row as an `OffloadInfo` (issue #318).

    The table is chosen by the `*_supported` flag, never by
    `config_model_type`: oMLX publishes all the flags on every model with
    false/0 for unrelated families, and a name-based guess would attach the
    wrong table to a renamed model. A row without any offload key is
    `present=False` (an older oMLX).
    """
    raw_settings = model.get("settings")
    settings = raw_settings if isinstance(raw_settings, dict) else {}
    present = (any(key in model for key in _OFFLOAD_ROW_KEYS)
               or any(key in settings for key in _OFFLOAD_SETTING_KEYS))
    family: str | None = None
    forced = False
    requested = False
    resident: int | None = None
    mmap: int | None = None
    if bool(model.get("deepseek_v41_engram_ssd_offload_supported")):
        family = "deepseek_v41_engram"
        forced = bool(model.get("deepseek_v41_engram_ssd_offload_forced"))
        requested = bool(settings.get("deepseek_v41_engram_ssd_offload"))
        resident = _as_int(model.get("deepseek_v41_engram_resident_bytes"))
        mmap = _as_int(model.get("deepseek_v41_engram_mmap_bytes"))
    elif bool(model.get("qwen4_ple_ssd_offload_supported")):
        family = "qwen4_ple"
        forced = bool(model.get("qwen4_ple_ssd_offload_forced"))
        requested = bool(settings.get("qwen4_ple_ssd_offload"))
        resident = _as_int(model.get("qwen4_ple_resident_bytes"))
        mmap = _as_int(model.get("qwen4_ple_mmap_bytes"))
    return OffloadInfo(
        present=present,
        table_family=family,
        table_forced=forced,
        table_requested=requested,
        table_resident_bytes=resident,
        table_mmap_bytes=mmap,
        hy4_engram_supported=bool(model.get("hy4_engram_ssd_offload_supported")),
        hy4_engram_requested=bool(settings.get("hy4_engram_ssd_offload")),
        moe_expert_offload_supported=bool(model.get("moe_expert_offload_supported")),
        moe_expert_offload_enabled=bool(settings.get("moe_expert_offload_enabled")),
        moe_offload_allows_mtp=bool(model.get("moe_offload_allows_mtp")),
        moe_expert_offload_resident_fraction=_as_float(
            settings.get("moe_expert_offload_resident_fraction")),
        mtp_enabled=_as_bool_opt(settings.get("mtp_enabled")),
    )
