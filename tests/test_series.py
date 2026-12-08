"""The tachograph's ring (issue #83): 5 s buckets, bounded, honest gaps.

The buffer is per (host, model), lives in memory only, and is filled by the
refresh tick that already holds the two numbers (`n` from the phase bookkeeping,
`rate` from `tg_tps`) — no second loop, no extra request to the node. What the
tests below pin down is the contract, not the implementation: samples inside one
bucket are averaged, the oldest bucket falls out when the ring is full, a bucket
without a sample is `null`, and an instance that has not run anything serves an
empty list rather than `null`.
"""

from __future__ import annotations

import time

import httpx
import pytest

from ripple.config import DiscoveryConfig
from ripple.hosts import PHASE_PP, HostRuntime, SeriesRing
from ripple.stats import BUCKET_SECONDS, SERIES_BUCKETS, SERIES_WINDOW_SECONDS

from tests.support import host_config, host_row, make_config, stub_model_loaded


def _host(client: httpx.AsyncClient) -> HostRuntime:
    return HostRuntime(cfg=host_config("A", "http://127.0.0.1:9"), client=client)


# ---------------------------------------------------------------------------
# Bucketing
# ---------------------------------------------------------------------------
def test_two_samples_in_the_same_bucket_are_averaged_not_overwritten():
    """At a 2 s poll and a 5 s bucket, two samples share a bucket by design."""
    ring = SeriesRing()
    ring.add("m", 1, 30.0, now=1000.0)
    ring.add("m", 3, 40.0, now=1002.0)          # same bucket (200)

    entry = ring.digest(window_s=5, now=1002.0)[0]
    assert entry["n"] == [2]                     # not 1, and not the last 3
    assert entry["per_thread"] == [35.0]         # not 30, not 40
    assert entry["total"] == [70.0]              # 2 × 35


def test_a_later_bucket_is_a_new_point_oldest_first():
    ring = SeriesRing()
    ring.add("m", 1, 30.0, now=1000.0)           # bucket 200
    ring.add("m", 2, 20.0, now=1005.0)           # bucket 201

    entry = ring.digest(window_s=10, now=1005.0)[0]
    assert entry["n"] == [1, 2]
    assert entry["per_thread"] == [30.0, 20.0]
    assert entry["total"] == [30.0, 40.0]


def test_the_ring_keeps_the_newest_sample_time():
    """`last_at` is the ring's one clock: the newest *kept* sample (issue #237).

    The aggregate's `age_s` is read from it, so it has to be the newest sample of
    any kind — a `0` sample included, because "nothing ran" is a measurement.
    A sample dropped for an NTP step back must not move it, and `window_of()`
    has to name the window `digest()` actually reports, empty ring included.
    """
    ring = SeriesRing()
    assert ring.last_at is None
    assert ring.window_of() == SERIES_WINDOW_SECONDS

    ring.add("m1", 1, 30.0, now=1000.0)
    assert ring.last_at == 1000.0
    ring.add("m1", 1, 30.0, now=1002.0)          # same bucket: still a sample
    assert ring.last_at == 1002.0
    ring.add("m2", 0, None, now=1010.0)          # idle model, newer sample
    assert ring.last_at == 1010.0

    ring.add("m1", 5, 30.0, now=990.0)           # clock stepped back: dropped
    assert ring.last_at == 1010.0
    # The dropped sample did not fold into m1's bucket 200 either: m1 has no
    # bucket inside this 5 s window at all.
    assert [e["model"] for e in ring.digest(5, now=1010.0)] == ["m2"]

    entry = ring.digest(window_s=5, now=1010.0)[0]
    assert ring.window_of(5) == entry["window_s"] == BUCKET_SECONDS
    assert ring.window_of(100_000) == SERIES_BUCKETS * BUCKET_SECONDS
    assert ring.window_of() == SERIES_WINDOW_SECONDS


# ---------------------------------------------------------------------------
# Bound
# ---------------------------------------------------------------------------
def test_after_a_full_ring_the_oldest_bucket_falls_out_and_the_length_stays():
    """Length, not shape: 720 buckets, one more sample, still 720."""
    ring = SeriesRing()
    for i in range(SERIES_BUCKETS + 1):
        ring.add("m", 1, float(i + 1), now=i * BUCKET_SECONDS)

    held = ring._by_model["m"]
    assert len(held) == SERIES_BUCKETS
    assert held[0].index == 1                    # bucket 0 was dropped

    entry = ring.digest(window_s=SERIES_BUCKETS * BUCKET_SECONDS,
                        now=SERIES_BUCKETS * BUCKET_SECONDS)[0]
    assert len(entry["n"]) == len(entry["total"]) == len(entry["per_thread"]) == SERIES_BUCKETS
    assert entry["per_thread"][0] == 2.0         # the first surviving sample
    assert entry["per_thread"][-1] == float(SERIES_BUCKETS + 1)


