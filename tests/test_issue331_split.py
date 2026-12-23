"""The honest split line — `/healthz → threads.split` (issue #331).

Step 1 of #146, without the equal-time fixed point: the binding policy is the
per-model `tg` target share (`Config.target_share(host, "tg", model)`), not a
60:40 slogan, and the fixed point mixed bound threads with in-flight streams
and rested on curves that are not trustworthy yet (#330). So this block shows
only numbers that exist, each with its source, and `null` — never `0` — where
one is absent:

    {model, n_active, target: {host: {share, source}}, weight_share,
     actual_share, work: {host: {generation_seconds, completion_tokens}},
     tg_tps, tg_age_s, warm_ttft_s}
"""

from __future__ import annotations

import time

import pytest

from ripple.config import FleetConfig

from tests.support import (chat_body, host_config, make_config, prompt_for,
                           stub_model_loaded)

CHAT = "m1"

SPLIT_KEYS = {"model", "n_active", "target", "weight_share", "actual_share",
              "work", "tg_tps", "tg_age_s", "warm_ttft_s"}


def _fleet(stub_factory):
    """Two nodes, weights 3 : 2 — the 60 : 40 quotient without a rate."""
    a = stub_factory(models=[stub_model_loaded(CHAT)])
    b = stub_factory(models=[stub_model_loaded(CHAT)])
    return [
        host_config("A", a.url, node_id=a.state.node_id, weight=3),
        host_config("B", b.url, node_id=b.state.node_id, weight=2),
    ]


def _cfg(tmp_path, hosts):
    """The runtime overlay in `tmp_path`; the load keys are set in-process."""
    cfg = make_config(hosts)
    cfg.fleet = FleetConfig(file=str(tmp_path / "runtime.yaml"), persist=True)
    return cfg


async def _open_threads(harness, count: int) -> None:
    for i in range(count):
        await harness.ok(chat_body(CHAT, prompt_for(i), turns=2))


def _set(harness, name: str, **body) -> None:
    """Set a load key on the live config — the call the admin endpoint makes."""
    harness.ripple.set_load_keys(name, persist=False, **body)


async def test_split_shape_and_the_weight_quotient_without_a_rate(
        stub_factory, ripple_factory, tmp_path):
    """No rate: the target *is* the weight quotient, and says so.

    Five threads on a 3 : 2 fleet land 3 : 2 (AS-1); with no load key the
    target share is `weight / total_weight` — `source: "weight"`, never a
    measured word — and the block carries exactly the agreed keys.
    """
    harness = await ripple_factory(_cfg(tmp_path, _fleet(stub_factory)))
    await _open_threads(harness, 5)

    health = await harness.healthz()
    split = health["threads"]["split"]

    assert set(split) == SPLIT_KEYS
    assert split["model"] == CHAT
    assert split["n_active"] == 5
    assert split["target"] == {
        "A": {"share": 0.6, "source": "weight"},
        "B": {"share": 0.4, "source": "weight"},
    }
    assert split["weight_share"] == {"A": 0.6, "B": 0.4}
    assert split["actual_share"] == {"A": 0.6, "B": 0.4}
    # the same table `threads.model_share` serves — one answer, not two
    assert split["actual_share"] == health["threads"]["model_share"][CHAT]
    # every host is a key of every table, so a page never has to guess
    for table in ("weight_share", "actual_share", "work", "tg_tps",
                  "tg_age_s", "warm_ttft_s"):
        assert set(split[table]) == {"A", "B"}, table


async def test_the_target_is_the_model_tg_share_with_its_source(
        stub_factory, ripple_factory, tmp_path):
    """A calibrated per-model decode rate replaces the weight quotient.

    `target_share(host, "tg", model)` is what placement binds to. Equal rates
    on both nodes read 50 : 50 against weights of 60 : 40, and the source is
    the `load_keys.source` mark the report carries — `calibration` here, the
    prefill tour's author.
    """
    harness = await ripple_factory(_cfg(tmp_path, _fleet(stub_factory)))
    _set(harness, "A", tg_tps=50.0, model=CHAT, source="calibration")
    _set(harness, "B", tg_tps=50.0, model=CHAT, source="calibration")
    await _open_threads(harness, 5)

    split = (await harness.healthz())["threads"]["split"]

    assert split["target"] == {
        "A": {"share": 0.5, "source": "calibration"},
        "B": {"share": 0.5, "source": "calibration"},
    }
    assert split["weight_share"] == {"A": 0.6, "B": 0.4}      # the static wish
    assert split["actual_share"] == {"A": 0.6, "B": 0.4}      # where the slots are
    assert split["target"]["A"]["share"] != split["weight_share"]["A"]


