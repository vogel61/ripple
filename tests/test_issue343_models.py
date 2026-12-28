"""Per-(node, model) work for the period and since reset (issue #343).

The dashboard's §2 prints a model block per (node, model) for the selected
period, beside §2.1's model table — one block, one span. That needs two
numbers the ledger did not have: the per-model work over a window (summed from
the `models_m` / `models_h` maps a host row already carries) and a cumulative
per-(node, model) counter for "seit Reset" that outlives pruning.

The tests here hold the payload to the properties the page relies on:

* Σ over a host's models equals the host row itself — for 15m, 24h, 7d, 30d
  and for reset — so the fleet block and the model blocks cannot disagree;
* a reset zeroes the cumulative per-model counter, moves `models_since` to the
  reset instant, and both survive flush + reload;
* a file written before the section existed loads without a warning, seeds the
  counter from the bucket maps it does hold, and bounds `models_since` by what
  those maps can still cover (30 days, or the reset when that is younger);
* an empty model name never becomes a key in the counter.
"""

from __future__ import annotations

import json

import pytest

from ripple.config import AuthConfig
from ripple.host_stats import (HOUR_RETENTION, STATES, WORK, HostStats)

from tests.support import (StubModel, bearer, chat_body, host_config,
                           make_config)

MODEL = "m1"
ADMIN = bearer("test-admin-key")

# A fixed instant, so the buckets are asserted, not inferred: 2023-11-14
# 22:13:20 UTC. Everything below is relative to it.
T0 = 1_700_000_000.0

# The usage object oMLX really sends (measured 16.11.2026).
OMLX_USAGE = {
    "prompt_tokens": 46, "completion_tokens": 16, "prompt_eval_duration": 0.39,
    "generation_duration": 0.3,
}


def _ledger(tmp_path, names=("A", "B"), *, name="hs.json"):
    return HostStats(list(names), path=tmp_path / name, flush_seconds=0.0)


# ---------------------------------------------------------------------------
# Σ models == host, in every period
# ---------------------------------------------------------------------------
def test_the_model_rows_add_up_to_the_host_row_in_every_period():
    """`sum(hosts[i].models[m].requests) == hosts[i].requests` per host.

    The fleet block prints the host row and the model blocks print the models:
    both read the same `load` block, so a request counted in one and not the
    other would show two numbers on one page. The same must hold for the token
    and second sums the page derives its rates from.

    The records span every window: 10 s ago, 100 s ago, an hour ago, two days,
    ten days and forty days ago — and one answer without `usage`, which counts
    a request and no tokens.
    """
    ledger = HostStats(["A", "B"])
    for moment, host, model, usage in (
            (T0 - 10, "A", "chat", OMLX_USAGE),
            (T0 - 100, "A", "embed", OMLX_USAGE),
            (T0 - 3_600, "A", "chat", OMLX_USAGE),
            (T0 - 2 * 86_400, "A", "chat", OMLX_USAGE),
            (T0 - 10 * 86_400, "A", "embed", OMLX_USAGE),
            (T0 - 40 * 86_400, "A", "chat", OMLX_USAGE),
            (T0 - 10, "B", "chat", OMLX_USAGE),
            (T0 - 2 * 86_400, "B", "embed", OMLX_USAGE),
            (T0 - 20, "B", "chat", None)):
        ledger.record(host, usage=usage, client_seconds=0.5, key_name="k",
                      model=model, at=moment)

    for period in ("15m", "24h", "7d", "30d", "reset"):
        snapshot = ledger.snapshot(now=T0, period=period)
        for row in snapshot["hosts"]:
            models = row["models"]
            assert models, (period, row["name"])
            for field in ("requests", "prompt_tokens", "completion_tokens",
                          "requests_without_usage"):
                assert sum(m[field] for m in models.values()) == row[field], \
                    (period, row["name"], field)
            assert sum(m["generation_seconds"] for m in models.values()) == \
                pytest.approx(row["generation_seconds"]), (period, row["name"])
            assert sum(m["prefill_seconds"] for m in models.values()) == \
                pytest.approx(row["prefill_seconds"]), (period, row["name"])

    # Each period answers for its own span, model by model: `chat` on A worked
    # 10 s, 1 h, 2 d and 40 d ago, `embed` 100 s and 10 d ago.
    def models_of(period, host="A"):
        snapshot = ledger.snapshot(now=T0, period=period)
        row = next(r for r in snapshot["hosts"] if r["name"] == host)
        return {m: v["requests"] for m, v in row["models"].items()}

    assert models_of("15m") == {"chat": 1, "embed": 1}
    assert models_of("24h") == {"chat": 2, "embed": 1}
    assert models_of("7d") == {"chat": 3, "embed": 1}
    assert models_of("30d") == {"chat": 3, "embed": 2}
    assert models_of("reset") == {"chat": 4, "embed": 2}


