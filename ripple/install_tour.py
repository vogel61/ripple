"""The prefill tour as a step of `ripple init` (issue #292, mode 1).

`ripple init` is a CLI that writes a configuration and never serves a request,
so the install-time tour cannot go through `POST /admin/prefill-tour` — there is
no proxy to post to. It does not have to: `PrefillTour(send=, record=, persist=)`
takes its three dependencies injected, and this module wires them to the
machines `init` already discovered:

* `send` → the same `max_tokens: 1` request the proxy's `_send_pp_probe` sends
  (`proxy.py`), straight to the node, built here against the address discovery
  resolved. One prompt of `TOUR_TOKENS` random words, no thread, no rebind.
* `record` → the ledger file the configuration is about to name
  (`stats.file`, `host_stats.json`): the reading is filed there, so the number
  survives the install even if the overlay write is the only other record.
* `persist` → `FleetOverlay.set_load_keys(host, model=…, pp_tps=…,
  source="calibration")` on `runtime.yaml` — the same call the proxy path makes,
  written to the file and read back to prove it landed.

Three rules the wiring must not break (the issue names them, the tests pin them):

* a failing node never blocks the install and never aborts the tour — it is a
  WARN with its consequence and the loop moves on;
* a model offered by one node is not a pair (the tour's own `select_pairs`
  decides, one log line says why);
* a tour never loads a model it was not asked to: a model the node does not
  report as resident is skipped, which means the residency has to be read
  (`/v1/models/status`) rather than assumed.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Sequence

from .backends import ModelInfo
from .config import (FleetOverlay, HostConfig, load_overlay, save_overlay)
from .prefill_tour import (CALIBRATION_CONSEQUENCE, PrefillTour, TOUR_DEADLINE_SECONDS,
                           TOUR_TOKENS)

log = logging.getLogger("ripple.install_tour")

#: The longest a single visit may take before the node is written off. The proxy
#: allows `PROBE_TIMEOUT_SECONDS` for its own probe; an install is a person
#: waiting at a terminal, so it is the same number and not a second policy.
VISIT_TIMEOUT_SECONDS = 120.0

#: What a `--no-tour` run prints instead — the same consequence, so skipping is
#: never silent.
SKIPPED_LINE = ("prefill tour skipped (--no-tour) — no pair was priced; "
                + CALIBRATION_CONSEQUENCE)


@dataclass
class InstallHost:
    """One configured node, in the shape `select_pairs` reads.

    The tour asks a host four things: its name, whether it is enabled, the
    address it answers on, what it offers (with the type and whether it is
    resident) and — for a utility engine — what the node called it. This carries
    exactly that, built from the `init` discovery and one `/v1/models/status`
    read, so the tour runs against the machines the file is about to name and
    not against a second description of them.
    """

    cfg: HostConfig
    resolved_address: str | None = None
    models: dict[str, ModelInfo] = field(default_factory=dict)
    #: Why the residency could not be read, when it could not (`None` = read).
    residency_error: str | None = None

    def model_type(self, model: str) -> str:
        info = self.models.get(model)
        return info.model_type if info is not None else ""


# ---------------------------------------------------------------------------
# What the nodes say
# ---------------------------------------------------------------------------
def _residency(address: str, api_key: str,
               timeout: float = 5.0) -> tuple[dict[str, ModelInfo], str | None]:
    """`id -> ModelInfo` from the node's own `/v1/models/status`.

    `loaded` is the field the tour's residency rule reads, and this is the only
    endpoint that carries it. Returns `(models, error)`: an unreadable answer is
    an *error*, never "nothing is loaded" — a tour that read a timeout as "cold"
    would skip every pair and report success.
    """
    try:
        import httpx                                    # noqa: WPS433 — lazy
    except ImportError:                                 # pragma: no cover
        return {}, "httpx is not installed"
    headers = {"accept": "application/json"}
    if api_key:
        headers["authorization"] = f"Bearer {api_key}"
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.get(address.rstrip("/") + "/v1/models/status",
                                  headers=headers)
    except Exception as exc:                            # noqa: BLE001 — best effort
        return {}, f"{type(exc).__name__}: {exc}"
    if response.status_code != 200:
        return {}, f"HTTP {response.status_code} on /v1/models/status"
    try:
        body = response.json()
    except ValueError:
        return {}, "the node answered /v1/models/status with no JSON"
    rows = body.get("models") if isinstance(body, dict) else None
    if not isinstance(rows, list):
        return {}, "/v1/models/status carried no `models` list"
    out: dict[str, ModelInfo] = {}
    for row in rows:
        if not isinstance(row, dict) or not row.get("id"):
            continue
        out[str(row["id"])] = ModelInfo(
            id=str(row["id"]), available=True,
            loaded=bool(row.get("loaded")),
            model_type=str(row.get("model_type") or ""),
            engine_type=str(row.get("engine_type") or ""))
    return out, None


def _offered_models(address: str, api_key: str,
                    timeout: float = 5.0) -> list[tuple[str, str]] | None:
    """`(id, model_type)` from the node's `/v1/models`, or `None` (not read).

    The conversation reads this already (`init._offered_models`) — but only when
    the allow-list question took the default. A list the operator typed by hand
    leaves `node.offered` empty, and a tour that read that as "the node offers
    nothing" would silently price nothing on a fleet the operator just described
    in full.
    """
    try:
        import httpx                                    # noqa: WPS433 — lazy
    except ImportError:                                 # pragma: no cover
        return None
    headers = {"accept": "application/json"}
    if api_key:
        headers["authorization"] = f"Bearer {api_key}"
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.get(address.rstrip("/") + "/v1/models",
                                  headers=headers)
        if response.status_code != 200:
            return None
        body = response.json()
    except Exception:                                   # noqa: BLE001 — best effort
        return None
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, list):
        return None
    return [(str(entry["id"]), str(entry.get("model_type") or ""))
            for entry in data
            if isinstance(entry, dict) and entry.get("id")]


def install_hosts(nodes: Sequence[Any], api_key: str, *,
                  timeout: float = 5.0) -> list[InstallHost]:
    """One `InstallHost` per discovered node, with its residency read.

    The offered models come from the `init` step that already asked
    (`node.offered`, `(id, model_type)` from `/v1/models`) and are read here when
    that step did not (a typed allow-list). Residency comes from
    `/v1/models/status`. A node that answers neither is still a node — it is
    visited and skipped by the tour with the reason on the line, because a tour
    that dropped it would silently price a smaller fleet.
    """
    hosts: list[InstallHost] = []
    for node in nodes:
        address = None
        for candidate in getattr(node, "addresses", []) or []:
            address = str(candidate).rstrip("/")
            if address:
                break
        cfg = HostConfig(name=str(getattr(node, "name", "") or "node"),
                         addresses=[address] if address else [])
        cfg.enabled = True
        key = getattr(node, "api_key", "") or api_key
        host = InstallHost(cfg=cfg, resolved_address=address)
        offered = list(getattr(node, "offered", []) or [])
        if not offered and address:
            offered = _offered_models(address, key, timeout=timeout) or []
        if not offered:
            # Without the model list the tour has no type and no residency to
            # read, so it cannot visit this node — say so once, in the caller.
            host.residency_error = "the node's model list was not read"
            hosts.append(host)
            continue
        if address:
            resident, error = _residency(address, key, timeout=timeout)
            host.residency_error = error
        else:
            resident, error = {}, "the node has no address"
            host.residency_error = error
        for model_id, model_type in offered:
            known = resident.get(model_id)
            host.models[model_id] = ModelInfo(
                id=model_id, available=True,
                loaded=bool(known is not None and known.loaded),
                model_type=str(model_type or (known.model_type if known else "")))
        hosts.append(host)
    return hosts


# ---------------------------------------------------------------------------
# The three injections
# ---------------------------------------------------------------------------
def _tour_request(address: str, api_key: str, model: str, text: str):
    """The `max_tokens: 1` request `_send_pp_probe` sends — same shape, no proxy.

    Built here rather than shared because the proxy's version takes a
    `HostRuntime` and its own `httpx.AsyncClient`; the body, the headers and the
    `usage` reading are what must not drift, and a test pins them against the
    proxy's own body.
    """
    body = {
        "model": model,
        "messages": [{"role": "user", "content": text}],
        "max_tokens": 1,
        "temperature": 0.0,
        "stream": False,
    }
    headers = {"content-type": "application/json", "accept": "application/json"}
    if api_key:
        headers["authorization"] = f"Bearer {api_key}"
    return body, headers


async def _send(host: InstallHost, model: str, text: str,
                *, api_key: str, timeout: float) -> tuple[dict[str, Any] | None, str]:
    """One completion straight to the node; `(usage, detail)` like the proxy's."""
    import httpx

    address = host.resolved_address
    if not address:
        return None, "the node has no resolved address"
    body, headers = _tour_request(address, api_key, model, text)
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(f"{address}/v1/chat/completions",
                                         json=body, headers=headers)
    except asyncio.CancelledError:
        raise
    except Exception as exc:                            # noqa: BLE001 — a WARN, not a crash
        return None, f"{type(exc).__name__}: {exc}"
    if response.status_code != 200:
        return None, f"HTTP {response.status_code}"
    try:
        data = response.json()
    except ValueError:
        return None, "the node answered 200 but not JSON"
    usage = data.get("usage") if isinstance(data, dict) else None
    if not isinstance(usage, dict):
        return None, "the node reported no usage block"
    return usage, ""


