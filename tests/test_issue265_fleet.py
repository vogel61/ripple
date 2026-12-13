"""The fleet counters answer for a period too (issue #265).

`/stats` reported six numbers that belong to the *process*, not to a node:
`http_503_total`, `http_507_total`, `thread_hits`, `threads_new`,
`threads_evicted`, `threads_rebound`. The page printed them under the node
cards, inside a block where every other number answers for the period the
operator selected — so a 15-minute view showed a 503 count since the last
restart beside a request count for 15 minutes.

The fix is a `fleet` row in the ledger with the same two bucket maps every
other row has, fed by a **delta sampler on the probe tick**: the counters in
`Stats` are monotonic, so each tick stores `value - last_seen` into the bucket
that contains the tick. The tests here hold that contract:

* a counter incremented by 3 between two ticks lands as 3 in the second tick's
  minute bucket, and nowhere else;
* the first tick after a start (or a reset) records nothing — there is no
  interval to charge;
* a counter *below* its last seen value (the process restarted under a persisted
  ledger) is recorded as 0 and re-baselined, never as a negative;
* `load.fleet.requests`/`errors` are the host total's, in every period, so the
  row and `load.total` cannot disagree;
* a reset zeroes the fleet row and keeps it, and the next tick re-baselines;
* the row is persisted (version still 1) while the delta baseline is not;
* a file written before the row existed loads with an empty fleet row.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from ripple.config import AuthConfig, DiscoveryConfig, ReplicationConfig
from ripple.host_stats import (FLEET_FIELDS, FLEET_ROW, HOUR, MINUTE, PERIODS,
                               PERIOD_RESET, HostStats)
from ripple.stats import Stats

from tests.support import (StubModel, chat_body, host_config, make_config,
                           wait_until)

MODEL = "m1"

# A fixed instant: 2023-11-14 22:13:20 UTC. Everything below is relative to it.
T0 = 1_700_000_000.0

OMLX_USAGE = {
    "prompt_tokens": 46, "completion_tokens": 16, "prompt_eval_duration": 0.39,
    "generation_duration": 0.3,
}


def _ledger(tmp_path: Path, *, name: str = "hs.json") -> HostStats:
    return HostStats(["A", "B"], path=tmp_path / name, flush_seconds=0.0)


def _stats(**counters: int) -> Stats:
    """A `Stats` whose fleet counters are where the test wants them."""
    out = Stats()
    for key, value in counters.items():
        setattr(out, key, value)
    return out


# ---------------------------------------------------------------------------
# The delta sampler
# ---------------------------------------------------------------------------
def test_a_counter_incremented_by_three_between_two_ticks_lands_as_three():
    """The one number the whole change is about: a delta, in the tick's bucket.

    The counters are process-lifetime, so the ledger cannot read them as if
    they were a period's; it reads the difference. Three 503s between the two
    ticks are three 503s in the minute of the second tick — not three in the
    first, and not the cumulative number in either.
    """
    ledger = HostStats(["A"])
    stats = _stats()
    ledger.sample_fleet(stats, now=T0)
    stats.http_503_total = 3
    ledger.sample_fleet(stats, now=T0 + 10)

    second = int(T0 + 10) // MINUTE
    assert ledger.fleet.buckets_m == {second: {"http_503": 3}}
    assert ledger.fleet.buckets_h == {int(T0 + 10) // HOUR: {"http_503": 3}}
    assert ledger.fleet.http_503 == 3

    row = ledger.snapshot(now=T0 + 15, period="15m")["fleet"]
    assert row["http_503"] == 3
    assert row["http_507"] == 0


def test_the_first_tick_records_nothing():
    """No interval, no delta: the first tick only takes the baseline.

    Same rule as the state sampler. Without it, a ledger that starts with a
    counter already at 4 would charge those 4 to the first minute of this
    process — work it did not do.
    """
    ledger = HostStats(["A"])
    ledger.sample_fleet(_stats(http_503_total=4), now=T0)
    assert ledger.fleet.buckets_m == {} and ledger.fleet.buckets_h == {}
    assert ledger.fleet.http_503 == 0

    ledger.sample_fleet(_stats(http_503_total=4), now=T0 + 10)
    assert ledger.fleet.buckets_m == {}          # unchanged counters: no delta

    ledger.sample_fleet(_stats(http_503_total=6), now=T0 + 20)
    assert ledger.fleet.buckets_m == {int(T0 + 20) // MINUTE: {"http_503": 2}}


def test_every_fleet_counter_is_sampled_and_mapped_by_name():
    """All six, each from its own `Stats` attribute — including the two whose
    names differ (`http_503_total`, `threads_rebound`), which is exactly where a
    hand-written mapping drifts."""
    ledger = HostStats(["A"])
    ledger.sample_fleet(_stats(), now=T0)
    ledger.sample_fleet(_stats(http_503_total=1, http_507_total=2, thread_hits=3,
                               threads_new=4, threads_evicted=5,
                               threads_rebound=6), now=T0 + 10)
    assert ledger.fleet.as_dict() == {
        "http_503": 1, "http_507": 2, "thread_hits": 3, "threads_new": 4,
        "threads_evicted": 5, "threads_rebind": 6,
    }
    row = ledger.snapshot(now=T0 + 15, period="15m")["fleet"]
    for key, value in ledger.fleet.as_dict().items():
        assert row[key] == value, key


def test_a_restart_is_recorded_as_zero_and_re_baselined():
    """A counter below its last seen value is not a negative delta.

    A persisted ledger outlives the process that filled it, so after a restart
    the fresh `Stats` starts at 0 while the last tick saw 5. Subtracting would
    print `-5` in a 15-minute window and shrink a number the operator is
    reading. The tick records 0, takes the new baseline, and the work after it
    counts normally.
    """
    ledger = HostStats(["A"])
    ledger.sample_fleet(_stats(), now=T0)
    ledger.sample_fleet(_stats(thread_hits=5), now=T0 + 10)
    assert ledger.fleet.thread_hits == 5

    ledger.sample_fleet(_stats(thread_hits=1), now=T0 + 70)   # restarted
    slot = int(T0 + 70) // MINUTE
    assert ledger.fleet.buckets_m[slot]["thread_hits"] == 0
    assert ledger.fleet.thread_hits == 5            # the ledger's own history stays
    window = ledger.snapshot(now=T0 + 75, period="15m")["fleet"]
    assert window["thread_hits"] == 5               # 5 + 0, never 0 or -4

    ledger.sample_fleet(_stats(thread_hits=3), now=T0 + 130)  # 1 -> 3
    assert ledger.fleet.buckets_m[int(T0 + 130) // MINUTE]["thread_hits"] == 2
    assert ledger.fleet.thread_hits == 7


def test_a_tick_an_hour_later_lands_in_its_own_minute_and_hour():
    """Two ticks in two hours are two slots in each map; a 15-minute read sees
    only the one that falls inside it."""
    ledger = HostStats(["A"])
    ledger.sample_fleet(_stats(), now=T0)
    ledger.sample_fleet(_stats(http_507_total=1), now=T0 + 10)
    ledger.sample_fleet(_stats(http_507_total=4), now=T0 + HOUR + 10)

    assert sorted(ledger.fleet.buckets_m) == [int(T0 + 10) // MINUTE,
                                              int(T0 + HOUR + 10) // MINUTE]
    assert ledger.fleet.buckets_m[int(T0 + HOUR + 10) // MINUTE] == {"http_507": 3}
    assert ledger.fleet.buckets_h[int(T0 + HOUR + 10) // HOUR] == {"http_507": 3}

    assert ledger.snapshot(now=T0 + HOUR + 15, period="15m")["fleet"]["http_507"] == 3
    assert ledger.snapshot(now=T0 + HOUR + 15, period="24h")["fleet"]["http_507"] == 4
    assert ledger.snapshot(now=T0 + HOUR + 15, period=PERIOD_RESET)["fleet"]["http_507"] == 4


# ---------------------------------------------------------------------------
# requests / errors come from the total
# ---------------------------------------------------------------------------
def test_fleet_requests_and_errors_are_the_host_total_in_every_period():
    """`load.fleet.requests == load.total.requests`, always.

    The fleet row keeps no request counter of its own on purpose: the ledger
    already counts a request per node, per key and per model, and a seventh
    counter incremented on the request path is a seventh chance to disagree.
    """
    ledger = HostStats(["A", "B"])
    for index, moment in enumerate((T0 - 10, T0 - 100, T0 - 500, T0 - 90_000,
                                    T0 - 3 * 86_400)):
        ledger.record("A" if index % 2 else "B", usage=OMLX_USAGE,
                      client_seconds=0.5, ok=index != 2, key_name="k",
                      model=MODEL, at=moment)
    ledger.sample_fleet(_stats(), now=T0)
    ledger.sample_fleet(_stats(http_503_total=2, thread_hits=7), now=T0 + 5)

    for period in list(PERIODS) + [PERIOD_RESET]:
        snapshot = ledger.snapshot(now=T0 + 10, period=period)
        fleet = snapshot["fleet"]
        assert fleet["requests"] == snapshot["total"]["requests"], period
        assert fleet["errors"] == snapshot["total"]["errors"], period
        # The shape the page reads: eight keys, whole numbers, in every period.
        assert tuple(fleet) == FLEET_ROW, period
        assert all(isinstance(fleet[key], int) for key in FLEET_ROW), period

    # And the numbers are the span's, not the process's: three requests in the
    # last 15 minutes, the same three in the last day, all five from a week on
    # — one of them failed.
    expected = {"15m": 3, "24h": 3, "7d": 5, "30d": 5, PERIOD_RESET: 5}
    for period, count in expected.items():
        snapshot = ledger.snapshot(now=T0 + 10, period=period)
        assert snapshot["fleet"]["requests"] == count, period
        assert snapshot["fleet"]["errors"] == 1, period


# ---------------------------------------------------------------------------
# Reset
# ---------------------------------------------------------------------------
def test_reset_zeroes_the_fleet_row_and_keeps_it(tmp_path):
    """Zeroed, present, and persisted at once — and the next tick re-baselines.

    A zeroed row that is still there says "the fleet has done nothing since the
    reset"; deleting it would make the page fall back to a process-lifetime
    number for the rest of the run. The baseline is dropped with it: the delta
    that the next tick would have seen belongs to work the reset just erased.
    """
    ledger = _ledger(tmp_path)
    stats = _stats()
    ledger.sample_fleet(stats, now=T0)
    stats.http_503_total = 3
    ledger.sample_fleet(stats, now=T0 + 10)
    assert ledger.fleet.http_503 == 3 and ledger.fleet.buckets_m

    at = ledger.reset(now=T0 + 20)

    assert ledger.fleet.as_dict() == {key: 0 for key in FLEET_FIELDS}
    assert ledger.fleet.buckets_m == {} and ledger.fleet.buckets_h == {}
    assert ledger._fleet_seen is None            # the baseline went with it
    snapshot = ledger.snapshot(now=at, period=PERIOD_RESET)
    assert snapshot["fleet"] == {"requests": 0, "errors": 0,
                                 **{key: 0 for key in FLEET_FIELDS}}
    on_disk = json.loads((tmp_path / "hs.json").read_text(encoding="utf-8"))
    assert on_disk["fleet"]["http_503"] == 0
    assert on_disk["fleet"]["buckets_m"] == {}

    # The first tick after the reset records nothing; the next one counts.
    ledger.sample_fleet(_stats(http_503_total=9), now=T0 + 30)
    assert ledger.fleet.buckets_m == {}
    ledger.sample_fleet(_stats(http_503_total=11), now=T0 + 40)
    assert ledger.snapshot(now=T0 + 45, period="15m")["fleet"]["http_503"] == 2


# ---------------------------------------------------------------------------
# The file
# ---------------------------------------------------------------------------
def test_the_fleet_row_survives_a_restart_and_the_baseline_does_not(tmp_path):
    """Counters and buckets on disk; `_fleet_seen` never.

    A persisted baseline is the one thing that must not survive: after a
    restart the counters begin at 0, and a baseline of 5 would make the first
    tick charge a negative delta or silently drop the interval. The file carries
    no key for it at all.
    """
    first = _ledger(tmp_path)
    stats = _stats()
    first.sample_fleet(stats, now=T0)
    stats.http_503_total = 3
    stats.threads_rebound = 2
    first.sample_fleet(stats, now=T0 + 10)
    first.flush(force=True, now=T0 + 10)

    on_disk = json.loads((tmp_path / "hs.json").read_text(encoding="utf-8"))
    assert on_disk["version"] == 1
    assert on_disk["fleet"]["http_503"] == 3
    assert on_disk["fleet"]["threads_rebind"] == 2
    assert on_disk["fleet"]["buckets_m"][str(int(T0 + 10) // MINUTE)] == {
        "http_503": 3, "threads_rebind": 2}
    assert "_fleet_seen" not in json.dumps(on_disk)

    second = _ledger(tmp_path)
    second.load()
    assert second.fleet.http_503 == 3
    assert second.fleet.buckets_m == first.fleet.buckets_m
    assert second._fleet_seen is None

    # The first tick after the restart re-baselines and charges nothing…
    second.sample_fleet(_stats(), now=T0 + 70)
    assert second.fleet.buckets_m == first.fleet.buckets_m
    # …and the work after it counts normally.
    second.sample_fleet(_stats(http_503_total=1), now=T0 + 130)
    assert second.fleet.http_503 == 4
    assert second.fleet.buckets_m[int(T0 + 130) // MINUTE] == {"http_503": 1}


def test_an_old_file_without_a_fleet_row_loads(tmp_path, caplog):
    """No version bump, no migration: the row is optional like `keys`/`models`.

    A file written before this change keeps its counters, loads with an empty
    fleet row, and the next tick starts bucketing.
    """
    path = tmp_path / "old.json"
    path.write_text(json.dumps({
        "version": 1, "started_at": 1000.0, "reset_at": None,
        "sampled_seconds": 10.0,
        "hosts": [{"name": "A", "requests": 3, "decode": 10.0}],
        "keys": [{"name": "alice", "requests": 3}],
        "models": [{"name": MODEL, "requests": 3}],
    }), encoding="utf-8")

    ledger = _ledger(tmp_path, name="old.json")
    ledger.load()

    assert [r.getMessage() for r in caplog.records if r.levelno >= 20] == []
    assert ledger.fleet.as_dict() == {key: 0 for key in FLEET_FIELDS}
    assert ledger.fleet.buckets_m == {} and ledger.fleet.buckets_h == {}
    assert ledger.hosts["A"].requests == 3          # the rest is untouched

    ledger.sample_fleet(_stats(), now=T0)
    ledger.sample_fleet(_stats(threads_new=2), now=T0 + 10)
    assert ledger.snapshot(now=T0 + 15, period="15m")["fleet"]["threads_new"] == 2

    ledger.flush(force=True, now=T0 + 15)
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk["version"] == 1
    assert on_disk["fleet"]["buckets_m"]


# ---------------------------------------------------------------------------
# Through the service
# ---------------------------------------------------------------------------
def _models() -> list[StubModel]:
    return [StubModel(id=MODEL, loaded=True, estimated_size=100_000_000_000)]


def _cfg(tmp_path, hosts):
    # Client auth stays off (the chat call carries no key); the oMLX admin key
    # is set, because the probe tick only asks a node for its state with it.
    cfg = make_config(hosts)
    cfg.auth = AuthConfig(enabled=False, keys_file=str(tmp_path / "keys.yaml"),
                          admin_key="test-admin-key")
    cfg.replication = ReplicationConfig(admin_key="omlx-admin-key")
    cfg.stats.flush_seconds = 0.0
    cfg.discovery = DiscoveryConfig(interval_seconds=0.5, timeout_seconds=2.0)
    return cfg


async def test_a_real_request_reaches_the_fleet_row_through_the_tick(
        tmp_path, stub_factory, ripple_factory):
    """The wiring, not the arithmetic: the tick the lifespan starts is what
    charges the fleet row, and `/healthz` serves it for the period asked for.

    `threads_new` moves through the request path (one new thread for one chat
    call) and `requests` through the ledger, so this is the whole chain: the
    request, the process counter, the delta on the next tick, the payload.
    """
    stub = stub_factory(models=_models())
    cfg = _cfg(tmp_path, [host_config("A", stub.url, node_id=stub.state.node_id)])
    harness = await ripple_factory(cfg)
    harness.ripple.start_host_stats()
    # The first tick only takes the baseline; the request has to come after it,
    # or its counters would be part of what the baseline already covers.
    await wait_until(lambda: harness.ripple.host_stats._fleet_seen is not None,
                     timeout=10)
    assert harness.ripple.stats.threads_new == 0

    await harness.ok(chat_body(MODEL))
    assert harness.ripple.stats.threads_new == 1
    await wait_until(lambda: harness.ripple.host_stats.fleet.threads_new == 1,
                     timeout=10)

    for period in list(PERIODS) + [PERIOD_RESET]:
        load = (await harness.client.get(f"/healthz?period={period}")).json()["load"]
        assert load["fleet"]["threads_new"] == 1, period
        assert load["fleet"]["requests"] == load["total"]["requests"] == 1, period
        assert set(load["fleet"]) == set(FLEET_ROW), period

    # `/stats` carries the same row, in its default (cumulative) read.
    host_stats = (await harness.stats())["host_stats"]
    assert host_stats["fleet"]["threads_new"] == 1
    assert host_stats["fleet"]["requests"] == host_stats["total"]["requests"] == 1
