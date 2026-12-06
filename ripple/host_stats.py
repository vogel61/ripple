"""Per-host ledger: what each node did since RIPPLE started (issue #33).

Three questions, and where the answer comes from — none of them is guessed:

* **How long was a node idle, loading, prefilling, decoding?** Not derivable
  from RIPPLE's own bookkeeping: two requests overlap, a node is idle between
  them, and a load RIPPLE did not cause is invisible from here. So the node is
  asked — `GET /admin/api/activity` once per probe tick — and every tick maps to
  exactly **one** of five exclusive states. `loading` is a state of its own on
  purpose: a 453 GB cold load takes about two minutes and is neither idle nor
  decode. The five states add up to the sampled window (`sampled_seconds`).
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

A second dimension was added in issue #208: the same work counters, per client
key. Only the name of the key is kept — never its value — and only the work
half: the five states are states of a *node*, and a node's idle time has no
author to charge it to.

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
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any, cast

log = logging.getLogger("ripple")

# The five exclusive states a tick can be in. Order is display order: `mixed`
# sits between the two states it combines, so the bar reads as one movement —
# idle, loading, prefill, prefill+decode, decode — instead of ending in a
# leftover sliver at the right edge.
STATES = ("idle", "loading", "prefill", "mixed", "decode")

# The work counters. `requests` counts answers the node gave RIPPLE (a failed
# connect is an `errors` entry and no request: the node never saw it).
WORK = ("requests", "errors", "prompt_tokens", "completion_tokens",
        "prefill_seconds", "generation_seconds", "client_seconds",
        "requests_without_usage")

# The work fields that are whole counts, as opposed to the three second sums.
# Named once because `add_work`, `as_dict`, `from_dict` and both row classes
# have to agree about it, and four copies of the same tuple drift.
COUNTED_WORK = ("requests", "errors", "prompt_tokens", "completion_tokens",
                "requests_without_usage")

# The three fields of the node's own count that are comparable with the ledger.
CROSS_FIELDS = ("requests", "prefill_seconds", "generation_seconds")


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


@dataclass
class WorkCounters:
    """What a row answered and what it cost — the half every row shares.

    The same measurement, taken at the same place, is asked for per node
    (issue #33) and per client key (issue #208). One class and one `add_work()`
    for both: two copies would let the node table and the token table disagree
    about what a request *is*, and the operator reads them side by side.

    `requests` counts answers the node gave RIPPLE (a failed connect is an
    `errors` entry and no request: the node never saw it).
    """

    requests: int = 0
    errors: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    prefill_seconds: float = 0.0
    generation_seconds: float = 0.0
    client_seconds: float = 0.0
    requests_without_usage: int = 0

    def zero(self) -> None:
        for f in fields(self):
            setattr(self, f.name, 0 if f.type in (int, "int") else 0.0)

    def add_work(self, *, usage: dict[str, Any] | None, client_seconds: float,
                 ok: bool = True) -> None:
        """One answered request. The split is summed only when the node gave it."""
        self.requests += 1
        if not ok:
            self.errors += 1
        waited = _number(client_seconds)
        if waited is not None:
            self.client_seconds += waited
        usage = usage if isinstance(usage, dict) else None
        prompt = _count(usage.get("prompt_tokens")) if usage else None
        completion = _count(usage.get("completion_tokens")) if usage else None
        if prompt is not None:
            self.prompt_tokens += prompt
        if completion is not None:
            self.completion_tokens += completion
        prefill = _number(usage.get("prompt_eval_duration")) if usage else None
        generation = _number(usage.get("generation_duration")) if usage else None
        if prefill is None or generation is None:
            # The tokens may be known, the split is not: an OpenAI-compatible
            # backend answers plain usage, a client abort answers nothing. Count
            # it and leave the split alone — the point of the number is that the
            # ledger does not shrink silently.
            self.requests_without_usage += 1
            return
        self.prefill_seconds += prefill
        self.generation_seconds += generation

    def as_dict(self, name: str | None = None) -> dict[str, Any]:
        """The work fields; `name` only when the caller has one to give."""
        row: dict[str, Any] = {}
        if name is not None:
            row["name"] = name
        for key in WORK:
            value = getattr(self, key)
            row[key] = value if key in COUNTED_WORK else round(value, 3)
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
        return out


@dataclass
class HostCounters(WorkCounters):
    """One row of the node table: the shared work counters plus five states."""

    idle: float = 0.0
    loading: float = 0.0
    prefill: float = 0.0
    decode: float = 0.0
    mixed: float = 0.0
    # The window this row's five states add up to. Equal to the ledger's own
    # `sampled_seconds` as long as the node answered every tick; a tick the node
    # did not answer is in no state, so the row's window can be smaller.
    sampled_seconds: float = 0.0

    def add_state(self, state: str, seconds: float) -> None:
        if state not in STATES or seconds <= 0:
            return
        setattr(self, state, getattr(self, state) + seconds)
        self.sampled_seconds += seconds

    def as_dict(self, name: str | None = None) -> dict[str, Any]:
        row = super().as_dict(name)
        for key in STATES:
            row[key] = round(getattr(self, key), 3)
        row["sampled_seconds"] = round(self.sampled_seconds, 3)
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


class HostStats:
    """The ledger: one row per host, one row per client key, plus a `total`.

    The two tables answer the two halves of the operator's question (issue
    #208). Per host: what the node did with its time, states included. Per key:
    what that caller's traffic cost, states deliberately left out. Both are
    persisted, both are zeroed by `reset()`.
    """

    def __init__(self, names: list[str] | tuple[str, ...] = (), *,
                 path: str | Path | None = None, persist: bool = True,
                 flush_seconds: float = 30.0) -> None:
        self.path: Path | None = Path(path).expanduser() if path else None
        self.persist = bool(persist and self.path is not None)
        self.flush_seconds = max(0.0, float(flush_seconds))
        self.started_at: float = time.time()
        self.reset_at: float | None = None
        self.sampled_seconds: float = 0.0
        self.hosts: dict[str, HostCounters] = {name: HostCounters() for name in names}
        # The per-token table (issue #208), keyed by the key's *name* — the
        # value never enters this process's ledger, and `None` is a row of its
        # own for requests that came without one (loopback).
        self.keys: dict[str | None, KeyCounters] = {}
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
        self._last_flush: float = 0.0
        self.dirty = False
        self.cross: dict[str, Any] = {
            "range": "today",
            "hosts": [],
            "total": {key: 0 for key in CROSS_FIELDS},
            "at": None,
            "error": None,
        }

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

    def record(self, name: str, *, usage: dict[str, Any] | None,
               client_seconds: float, ok: bool = True,
               key_name: str | None = None) -> None:
        """One request the node answered (streamed or not).

        Counted twice on purpose (issue #208): once on the node that did the
        work, once on the key that asked for it. The caller resolves the key
        once per request, so one answered request is exactly one row in each
        table and the two can be compared.
        """
        self.host(name).add_work(usage=usage, client_seconds=client_seconds, ok=ok)
        self.key(key_name).add_work(usage=usage, client_seconds=client_seconds, ok=ok)
        self.dirty = True

    def error(self, name: str) -> None:
        """A request that never reached the node: an error, and no request."""
        self.host(name).errors += 1
        self.dirty = True

    # -- state sampling ----------------------------------------------------
    def sample(self, states: dict[str, str], *, now: float | None = None) -> None:
        """One probe tick: `states` is host → state, for the hosts that answered.

        The interval since the previous tick is charged to the state that was
        observed *at* that previous tick (a left Riemann sum: what was seen then
        is what held in between). A host that is missing from `states` this time
        keeps the state it was last seen in for that interval — the alternative,
        dropping the time, would break the one claim the block makes, that the
        five states add up to the window. A host that has never answered is in no
        state and contributes nothing.

        The very first tick after a start or a reset has nothing to charge, so it
        only records the observation.
        """
        now = time.time() if now is None else float(now)
        previous = self._last_tick
        self._last_tick = now
        if previous is not None:
            delta = max(0.0, now - previous)
            if delta > 0:
                self.sampled_seconds += delta
                for name, state in self._observed.items():
                    self.host(name).add_state(state, delta)
                self.dirty = True
        for name, state in states.items():
            if state in STATES:
                self._observed[name] = state

    def forget_tick(self) -> None:
        """Drop the sampling clock (after a reset: nothing before it counts)."""
        self._observed = {}
        self._last_tick = None

    # -- cross-check -------------------------------------------------------
    def set_cross(self, rows: list[dict[str, Any]], *,
                  range_name: str = "today", at: float | None = None,
                  error: str | None = None) -> None:
        """Store the nodes' own count beside the ledger — never inside it."""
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
        self.cross = {"range": range_name, "hosts": clean, "total": total,
                      "at": round(time.time() if at is None else at, 3),
                      "error": error}

    # -- reset -------------------------------------------------------------
    def reset(self, *, now: float | None = None) -> float:
        """Zero every counter, set `reset_at`, and persist at once.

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
        self.sampled_seconds = 0.0
        self.reset_at = at
        self.forget_tick()
        self.dirty = True
        self.flush(force=True, now=at)
        return at

    # -- persistence -------------------------------------------------------
    def load(self) -> None:
        """Read the file. Missing or unparseable means zeros, never a crash."""
        if self.path is None or not self.persist:
            return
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
                self.hosts[name] = HostCounters.from_dict(row)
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
        payload = {
            "version": 1,
            "started_at": round(self.started_at, 3),
            "reset_at": round(self.reset_at, 3) if self.reset_at else None,
            "sampled_seconds": round(self.sampled_seconds, 3),
            "hosts": [row.as_dict(name) for name, row in
                      ((n, self.hosts[n]) for n in self._order)],
            # The per-token table (issue #208) beside the nodes, never inside a
            # row: it is a second dimension of the same work counters, and a
            # file the next start reads has to give both back unchanged.
            "keys": [row.as_dict(name) for name, row in self._keys_by_name()],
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
    def snapshot(self, *, now: float | None = None) -> dict[str, Any]:
        """The read shape of `/stats → host_stats` and `/healthz → load`.

        `window_seconds` is the wall clock since the last reset, `sampled_seconds`
        the time the states were actually sampled over — they differ when a node
        did not answer a tick, and the page shows both instead of pretending the
        five states cover a window they do not.

        `keys` is the same work counters per client key (issue #208), sorted by
        `requests` descending — the operator reads it as a ranking, and the row
        without a key takes its place in that order like any other. `keys_total`
        is the column sum, no name, so the page can print a total row without
        adding floats itself.
        """
        at = time.time() if now is None else float(now)
        since = self.reset_at or self.started_at
        shown = self._fleet or self._order
        rows = [self.hosts[name].as_dict(name) for name in shown if name in self.hosts]
        total = HostCounters()
        for name in shown:
            row = self.hosts.get(name)
            if row is None:
                continue
            for key in WORK + STATES + ("sampled_seconds",):
                setattr(total, key, getattr(total, key) + getattr(row, key))
        keys = sorted(self.keys.items(), key=lambda kv: -kv[1].requests)
        # The column sum. A `WorkCounters`, not a `KeyCounters`: the total row
        # has no name to carry, and `KeyCounters.as_dict` would write one.
        keys_total = WorkCounters()
        for _, row in keys:
            for key in WORK:
                setattr(keys_total, key, getattr(keys_total, key) + getattr(row, key))
        return {
            "started_at": round(self.started_at, 3),
            "reset_at": round(self.reset_at, 3) if self.reset_at else None,
            "since": round(since, 3),
            "window_seconds": round(max(0.0, at - since), 3),
            "sampled_seconds": round(self.sampled_seconds, 3),
            "hosts": rows,
            "total": total.as_dict(),
            "keys": [row.as_dict(name) for name, row in keys],
            "keys_total": keys_total.as_dict(),
            "cross": dict(self.cross),
        }