def test_the_sum_holds_again_after_a_reset():
    """A reset is the other source of the model rows (`models_cum`), and it
    must add up to the node row exactly like the windows do — the page prints
    `seit Reset` for both the fleet block and the model blocks."""
    ledger = HostStats(["A", "B"])
    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.5, model="chat", at=T0 - 10)
    ledger.record("B", usage=OMLX_USAGE, client_seconds=0.5, model="chat", at=T0 - 10)

    at = ledger.reset(now=T0)
    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.5, model="chat", at=at + 10)
    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.5, model="embed", at=at + 20)
    ledger.record("B", usage=OMLX_USAGE, client_seconds=0.5, model="embed", at=at + 30)

    for period in ("15m", "24h", "7d", "30d", "reset"):
        snapshot = ledger.snapshot(now=at + 200, period=period)
        assert snapshot["models_since"] == at, period
        for row in snapshot["hosts"]:
            for field in ("requests", "completion_tokens"):
                assert sum(m[field] for m in row["models"].values()) == \
                    row[field], (period, row["name"], field)
            assert sum(m["generation_seconds"] for m in row["models"].values()) == \
                pytest.approx(row["generation_seconds"]), (period, row["name"])
        # Nothing from before the reset is in the cumulative counter.
        assert snapshot["total"]["requests"] == 3, period


# ---------------------------------------------------------------------------
# Reset, flush, reload
# ---------------------------------------------------------------------------
def test_reset_zeroes_the_cumulative_model_counter_and_survives_reload(tmp_path):
    """`POST /admin/stats/reset` zeroes `models_cum` with the rest, moves
    `models_since` to the reset instant, and the file on disk says so at once —
    the same promise the endpoint makes for the other counters."""
    ledger = _ledger(tmp_path)
    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.5, model="chat", at=T0 - 10)
    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.5, model="embed", at=T0 - 20)
    assert ledger.hosts["A"].models_cum["chat"]["requests"] == 1
    assert set(ledger.snapshot(now=T0)["hosts"][0]["models"]) == {"chat", "embed"}

    at = ledger.reset(now=T0 + 50)

    assert ledger.hosts["A"].models_cum == {}
    assert ledger.models_since == at == T0 + 50
    snapshot = ledger.snapshot(now=at)
    assert snapshot["models_since"] == at
    assert snapshot["hosts"][0]["models"] == {}
    # The host row keeps its shape; `as_dict` (the file's read row) is unchanged.
    assert "models" not in ledger.hosts["A"].as_dict("A")

    on_disk = json.loads((tmp_path / "hs.json").read_text(encoding="utf-8"))
    assert on_disk["version"] == 1
    assert on_disk["models_since"] == at
    assert on_disk["hosts"][0]["models_cum"] == {}
    assert on_disk["hosts"][0]["requests"] == 0

    second = _ledger(tmp_path)
    second.load()
    assert second.models_since == at
    assert second.hosts["A"].models_cum == {}
    assert second.snapshot(now=at + 5)["models_since"] == at
    assert second.snapshot(now=at + 5)["hosts"][0]["models"] == {}

    # Work after the reset counts again, from the reset instant.
    second.record("A", usage=OMLX_USAGE, client_seconds=0.5, model="chat", at=at + 10)
    second.flush(force=True, now=at + 10)
    third = _ledger(tmp_path)
    third.load()
    assert third.models_since == at
    assert third.hosts["A"].models_cum["chat"]["requests"] == 1
    assert third.snapshot(now=at + 20)["hosts"][0]["models"]["chat"]["requests"] == 1


