"""Issue #269: comparability needs the ledger's coverage, not only the spans.

#268 coupled the cross-check to the selected period: only `7d` and `30d` name
the same span as the node. That was true about the *spans* and false about the
*reading*: a ledger whose bucket maps started yesterday covers 4.2 h of a
168 h window, and 6 against 20 463 is not a gap between two books of the same
week — it is one book that begins later.

This file holds what the fix promises:

- `comparable` is a conjunction: the node has the span **and** `data_since`
  reaches back to `now - window_seconds`, with one bucket of slack;
- the third state has its own token (`ledger_shorter`) and the two numbers that
  explain it (`coverage_seconds`, `window_seconds`);
- `no_node_range` keeps its meaning, `error` keeps its meaning, and none of the
  three states is an error;
- `snapshot` hands the cross-check its own `data_since` and clock, so the row
  and the block cannot disagree about when the ledger begins.
"""

from __future__ import annotations

from ripple.host_stats import (CROSS_REASON_LEDGER_SHORTER, CROSS_REASON_NO_RANGE,
                               HOUR, HostStats, cross_tolerance, period_seconds)

NOW = 1_763_000_000.0
WEEK = period_seconds("7d")
MONTH = period_seconds("30d")
SHORT = 4.2 * 3600.0            # the live instance's 4.2 h of ledger history


def _stats(*, bucket_at: float | None = None) -> HostStats:
    """One node with one read of the 7 d range; optionally one bucket in the map."""
    stats = HostStats(["node-a"], persist=False)
    stats.started_at = NOW - 30 * 24 * 3600.0      # the process is old
    stats.set_cross(
        [{"name": "node-a", "requests": 20_463, "prefill_seconds": 84_928.0,
          "generation_seconds": 176_192.0}],
        range_name="7d", at=NOW - 120.0, error=None)
    if bucket_at is not None:
        stats.hosts["node-a"].buckets_h[int(bucket_at) // HOUR] = {"requests": 1}
    return stats


# ---------------------------------------------------------------------------
# 1. the rule
# ---------------------------------------------------------------------------
def test_a_ledger_that_begins_inside_the_window_is_not_comparable():
    """4.2 h of a week: the spans match, the books do not (issue #269)."""
    stats = _stats()
    cross = stats.cross_view("7d", now=NOW, data_since=NOW - SHORT)
    assert cross["comparable"] is False
    assert cross["reason"] == CROSS_REASON_LEDGER_SHORTER
    assert cross["range"] == "7d"


def test_a_ledger_that_reaches_the_window_start_is_comparable():
    """The same read, once the history is old enough: two books, one span."""
    stats = _stats()
    cross = stats.cross_view("7d", now=NOW, data_since=NOW - WEEK)
    assert cross["comparable"] is True
    assert cross["reason"] is None
    assert cross["range"] == "7d"


def test_the_boundary_bucket_is_one_bucket_of_slack_and_not_two():
    """`data_since` is a bucket start: the boundary slot must not flip the row.

    Exactly one hour inside the window is still comparable (the slot is the
    hour that *contains* the window's start); one second more is not. Without
    the slack the answer would change at every tick of the boundary bucket.
    """
    assert cross_tolerance("7d") == HOUR
    stats = _stats()
    at_edge = stats.cross_view("7d", now=NOW, data_since=NOW - WEEK + HOUR)
    assert at_edge["comparable"] is True and at_edge["reason"] is None
    just_past = stats.cross_view("7d", now=NOW, data_since=NOW - WEEK + HOUR + 1)
    assert just_past["comparable"] is False
    assert just_past["reason"] == CROSS_REASON_LEDGER_SHORTER


def test_a_ledger_older_than_the_window_is_comparable():
    """More history than asked for is not a problem — only less is."""
    stats = _stats()
    cross = stats.cross_view("7d", now=NOW, data_since=NOW - MONTH)
    assert cross["comparable"] is True
    assert cross["coverage_seconds"] == WEEK, "coverage is capped at the window"


def test_the_oldest_bucket_is_what_decides_when_nothing_is_passed():
    """Called on its own, the row reads `data_since` the way `snapshot` does."""
    start = NOW - SHORT
    stats = _stats(bucket_at=start)
    oldest = int(start) // HOUR * HOUR          # `_oldest_bucket` returns a slot start
    cross = stats.cross_view("7d", now=NOW)
    assert cross["coverage_seconds"] == round(NOW - oldest, 3)
    assert cross["reason"] == CROSS_REASON_LEDGER_SHORTER


# ---------------------------------------------------------------------------
# 2. the payload of the third state
# ---------------------------------------------------------------------------
def test_the_third_state_carries_both_numbers_and_the_nodes_own_answer():
    """`coverage_seconds`/`window_seconds` explain it; `hosts` stays real."""
    stats = _stats()
    cross = stats.cross_view("7d", now=NOW, data_since=NOW - SHORT)
    assert set(cross) == {"period", "range", "comparable", "reason",
                          "hosts", "total", "at", "error",
                          "coverage_seconds", "window_seconds"}, sorted(cross)
    assert cross["coverage_seconds"] == SHORT
    assert cross["window_seconds"] == WEEK
    assert cross["total"]["requests"] == 20_463
    assert [row["name"] for row in cross["hosts"]] == ["node-a"]
    assert cross["at"] == NOW - 120.0
    # A short ledger is not a failed read, and the row is not an error state.
    assert cross["error"] is None


def test_a_failed_read_keeps_its_error_and_still_names_the_short_ledger():
    """`error` means "a node read failed" — it does not replace the reason."""
    stats = _stats()
    stats.set_cross([{"name": "node-a", "requests": 0}], range_name="7d",
                    at=NOW - 120.0, error="node-a: ConnectError")
    cross = stats.cross_view("7d", now=NOW, data_since=NOW - SHORT)
    assert cross["error"] == "node-a: ConnectError"
    assert cross["reason"] == CROSS_REASON_LEDGER_SHORTER
    assert cross["comparable"] is False


def test_the_no_range_state_keeps_its_token_and_gains_the_same_two_numbers():
    """`15m`, `24h`, `reset`: still `no_node_range`, still no figure."""
    stats = _stats()
    for period in ("15m", "24h", "reset"):
        cross = stats.cross_view(period, now=NOW, data_since=NOW - SHORT)
        assert cross["reason"] == CROSS_REASON_NO_RANGE
        assert cross["range"] is None and cross["hosts"] == []
        assert cross["total"]["requests"] == 0
        assert cross["window_seconds"] == (
            period_seconds(period) if period != "reset"
            else NOW - stats.started_at)


# ---------------------------------------------------------------------------
# 3. one clock, one data_since — `snapshot` and the row agree
# ---------------------------------------------------------------------------
def test_snapshot_hands_the_cross_check_its_own_data_since():
    """The block and the row must not disagree about when the ledger begins."""
    start = NOW - SHORT
    stats = _stats(bucket_at=start)
    load = stats.snapshot(now=NOW, period="7d")
    assert load["cross"]["coverage_seconds"] == round(NOW - load["data_since"], 3)
    assert load["cross"]["window_seconds"] == load["window_seconds"]
    assert load["cross"]["reason"] == CROSS_REASON_LEDGER_SHORTER


def test_a_covered_snapshot_is_comparable_through_the_same_path():
    stats = _stats(bucket_at=NOW - WEEK)
    load = stats.snapshot(now=NOW, period="7d")
    assert load["cross"]["comparable"] is True
    assert load["cross"]["reason"] is None
    assert load["cross"]["coverage_seconds"] == load["window_seconds"]
