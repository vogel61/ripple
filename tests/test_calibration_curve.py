"""The decode sweep behind `?what=curve` (issue #210, part 3).

The sweep is the half of a calibration that measures `rate_h(n)`: `n` concurrent
streams per level, `samples_per_level` rounds, one point per level, persisted
through `CurveStore`. What is tested here is the part that can be wrong without
a GPU: the arithmetic (samples = the requests that produced a rate, the mean of
those rates), the file (only complete levels, one write, nothing on a cancel),
and the job (progress per level, the reason a model was dropped).

The upstream is a fake streaming client — not the stub oMLX — because the point
of these tests is the measurement, and a fake can say exactly how many tokens
arrive, how far apart, and when a model stops existing. `tests/support.py`'s
stub serves real SSE for the routing tests; here the timing *is* the subject.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace

from ripple.config import CurveConfig, LoadingConfig
from ripple.curve import CurveStore

from tests.support import (StubModel, bearer, host_config, keyed_config,
                           wait_until)

ADMIN = bearer("test-admin-key")
SMALL = 40_000_000_000
BIG = 400_000_000_000


# ---------------------------------------------------------------------------
# The fake upstream: one SSE stream per request, at a known pace
# ---------------------------------------------------------------------------
class FakeStreams:
    """A `/v1/chat/completions` that streams `tokens` deltas `delay` apart.

    `gone_after` is the model disappearing: after that many successful streams
    every further request answers 404 with oMLX's `model_not_found` shape — the
    live case where a node drops a model while the sweep is running.

    `inflight`/`max_inflight` are the observation the concurrency level is
    checked with: at level `n`, `n` streams have to be open at once.
    """

    def __init__(self, *, tokens: int = 6, delay: float = 0.01,
                 gone_after: int | None = None, field: str = "content") -> None:
        self.tokens = tokens
        self.delay = delay
        self.gone_after = gone_after
        # Which delta field carries the text: a reasoning model streams
        # `reasoning_content` and may never write `content` (#215).
        self.field = field
        self.served = 0
        self.bodies: list[dict] = []
        self.prompts: list[str] = []
        self.models: list[str] = []
        self.inflight = 0
        self.max_inflight = 0
        self.closed = 0

    # -- the httpx surface `_one_stream` uses ------------------------------
    def build_request(self, method, url, *, json=None, headers=None, timeout=None):
        return {"method": method, "url": url, "body": json, "headers": headers}

    async def send(self, req, *, stream: bool = False):
        assert stream is True, "the sweep must stream: a rate needs tokens in time"
        self.bodies.append(req["body"])
        self.prompts.append(req["body"]["messages"][0]["content"])
        self.models.append(req["body"]["model"])
        if self.gone_after is not None and self.served >= self.gone_after:
            return _FakeResponse(
                self, status_code=404,
                body=json.dumps({"error": {
                    "message": f"model {req['body']['model']} is not loaded",
                    "type": "model_not_found"}}).encode())
        self.served += 1
        return _FakeResponse(self)

    async def aclose(self) -> None:
        self.closed += 1


class _FakeResponse:
    def __init__(self, fake: FakeStreams, *, status_code: int = 200,
                 body: bytes = b"{}") -> None:
        self.fake = fake
        self.status_code = status_code
        self._body = body

    async def aiter_raw(self):
        self.fake.inflight += 1
        self.fake.max_inflight = max(self.fake.max_inflight, self.fake.inflight)
        try:
            for i in range(self.fake.tokens):
                await asyncio.sleep(self.fake.delay)
                chunk = {"id": "chunk", "object": "chat.completion.chunk",
                         "choices": [{"index": 0,
                                      "delta": {self.fake.field: f"t{i} "},
                                      "finish_reason": None}]}
                yield f"data: {json.dumps(chunk)}\n\n".encode()
            final = {"id": "chunk", "object": "chat.completion.chunk",
                     "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
            yield f"data: {json.dumps(final)}\n\n".encode()
            # oMLX's usage chunk: no choices, its own count. The rate is taken
            # from this number, so a fake that lied about it would be caught.
            usage = {"id": "chunk", "object": "chat.completion.chunk", "choices": [],
                     "usage": {"prompt_tokens": 16,
                               "completion_tokens": self.fake.tokens,
                               "total_tokens": 16 + self.fake.tokens}}
            yield f"data: {json.dumps(usage)}\n\n".encode()
            yield b"data: [DONE]\n\n"
        finally:
            self.fake.inflight -= 1

    async def aread(self) -> bytes:
        return self._body

    async def aclose(self) -> None:
        pass


# ---------------------------------------------------------------------------
# Harness
# ---------------------------------------------------------------------------
def _cfg(tmp_path, hosts, *, levels: int = 3, samples: int = 2,
         prompt_tokens: int = 16, max_tokens: int = 8):
    cfg = keyed_config(hosts, str(tmp_path / "keys.yaml"))
    cfg.placement = replace(
        cfg.placement,
        loading=LoadingConfig(calibration_file=str(tmp_path / "calibration.yaml"),
                              samples=2, max_seconds=30.0),
        curve_file=str(tmp_path / "curve.json"),
        curve=CurveConfig(levels=levels, samples_per_level=samples,
                          prompt_tokens=prompt_tokens, max_tokens=max_tokens))
    return cfg


def _two_models() -> list[StubModel]:
    """Both resident: the plan's two models, and both measurable without a load."""
    return [StubModel(id="small", estimated_size=SMALL, loaded=True),
            StubModel(id="big", estimated_size=BIG, loaded=True)]


