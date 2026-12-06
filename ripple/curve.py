"""The measured concurrency curve, kept across a restart (issue #210).

`HostRuntime.curve()` answers `rate_h(n)` from the `SeriesRing` — an hour of 5 s
buckets in memory. That is the right store for a chart and the wrong one for a
decision: the ring starts empty in every process, and a level only becomes a
point after `CURVE_MIN_BUCKETS` clean buckets. In practice the optimizer found
no `n = 1` point for hours after a deploy, `placement.decide_migration` answered
`no_curve src n=5`, and nothing ever moved.

This module is the part that outlives the process: a small JSON document, one
entry per (node, model, concurrency level). It is deliberately *not* the ring —
the ring keeps 720 buckets of history for a chart, this keeps one number per
level for a price. Nothing here decides anything: `HostRuntime.curve()` merges
these points under the live ones and the placement code reads the merge
unchanged.

The file is machine state like the ledger and the maintenance windows: written
by RIPPLE, read at start-up, never in the repository, mode 0600. A corrupt file
is **not** fatal and is **not** overwritten on load — an operator can still see
what was there while the ring measures anew.
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .utility import is_utility_type

log = logging.getLogger("ripple.curve")

VERSION = 1
DEFAULT_FILE = "~/.ripple/curve.json"

#: How often the file may be written at all. One store serves the whole fleet,
#: every host flushes on its own tick, and a document this small does not need a
#: write per host — a point that misses this window stays in memory and goes out
#: with the next one (`dirty` survives the skip).
SAVE_MIN_INTERVAL = 5.0

SOURCE_LIVE = "live"
SOURCE_CALIBRATION = "calibration"


def _utc_stamp() -> str:
    """`2026-12-05T10:00:00Z` — the shape the file documents."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class CurvePoint:
    """One `rate_h(n)`: the mean rate at one concurrency level.

    `samples` is how many measurements stand behind `rate` — clean 5 s buckets
    for a live point, prompt sizes for a calibration run. It is what makes a
    repeated measurement a weighted mean instead of "whatever came last".
    `source` says which of the two produced it, because they answer slightly
    different questions: `live` is the node under real traffic, `calibration` a
    controlled run, and a reader may want to prefer one.
    """

    rate: float
    samples: int = 1
    measured_at: str = field(default_factory=_utc_stamp)
    source: str = SOURCE_LIVE

    def as_dict(self) -> dict[str, Any]:
        return {"rate": self.rate, "samples": self.samples,
                "measured_at": self.measured_at, "source": self.source}