# ---------------------------------------------------------------------------
# An old file
# ---------------------------------------------------------------------------
def _strip_the_section(path) -> dict:
    """Turn a new-format ledger into the file the previous version wrote.

    No `models_cum` on any host row, no `models_since` at the top: exactly what
    a `host_stats.json` written before issue #343 holds.
    """
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw.pop("models_since")
    for row in raw["hosts"]:
        row.pop("models_cum")
    path.write_text(json.dumps(raw), encoding="utf-8")
    return raw


def test_an_old_file_seeds_the_model_counter_from_the_bucket_maps(tmp_path, caplog):
    """A file without `models_cum` / `models_since` loads without a warning, and
    the seeded counter equals the per-model sums the bucket maps still hold.

    The hour map is the superset of the minute map (30 days against 24 h), so
    the seed is taken from it alone: summing both maps would count the last day
    twice. With a reset younger than 30 days the seed is exactly "since reset",
    and Σ models == host holds again on the upgraded file.
    """
    ledger = _ledger(tmp_path)
    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.5, model="chat", at=T0 - 2 * 86_400)
    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.5, model="embed", at=T0 - 100)
    reset_at = ledger.reset(now=T0 - 3_600)
    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.5, model="chat", at=T0 - 10)
    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.5, model="chat", at=T0 - 20)
    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.5, model="embed", at=T0 - 50)
    ledger.flush(force=True, now=T0)
    expected = {m: dict(v) for m, v in ledger.hosts["A"].models_cum.items()}
    assert expected["chat"]["requests"] == 2
    assert expected["embed"]["requests"] == 1

    raw = _strip_the_section(tmp_path / "hs.json")
    caplog.clear()
    upgraded = _ledger(tmp_path)
    upgraded.load(now=T0)

    assert [r.getMessage() for r in caplog.records
            if r.levelno >= 20] == []          # no warning, no migration
    row = upgraded.hosts["A"]

    # The bucket sums the old file holds, per map: every request is in both
    # while its minute slot lives, so the two maps sum to the same numbers and
    # a seed from both would double them.
    def bucket_sums(attr):
        sums: dict[str, dict[str, float]] = {}
        for model, slots in raw["hosts"][0][attr].items():
            for slot in slots.values():
                for field, value in slot.items():
                    if field in WORK:
                        sums.setdefault(model, {})
                        sums[model][field] = sums[model].get(field, 0) + value
        return sums

    minutes, hours = bucket_sums("models_m"), bucket_sums("models_h")
    assert set(minutes) == set(hours) == {"chat", "embed"}
    for model in hours:
        assert set(minutes[model]) == set(hours[model]), model
        for field, value in hours[model].items():
            assert minutes[model][field] == pytest.approx(value), (model, field)
    assert set(row.models_cum) == set(hours) == {"chat", "embed"}
    for model, totals in hours.items():
        for field, value in totals.items():
            assert row.models_cum[model][field] == pytest.approx(value), (model, field)
    # Not the double: minute + hour maps hold the same two requests.
    assert row.models_cum["chat"]["requests"] == 2
    assert row.models_cum["chat"]["prompt_tokens"] == 2 * 46
    for model, totals in expected.items():
        for field, value in totals.items():
            assert row.models_cum[model][field] == pytest.approx(value), (model, field)
    # `models_since` is bounded by what the maps can cover: the reset is
    # younger than the hour map's 30 days, so it is the reset instant itself.
    assert upgraded.models_since == reset_at
    assert upgraded.snapshot(now=T0)["models_since"] == reset_at
    # …and the invariant holds again on the upgraded file.
    snapshot = upgraded.snapshot(now=T0, period="reset")
    assert snapshot["hosts"][0]["requests"] == 3
    assert sum(m["requests"] for m in snapshot["hosts"][0]["models"].values()) == 3

    # The next flush writes the section like any other.
    upgraded.flush(force=True, now=T0)
    on_disk = json.loads((tmp_path / "hs.json").read_text(encoding="utf-8"))
    assert on_disk["version"] == 1
    assert on_disk["models_since"] == reset_at
    assert on_disk["hosts"][0]["models_cum"]["chat"]["requests"] == 2