async def _get(harness, name: str = "A") -> dict:
    resp = await harness.client.get(f"/admin/nodes/{name}/calibration", headers=ADMIN)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _post(harness, name: str = "A", *, what: str | None = None):
    url = f"/admin/nodes/{name}/calibrate"
    if what is not None:
        url += f"?what={what}"
    return await harness.client.post(url, headers=ADMIN)


async def _wait_job(harness, name: str = "A", *, until=None,
                    timeout: float = 30.0) -> dict:
    """Poll the GET until `until(job)` holds (default: the job settled)."""
    state: dict[str, dict | None] = {"job": None}

    def reached() -> bool:
        job = state["job"]
        if job is None:
            return False
        return until(job) if until is not None else job["state"] != "running"

    async def poll() -> None:
        while True:
            state["job"] = (await _get(harness, name))["job"]
            if reached():
                return
            await asyncio.sleep(0.01)

    task = asyncio.create_task(poll())
    try:
        await wait_until(reached, timeout=timeout)
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    assert state["job"] is not None
    return state["job"]


# ---------------------------------------------------------------------------
# The curve itself
# ---------------------------------------------------------------------------
async def test_a_sweep_writes_one_point_per_level(stub_factory, ripple_factory,
                                                  tmp_path):
    """Levels 1..N, one point each; samples = the requests that produced a rate.

    Level `n` fires `n` concurrent streams per round and `samples_per_level`
    rounds, so the number of rates behind its mean is `n × samples_per_level`.
    The mean is the mean of those, and the file carries the level as a point —
    a level that measured nothing would not be there at all.
    """
    a = stub_factory(models=_two_models())
    fake = FakeStreams(tokens=6, delay=0.01)
    harness = await ripple_factory(_cfg(tmp_path, [
        host_config("A", a.url, node_id=a.state.node_id)], levels=3, samples=2))
    harness.ripple.proxy_client = fake

    started = await _post(harness, what="curve")
    assert started.status_code == 202, started.text
    body = started.json()
    # The 202 keeps the shape it had before #210 (the job dict carries `what`).
    assert set(body) == {"job", "node", "node_id", "models", "unloads", "evicts"}
    assert body["models"] == ["big", "small"]
    # A sweep loads and unloads nothing, whatever the plan would have done.
    assert body["unloads"] == [] and body["evicts"] == []

    job = await _wait_job(harness)
    assert job["state"] == "done", job
    assert job["what"] == "curve"
    levels = job["curve"]["levels"]
    assert [row["level"] for row in levels] == [1, 2, 3]
    assert all(row["state"] == "done" for row in levels), levels
    assert [row["samples"] for row in levels] == [2, 4, 6]
    assert job["curve"]["current"] == 3 and job["curve"]["total"] == 3
    assert all(row["rate"] and row["rate"] > 0 for row in levels), levels

    # The concurrency is real: level 3 had three streams open at the same time.
    assert fake.max_inflight >= 3, fake.max_inflight
    # Nothing was loaded or unloaded: the sweep measures, it does not move models.
    assert a.state.load_calls == [] and a.state.unload_calls == []
    # The `n` streams of one round are the same request on purpose (they are
    # one measurement at concurrency n); no *round* may reuse another's prompt,
    # or the node's prefix cache would answer for the measurement.
    for model in ("big", "small"):
        prompts = [prompt for name, prompt in zip(fake.models, fake.prompts)
                   if name == model]
        assert len(set(prompts)) == 3 * 2, f"{model} reused a round's prompt"
    assert len(fake.prompts) == 2 * sum(row["samples"] for row in levels)

    got = await _get(harness)
    assert set(got["curve"]) == {"big", "small"}
    for model in ("big", "small"):
        assert sorted(got["curve"][model], key=int) == ["1", "2", "3"]
        for level in ("1", "2", "3"):
            point = got["curve"][model][level]
            assert point["source"] == "calibration"
            assert point["rate"] > 0
            assert point["measured_at"].endswith("Z")

    # Persisted truth, keyed by node_id — the same store the optimizer reads.
    stored = CurveStore.load(tmp_path / "curve.json")
    assert stored.error is None
    for model in ("big", "small"):
        points = stored.points(a.state.node_id, model)
        assert sorted(points) == [1.0, 2.0, 3.0]
        assert [points[float(n)].samples for n in (1, 2, 3)] == [2, 4, 6]

    # The decision sees it: `HostRuntime.curve()` merges the store under the ring.
    host = harness.host("A")
    assert sorted(host.curve(model="big")) == [1.0, 2.0, 3.0]
    assert harness.ripple.stats.calibrations_ok == 1