class CurveStore:
    """The curve on disk: `nodes[node_id][model][level] = CurvePoint`.

    Keys are the host's `node_id` when it is known and its configured name
    otherwise (`HostRuntime.curve_key()` decides, not this module): an id
    survives a rename, a name is all a host that never answered identity has.
    Levels are integers in memory and strings in the file, because JSON object
    keys are strings and an operator reading the file should not have to wonder
    whether `"2"` and `2` mean the same thing.

    One instance per fleet — the file is one document, and two writers would
    each drop the other's nodes on the next save.
    """

    def __init__(self, path: str | Path | None = None) -> None:
        self.path: Path | None = Path(path).expanduser() if path else None
        self.nodes: dict[str, dict[str, dict[int, CurvePoint]]] = {}
        #: Why the file could not be read, as a sentence for the operator. The
        #: store is empty then — the ring still answers, just not across a
        #: restart — and the file on disk is left exactly as it was found.
        self.error: str | None = None
        #: Something was recorded since the last successful write.
        self.dirty = False
        #: A calibration run finished: its point must land even if a host wrote
        #: a second ago, so the next save ignores the write throttle once.
        self._urgent = False
        self._last_save: float | None = None

    # -- reading -----------------------------------------------------------
    @classmethod
    def load(cls, path: str | Path = DEFAULT_FILE) -> "CurveStore":
        """Read the file. Missing is an empty store; corrupt is an empty store
        plus `error`, never an exception and never a rewrite.

        A proxy that refuses to start because its price list is damaged is worse
        than a proxy that measures again: the curve is an optimisation, and the
        honest fallback is the ring's own hour.
        """
        p = Path(path).expanduser()
        store = cls(path=p)
        if not p.is_file():
            return store
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            store.error = (f"{p} is unreadable ({type(exc).__name__}: {exc}) — "
                           "the curve starts empty and the file is left untouched")
            log.warning("curve_unreadable path=%s error=%s", p, exc)
            return store
        nodes = raw.get("nodes") if isinstance(raw, dict) else None
        if not isinstance(nodes, dict):
            store.error = (f"{p} is not a curve file (no 'nodes' mapping) — "
                           "the curve starts empty and the file is left untouched")
            log.warning("curve_invalid path=%s", p)
            return store
        for node_id, models in nodes.items():
            if not isinstance(models, dict):
                continue
            for model, levels in models.items():
                if not isinstance(levels, dict):
                    continue
                for level, entry in levels.items():
                    point = _point_from(entry)
                    if point is None:
                        continue
                    try:
                        number = int(level)
                    except (TypeError, ValueError):
                        continue
                    store.nodes.setdefault(str(node_id), {}).setdefault(
                        str(model), {})[number] = point
        return store

    def points(self, node_id: str, model: str) -> dict[float, CurvePoint]:
        """Every persisted level of one (node, model), keyed by float level.

        A copy: the caller merges it into the live curve and must not be able to
        change the store by editing the result.
        """
        slot = self.nodes.get(str(node_id), {}).get(str(model), {})
        return {float(level): point for level, point in slot.items()}

    def models(self, node_id: str) -> list[str]:
        """The models this node has a persisted curve for, sorted.

        Needed for the `model=None` view, which is the node's answer across
        every model it ran — the same question `curve()` answers without a model.
        """
        return sorted(self.nodes.get(str(node_id), {}))

    def merge(self, node_id: str, model: str,
              live: dict[float, float]) -> dict[float, float]:
        """`live` per level, the persisted points filling the levels it lacks.

        The live value wins because it is the same machine *now*: a restarted
        node whose ring has already measured a level is telling a fresher truth
        than a file written before the restart. The file exists for the levels
        the ring cannot answer yet, not to overrule the ones it can.
        """
        merged = {float(level): float(rate) for level, rate in live.items()}
        for level, point in self.points(node_id, model).items():
            merged.setdefault(level, point.rate)
        return dict(sorted(merged.items()))

    # -- writing -----------------------------------------------------------
    def record(self, node_id: str, model: str, level: int, rate: float,
               samples: int, source: str = SOURCE_LIVE,
               measured_at: str | None = None) -> CurvePoint:
        """Fold one measurement into the store.

        A repeated `live` record is a **weighted mean** over its samples: the
        ring files the same level every minute, and the number that should end
        up on disk is the mean of what was measured, not the last minute's
        weather. A `calibration` record *replaces* the point — a run is one
        complete measurement of the level, not another sample in the stream.

        A live point replaces a calibration point at the same level instead of
        averaging with it: the two measured different things, and a mean of them
        would describe neither.
        """
        rate = float(rate)
        samples = max(1, int(samples))
        slot = self.nodes.setdefault(str(node_id), {}).setdefault(str(model), {})
        level = int(level)
        old = slot.get(level)
        if (source == SOURCE_LIVE and old is not None
                and old.source == SOURCE_LIVE and old.samples > 0):
            total = old.samples + samples
            rate = (old.rate * old.samples + rate * samples) / total
            samples = total
        point = CurvePoint(rate=round(rate, 1), samples=samples,
                           measured_at=measured_at or _utc_stamp(),
                           source=str(source))
        slot[level] = point
        self.dirty = True
        if source == SOURCE_CALIBRATION:
            # A run is finished work: it is expensive, it is the operator's
            # answer, and a 5 s window is not a reason to leave it in memory.
            self._urgent = True
        return point

    def save(self, *, now: float | None = None, force: bool = False) -> bool:
        """Write the file atomically, at most once per `SAVE_MIN_INTERVAL`.

        Returns whether anything was written. A skip is not a loss: the points
        stay in memory and `dirty` stays set, so the next save carries them —
        which is why the caller does not have to keep its own retry state.

        `force` is for the paths that must be durable *now* (a calibration run
        finishing, a test): the throttle is there to keep a busy fleet from
        rewriting the file on every host tick, not to delay an answer someone
        asked for.

        `now` is a monotonic clock, not the wall clock: an NTP step must not
        silence the throttle for an hour.
        """
        if self.path is None or not self.dirty:
            return False
        moment = time.monotonic() if now is None else float(now)
        if (not force and not self._urgent and self._last_save is not None
                and moment - self._last_save < SAVE_MIN_INTERVAL):
            return False
        target = self.path
        payload = {"version": VERSION, "nodes": {
            node_id: {
                model: {str(level): point.as_dict()
                        for level, point in sorted(levels.items())}
                for model, levels in sorted(models.items())
            }
            for node_id, models in sorted(self.nodes.items())
        }}
        text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
        tmp = target.with_name(target.name + ".tmp")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp, 0o600)
            # Atomic: a reader sees the old document or the new one, never half
            # of a JSON object.
            os.replace(tmp, target)
        except OSError as exc:
            log.warning("curve: cannot write %s (%s)", target, exc)
            try:
                os.unlink(tmp)
            except OSError:
                pass
            return False
        self._last_save = moment
        self.dirty = False
        self._urgent = False
        return True