async def test_a_node_level_rate_names_its_source_too(
        stub_factory, ripple_factory, tmp_path):
    """A model without its own rate falls back to the node's — `estimated`.

    The precedence is `Config.load_key_rate`'s: the model's own rate first,
    then the node's. The source follows the same order, and here the node-level
    rate is the estimator's (`source: "estimated"`).
    """
    harness = await ripple_factory(_cfg(tmp_path, _fleet(stub_factory)))
    _set(harness, "A", tg_tps=80.0, source="estimated")
    _set(harness, "B", tg_tps=20.0, source="estimated")
    await _open_threads(harness, 5)

    split = (await harness.healthz())["threads"]["split"]

    assert split["target"] == {
        "A": {"share": 0.8, "source": "estimated"},
        "B": {"share": 0.2, "source": "estimated"},
    }


async def test_null_where_a_number_is_absent_and_a_stale_rate_is_gated(
        stub_factory, ripple_factory, tmp_path):
    """`null` is not `0`: a missing metric, a stale EMA, a missing warm minute.

    `tg_tps` is the EMA of *completed* requests; it is dropped once its
    `measured_at` is older than 60 s, and the age stays readable in `tg_age_s`.
    A pair with no warm minute has no TTFT. A host the ledger has no row for
    has no work numbers. And with no bound thread at all the whole block is
    `None` — 0 / 0 is not a split.
    """
    harness = await ripple_factory(_cfg(tmp_path, _fleet(stub_factory)))
    await _open_threads(harness, 5)
    fleet = harness.ripple.fleet
    # No metric at all on A, a stale EMA on B (two minutes old).
    fleet.get("A").metrics.pop(CHAT, None)
    fleet.get("B").metrics[CHAT] = {"tg_tps": 17.5, "tg_samples": 100,
                                    "measured_at": time.time() - 120.0}
    # The ledger has no row for B any more.
    harness.ripple.host_stats.forget_host("B")

    split = (await harness.healthz())["threads"]["split"]

    assert split["tg_tps"] == {"A": None, "B": None}
    assert split["tg_age_s"]["A"] is None
    assert split["tg_age_s"]["B"] == pytest.approx(120.0, abs=2.0)
    assert split["warm_ttft_s"] == {"A": None, "B": None}
    assert split["work"]["B"] == {"generation_seconds": None,
                                  "completion_tokens": None}
    # A's row exists in the ledger — zeros are real counts, not a placeholder
    assert isinstance(split["work"]["A"]["completion_tokens"], int)
    assert isinstance(split["work"]["A"]["generation_seconds"], float)


async def test_a_fresh_ema_and_a_warm_minute_are_read(
        stub_factory, ripple_factory, tmp_path):
    """The two live numbers: a fresh `tg_tps` with its age, and `warm_pp`."""
    harness = await ripple_factory(_cfg(tmp_path, _fleet(stub_factory)))
    await _open_threads(harness, 5)
    harness.ripple.fleet.get("A").metrics[CHAT] = {
        "tg_tps": 43.5, "tg_samples": 12, "measured_at": time.time() - 8.0}
    # One warm minute on B: 4 540 prompt tokens, 4 538 from the prefix cache.
    harness.ripple.host_stats.record(
        "B", usage={"prompt_tokens": 4540, "completion_tokens": 16,
                    "prompt_eval_duration": 0.11, "generation_duration": 0.3,
                    "prompt_tokens_details": {"cached_tokens": 4538}},
        client_seconds=0.41, model=CHAT)

    health = await harness.healthz()
    split = health["threads"]["split"]

    assert split["tg_tps"]["A"] == 43.5
    assert split["tg_tps"]["B"] is None
    assert split["tg_age_s"]["A"] == pytest.approx(8.0, abs=2.0)
    assert split["warm_ttft_s"]["A"] is None
    # the same number `threads.warm_pp` serves — the minute's mean latency,
    # nothing recomputed here
    warm = health["threads"]["warm_pp"][CHAT]["B"]["ttft_s"]
    assert warm > 0
    assert split["warm_ttft_s"]["B"] == warm


async def test_no_bound_thread_means_no_split_line(stub_factory,
                                                   ripple_factory, tmp_path):
    """No thread → `threads.split` is `None` (and the page draws no line)."""
    harness = await ripple_factory(_cfg(tmp_path, _fleet(stub_factory)))

    health = await harness.healthz()

    assert health["threads"]["active"] == 0
    assert health["threads"]["split"] is None
