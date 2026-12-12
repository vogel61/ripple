"""Preload of locked models when a host becomes healthy (issue #119).

A lock promises residency; before this, nothing delivered it. After an oMLX
restart — or the end of a maintenance window — the node was healthy and empty,
so the first thread paid the cold load (65,8 s measured on the M5, ~2 min on the
M3) although the operator's intent was "this model is always there".

The rules these tests pin, one per test:

* a host that becomes healthy loads its locked models without a request,
* startup stays non-blocking while a 400 GB load runs, and the dashboard says
  `loading` with an eta meanwhile (`source: preload`),
* the preload wins an eviction, and the displaced model is reported in the log
  and in the node's model view,
* a model that does not fit is a recorded failure with a sentence, and it is not
  retried,
* a preload never unloads a model that is serving a request — the lock may cost
  an idle model its residency, never a request its stream,
* a pinned model is preloaded like a locked one, and a pin that cannot fit is
  one recorded failure per healthy transition,
* the gates hold: no lock, no load; a builtin is never loaded; the allow-list and
  a maintenance window both say no.

Everything runs against the stub oMLX in `tests/support.py` — no real model is
loaded anywhere, and `fleet.await_preloads()` is the deterministic seam instead
of a `sleep` long enough for a 432 GB load.
"""

from __future__ import annotations

import json
import logging
import pathlib
import time
from datetime import datetime

import pytest

from ripple.config import AuthConfig, LoadingConfig, PlacementConfig

from tests.support import (CEILING, DEEPSEEK_SIZE, QWEN_SIZE, StubModel, bearer,
                           host_config, host_row, make_config, wait_until)

DEEPSEEK = "DeepSeek-V4.1-Flash-1017-oQ4e"
QWEN = "Qwen3.5-122B-A10B-4bit"
BIG = "Big-400B-oQ4"
INFRA = "infra-markitdown"
BIG_SIZE = 400_000_000_000


def _cfg(tmp_path, hosts, *, locked=(), flap_guard: int = 3, max_seconds: float = 30.0):
    """A config whose every operator store points into `tmp_path`.

    A lock has to be in the file *before* the process is built for the start-up
    test: that is the state an operator leaves behind (a lock survives a
    restart), and it is what the preload at start-up has to act on.
    """
    if locked:
        entries = "".join(f"  {model}: true\n" for model in locked)
        (tmp_path / "models.yaml").write_text(
            f"version: 1\nmodels: {{}}\nlocks:\n{entries}", encoding="utf-8")
    cfg = make_config(hosts)
    cfg.placement = PlacementConfig(
        model_policy_file=str(tmp_path / "models.yaml"),
        maintenance_file=str(tmp_path / "maintenance.yaml"),
        flap_guard_failures=flap_guard,
        loading=LoadingConfig(calibration_file=str(tmp_path / "calibration.yaml"),
                              max_seconds=max_seconds))
    return cfg


def _one(stub_factory, **state_kwargs):
    """One stub node, its port known before RIPPLE is built."""
    return stub_factory(**state_kwargs)


# ---------------------------------------------------------------------------
# The trigger: a healthy node loads its locked models by itself
# ---------------------------------------------------------------------------
async def test_a_locked_model_is_loaded_at_startup_without_a_request(
        stub_factory, ripple_factory, tmp_path):
    """No request, no click: the lock is the whole instruction."""
    a = _one(stub_factory, models=[StubModel(id=QWEN, estimated_size=QWEN_SIZE)],
             load_simulates=True)
    harness = await ripple_factory(_cfg(
        tmp_path, [host_config("A", a.url, node_id=a.state.node_id)], locked=[QWEN]))

    await harness.ripple.fleet.await_preloads(timeout=10)

    host = harness.host("A")
    assert a.state.load_calls == [QWEN]
    assert host.preloads[QWEN]["state"] == "loaded"
    assert host.preloads[QWEN]["size_gb"] == pytest.approx(QWEN_SIZE / 1e9, abs=0.01)
    assert a.state.model(QWEN).loaded is True
    assert host.loading is None                      # the state ended with the load

    row = host_row(await harness.healthz(), "A")
    assert row["models_loaded"] == [QWEN]
    assert row["preloads"][0]["model"] == QWEN and row["preloads"][0]["state"] == "loaded"

    # A node that stays healthy is not a reason to load again: one attempt per
    # healthy transition, not a loop.
    await host.refresh()
    await harness.ripple.fleet.await_preloads(timeout=10)
    assert a.state.load_calls == [QWEN]


async def test_a_host_that_becomes_healthy_loads_its_locked_models(
        stub_factory, ripple_factory, tmp_path):
    """The transition is the hook: a node that comes back gets its model back."""
    a = _one(stub_factory, models=[StubModel(id=QWEN, estimated_size=QWEN_SIZE)],
             load_simulates=True)
    # flap_guard 1: one unhealthy probe is a verdict, so the test drives the
    # transition instead of waiting for three ticks.
    harness = await ripple_factory(_cfg(
        tmp_path, [host_config("A", a.url, node_id=a.state.node_id)],
        flap_guard=1))
    host = harness.host("A")
    assert a.state.load_calls == []                  # not locked yet, nothing to do

    # The operator locks a cold model after the start (issue #118 made that a
    # normal state). Nothing is loaded while the node is healthy and steady —
    # the promise is delivered on the next transition, which is what #119 says.
    harness.ripple.policy.set_lock(QWEN)
    a.state.health_status = "unhealthy"
    await host.refresh()
    assert host.status == "down"

    a.state.health_status = "healthy"
    await host.refresh()
    await harness.ripple.fleet.await_preloads(timeout=10)

    assert a.state.load_calls == [QWEN]
    assert host.preloads[QWEN]["state"] == "loaded"


