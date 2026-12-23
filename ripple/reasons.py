"""The reason vocabulary of the History tab (issue #266).

`/stats → decisions[].reason` is a token, and §5.4 of the manual promises that
every token which can stand in that column has a sentence the chip can show.
That promise needs one place that says what the vocabulary *is* — before this
module it was three tables in three files, and they disagreed: the column held
`delta_non_positive`, which neither the catalog nor the §5.4 table named.

The membership is derived from the code, not from the manual:

* :data:`ROUTING_REASONS` — what the placement layer decided for this request
  (`ripple/placement.py`, `ripple/proxy.py`): why it is on this node, why a
  thread moved or did not, why it was refused.
* :data:`MIGRATION_REASONS` — the arriving-turn decision (§6.4) and the sweep:
  a move, and every refusal that can still be written into the column.
* :data:`REFUSAL_REASONS` — the operator's own switches and the no-decision
  case.

Every entry is ``(token, sentence)``. The sentence is the English catalog text
(`reason.<token>` in ``ripple/static/i18n/en.json``); the test
``tests/test_issue266_reasons.py`` holds the two copies together, so a token
cannot gain a row here and lose its tooltip there.

:data:`LOG_ONLY_REASONS` is the other half of the promise: tokens that appear
only in ``optimizer_skip``/migration log lines and never in the column. They are
deliberately *not* declared, and therefore have no catalog entry and no table
row. A new ``reason=`` literal at an emit shape must be declared here or added
to that list — the test fails on anything else.

Two declared tokens are no longer written by the current code and stay for the
documentation's sake: ``rebind`` (the sweep's label from before #95; the sweep
now logs instead of writing a decision) and ``resident`` (the placement tier's
own word — ``proxy.py`` labels a resident new thread ``new_thread``). They are
declared because the catalogs and the §5.4 table already promise them.
"""

from __future__ import annotations

#: Why this request is on this node, or why it is on none.
ROUTING_REASONS: tuple[tuple[str, str], ...] = (
    ("thread",
     "This conversation already has a thread on this node — the prefix cache "
     "stays valid, nothing is reloaded."),
    ("new_thread",
     "New thread; the node was chosen by current load and residency."),
    ("one_shot",
     "Request that deliberately holds no thread — slots and slot eviction do "
     "not apply to it."),
    ("ephemeral",
     "One-off request without a thread: no slot, no cache, only load decides."),
    ("fallback",
     "The first node failed; the request was retried on the other one."),
    ("no_candidate",
     "No further node left for a retry."),
    ("no_healthy_host",
     "No healthy node offers this model."),
    ("unknown_model",
     "No node knows this model."),
    ("model_list_unavailable",
     "The node's model list could not be read — whether it carries the model "
     "is unknown. Check the node's admin key."),
    ("slot_evict",
     "All slots were held by idle threads — the oldest gave up its place."),
    ("cold_load",
     "The model was not loaded on this node and had to be loaded before it "
     "could answer."),
    ("evict_idle",
     "An idle model was unloaded to make room, then this model was loaded."),
    ("resident",
     "The model was already loaded on this node."),
    ("conflict",
     "No node could take the request without evicting a running thread."),
    ("model_locked",
     "A model the operator locked would have been evicted; the request was "
     "refused instead."),
    ("prefill_headroom",
     "The prompt's prefill needs more headroom than any node has left: oMLX "
     "would have evicted a resident model to find it, so the request was "
     "refused instead."),
    ("model_pinned",
     "The model is pinned on this node and must not be evicted."),
    ("degraded_host",
     "The preferred node was degraded; the request went to the healthy one."),
    ("model_gone",
     "The node no longer holds the model; the request went to the node that "
     "does."),
    ("utility",
     "Embedding or rerank call: no thread, no slot — the node is chosen by "
     "load and residency alone."),
)

#: Why a thread moved — or, named by the refusal, why it did not.
MIGRATION_REASONS: tuple[tuple[str, str], ...] = (
    ("moved",
     "The thread was moved: the prefill pays for itself over the turns that "
     "remain."),
    ("rebind",
     "The thread was moved to this node to smooth the distribution."),
    ("no_headroom",
     "The node has no memory headroom left: it cannot hold the model without "
     "evicting another one."),
    ("no_repayment",
     "The prefill would cost more than the remaining turns save."),
    ("delta_non_positive",
     "The fleet's total throughput would not rise (Δtotal ≤ 0), so the thread "
     "stayed where it was."),
    ("cost_exceeds_ttl",
     "The prefill would take longer than the thread's slot has left."),
    ("gain_below_band",
     "The gain stays under the cost times the safety factor plus the measured "
     "noise band."),
    ("cooldown",
     "The thread moved just recently; a move back inside the cooldown is "
     "priced higher."),
    ("pinned",
     "This conversation has spent its moves inside the window."),
    ("budget",
     "The fleet's hourly move budget is spent."),
    ("batch_no_rebind",
     "A batch thread is not moved: its TTL is too short to repay a prefill."),
)

#: The operator's switches, and the request that reached no decision at all.
REFUSAL_REASONS: tuple[tuple[str, str], ...] = (
    ("model_disabled",
     "The operator switched this model off on every node that offers it."),
    ("model_hidden",
     "The model is hidden on every node that offers it, so it cannot be "
     "routed."),
    ("error",
     "No placement decision was reached; the request failed before a node "
     "could be chosen."),
)

#: All declared tokens, in domain order. This is the list the catalog and the
#: §5.4 table must cover, in both directions.
DECLARED_REASONS: tuple[tuple[str, str], ...] = (
    ROUTING_REASONS + MIGRATION_REASONS + REFUSAL_REASONS)

#: The tokens themselves, in the same order.
REASON_TOKENS: tuple[str, ...] = tuple(t for t, _ in DECLARED_REASONS)

#: ``token → the one sentence that defines it``.
REASON_SENTENCES: dict[str, str] = dict(DECLARED_REASONS)

#: Tokens that live only in log lines and never in the History column, so they
#: get neither a catalog entry nor a table row. `no_curve`, `no_target` and
#: `measuring` are returned by the migration decision but filtered out by
#: `proxy._UNPRICED_REASONS` before the column is written; `disabled` cannot
#: reach the decision (the caller returns None when the feature is off).
LOG_ONLY_REASONS: frozenset[str] = frozenset({
    "ok",              # the optimizer's move — a `rebind` log line
    "measuring",       # the destination's prefill rate is being probed
    "price_unknown",   # the thread's prompt size was never recorded
    "min_gain",        # under `rebind.min_gain_seconds`
    "cost_not_repaid", # the gain does not beat cost × safety_factor
    "no_target",       # nothing idle anywhere
    "no_curve",        # no measured curve to price the move with
    "disabled",        # the optimizer or rebind switch is off
    "in_flight",       # a request of the thread is running
    "too_recent",      # idle for less than `min_idle_seconds`
})


def sentences(domain: tuple[tuple[str, str], ...] = DECLARED_REASONS) -> dict[str, str]:
    """The ``token → sentence`` map of one domain, or of the whole vocabulary."""
    return dict(domain)
