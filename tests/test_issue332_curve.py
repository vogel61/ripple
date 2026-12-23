"""The per-request curve sample channel (issue #332).

`_sample_series()` files the completion EMA into whatever concurrency level the
model has at the sampling instant. When concurrency jumps from 1 to 6, the
still-fresh n=1 EMA is filed under n=6 until requests finish. Issue #332 adds a
per-request channel beside the 5 s ring: at completion a request files one
`(n_during_decode, rate)` where `n_during_decode` is the mean in-flight `tg`
stream count over **that request's** decode interval — the integral of the tg
count across the interval divided by its length. The ring stays the fallback
for a level no request sample exists for.

These tests pin the integral (including the non-streaming promotion at the
prefill deadline), the sample landing at the decode level rather than the
completion level, the non-streaming paths, and the per-level fallback.
"""

from __future__ import annotations

import time

from ripple.config import DiscoveryConfig
from ripple.curve import CurveStore
from ripple.hosts import CURVE_MIN_BUCKETS, PHASE_PP, PHASE_TG, HostRuntime
from ripple.stats import BUCKET_SECONDS

from tests.support import (host_config, make_config, stub_model_loaded)


def _clocked_host(start: float = 1_000.0) -> tuple[HostRuntime, list[float]]:
    """A bare host whose monotonic clock the test moves by hand."""
    cfg = host_config("N", "http://n.test:8000")
    host = HostRuntime(cfg=cfg, client=None)
    host.healthy = True
    host.status = "healthy"
    host.identity_ok = True
    clock = [start]
    host.monotonic = lambda: clock[0]
    return host, clock


def _seed_ring(host: HostRuntime, model: str, points: dict[int, float], *,
               base: float | None = None) -> None:
    """Three clean 5 s buckets per level, the ring's own fallback measurement."""
    anchor = time.time() if base is None else base
    step = 0
    for n, rate in sorted(points.items()):
        for _ in range(CURVE_MIN_BUCKETS):
            host.series_ring.add(model, float(n), rate,
                                 now=anchor - 600 + step * BUCKET_SECONDS)
            step += 1


# ---------------------------------------------------------------------------
# The tg time integral
# ---------------------------------------------------------------------------
def test_the_tg_integral_is_the_area_under_the_phase_counts() -> None:
    """Two prefills, two decodes: the integral is the area under the tg count."""
    h, clock = _clocked_host()
    h.begin_phase("qwen")
    h.begin_phase("qwen")
    clock[0] += 10.0
    h.note_first_token("qwen")              # tg = 1 from t=10
    clock[0] += 5.0
    h.note_first_token("qwen")              # tg = 2 from t=15
    clock[0] += 10.0
    h.end_phase("qwen", PHASE_TG)           # tg = 1 from t=25
    clock[0] += 5.0
    h.end_phase("qwen", PHASE_TG)           # tg = 0 from t=30

    # 1·5 + 2·10 + 1·5 = 30 stream-seconds.
    assert h._tg_integral["qwen"] == 30.0


def test_the_mean_over_decode_is_the_integral_over_the_interval() -> None:
    """`n_during_decode` = (I(end) − I(start)) / (end − start) for one request."""
    h, clock = _clocked_host()
    h.begin_phase("qwen")                   # A
    h.begin_phase("qwen")                   # B
    h.begin_phase("qwen")                   # C
    clock[0] += 1.0
    h.note_first_token("qwen")              # A starts decoding, tg = 1
    mark = h.decode_mark("qwen")
    clock[0] += 2.0
    h.note_first_token("qwen")              # tg = 2 from t=3
    clock[0] += 3.0
    h.note_first_token("qwen")              # tg = 3 from t=6
    clock[0] += 4.0                         # t=10
    h.record_rate("qwen", 50.0, mark=mark)

    # ∫[1,10] = 1·2 + 2·3 + 3·4 = 20; 20/9 = 2.22 -> level 2.
    assert h._tg_integral["qwen"] == 20.0
    assert h.request_samples["qwen"][-1][1] == 2
    assert h.request_samples["qwen"][-1][2] == 50.0


