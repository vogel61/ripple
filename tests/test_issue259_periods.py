"""One block, one period (issue #259): the three load tables answer one span.

Before this, the per-node and per-key tables read the cumulative ledger while
the per-model table read a 900 s in-memory series. The operator compared them in
the same block: 9 087 requests / 1 180 103 501 tokens per key against 7 requests
/ 213 777 tokens per model. So the per-model counters became a ledger row like
the other two, every row got two sparse bucket maps beside its cumulative
counters, and `GET /healthz?period=` chooses one span for all three tables:
15m, 24h, 7d, 30d, or `reset` (the cumulative numbers, still the default).

The tests here hold the ledger to the properties the block relies on:

* the three tables add up to the same request count in **every** period — that
  is the comparison that exposed the defect;
* one request lands in exactly one minute slot and one hour slot, and both
  survive a save/load round trip;
* a reset zeroes the counters *and* the buckets and persists at once;
* pruning drops old slots but never a cumulative counter;
* a file written before the buckets existed still loads and starts bucketing;
* an unknown period is a 400, and the default is `reset` with today's numbers.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from ripple.host_stats import (DEFAULT_PERIOD, MINUTE, PERIODS, PERIOD_RESET,
                               HostStats, period_seconds)

from tests.support import StubModel, chat_body, host_config, make_config

MODEL = "m1"

# A fixed instant, so the buckets are asserted, not inferred: 2023-11-14
# 22:13:20 UTC. Everything below is relative to it.
T0 = 1_700_000_000.0

OMLX_USAGE = {
    "prompt_tokens": 46, "completion_tokens": 16, "prompt_eval_duration": 0.39,
    "generation_duration": 0.3,
}


def _ledger(tmp_path: Path, *, name: str = "hs.json") -> HostStats:
    return HostStats(["A", "B"], path=tmp_path / name, flush_seconds=0.0)


def _totals(snapshot: dict) -> tuple[int, int, int]:
    return (sum(row["requests"] for row in snapshot["models"]),
            snapshot["models_total"]["requests"],
            snapshot["keys_total"]["requests"])


# ---------------------------------------------------------------------------
# The one comparison the block exists for
# ---------------------------------------------------------------------------
def test_the_three_tables_add_up_in_every_period():
    """`sum(models) == models_total == keys_total` for all five periods.

    This is the exact comparison the operator made and that failed: the model
    table was reading a different span. Now one request is one row in each of
    the three tables and the three totals must agree — in a 15-minute window,
    a 30-day one, and the cumulative default.
    """
    ledger = HostStats(["A", "B"])
    for index, (moment, key, model) in enumerate((
            (T0 - 10, "alice", "chat"), (T0 - 100, "alice", "chat"),
            (T0 - 500, "hermes", "embed"), (T0 - 800, None, "chat"),
            (T0 - 2_000, "hermes", "chat"), (T0 - 90_000, "alice", "embed"),
            (T0 - 3 * 86_400, "alice", "chat"))):
        ledger.record("A", usage=OMLX_USAGE, client_seconds=0.5,
                      ok=index != 1, key_name=key, model=model, at=moment)

    for period in list(PERIODS) + [PERIOD_RESET]:
        snapshot = ledger.snapshot(now=T0, period=period)
        assert snapshot["period"] == period
        # The three tables agree with each other first — that is the defect.
        models_sum, models_total, keys_total = _totals(snapshot)
        assert models_sum == models_total == keys_total, period
        # Then with the node table, which sums the same requests.
        assert snapshot["total"]["requests"] == models_total, period
        for field in ("errors", "prompt_tokens", "completion_tokens",
                      "requests_without_usage"):
            assert (sum(row[field] for row in snapshot["models"])
                    == snapshot["models_total"][field]
                    == snapshot["keys_total"][field]), (period, field)
        assert snapshot["models_total"]["prefill_seconds"] == pytest.approx(
            snapshot["keys_total"]["prefill_seconds"])

    # And each period answers for its own span: 4 requests in the last 15
    # minutes, 5 in the last day, all 7 from a week on and cumulatively.
    expected = {"15m": 4, "24h": 5, "7d": 7, "30d": 7, PERIOD_RESET: 7}
    for period, count in expected.items():
        assert ledger.snapshot(now=T0, period=period)["models_total"]["requests"] == count


def test_a_window_answers_only_for_its_own_span():
    """The 15-minute table must not print a request from an hour ago, and the
    cumulative table must still hold it — one span per read, no mixing."""
    ledger = HostStats(["A"])
    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.5, key_name="k",
                  model="m", at=T0 - 60)
    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.5, key_name="k",
                  model="m", at=T0 - 3_600)

    quarter = ledger.snapshot(now=T0, period="15m")
    day = ledger.snapshot(now=T0, period="24h")
    reset = ledger.snapshot(now=T0, period=PERIOD_RESET)
    assert quarter["models_total"]["requests"] == 1
    assert day["models_total"]["requests"] == 2
    assert reset["models_total"]["requests"] == 2
    assert quarter["models"][0]["name"] == "m"


def test_the_node_states_are_bucketed_with_the_same_tick():
    """The state seconds are bucketed too (issue #259), or the per-node table
    would print a 15-minute request count beside a cumulative idle time — the
    same defect one level down. A tick is charged to the bucket of its end."""
    ledger = HostStats(["A"])
    ledger.sample({"A": "decode"}, now=T0)
    ledger.sample({"A": "decode"}, now=T0 + 10)     # 10 s decode
    ledger.sample({"A": "idle"}, now=T0 + 20)       # 10 s decode
    ledger.sample({"A": "idle"}, now=T0 + 30)       # 10 s idle

    row = ledger.snapshot(now=T0 + 35, period="15m")["hosts"][0]
    assert row["decode"] == 20.0
    assert row["idle"] == 10.0
    assert row["sampled_seconds"] == 30.0
    assert (row["decode"] + row["idle"] + row["prefill"] + row["loading"]
            + row["mixed"]) == pytest.approx(row["sampled_seconds"])


# ---------------------------------------------------------------------------
# One request, one slot in each map, and it survives the file
# ---------------------------------------------------------------------------
def test_one_request_lands_in_exactly_one_minute_and_one_hour_bucket(tmp_path):
    ledger = _ledger(tmp_path)
    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.7, key_name="alice",
                  model="chat", at=T0)

    row = ledger.hosts["A"]
    assert list(row.buckets_m) == [int(T0) // MINUTE]
    assert list(row.buckets_h) == [int(T0) // 3600]
    minute = row.buckets_m[int(T0) // MINUTE]
    assert minute["requests"] == 1 and minute["prompt_tokens"] == 46
    assert minute["prefill_seconds"] == pytest.approx(0.39)
    # The key and the model rows carry the same slots — one instant, one slot.
    assert list(ledger.keys["alice"].buckets_m) == list(row.buckets_m)
    assert list(ledger.models["chat"].buckets_m) == list(row.buckets_m)

    ledger.flush(force=True, now=T0)
    on_disk = json.loads((tmp_path / "hs.json").read_text(encoding="utf-8"))
    stored = on_disk["hosts"][0]["buckets_m"][str(int(T0) // MINUTE)]
    assert stored["requests"] == 1

    second = _ledger(tmp_path)
    second.load()
    assert second.hosts["A"].buckets_m == row.buckets_m
    assert second.hosts["A"].buckets_h == row.buckets_h
    assert second.keys["alice"].buckets_m == ledger.keys["alice"].buckets_m
    assert second.models["chat"].buckets_m == ledger.models["chat"].buckets_m
    # And the windowed read after the restart is the same number.
    assert second.snapshot(now=T0 + 10, period="15m")["models_total"]["requests"] == 1


def test_the_file_keeps_version_1_and_both_sections(tmp_path):
    ledger = _ledger(tmp_path)
    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.7, model="chat", at=T0)
    ledger.flush(force=True, now=T0)
    on_disk = json.loads((tmp_path / "hs.json").read_text(encoding="utf-8"))
    assert on_disk["version"] == 1
    assert "buckets_m" in on_disk["hosts"][0] and "buckets_h" in on_disk["hosts"][0]
    assert on_disk["models"][0]["name"] == "chat"


# ---------------------------------------------------------------------------
# Reset
# ---------------------------------------------------------------------------
def test_reset_zeroes_counters_and_buckets_and_persists_at_once(tmp_path):
    ledger = _ledger(tmp_path)
    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.7, key_name="alice",
                  model="chat", at=T0)
    ledger.sample({"A": "decode"}, now=T0)
    ledger.sample({"A": "decode"}, now=T0 + 10)
    assert ledger.hosts["A"].buckets_m and ledger.models["chat"].buckets_h

    at = ledger.reset(now=T0 + 20)

    for row in (ledger.hosts["A"], ledger.keys["alice"], ledger.models["chat"]):
        assert row.requests == 0 and row.buckets_m == {} and row.buckets_h == {}
    assert ledger.hosts["A"].decode == 0.0
    assert ledger.sampled_seconds == 0.0
    # The rows stay — a zeroed row says "this model has done nothing since".
    assert list(ledger.models) == ["chat"]

    on_disk = json.loads((tmp_path / "hs.json").read_text(encoding="utf-8"))
    assert on_disk["reset_at"] == at
    assert on_disk["hosts"][0]["buckets_m"] == {}
    assert on_disk["hosts"][0]["buckets_h"] == {}
    assert on_disk["keys"][0]["buckets_m"] == {}
    assert on_disk["models"][0]["buckets_m"] == {}
    assert on_disk["hosts"][0]["requests"] == 0

    # Nothing before the reset can leak into a window afterwards.
    snapshot = ledger.snapshot(now=at + 5, period="15m")
    assert snapshot["models_total"]["requests"] == 0
    assert snapshot["keys_total"]["requests"] == 0
    assert snapshot["total"]["requests"] == 0


# ---------------------------------------------------------------------------
# Pruning
# ---------------------------------------------------------------------------
def test_pruning_drops_old_buckets_but_never_a_counter(tmp_path):
    ledger = _ledger(tmp_path)
    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.7, model="chat", at=T0)

    # 24 h minus a minute: the minute slot is still inside its retention.
    ledger.flush(force=True, now=T0 + 24 * 3600 - 60)
    assert ledger.hosts["A"].buckets_m

    # 24 h plus a minute: the minute slot is gone, the hour slot is not.
    ledger.flush(force=True, now=T0 + 24 * 3600 + 60)
    assert ledger.hosts["A"].buckets_m == {}
    assert ledger.hosts["A"].buckets_h
    assert ledger.hosts["A"].requests == 1          # the counter stays

    # 30 d plus an hour: the hour slot goes too; the counter still stays.
    ledger.flush(force=True, now=T0 + 30 * 24 * 3600 + 3600)
    assert ledger.hosts["A"].buckets_h == {}
    assert ledger.hosts["A"].requests == 1
    assert ledger.keys[None].requests == 1 and ledger.models["chat"].requests == 1

    on_disk = json.loads((tmp_path / "hs.json").read_text(encoding="utf-8"))
    assert on_disk["hosts"][0]["buckets_m"] == {}
    assert on_disk["hosts"][0]["buckets_h"] == {}
    assert on_disk["hosts"][0]["requests"] == 1


# ---------------------------------------------------------------------------
# An old file
# ---------------------------------------------------------------------------
def test_an_old_file_without_buckets_loads_and_starts_bucketing(tmp_path, caplog):
    """No version bump, no migration: the sections are optional, the counters
    are kept, and the next request starts the maps."""
    path = tmp_path / "old.json"
    path.write_text(json.dumps({
        "version": 1, "started_at": 1000.0, "reset_at": None,
        "sampled_seconds": 10.0,
        "hosts": [{"name": "A", "requests": 3, "decode": 10.0,
                   "sampled_seconds": 10.0}],
        "keys": [{"name": "alice", "requests": 3}],
    }), encoding="utf-8")

    ledger = _ledger(tmp_path, name="old.json")
    ledger.load()

    assert [r.getMessage() for r in caplog.records
            if r.levelno >= 20] == []          # no warning, no migration
    assert ledger.hosts["A"].requests == 3
    assert ledger.hosts["A"].buckets_m == {} and ledger.hosts["A"].buckets_h == {}
    assert ledger.keys["alice"].requests == 3
    assert ledger.models == {}

    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.7, key_name="alice",
                  model="chat", at=T0)
    assert ledger.hosts["A"].buckets_m and ledger.models["chat"].buckets_m
    # The old counters and the new request are both in the cumulative read.
    assert ledger.snapshot(now=T0, period=PERIOD_RESET)["models_total"]["requests"] == 1
    assert ledger.snapshot(now=T0, period=PERIOD_RESET)["total"]["requests"] == 4
    ledger.flush(force=True, now=T0)
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk["version"] == 1
    assert on_disk["hosts"][0]["buckets_m"]


def test_an_unknown_period_is_refused_not_served_as_zeros():
    with pytest.raises(ValueError):
        period_seconds("90m")
    with pytest.raises(ValueError):
        HostStats(["A"]).snapshot(period="nope")


# ---------------------------------------------------------------------------
# Through the service
# ---------------------------------------------------------------------------
def _models() -> list[StubModel]:
    return [StubModel(id=MODEL, loaded=True, estimated_size=100_000_000_000)]


def _cfg(tmp_path, hosts):
    cfg = make_config(hosts)
    cfg.stats.flush_seconds = 0.0
    return cfg


async def test_a_request_reaches_the_model_row(tmp_path, stub_factory,
                                               ripple_factory):
    """The proxy names the model once and the ledger counts it three times:
    node, key, model — the same request, the same span."""
    stub = stub_factory(models=_models())
    cfg = _cfg(tmp_path, [host_config("A", stub.url, node_id=stub.state.node_id)])
    harness = await ripple_factory(cfg)
    await harness.ok(chat_body(MODEL, stream=True))

    load = (await harness.healthz())["load"]
    assert [row["name"] for row in load["models"]] == [MODEL]
    row = load["models"][0]
    assert row["requests"] == 1
    assert row["prompt_tokens"] == 12 and row["completion_tokens"] == 3
    assert row["prefill_seconds"] == pytest.approx(0.02)
    assert row["generation_seconds"] == pytest.approx(0.058)
    assert load["models_total"]["requests"] == load["keys_total"]["requests"] == 1
    assert load["total"]["requests"] == 1

    # The same numbers in a 15-minute window, and in the default (reset) read.
    window = (await harness.client.get("/healthz?period=15m")).json()["load"]
    assert window["period"] == "15m"
    assert window["models_total"]["requests"] == 1
    assert window["models"][0]["prompt_tokens"] == 12


async def test_unknown_period_is_a_400_and_every_token_answers(
        tmp_path, stub_factory, ripple_factory):
    stub = stub_factory(models=_models())
    cfg = _cfg(tmp_path, [host_config("A", stub.url, node_id=stub.state.node_id)])
    harness = await ripple_factory(cfg)

    refused = await harness.client.get("/healthz?period=90m")
    assert refused.status_code == 400
    body = refused.json()
    assert "90m" in body["error"]["message"]
    assert body["error"]["code"] == 400
    assert (await harness.client.get("/healthz?period=")).status_code == 400

    for period in list(PERIODS) + [PERIOD_RESET]:
        before = time.time()
        resp = await harness.client.get(f"/healthz?period={period}")
        assert resp.status_code == 200, (period, resp.text)
        load = resp.json()["load"]
        assert load["period"] == period
        assert load["window_seconds"] >= 0
        assert load["data_since"] <= time.time() + 1
        if period in PERIODS:
            # The nominal span, and `since` its start — the page prints both.
            assert load["window_seconds"] == PERIODS[period]
            assert load["since"] == pytest.approx(before - PERIODS[period], abs=5)


async def test_the_default_period_is_reset_and_equals_todays_numbers(
        tmp_path, stub_factory, ripple_factory):
    """No `?period=` keeps the block's old answer: the cumulative counters, the
    same numbers `?period=reset` serves. The page can upgrade without a
    second number appearing beside the first."""
    stub = stub_factory(models=_models())
    cfg = _cfg(tmp_path, [host_config("A", stub.url, node_id=stub.state.node_id)])
    harness = await ripple_factory(cfg)
    await harness.ok(chat_body(MODEL))

    default = (await harness.healthz())["load"]
    explicit = (await harness.client.get("/healthz?period=reset")).json()["load"]
    assert default["period"] == DEFAULT_PERIOD == "reset"
    for field in ("hosts", "total", "keys", "keys_total", "models", "models_total",
                  "since", "reset_at", "data_since"):
        assert default[field] == explicit[field], field
    assert default["data_since"] == default["since"]
    assert default["since"] == (default["reset_at"] or default["started_at"])
    assert default["models_total"]["requests"] == 1
    assert default["window_seconds"] == pytest.approx(0.0, abs=5.0)