def curve_readiness(fleet: Any, cfg: Any, registry: Any) -> dict[str, Any]:
    """Is the fleet's curve complete enough that a move can be *priced*?

    The question `/healthz` (wave 3) shows as a banner and `ripple doctor`
    reports as a check. Both read this one answer, so the page and the terminal
    can never disagree about whether the optimizer is dead.

    **The contract** (fixed here, not in the callers):

    * **Candidate hosts for a model** are the hosts with `cfg.enabled`,
      `host.in_pool`, `host.identity_ok`, `host.model_available(model)` and the
      model resident (`host.models[model].loaded`). A model with fewer than two
      candidates needs no curve — there is nothing to move to.
    * **Required levels** are the floor `{1 … cfg.placement.curve.levels}` on
      every candidate host, plus what the pairs that can occur demand *right
      now*: for each candidate source host with `n = registry.slots(name,
      model) >= 1` that host needs `{n}` and `{n − 1}` when `n > 1`; for each
      other candidate host with `m` streams it needs `{m + 1}` and `{m}` when
      `m > 0`. That is exactly `placement._delta_total`'s requirement — a move
      is priced at `rate_h(n)`, `rate_h(n − 1)`, `rate_h(m)` and
      `rate_h(m + 1)`, so a fleet that satisfies this contract cannot answer
      `no_curve` for a pair that can actually occur.
    * `missing[host][model]` is the sorted list of required levels the **merged**
      curve (`host.curve(model=model)`, ring over store) does not have. Only
      non-empty entries appear.
    * `ready` is `"none"` when no candidate host has any level at all for any
      multi-host model, `"ready"` when nothing is missing, and `"partial"`
      otherwise.
    * `enabled` is `placement.rebind.enabled` **and** at least one model with two
      or more candidate hosts. When it is false, `ready` is `"none"` and the
      reason says so — the page suppresses the banner on `enabled: false`
      because a fleet that cannot move has nothing to calibrate.

    `reason` is one English sentence naming the first host and model that miss
    something, the highest missing level, and the fix; it stays under 140
    characters so a banner and a doctor line can print it whole.

    Pure read: nothing is written, nothing is logged, and the answer is cheap
    enough for the 2 s `/healthz` poll — one `curve()` per (host, model) pair
    that is a candidate, and only while rebinding is on.
    """
    levels = max(1, int(cfg.placement.curve.levels))
    floor = set(range(1, levels + 1))
    rebind_on = bool(cfg.placement.rebind.enabled)

    # Candidates per model: a host only counts when a request could be sent
    # there *and* the weights are already resident (a cold load never pays).
    candidates: dict[str, list[Any]] = {}
    for host in fleet.hosts:
        if not (host.cfg.enabled and host.in_pool and host.identity_ok):
            continue
        for model, info in host.models.items():
            if not info.loaded or not host.model_available(model):
                continue
            if is_utility_type(host.model_type(model)):
                # An embedding or a reranker carries no thread and has no decode
                # curve to price a move with — a request never asks for its
                # `rate_h(n)`. Demanding one would keep `ready` at `partial`
                # for ever, which is the silent dead end this issue is about
                # (issue #210).
                continue
            candidates.setdefault(str(model), []).append(host)
    multi = {model: hosts for model, hosts in candidates.items() if len(hosts) >= 2}

    if not rebind_on:
        return {"ready": "none", "enabled": False, "missing": {},
                "reason": ("placement.rebind.enabled is false — rebinding is off, "
                           "so no curve is needed")}
    if not multi:
        return {"ready": "none", "enabled": False, "missing": {},
                "reason": ("rebinding is on, but no model is resident on two "
                           "hosts — there is nothing to move")}

    # The floor on every candidate, then the levels the current pairs demand.
    required: dict[tuple[str, str], set[int]] = {}
    for model, hosts in multi.items():
        for host in hosts:
            required.setdefault((host.cfg.name, model), set(floor))
        for src in hosts:
            n = int(registry.slots(src.cfg.name, model))
            if n < 1:
                continue
            need_src = required.setdefault((src.cfg.name, model), set(floor))
            need_src.add(n)
            if n > 1:
                need_src.add(n - 1)
            for dst in hosts:
                if dst is src:
                    continue
                m = int(registry.slots(dst.cfg.name, model))
                need_dst = required.setdefault((dst.cfg.name, model), set(floor))
                need_dst.add(m + 1)
                if m > 0:
                    need_dst.add(m)

    by_name = {host.cfg.name: host
               for hosts in multi.values() for host in hosts}
    curves: dict[tuple[str, str], set[int]] = {}
    missing: dict[str, dict[str, list[int]]] = {}
    for (name, model), need in required.items():
        have = curves.get((name, model))
        if have is None:
            have = {int(level) for level in by_name[name].curve(model=model)}
            curves[(name, model)] = have
        gap = sorted(need - have)
        if gap:
            missing.setdefault(name, {})[model] = gap

    if not missing:
        return {"ready": "ready", "enabled": True, "missing": {},
                "reason": (f"every candidate host has the levels a move needs "
                           f"for {sorted(multi)[0]} — a move can be priced")}

    # Name the first host in fleet order (stable across two polls), and its
    # first model by name, so the sentence does not jump between reads.
    order = [host.cfg.name for host in fleet.hosts]
    first_host = next((name for name in order if name in missing), None)
    if first_host is None:                      # pragma: no cover - defensive
        first_host = sorted(missing)[0]
    first_model = sorted(missing[first_host])[0]
    gap = missing[first_host][first_model]
    if len(gap) > 1 and gap == list(range(gap[0], gap[-1] + 1)):
        spec = f"{gap[0]}-{gap[-1]}"
    else:
        spec = ", ".join(str(level) for level in gap)
    if gap[-1] <= levels:
        reason = (f"{first_host} is missing levels {spec} of {levels} for "
                  f"{first_model}; run `ripple calibrate --curve`")
    else:
        # A stream runs above the configured floor; "of 4" would understate
        # what the pair needs, so the sentence names the level instead.
        reason = (f"{first_host} is missing levels {spec} for {first_model}; "
                  f"run `ripple calibrate --curve`")
    if len(reason) + len(" or raise placement.curve.levels") <= 140:
        reason += " or raise placement.curve.levels"

    return {"ready": "none" if not any(curves.values()) else "partial",
            "enabled": True, "missing": missing, "reason": reason}


def _point_from(entry: Any) -> CurvePoint | None:
    """One stored entry as a `CurvePoint`, or None when it is not usable.

    A hand-edited file is the likely source of a broken entry, and one bad row
    must not cost the node its other levels — the rest of the curve is still a
    measurement.
    """
    if not isinstance(entry, dict):
        return None
    raw_rate = entry.get("rate")
    if raw_rate is None:
        return None
    try:
        rate = float(raw_rate)
    except (TypeError, ValueError):
        return None
    if rate <= 0:
        return None
    try:
        samples = int(entry.get("samples", 1))
    except (TypeError, ValueError):
        samples = 1
    source = str(entry.get("source") or SOURCE_LIVE)
    if source not in (SOURCE_LIVE, SOURCE_CALIBRATION):
        source = SOURCE_LIVE
    return CurvePoint(rate=rate, samples=max(1, samples),
                      measured_at=str(entry.get("measured_at") or _utc_stamp()),
                      source=source)
