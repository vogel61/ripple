"""Stream-seconds per (host, model) bucket (issue #146).

The ledger already keeps work per (host, model) and minute/hour. To measure
the split by time rather than by thread count, a minute also needs the mean
number of streams that ran in it: `stream_seconds` is Σ n · dt over the probe
ticks (left Riemann, like the states), so

    n_mean = stream_seconds / host.buckets_m[slot].sampled_seconds
    r      = completion_tokens / generation_seconds

can be read from the same bucket. These tests pin the arithmetic, the clock
rule, rollover, persistence, reset and that the snapshot shape is unchanged.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from ripple.host_stats import STATES, WORK, HostStats
from ripple.hosts import PHASE_PP, PHASE_TG, HostRuntime

from tests.support import host_config


def _ledger(tmp_path: Path | None = None) -> HostStats:
    if tmp_path is None:
        return HostStats(["A", "B"], persist=False)
    return HostStats(["A", "B"], path=tmp_path / "hs.json", persist=True,
                     flush_seconds=0.0)


def _row(ledger: HostStats, name: str = "A"):
    return ledger.hosts[name]


# ---------------------------------------------------------------------------
# The arithmetic of a tick
# ---------------------------------------------------------------------------
def test_two_streams_over_ten_seconds_charge_twenty_stream_seconds():
    """n = 2 observed at the first tick, held for the 10 s until the second."""
    ledger = _ledger()
    ledger.sample_streams({"A": {"m": 2}}, now=1000.0)   # observation only
    assert _row(ledger).models_m == {} and _row(ledger).models_h == {}
    ledger.sample_streams({"A": {"m": 2}}, now=1010.0)
    minute = int(1010.0) // 60
    hour = int(1010.0) // 3600
    assert _row(ledger).models_m["m"][minute]["stream_seconds"] == pytest.approx(20.0)
    assert _row(ledger).models_h["m"][hour]["stream_seconds"] == pytest.approx(20.0)


def test_the_previous_ticks_streams_are_charged_not_the_current_ones():
    """Left Riemann: the interval is charged with what was seen at its start."""
    ledger = _ledger()
    ledger.sample_streams({"A": {"m": 2}}, now=990.0)
    ledger.sample_streams({"A": {"m": 1}}, now=1000.0)   # charges 2 * 10 = 20
    ledger.sample_streams({"A": {"m": 1}}, now=1010.0)   # charges 1 * 10 = 10
    slot = int(1010.0) // 60
    assert _row(ledger).models_m["m"][slot]["stream_seconds"] == pytest.approx(30.0)


def test_a_tick_with_zero_streams_adds_nothing_and_creates_no_bucket():
    ledger = _ledger()
    ledger.sample_streams({"A": {"m": 2}}, now=990.0)
    ledger.sample_streams({"A": {"m": 0}}, now=1000.0)   # charges 2 * 10 = 20
    ledger.sample_streams({"A": {"m": 0}}, now=1010.0)   # 0 * 10: nothing
    slot = int(1010.0) // 60
    assert _row(ledger).models_m["m"][slot]["stream_seconds"] == pytest.approx(20.0)
    # A model that was only ever seen at n = 0 has no bucket at all.
    ledger.sample_streams({"A": {"idle": 0}}, now=1030.0)
    assert "idle" not in _row(ledger).models_m


def test_minute_and_hour_rollover_charges_the_slot_of_the_current_tick():
    """The interval is booked at `now`, the same instant as the states."""
    ledger = _ledger()
    t0, t1 = 8395.0, 8405.0          # crosses minute 139 -> 140, same hour
    assert int(t0) // 60 == 139 and int(t1) // 60 == 140
    ledger.sample_streams({"A": {"m": 2}}, now=t0)
    ledger.sample_streams({"A": {"m": 2}}, now=t1)
    assert 139 not in _row(ledger).models_m["m"]
    assert _row(ledger).models_m["m"][140]["stream_seconds"] == pytest.approx(20.0)

    ledger = _ledger()
    t0, t1 = 10795.0, 10805.0        # crosses hour 2 -> 3
    assert int(t0) // 3600 == 2 and int(t1) // 3600 == 3
    ledger.sample_streams({"A": {"m": 1}}, now=t0)
    ledger.sample_streams({"A": {"m": 1}}, now=t1)
    assert 2 not in _row(ledger).models_h["m"]
    assert _row(ledger).models_h["m"][3]["stream_seconds"] == pytest.approx(10.0)


def test_a_host_missing_from_a_tick_charges_nothing_new():
    """No answer at the previous tick means no observation to charge."""
    ledger = _ledger()
    ledger.sample_streams({"A": {"m": 2}}, now=980.0)
    ledger.sample_streams({}, now=990.0)                  # A missing: charges 20
    slot = int(990.0) // 60
    assert _row(ledger).models_m["m"][slot]["stream_seconds"] == pytest.approx(20.0)
    ledger.sample_streams({"A": {"m": 1}}, now=1000.0)    # nothing new: A was missing
    assert _row(ledger).models_m["m"][slot]["stream_seconds"] == pytest.approx(20.0)
    ledger.sample_streams({"A": {"m": 1}}, now=1010.0)    # now 1 * 10 is charged
    assert _row(ledger).models_m["m"][slot]["stream_seconds"] == pytest.approx(30.0)


def test_a_host_that_never_answered_contributes_nothing():
    ledger = _ledger()
    ledger.sample_streams({"A": {"m": 1}}, now=1000.0)
    ledger.sample_streams({"A": {"m": 1}}, now=1010.0)
    assert "B" not in ledger.hosts or ledger.hosts["B"].models_m == {}


def test_stream_seconds_sits_beside_work_in_the_same_model_bucket():
    """The two quotients the field exists for come from the same row."""
    ledger = _ledger()
    ledger.record("A", usage={"prompt_tokens": 10, "completion_tokens": 40,
                              "prompt_eval_duration": 0.1,
                              "generation_duration": 2.0},
                  client_seconds=2.1, model="m", at=1000.0)
    ledger.sample({"A": "decode"}, now=1000.0)
    ledger.sample({"A": "decode"}, now=1010.0)
    ledger.sample_streams({"A": {"m": 2}}, now=1000.0)
    ledger.sample_streams({"A": {"m": 2}}, now=1010.0)
    slot = int(1010.0) // 60
    row = _row(ledger).models_m["m"][slot]
    host_row = _row(ledger).buckets_m[slot]
    assert row["stream_seconds"] == pytest.approx(20.0)
    assert row["completion_tokens"] == 40
    assert row["generation_seconds"] == pytest.approx(2.0)
    assert host_row["sampled_seconds"] == pytest.approx(10.0)
    assert row["stream_seconds"] / host_row["sampled_seconds"] == pytest.approx(2.0)
    assert row["completion_tokens"] / row["generation_seconds"] == pytest.approx(20.0)


# ---------------------------------------------------------------------------
# Persistence, reset, snapshot shape
# ---------------------------------------------------------------------------
def test_stream_seconds_round_trips_through_the_file(tmp_path):
    base = time.time()
    ledger = _ledger(tmp_path)
    ledger.sample_streams({"A": {"m": 2}}, now=base)
    ledger.sample_streams({"A": {"m": 2}}, now=base + 10.0)
    ledger.flush(force=True, now=base + 20.0)

    raw = json.loads((tmp_path / "hs.json").read_text(encoding="utf-8"))
    slot = str(int(base + 10.0) // 60)
    assert raw["hosts"][0]["models_m"]["m"][slot]["stream_seconds"] == pytest.approx(20.0)
    assert raw["hosts"][0]["models_h"]["m"][str(int(base + 10.0) // 3600)][
        "stream_seconds"] == pytest.approx(20.0)

    second = _ledger(tmp_path)
    second.load()
    slot_int = int(base + 10.0) // 60
    assert second.hosts["A"].models_m["m"][slot_int]["stream_seconds"] == pytest.approx(20.0)
    hour_int = int(base + 10.0) // 3600
    assert second.hosts["A"].models_h["m"][hour_int]["stream_seconds"] == pytest.approx(20.0)


def test_an_unknown_field_in_the_model_buckets_is_dropped_on_load(tmp_path):
    path = tmp_path / "hs.json"
    slot = int(time.time()) // 60
    path.write_text(json.dumps({
        "version": 1, "started_at": 1000.0, "reset_at": None,
        "sampled_seconds": 0.0,
        "hosts": [{"name": "A", "models_m": {"m": {str(slot): {
            "stream_seconds": 20.0, "bogus": 5}}}, "models_h": {}}],
    }), encoding="utf-8")
    ledger = _ledger(tmp_path)
    ledger.load()
    row = ledger.hosts["A"].models_m["m"][slot]
    assert row == {"stream_seconds": 20.0}


def test_reset_zeroes_stream_seconds_and_the_sampling_clock(tmp_path):
    ledger = _ledger(tmp_path)
    ledger.sample_streams({"A": {"m": 2}}, now=1000.0)
    ledger.sample_streams({"A": {"m": 2}}, now=1010.0)
    assert ledger.hosts["A"].models_m
    ledger.reset(now=2000.0)
    assert ledger.hosts["A"].models_m == {}
    assert ledger.hosts["A"].models_h == {}
    # After a reset the next tick is a first tick again: observation only.
    ledger.sample_streams({"A": {"m": 2}}, now=2010.0)
    assert ledger.hosts["A"].models_m == {}
    ledger.sample_streams({"A": {"m": 2}}, now=2020.0)
    slot = int(2020.0) // 60
    assert ledger.hosts["A"].models_m["m"][slot]["stream_seconds"] == pytest.approx(20.0)


def test_snapshot_shape_is_unchanged_and_ignores_stream_seconds():
    ledger = _ledger()
    ledger.sample_streams({"A": {"m": 2}}, now=1000.0)
    ledger.sample_streams({"A": {"m": 2}}, now=1010.0)
    for period in ("reset", "15m"):
        snap = ledger.snapshot(now=1010.0, period=period)
        for row in snap["hosts"]:
            # `models` (issue #343) is the per-(node, model) work of the same
            # span; `stream_seconds` is still not a column of any row.
            assert set(row) == ({"name"} | set(WORK) | set(STATES)
                                | {"sampled_seconds", "maintenance_seconds",
                                   "models"})
            assert "stream_seconds" not in row
            assert row["models"] == {}
        for row in snap["models"]:
            assert set(row) == {"name"} | set(WORK)
            assert "stream_seconds" not in row
        assert "stream_seconds" not in snap["total"]


# ---------------------------------------------------------------------------
# What the tick feeds: HostRuntime.stream_counts
# ---------------------------------------------------------------------------
def test_stream_counts_uses_the_same_candidates_as_the_series():
    host = HostRuntime(cfg=host_config("A", "http://127.0.0.1:9"), client=None)
    host.phases = {"m1": {PHASE_PP: 1, PHASE_TG: 1}, "m2": {PHASE_TG: 2}}
    host._seen = {"m3"}
    assert host.stream_counts() == {"m1": 2, "m2": 2}
    host._utility_models.add("m2")
    assert host.stream_counts() == {"m1": 2}
    host.status = "down"
    assert host.stream_counts() == {}
