"""The two load keys, derived from the ledger instead of typed by hand.

`docs/load-keys.md` says what the keys are; `ripple/estimator.py` computes them.
This file pins the properties that make the number honest, because each of them
is a way to get a plausible-looking rate that is wrong:

* **a quantile, not a sum** — a busy node's `prefill_seconds` contains its own
  queue, so a sum prices the node that does more work *down*. Measured over a
  day: sum 2.25 : 1 against p90 2.14 : 1 between the two nodes;
* **no value without a sample** — a pair with three usable minutes keeps the
  weight's share instead of a number invented from three minutes, which is what
  keeps the placement from starving a node it just declared slow;
* **per (node, model)** — a model switch must not carry the old model's rate for
  a day, so the ledger counts the pair and the estimator reads the pair;
* **the operator wins** — a hand-set rate is never overwritten by a computed
  one, and a restart must not turn the estimator's own value into the
  operator's;
* **an embedding has no prefill time of its own** — the backend answers tokens
  and no `prompt_eval_duration`, and 17.8 M tokens against 0.0 seconds is a
  division by zero waiting to happen. The proxy knows both ends of the request,
  so the runtime becomes the prefill time.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
import yaml

from ripple.config import (AuthConfig, FleetConfig, ReplicationConfig,
                           apply_overlay, load_key_source_key, load_overlay,
                           save_overlay)
from ripple.estimator import (LoadKeyEstimator, MIN_TOKENS_PP, minute_rates,
                              percentile, rate_from_rows)
from ripple.host_stats import HostStats
from ripple.proxy import Ripple

from tests.support import (chat_body, host_config, keyed_config, make_config,
                           stub_model_loaded)

EMB = "BGE-M3-embedding"
RER = "Qwen3-Reranker-4B-mxfp8"
CHAT = "m1"
NOW = 1_766_000_000.0


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _stats(*names: str) -> HostStats:
    """A ledger with no file: the estimator reads buckets, not the disk."""
    return HostStats(list(names), persist=False)


def _work(stats: HostStats, host: str, model: str, *, at: float,
          prompt: int, prefill: float, completion: int = 0,
          generation: float = 0.0, cached: int | None = None) -> None:
    """One answered request, charged to the node, the model and the pair.

    Both durations are always present: `work_delta` counts a response that
    carries only one of them as `requests_without_usage` and splits nothing, so
    a helper that left `generation_duration` out would test the wrong path.

    `cached` (issue #285) states how much of the prompt the node served from its
    prefix cache, in the shape oMLX sends it
    (`usage.prompt_tokens_details.cached_tokens`). `None` leaves the field out
    entirely — the ledger row then states nothing, which is what a minute
    written before the counter existed looks like too. The estimator skips such
    a row (#289); only `proxy.cold_pp_tps`, reading a live observation, calls it
    cold.
    """
    usage: dict = {"prompt_tokens": prompt,
                   "completion_tokens": completion,
                   "prompt_eval_duration": prefill,
                   "generation_duration": generation}
    if cached is not None:
        usage["prompt_tokens_details"] = {"cached_tokens": cached}
    stats.record(host, usage=usage, client_seconds=prefill + generation,
                 model=model, at=at)


def _minutes(stats: HostStats, host: str, model: str, *, rate: float,
             tokens: int = 4000, count: int = 10, now: float = NOW,
             completion: int = 0, tg_rate: float = 0.0,
             cached: int | None = 0) -> None:
    """`count` minutes of work at `rate` tok/s of prefill on one pair.

    One request per minute, `tokens` prompt tokens: the minute rate is exactly
    `rate`, which is what makes the expected share a number and not a range.

    `cached` defaults to a stated `0` (issue #289): a minute the estimator may
    price as a cold prefill has to state its cache counter, and a fixture that
    left it out would now be no sample at all. Pass `None` for a minute written
    before the counter existed.
    """
    for i in range(count):
        _work(stats, host, model, at=now - (i + 1) * 60,
              prompt=tokens, prefill=tokens / rate,
              completion=completion,
              generation=(completion / tg_rate) if (completion and tg_rate) else 0.0,
              cached=cached)


def _cfg(tmp_path: Path, hosts: list, **estimator: object):
    """A config whose estimator has the thresholds the test needs."""
    cfg = make_config(hosts)
    cfg.fleet = FleetConfig(file=str(tmp_path / "runtime.yaml"), persist=True)
    for key, value in estimator.items():
        setattr(cfg.placement.estimator, key, value)
    return cfg


def _apply(cfg, calls: list[dict]):
    """A stand-in for `Ripple.set_load_keys` that writes into the config.

    The same two effects the real setter has — the rate under `model_rates` and
    the mark in `rate_source` — because `target_share` and `load_key_source`
    read exactly those. The real setter is exercised in the end-to-end tests
    below and in `tests/test_load_keys.py`.
    """
    def apply(name, *, pp_tps=None, tg_tps=None, model=None,
              persist=False, auto=True):
        calls.append({"name": name, "model": model, "pp_tps": pp_tps,
                      "tg_tps": tg_tps, "persist": persist, "auto": auto})
        host = cfg.host(name)
        entry = host.model_rates.setdefault(model, {}) if model else None
        for field, value in (("pp_tps", pp_tps), ("tg_tps", tg_tps)):
            if value is None:
                continue
            if entry is None:
                setattr(host, field, value)
            else:
                entry[field] = value
            currency = "pp" if field == "pp_tps" else "tg"
            key = load_key_source_key(currency, model)
            if auto:
                host.rate_source[key] = "estimated"
            else:
                host.rate_source.pop(key, None)
    return apply


def _two_hosts():
    return [host_config("alpha", "http://127.0.0.1:9", weight=3),
            host_config("beta", "http://127.0.0.1:9", weight=2)]


# ---------------------------------------------------------------------------
# the arithmetic
# ---------------------------------------------------------------------------
def test_the_quantile_is_the_interpolating_one():
    """p90 of ten values is the 8.1-th, not the 9th: no off-by-one surprise."""
    assert percentile([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 0.9) == pytest.approx(9.1)
    assert percentile([5.0], 0.9) == 5.0
    assert percentile([1, 10], 0.5) == pytest.approx(5.5)


def test_a_minute_without_seconds_or_without_tokens_is_not_a_sample():
    """12 tokens in a minute says nothing; 0 s of prefill would divide by zero."""
    rows = [{"prompt_tokens": 12, "prefill_seconds": 0.01},
            {"prompt_tokens": 4000, "prefill_seconds": 0.0},
            {"prompt_tokens": 4000, "prefill_seconds": 0.4}]
    assert minute_rates(rows, tokens="prompt_tokens", seconds="prefill_seconds",
                        min_tokens=MIN_TOKENS_PP) == [pytest.approx(10_000.0)]


def test_a_rate_needs_the_minimum_number_of_minutes():
    """Three minutes of traffic is not a capacity measurement — it is nothing."""
    rows = [{"prompt_tokens": 4000, "prefill_seconds": 0.4}] * 3
    rate, minutes = rate_from_rows(rows, tokens="prompt_tokens",
                                   seconds="prefill_seconds",
                                   min_tokens=MIN_TOKENS_PP, quantile=0.9,
                                   min_minutes=5)
    assert rate is None and minutes == 3


# ---------------------------------------------------------------------------
# the two shares
# ---------------------------------------------------------------------------
def test_four_times_the_rate_is_an_eighty_twenty_share(tmp_path):
    """Two nodes, one four times faster: 80 / 20, and the weight is untouched."""
    cfg = _cfg(tmp_path, _two_hosts())
    stats = _stats("alpha", "beta")
    _minutes(stats, "alpha", EMB, rate=10_000.0)
    _minutes(stats, "beta", EMB, rate=2_500.0)
    calls: list[dict] = []

    report = LoadKeyEstimator(stats, cfg).run(apply=_apply(cfg, calls), now=NOW)

    assert report["written"] == 2
    assert stats.host("alpha").models_m[EMB]
    m5 = cfg.host("alpha")
    assert m5.model_rates[EMB]["pp_tps"] == pytest.approx(10_000.0, rel=1e-6)
    assert cfg.target_share(m5, "pp", EMB) == pytest.approx(0.8, abs=1e-6)
    assert cfg.target_share(cfg.host("beta"), "pp", EMB) == pytest.approx(0.2, abs=1e-6)
    # the slot key is the weight, always
    assert cfg.target_share(m5) == pytest.approx(0.6)


def test_a_stalled_node_is_read_at_its_least_stalled_minutes(tmp_path):
    """A queue inside `prefill_seconds` prices the busy node down — p90 does not.

    Six of ten minutes are stalled (4 s for 4 000 tokens = 1 000 tok/s), four
    are clean (0.4 s = 10 000 tok/s). The sum over the window reads 1 562 tok/s;
    the quantile reads the capability.
    """
    cfg = _cfg(tmp_path, _two_hosts())
    stats = _stats("alpha", "beta")
    for i in range(10):
        stalled = i < 6
        _work(stats, "alpha", EMB, at=NOW - (i + 1) * 60, prompt=4000,
              prefill=4.0 if stalled else 0.4)
    rows = stats.host("alpha").model_minutes(EMB, start=NOW - 3600, end=NOW)
    summed = sum(r["prompt_tokens"] for r in rows) / sum(r["prefill_seconds"] for r in rows)
    quantile, minutes = rate_from_rows(rows, tokens="prompt_tokens",
                                       seconds="prefill_seconds",
                                       min_tokens=MIN_TOKENS_PP, quantile=0.9,
                                       min_minutes=5)

    assert minutes == 10
    assert summed == pytest.approx(40_000 / 25.6)          # 1 562.5 tok/s
    assert quantile == pytest.approx(10_000.0)             # the clean minutes
    assert quantile > summed


def test_too_few_minutes_leaves_the_weight_in_charge(tmp_path):
    """Three minutes: no value, no write, and the node keeps its weight share."""
    cfg = _cfg(tmp_path, _two_hosts())
    stats = _stats("alpha", "beta")
    _minutes(stats, "alpha", EMB, rate=10_000.0, count=3)
    _minutes(stats, "beta", EMB, rate=2_500.0, count=10)
    calls: list[dict] = []

    report = LoadKeyEstimator(stats, cfg).run(apply=_apply(cfg, calls), now=NOW)

    assert [c["name"] for c in calls] == ["beta"]
    assert cfg.host("alpha").model_rates == {}
    # one measured node of two is the weights again (60 / 40), by `_split_share`
    assert cfg.target_share(cfg.host("alpha"), "pp", EMB) == pytest.approx(0.6)
    # and the report says *why* there is no value: three minutes, five needed
    assert report["entries"][EMB]["alpha"]["pp"] == {
        "rate": None, "minutes": 3, "source": None}
    assert report["skipped"]["no_sample"] >= 1


def test_a_rate_of_zero_is_never_written(tmp_path):
    """A minute whose tokens all cost no seconds is skipped, not divided."""
    cfg = _cfg(tmp_path, _two_hosts())
    stats = _stats("alpha")
    for i in range(6):
        _work(stats, "alpha", EMB, at=NOW - (i + 1) * 60, prompt=4000,
              prefill=0.0)
    calls: list[dict] = []

    LoadKeyEstimator(stats, cfg).run(apply=_apply(cfg, calls), now=NOW)

    assert calls == []
    assert cfg.host("alpha").model_rates == {}


# ---------------------------------------------------------------------------
# per (node, model)
# ---------------------------------------------------------------------------
def test_an_old_model_does_not_colour_a_new_ones_rate(tmp_path):
    """Model X's work is a different engine and a different batch: own number.

    X was measured an hour ago at 10 000 tok/s, Y just now at 2 500. A reader
    that mixed the node's tokens would land between the two and be right for
    neither.
    """
    cfg = _cfg(tmp_path, _two_hosts())
    stats = _stats("alpha", "beta")
    _minutes(stats, "alpha", "old-embed", rate=10_000.0, now=NOW - 3600)
    _minutes(stats, "alpha", EMB, rate=2_500.0, now=NOW)
    _minutes(stats, "beta", EMB, rate=2_500.0, now=NOW)
    _minutes(stats, "beta", "old-embed", rate=2_500.0, now=NOW - 3600)
    calls: list[dict] = []

    LoadKeyEstimator(stats, cfg).run(apply=_apply(cfg, calls), now=NOW)

    m5 = cfg.host("alpha")
    assert m5.model_rates["old-embed"]["pp_tps"] == pytest.approx(10_000.0)
    assert m5.model_rates[EMB]["pp_tps"] == pytest.approx(2_500.0)


def test_the_pair_adds_up_to_the_node(tmp_path):
    """The (node, model) map is charged from the node's own delta, not beside it."""
    stats = _stats("alpha")
    _work(stats, "alpha", EMB, at=NOW, prompt=1000, prefill=0.1)
    _work(stats, "alpha", CHAT, at=NOW, prompt=500, prefill=0.05,
          completion=100, generation=2.0)

    row = stats.host("alpha")
    assert row.prompt_tokens == 1500
    assert sum(m["prompt_tokens"] for m in row.models_m[EMB].values()) == 1000
    assert sum(m["prompt_tokens"] for m in row.models_m[CHAT].values()) == 500
    # the cumulative row, the bucket map and the pair agree on the request
    assert row.buckets_m[int(NOW) // 60]["prompt_tokens"] == 1500
    assert row.model_minutes(EMB, start=NOW - 60, end=NOW)[0]["requests"] == 1


# ---------------------------------------------------------------------------
# the operator wins
# ---------------------------------------------------------------------------
def test_an_operator_rate_is_not_overwritten(tmp_path):
    """A hand-set value is `operator` and the estimator leaves it alone."""
    cfg = _cfg(tmp_path, _two_hosts())
    stats = _stats("alpha", "beta")
    _minutes(stats, "alpha", EMB, rate=10_000.0)
    _minutes(stats, "beta", EMB, rate=2_500.0)
    m5 = cfg.host("alpha")
    # what an admin POST without `auto` does: the value, and no mark
    m5.model_rates[EMB] = {"pp_tps": 7_000.0}
    calls: list[dict] = []

    report = LoadKeyEstimator(stats, cfg).run(apply=_apply(cfg, calls), now=NOW)

    assert m5.model_rates[EMB]["pp_tps"] == 7_000.0
    assert [c["name"] for c in calls] == ["beta"]
    assert report["skipped"]["operator"] == 1
    assert cfg.load_key_source(m5, "pp", EMB) == "operator"
    assert report["entries"][EMB]["alpha"]["pp"]["source"] == "operator"


def test_a_value_marked_estimated_is_replaced(tmp_path):
    """The estimator's own number is its own to move — that is the whole point."""
    cfg = _cfg(tmp_path, _two_hosts())
    stats = _stats("alpha", "beta")
    _minutes(stats, "alpha", EMB, rate=10_000.0)
    _minutes(stats, "beta", EMB, rate=2_500.0)
    m5 = cfg.host("alpha")
    m5.model_rates[EMB] = {"pp_tps": 7_000.0}
    m5.rate_source[load_key_source_key("pp", EMB)] = "estimated"
    calls: list[dict] = []

    LoadKeyEstimator(stats, cfg).run(apply=_apply(cfg, calls), now=NOW)

    assert m5.model_rates[EMB]["pp_tps"] == pytest.approx(10_000.0)
    assert cfg.load_key_source(m5, "pp", EMB) == "estimated"


def test_an_unchanged_rate_is_not_rewritten(tmp_path):
    """The same number every five minutes is churn, not a measurement."""
    cfg = _cfg(tmp_path, _two_hosts())
    stats = _stats("alpha", "beta")
    _minutes(stats, "alpha", EMB, rate=10_000.0)
    _minutes(stats, "beta", EMB, rate=2_500.0)
    calls: list[dict] = []
    estimator = LoadKeyEstimator(stats, cfg)

    estimator.run(apply=_apply(cfg, calls), now=NOW)
    calls.clear()
    report = estimator.run(apply=_apply(cfg, calls), now=NOW + 300)

    assert calls == []
    assert report["skipped"]["unchanged"] == 2


# ---------------------------------------------------------------------------
# the overlay: who wrote it, across a restart
# ---------------------------------------------------------------------------
def test_the_mark_survives_a_restart_and_an_operator_write_clears_it(tmp_path):
    """`source: estimated` in the file; a later operator POST removes the mark."""
    cfg = _cfg(tmp_path, _two_hosts())
    overlay = load_overlay(tmp_path / "runtime.yaml")
    overlay.set_load_keys("alpha", model=EMB, auto=True,
                          pp_tps=10_668.0, tg_tps=51.2)
    overlay.set_load_keys("beta", model=EMB, pp_tps=2_721.0)
    save_overlay(overlay)

    raw = yaml.safe_load((tmp_path / "runtime.yaml").read_text(encoding="utf-8"))
    assert raw["load_keys"]["alpha"]["models"][EMB]["source"] == {
        "pp_tps": "estimated", "tg_tps": "estimated"}
    # an operator write carries no mark at all — the file keeps its old shape
    assert "source" not in raw["load_keys"]["beta"]["models"][EMB]

    fresh = _cfg(tmp_path, _two_hosts())
    assert apply_overlay(fresh, load_overlay(tmp_path / "runtime.yaml")) == []
    m5, m3 = fresh.host("alpha"), fresh.host("beta")
    assert m5.model_rates[EMB]["pp_tps"] == 10_668.0
    assert fresh.load_key_source(m5, "pp", EMB) == "estimated"
    assert fresh.load_key_source(m3, "pp", EMB) == "operator"


def test_an_operator_write_takes_a_rate_back_from_the_estimator(tmp_path):
    """The same overlay entry, written by hand: the estimator stops owning it."""
    cfg = _cfg(tmp_path, _two_hosts())
    overlay = load_overlay(tmp_path / "runtime.yaml")
    overlay.set_load_keys("alpha", model=EMB, auto=True, pp_tps=10_668.0)
    overlay.set_load_keys("alpha", model=EMB, pp_tps=9_000.0)

    assert overlay.load_keys["alpha"]["models"][EMB]["pp_tps"] == 9_000.0
    assert "source" not in overlay.load_keys["alpha"]["models"][EMB]


# ---------------------------------------------------------------------------
# an old file, and an old model
# ---------------------------------------------------------------------------
def test_a_ledger_without_the_pair_section_loads_and_says_nothing(tmp_path, caplog):
    """A `host_stats.json` from before this section is not a finding.

    It loads, the pair is empty, no warning is logged and the estimator has
    nothing to say — the next request starts the bucketing.
    """
    path = tmp_path / "host_stats.json"
    path.write_text(json.dumps({
        "version": 1, "started_at": NOW - 600, "reset_at": None,
        "sampled_seconds": 600.0,
        "hosts": [{"name": "alpha", "requests": 4, "prompt_tokens": 8000,
                   "prefill_seconds": 1.0, "buckets_m": {"1": {"requests": 4}}}],
    }), encoding="utf-8")
    cfg = _cfg(tmp_path, _two_hosts())
    # `persist` is what decides whether `load()` reads at all — a ledger built
    # with `persist=False` is the in-memory one, not "a file that is not
    # written". The test is about reading an old file.
    stats = HostStats(["alpha"], path=path, persist=True)

    with caplog.at_level("INFO"):
        stats.load()

    assert [r for r in caplog.records if r.levelname in ("WARNING", "ERROR")] == []
    row = stats.host("alpha")
    assert row.prompt_tokens == 8000 and row.models_m == {}
    calls: list[dict] = []
    LoadKeyEstimator(stats, cfg).run(apply=_apply(cfg, calls), now=NOW)
    assert calls == []


def test_the_pair_survives_a_restart(tmp_path):
    """Written, read back, pruned with the row — one map per (node, model)."""
    path = tmp_path / "host_stats.json"
    stats = HostStats(["alpha"], path=path, persist=True)
    _work(stats, "alpha", EMB, at=NOW, prompt=1000, prefill=0.1)
    stats.flush(force=True, now=NOW)

    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["hosts"][0]["models_m"][EMB][str(int(NOW) // 60)]["prompt_tokens"] == 1000

    again = HostStats(["alpha"], path=path, persist=True)
    again.load()
    assert again.host("alpha").model_minutes(EMB, start=NOW - 60, end=NOW)


# ---------------------------------------------------------------------------
# the embedding: no prefill time reported, the clock is the prefill
# ---------------------------------------------------------------------------
def _embedding_cfg(tmp_path, stub_factory, **estimator):
    stub = stub_factory(models=[stub_model_loaded(EMB, model_type="embedding")],
                        # `cached_tokens: 0` is stated (issue #289): a minute the
                        # estimator prices as a cold prefill has to carry the
                        # counter, and this backend serves no cache.
                        embeddings_usage={"prompt_tokens": 56, "total_tokens": 56,
                                          "cached_tokens": 0},
                        delay=0.05)
    # Auth off, like every request test in `tests/test_host_stats.py`: the call
    # under test is the ledger's, not the key's.
    cfg = make_config([host_config("alpha", stub.url, node_id=stub.state.node_id,
                                   weight=1)])
    cfg.auth = AuthConfig(enabled=False, keys_file=str(tmp_path / "keys.yaml"),
                          admin_key="test-admin-key")
    cfg.fleet = FleetConfig(file=str(tmp_path / "runtime.yaml"), persist=False)
    for key, value in estimator.items():
        setattr(cfg.placement.estimator, key, value)
    return cfg


async def test_an_embedding_without_a_prefill_time_is_timed_by_the_proxy(
        tmp_path, stub_factory, ripple_factory):
    """The backend answers tokens and no duration: the runtime is the prefill.

    17.8 M embedding tokens stood against 0.0 prefill seconds, and the prefill
    rate derived from that pair is a division by zero. The proxy knows when the
    request left and when the last byte came back, and an embedding is pure
    prefill — so that interval is the prefill time, and the rate is a rate.
    """
    cfg = _embedding_cfg(tmp_path, stub_factory, min_minutes=1)
    harness = await ripple_factory(cfg)

    # Five embeddings in the same minute, each answered with the real shape:
    # 56 tokens, no `prompt_eval_duration`. 280 tokens is over the estimator's
    # per-minute minimum, so the minute is a sample.
    for i in range(5):
        resp = await harness.client.post(
            "/v1/embeddings",
            json={"model": EMB, "input": [f"doc {i}-{j}" for j in range(10)]})
        assert resp.status_code == 200, resp.text

    row = harness.ripple.host_stats.host("alpha")
    slots = row.models_m[EMB]
    minute = slots[max(slots)]
    assert minute["prompt_tokens"] == 280
    assert minute["prefill_seconds"] > 0.0            # the runtime, not zero
    assert minute["generation_seconds"] == 0.0        # no decode at all
    assert row.requests_without_usage == 0            # the split is known now

    calls: list[dict] = []
    report = harness.ripple.estimator.run(apply=_apply(cfg, calls), now=time.time())
    rate = cfg.host("alpha").model_rates[EMB]["pp_tps"]
    assert 0.0 < rate < 1e6                            # plausible, finite
    assert report["written"] == 1
    # and the ledger's own minute rate agrees with what was written
    assert rate == pytest.approx(280 / minute["prefill_seconds"], rel=1e-6)


async def test_a_chat_turn_without_durations_stays_unsplit(tmp_path, stub_factory,
                                                           ripple_factory):
    """The fallback is for prefill-only work: a chat turn's missing split is unknown."""
    stub = stub_factory(models=[stub_model_loaded(CHAT)])
    cfg = make_config([host_config("alpha", stub.url, node_id=stub.state.node_id)])
    cfg.auth = AuthConfig(enabled=False, keys_file=str(tmp_path / "keys.yaml"),
                          admin_key="test-admin-key")
    cfg.fleet = FleetConfig(file=str(tmp_path / "runtime.yaml"), persist=False)
    harness = await ripple_factory(cfg)

    await harness.ok(chat_body(CHAT, "hi", turns=1))

    row = harness.ripple.host_stats.host("alpha")
    assert row.requests_without_usage >= 1
    assert row.prefill_seconds == 0.0 and row.generation_seconds == 0.0


# ---------------------------------------------------------------------------
# the reranker: oMLX answers only `total_tokens`, and a rerank is pure prefill
# ---------------------------------------------------------------------------
def _rerank_cfg(tmp_path, stub_factory, **estimator):
    stub = stub_factory(models=[stub_model_loaded(RER, model_type="reranker")],
                        rerank_usage={"total_tokens": 164},
                        delay=0.05)
    cfg = make_config([host_config("alpha", stub.url, node_id=stub.state.node_id,
                                   weight=1)])
    cfg.auth = AuthConfig(enabled=False, keys_file=str(tmp_path / "keys.yaml"),
                          admin_key="test-admin-key")
    cfg.fleet = FleetConfig(file=str(tmp_path / "runtime.yaml"), persist=False)
    for key, value in estimator.items():
        setattr(cfg.placement.estimator, key, value)
    return cfg


async def test_a_rerank_with_only_total_tokens_is_priced_as_pure_prefill(
        tmp_path, stub_factory, ripple_factory):
    """oMLX 0.8.x answers a rerank with `{"total_tokens": 164}` and nothing else.

    A rerank is one forward pass over query and documents — no decode. For a
    prefill-only utility call the total is the prompt, the wall clock is the
    prefill and the split is known: the reranker accumulates minutes like an
    embedding, and the estimator can write a `pp_tps` with `source: estimated`.
    """
    cfg = _rerank_cfg(tmp_path, stub_factory, min_minutes=1)
    harness = await ripple_factory(cfg)

    for i in range(5):
        resp = await harness.client.post(
            "/v1/rerank",
            json={"model": RER, "query": f"q{i}",
                  "documents": [f"doc {j}" for j in range(10)]})
        assert resp.status_code == 200, resp.text

    row = harness.ripple.host_stats.host("alpha")
    slots = row.models_m[RER]
    minute = slots[max(slots)]
    assert minute["prompt_tokens"] == 5 * 164
    assert minute["prefill_seconds"] > 0.0
    assert minute["generation_seconds"] == 0.0
    assert row.requests_without_usage == 0

    calls: list[dict] = []
    report = harness.ripple.estimator.run(apply=_apply(cfg, calls), now=time.time())
    rate = cfg.host("alpha").model_rates[RER]["pp_tps"]
    assert 0.0 < rate < 1e6
    assert report["written"] == 1
    assert rate == pytest.approx(5 * 164 / minute["prefill_seconds"], rel=1e-6)


async def test_a_chat_turn_with_only_total_tokens_stays_without_usage(
        tmp_path, stub_factory, ripple_factory):
    """Unknown is not a guess: a chat turn's total is not a prompt count."""
    stub = stub_factory(models=[stub_model_loaded(CHAT)],
                        chat_usage={"total_tokens": 164})
    cfg = make_config([host_config("alpha", stub.url, node_id=stub.state.node_id)])
    cfg.auth = AuthConfig(enabled=False, keys_file=str(tmp_path / "keys.yaml"),
                          admin_key="test-admin-key")
    cfg.fleet = FleetConfig(file=str(tmp_path / "runtime.yaml"), persist=False)
    harness = await ripple_factory(cfg)

    await harness.ok(chat_body(CHAT, "hi", turns=1))

    row = harness.ripple.host_stats.host("alpha")
    assert row.requests_without_usage == 1
    assert row.prompt_tokens == 0
    assert row.prefill_seconds == 0.0 and row.generation_seconds == 0.0


async def test_an_embedding_with_prompt_tokens_keeps_its_own_number(
        tmp_path, stub_factory, ripple_factory):
    """The total fallback fills a missing prompt count, never overrides one."""
    stub = stub_factory(models=[stub_model_loaded(EMB, model_type="embedding")],
                        embeddings_usage={"prompt_tokens": 56, "total_tokens": 99},
                        delay=0.01)
    cfg = make_config([host_config("alpha", stub.url, node_id=stub.state.node_id)])
    cfg.auth = AuthConfig(enabled=False, keys_file=str(tmp_path / "keys.yaml"),
                          admin_key="test-admin-key")
    cfg.fleet = FleetConfig(file=str(tmp_path / "runtime.yaml"), persist=False)
    harness = await ripple_factory(cfg)

    resp = await harness.client.post(
        "/v1/embeddings", json={"model": EMB, "input": ["doc"]})
    assert resp.status_code == 200, resp.text

    row = harness.ripple.host_stats.host("alpha")
    slots = row.models_m[EMB]
    minute = slots[max(slots)]
    assert minute["prompt_tokens"] == 56
    assert minute["prefill_seconds"] > 0.0
    assert row.requests_without_usage == 0


def test_prefill_from_clock_fills_total_tokens_on_a_copy():
    """The node's answer is not mutated; the chat path is left alone."""
    usage = {"total_tokens": 164}
    filled = Ripple._prefill_from_clock(usage, 250.0, True)
    assert filled == {"total_tokens": 164, "prompt_tokens": 164,
                      "prompt_eval_duration": 0.25, "generation_duration": 0.0}
    assert usage == {"total_tokens": 164}
    assert Ripple._prefill_from_clock({"total_tokens": 164}, 250.0, False) \
        == {"total_tokens": 164}


# ---------------------------------------------------------------------------
# the periodic call
# ---------------------------------------------------------------------------
class _StubEstimator:
    """A stand-in that records how the tick called it."""

    def __init__(self, *, due: bool = True) -> None:
        self.is_due = due
        self.runs: list[dict] = []
        self.last: dict = {}
        self.last_run_at = None
        self.last_write_at = None

    def due(self, now=None):
        return self.is_due

    def run(self, *, apply, now=None):
        self.runs.append({"now": now})
        apply("alpha", model=EMB, pp_tps=4242.0, persist=False, auto=True)
        return {"written": 1, "entries": {}}


async def test_the_ledger_tick_runs_the_estimator_through_set_load_keys(
        tmp_path, stub_factory, ripple_factory):
    """The existing periodic loop calls the estimator, and the rate lands.

    No new task and no button: `_sample_hosts` is the tick the ledger already
    runs, and the estimator hangs off it on its own interval.
    """
    stub = stub_factory(models=[stub_model_loaded(EMB, model_type="embedding")])
    cfg = keyed_config([host_config("alpha", stub.url, node_id=stub.state.node_id)],
                       str(tmp_path / "keys.yaml"))
    cfg.fleet = FleetConfig(file=str(tmp_path / "runtime.yaml"), persist=False)
    harness = await ripple_factory(cfg)
    stub_estimator = _StubEstimator()
    harness.ripple.estimator = stub_estimator

    await harness.ripple._sample_hosts()

    assert len(stub_estimator.runs) == 1
    m5 = cfg.host("alpha")
    assert m5.model_rates[EMB]["pp_tps"] == 4242.0
    assert cfg.load_key_source(m5, "pp", EMB) == "estimated"


async def test_the_tick_skips_the_estimator_when_it_is_not_due(
        tmp_path, stub_factory, ripple_factory):
    """A probe tick is seconds, the estimator's interval is minutes."""
    stub = stub_factory(models=[stub_model_loaded(EMB, model_type="embedding")])
    cfg = keyed_config([host_config("alpha", stub.url, node_id=stub.state.node_id)],
                       str(tmp_path / "keys.yaml"))
    cfg.fleet = FleetConfig(file=str(tmp_path / "runtime.yaml"), persist=False)
    harness = await ripple_factory(cfg)
    harness.ripple.estimator = _StubEstimator(due=False)

    await harness.ripple._sample_hosts()

    assert harness.ripple.estimator.runs == []


# ---------------------------------------------------------------------------
# /healthz
# ---------------------------------------------------------------------------
async def test_healthz_says_who_wrote_each_rate_and_how_thin_the_sample_is(
        tmp_path, stub_factory, ripple_factory):
    """The source, the minutes and the last run — a silent estimator is visible.

    End to end, with the real estimator: six minutes of work land in the
    ledger, one ledger tick derives the rate through `set_load_keys`, and
    `/healthz` says who wrote it and how many minutes it rests on.
    """
    stub = stub_factory(models=[stub_model_loaded(EMB, model_type="embedding")])
    cfg = keyed_config([host_config("alpha", stub.url, node_id=stub.state.node_id)],
                       str(tmp_path / "keys.yaml"))
    cfg.fleet = FleetConfig(file=str(tmp_path / "runtime.yaml"), persist=False)
    cfg.replication = ReplicationConfig(admin_key="omlx-admin-key")
    harness = await ripple_factory(cfg)
    stats = harness.ripple.host_stats
    now = time.time()
    for i in range(6):
        _work(stats, "alpha", EMB, at=now - (i + 1) * 60, prompt=4000,
              prefill=0.4, cached=0)

    await harness.ripple._sample_hosts()

    health = await harness.healthz()
    keys = health["threads"]["load_keys"]
    assert keys["estimates"][EMB]["alpha"]["pp"]["source"] == "estimated"
    assert keys["estimates"][EMB]["alpha"]["pp"]["minutes"] == 6
    assert keys["estimates"][EMB]["alpha"]["pp"]["rate"] == pytest.approx(10_000.0)
    assert keys["source"][EMB]["pp"]["alpha"] == "estimated"
    assert keys["models"][EMB]["pp"]["alpha"] == pytest.approx(10_000.0)
    assert keys["estimator"]["last_run_at"] == pytest.approx(now, abs=5)
    assert keys["estimator"]["enabled"] is True
    # The first run after a start always writes the file: a rate that only ever
    # lived in memory is gone at the next restart.
    assert keys["estimator"]["last_write_at"] is not None


# --- Fähigkeit statt Warteschlange (13.12.2026) ----------------------------
#
# `prefill_seconds` für eine Einbettung ist die Laufzeit des Requests: das
# Backend meldet für `/v1/embeddings` keine Zeiten, der Proxy nimmt die Uhr —
# und die Uhr enthält oMLX' eigene Warteschlange. Gemessen mit vier Clients:
# 3.830 tok/s aus der Laufzeit, 11.475 aus der Uhr der Minute, 11.324 allein
# gemessen. Deshalb zählt bei reinen Prefill-Minuten (Prompt-Token, keine
# Completion-Token) der größere der beiden Werte.
#
# Die Phasenzähler taugen dafür nicht: oMLX meldet Einbettungsarbeit als
# `decode`, `prefill` bleibt in jeder Einbettungs-Minute 0,0.

from types import SimpleNamespace  # noqa: E402


def _minute(tokens, seconds, completion=0):
    return {"slot": 100, "prompt_tokens": tokens, "prefill_seconds": seconds,
            "completion_tokens": completion}


def test_a_queued_embedding_minute_reports_throughput_not_queue():
    """660.000 Token in einer Minute, vier Requests gleichzeitig, 250 s
    Laufzeitensumme: die Fähigkeit ist 11.000, nicht 2.640."""
    rates = minute_rates([_minute(660_000, 250.0)], tokens="prompt_tokens",
                         seconds="prefill_seconds", min_tokens=256)
    assert rates == [11_000.0]


def test_an_idle_embedding_minute_keeps_the_request_rate():
    """Ein Request, 6 s Arbeit in der Minute: die Laufzeit ist die Wahrheit,
    der Durchsatz der Minute wäre 40-mal zu klein."""
    rates = minute_rates([_minute(66_000, 6.0)], tokens="prompt_tokens",
                         seconds="prefill_seconds", min_tokens=256)
    assert rates == [11_000.0]


def test_a_chat_minute_keeps_the_backend_timings():
    """Ein Chat meldet seine Prefill-Zeit selbst; sie enthält keine Warteschlange
    und wird nicht gegen die Uhr der Minute getauscht."""
    rates = minute_rates([_minute(4_000, 1.0, completion=500)],
                         tokens="prompt_tokens", seconds="prefill_seconds",
                         min_tokens=256)
    assert rates == [4_000.0]


def test_a_minute_below_the_token_floor_is_no_sample():
    assert minute_rates([_minute(100, 1.0)], tokens="prompt_tokens",
                        seconds="prefill_seconds", min_tokens=256) == []


# --- eine kranke Minute ist kein Kapazitätswechsel --------------------------
def test_one_sick_window_does_not_reallocate_the_cluster(tmp_path):
    """beta lieferte 279,9 statt 11.651 tok/s — ein Aussetzer, kein Wechsel.

    Ohne Bremse wären daraus 97,6 % : 2,4 % geworden: der Knoten bekäme fast
    keine Anfragen mehr, also auch keine neuen Stichproben, und käme aus dieser
    Ecke nicht heraus. Höchstens Halbieren je Lauf, und der gemessene Wert
    bleibt sichtbar.
    """
    cfg = _cfg(tmp_path, _two_hosts())
    stats = _stats("alpha", "beta")
    _minutes(stats, "alpha", EMB, rate=10_000.0)
    _minutes(stats, "beta", EMB, rate=8_000.0)
    calls: list[dict] = []
    LoadKeyEstimator(stats, cfg).run(apply=_apply(cfg, calls), now=NOW)
    assert cfg.host("beta").model_rates[EMB]["pp_tps"] == pytest.approx(8_000.0)

    sick = _stats("alpha", "beta")
    _minutes(sick, "alpha", EMB, rate=10_000.0)
    _minutes(sick, "beta", EMB, rate=200.0)
    report = LoadKeyEstimator(sick, cfg).run(apply=_apply(cfg, calls), now=NOW + 300)

    entry = report["entries"][EMB]["beta"]["pp"]
    assert entry["rate"] == pytest.approx(4_000.0)      # halbiert, nicht /40
    assert entry["measured"] == pytest.approx(200.0)    # was wirklich gemessen wurde
    assert report["limited"] == 1
    assert cfg.target_share(cfg.host("beta"), "pp", EMB) == pytest.approx(
        4_000.0 / 14_000.0, rel=1e-6)


# --- ein Cache-Treffer ist keine Kapazität (issue #285) ---------------------
#
# oMLX meldet `prompt_tokens` vollständig, `prompt_eval_duration` aber nur für
# den ungecachten Rest. Eine Minute mit Prefix-Treffern teilt also den ganzen
# Prompt durch einen Bruchteil seiner Prefill-Zeit: der echte Ledger-Eintrag
# vom 14.12.2026 (514 111 Token, 1,52 s) las 338 000 tok/s, der Knoten schafft
# 3 900. Nur eine kalte Minute misst die Maschine — dieselbe Regel, die
# `proxy.cold_pp_tps` schon für den Rebind-Preis benutzt (`host_stats.
# is_cold_prompt`).


def test_a_warm_minute_does_not_move_the_prefill_rate(tmp_path):
    """Five cache-hit minutes beside five cold ones: the key comes from the cold.

    The warm minutes are the measured defect (514 111 prompt tokens against
    1.52 s of prefill = 338 000 tok/s on a node that does 3 900). If one of
    them reached the quantile the written rate would be two orders of magnitude
    too high; the cold minutes alone read exactly 3 900.
    """
    cfg = _cfg(tmp_path, _two_hosts())
    stats = _stats("alpha", "beta")
    _minutes(stats, "beta", EMB, rate=2_500.0)
    for i in range(5):
        _work(stats, "alpha", EMB, at=NOW - (i + 1) * 60, prompt=514_111,
              prefill=1.52, completion=1026, generation=20.0, cached=514_000)
    for i in range(5):
        _work(stats, "alpha", EMB, at=NOW - (i + 6) * 60, prompt=4_000,
              prefill=4_000 / 3_900.0, cached=0)
    calls: list[dict] = []

    report = LoadKeyEstimator(stats, cfg).run(apply=_apply(cfg, calls), now=NOW)

    m5 = cfg.host("alpha")
    assert m5.model_rates[EMB]["pp_tps"] == pytest.approx(3_900.0)
    # and the report says how thin the sample is: five cold minutes of ten
    assert report["entries"][EMB]["alpha"]["pp"]["minutes"] == 5


def test_a_cold_minute_is_the_sample(tmp_path):
    """A cold minute does carry: one of them is a measurement of the machine.

    `min_minutes=1` so a single minute is enough — the point is not the count
    but that a prompt the node evaluated in full is read at all.
    """
    cfg = _cfg(tmp_path, _two_hosts(), min_minutes=1)
    stats = _stats("alpha")
    _work(stats, "alpha", EMB, at=NOW - 60, prompt=4_000,
          prefill=4_000 / 10_000.0, cached=0)
    calls: list[dict] = []

    LoadKeyEstimator(stats, cfg).run(apply=_apply(cfg, calls), now=NOW)

    m5 = cfg.host("alpha")
    assert m5.model_rates[EMB]["pp_tps"] == pytest.approx(10_000.0)
    assert cfg.load_key_source(m5, "pp", EMB) == "estimated"


def test_a_chat_minute_without_cached_tokens_is_no_sample(tmp_path):
    """Ein Chat-Ledger-Eintrag ohne `cached_tokens` ist keine kalte Stichprobe (#289).

    The row is what `~/.ripple/host_stats.json` holds for every chat minute
    written before #285: prompt tokens, completion tokens, prefill seconds, no
    cache counter. Read as cold — which is what `is_cold_prompt` answers for an
    absent field, correctly, for the live path — it prices the machine at
    10 000 tok/s from a minute nobody measured. The estimator must skip it and
    say `no_sample`. A pure-prefill minute is the exception (#298, see below).
    """
    cfg = _cfg(tmp_path, _two_hosts(), min_minutes=1)
    stats = _stats("alpha")
    _work(stats, "alpha", CHAT, at=NOW - 60, prompt=4_000,
          prefill=4_000 / 10_000.0, completion=16, generation=1.0)  # no `cached=`
    calls: list[dict] = []

    report = LoadKeyEstimator(stats, cfg).run(apply=_apply(cfg, calls), now=NOW)

    assert calls == []
    assert cfg.host("alpha").model_rates == {}
    # pp and tg: the minute measured no prefill sample and no decode at all
    assert report["skipped"]["no_sample"] == 2
    assert report["entries"] == {}


def test_a_pure_prefill_minute_without_cached_tokens_is_a_sample(tmp_path):
    """Eine reine Prefill-Minute ohne `cached_tokens` misst die Maschine (#298).

    An embedding or rerank endpoint reports no cache counters at all: its
    minute row has prompt tokens and prefill seconds, no `cached_tokens` and no
    `completion_tokens`. The field cannot exist there, so its absence means
    "this endpoint reports no cache" — cold, as `is_cold_prompt` reads it for
    the live path. The estimator prices the minute instead of dropping it.
    """
    cfg = _cfg(tmp_path, _two_hosts(), min_minutes=1)
    stats = _stats("alpha")
    _work(stats, "alpha", EMB, at=NOW - 60, prompt=4_000,
          prefill=4_000 / 10_000.0)          # pure prefill, no `cached=`
    calls: list[dict] = []

    LoadKeyEstimator(stats, cfg).run(apply=_apply(cfg, calls), now=NOW)

    m5 = cfg.host("alpha")
    assert m5.model_rates[EMB]["pp_tps"] == pytest.approx(10_000.0)
    assert cfg.load_key_source(m5, "pp", EMB) == "estimated"


def test_a_pure_prefill_row_without_the_field_is_cold_and_a_chat_row_is_not():
    """The filter itself: absent `cached_tokens` is cold only for pure prefill.

    A row shaped like a real embedding minute (no `cached_tokens`, no
    `completion_tokens`) yields a rate; the same row with completion tokens is
    a chat minute predating the counter and yields nothing. A stated cache hit
    still yields nothing, pure prefill or not (#285 unchanged).
    """
    pure = {"prompt_tokens": 4000, "prefill_seconds": 0.4, "requests": 1}
    assert minute_rates([pure], tokens="prompt_tokens",
                        seconds="prefill_seconds", min_tokens=MIN_TOKENS_PP,
                        cold_only=True) == [pytest.approx(10_000.0)]
    chat = dict(pure, completion_tokens=100)
    assert minute_rates([chat], tokens="prompt_tokens",
                        seconds="prefill_seconds", min_tokens=MIN_TOKENS_PP,
                        cold_only=True) == []
    warm = dict(pure, cached_tokens=4000)
    assert minute_rates([warm], tokens="prompt_tokens",
                        seconds="prefill_seconds", min_tokens=MIN_TOKENS_PP,
                        cold_only=True) == []


def test_a_stated_zero_cached_tokens_is_the_sample(tmp_path):
    """`cached_tokens: 0` ist eine Aussage: der Knoten hat den Prompt selbst
    gerechnet, also misst diese Minute die Maschine (#289).

    The counterpart of the test above, and the reason the rule is `"cached_tokens"
    in row` and not `row.get("cached_tokens")`: a stated zero is a measurement, an
    absent field is not.
    """
    cfg = _cfg(tmp_path, _two_hosts(), min_minutes=1)
    stats = _stats("alpha")
    _work(stats, "alpha", EMB, at=NOW - 60, prompt=4_000,
          prefill=4_000 / 10_000.0, cached=0)
    calls: list[dict] = []

    LoadKeyEstimator(stats, cfg).run(apply=_apply(cfg, calls), now=NOW)

    m5 = cfg.host("alpha")
    assert m5.model_rates[EMB]["pp_tps"] == pytest.approx(10_000.0)
    assert cfg.load_key_source(m5, "pp", EMB) == "estimated"


def test_old_minutes_do_not_price_the_new_cold_ones(tmp_path):
    """Der Live-Ledger nach dem Neustart: 117 alte Minuten, zwei neue kalte.

    Measured right after #285 on the real ledger: M5 had 117 usable minutes, all
    of them without `cached_tokens`, and a p90 of 260 489 tok/s. The two new cold
    minutes read 3 900 and must be the only samples — `minutes` says 2, not 10.
    """
    cfg = _cfg(tmp_path, _two_hosts(), min_minutes=2)
    stats = _stats("alpha")
    for i in range(8):
        # chat minutes written before the counter: completion tokens present,
        # so they are not the pure-prefill case #298 exempts
        _work(stats, "alpha", EMB, at=NOW - (i + 3) * 60, prompt=514_111,
              prefill=1.52, completion=1026, generation=20.0, cached=None)
    for i in range(2):
        _work(stats, "alpha", EMB, at=NOW - (i + 1) * 60, prompt=4_000,
              prefill=4_000 / 3_900.0, cached=0)
    calls: list[dict] = []

    report = LoadKeyEstimator(stats, cfg).run(apply=_apply(cfg, calls), now=NOW)

    entry = report["entries"][EMB]["alpha"]["pp"]
    assert entry["rate"] == pytest.approx(3_900.0)
    assert entry["minutes"] == 2


def test_a_pair_with_only_warm_minutes_keeps_no_value(tmp_path):
    """`no_sample` is the normal answer — and no rate is invented to fill it.

    Most traffic on this fleet shares a long system prompt, so a pair can go
    hours without a cold minute. Nothing is written then: the pair keeps the
    operator's value or none, and placement falls back to `hosts[].pp_tps` or
    the weight. A value filled in from the cache-hit minutes would be the
    265 804.83 tok/s the estimator persisted on M5.
    """
    cfg = _cfg(tmp_path, _two_hosts())
    stats = _stats("alpha")
    for i in range(8):
        _work(stats, "alpha", EMB, at=NOW - (i + 1) * 60, prompt=514_111,
              prefill=1.52, cached=514_000)
    calls: list[dict] = []

    report = LoadKeyEstimator(stats, cfg).run(apply=_apply(cfg, calls), now=NOW)

    assert calls == []
    assert cfg.host("alpha").model_rates == {}
    # pp and tg: no minute measured anything the estimator may price
    assert report["skipped"]["no_sample"] == 2
    assert report["entries"] == {}


def test_the_cache_rule_has_one_definition():
    """The two numbers live in `host_stats` and the proxy imports them.

    A second copy with its own numbers is how the rebind price and the load key
    would start disagreeing about which minutes measured the machine.
    """
    from ripple import host_stats, proxy

    assert proxy.COLD_PP_CACHE_RATIO is host_stats.COLD_PP_CACHE_RATIO
    assert proxy.COLD_PP_MIN_TOKENS is host_stats.COLD_PP_MIN_TOKENS