async def test_the_levels_are_measured_one_at_a_time(stub_factory, ripple_factory,
                                                     tmp_path):
    """The sweep is a staircase, not a blast: level 2 starts after level 1 ends.

    Otherwise the levels would be measuring each other — the streams of level 3
    would be in flight while level 1 is timed, and every point would describe a
    different load than the one it names.
    """
    a = stub_factory(models=_two_models())
    fake = FakeStreams(tokens=4, delay=0.01)
    harness = await ripple_factory(_cfg(tmp_path, [
        host_config("A", a.url, node_id=a.state.node_id)], levels=2, samples=1))
    harness.ripple.proxy_client = fake

    assert (await _post(harness, what="curve")).status_code == 202
    job = await _wait_job(harness)
    assert job["state"] == "done", job

    # Level 1 is one stream, level 2 is two: no round ever overlapped another.
    assert fake.max_inflight == 2, fake.max_inflight
    assert [row["samples"] for row in job["curve"]["levels"]] == [1, 2]


async def test_the_production_path_streams_from_a_real_node(stub_factory,
                                                           ripple_factory, tmp_path):
    """No fake client: the sweep streams through `ripple.proxy_client` itself.

    The stub serves oMLX-shaped SSE over a real socket, and `_one_stream` calls
    `build_request`/`send(stream=True)` on the proxy's own client — the same
    calls `_forward` makes. A fake can prove the arithmetic; only this proves
    that the real path can stream at all, which is the difference between a
    curve and a job that stores nothing.
    """
    a = stub_factory(models=_two_models(), stream_chunks=4, stream_chunk_delay=0.02)
    harness = await ripple_factory(_cfg(tmp_path, [
        host_config("A", a.url, node_id=a.state.node_id)], levels=2, samples=1))

    assert (await _post(harness, what="curve")).status_code == 202
    job = await _wait_job(harness)

    assert job["state"] == "done", job
    assert [row["samples"] for row in job["curve"]["levels"]] == [1, 2]
    assert all(row["rate"] and row["rate"] > 0 for row in job["curve"]["levels"]), job
    # It really went to the node, streaming, with the usage chunk asked for.
    assert a.state.chat_calls == 2 * (1 + 2)
    assert all(body["stream"] is True for body in a.state.chat_bodies)
    assert all(body["stream_options"] == {"include_usage": True}
               for body in a.state.chat_bodies)
    stored = CurveStore.load(tmp_path / "curve.json")
    assert stored.points(a.state.node_id, "big")[1.0].source == "calibration"