# ---------------------------------------------------------------------------
# Acceptance: decode level, not the completion instant
# ---------------------------------------------------------------------------
def test_a_request_that_decoded_at_six_lands_at_six_not_at_one(tmp_path) -> None:
    """The #330 3c failure: the level is the decode interval, not completion."""
    h, clock = _clocked_host()
    h.curve_store = CurveStore(tmp_path / "curve.json")
    for _ in range(6):
        h.begin_phase("qwen")
    clock[0] += 1.0
    mark = None
    for i in range(6):
        h.note_first_token("qwen")
        if i == 0:
            mark = h.decode_mark("qwen")
    assert mark is not None
    clock[0] += 10.0
    for _ in range(5):
        h.end_phase("qwen", PHASE_TG)       # the other five finish at t=11
    h.record_rate("qwen", 42.0, mark=mark)  # A completes; only it is left

    sample = h.request_samples["qwen"][-1]
    assert sample[1] == 6, "six streams were in flight for the whole decode"
    point = h.curve_store.points("N", "qwen")[6.0]
    assert point.samples == 1
    assert point.rate == 42.0
    assert h.curve(model="qwen") == {6.0: 42.0}

    # The sampling tick at completion sees only one stream; one bucket is not
    # a level, and the sample must not have landed at 1 in the first place.
    h._sample_series(now=time.time())
    assert 1.0 not in h.curve(model="qwen")


def test_a_level_without_a_request_sample_falls_back_to_the_ring(tmp_path) -> None:
    """The ring's EMA buckets are the fallback for a level with no sample."""
    h, _clock = _clocked_host()
    h.curve_store = CurveStore(tmp_path / "curve.json")
    _seed_ring(h, "qwen", {1: 77.4})

    assert h.request_samples == {}
    assert h.curve(model="qwen") == {1.0: 77.4}
    h._flush_curve("qwen")
    point = h.curve_store.points("N", "qwen")[1.0]
    assert point.samples == CURVE_MIN_BUCKETS
    assert point.rate == 77.4


def test_a_request_sample_wins_over_the_ring_at_its_level(tmp_path) -> None:
    """Per-level merge: request samples primary, ring fallback elsewhere."""
    h, clock = _clocked_host()
    h.curve_store = CurveStore(tmp_path / "curve.json")
    _seed_ring(h, "qwen", {1: 77.4, 2: 40.0})

    h.begin_phase("qwen")
    h.begin_phase("qwen")
    clock[0] += 1.0
    h.note_first_token("qwen")
    mark = h.decode_mark("qwen")
    h.note_first_token("qwen")
    clock[0] += 10.0
    h.record_rate("qwen", 60.0, mark=mark)  # mean tg = 2

    curve = h.curve(model="qwen")
    assert curve[2.0] == 60.0, "the request sample wins at level 2"
    assert curve[1.0] == 77.4, "level 1 still comes from the ring fallback"
    assert h.curve_weights("qwen")[2.0] == 1.0

    # The store gets the request sample at 2 and the fallback at 1; the ring's
    # EMA buckets at 2 are skipped because a request sample covers that level.
    point = h.curve_store.points("N", "qwen")[2.0]
    assert (point.rate, point.samples) == (60.0, 1)
    fallback = h.curve_store.points("N", "qwen")[1.0]
    assert (fallback.rate, fallback.samples) == (77.4, CURVE_MIN_BUCKETS)


def test_repeated_request_samples_are_a_weighted_mean_in_the_store(tmp_path) -> None:
    """Two completions at level 1: samples=2, mean rate, each with its own stamp."""
    h, clock = _clocked_host()
    h.curve_store = CurveStore(tmp_path / "curve.json")

    for rate in (40.0, 50.0):
        h.begin_phase("qwen")
        clock[0] += 1.0
        h.note_first_token("qwen")
        mark = h.decode_mark("qwen")
        clock[0] += 10.0
        h.record_rate("qwen", rate, mark=mark)
        h.end_phase("qwen", PHASE_TG)
        clock[0] += 100.0                    # past CURVE_FLUSH_SECONDS

    point = h.curve_store.points("N", "qwen")[1.0]
    assert point.samples == 2
    assert point.rate == 45.0


# ---------------------------------------------------------------------------
# Non-streaming requests
# ---------------------------------------------------------------------------
def test_a_non_streaming_request_uses_its_prefill_deadline() -> None:
    """No first token: decode starts when the pp estimate passes (#211)."""
    h, clock = _clocked_host()
    h.begin_phase("qwen")                        # B: streaming
    h.note_first_token("qwen")                   # B is tg from t=0
    h.begin_phase("qwen", prefill_seconds=4.0)   # A: deadline t=4
    clock[0] += 10.0                             # t=10: A completes
    h.record_rate("qwen", 35.0, duration_seconds=10.0, prefill_seconds=4.0)

    # A decodes [4,10]; B is tg the whole time; A is counted from its deadline.
    # mean tg = 2 over the interval -> level 2.
    assert h.request_samples["qwen"][-1][1] == 2
    assert h.request_samples["qwen"][-1][2] == 35.0