def _recorder(ledger_path: str | Path | None):
    """`record(host, model, usage, words)` → the observation, filed in the ledger.

    The ledger is `host_stats.json` as the configuration names it: the file
    `cold_pp_tps` reads after the restart, so the reading is not only in the
    overlay. `HostStats.record` counts the request; `usage_observation` is what
    returns the numbers the tour persists, and both come from the same module
    the proxy uses.
    """
    from .host_stats import HostStats
    from .stats import usage_observation

    ledger: Any = None
    if ledger_path:
        try:
            ledger = HostStats(path=str(ledger_path))
            ledger.load()
        except Exception as exc:                        # noqa: BLE001 — never fatal
            log.warning("install_tour ledger unreadable path=%s: %s",
                        ledger_path, exc)
            ledger = None

    def record(host: str, model: str, usage: Any, words: int | None) -> dict[str, Any]:
        observation = usage_observation(usage) or {}
        if ledger is not None:
            try:
                ledger.record(host, usage=usage, client_seconds=0.0, model=model)
                ledger.flush(force=True)
            except Exception as exc:                    # noqa: BLE001 — never fatal
                log.warning("install_tour ledger write failed host=%s: %s",
                            host, exc)
        return observation

    return record


def _persister(overlay: FleetOverlay):
    """`persist(host, model, rate)` → the model-level rate, written and flushed."""
    def persist(host: str, model: str, rate: float) -> None:
        overlay.set_load_keys(host, model=model, pp_tps=float(rate),
                              source="calibration")
        save_overlay(overlay)

    return persist