def test_a_reset_older_than_thirty_days_bounds_models_since(tmp_path):
    """A reset older than the hour map's 30 days cannot be answered by it.

    The maps prune at 720 hour slots, so on such a file the seeded counter
    covers the last 30 days at most. `models_since` says exactly that —
    `now - HOUR_RETENTION`, never the older `reset_at` — so a reader can tell
    the span the per-model numbers really have. Same for a file that started
    long ago and was never reset.
    """
    old_slot = str(int((T0 - 20 * 86_400)) // 3600)
    path = tmp_path / "old.json"
    path.write_text(json.dumps({
        "version": 1,
        "started_at": T0 - 90 * 86_400,
        "reset_at": T0 - 40 * 86_400,
        "sampled_seconds": 0.0,
        "hosts": [{"name": "A", "requests": 5, "models_h": {
            "chat": {old_slot: {"requests": 5, "completion_tokens": 80}}}}],
    }), encoding="utf-8")

    ledger = HostStats(["A"], path=path, persist=True)
    ledger.load(now=T0)

    assert ledger.models_since == pytest.approx(T0 - HOUR_RETENTION)
    assert ledger.models_since > T0 - 40 * 86_400          # not `reset_at`
    assert ledger.hosts["A"].models_cum["chat"]["requests"] == 5
    assert ledger.hosts["A"].models_cum["chat"]["completion_tokens"] == 80
    assert ledger.snapshot(now=T0)["models_since"] == pytest.approx(
        T0 - HOUR_RETENTION)

    # A file that started long ago and was never reset is bounded the same way.
    path.write_text(json.dumps({
        "version": 1, "started_at": T0 - 90 * 86_400, "reset_at": None,
        "hosts": [{"name": "A", "requests": 5}],
    }), encoding="utf-8")
    never = HostStats(["A"], path=path, persist=True)
    never.load(now=T0)
    assert never.models_since == pytest.approx(T0 - HOUR_RETENTION)
    assert never.hosts["A"].models_cum == {}


# ---------------------------------------------------------------------------
# The shape of the payload
# ---------------------------------------------------------------------------
def test_the_payload_carries_models_per_host_and_models_since():
    """Every host row carries `models` — the WORK field set, zeros included —
    and `load` carries `models_since` beside `data_since`. `total` is the
    column sum of the host row and gains no `models` column."""
    ledger = HostStats(["A", "B"])
    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.5, model="chat", at=T0 - 10)
    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.5, model="chat", at=T0 - 40 * 86_400)

    for period in ("15m", "24h", "7d", "30d", "reset"):
        snapshot = ledger.snapshot(now=T0, period=period)
        assert "models_since" in snapshot
        assert set(snapshot["total"]) == (set(WORK) | set(STATES)
                                          | {"sampled_seconds", "maintenance_seconds"})
        assert "models" not in snapshot["total"]
        for row in snapshot["hosts"]:
            assert "models" in row
            assert set(row) == ({"name"} | set(WORK) | set(STATES)
                                | {"sampled_seconds", "maintenance_seconds", "models"})
            for model, values in row["models"].items():
                assert set(values) == set(WORK), (period, model)

    # A node without per-model data gets `{}`, not a missing key.
    snapshot = ledger.snapshot(now=T0, period="15m")
    assert next(r for r in snapshot["hosts"] if r["name"] == "B")["models"] == {}

    # A model that worked 40 days ago is in `reset` and in no 30-day window.
    assert "chat" in ledger.snapshot(now=T0, period="reset")["hosts"][0]["models"]
    thirty = ledger.snapshot(now=T0, period="30d")["hosts"][0]["models"]
    assert thirty["chat"]["requests"] == 1

    # A fresh ledger starts its per-model counter with the process.
    fresh = HostStats(["A"])
    assert fresh.snapshot()["models_since"] == pytest.approx(fresh.started_at)
    assert fresh.snapshot()["hosts"][0]["models"] == {}