async def test_the_end_of_a_maintenance_window_preloads(
        stub_factory, ripple_factory, tmp_path):
    """The node was healthy all through the window, so no probe transition fires.

    The window's end is the second trigger: the operator hands the machine back
    and the locked model has to be there, without a request to warm it.
    """
    a = _one(stub_factory, models=[StubModel(id=QWEN, estimated_size=QWEN_SIZE)],
             load_simulates=True)
    harness = await ripple_factory(_cfg(
        tmp_path, [host_config("A", a.url, node_id=a.state.node_id)]))
    host = harness.host("A")

    harness.ripple.maintenance.set("A", minutes=30, by="test")
    harness.ripple._apply_windows()
    harness.ripple.policy.set_lock(QWEN)
    await host.refresh()
    await harness.ripple.fleet.await_preloads(timeout=10)
    # A window is the operator's machine: loading 400 GB into it is the opposite
    # of what the window is for.
    assert a.state.load_calls == []

    harness.ripple.maintenance.clear("A")
    harness.ripple._apply_windows()
    await harness.ripple.fleet.await_preloads(timeout=10)

    assert a.state.load_calls == [QWEN]
    assert host.preloads[QWEN]["state"] == "loaded"


# ---------------------------------------------------------------------------
# Non-blocking, and visible while it runs
# ---------------------------------------------------------------------------
async def test_startup_and_the_dashboard_do_not_wait_for_the_load(
        stub_factory, ripple_factory, tmp_path):
    """`#117` was a blocked startup; a 432 GB warm load must not repeat it."""
    a = _one(stub_factory,
             models=[StubModel(id=DEEPSEEK, estimated_size=DEEPSEEK_SIZE)],
             load_simulates=True, load_delay=1.5)
    started = time.monotonic()
    harness = await ripple_factory(_cfg(
        tmp_path, [host_config("A", a.url, node_id=a.state.node_id)], locked=[DEEPSEEK]))
    startup = time.monotonic() - started
    assert startup < 3.0, f"startup waited {startup:.2f} s for the preload"

    host = harness.host("A")
    await wait_until(lambda: host.loading is not None, timeout=5)

    # The pass is a named background task, and it is still running: the startup
    # returned without waiting for it.
    pending = harness.ripple.fleet.preload_tasks()
    assert any(name.startswith("ripple-preload-A") for name in pending), pending

    # The page answers while the load runs, and the loading state says what it
    # is and how long it may take.
    page = await harness.client.get("/")
    assert page.status_code == 200
    row = host_row(await harness.healthz(), "A")
    assert row["state"] == "loading" and row["status"] == "loading"
    assert row["in_pool"] is True                    # loading is not a verdict
    assert row["loading"]["model"] == DEEPSEEK
    assert row["loading"]["source"] == "preload"
    assert row["loading"]["eta_seconds"] > 0
    assert row["loading"]["size_gb"] == pytest.approx(DEEPSEEK_SIZE / 1e9, abs=0.01)

    await harness.ripple.fleet.await_preloads(timeout=15)

    assert host.preloads[DEEPSEEK]["state"] == "loaded"
    assert host.loading is None
    assert a.state.model(DEEPSEEK).loaded is True


# ---------------------------------------------------------------------------
# The eviction the preload causes
# ---------------------------------------------------------------------------
async def test_a_preload_displaces_a_model_and_says_which(
        stub_factory, ripple_factory, tmp_path, caplog):
    """The lock wins the eviction — but a model that vanishes is reported."""
    a = _one(stub_factory,
             models=[StubModel(id=DEEPSEEK, loaded=True,
                               estimated_size=DEEPSEEK_SIZE, last_access=1.0),
                     StubModel(id=QWEN, estimated_size=QWEN_SIZE)],
             load_simulates=True, evict_on_load={QWEN: [DEEPSEEK]})
    harness = await ripple_factory(_cfg(
        tmp_path, [host_config("A", a.url, node_id=a.state.node_id)], locked=[QWEN]))

    with caplog.at_level(logging.WARNING, logger="ripple.hosts"):
        await harness.ripple.fleet.await_preloads(timeout=10)

    host = harness.host("A")
    assert host.preloads[QWEN]["state"] == "loaded"
    assert host.preloads[QWEN]["evicts"] == [DEEPSEEK]
    assert host.preloads[QWEN]["displaced"] == [DEEPSEEK]
    assert host.displaced[DEEPSEEK]["by"] == QWEN

    evictions = [r.getMessage() for r in caplog.records
                 if r.getMessage().startswith("preload_evict")]
    assert evictions and DEEPSEEK in evictions[0] and QWEN in evictions[0], evictions

    health = await harness.healthz()
    row = host_row(health, "A")
    assert row["displaced"][DEEPSEEK]["by"] == QWEN
    deepseek = next(m for m in health["models"] if m["id"] == DEEPSEEK)
    assert deepseek["hosts"][0]["loaded"] is False
    assert deepseek["hosts"][0]["evicted_by"] == QWEN


async def test_a_model_taken_by_another_client_is_not_called_displaced(
        stub_factory, ripple_factory, tmp_path, caplog):
    """A load that fits evicts nothing — a model that leaves anyway is not ours.

    On 2026-12-06 a 2.4 GB embedding preload was reported as having displaced
    the 402 GB DeepSeek on beta. The forecast for that load said `evicts=-`,
    and the model had in fact been unloaded by a benchmark 90 s earlier
    (issue #217). A set difference is not evidence of a cause.
    """
    # The line is INFO and the preload can finish inside the factory's own
    # startup, so the level has to be set before the fleet is built — a
    # `with caplog.at_level(...)` around `await_preloads` would miss it.
    caplog.set_level(logging.INFO, logger="ripple.hosts")
    a = _one(stub_factory,
             models=[StubModel(id=DEEPSEEK, loaded=True,
                               estimated_size=200_000_000_000, last_access=1.0),
                     StubModel(id=QWEN, estimated_size=QWEN_SIZE)],
             load_simulates=True, evict_on_load={QWEN: [DEEPSEEK]})
    harness = await ripple_factory(_cfg(
        tmp_path, [host_config("A", a.url, node_id=a.state.node_id)], locked=[QWEN]))

    await harness.ripple.fleet.await_preloads(timeout=10)

    host = harness.host("A")
    assert host.preloads[QWEN]["state"] == "loaded"
    assert host.preloads[QWEN]["evicts"] == []        # the forecast: it fits
    assert host.preloads[QWEN]["displaced"] == []     # so the loss is not ours
    assert DEEPSEEK not in host.displaced
    assert a.state.model(DEEPSEEK).loaded is False    # it did leave the node

    unattributed = [r.getMessage() for r in caplog.records
                    if r.getMessage().startswith("preload_gone_unattributed")]
    assert unattributed and DEEPSEEK in unattributed[0], unattributed
    assert "forecast_evicts=-" in unattributed[0], unattributed
    assert not [r for r in caplog.records
                if r.getMessage().startswith("preload_evict")]