# ---------------------------------------------------------------------------
# The step
# ---------------------------------------------------------------------------
async def run_tour(nodes: Sequence[Any], api_key: str, *, overlay_path: str | Path,
                   ledger_path: str | Path | None = None,
                   out: Callable[[str], None] = print,
                   tokens: int = TOUR_TOKENS,
                   deadline: float = TOUR_DEADLINE_SECONDS,
                   timeout: float = VISIT_TIMEOUT_SECONDS,
                   hosts: Sequence[Any] | None = None,
                   send: Any = None) -> dict[str, Any]:
    """Visit every pair once, print `n/m` per pair, and never raise.

    Returns the tour's report plus `priced` (the pairs whose rate landed in the
    file). The caller decides what to print at the end; this prints the progress
    lines and the WARNs, because they belong to the tour and not to the install
    flow that happens to call it.
    """
    hosts = list(hosts) if hosts is not None else install_hosts(nodes, api_key)
    overlay = load_overlay(overlay_path)

    async def default_send(host: Any, model: str, text: str):
        return await _send(host, model, text, api_key=api_key, timeout=timeout)

    real_send = send or default_send
    # `n/m` is printed from the tour's own report, per pair, while it runs: the
    # index is stamped before the visit (`PrefillTour._mark`), so the line names
    # the pair being measured and not the one before it.
    state: dict[str, Any] = {}

    async def progress_send(host: Any, model: str, text: str):
        tour_obj = state.get("tour")
        where = tour_obj.report.get("progress") if tour_obj is not None else "?"
        out(f"prefill tour {where} {host.cfg.name}:{model} …")
        usage, detail = await real_send(host, model, text)
        if usage is None:
            out(f"prefill tour {where} {host.cfg.name}:{model} — failed: "
                f"{detail or 'no answer'}")
        else:
            rate = usage.get("prompt_tokens_per_second")
            out(f"prefill tour {where} {host.cfg.name}:{model} — "
                + (f"{float(rate):.1f} tok/s" if rate else "no prefill rate "
                   "reported"))
        return usage, detail

    tour = PrefillTour(
        hosts=hosts,
        send=progress_send,
        record=_recorder(ledger_path),
        persist=_persister(overlay),
        tokens=int(tokens),
    )
    state["tour"] = tour

    # One line per node whose residency could not be read: the tour will skip
    # its pairs as "not resident", and the operator has to know that the skip is
    # the missing answer and not a cold model.
    for host in hosts:
        if getattr(host, "residency_error", None):
            out(f"node {host.cfg.name}: residency not read "
                f"({host.residency_error}) — its pairs are skipped, nothing is "
                f"loaded by this tour")

    out("— prefill tour: one cold 16 000-token prompt per (node, model) —")
    report = await tour.run(deadline=deadline)

    # What was *not* visited, and why — printed, not only logged: "a model on one
    # node is not a pair" and "this one is not resident" are the two answers the
    # operator has to be able to read at the end of an install.
    for entry in report.get("skipped") or []:
        out(f"prefill tour {entry.get('reason')}")
    for line in report.get("notes") or []:
        out(f"prefill tour {line}")
    if not report.get("total"):
        out("prefill tour: no pair to visit (see the lines above) — nothing "
            "was sent")
    for entry in report.get("failed") or []:
        out(f"WARN prefill tour {entry.get('host')}:{entry.get('model')} — "
            f"{entry.get('reason')}; {CALIBRATION_CONSEQUENCE}")
    priced = [{"host": v["host"], "model": v["model"], "rate": v["rate"]}
              for v in report.get("visited") or []]
    out(f"prefill tour: {len(priced)}/{report.get('total') or 0} priced, "
        f"{len(report.get('failed') or [])} failed, "
        f"{len(report.get('skipped') or [])} skipped "
        f"({report.get('elapsed_s')} s)")
    # Read the file back: an exit code says the process ended, not that the rate
    # is on disk where `_pp_tps` will look for it.
    verified = verify_overlay(overlay_path, priced)
    report["priced"] = priced
    report["verified"] = verified
    if priced and len(verified) < len(priced):
        missing = [f"{p['host']}:{p['model']}" for p in priced
                   if (p["host"], p["model"]) not in verified]
        out(f"WARN prefill tour: {', '.join(missing)} was measured but the "
            f"rate is not in {overlay_path} — the next start would not see it")
    return report


def verify_overlay(overlay_path: str | Path,
                   priced: Sequence[dict[str, Any]]) -> set[tuple[str, str]]:
    """Which of `priced` really landed in the overlay file — read back, not assumed.

    `load_overlay` is the reader the proxy starts with, so a pair found here is a
    pair `_pp_tps` will price after the restart. The rate has to be positive and
    marked `calibration`: an entry that lost its mark is the estimator's or the
    operator's, and this tour did not write it.
    """
    reloaded = load_overlay(overlay_path)
    found: set[tuple[str, str]] = set()
    for entry in priced:
        host, model = str(entry.get("host")), str(entry.get("model"))
        rates = (reloaded.load_keys.get(host) or {}).get("models") or {}
        block = rates.get(model) or {}
        rate = block.get("pp_tps")
        source = (block.get("source") or {}).get("pp_tps")
        if rate and float(rate) > 0 and source == "calibration":
            found.add((host, model))
    return found


