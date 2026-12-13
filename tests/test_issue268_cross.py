"""Issue #268: the cross-check is coupled to the selected period.

The block under the work table has five periods (`15m`, `24h`, `7d`, `30d`,
`reset`); the node's own `GET /admin/api/usage` knows three spans (`today`,
`7d`, `30d`) and answers 422 for anything else. Only `7d` and `30d` name the
same span as the block, so only those two may be read against it.

This file holds four promises:

- the mapping is **one table** — `7d → 7d`, `30d → 30d`, the other three →
  `None`, and an unknown token is an error, not a silent "cannot answer";
- the cache is **per node range**: reading 30 d does not throw the 7 d blob
  away, and the interval is charged per range, so one look does not refetch
  the other;
- the payload carries `period`, `range`, `comparable` and a `reason` when it
  is not comparable — with `hosts`, `total`, `at` and `error` unchanged;
- a period the node cannot answer for asks the node **nothing** and is not a
  failed read (`error` stays `None`).
"""

from __future__ import annotations

import time

import pytest

from ripple.config import AuthConfig, DiscoveryConfig, ReplicationConfig
from ripple.host_stats import (CROSS_FIELDS, CROSS_REASON_LEDGER_SHORTER,
                               CROSS_REASON_NO_RANGE, NODE_RANGES, PERIOD_RESET,
                               PERIODS, HostStats, node_range, period_seconds)

from tests.support import (StubModel, host_config, make_config, wait_until)

MODEL = "m1"

# One clock for every direct `cross_view` call: the coverage check compares
# `data_since` with `now - window_seconds`, so a test that does not pin `now`
# measures the wall clock instead of the fixture (issue #269).
NOW = 2_000_000.0

# What the brief asks for, written out: five periods, two of them comparable.
EXPECTED = {"15m": None, "24h": None, "7d": "7d", "30d": "30d", "reset": None}