async def test_the_displacement_note_clears_when_the_model_is_back(
        stub_factory, ripple_factory, tmp_path):
    """The sentence on the Fleet tab describes a displacement, not a loss.

    `hosts[].displaced` already healed when the model returned (#119); the
    preload record did not, so a line about 13:02 was still on the page at
    14:20 while the node carried the model (issue #217).
    """
    a = _one(stub_factory,
             models=[StubModel(id=DEEPSEEK, loaded=True,
                               estimated_size=DEEPSEEK_SIZE, last_access=1.0),
                     StubModel(id=QWEN, estimated_size=QWEN_SIZE)],
             load_simulates=True, evict_on_load={QWEN: [DEEPSEEK]})
    harness = await ripple_factory(_cfg(
        tmp_path, [host_config("A", a.url, node_id=a.state.node_id)], locked=[QWEN]))

    await harness.ripple.fleet.await_preloads(timeout=10)
    host = harness.host("A")
    assert host.preloads[QWEN]["displaced"] == [DEEPSEEK]

    a.state.model(DEEPSEEK).loaded = True           # the operator loads it back
    await host.refresh()

    assert host.preloads[QWEN]["displaced"] == []
    assert host.displaced == {}
    assert host.preloads[QWEN]["state"] == "loaded"  # the load itself still stands


# ---------------------------------------------------------------------------
# A model that leaves without RIPPLE's hand in it (issue #247)
# ---------------------------------------------------------------------------
# On 10.12.2026 oMLX on alpha needed 13.97 GB of prefill reserve for a
# 213 270-token prompt and evicted the idle DeepSeek for it — while DeepSeek was
# *locked* in RIPPLE, because the lock vetoes RIPPLE's own unloads and says
# nothing to oMLX's guard. Between 14:36 and 14:38 the page read `loaded: false`
# with no cause anywhere: the log had two lines about a *load* and not one about
# the model that had just lost its weights. The tests below pin the three
# properties that make the note trustworthy — it appears on the transition, it
# appears once, and it is never written for an eviction RIPPLE caused itself.
async def test_a_model_the_node_took_away_is_noted_as_external(
        stub_factory, ripple_factory, tmp_path, caplog):
    """The node drops a resident model and RIPPLE was not the one unloading it."""
    a = _one(stub_factory,
             models=[StubModel(id=DEEPSEEK, loaded=True,
                               estimated_size=DEEPSEEK_SIZE, last_access=1.0),
                     StubModel(id=QWEN, estimated_size=QWEN_SIZE)])
    harness = await ripple_factory(_cfg(
        tmp_path, [host_config("A", a.url, node_id=a.state.node_id)]))
    host = harness.host("A")
    assert host.models[DEEPSEEK].loaded is True

    caplog.set_level(logging.WARNING, logger="ripple.hosts")
    a.state.model(DEEPSEEK).loaded = False          # oMLX' prefill guard takes it
    await host.refresh()

    note = host.displaced[DEEPSEEK]
    # `by` is None and the source says where it came from: the model that took
    # it is unknown, and naming one would be a guess.
    assert note["by"] is None and note["source"] == "external"
    assert note["reason"] is None                   # the node said nothing — no sentence is invented

    gone = [r.getMessage() for r in caplog.records
            if r.getMessage().startswith("model_gone")]
    assert len(gone) == 1, gone
    assert DEEPSEEK in gone[0] and "source=external" in gone[0], gone

    # Once per transition, not once per probe: the next tick finds the same
    # absence and must not repeat the line.
    await host.refresh()
    assert len([r for r in caplog.records
                if r.getMessage().startswith("model_gone")]) == 1

    health = await harness.healthz()
    row = host_row(health, "A")
    assert row["displaced"][DEEPSEEK]["source"] == "external"
    entry = next(m for m in health["models"] if m["id"] == DEEPSEEK)["hosts"][0]
    assert entry["loaded"] is False
    assert entry["evicted_by"] is None              # unchanged: no preload did this
    assert entry["gone"]["by"] == "external"
    assert entry["gone"]["source"] == "external"
    assert entry["gone"]["reason"] is None
    # The stamp is the ISO shape the rest of `/healthz` writes: local offset,
    # whole seconds — a page that parses `since` parses this too.
    assert datetime.fromisoformat(entry["gone"]["at"]).tzinfo is not None

    # And the note heals like the preload one: a resident model is not gone.
    a.state.model(DEEPSEEK).loaded = True           # somebody loads it back
    await host.refresh()
    assert host.displaced == {}
    entry = next(m for m in (await harness.healthz())["models"]
                 if m["id"] == DEEPSEEK)["hosts"][0]
    assert entry["loaded"] is True and entry["gone"] is None


async def test_a_model_that_vanishes_from_the_list_is_noted_too(
        stub_factory, ripple_factory, tmp_path):
    """The other half of the transition: not `loaded: false`, simply not there.

    oMLX lists a model it carries cold, so this is rarer — a model deleted or
    renamed under RIPPLE — but the pair of lists says the same thing, and a
    reader that only watched `loaded` would miss it.
    """
    a = _one(stub_factory,
             models=[StubModel(id=DEEPSEEK, loaded=True,
                               estimated_size=DEEPSEEK_SIZE, last_access=1.0),
                     StubModel(id=QWEN, estimated_size=QWEN_SIZE)])
    harness = await ripple_factory(_cfg(
        tmp_path, [host_config("A", a.url, node_id=a.state.node_id)]))
    host = harness.host("A")

    a.state.models = [m for m in a.state.models if m.id != DEEPSEEK]
    await host.refresh()

    assert host.displaced[DEEPSEEK]["source"] == "external"
    assert host.displaced[DEEPSEEK]["by"] is None
    assert DEEPSEEK not in host.models