def test_a_model_outside_the_served_window_is_not_served_at_all():
    """An all-`null` line is noise: the entry disappears with its data."""
    ring = SeriesRing()
    ring.add("m", 1, 30.0, now=0.0)

    assert ring.digest(window_s=900, now=10_000.0) == []


def test_the_ring_prunes_a_model_that_left_the_horizon():
    ring = SeriesRing()
    ring.add("m", 1, 30.0, now=0.0)
    ring.digest(window_s=900, now=(SERIES_BUCKETS + 10) * BUCKET_SECONDS)

    assert ring.models() == []


# ---------------------------------------------------------------------------
# Gap and empty
# ---------------------------------------------------------------------------
def test_a_bucket_without_a_sample_is_null_and_the_arrays_stay_aligned():
    ring = SeriesRing()
    ring.add("m", 2, 30.0, now=0.0)              # bucket 0
    ring.add("m", 4, 20.0, now=15.0)             # bucket 3

    entry = ring.digest(window_s=20, now=15.0)[0]   # buckets 0..3
    assert entry["n"] == [2, None, None, 4]
    assert entry["total"] == [60.0, None, None, 80.0]
    assert entry["per_thread"] == [30.0, None, None, 20.0]
    assert (len(entry["n"]) == len(entry["total"])
            == len(entry["per_thread"]) == 4)


async def test_an_instance_with_no_samples_serves_an_empty_list_not_null():
    """A restart clears the ring — and that reads as \"no history\", not as a gap."""
    async with httpx.AsyncClient() as client:
        host = _host(client)
        entries, node = host.series_bundle()
        assert entries == []
        assert host.series_ring.digest() == []
        # The empty ring has a window too, and no bucket to point at.
        assert node["models"] == 0
        assert node["bucket"] is None
        assert node["window_s"] == SERIES_WINDOW_SECONDS


# ---------------------------------------------------------------------------
# Who fills it
# ---------------------------------------------------------------------------
async def test_the_host_samples_every_tick_but_only_what_has_a_rate():
    """`n = 0` is a point (the host is idle), a missing rate is not (it is unknown)."""
    async with httpx.AsyncClient() as client:
        host = _host(client)
        host._sample_series(now=1000.0)                  # nothing measured yet
        assert host.series_ring.digest(5, now=1000.0) == []

        host.metrics["m1"] = {"tg_tps": 30.0}            # measured once, now idle
        host._sample_series(now=1000.0)
        idle = host.series_ring.digest(5, now=1000.0)[0]
        assert idle["n"] == [0]
        assert idle["total"] == [0.0]
        # The rate belongs to the request that has *ended*: no stream, no rate.
        assert idle["per_thread"] == [None]

        host.begin_phase("m1")                           # dispatch …
        host.note_first_token("m1")                      # … first token: streaming
        host._sample_series(now=1005.0)
        host.metrics["m1"]["tg_tps"] = 40.0
        host._sample_series(now=1007.0)                  # same bucket, second sample

        entry = host.series_ring.digest(10, now=1007.0)[0]
        assert entry["n"] == [0, 1]                      # buckets 200 and 201
        # Both samples in bucket 201 had a stream running, so both rates count:
        # (30 + 40) / 2. The idle bucket above contributed none.
        assert entry["per_thread"] == [None, 35.0]
        assert entry["total"] == [0.0, 35.0]             # 0, 1 × 35


async def test_the_sampler_records_a_model_that_is_only_in_phases():
    """A first request has streams and no `metrics` key — and is not invisible.

    `metrics` only gets a key in `record_rate`, i.e. after oMLX reported a
    decode rate. The sampler must still see the model, with `rate=None`: the
    bucket then says `n > 0, total = None` ("working, rate unknown") instead of
    the node reading `0.0 tok/s` beside `inflight 1`.
    """
    async with httpx.AsyncClient() as client:
        host = _host(client)
        assert host.metrics == {}

        host.begin_phase("m1")                           # dispatch, no rate yet
        host.note_first_token("m1")
        assert "m1" in host.phases and "m1" not in host.metrics

        host._sample_series(now=1000.0)
        series = host.series_ring.digest(5, now=1000.0)
        assert [entry["model"] for entry in series] == ["m1"]
        entry = series[0]
        assert entry["n"] == [1]                         # it ran
        assert entry["total"] == [None]                  # with no rate to report
        assert entry["per_thread"] == [None]
        assert entry["held"] == [False]