# ---------------------------------------------------------------------------
# A cancel writes nothing
# ---------------------------------------------------------------------------
async def test_a_cancelled_run_leaves_the_file_unchanged(stub_factory,
                                                         ripple_factory, tmp_path):
    """The issue's invariant: no partial file, however the run ends.

    The sweep buffers every point in memory and writes once at the end, so a
    cancel — even one that lands after a level was measured — must leave the
    file byte for byte as it was, and the store with it.
    """
    a = stub_factory(models=_two_models())
    path = tmp_path / "curve.json"
    seed = CurveStore(str(path))
    # A point that is already in force: the sweep must leave it alone.
    seed.record(a.state.node_id, "small", 1, 42.0, 3, source="calibration")
    assert seed.save(force=True)
    before = path.read_bytes()

    # Slow enough that the cancel lands mid-run: ~0.5 s per stream.
    fake = FakeStreams(tokens=10, delay=0.05)
    harness = await ripple_factory(_cfg(tmp_path, [
        host_config("A", a.url, node_id=a.state.node_id)], levels=4, samples=2))
    harness.ripple.proxy_client = fake

    assert (await _post(harness, what="curve")).status_code == 202
    # At least one level is measured before the cancel: the case that would
    # write a partial file if the points were flushed per level.
    await _wait_job(harness, until=lambda job: job["curve"]["current"] >= 1)

    cancelled = await harness.client.post("/admin/nodes/A/calibrate/cancel",
                                          headers=ADMIN)
    assert cancelled.status_code == 202, cancelled.text
    assert cancelled.json()["cancelled"] is True

    job = (await _get(harness))["job"]
    assert job["state"] == "failed", job
    assert job["step"] == "cancelled", job
    assert job["error"] == "cancelled", job
    # The level that finished is still visible as progress, not as a point.
    assert any(row["state"] == "done" for row in job["curve"]["levels"]), job

    assert path.read_bytes() == before
    seeded = seed.points(a.state.node_id, "small")[1.0]
    assert (await _get(harness))["curve"] == {
        "small": {"1": {"rate": 42.0, "samples": 3,
                        "measured_at": seeded.measured_at,
                        "last_sample_at": seeded.last_sample_at,
                        "source": "calibration"}}}
    # The node is back in service: the maintenance window was the job's own.
    assert harness.host("A").maintenance is None