async def test_a_preload_eviction_is_not_reported_as_external(
        stub_factory, ripple_factory, tmp_path, caplog):
    """The counter-check, and the one that matters: our own load keeps its name.

    `_preload_one` starts the load with `begin_loading(source="preload")` and
    settles what it cost against its forecast (`#119`, `#217`). While that state
    stands the new detector says nothing, so the operator reads the preload as
    the cause and not "the node took it" — a false `external` here would send
    them after the wrong machine on every eviction RIPPLE causes itself.
    """
    a = _one(stub_factory,
             models=[StubModel(id=DEEPSEEK, loaded=True,
                               estimated_size=DEEPSEEK_SIZE, last_access=1.0),
                     StubModel(id=QWEN, estimated_size=QWEN_SIZE)],
             load_simulates=True, evict_on_load={QWEN: [DEEPSEEK]})
    harness = await ripple_factory(_cfg(
        tmp_path, [host_config("A", a.url, node_id=a.state.node_id)], locked=[QWEN]))
    caplog.set_level(logging.WARNING, logger="ripple.hosts")

    await harness.ripple.fleet.await_preloads(timeout=10)
    host = harness.host("A")

    assert host.displaced[DEEPSEEK]["by"] == QWEN
    assert "source" not in host.displaced[DEEPSEEK]  # the preload's own shape, unchanged
    assert not [r for r in caplog.records
                if r.getMessage().startswith("model_gone")], \
        "the preload's own eviction was reported as a foreign one"

    entry = next(m for m in (await harness.healthz())["models"]
                 if m["id"] == DEEPSEEK)["hosts"][0]
    assert entry["evicted_by"] == QWEN
    assert entry["gone"]["source"] == "preload"
    assert entry["gone"]["by"] == QWEN
    assert entry["gone"]["reason"] is None           # `preload` is a token, not a sentence


async def test_a_model_that_goes_cold_during_a_foreign_load_is_noted(
        stub_factory, ripple_factory, tmp_path):
    """The suspended probe still replaces the list — so the pair is read there too.

    While a load runs, `_refresh_once()` ends in `_poll_loading()` and never
    reaches `_read_models()`. That read replaces `self.models` as well, so without
    the same before/after pair a model that went cold *during* the load would be
    invisible: the next `_read_models()` would compare the new list with itself
    and see no transition at all.
    """
    a = _one(stub_factory,
             models=[StubModel(id=DEEPSEEK, loaded=True,
                               estimated_size=DEEPSEEK_SIZE, last_access=1.0),
                     StubModel(id=QWEN, estimated_size=QWEN_SIZE,
                               is_loading=True, loading_started_at=time.time())])
    harness = await ripple_factory(_cfg(
        tmp_path, [host_config("A", a.url, node_id=a.state.node_id)]))
    host = harness.host("A")

    await host.refresh()
    # oMLX reports the load itself: the host is in the loading state, its probes
    # are suspended, and the next tick asks only `/v1/models/status`.
    assert host.loading is not None and host.loading["source"] == "omlx"

    a.state.model(DEEPSEEK).loaded = False           # the load cost it its weights
    await host.refresh()

    assert host.loading is not None                  # the load is still running
    assert host.displaced[DEEPSEEK]["source"] == "external"
    assert host.displaced[DEEPSEEK]["by"] is None


# ---------------------------------------------------------------------------
# A preload does not displace a model that is serving (issue #193, step 6)
# ---------------------------------------------------------------------------
async def test_a_preload_does_not_displace_a_model_that_is_serving(
        stub_factory, ripple_factory, tmp_path, caplog):
    """The only evictable candidate is mid-request: the preload waits its turn.

    A lock may take residency from an idle model; it may not take the stream a
    client is reading. The refusal is a recorded state like the "does not fit"
    one — one attempt, one answer, no retry loop — and the busy model keeps its
    place on the node.
    """
    a = _one(stub_factory,
             models=[StubModel(id=DEEPSEEK, loaded=True,
                               estimated_size=DEEPSEEK_SIZE, last_access=1.0),
                     StubModel(id=BIG, estimated_size=BIG_SIZE)],
             load_simulates=True)
    harness = await ripple_factory(_cfg(
        tmp_path, [host_config("A", a.url, node_id=a.state.node_id)], flap_guard=1))
    host = harness.host("A")

    # A request for DeepSeek is in flight: the phase bookkeeping is what the
    # forecast reads, and it is per (host, model), so the *node* being busy is
    # not the same fact.
    assert host.acquire() is True
    host.begin_phase(DEEPSEEK)
    assert host.model_inflight(DEEPSEEK) == 1
    assert host.model_inflight(BIG) == 0

    # The operator locks a cold model that only fits if DeepSeek goes.
    harness.ripple.policy.set_lock(BIG)
    a.state.health_status = "unhealthy"
    await host.refresh()
    a.state.health_status = "healthy"
    with caplog.at_level(logging.WARNING, logger="ripple.hosts"):
        await host.refresh()
        await harness.ripple.fleet.await_preloads(timeout=10)

    record = host.preloads[BIG]
    assert record["state"] == "failed"
    assert a.state.load_calls == []                  # no load was started
    assert a.state.model(DEEPSEEK).loaded is True    # and nothing was unloaded
    assert host.displaced == {}
    assert "is serving a request" in record["reason"]

    refused = [r.getMessage() for r in caplog.records
               if r.getMessage().startswith("preload_refused")]
    assert len(refused) == 1 and DEEPSEEK in refused[0], refused

    # The same failure reaches `/healthz`, which is where the page reads it.
    row = host_row(await harness.healthz(), "A")
    failed = next(p for p in row["preloads"] if p["model"] == BIG)
    assert failed["state"] == "failed" and failed["reason"] == record["reason"]

    host.end_phase(DEEPSEEK, "pp")
    host.release()