async def test_an_embedding_request_never_enters_the_series():
    """Utility work is not a chat thread, by either of the two predicates.

    The dispatcher classifies by path **or** by a host's model type, so a model
    the node types `embedding` must be filtered on the type, and an embeddings
    call to a model whose type is empty must be filtered on the note the
    dispatch site leaves. Neither source alone covers both.
    """
    async with httpx.AsyncClient() as client:
        host = _host(client)
        host.listed_types["embed"] = "embedding"         # the node's own word
        host.begin_phase("embed")
        host.note_first_token("embed")
        host._sample_series(now=1000.0)
        assert host.series_ring.digest(5, now=1000.0) == []

        host.note_utility("ingest")                      # typed "" — path only
        assert host.is_utility_model("ingest")
        host.begin_phase("ingest")
        host._sample_series(now=1000.0)
        assert host.series_ring.digest(5, now=1000.0) == []

        # The filter is not a blanket: an ordinary chat model still samples.
        host.begin_phase("m1")
        host.note_first_token("m1")
        host._sample_series(now=1000.0)
        assert [entry["model"] for entry in host.series_ring.digest(5, now=1000.0)] == ["m1"]


async def test_a_failed_first_request_stops_reading_as_work():
    """The `_seen` path: an abort leaves a model that must be sampled at 0.

    A first request that dies before a rate exists leaves `phases` (`end_phase`
    pops it) and was never in `metrics`. Without `_seen` the last bucket would
    stay `n > 0, total = None` for the whole window and the card would say the
    node is working while it is idle. `n = 0` is the measurement that ends it.
    """
    async with httpx.AsyncClient() as client:
        host = _host(client)
        host.begin_phase("m1")
        host._sample_series(now=1000.0)
        assert host.series_ring.digest(5, now=1000.0)[0]["total"] == [None]

        host.end_phase("m1", PHASE_PP)                   # the request went away
        assert "m1" not in host.phases
        assert "m1" not in host.metrics
        host._sample_series(now=1005.0)

        entry = host.series_ring.digest(10, now=1005.0)[0]
        assert entry["model"] == "m1"
        assert entry["n"] == [1, 0]                      # then, and now
        assert entry["total"] == [None, 0.0]             # unmeasured, then idle
        assert entry["per_thread"] == [None, None]


async def test_a_bucket_with_no_running_stream_never_carries_a_rate():
    """The #83 invariant where it broke: a stale `tg_tps` beside `n = 0`.

    Sampled exactly like the real run did — one measurement, then ticks with
    nothing running — the bucket must say "nothing ran" (`n = 0`, `total = 0.0`)
    and must not repeat the finished request's 55.5 tok/s as a per-thread rate.
    """
    async with httpx.AsyncClient() as client:
        host = _host(client)
        host.record_rate("m1", 55.5)                     # one stream, now over
        assert host.metrics["m1"]["tg_tps"] == 55.5

        host._sample_series(now=1000.0)
        host._sample_series(now=1002.0)                  # same bucket, still idle

        entry = host.series_ring.digest(5, now=1002.0)[0]
        assert entry["n"] == [0]
        assert entry["total"] == [0.0]
        assert entry["per_thread"] == [None]

        for i, count in enumerate(entry["n"]):
            if count == 0:
                assert entry["per_thread"][i] is None
            else:
                assert entry["total"][i] == round(count * entry["per_thread"][i], 1)


async def test_a_down_host_stops_sampling_instead_of_drawing_a_zero():
    """An absent node must not look like an idle one."""
    async with httpx.AsyncClient() as client:
        host = _host(client)
        host.metrics["m1"] = {"tg_tps": 30.0}
        host._sample_series(now=1000.0)
        assert len(host.series_ring.digest(5, now=1000.0)) == 1

        host.status = "down"
        host._sample_series(now=1005.0)
        assert host.series_ring.digest(5, now=1005.0) == []