# ---------------------------------------------------------------------------
# A model that disappears mid-run
# ---------------------------------------------------------------------------
async def test_a_model_that_disappears_mid_run_writes_no_partial_level(
        stub_factory, ripple_factory, tmp_path):
    """Level 1 is kept, level 2 is not a point, and the reason is in the job.

    oMLX answers 404 `model_not_found` when the model is gone. The level that
    was being measured when that happened is half a measurement — one round of
    two, or two streams of three — so it is skipped, everything after it too,
    and the run keeps what it already has.
    """
    a = stub_factory(models=_two_models())
    # Level 1 needs one request; the first request of level 2 finds no model.
    fake = FakeStreams(tokens=4, delay=0.01, gone_after=1)
    harness = await ripple_factory(_cfg(tmp_path, [
        host_config("A", a.url, node_id=a.state.node_id)], levels=3, samples=1))
    harness.ripple.proxy_client = fake

    assert (await _post(harness, what="curve")).status_code == 202
    job = await _wait_job(harness)

    assert job["state"] == "done", job          # something was measured
    assert job["curve"]["levels"][0]["state"] == "skipped", job["curve"]
    assert job["curve"]["levels"][1]["state"] == "skipped", job["curve"]
    assert job["curve"]["levels"][2]["state"] == "skipped", job["curve"]
    # What was measured is still visible: `levels` is the model the job ended
    # on, `results` keeps the levels of every model.
    assert sorted(job["curve"]["results"]["big"]) == ["1"], job["curve"]["results"]
    assert job["curve"]["results"].get("small") in (None, {}), job["curve"]["results"]
    assert job["curve"]["reason"] and "not loaded" in job["curve"]["reason"], job
    assert job["curve"]["current"] == job["curve"]["total"]

    stored = CurveStore.load(tmp_path / "curve.json")
    points = stored.points(a.state.node_id, "big")
    assert sorted(points) == [1.0], points      # no partial level 2
    assert points[1.0].samples == 1
    assert stored.points(a.state.node_id, "small") == {}


async def test_a_model_gone_before_any_level_fails_the_job(stub_factory,
                                                           ripple_factory, tmp_path):
    """Nothing measured is a failure with the node's own reason, not an empty file."""
    a = stub_factory(models=_two_models())
    fake = FakeStreams(tokens=4, delay=0.01, gone_after=0)
    harness = await ripple_factory(_cfg(tmp_path, [
        host_config("A", a.url, node_id=a.state.node_id)], levels=2, samples=1))
    harness.ripple.proxy_client = fake

    assert (await _post(harness, what="curve")).status_code == 202
    job = await _wait_job(harness)

    assert job["state"] == "failed", job
    assert "not loaded" in job["error"], job
    assert not (tmp_path / "curve.json").exists()
    assert (await _get(harness))["curve"] == {}


# ---------------------------------------------------------------------------
# `what` — the old job keeps working, and the default is still `load`
# ---------------------------------------------------------------------------
async def test_what_defaults_to_load(stub_factory, ripple_factory, tmp_path):
    """A bare POST is the load calibration it has always been."""
    a = stub_factory(models=_two_models(), load_simulates=True, load_delay=0.02)
    harness = await ripple_factory(_cfg(tmp_path, [
        host_config("A", a.url, node_id=a.state.node_id)]))

    assert (await _post(harness)).status_code == 202
    job = await _wait_job(harness)

    assert job["what"] == "load", job
    assert job["curve"] is None, job
    assert job["state"] == "done", job
    assert a.state.load_calls, "the load half did not run"
    # No decode sweep happened: the curve file was never written.
    assert not (tmp_path / "curve.json").exists()
    assert (await _get(harness))["curve"] == {}


async def test_what_load_is_the_old_job_unchanged(stub_factory, ripple_factory,
                                                  tmp_path):
    a = stub_factory(models=_two_models(), load_simulates=True, load_delay=0.02)
    harness = await ripple_factory(_cfg(tmp_path, [
        host_config("A", a.url, node_id=a.state.node_id)]))

    assert (await _post(harness, what="load")).status_code == 202
    job = await _wait_job(harness)

    assert job["state"] == "done", job
    assert job["what"] == "load"
    assert len((await _get(harness))["samples"]) == 2
    assert a.state.load_calls and a.state.unload_calls