async def test_the_refusal_says_the_model_is_busy(
        stub_factory, ripple_factory, tmp_path):
    """The sentence names the model and the reason, in the shape the other two
    blockers already use: `<model> is serving a request`.

    The operator reads one sentence per failure and has to be able to tell the
    three apart — locked, pinned on the node, serving a request.
    """
    a = _one(stub_factory,
             models=[StubModel(id=DEEPSEEK, loaded=True,
                               estimated_size=DEEPSEEK_SIZE, last_access=1.0),
                     StubModel(id=BIG, estimated_size=BIG_SIZE)],
             load_simulates=True)
    harness = await ripple_factory(_cfg(
        tmp_path, [host_config("A", a.url, node_id=a.state.node_id)], flap_guard=1))
    host = harness.host("A")
    assert host.acquire() is True
    host.begin_phase(DEEPSEEK)

    harness.ripple.policy.set_lock(BIG)
    a.state.health_status = "unhealthy"
    await host.refresh()
    a.state.health_status = "healthy"
    await host.refresh()
    await harness.ripple.fleet.await_preloads(timeout=10)

    reason = host.preloads[BIG]["reason"]
    # One sentence, one blocker, and the blocker is named by id.
    assert reason.count("; ") == 1, reason
    assert reason.endswith(f"{DEEPSEEK} is serving a request"), reason
    assert reason.startswith("does not fit: 400.0 GB needed, ")
    # Not the node-wide counter: the busy model is DeepSeek, and that is what
    # the sentence has to say — `host.inflight` would have refused without a
    # request for DeepSeek ever having run.
    assert host.inflight == 1 and host.model_inflight(DEEPSEEK) == 1

    host.end_phase(DEEPSEEK, "pp")


# ---------------------------------------------------------------------------
# What does not fit fails loudly, once
# ---------------------------------------------------------------------------
async def test_a_model_that_does_not_fit_is_a_recorded_failure(
        stub_factory, ripple_factory, tmp_path):
    """Two 400 GB models on one 512 GB host: the second one cannot be there.

    The failure is a state with a sentence an operator can act on, and the next
    probe tick does not try again — a retry loop against a node that cannot fit
    the model would be a load every interval for ever.
    """
    a = _one(stub_factory,
             models=[StubModel(id=DEEPSEEK, loaded=True, estimated_size=DEEPSEEK_SIZE),
                     StubModel(id=BIG, estimated_size=BIG_SIZE)],
             load_simulates=True)
    harness = await ripple_factory(_cfg(
        tmp_path, [host_config("A", a.url, node_id=a.state.node_id)],
        locked=[DEEPSEEK, BIG]))
    host = harness.host("A")

    await harness.ripple.fleet.await_preloads(timeout=10)

    record = host.preloads[BIG]
    assert record["state"] == "failed"
    assert record["reason"].startswith("does not fit: 400.0 GB needed")
    # The number is what is left for the model after everything evictable is
    # gone — read from the forecast, not from a constant in this test.
    assert " GB free" in record["reason"]
    assert f"{DEEPSEEK} is locked and cannot be evicted" in record["reason"]
    assert a.state.load_calls == []                  # no attempt was made
    assert host.loading is None

    await host.refresh()
    await harness.ripple.fleet.await_preloads(timeout=10)
    assert a.state.load_calls == []                  # and none on the next tick

    row = host_row(await harness.healthz(), "A")
    failed = next(p for p in row["preloads"] if p["model"] == BIG)
    assert failed["state"] == "failed" and failed["reason"] == record["reason"]


async def test_a_load_the_node_refuses_is_a_failure_and_not_a_retry(
        stub_factory, ripple_factory, tmp_path):
    """A 409 from oMLX is the answer, not an invitation to ask again."""
    a = _one(stub_factory,
             models=[StubModel(id=QWEN, estimated_size=QWEN_SIZE, load_fails=True)])
    harness = await ripple_factory(_cfg(
        tmp_path, [host_config("A", a.url, node_id=a.state.node_id)], locked=[QWEN]))
    host = harness.host("A")

    await harness.ripple.fleet.await_preloads(timeout=10)

    assert a.state.load_calls == [QWEN]
    assert host.preloads[QWEN]["state"] == "failed"
    assert "refused" in host.preloads[QWEN]["reason"]
    assert host.loading is None

    await host.refresh()
    await harness.ripple.fleet.await_preloads(timeout=10)
    assert a.state.load_calls == [QWEN]              # one attempt, one answer


# ---------------------------------------------------------------------------
# The gates
# ---------------------------------------------------------------------------
async def test_a_model_that_is_not_locked_is_not_preloaded(
        stub_factory, ripple_factory, tmp_path):
    """Residency is only promised for a locked model — everything else is a
    cold load when a request asks for it, exactly as before."""
    a = _one(stub_factory, models=[StubModel(id=QWEN, estimated_size=QWEN_SIZE)],
             load_simulates=True)
    harness = await ripple_factory(_cfg(
        tmp_path, [host_config("A", a.url, node_id=a.state.node_id)]))

    await harness.ripple.fleet.await_preloads(timeout=10)

    assert a.state.load_calls == []
    assert harness.host("A").preloads == {}


async def test_a_builtin_is_never_preloaded(stub_factory, ripple_factory, tmp_path):
    """A builtin has no weights and is resident without a load (issue #118).

    Even a stale entry in the policy file must not turn it into a load call: the
    `engine_type` the node reports is the source of the truth.
    """
    a = _one(stub_factory, models=[StubModel(id=INFRA, estimated_size=0,
                                             actual_size=0, engine_type="markitdown")],
             load_simulates=True)
    harness = await ripple_factory(_cfg(
        tmp_path, [host_config("A", a.url, node_id=a.state.node_id)], locked=[INFRA]))

    await harness.ripple.fleet.await_preloads(timeout=10)

    assert a.state.load_calls == []
    assert harness.host("A").preloads == {}


async def test_the_allow_list_gates_the_preload(stub_factory, ripple_factory, tmp_path):
    """A node that is not configured for the model does not load it, locked or not."""
    a = _one(stub_factory,
             models=[StubModel(id=QWEN, estimated_size=QWEN_SIZE),
                     StubModel(id="other", estimated_size=QWEN_SIZE)],
             load_simulates=True)
    harness = await ripple_factory(_cfg(
        tmp_path, [host_config("A", a.url, node_id=a.state.node_id, models=["other"])],
        locked=[QWEN]))

    await harness.ripple.fleet.await_preloads(timeout=10)

    assert a.state.load_calls == []