# ---------------------------------------------------------------------------
# /healthz
# ---------------------------------------------------------------------------
async def test_healthz_carries_the_series_of_a_live_instance(stub_factory, ripple_factory):
    """The payload the page and the optimizer read: 180 points, gaps included."""
    a = stub_factory(models=[stub_model_loaded("m1")])
    harness = await ripple_factory(make_config(
        [host_config("A", a.url, node_id=a.state.node_id, weight=1)],
        # No background tick inside the test: the two samples below are the only
        # ones, so the mean they produce is the mean that is asserted.
        discovery=DiscoveryConfig(interval_seconds=3600)))
    host = harness.host("A")

    # A freshly started instance has history for nothing — `[]`, not `null`.
    assert host_row(await harness.healthz(), "A")["series"] == []

    # One stream, two ticks inside the same bucket. Anchored at the start of the
    # current bucket so the read below lands in it too.
    anchor = (time.time() // BUCKET_SECONDS) * BUCKET_SECONDS
    host.begin_phase("m1")
    host.note_first_token("m1")
    host.metrics["m1"] = {"tg_tps": 30.0}
    host._sample_series(now=anchor)
    host.metrics["m1"]["tg_tps"] = 33.0
    host._sample_series(now=anchor + 1)

    series = host_row(await harness.healthz(), "A")["series"]
    assert len(series) == 1
    entry = series[0]
    assert entry["model"] == "m1"
    assert entry["bucket_s"] == BUCKET_SECONDS == 5
    assert entry["window_s"] == SERIES_WINDOW_SECONDS == 900
    assert (len(entry["n"]) == len(entry["total"])
            == len(entry["per_thread"]) == 180)

    # Exactly one point carries data, and it is the mean of the two samples.
    filled = [i for i, value in enumerate(entry["n"]) if value is not None]
    assert len(filled) == 1
    assert entry["n"][filled[0]] == 1
    assert entry["per_thread"][filled[0]] == 31.5
    assert entry["total"][filled[0]] == 31.5
    # Every other point is a gap in all three arrays — nothing was invented.
    assert all(value is None for i, value in enumerate(entry["total"]) if i != filled[0])

    # `?window=` serves a narrower window from the same ring.
    narrow_resp = await harness.client.get("/healthz", params={"window": 60})
    assert narrow_resp.status_code == 200, narrow_resp.text
    narrow = host_row(narrow_resp.json(), "A")["series"][0]
    assert narrow["window_s"] == 60
    assert len(narrow["n"]) == 12


# ---------------------------------------------------------------------------
# The concurrency curve and the relative load (issue #80)
# ---------------------------------------------------------------------------
def _anchor() -> float:
    """Start of the current 5 s bucket — so `curve()` reads what we seeded."""
    return (time.time() // BUCKET_SECONDS) * BUCKET_SECONDS


def _seed(host: HostRuntime, model: str, samples: list, *, anchor: float) -> None:
    """One entry per bucket, oldest first; each entry is its list of samples.

    Ascending time order on purpose: the ring drops a sample that arrives for a
    bucket older than its last one (the clock-back guard), so a descending seed
    would measure nothing at all.
    """
    for i, bucket in enumerate(samples):
        moment = anchor - (len(samples) - 1 - i) * BUCKET_SECONDS
        for n, rate in bucket:
            host.series_ring.add(model, n, rate, now=moment)


async def test_curve_is_the_mean_rate_per_clean_bucket_at_each_n():
    """Three buckets at `n = 1` are a point; two at `n = 2` are not yet."""
    async with httpx.AsyncClient() as client:
        host = _host(client)
        _seed(host, "m1", [[(1, 80.0)], [(1, 74.0)], [(1, 78.2)],
                           [(2, 40.0)], [(2, 40.0)]], anchor=_anchor())

        curve = host.curve()
        assert curve == {1.0: 77.4}              # (80 + 74 + 78.2) / 3
        assert 2.0 not in curve                  # two buckets are no measurement


async def test_curve_ignores_idle_and_mixed_buckets():
    """`n = 0` (nothing ran) and `n = 1.5` (idle + busy in one 5 s window) are
    artefacts of the bucket width, not concurrency levels the node ran at."""
    async with httpx.AsyncClient() as client:
        host = _host(client)
        _seed(host, "m1", [
            [(1, 70.0)], [(1, 70.0)], [(1, 70.0)],     # three clean buckets
            [(0, None)], [(0, None)], [(0, None)],     # idle: no rate, n = 0
            [(1, 70.0), (2, 70.0)],                    # mixed: n = 1.5
            [(1, 70.0), (2, 70.0)],
            [(1, 70.0), (2, 70.0)],
        ], anchor=_anchor())

        assert host.curve() == {1.0: 70.0}


async def test_a_mixed_bucket_alone_is_no_point_at_all():
    async with httpx.AsyncClient() as client:
        host = _host(client)
        _seed(host, "m1", [[(1, 70.0), (2, 70.0)] for _ in range(4)],
              anchor=_anchor())

        assert host.curve() == {}
        assert host.capability_rate() is None


async def test_capability_rate_is_the_single_stream_point_or_none():
    async with httpx.AsyncClient() as client:
        host = _host(client)
        assert host.capability_rate() is None

        _seed(host, "m1", [[(1, 77.4)] for _ in range(3)]
              + [[(2, 44.0)] for _ in range(3)], anchor=_anchor())
        assert host.capability_rate() == host.curve()[1.0] == 77.4


async def test_relative_load_is_the_served_models_rate_against_the_capability():
    """77.4 tok/s alone against 64.7 tok/s now: 1 − 64.7/77.4 = 0.1641."""
    async with httpx.AsyncClient() as client:
        host = _host(client)
        anchor = _anchor()
        _seed(host, "m1", [[(1, 77.4)] for _ in range(3)], anchor=anchor)
        host.metrics["m1"] = {"tg_tps": 64.7}
        # A second model with fewer buckets: not the one this host serves.
        _seed(host, "m2", [[(1, 77.4)]], anchor=anchor)
        host.metrics["m2"] = {"tg_tps": 20.0}

        assert host.relative_load() == pytest.approx(1 - 64.7 / 77.4, abs=1e-4)
        assert host.relative_load() == 0.1641


async def test_relative_load_is_none_without_a_curve_or_a_rate():
    async with httpx.AsyncClient() as client:
        host = _host(client)
        host.metrics["m1"] = {"tg_tps": 64.7}
        assert host.relative_load() is None          # no curve: nothing to divide by

        _seed(host, "m1", [[(1, 77.4)] for _ in range(3)], anchor=_anchor())
        host.metrics.clear()
        assert host.relative_load() is None          # no measured rate either


async def test_relative_load_is_clamped_when_the_ema_runs_hot():
    """An EMA can sit above the single-stream rate: never report a negative load."""
    async with httpx.AsyncClient() as client:
        host = _host(client)
        _seed(host, "m1", [[(1, 77.4)] for _ in range(3)], anchor=_anchor())
        host.metrics["m1"] = {"tg_tps": 90.0}

        assert host.relative_load() == 0.0


async def test_healthz_carries_capability_rate_and_relative_load(
        stub_factory, ripple_factory):
    """Both fields on `hosts[]`, `null` while nothing was measured."""
    a = stub_factory(models=[stub_model_loaded("m1")])
    harness = await ripple_factory(make_config(
        [host_config("A", a.url, node_id=a.state.node_id, weight=1)],
        discovery=DiscoveryConfig(interval_seconds=3600)))
    host = harness.host("A")

    fresh = host_row(await harness.healthz(), "A")
    assert fresh["capability_rate"] is None
    assert fresh["relative_load"] is None

    _seed(host, "m1", [[(1, 77.4)] for _ in range(3)], anchor=_anchor())
    host.metrics["m1"] = {"tg_tps": 64.7}

    row = host_row(await harness.healthz(), "A")
    assert row["capability_rate"] == 77.4
    assert row["relative_load"] == 0.1641

    # The measurement has its own window: zooming the chart must not erase it.
    narrow = host_row((await harness.client.get("/healthz", params={"window": 60})).json(), "A")
    assert narrow["capability_rate"] == 77.4
    assert narrow["relative_load"] == 0.1641

    # `/admin/nodes` shares `_node_row()` — those answers must not grow with it.
    assert "capability_rate" not in harness.ripple._node_row(host)
    assert "relative_load" not in harness.ripple._node_row(host)


# ---------------------------------------------------------------------------
# The seam (issue #237): one digest, one clock, one index axis
# ---------------------------------------------------------------------------
async def test_series_and_series_node_share_one_index_axis_in_one_payload(
        stub_factory, ripple_factory):
    """`series_node` indexes the very arrays it is served beside.

    `SeriesRing.digest()` reads the clock itself, so two calls in one request can
    land in different buckets and put `series_node["bucket"]` one index off the
    arrays the card draws its rate from. Both keys come out of one payload here,
    and the test reads the node's number through the model entries at the
    node's own `bucket` — which is what the card does.
    """
    a = stub_factory(models=[stub_model_loaded("m1")])
    harness = await ripple_factory(make_config(
        [host_config("A", a.url, node_id=a.state.node_id, weight=1)],
        discovery=DiscoveryConfig(interval_seconds=3600)))
    host = harness.host("A")
    anchor = _anchor()
    _seed(host, "m1", [[(1, 30.0)], [(2, 20.0)], [(1, 40.0)]], anchor=anchor)
    _seed(host, "m2", [[], [(1, 50.0)], [(3, 10.0)]], anchor=anchor)

    row = host_row(await harness.healthz(), "A")
    series, node = row["series"], row["series_node"]
    assert [entry["model"] for entry in series] == ["m1", "m2"]
    assert node["models"] == len(series)

    # One axis: every model's arrays are as long as the node's.
    width = SERIES_WINDOW_SECONDS // BUCKET_SECONDS
    for entry in series:
        assert len(entry["n"]) == len(node["n"]) == width
    assert (len(node["total"]) == len(node["partial"])
            == len(node["unrated_n"]) == width)

    # The newest bucket *any* model sampled is the last one, and both are in it.
    newest = max(index for entry in series for index, value in enumerate(entry["n"])
                 if value is not None)
    assert node["bucket"] == newest == width - 1
    # Read the node's numbers at its own bucket and compare them with the parts
    # at that same index: 1 stream at 40 tok/s + 3 streams at 10 tok/s.
    assert node["n"][newest] == sum(entry["n"][newest] for entry in series) == 4
    assert node["total"][newest] == sum(entry["total"][newest] for entry in series) == 70.0
    assert node["partial"][newest] is False


async def test_the_node_window_is_the_one_the_arrays_cover(stub_factory, ripple_factory):
    """`?window=100000` must not claim a window the ring cannot hold.

    `digest()` clamps the window to `points · bucket_s` and stamps that value on
    every entry, so the node object has to state the same clamped number — 3 600
    s over 720 points — and not the raw request. The empty ring has that window
    too, from `window_of()` alone.
    """
    a = stub_factory(models=[stub_model_loaded("m1")])
    harness = await ripple_factory(make_config(
        [host_config("A", a.url, node_id=a.state.node_id, weight=1)],
        discovery=DiscoveryConfig(interval_seconds=3600)))
    _seed(harness.host("A"), "m1", [[(1, 30.0)]], anchor=_anchor())

    wide = host_row((await harness.client.get(
        "/healthz", params={"window": 100_000})).json(), "A")
    clamped = SERIES_BUCKETS * BUCKET_SECONDS
    assert wide["series_node"]["window_s"] == clamped != 100_000
    assert len(wide["series_node"]["n"]) == SERIES_BUCKETS
    assert wide["series"]
    for entry in wide["series"]:
        assert entry["window_s"] == wide["series_node"]["window_s"]

    # No samples: no entry to take the window from, and the aggregate still
    # states the window it would cover.
    async with httpx.AsyncClient() as client:
        fresh = _host(client)
        entries, node = fresh.series_bundle(100_000)
        assert entries == []
        assert node["window_s"] == clamped
        assert node["n"] == [] and node["bucket"] is None


async def test_a_utility_request_never_reaches_the_series(stub_factory, ripple_factory):
    """An embeddings call is work on the node, but not a chat thread to rate.

    The model is typed `llm` by the stub, so only the dispatch-site note can
    classify the request: without it the sampler would write an `n = 0` sample
    for a model the card has no business naming, and the node aggregate would
    carry a model that never decoded a token.
    """
    a = stub_factory(models=[stub_model_loaded("m1")])     # model_type == "llm"
    harness = await ripple_factory(make_config(
        [host_config("A", a.url, node_id=a.state.node_id, weight=1)],
        discovery=DiscoveryConfig(interval_seconds=3600)))
    host = harness.host("A")
    assert host.model_type("m1") == "llm"

    resp = await harness.client.post("/v1/embeddings",
                                     json={"model": "m1", "input": "hello"})
    assert resp.status_code == 200, resp.text
    assert resp.headers["x-ripple-reason"] == "utility"
    assert resp.headers["x-ripple-host"] == "A"
    # The note landed on the host that served it — that is the whole predicate.
    assert host.is_utility_model("m1")

    host._sample_series()                    # the tick that would have written it

    row = host_row(await harness.healthz(), "A")
    assert row["series"] == []               # no entry at all, not an `n = 0` one
    node = row["series_node"]
    assert node["models"] == 0
    assert node["n"] == [] and node["total"] == []
    assert node["bucket"] is None