async def test_an_unknown_what_is_a_400_and_starts_nothing(stub_factory,
                                                           ripple_factory, tmp_path):
    a = stub_factory(models=_two_models())
    harness = await ripple_factory(_cfg(tmp_path, [
        host_config("A", a.url, node_id=a.state.node_id)]))

    resp = await _post(harness, what="everything")
    assert resp.status_code == 400, resp.text
    assert "what must be one of" in resp.json()["error"]["message"]
    assert (await _get(harness))["job"] is None
    assert harness.ripple.stats.calibrations_started == 0
    assert a.state.load_calls == []


async def test_a_curve_sweep_on_a_node_with_nothing_resident_is_refused(
        stub_factory, ripple_factory, tmp_path):
    """The sweep never loads: with no resident plan model there is nothing to time."""
    a = stub_factory(models=[StubModel(id="small", estimated_size=SMALL),
                             StubModel(id="big", estimated_size=BIG)])
    harness = await ripple_factory(_cfg(tmp_path, [
        host_config("A", a.url, node_id=a.state.node_id)]))

    refused = await _post(harness, what="curve")
    assert refused.status_code == 409, refused.text
    assert "already loaded" in refused.json()["error"]["message"]
    assert a.state.load_calls == []
    assert (await _get(harness))["job"] is None


async def test_what_both_runs_the_load_half_then_the_sweep(stub_factory,
                                                           ripple_factory, tmp_path):
    """One job, both halves: load times and the decode curve, in that order."""
    a = stub_factory(models=_two_models(), load_simulates=True, load_delay=0.02)
    fake = FakeStreams(tokens=4, delay=0.01)
    harness = await ripple_factory(_cfg(tmp_path, [
        host_config("A", a.url, node_id=a.state.node_id)], levels=2, samples=1))
    harness.ripple.proxy_client = fake

    assert (await _post(harness, what="both")).status_code == 202
    job = await _wait_job(harness)

    assert job["state"] == "done", job
    assert job["what"] == "both"
    assert job["curve"]["models"] == ["big", "small"]
    assert [row["state"] for row in job["curve"]["levels"]] == ["done", "done"]
    # Both halves left their mark: load samples in the calibration file, decode
    # points in the curve file.
    assert len((await _get(harness))["samples"]) == 2
    stored = CurveStore.load(tmp_path / "curve.json")
    assert sorted(stored.points(a.state.node_id, "big")) == [1.0, 2.0]


async def test_a_locked_model_is_exactly_what_a_sweep_measures(stub_factory,
                                                               ripple_factory,
                                                               tmp_path):
    """A lock keeps a model resident; a sweep takes nothing away (#213).

    The lock guard exists so a *load* calibration cannot evict a pinned model.
    Applied to a decode sweep it refused the one job that loads nothing — so on
    a fleet that locks its models to keep them resident the curve stayed empty
    for good, and the filter behind the guard dropped the same models, which are
    the ones carrying the traffic. The sweep measures them; the load half still
    refuses.
    """
    a = stub_factory(models=_two_models())
    fake = FakeStreams(tokens=6, delay=0.01)
    harness = await ripple_factory(_cfg(tmp_path, [
        host_config("A", a.url, node_id=a.state.node_id)], levels=2, samples=1))
    harness.ripple.proxy_client = fake
    harness.ripple.policy.set_lock("small")
    assert "small" in harness.host("A").locked_loaded()

    started = await _post(harness, what="curve")
    assert started.status_code == 202, started.text
    assert "small" in started.json()["models"]
    assert started.json()["unloads"] == [] and started.json()["evicts"] == []

    job = await _wait_job(harness)
    assert job["state"] == "done", job
    assert [row["state"] for row in job["curve"]["levels"]] == ["done", "done"]
    assert all(row["rate"] and row["rate"] > 0 for row in job["curve"]["levels"])
    # Measured, not moved: the locked model answered, and nothing was loaded.
    assert "small" in set(fake.models), fake.models
    assert a.state.load_calls == [] and a.state.unload_calls == []

    # The load half still refuses, with the model named, and `force` is no help.
    refused = await harness.client.post("/admin/nodes/A/calibrate?what=load&force=1",
                                        headers=ADMIN)
    assert refused.status_code == 409, refused.text
    assert "small" in refused.json()["error"]["message"]