async def test_a_node_that_is_already_loading_is_left_alone(
        stub_factory, ripple_factory, tmp_path):
    """The state machine already covers an external load; a preload on top of it
    would put a second load on a node that is busy loading one model."""
    a = _one(stub_factory, models=[StubModel(id=QWEN, estimated_size=QWEN_SIZE)],
             load_simulates=True)
    a.state.start_load(QWEN)                         # oMLX is already at it
    harness = await ripple_factory(_cfg(
        tmp_path, [host_config("A", a.url, node_id=a.state.node_id)], locked=[QWEN]))
    host = harness.host("A")
    await wait_until(lambda: host.loading is not None, timeout=5)

    await harness.ripple.fleet.await_preloads(timeout=10)

    assert a.state.load_calls == []
    assert host.loading["source"] == "omlx"          # the external load, untouched


# ---------------------------------------------------------------------------
# A pin is a promise too (D4, decided 2026-11-24)
# ---------------------------------------------------------------------------
async def test_a_pinned_model_is_preloaded_like_a_locked_one(
        stub_factory, ripple_factory, tmp_path):
    """`pin` in oMLX means "keep it resident"; RIPPLE delivers it like a lock.

    Pinned in the node's own UI and not locked in RIPPLE: before D4 the model
    stayed cold after a restart although the operator had said it should be
    there. The next healthy transition loads it, and the preload record is the
    same shape a locked one produces.
    """
    a = _one(stub_factory, models=[StubModel(id=QWEN, estimated_size=QWEN_SIZE)],
             load_simulates=True)
    harness = await ripple_factory(_cfg(
        tmp_path, [host_config("A", a.url, node_id=a.state.node_id)], flap_guard=1))
    host = harness.host("A")
    assert a.state.load_calls == []                  # not pinned yet, nothing to do
    assert harness.ripple.policy.locked(QWEN) is False

    # The operator pins it in oMLX — no lock in RIPPLE's policy file.
    a.state.model(QWEN).pinned = True
    a.state.health_status = "unhealthy"
    await host.refresh()
    a.state.health_status = "healthy"
    await host.refresh()
    await harness.ripple.fleet.await_preloads(timeout=10)

    assert a.state.load_calls == [QWEN]
    assert host.preloads[QWEN]["state"] == "loaded"
    assert a.state.model(QWEN).loaded is True

    row = host_row(await harness.healthz(), "A")
    preload = next(p for p in row["preloads"] if p["model"] == QWEN)
    assert preload["state"] == "loaded"


async def test_a_pin_that_cannot_fit_is_one_recorded_failure_not_a_loop(
        stub_factory, ripple_factory, tmp_path, caplog):
    """A pin that does not fit is the locked failure's shape, once per transition.

    Two pinned 400 GB models on one 512 GB host: the second cannot be there.
    Recording it is the answer; retrying on every probe tick would be a load
    attempt every interval for ever. The next healthy transition is the next
    attempt, and that is the only one.
    """
    a = _one(stub_factory,
             models=[StubModel(id=DEEPSEEK, loaded=True, pinned=True,
                               estimated_size=DEEPSEEK_SIZE, last_access=1.0),
                     StubModel(id=BIG, pinned=True, estimated_size=BIG_SIZE)],
             load_simulates=True)
    harness = await ripple_factory(_cfg(
        tmp_path, [host_config("A", a.url, node_id=a.state.node_id)], flap_guard=1))
    host = harness.host("A")

    with caplog.at_level(logging.WARNING, logger="ripple.hosts"):
        await harness.ripple.fleet.await_preloads(timeout=10)

        record = host.preloads[BIG]
        assert record["state"] == "failed"
        assert f"{DEEPSEEK} is pinned on the node" in record["reason"]
        assert a.state.load_calls == []

        def refusals() -> list[str]:
            return [r.getMessage() for r in caplog.records
                    if r.getMessage().startswith("preload_refused")]

        assert len(refusals()) == 1                  # one attempt, one answer

        # A node that stays healthy owes no new pass: no retry, no loop.
        for _ in range(3):
            await host.refresh()
            await harness.ripple.fleet.await_preloads(timeout=10)
        assert len(refusals()) == 1
        assert a.state.load_calls == []
        assert list(host.preloads) == [BIG]          # one entry, not one per tick

        # The next healthy transition is the next (and only) attempt.
        a.state.health_status = "unhealthy"
        await host.refresh()
        a.state.health_status = "healthy"
        await host.refresh()
        await harness.ripple.fleet.await_preloads(timeout=10)
        assert len(refusals()) == 2
        assert host.preloads[BIG]["state"] == "failed"
        assert a.state.load_calls == []


# ---------------------------------------------------------------------------
# One arithmetic: the lock view and the preload agree (issue #126)
# ---------------------------------------------------------------------------
# The page paints the warning state from `GET /admin/models` *before* the click;
# the preload refuses the load at the next healthy transition. Both have to read
# the same answer, so the view carries `feasible`/`feasible_reason`/`feasible_host`
# (model) and `fits`/`fit_reason` (host) from `preload_forecast` itself. These
# tests re-derive the verdict from the forecast, so a second arithmetic — or a
# paraphrase of the sentence — fails here.
ADMIN = bearer("test-admin-key")
GLM = "GLM-5.2-oQ4"
GLM_SIZE = 418_100_000_000


def _admin_cfg(tmp_path, hosts, *, locked=()):
    """`_cfg` plus the admin key `GET /admin/models` requires."""
    cfg = _cfg(tmp_path, hosts, locked=locked)
    cfg.auth = AuthConfig(enabled=True, keys_file=str(tmp_path / "keys.yaml"),
                          admin_key="test-admin-key")
    return cfg


