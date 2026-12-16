"""The two load keys, derived from the ledger's own counters.

A node has two rates — prefill (`pp_tps`) and decode (`tg_tps`) — and RIPPLE
already measures both, all day, without asking anybody: every answered request
lands in `host_stats` with its `prompt_tokens`, `completion_tokens`,
`prefill_seconds` and `generation_seconds` (`ripple/host_stats.py`). This module
turns that ledger into the two keys and hands them to `set_load_keys`, so the
placement follows the machines instead of a number someone typed once:

    pp_tps(node, model) = quantile(prompt_tokens / prefill_seconds per minute)
    tg_tps(node, model) = quantile(completion_tokens / generation_seconds per minute)

**Per (node, model).** A prefill rate is a property of the engine and the batch
size, not of the machine alone — measured 13.12.2026: 3.92 : 1 between the two
nodes at batch 16 and 3.12 : 1 at batch 64 on the same pair. A model switch
therefore has its own numbers, and the ledger keeps the work per pair
(`HostCounters.models_m`) so an old model cannot bleed into a new one's rate for
24 h.

**A quantile, not a sum.** `prefill_seconds` contains the node's queue: while
the node is busy, a request waits before it is prefilled, and that waiting is
charged to the prefill. A sum over the window therefore prices the *busy* node
down — exactly the node that is doing more work — and the error feeds back: the
slower-looking node gets less traffic, looks slower still. The least-stalled
minutes are the ones that show what the machine can do, so the rate is a high
quantile (p90) of the per-minute rates. Measured over a day of real traffic the
two readings differ (sum 2.25 : 1, p90 2.14 : 1 between the two nodes): not the
same number, and the quantile is the one that survives a busy node.

**Only a cold prompt measures the machine.** oMLX reports `prompt_tokens` in
full but `prompt_eval_duration` only for the part it actually evaluated, so a
minute with prefix-cache hits divides a whole prompt by a fraction of its
prefill and yields a rate no machine can deliver — measured 14.12.2026, one
real ledger minute read 338 000 tok/s against the 3 900 the node does. A minute
therefore only counts when its `cached_tokens` is ~0, by the rule RIPPLE
already prices a cold prefill with (`host_stats.is_cold_prompt`, the same one
`proxy.cold_pp_tps` uses, #98). The load key was persisted as
`pp_tps=265804.83` on M5 before this rule existed.

**A ledger row must state `cached_tokens`; a live observation need not**
(issue #289). The two readings of an absent field are opposite, and they belong
to two different callers. `proxy.cold_pp_tps` looks at a live observation: a
server that reports no cache also evaluates the whole prompt, so its rate *is*
the cold rate, and `is_cold_prompt` answers "cold" for the missing field. A
**ledger** minute without the field was written before the counter existed —
`models_m` only carries `cached_tokens` when an observation stated it — so it
says nothing about whether the prompt was cold. Read as cold, it re-admits
exactly the minutes the rule removes: on the live ledger right after #285, M5
had 117 of 117 minutes "cold" at a p90 of 260 489 tok/s. `minute_rates` skips
such a row instead; `is_cold_prompt` keeps its answer, because the live path
still needs it. A **pure-prefill** minute (an embedding or a rerank: prompt
tokens, no completion tokens) is the exception (issue #298): its endpoint
reports no cache counters at all, so the absent field cannot mean "older than
the counter" — it is read as cold, exactly as the live path reads it.

**The consequence: `no_sample` is the normal answer.** Most traffic on this
fleet shares a long system prompt, so cold minutes are rare and a pair can go
hours without one. That is the honest outcome and not a gap to be filled: the
pair keeps the value the operator gave it, or no value at all, and placement
falls back to `hosts[].pp_tps` or the weight. The estimator never invents a
number to close the gap — a warm minute is not a small sample of capacity, it
is overhead: the same 4 540-token prompt measured 3 677 tok/s cold and 18 tok/s
warm. A ledger written before the counter therefore yields no `pp` estimate at
all until enough new cold minutes exist; a foreign chat backend that never
reports the field gets no ledger-derived `pp` either, and keeps the operator
value or the rebind path.

**A minimum sample, or nothing.** A minute with twelve tokens says nothing about
capacity — it is one short request and the fixed cost around it. Minutes below
`MIN_TOKENS_PP` / `MIN_TOKENS_TG` are dropped, and a pair with fewer than
`placement.estimator.min_minutes` usable minutes gets **no** value at all. That
is the second half of the anti-feedback rule: a node with little work has few
usable minutes, keeps no rate, and therefore keeps the share its weight says
(`Config._split_share`) — it is never declared slow for being idle. A node that
was measured once and then goes quiet keeps its last value; deleting it would
hand the node back to the weights for a reason nobody asked for.

**The operator wins.** A rate the operator set — an admin POST without `auto`, a
hand edit of `~/.ripple/runtime.yaml`, a line in `config.yaml` — is
`source: operator` and is never touched here. Only a rate marked `estimated` is
replaced, and the mark is written with the value so a restart does not turn the
estimator's own number into the operator's and freeze it
(`FleetOverlay.set_load_keys`).

**The file is written rarely.** Every run sets the values in memory
(`persist: false`); the overlay is rewritten only when an hour has passed or a
rate moved by more than `placement.estimator.write_share`. An atomic write is
cheap but not free, and a file rewritten every five minutes with the third
decimal of a tok/s is churn nobody reads.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Sequence

from .host_stats import is_cold_prompt

log = logging.getLogger("ripple")

# A minute with fewer tokens than this is not a measurement of capacity. The
# numbers are the point where the request stops being dominated by the fixed
# cost around it: at ~10 000 tok/s a 256-token prefill is 25 ms of work inside a
# 60 s minute, and below that the reported `prefill_seconds` is mostly the
# timer's own resolution and the node's scheduling. For decode, 32 tokens at
# ~40 tok/s is 0.8 s — under a second of generation says as little about a
# node's decode rate as 12 tokens do about its prefill.

#: Eine Minute, in Sekunden — der Nenner der Durchsatz-Schranke (`minute_rates`).
MINUTE_SECONDS = 60.0

MIN_TOKENS_PP = 256
MIN_TOKENS_TG = 32


# How far a rate may move before it is worth re-applying it at all. The
# estimator runs every few minutes on a 24 h window; the last decimal of a
# tok/s moves with every request and re-setting the same number would only
# rewrite the config and log a line. 0.1 % is below what any share can feel.
UNCHANGED_SHARE = 0.001

#: Wie weit ein einzelner Lauf eine Rate verschieben darf — Faktor, nicht Prozent.
#:
#: Ein kranker Knoten liefert plausible Zahlen. beta am 14.12.2026 um 01:00:
#: 279,9 tok/s aus fünf sauberen Minuten (zwei Anfragen je Minute, keine Fehler),
#: während derselbe Knoten eine Stunde vorher 2.861 tok/s schaffte und kurz
#: darauf gar nicht mehr antwortete. Aus 11.651 gegen 279,9 wären 97,6 % : 2,4 %
#: geworden — der Knoten bekäme fast keine Anfragen mehr, also auch keine neuen
#: Stichproben, und käme aus dieser Ecke nicht heraus. Genau die Rückkopplung,
#: die der Schätzer vermeiden soll.
#:
#: Deshalb höchstens Verdopplung oder Halbierung je Lauf. Ein echter Wechsel
#: (anderes Modell, andere Hardware) ist nach zwei bis drei Läufen angekommen —
#: bei 300 s Takt sind das Minuten, und das war die Anforderung. Ein Aussetzer
#: ist nach demselben Lauf wieder vergessen.
STEP_LIMIT = 2.0


def percentile(values: Sequence[float], q: float) -> float:
    """The `q`-quantile of `values`, linearly interpolated (numpy's default).

    Written out rather than pulled in: `numpy` is not a dependency of RIPPLE,
    and the whole estimator needs this one function. `values` must not be empty
    — the caller checks the sample size before asking.
    """
    ordered = sorted(float(v) for v in values)
    if not ordered:
        raise ValueError("percentile of an empty sequence")
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * min(max(q, 0.0), 1.0)
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    weight = position - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def minute_rates(rows: Iterable[dict[str, float]], *, tokens: str,
                 seconds: str, min_tokens: float,
                 minute_seconds: float = MINUTE_SECONDS,
                 cold_only: bool = False) -> list[float]:
    """One rate per usable minute, never a division by zero.

    The obvious rate is `tokens / seconds`. For a **prefill-only** minute (an
    embedding or a rerank: prompt tokens, no completion tokens) that number is
    not the node's capacity but `capacity / queue`, because the backend reports
    no timings for those endpoints and the proxy takes the wall clock — which
    contains oMLX' own queue. Measured 13.12.2026 with four clients: 3.830
    tok/s from the wall clock against 11.475 from the clock of the minute, and
    11.324 measured alone. So for such a minute the throughput `tokens /
    minute_seconds` is taken when it is larger.

    That is sound in both regimes and needs no classification: throughput can
    never exceed capacity (so it cannot invent a fast node), and a saturated
    node delivers its capacity (so it is exact there). The per-request rate is
    exact for a minute with one request in flight. The larger of the two is
    therefore always a lower bound on capacity and the better of two bounds.

    The phase counters are *not* used for this: oMLX reports embedding work as
    `decode`, so `prefill` stays at 0.0 for an embedding minute and any rule
    built on the phase shares would never fire.

    `cold_only` (issue #285) restricts the rows to minutes whose prompt was
    **cold** — the prefill rate of the ledger's own `prompt_tokens`, by
    `host_stats.is_cold_prompt`, the rule `proxy.cold_pp_tps` already uses. A
    minute with prefix-cache hits divides a whole prompt by the seconds of its
    uncached remainder and reads 338 000 tok/s on a node that does 3 900; it is
    overhead, not a small sample of capacity.

    A row must **state** `cached_tokens` to be a sample here (issue #289). The
    ledger is not a live observation: a minute written before the counter
    existed has no field, and reading that absence as "cold" counted every old
    minute as a sample of the machine — measured on the live ledger right after
    #285, M5 showed 117 of 117 minutes cold and a p90 of 260 489 tok/s, the
    cache artifact the filter was built to remove. So the absent field means
    "older than the counter", and the row is skipped. `is_cold_prompt` keeps
    answering "cold" for an absent field, because that is right for the other
    caller: `proxy.cold_pp_tps` observes a server that reports no cache at all,
    and its rate *is* the cold rate.

    A **pure-prefill** minute — `tokens == "prompt_tokens"` and no
    `completion_tokens` — is exempt (issue #298): an embedding or rerank
    endpoint never reports cache counters, so the field cannot exist on its
    minute row. Its absence there means "this endpoint reports no cache", which
    is cold, not "older than the counter". A chat minute without the field
    keeps the #289 rule and is still skipped.

    The decode rate is not affected: a cache hit is a fact about the prefill
    only, so `rate_from_rows` asks for this on the `pp` currency alone.

    A minute with no measured seconds (a response without usage) or with fewer
    than `min_tokens` is not a sample and is left out.
    """
    rates: list[float] = []
    for row in rows:
        token_count = row.get(tokens, 0.0)
        seconds_spent = row.get(seconds, 0.0)
        if token_count < min_tokens or seconds_spent <= 0.0:
            continue
        if cold_only:
            # Issue #289: a ledger minute that does not state `cached_tokens`
            # was written before the counter existed, not by a server without a
            # cache — it is not a sample. `is_cold_prompt`'s "absent = cold" is
            # right for `proxy.cold_pp_tps` and wrong here.
            if "cached_tokens" not in row:
                # Issue #298: a pure-prefill minute (an embedding or a rerank)
                # comes from an endpoint that reports no cache counters at all,
                # so the field cannot exist there — absent means "no cache",
                # the live reading. A chat minute without it predates #285.
                pure_prefill = (tokens == "prompt_tokens"
                                and not row.get("completion_tokens"))
                if not pure_prefill:
                    continue
            if not is_cold_prompt(row.get("prompt_tokens", 0.0),
                                  row.get("cached_tokens")):
                continue
        rate = float(token_count) / float(seconds_spent)
        if seconds == "prefill_seconds" and not row.get("completion_tokens"):
            rate = max(rate, float(token_count) / float(minute_seconds))
        rates.append(rate)
    return rates


def rate_from_rows(rows: Iterable[dict[str, float]], *, tokens: str,
                   seconds: str, min_tokens: float, quantile: float,
                   min_minutes: int, cold_only: bool = False
                   ) -> tuple[float | None, int]:
    """`(rate, minutes)` for one currency over a window of minute rows.

    `rate` is `None` — never 0, never a guess — when fewer than `min_minutes`
    minutes measured anything. The second element is the number of minutes the
    answer rests on, which `/healthz` carries: it says whether a number is one
    good minute or a day of traffic.

    `cold_only` is passed through to `minute_rates`: a prefill rate is only
    priced from minutes without a cache hit, and `minutes` then counts the cold
    ones — the honest sample size behind the number.
    """
    rates = minute_rates(rows, tokens=tokens, seconds=seconds,
                         min_tokens=min_tokens, cold_only=cold_only)
    if len(rates) < max(1, int(min_minutes)):
        return None, len(rates)
    value = percentile(rates, quantile)
    if not value > 0.0:                     # a rate of 0 is not a rate
        return None, len(rates)
    return value, len(rates)


@dataclass
class Estimate:
    """What one (node, model) pair came out as, with the sample behind it."""

    host: str
    model: str
    pp_tps: float | None = None
    tg_tps: float | None = None
    pp_minutes: int = 0
    tg_minutes: int = 0

    def field(self, currency: str) -> float | None:
        return self.pp_tps if currency == "pp" else self.tg_tps

    def minutes(self, currency: str) -> int:
        return self.pp_minutes if currency == "pp" else self.tg_minutes


class LoadKeyEstimator:
    """Reads the ledger and writes the two keys — on a timer, never on a click.

    `apply` is injected: the caller passes `Ripple.set_load_keys`, a test passes
    a stub. The estimator owns the arithmetic, the thresholds and the file
    policy; the caller owns the write and its side effects.

    The configuration is read from `cfg.placement.estimator` on every run, not
    copied at construction: the interval and the thresholds may be changed at
    the page, and a value read once would need a restart to take effect.
    """

    def __init__(self, host_stats: Any, cfg: Any, *,
                 clock: Callable[[], float] = time.time) -> None:
        self.host_stats = host_stats
        self.cfg = cfg
        self.clock = clock
        self.last_run_at: float | None = None
        self.last_write_at: float | None = None
        #: The report of the last run, served by `/healthz → threads.load_keys`.
        self.last: dict[str, Any] = {}
        #: The rates as they were last written to the overlay, and when — the
        #: file policy's memory. In memory only: after a restart the first run
        #: writes once, which is the right amount of writing for a new process.
        self._persisted: dict[tuple[str, str, str], float] = {}
        self._last_persist: float = 0.0

    # -- schedule ----------------------------------------------------------
    def due(self, now: float | None = None) -> bool:
        """Is it time for another run? `interval_seconds`, and `enabled`."""
        opt = self.cfg.placement.estimator
        if not opt.enabled:
            return False
        moment = self.clock() if now is None else float(now)
        if self.last_run_at is None:
            return True
        return moment - self.last_run_at >= max(1.0, float(opt.interval_seconds))

    # -- one run -----------------------------------------------------------
    def run(self, *, apply: Callable[..., Any], now: float | None = None
            ) -> dict[str, Any]:
        """Recompute every (node, model) rate and write the ones that changed.

        Returns the report (`self.last`), so the caller can log or serve it
        without keeping a second copy. A pair without enough sample, a rate the
        operator owns and a rate that did not move are counted, not written:
        the three numbers say whether the estimator is working or merely
        running.
        """
        opt = self.cfg.placement.estimator
        at = self.clock() if now is None else float(now)
        self.last_run_at = at
        report: dict[str, Any] = {
            "at": round(at, 3),
            "enabled": bool(opt.enabled),
            "interval_seconds": opt.interval_seconds,
            "window_seconds": opt.window_seconds,
            "quantile": opt.quantile,
            "min_minutes": opt.min_minutes,
            "written": 0,
            "persisted": 0,
            "skipped": {"operator": 0, "no_sample": 0, "unchanged": 0},
            "limited": 0,
            "entries": {},
        }
        self.last = report
        if not opt.enabled:
            return report
        since = at - float(opt.window_seconds)
        for host in self.cfg.enabled_hosts():
            row = self.host_stats.hosts.get(host.name)
            if row is None:
                continue
            for model in sorted(getattr(row, "models_m", {}) or {}):
                estimate = self.estimate(host.name, model, row, since=since, now=at)
                if estimate is None:
                    continue
                self._apply_one(estimate, apply=apply, at=at, opt=opt, report=report)
        if report["written"]:
            log.info("load_keys_estimated written=%d persisted=%d skipped=%s",
                     report["written"], report["persisted"],
                     ", ".join(f"{k}={v}" for k, v in report["skipped"].items()))
        return report

    def estimate(self, host: str, model: str, row: Any, *, since: float,
                 now: float) -> Estimate | None:
        """One pair's two rates, or `None` when the pair has no minutes at all.

        A pair with minutes but too few of them comes back with `None` rates and
        its minute count: `/healthz` then says "3 of 5 minutes" instead of
        nothing, which is the difference between "not measured yet" and "the
        estimator is not running".

        The prefill rate is read `cold_only` (#285): a minute with a cache hit
        is not a measurement of the machine, and neither is a minute that does
        not state `cached_tokens` at all (#289 — it predates the counter). On
        this fleet that leaves few minutes, so `no_sample` is a normal outcome
        and the pair keeps the operator's value or none — the count in the
        report says how thin the sample is. The decode rate is read from every
        minute: a cache hit says nothing about how fast the node generates.
        """
        opt = self.cfg.placement.estimator
        minutes = row.model_minutes(model, start=since, end=now)
        if not minutes:
            return None

        pp, pp_minutes = rate_from_rows(
            minutes, tokens="prompt_tokens", seconds="prefill_seconds",
            min_tokens=MIN_TOKENS_PP, quantile=opt.quantile,
            min_minutes=opt.min_minutes, cold_only=True)
        tg, tg_minutes = rate_from_rows(
            minutes, tokens="completion_tokens", seconds="generation_seconds",
            min_tokens=MIN_TOKENS_TG, quantile=opt.quantile,
            min_minutes=opt.min_minutes)
        return Estimate(host=host, model=model, pp_tps=pp, tg_tps=tg,
                        pp_minutes=pp_minutes, tg_minutes=tg_minutes)

    # -- one pair ----------------------------------------------------------
    def _apply_one(self, estimate: Estimate, *, apply: Callable[..., Any],
                   at: float, opt: Any, report: dict[str, Any]) -> None:
        """Filter one estimate through the three rules, then write what is left.

        Per currency, not per pair: the operator may own the prefill rate of a
        model and leave the decode rate to the estimator, and that mix has to
        survive.
        """
        host = self.cfg.host(estimate.host)
        if host is None:
            return
        entry: dict[str, Any] = {}
        values: dict[str, float] = {}
        for currency in ("pp", "tg"):
            rate = estimate.field(currency)
            minutes = estimate.minutes(currency)
            source = self.cfg.load_key_source(host, currency, estimate.model)
            if rate is None:
                report["skipped"]["no_sample"] += 1
                if minutes:
                    # Minutes existed but not enough of them: the number is
                    # worth carrying so the page can say "3 of 5 minutes".
                    entry[currency] = {"rate": None, "minutes": minutes,
                                       "source": source}
                continue
            if source is not None and source != "estimated":
                # `operator` (a hand-typed number) and `calibration` (the
                # prefill tour's 16 000-token cold measurement, issue #291) are
                # not the estimator's to replace: only the next tour overwrites
                # a calibration. Counted under its own mark so the report says
                # which of the two refused.
                report["skipped"][source] = report["skipped"].get(source, 0) + 1
                entry[currency] = {"rate": round(rate, 3), "minutes": minutes,
                                   "source": source}
                continue
            current = (host.model_rates.get(estimate.model) or {}).get(
                self.cfg.LOAD_KEY_FIELD[currency])
            if (current and source == "estimated"
                    and abs(rate - float(current)) <= float(current) * UNCHANGED_SHARE):
                report["skipped"]["unchanged"] += 1
                entry[currency] = {"rate": round(float(current), 3),
                                   "minutes": minutes, "source": "estimated"}
                continue
            applied = rate
            if current and float(current) > 0.0:
                floor, ceiling = (float(current) / STEP_LIMIT,
                                  float(current) * STEP_LIMIT)
                if not floor <= rate <= ceiling:
                    applied = min(max(rate, floor), ceiling)
                    report["limited"] += 1
            values[self.cfg.LOAD_KEY_FIELD[currency]] = round(applied, 3)
            entry[currency] = {"rate": round(applied, 3), "minutes": minutes,
                               "source": "estimated"}
            if applied != rate:
                entry[currency]["measured"] = round(rate, 3)
        if entry:
            report["entries"].setdefault(estimate.model, {})[estimate.host] = entry
        if not values:
            return
        persist = self._persist_due(estimate, values, at=at, opt=opt)
        try:
            apply(estimate.host, model=estimate.model, persist=persist,
                  auto=True, **values)
        except Exception as exc:                     # noqa: BLE001
            # A node that left the fleet between the read and the write, a rate
            # the setter refuses: one pair is lost, the run is not.
            log.warning("load_keys_estimate_failed node=%s model=%s error=%s",
                        estimate.host, estimate.model, exc)
            return
        report["written"] += 1
        if persist:
            report["persisted"] += 1
            self._last_persist = at
            self.last_write_at = at
            for field, rate in values.items():
                self._persisted[(estimate.host, estimate.model, field)] = rate

    def _persist_due(self, estimate: Estimate, values: dict[str, float], *,
                     at: float, opt: Any) -> bool:
        """Write the overlay now, or only set the value in memory?

        An hour has passed (the first run after a start always writes), or a
        rate moved by more than `write_share` against the value the file holds.
        A new pair writes at once: a rate that only ever lived in memory is lost
        on the next restart, and the first number is the one worth keeping.
        """
        if at - self._last_persist >= float(opt.write_seconds):
            return True
        for field, rate in values.items():
            last = self._persisted.get((estimate.host, estimate.model, field))
            if last is None:
                return True
            if abs(rate - last) > max(abs(last), 1e-9) * float(opt.write_share):
                return True
        return False