def _seed_coverage(stats: HostStats, period: str, *, now: float = NOW) -> None:
    """Put one hour bucket at the window's start: the ledger covers the span."""
    slot = int((now - period_seconds(period)) // 3600)
    stats.hosts["node-a"].buckets_h[slot] = {"requests": 1}


# ---------------------------------------------------------------------------
# 1. the mapping
# ---------------------------------------------------------------------------
def test_the_mapping_is_one_table_and_covers_all_five_periods():
    """One lookup, no chain of ifs — and every token the block can send."""
    assert set(NODE_RANGES) == set(PERIODS) | {PERIOD_RESET}
    for period, expected in EXPECTED.items():
        assert node_range(period) == expected, period
    # A typo is a KeyError, not "the node cannot answer this": the two are
    # different statements and only one of them is true for `1h`.
    with pytest.raises(KeyError):
        node_range("1h")


def test_only_the_two_comparable_periods_keep_the_block_span():
    """`7d` and `30d` are the same span on both sides; the other three are not."""
    for period in ("7d", "30d"):
        assert node_range(period) == period
        assert period_seconds(period) > 0
    for period in ("15m", "24h", "reset"):
        assert node_range(period) is None


# ---------------------------------------------------------------------------
# 2. the payload contract
# ---------------------------------------------------------------------------
def _stats() -> HostStats:
    stats = HostStats(["node-a", "node-b"], persist=False)
    stats.set_cross(
        [{"name": "node-a", "requests": 884, "prefill_seconds": 2210.0,
          "generation_seconds": 6902.0},
         {"name": "node-b", "requests": 401, "prefill_seconds": 3098.0,
          "generation_seconds": 4110.0}],
        range_name="7d", at=2_000.0, error=None)
    return stats


def test_a_comparable_period_carries_the_nodes_answer_and_its_span():
    stats = _stats()
    _seed_coverage(stats, "7d")
    cross = stats.cross_view("7d", now=NOW)
    assert set(cross) == {"period", "range", "comparable", "reason",
                          "hosts", "total", "at", "error",
                          "coverage_seconds", "window_seconds"}, sorted(cross)
    assert cross["period"] == "7d"
    assert cross["range"] == "7d"
    assert cross["comparable"] is True
    assert cross["reason"] is None
    assert cross["total"]["requests"] == 1285
    assert [row["name"] for row in cross["hosts"]] == ["node-a", "node-b"]
    assert cross["at"] == 2_000.0
    assert cross["error"] is None
    assert cross["coverage_seconds"] == period_seconds("7d")
    assert cross["window_seconds"] == period_seconds("7d")


def test_a_period_without_a_node_range_says_so_and_shows_no_number():
    """`15m`, `24h` and `reset`: no figure that could be read as the block's."""
    stats = _stats()
    for period in ("15m", "24h", "reset"):
        cross = stats.cross_view(period, now=NOW)
        assert cross["period"] == period
        assert cross["range"] is None
        assert cross["comparable"] is False
        assert cross["reason"] == CROSS_REASON_NO_RANGE
        assert cross["hosts"] == []
        assert cross["total"] == {key: 0 for key in CROSS_FIELDS}
        assert cross["at"] is None
        # An unavailable span is not a failed read.
        assert cross["error"] is None


def test_a_comparable_range_that_was_not_read_yet_is_not_an_error():
    """Before the first read: comparable, empty, `at: None`, `error: None`."""
    stats = HostStats(["node-a"], persist=False)
    _seed_coverage(stats, "30d")
    cross = stats.cross_view("30d", now=NOW)
    assert cross["comparable"] is True and cross["range"] == "30d"
    assert cross["hosts"] == [] and cross["at"] is None
    assert cross["error"] is None


def test_the_two_states_keep_the_keys_the_page_always_had():
    """`hosts`, `total`, `at` and `error` stay — only the meaning is new."""
    stats = _stats()
    for period in EXPECTED:
        cross = stats.cross_view(period, now=NOW)
        for key in ("hosts", "total", "at", "error"):
            assert key in cross, (period, key)
        assert set(cross["total"]) == set(CROSS_FIELDS)


# ---------------------------------------------------------------------------
# 3. the cache, per node range
# ---------------------------------------------------------------------------
def _models() -> list[StubModel]:
    return [StubModel(id=MODEL, loaded=True, estimated_size=100_000_000_000)]


def _cfg(tmp_path, hosts):
    cfg = make_config(hosts)
    cfg.auth = AuthConfig(enabled=False, keys_file=str(tmp_path / "keys.yaml"),
                          admin_key="test-admin-key")
    cfg.replication = ReplicationConfig(admin_key="omlx-admin-key")
    # Short tick so the sampler does not outrun the assertions; the cross
    # interval is floored at 60 s by `_cross_interval`, which is what the
    # "at most once per interval" tests rely on.
    cfg.discovery = DiscoveryConfig(interval_seconds=0.5, timeout_seconds=2.0)
    return cfg


async def test_a_second_range_does_not_refetch_the_first(
        tmp_path, stub_factory, ripple_factory):
    """7 d and 30 d are two blobs with two clocks; neither ages the other."""
    stub = stub_factory(models=_models(), usage_requests=431)
    cfg = _cfg(tmp_path, [host_config("A", stub.url, node_id=stub.state.node_id)])
    harness = await ripple_factory(cfg)
    ripple = harness.ripple

    assert await ripple._refresh_cross("7d") is True
    assert await ripple._refresh_cross("30d") is True
    assert stub.state.usage_ranges == ["7d", "30d"]
    # Both are fresh: a second call within the interval asks nobody.
    assert await ripple._refresh_cross("7d") is False
    assert await ripple._refresh_cross("30d") is False
    assert stub.state.usage_ranges == ["7d", "30d"]
    # …and both blobs are still there, each under its own range.
    assert set(ripple.host_stats.cross) == {"7d", "30d"}
    assert ripple.host_stats.cross_view("7d")["range"] == "7d"
    assert ripple.host_stats.cross_view("30d")["range"] == "30d"


async def test_the_interval_is_charged_per_range(
        tmp_path, stub_factory, ripple_factory):
    """An expired 7 d clock refetches 7 d — and leaves the fresh 30 d alone."""
    stub = stub_factory(models=_models(), usage_requests=431)
    cfg = _cfg(tmp_path, [host_config("A", stub.url, node_id=stub.state.node_id)])
    harness = await ripple_factory(cfg)
    ripple = harness.ripple

    assert await ripple._refresh_cross("7d") is True
    assert await ripple._refresh_cross("30d") is True
    # Age only the 7 d clock past its own interval.
    ripple._cross_at["7d"] = time.time() - ripple._cross_interval() - 1.0
    assert await ripple._refresh_cross("7d") is True
    assert stub.state.usage_ranges == ["7d", "30d", "7d"]
    assert await ripple._refresh_cross("30d") is False
    assert stub.state.usage_ranges == ["7d", "30d", "7d"]


# ---------------------------------------------------------------------------
# 4. through `/healthz`: what the page actually receives
# ---------------------------------------------------------------------------
async def test_a_period_without_a_node_range_asks_the_node_nothing(
        tmp_path, stub_factory, ripple_factory):
    """`24h` and `reset` are not comparable — and must not cost a request."""
    stub = stub_factory(models=_models(), usage_requests=431)
    cfg = _cfg(tmp_path, [host_config("A", stub.url, node_id=stub.state.node_id)])
    harness = await ripple_factory(cfg)

    for period in ("24h", "15m", "reset"):
        load = (await harness.healthz(period=period))["load"]
        assert load["period"] == period
        assert load["cross"]["comparable"] is False
        assert load["cross"]["reason"] == CROSS_REASON_NO_RANGE
        assert load["cross"]["range"] is None
        assert load["cross"]["error"] is None
    assert stub.state.usage_ranges == [], "a range nobody can compare was read"


async def test_the_healthz_period_reads_its_own_range_and_names_its_short_ledger(
        tmp_path, stub_factory, ripple_factory):
    """`?period=30d` reads `range=30d` once and reports it with the numbers.

    A test ledger is seconds old, so the node's 30 d span meets a block that
    covers a few seconds of it: `ledger_shorter`, not `comparable` (issue #269).
    The node's answer is still there — it is the *reading against the block*
    that the payload refuses.
    """
    stub = stub_factory(models=_models(), usage_requests=431,
                        usage_prefill_seconds=1400.5,
                        usage_generation_seconds=4700.5)
    cfg = _cfg(tmp_path, [host_config("A", stub.url, node_id=stub.state.node_id)])
    harness = await ripple_factory(cfg)

    await harness.healthz(period="30d")
    await wait_until(lambda: "30d" in harness.ripple.host_stats.cross, timeout=10)
    load = (await harness.healthz(period="30d"))["load"]
    cross = load["cross"]
    assert cross["period"] == "30d" and cross["range"] == "30d"
    assert cross["comparable"] is False
    assert cross["reason"] == CROSS_REASON_LEDGER_SHORTER
    assert cross["total"]["requests"] == 431
    assert cross["hosts"][0]["prefill_seconds"] == pytest.approx(1400.5)
    assert cross["window_seconds"] == period_seconds("30d")
    assert cross["coverage_seconds"] < cross["window_seconds"]
    assert cross["error"] is None
    # One read, not one per poll.
    assert stub.state.usage_ranges == ["30d"]


async def test_switching_periods_keeps_the_other_range_cached(
        tmp_path, stub_factory, ripple_factory):
    """A look at 30 d must not discard the 7 d blob — the brief's third point."""
    stub = stub_factory(models=_models(), usage_requests=431)
    cfg = _cfg(tmp_path, [host_config("A", stub.url, node_id=stub.state.node_id)])
    harness = await ripple_factory(cfg)

    await harness.healthz(period="7d")
    await wait_until(lambda: "7d" in harness.ripple.host_stats.cross, timeout=10)
    await harness.healthz(period="30d")
    await wait_until(lambda: "30d" in harness.ripple.host_stats.cross, timeout=10)
    seven = (await harness.healthz(period="7d"))["load"]["cross"]
    assert seven["range"] == "7d" and seven["total"]["requests"] == 431
    assert stub.state.usage_ranges == ["7d", "30d"]