def _crowded(stub_factory, *, deepseek_loaded: bool):
    """One node holding DeepSeek (or not) and listing GLM, which needs 418.1 GB.

    The M5's pair: 422.5 GB resident against a 487.7 GB ceiling, so GLM cannot
    be there as long as the locked DeepSeek stays.
    """
    return _one(stub_factory,
                models=[StubModel(id=DEEPSEEK, loaded=deepseek_loaded,
                                  estimated_size=DEEPSEEK_SIZE),
                        StubModel(id=GLM, estimated_size=GLM_SIZE)])


async def test_the_lock_view_and_the_preload_read_one_arithmetic(
        stub_factory, ripple_factory, tmp_path):
    """`feasible is False` ⟺ every offering host has a reason — one payload.

    Both nodes hold the locked DeepSeek and are asked for GLM, so both refuse.
    The view's sentence is the preload's own, and the preload's recorded failure
    carries the identical string: the padlock state and the load cannot
    disagree about the same fleet.
    """
    a = _crowded(stub_factory, deepseek_loaded=True)
    b = _crowded(stub_factory, deepseek_loaded=True)
    harness = await ripple_factory(_admin_cfg(
        tmp_path, [host_config("A", a.url, node_id=a.state.node_id),
                   host_config("B", b.url, node_id=b.state.node_id)],
        locked=[DEEPSEEK, GLM]))

    # The preload runs at the healthy transition and records the refusal.
    await harness.ripple.fleet.await_preloads(timeout=10)
    recorded = harness.host("A").preloads[GLM]
    assert recorded["state"] == "failed" and recorded["reason"]

    body = (await harness.client.get("/admin/models", headers=ADMIN)).json()
    row = next(r for r in body["models"] if r["id"] == GLM)
    cells = {c["host"]: c for c in row["hosts"]}
    offering = sorted(name for name, cell in cells.items() if cell["offered"])
    reasons = {name: harness.host(name).preload_forecast(GLM)[1]
               for name in offering}

    # The right-hand side, read from the forecast and nothing else: every host
    # that offers the model refuses it.
    assert offering == ["A", "B"]
    assert all(reason is not None for reason in reasons.values())
    # ... and that is exactly `feasible: false`.
    assert row["feasible"] is False
    first = offering[0]
    assert row["feasible_host"] == first
    assert row["feasible_reason"] == reasons[first]
    # Verbatim: the same string the preload recorded for this model.
    assert row["feasible_reason"] == recorded["reason"]
    assert row["feasible_reason"].startswith("does not fit: 418.1 GB needed")
    # Per host, the same sentence that host would refuse with.
    for name in offering:
        assert cells[name]["fits"] is False
        assert cells[name]["fit_reason"] == reasons[name]

    # The other direction on a second payload: a node with room can hold it (it
    # would evict an unlocked model), so the verdict is `true` and no warning
    # sentence is produced.
    (tmp_path / "roomy").mkdir()
    idle = "Idle-50B-oQ4"
    roomy_stub = _one(stub_factory,
                      models=[StubModel(id=idle, loaded=True,
                                        estimated_size=50_000_000_000),
                              StubModel(id=GLM, estimated_size=GLM_SIZE)])
    roomy = await ripple_factory(_admin_cfg(
        tmp_path / "roomy", [host_config("C", roomy_stub.url,
                                         node_id=roomy_stub.state.node_id)]))
    assert roomy.host("C").preload_forecast(GLM) == ([idle], None)
    row = next(r for r in (await roomy.client.get("/admin/models",
                                                 headers=ADMIN)).json()["models"]
               if r["id"] == GLM)
    offering = sorted(cell["host"] for cell in row["hosts"] if cell["offered"])
    reasons = {name: roomy.host(name).preload_forecast(GLM)[1] for name in offering}
    assert not all(reason is not None for reason in reasons.values())
    assert row["feasible"] is True
    assert row["feasible_reason"] is None and row["feasible_host"] is None
    cell = next(c for c in row["hosts"] if c["host"] == "C")
    assert cell["fits"] is True and cell["fit_reason"] is None


# ---------------------------------------------------------------------------
# One engine, one forecast — and the state that is not a yes (issue #251)
# ---------------------------------------------------------------------------
# oMLX lists every warm profile row (`X:agent`, `X:think-1m`, …) as its own
# loaded model carrying the base engine's *full* `estimated_size` and naming the
# engine in `source_model_id`. Summing rows prices one engine once per profile —
# the double count #195 removed from the measured sum and from
# `residency_tier()`, still in this forecast until #251. `preload_forecast()`
# and `loadable()` are two projections of one arithmetic
# (`HostRuntime._forecast`), so every case here asserts both.
PROFILE = "DeepSeek-V4.1-Flash-1017-oQ4e"
AGENT = f"{PROFILE}:agent"
SMALL = "Small-20B-oQ4"
SMALL_SIZE = 20_000_000_000
OTHER = "Other-100B-oQ4"
OTHER_SIZE = 100_000_000_000
IDLE = "Idle-50B-oQ4"
IDLE_SIZE = 50_000_000_000


def _profile_node(stub_factory, *, extra=()):
    """One node holding the engine *and* two warm profiles of it.

    Every row carries the engine's full 422.5 GB, as oMLX reports it: the rows
    add up to 1267.5 GB while the node holds 422.5 GB.
    """
    return _one(stub_factory, models=[
        StubModel(id=PROFILE, loaded=True, estimated_size=DEEPSEEK_SIZE,
                  last_access=100.0),
        StubModel(id=AGENT, loaded=True, estimated_size=DEEPSEEK_SIZE,
                  source_model_id=PROFILE),
        StubModel(id=f"{PROFILE}:think-1m", loaded=True,
                  estimated_size=DEEPSEEK_SIZE, source_model_id=PROFILE),
        *extra])


async def test_a_warm_profile_row_is_not_priced_again(stub_factory, ripple_factory,
                                                     tmp_path):
    """Three rows, one engine: the forecast adds the engine once (#195, #251).

    422.5 GB resident plus a 20 GB model is 442.5 GB against a 463.3 GB target,
    so the load fits. A row sum would ask for 1287.5 GB and refuse a load the
    node can hold — the defect this test would report before #251.
    """
    a = _profile_node(stub_factory, extra=[StubModel(id=SMALL,
                                                     estimated_size=SMALL_SIZE)])
    harness = await ripple_factory(_cfg(tmp_path, [
        host_config("A", a.url, node_id=a.state.node_id)]))
    host = harness.host("A")

    # Not "does not fit" — the engine is counted once, and one copy is 422.5 GB.
    assert host.preload_forecast(SMALL) == ([], None)
    assert host.loadable(SMALL) is True