async def test_a_reasoning_model_is_measured_through_its_reasoning_deltas(
        stub_factory, ripple_factory, tmp_path):
    """DeepSeek decodes into `reasoning_content` and may never write `content`.

    Measured on the live fleet (#215): 128 completion tokens, 128 of them
    reasoning, zero `content` deltas — the sweep counted no token, called every
    level "no sample", and left the curve empty while the node decoded at
    55 tok/s. The rate needs a span, not a particular field.
    """
    # Two usable models: the *load* plan needs that many, and both are resident
    # so the sweep measures them.
    a = stub_factory(models=_two_models())
    fake = FakeStreams(tokens=6, delay=0.01, field="reasoning_content")
    harness = await ripple_factory(_cfg(tmp_path, [
        host_config("A", a.url, node_id=a.state.node_id)], levels=2, samples=1))
    harness.ripple.proxy_client = fake

    started = await _post(harness, what="curve")
    assert started.status_code == 202, started.text

    job = await _wait_job(harness)
    assert job["state"] == "done", job
    assert [row["state"] for row in job["curve"]["levels"]] == ["done", "done"]
    assert all(row["rate"] and row["rate"] > 0 for row in job["curve"]["levels"]), \
        job["curve"]["levels"]


async def test_a_converter_is_not_a_sweep_candidate(stub_factory, ripple_factory,
                                                    tmp_path, caplog):
    """`markitdown` is a converter, not chat: no sweep and no "no sample" WARN.

    The sweep filter used to exclude only utility engines (embedding/reranker),
    so MarkItDown was tried at every level, answered without a rate, and logged
    `calibration_curve_level_skipped ... no sample` for each one. It now uses the
    prefill tour's chat-capable classifier: llm, vlm and an untyped model stay
    candidates; converters and utility engines do not.
    """
    models = [
        StubModel(id="small", estimated_size=SMALL, loaded=True, model_type="llm"),
        StubModel(id="big", estimated_size=BIG, loaded=True, model_type="llm"),
        StubModel(id="vision", estimated_size=SMALL, loaded=True, model_type="vlm"),
        StubModel(id="untyped", estimated_size=SMALL, loaded=True, model_type=""),
        StubModel(id="MarkItDown", estimated_size=SMALL, loaded=True,
                  engine_type="markitdown", model_type="markitdown"),
        StubModel(id="embed", estimated_size=SMALL, loaded=True,
                  model_type="embedding"),
        StubModel(id="rerank", estimated_size=SMALL, loaded=True,
                  model_type="reranker"),
    ]
    a = stub_factory(models=models)
    fake = FakeStreams(tokens=4, delay=0.01)
    harness = await ripple_factory(_cfg(tmp_path, [
        host_config("A", a.url, node_id=a.state.node_id)], levels=1, samples=1))
    harness.ripple.proxy_client = fake

    with caplog.at_level("WARNING", logger="ripple.calibration_api"):
        started = await _post(harness, what="curve")
        assert started.status_code == 202, started.text
        expected = ["big", "small", "untyped", "vision"]
        assert started.json()["models"] == expected
        job = await _wait_job(harness)

    assert job["state"] == "done", job
    assert job["models"] == expected
    assert job["curve"]["models"] == expected
    assert set(fake.models) == set(expected)
    assert not any("calibration_curve_level_skipped" in rec.getMessage()
                   and "MarkItDown" in rec.getMessage()
                   for rec in caplog.records)
