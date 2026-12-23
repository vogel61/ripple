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

#: How many 5 s buckets one live level's mean may stand on (issue #330). The
#: ring holds one hour (720 buckets); a store that averaged over *all* samples
#: ever would make yesterday's machine the price of today's move. Older samples
#: fall out as new ones arrive — the store is a bounded rolling window, not a
#: lifetime mean.
SAMPLE_CAP = 720


def _utc_stamp(moment: float | None = None) -> str:
    """`2026-12-05T10:00:00Z` — the shape the file documents.

    `moment` is a wall-clock epoch; the default is the moment of the call.
    """
    when = time.time() if moment is None else float(moment)
    return datetime.fromtimestamp(when, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class CurvePoint:
    """One `rate_h(n)`: the mean rate at one concurrency level.

    `samples` is how many measurements stand behind `rate` — clean 5 s buckets
    for a live point, prompt sizes for a calibration run, bounded by
    `SAMPLE_CAP` for a live level. It is what makes a repeated measurement a
    weighted mean instead of "whatever came last".
    `source` says which of the two produced it, because they answer slightly
    different questions: `live` is the node under real traffic, `calibration` a
    controlled run, and a reader may want to prefer one.

    `measured_at` is when the store last wrote the point; `last_sample_at` is
    the newest sample window behind it (issue #330). The two are different
    facts: a stable level is not rewritten every minute, and a write stamp
    would claim a freshness the measurement does not have.
    """

    rate: float
    samples: int = 1
    measured_at: str = field(default_factory=_utc_stamp)
    last_sample_at: str = field(default_factory=_utc_stamp)
    source: str = SOURCE_LIVE

    def as_dict(self) -> dict[str, Any]:
        return {"rate": self.rate, "samples": self.samples,
                "measured_at": self.measured_at,
                "last_sample_at": self.last_sample_at,
                "source": self.source}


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
               measured_at: str | None = None,
               last_sample_at: str | None = None) -> CurvePoint:
        """Fold one measurement into the store.

        A repeated `live` record is a **weighted mean** over its samples, kept
        in a bounded rolling window of at most `SAMPLE_CAP` buckets: the ring
        files new buckets every minute, and the number that should end up on
        disk is the mean of what was recently measured, not the last minute's
        weather and not a lifetime mean over every sample ever. Once the window
        is full, older samples fall out as new ones arrive.

        A `calibration` record *replaces* the point — a run is one complete
        measurement of the level, not another sample in the stream.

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
            incoming = min(samples, SAMPLE_CAP)
            keep = min(old.samples, SAMPLE_CAP - incoming)
            total = keep + incoming
            rate = (old.rate * keep + rate * incoming) / total if total else rate
            samples = total
        write_stamp = measured_at or _utc_stamp()
        point = CurvePoint(rate=round(rate, 1), samples=samples,
                           measured_at=write_stamp,
                           last_sample_at=(last_sample_at or write_stamp),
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


def seed_report(fleet: Any, cfg: Any) -> dict[str, Any]:
    """What the curve store holds, per enabled host and model — nothing more.

    Issue #218 removed the readiness gate: a decision may not depend on a number
    it can neither derive from what it measured nor obtain by measuring, so a
    missing level is no longer a finding — `placement._curve_rate` interpolates,
    saturates or clamps, and `no_curve` is left for an **empty** curve only.
    What is left worth reporting is the inventory:

        {"levels": {host: {model: [1, 2, 3, 4]}}, "file_error": str | None}

    * `levels` — one entry per **enabled** host, and per model that host holds
      resident and offers (a utility model carries no thread and no decode
      curve, so it is not listed; a model that is not loaded has no live point
      either). The list is the levels the **merged** curve has — ring over
      store — sorted, and may be empty: a fresh install measures as it serves.
    * `file_error` — the store's own sentence when `curve.json` could not be
      read. That is the one thing here an operator has to act on, and it is why
      `ripple doctor` warns on it and on nothing else.

    No `ready`, no `missing`, no `enabled`, no advice: an informational answer
    cannot be mistaken for a gate. Pure read, cheap enough for the 2 s
    `/healthz` poll — one `curve()` per (host, model) pair.
    """
    levels: dict[str, dict[str, list[int]]] = {}
    for host in getattr(fleet, "hosts", []):
        if not getattr(host.cfg, "enabled", True):
            continue
        per_model: dict[str, list[int]] = {}
        for model, info in getattr(host, "models", {}).items():
            if not info.loaded or not host.model_available(model):
                continue
            if is_utility_type(host.model_type(model)):
                continue
            per_model[str(model)] = sorted(int(level) for level in host.curve(model=model))
        levels[host.cfg.name] = per_model
    store = getattr(fleet, "curves", None)
    error = getattr(store, "error", None) if store is not None else None
    return {"levels": levels, "file_error": error}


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
    measured_at = str(entry.get("measured_at") or _utc_stamp())
    return CurvePoint(rate=rate, samples=max(1, samples),
                      measured_at=measured_at,
                      last_sample_at=str(entry.get("last_sample_at") or measured_at),
                      source=source)