async def test_two_engines_are_still_summed(stub_factory, ripple_factory, tmp_path):
    """The grouping must not flatten the fleet into one engine.

    422.5 + 100 + 20 = 542.5 GB against a 463.3 GB target: the coldest engine
    has to go, so the load does not fit *as the node is* — `loadable()` is
    `False` and the tuple still names what it would displace.
    """
    a = _profile_node(stub_factory, extra=[
        StubModel(id=OTHER, loaded=True, estimated_size=OTHER_SIZE,
                  last_access=0.0),
        StubModel(id=SMALL, estimated_size=SMALL_SIZE)])
    harness = await ripple_factory(_cfg(tmp_path, [
        host_config("A", a.url, node_id=a.state.node_id)]))
    host = harness.host("A")

    assert host.loadable(SMALL) is False
    assert host.preload_forecast(SMALL) == ([OTHER], None)


async def test_a_load_that_needs_an_eviction_is_not_loadable(
        stub_factory, ripple_factory, tmp_path):
    """`loadable()` asks "does it fit as it is", not "can room be made".

    100 + 418.1 = 518.1 GB: evicting the idle 100 GB engine makes it fit, and
    the preload says so — but the question `loadable()` answers is whether the
    load costs a resident model its residency, and here it does.
    """
    a = _one(stub_factory, models=[
        StubModel(id=OTHER, loaded=True, estimated_size=OTHER_SIZE),
        StubModel(id=GLM, estimated_size=GLM_SIZE)])
    harness = await ripple_factory(_cfg(tmp_path, [
        host_config("A", a.url, node_id=a.state.node_id)]))
    host = harness.host("A")

    assert host.preload_forecast(GLM) == ([OTHER], None)
    assert host.loadable(GLM) is False


async def test_a_profile_of_a_warm_engine_displaces_nothing(stub_factory,
                                                           ripple_factory,
                                                           tmp_path):
    """Asking for `X:agent` while `X` is warm costs no bytes, so it evicts none.

    The node is already over the target here (422.5 + 50 = 472.5 GB) — the case
    where a row sum answers "evict the engine you are about to use". A profile
    borrows its engine's memory (`adds_bytes`, `ripple/placement.py:184`), so
    the forecast is empty and `loadable()` is `True`.
    """
    a = _one(stub_factory, models=[
        StubModel(id=PROFILE, loaded=True, estimated_size=DEEPSEEK_SIZE,
                  last_access=100.0),
        StubModel(id=IDLE, loaded=True, estimated_size=IDLE_SIZE),
        StubModel(id=AGENT, estimated_size=DEEPSEEK_SIZE,
                  source_model_id=PROFILE)])
    harness = await ripple_factory(_cfg(tmp_path, [
        host_config("A", a.url, node_id=a.state.node_id)]))
    host = harness.host("A")

    assert host.preload_forecast(AGENT) == ([], None)
    assert host.loadable(AGENT) is True


async def test_no_forecast_is_unknown_and_not_yes(stub_factory, ripple_factory,
                                                  tmp_path):
    """Guard off and no size: `loadable()` is `None`, the tuple stays `([], None)`.

    `docs/routing-state.md:107` — guard off means the question is unanswered,
    not yes. The preload path must keep reading "the node decides" (a sentence
    here would refuse every load on a guardless node), so `preload_forecast()`
    keeps its collapse and only `loadable()` reports the difference.
    """
    unsized = _one(stub_factory, models=[
        StubModel(id=PROFILE, loaded=True, estimated_size=DEEPSEEK_SIZE),
        StubModel(id=SMALL)])                 # no `estimated_size` at all
    sized = _one(stub_factory, models=[
        StubModel(id=PROFILE, loaded=True, estimated_size=DEEPSEEK_SIZE),
        StubModel(id=SMALL, estimated_size=SMALL_SIZE)])
    sized.state.final_ceiling = 0              # the node reports no ceiling
    (tmp_path / "unsized").mkdir()
    (tmp_path / "guardless").mkdir()
    unsized_harness = await ripple_factory(_cfg(tmp_path / "unsized", [
        host_config("A", unsized.url, node_id=unsized.state.node_id)]))
    guardless = await ripple_factory(_cfg(tmp_path / "guardless", [
        host_config("A", sized.url, node_id=sized.state.node_id)]))

    assert unsized_harness.host("A").loadable(SMALL) is None
    assert unsized_harness.host("A").preload_forecast(SMALL) == ([], None)

    assert guardless.host("A").guard_enabled is False
    assert guardless.host("A").loadable(SMALL) is None
    assert guardless.host("A").preload_forecast(SMALL) == ([], None)


# ---------------------------------------------------------------------------
# The page
# ---------------------------------------------------------------------------
def test_the_page_shows_a_failed_preload_and_a_displacement():
    """The failure has to reach the operator, not just `/healthz`.

    String level, like `tests/test_dashboard_loading.py`: the page is
    hand-written JavaScript with no build step, so the honest unit is "does the
    page carry the behaviour" — and the sentences live in the catalogs.
    """
    static = pathlib.Path(__file__).resolve().parent.parent / "ripple" / "static"
    js = (static / "dashboard.js").read_text(encoding="utf-8")
    assert "preloadLine(x)" in js
    assert "x.preloads" in js and "x.evicted_by" in js
    assert "preload-fail" in (static / "dashboard.css").read_text(encoding="utf-8")
    for code in ("en", "de"):
        cat = json.loads((static / "i18n" / f"{code}.json").read_text(encoding="utf-8"))
        assert "{model}" in cat["fleet.preload_failed"]
        assert "{reason}" in cat["fleet.preload_failed"]
        assert "{list}" in cat["fleet.preload_displaced"]
        assert "{model}" in cat["models.evicted_by"]
