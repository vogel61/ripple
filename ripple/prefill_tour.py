"""The prefill tour — one cold, large prompt per (node, chat model) (issue #291).

A move is priced `prompt_tokens / pp_tps`, and the prefill rate has to come from
somewhere. The fleet does not produce cold prompts by itself: a thread stays on
its node, so every request after the first is a prefix-cache hit — measured
2026-12-14 on `:8010`, 98.9 % of M5's prompt tokens were cached. A cold sample
arrives only on a rebind *arrival*, which happens after the move it would have
informed. So the fleet stays unpriceable and every decision says `measuring`.

The tour is the answer: for each (node, model) pair, **one** cold prompt, sent
**directly** to the node, sequentially. It is not a migration — no thread, no
rebind, nothing the client sees. The mechanism is the probe RIPPLE already has
(`proxy._probe_pp_tps_run`, issue #218/#290): `max_tokens: 1`, a prompt of random
words no node can have cached, and the node's own `usage` block filed into the
ledger `cold_pp_tps` reads.

What makes a pair worth a request — the operator's definition, not taste
(issue #291, comment of 2026-12-14):

* **Chat models only.** A rebind moves a *thread*; an embedding or a reranker has
  none (`utility.is_utility_type`), so its prefill price prices nothing. The
  probe already refuses those per host, and the tour refuses them by the same
  predicate.
* **At least two provider nodes.** A model on one node cannot be moved anywhere;
  its price is a number nobody reads. One line in the log says why it was
  skipped — the same for every model-level reason.
* **Resident by default.** A host whose model is not loaded is skipped unless
  `allow_load` says otherwise: a tour must never cost a 453 GB load that nobody
  asked for.

And the bounds that keep a one-time scare from becoming a permanent one: one
visit per (host, model) per tour, a wall-clock deadline, and a host that fails is
**skipped and logged, never retried** inside the same tour.

The tour is deliberately transport-agnostic: `send`, `record` and `persist` are
injected, so the loop can be tested without a proxy, and `Ripple` wires it to the
real probe, the real ledger and the real overlay (`proxy.prefill_tour_*`). The
only number it owns is the size it measures at.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import (Any, Awaitable, Callable, Iterable, Mapping, Optional,
                   Sequence)

from .utility import is_utility_type

log = logging.getLogger("ripple.prefill_tour")

#: The size the tour measures at, in prompt tokens (issue #291). The operator's
#: number: the first orchestrator prompt is usually over 15 000 tokens, so the
#: price has to be right for the large case. Measured cost of one visit:
#: ~3.6 s of prefill on an M5, ~14.6 s on an M3.
TOUR_TOKENS = 16000

#: How long a whole tour may take before it stops visiting. Ten minutes is two
#: orders of magnitude above the cost of a visit on this fleet and still short
#: enough that a node answering in minutes cannot hold a CLI hostage.
TOUR_DEADLINE_SECONDS = 600.0

#: The fewest provider nodes a model needs for its price to be read by anybody.
MIN_PROVIDERS = 2

#: What skipping the calibration costs, in the operator's own words (issue #292,
#: body of 2026-12-14). Quoted verbatim in three places and never paraphrased:
#: the `ripple doctor` line, the dashboard banner's tooltip, and the manual. The
#: sentence is measured, not guessed: `_pp_tps` (`proxy.py`) asks for a probe
#: only `if host.curve(model=model)`, so a model with no curve never gets probed
#: and the chain ends at `measuring`; on this fleet real traffic does not build
#: that curve by itself — 98.9 % of M5's prompt tokens on 2026-12-14 were
#: prefix-cache hits, and a cached prompt measures the cache, not the machine.
CALIBRATION_CONSEQUENCE = (
    "without this calibration the model has no prefill price on this node; "
    "moves are decided without it, and the decision keeps answering "
    "`measuring` until real traffic builds a curve — which on this fleet may "
    "never happen.")


# ---------------------------------------------------------------------------
# The pair
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Pair:
    """One (host, model) visit. Ordered by host name, then model."""

    host: str
    model: str

    def as_dict(self) -> dict[str, str]:
        return {"host": self.host, "model": self.model}


def _offered(host: Any) -> dict[str, Any]:
    """The models this host *offers* (`/v1/models`), resident or not."""
    return {str(name): info for name, info in (getattr(host, "models", {}) or {}).items()
            if getattr(info, "available", True)}


def _eligible(host: Any) -> bool:
    """Enabled and reachable: a host that cannot answer is not a provider."""
    cfg = getattr(host, "cfg", None)
    return bool(cfg is not None and cfg.enabled
                and getattr(host, "resolved_address", None))


#: The engine types a prefill rate can come from. A `markitdown` model is a
#: converter: it answers, and it answers *without* `prompt_tokens_per_second`,
#: which is why a tour on a healthy fleet reported `result: FAILED` for two pairs
#: that could never have had a price (measured 2026-12-14). An **empty** type is
#: not excluded — "the node did not say" is a missing answer, not a verdict, the
#: same rule `utility.is_utility_type` follows.
PREFILL_ENGINE_TYPES: frozenset[str] = frozenset({"llm", "vlm"})


def has_prefill(host: Any, model: str) -> bool:
    """Whether this pair can report a prefill rate at all.

    Also the fleet's chat-capable predicate: a model that has no prefill rate
    is a converter or a utility engine, not a chat model a sweep can measure.
    """
    kind = (host.model_type(model) or "").strip().lower()
    return not kind or kind in PREFILL_ENGINE_TYPES


def _is_loaded(host: Any, model: str) -> bool:
    info = (getattr(host, "models", {}) or {}).get(model)
    return bool(info is not None and getattr(info, "loaded", False))


def _providers(hosts: Sequence[Any]) -> dict[str, list[Any]]:
    """Which enabled, resolved hosts offer which model — the fleet's answer.

    Eligibility is a fact about the fleet, not about a run: whether a model can
    be moved is decided by every node that offers it, so `select_pairs` and
    `unpriced_pairs` read the same map instead of two filters that could drift.
    """
    offers: dict[str, list[Any]] = {}
    for host in hosts:
        if not _eligible(host):
            continue
        for model in _offered(host):
            offers.setdefault(model, []).append(host)
    return offers


def select_pairs(hosts: Sequence[Any], *, nodes: Iterable[str] | None = None,
                 allow_load: bool = False) -> tuple[list[Pair], list[str], list[str]]:
    """The pairs this tour would visit, and why the others are not visited.

    Returns `(pairs, skipped, notes)`: the visits in order, the pairs that were
    dropped with one sentence each, and the *model-level* reasons — one line per
    model, because "offered by a single node" is a fact about the model, not
    about a node. The caller logs both; nothing here logs, so the same function
    answers `--dry-run` and the tour without printing twice.
    """
    wanted = {str(name) for name in nodes} if nodes else None
    # Eligibility is a fact about the fleet, not about this run: whether a model
    # can be moved is decided by every node that offers it, so narrowing the
    # visit with `nodes` must not turn a two-provider model into a one-node one.
    skipped: list[str] = []
    notes: list[str] = []

    # Who offers what, over the hosts that could be visited. A host that is
    # enabled but unresolved offers nothing measurable yet, and counting it
    # would make a one-node model look movable.
    offers = _providers(hosts)

    pairs: list[Pair] = []
    for model in sorted(offers):
        providers = offers[model]
        if len(providers) < MIN_PROVIDERS:
            notes.append(
                f"skip model={model}: offered by {len(providers)} enabled host"
                f"{'' if len(providers) == 1 else 's'} "
                f"({', '.join(sorted(h.cfg.name for h in providers)) or 'none'}) — "
                f"a model on fewer than {MIN_PROVIDERS} nodes cannot be moved, so "
                f"its prefill price is read by nobody")
            continue
        chat_hosts = [h for h in providers if not is_utility_type(h.model_type(model))]
        if not chat_hosts:
            kind = ", ".join(sorted({h.model_type(model) or "untyped" for h in providers}))
            notes.append(
                f"skip model={model}: utility model ({kind}) on every provider — a "
                f"rebind moves a thread, and this model has none")
            continue
        # After the utility check: an embedding *is* utility work and that is the
        # diagnosis an operator can act on. This line is for the other kind of
        # model that has no prefill to price — a converter (`markitdown`).
        if not any(has_prefill(h, model) for h in providers):
            kind = ", ".join(sorted({h.model_type(model) or "untyped"
                                     for h in providers}))
            notes.append(
                f"skip model={model}: engine type ({kind}) reports no prefill "
                f"rate — a converter has nothing to price, so a visit would "
                f"only fail")
            continue
        for host in sorted(providers, key=lambda h: h.cfg.name):
            if wanted is not None and host.cfg.name not in wanted:
                # Not part of this run: neither visited nor reported as skipped
                # — the operator narrowed the visit and knows the rest exists.
                continue
            if is_utility_type(host.model_type(model)):
                skipped.append(
                    f"skip host={host.cfg.name} model={model}: utility model "
                    f"({host.model_type(model)}) — no thread to move")
                continue
            if not _is_loaded(host, model) and not allow_load:
                skipped.append(
                    f"skip host={host.cfg.name} model={model}: not resident — a "
                    f"tour never costs a load it was not asked for (--allow-load)")
                continue
            pairs.append(Pair(host=host.cfg.name, model=model))
    return pairs, skipped, notes


# ---------------------------------------------------------------------------
# The offer (issue #292)
# ---------------------------------------------------------------------------
#: `priced(host, model) -> bool`: does this pair carry a prefill price already?
Priced = Callable[[Any, str], bool]


def unpriced_pairs(hosts: Sequence[Any], *, priced: Priced | None = None,
                   declined: Mapping[str, Sequence[str]] | None = None
                   ) -> list[Pair]:
    """The pairs the fleet should offer to calibrate — **the state is the trigger**.

    A `(node, chat model with >= 2 provider nodes)` pair without a price *is*
    the offer (issue #292, comment of 2026-12-14). No event tracking for "a
    model was approved" or "a node was added": those are the three cases the
    operator named, and every one of them shows up here as the same state, one
    poll later, without anything to keep in sync.

    Residency **is** part of it, and the reason is actionability: the tour never
    loads a model it was not asked to load (`select_pairs`, `--allow-load`), so a
    pair whose model is not resident cannot be measured by the offer it makes.
    Measured on a two-node fleet 2026-12-14: fourteen pairs, of which eight needed
    a 400 GB load first — a banner with fourteen buttons, eight of them leading
    nowhere, is not an offer, it is noise, and an operator declines all of it.
    The rule is therefore: offer what a tour would do **now**; `doctor` keeps
    reporting the rest from the file (a pair with no price, resident or not).

    A host that does not know its own model list (doctor's file-only view) is not
    filtered: there is no residency to read, and guessing "not loaded" would hide
    every pair from the check that is supposed to see them all.

    `priced` answers "this pair already has a rate" — the caller passes the
    config's own chain (`cfg.load_key_rate(host.cfg, "pp", model)`), so the offer
    and `_pp_tps` cannot disagree about what "no price" means. `declined` is the
    overlay's record (`calibration_declined`): a declined pair is *not* offered
    again — the banner stops nagging — while the price is still missing, and
    `ripple doctor` keeps saying so from the same state.
    """
    declined = declined or {}
    pairs: list[Pair] = []
    for model, providers in sorted(_providers(hosts).items()):
        if len(providers) < MIN_PROVIDERS:
            continue                      # not a pair: one node cannot move it
        for host in sorted(providers, key=lambda h: h.cfg.name):
            if is_utility_type(host.model_type(model)):
                continue                  # a rebind moves a thread; this has none
            if not has_prefill(host, model):
                continue                  # a converter has no prefill to price
            # Offer only what a tour would do now: a non-resident model is a load
            # the tour refuses to pay for unasked. Skipped only when the host
            # knows its model list at all — see the docstring.
            if (getattr(host, "models", None)
                    and not _is_loaded(host, model)):
                continue
            if priced is not None and priced(host, model):
                continue                  # already measured — nothing to offer
            if model in (declined.get(host.cfg.name) or ()):
                continue                  # declined, and the record says so
            pairs.append(Pair(host=host.cfg.name, model=model))
    return pairs


def unpriced_utility_pairs(hosts: Sequence[Any], *, priced: Priced | None = None
                           ) -> list[Pair]:
    """The unpriced utility pairs on >= 2 enabled provider nodes (issue #300).

    A utility model (embedding or reranker) is priced in `pp` — it is
    prefill-bound work — and its share falls back to the weights until a pp
    rate exists. No tour visits it (`select_pairs` skips utility models by
    design), so the only thing that can produce the rate is the estimator,
    and only after `placement.estimator.min_minutes` cold minutes of its
    traffic.

    This is the one predicate behind `ripple doctor`'s `utility` line and
    `/healthz → calibration.utility`, so the two surfaces cannot disagree. It
    shares `_providers` with `unpriced_pairs`: enabled, resolved hosts, and a
    model counts when at least two of them offer it. The type is the node's
    own claim (`host.model_type(model)`), judged by `is_utility_type` — the
    same classifier the dispatcher and the prefill tour use. `priced` is the
    caller's pp chain (doctor: overlay + config; proxy: `_pp_priced`); only
    the hosts that lack a price are returned.
    """
    pairs: list[Pair] = []
    for model, providers in sorted(_providers(hosts).items()):
        if len(providers) < MIN_PROVIDERS:
            continue                      # a share only exists with two providers
        for host in sorted(providers, key=lambda h: h.cfg.name):
            if not is_utility_type(host.model_type(model)):
                continue                  # chat work, not a utility model
            if priced is not None and priced(host, model):
                continue                  # already priced — nothing missing
            pairs.append(Pair(host=host.cfg.name, model=model))
    return pairs


# ---------------------------------------------------------------------------
# The tour
# ---------------------------------------------------------------------------
#: `send(host, model, text) -> (usage, detail)`: one `max_tokens: 1` completion
#: straight to the node, its `usage` block, and a sentence when it failed.
#: Module-level aliases are evaluated at import time: on Python 3.9 `X | None`
#: raises TypeError here even with `from __future__ import annotations`, so
#: these must stay typing.Optional.
Send = Callable[[Any, str, str], Awaitable[tuple[Optional[dict[str, Any]], str]]]
#: `record(host, model, usage, words) -> observation`: files the reading where
#: `cold_pp_tps` reads it (the proxy passes `_record_pp_probe`).
Record = Callable[[str, str, Any, Optional[int]], Optional[dict[str, Any]]]
#: `persist(host, model, rate) -> None`: writes the **model-level** `pp_tps`
#: with its provenance (the proxy passes `set_load_keys(..., source="calibration")`).
#: The model is part of the key on purpose: a node-level rate is one number, a
#: fleet has several models, and M5 measured 4 470 tok/s on one and 5 950 on
#: another — writing the last visit to the node let the second pair overwrite
#: the first.
Persist = Callable[[str, str, float], None]


@dataclass
class PrefillTour:
    """One sequential pass over the pairs, with a report a caller can poll.

    `report` is mutated in place while the tour runs, so the HTTP route that
    started it can answer a `GET` with the progress instead of keeping a second
    copy of the state.
    """

    hosts: Sequence[Any]
    send: Send
    record: Record
    persist: Persist
    tokens: int = TOUR_TOKENS
    #: The learned words→tokens ratio (issue #290). A callable, not a number:
    #: the first visit teaches the ratio and the second visit is sized by it.
    ratio: Callable[[], float] | None = None
    #: Where the prompt text comes from. Injected for the same reason as `send`:
    #: a test asserts the size it was asked for, not a 16 000-token string.
    prompt: Callable[[int, float], str] | None = None
    clock: Callable[[], float] = time.monotonic
    report: dict[str, Any] = field(default_factory=dict)

    # -- report ------------------------------------------------------------
    def view(self) -> dict[str, Any]:
        """The report as `/admin/prefill-tour` serves it."""
        return dict(self.report)

    def _mark(self, state: str) -> None:
        self.report["state"] = state
        self.report["progress"] = f"{self.report['index']}/{self.report['total']}"

    # -- the pass ----------------------------------------------------------
    async def run(self, *, nodes: Iterable[str] | None = None,
                  allow_load: bool = False,
                  deadline: float = TOUR_DEADLINE_SECONDS) -> dict[str, Any]:
        """Visit every pair once, sequentially, within `deadline` seconds."""
        started = self.clock()
        pairs, skipped, notes = select_pairs(self.hosts, nodes=nodes,
                                             allow_load=allow_load)
        self.report = {
            "state": "running",
            "tokens": int(self.tokens),
            "deadline_seconds": float(deadline or 0.0),
            "started_at": time.time(),
            "elapsed_s": 0.0,
            "total": len(pairs),
            "index": 0,
            "progress": f"0/{len(pairs)}",
            "visited": [],
            "skipped": [{"reason": line} for line in skipped],
            "failed": [],
            "notes": list(notes),
        }
        for line in skipped:
            log.info("prefill_tour %s", line)
        for line in notes:
            log.info("prefill_tour %s", line)
        if not pairs:
            self.report["state"] = "done"
            log.info("prefill_tour done visited=0 skipped=%d failed=0 — no pair "
                     "to visit (see the lines above)", len(skipped))
            return self.report

        by_name = {host.cfg.name: host for host in self.hosts}
        for pair in pairs:
            if deadline and self.clock() - started >= float(deadline):
                self.report["state"] = "deadline"
                for rest in pairs[self.report["index"]:]:
                    self.report["failed"].append(
                        {"host": rest.host, "model": rest.model,
                         "reason": f"deadline of {deadline:g} s reached"})
                    log.warning("prefill_tour deadline host=%s model=%s — not "
                                "visited", rest.host, rest.model)
                self.report["index"] = len(pairs)
                break
            self.report["index"] += 1
            self._mark("running")
            await self._visit(by_name[pair.host], pair)

        if self.report["state"] == "running":
            self.report["state"] = "done"
        self.report["elapsed_s"] = round(self.clock() - started, 1)
        self.report["progress"] = (f"{len(self.report['visited'])}/{len(pairs)}")
        log.info("prefill_tour done state=%s visited=%d skipped=%d failed=%d "
                 "elapsed=%.1fs", self.report["state"],
                 len(self.report["visited"]), len(self.report["skipped"]),
                 len(self.report["failed"]), self.report["elapsed_s"])
        return self.report

    async def _visit(self, host: Any, pair: Pair) -> None:
        """One cold prompt, its reading filed, its rate persisted.

        Every exit is a report entry and one log line. A failure is *not*
        retried: a node that could not answer one 16 000-token prompt is a node
        whose price this tour does not have, and asking again inside the same
        tour is how a one-time measurement becomes a loop.
        """
        if not _is_loaded(host, pair.model):
            # Only reachable with `allow_load`: the request itself is what loads
            # the model on oMLX, so say so before paying for it.
            log.warning("prefill_tour load host=%s model=%s: not resident and "
                        "allow_load was given — this request may load it",
                        pair.host, pair.model)
        ratio = float(self.ratio()) if self.ratio is not None else 2.54
        text = (self.prompt(self.tokens, ratio) if self.prompt is not None
                else _default_prompt(self.tokens, ratio))
        words = text.count(" ") + 1
        usage, detail = await self.send(host, pair.model, text)
        if usage is None:
            self.report["failed"].append({"host": pair.host, "model": pair.model,
                                          "reason": detail or "no answer"})
            log.warning("prefill_tour failed %s host=%s model=%s: %s",
                        self.report["progress"], pair.host, pair.model,
                        detail or "no answer")
            return
        observation = self.record(pair.host, pair.model, usage, words) or {}
        prompt_tokens = observation.get("prompt_tokens")
        cached = observation.get("cached_tokens")
        rate = observation.get("prompt_tokens_per_second")
        entry: dict[str, Any] = {"host": pair.host, "model": pair.model,
                                 "prompt_tokens": prompt_tokens,
                                 "cached_tokens": cached,
                                 # The pair's own place in the tour, stamped here:
                                 # a poller sees the report later, and printing
                                 # its *current* progress next to an older pair
                                 # is how a 6-pair tour printed 2/6, 5/6, 5/6.
                                 "progress": self.report.get("progress"),
                                 "rate": float(rate) if rate else None}
        if not rate:
            entry["reason"] = "the node reported no prefill rate"
            self.report["failed"].append(entry)
            log.warning("prefill_tour failed %s host=%s model=%s: the node "
                        "reported no prefill rate", self.report["progress"],
                        pair.host, pair.model)
            return
        # A cached reading is not a measurement of the machine (`is_cold_prompt`):
        # it would be persisted as if it were, and `cold_pp_tps` would refuse it
        # on the next restart while the file claimed a number.
        from .host_stats import is_cold_prompt
        if not is_cold_prompt(prompt_tokens, cached):
            entry["reason"] = (f"warm prompt ({cached} of {prompt_tokens} tokens "
                               f"cached) — not a cold measurement, not persisted")
            self.report["failed"].append(entry)
            log.warning("prefill_tour failed %s host=%s model=%s: %s",
                        self.report["progress"], pair.host, pair.model,
                        entry["reason"])
            return
        self.persist(pair.host, pair.model, float(rate))
        self.report["visited"].append(entry)
        log.info("prefill_tour %s host=%s model=%s prompt_tokens=%s cached=%s "
                 "rate=%.1f tok/s", self.report["progress"], pair.host,
                 pair.model, prompt_tokens, cached, float(rate))


def _default_prompt(tokens: int, ratio: float) -> str:
    """The probe's own prompt builder, imported lazily to avoid a cycle.

    `ripple.proxy` imports this module (the tour is driven from the proxy), so
    the prompt builder is taken at call time. One builder, not two: a tour that
    built its own random text would be the second place that decides what a
    cold prompt looks like.
    """
    from .proxy import _probe_prompt
    return _probe_prompt(int(tokens), float(ratio))