def test_a_non_streaming_request_can_use_generation_duration() -> None:
    """With usage.generation_duration the decode interval is exact even before
    the prefill estimate has expired; the request itself is added back."""
    h, clock = _clocked_host()
    h.begin_phase("qwen", prefill_seconds=20.0)  # A: deadline t=20
    clock[0] += 1.0
    h.begin_phase("qwen")                        # B: streaming
    h.note_first_token("qwen")                   # B is tg from t=1
    clock[0] += 14.0                             # t=15: A completes
    h.record_rate("qwen", 30.0, decode_seconds=4.0,
                  duration_seconds=15.0, prefill_seconds=20.0)

    # [11,15]: B was tg for 4 s, A decoded but its estimate had not expired
    # (deadline t=20) so the bookkeeping missed it -> +4 s. 8/4 = 2 -> level 2.
    assert h.request_samples["qwen"][-1][1] == 2


def test_a_single_non_streaming_request_still_lands_at_one() -> None:
    """The uncounted part is added back, so a lone decode is level 1, not 0."""
    h, clock = _clocked_host()
    h.begin_phase("qwen", prefill_seconds=30.0)
    clock[0] += 0.5
    h.record_rate("qwen", 25.0, decode_seconds=0.5,
                  duration_seconds=0.5, prefill_seconds=30.0)

    assert h.request_samples["qwen"][-1][1] == 1


def test_record_rate_without_timing_files_no_request_sample() -> None:
    """Old callers stay EMA-only; the ring remains the fallback."""
    h, _clock = _clocked_host()
    h.record_rate("qwen", 50.0)

    assert h.metrics["qwen"]["tg_tps"] == 50.0
    assert h.request_samples == {}
    assert h.curve(model="qwen") == {}


def test_utility_models_never_file_request_samples() -> None:
    """An embedding is not a chat thread: no sample even when a rate arrives."""
    h, clock = _clocked_host()
    h.listed_types["embed"] = "embedding"
    h.begin_phase("embed")
    clock[0] += 1.0
    h.note_first_token("embed")
    mark = h.decode_mark("embed")
    clock[0] += 2.0
    h.record_rate("embed", 50.0, mark=mark)

    assert h.request_samples.get("embed") is None


# ---------------------------------------------------------------------------
# The proxy paths (streamed and non-streamed)
# ---------------------------------------------------------------------------
async def test_a_streamed_completion_files_one_request_sample(stub_factory,
                                                              ripple_factory) -> None:
    """`_stream` marks the first token and `_record_usage` files the sample."""
    from tests.test_phase import chat_body

    a = stub_factory(models=[stub_model_loaded("m1")])
    harness = await ripple_factory(make_config(
        [host_config("A", a.url, node_id=a.state.node_id)],
        discovery=DiscoveryConfig(interval_seconds=3600)))
    host = harness.host("A")

    resp = await harness.chat(chat_body("m1", stream=True))
    assert resp.status_code == 200, resp.text

    samples = host.request_samples.get("m1")
    assert samples and len(samples) == 1
    _at, level, rate, _seq = samples[-1]
    assert level == 1
    assert rate == 51.5                  # the stub's generation_tokens_per_second


async def test_a_non_streamed_completion_files_one_request_sample(stub_factory,
                                                                  ripple_factory) -> None:
    """A non-streaming request has no first token; `generation_duration` (and
    the prefill deadline) give it the same per-request sample."""
    from tests.test_phase import chat_body

    a = stub_factory(models=[stub_model_loaded("m1")])
    a.state.chat_usage = {"prompt_tokens": 12, "completion_tokens": 4,
                          "total_tokens": 16,
                          "generation_tokens_per_second": 40.0,
                          "generation_duration": 0.5}
    harness = await ripple_factory(make_config(
        [host_config("A", a.url, node_id=a.state.node_id)],
        discovery=DiscoveryConfig(interval_seconds=3600)))
    host = harness.host("A")

    resp = await harness.chat(chat_body("m1", stream=False))
    assert resp.status_code == 200, resp.text

    samples = host.request_samples.get("m1")
    assert samples and len(samples) == 1
    _at, level, rate, _seq = samples[-1]
    assert level == 1
    assert rate == 40.0