def test_a_model_with_only_stream_seconds_is_not_a_request_row():
    """`stream_seconds` is an observation of the streams, not part of a
    request's delta: a slot that holds only it does not turn its model into a
    row of the work table (issue #146 vs #343)."""
    ledger = HostStats(["A"])
    ledger.sample_streams({"A": {"m": 2}}, now=1000.0)
    ledger.sample_streams({"A": {"m": 2}}, now=1010.0)
    assert ledger.hosts["A"].models_m["m"][int(1010.0) // 60]["stream_seconds"] > 0

    for period in ("15m", "reset"):
        assert ledger.snapshot(now=1010.0, period=period)["hosts"][0]["models"] == {}


# ---------------------------------------------------------------------------
# The counter itself
# ---------------------------------------------------------------------------
def test_an_empty_model_name_never_enters_the_counter():
    """`add_model_work` ignores an empty model name — no `""` key in
    `models_cum`, and the bucket maps stay empty too."""
    ledger = HostStats(["A"])
    ledger.host("A").add_model_work("", {"requests": 1, "completion_tokens": 4},
                                    at=T0)
    ledger.host("A").add_model_work("chat", {}, at=T0)
    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.5, at=T0)   # no model

    row = ledger.hosts["A"]
    assert row.models_cum == {}
    assert row.models_m == {} and row.models_h == {}
    assert ledger.snapshot(now=T0)["hosts"][0]["models"] == {}

    # One model, two deltas: the counter sums what `add_work` applied.
    row.add_model_work("chat", {"requests": 1, "completion_tokens": 4,
                                "generation_seconds": 0.25}, at=T0)
    row.add_model_work("chat", {"requests": 1, "completion_tokens": 6,
                                "generation_seconds": 0.5}, at=T0 + 5)
    assert row.models_cum["chat"] == {"requests": 2, "completion_tokens": 10,
                                      "generation_seconds": 0.75}
    served = ledger.snapshot(now=T0 + 5)["hosts"][0]["models"]["chat"]
    assert served["requests"] == 2 and served["completion_tokens"] == 10
    assert served["generation_seconds"] == pytest.approx(0.75)
    assert served["prefill_seconds"] == 0.0     # absent field reads as 0, not missing


# ---------------------------------------------------------------------------
# Through the service
# ---------------------------------------------------------------------------
def _models() -> list[StubModel]:
    return [StubModel(id=MODEL, loaded=True, estimated_size=100_000_000_000)]


async def test_a_request_reaches_the_host_model_row_and_reset_clears_it(
        tmp_path, stub_factory, ripple_factory):
    """The `/healthz → load` contract the page codes against: one request shows
    up under `hosts[0].models[MODEL]` in the default (reset) read and in a
    window, `models_since` is an epoch, and a reset clears the counter and
    moves `models_since` to `reset_at`."""
    stub = stub_factory(models=_models())
    cfg = make_config([host_config("A", stub.url, node_id=stub.state.node_id)])
    cfg.auth = AuthConfig(enabled=False, keys_file=str(tmp_path / "keys.yaml"),
                          admin_key="test-admin-key")
    cfg.stats.flush_seconds = 0.0
    harness = await ripple_factory(cfg)
    await harness.ok(chat_body(MODEL, stream=True))

    load = (await harness.healthz())["load"]
    assert load["models_since"] > 0
    row = load["hosts"][0]
    assert row["models"][MODEL]["requests"] == 1
    assert row["models"][MODEL]["completion_tokens"] == 3
    assert row["models"][MODEL]["requests"] == row["requests"]

    window = (await harness.client.get("/healthz?period=15m")).json()["load"]
    assert window["models_since"] == load["models_since"]
    assert window["hosts"][0]["models"][MODEL]["requests"] == 1

    reset = await harness.client.post("/admin/stats/reset", headers=ADMIN)
    assert reset.status_code == 200
    at = reset.json()["reset_at"]
    after = (await harness.healthz())["load"]
    assert after["models_since"] == at
    assert after["hosts"][0]["models"] == {}
    assert after["hosts"][0]["requests"] == 0
