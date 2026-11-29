"""A utility model's share weighs work, not requests (issue #202, D5b).

An embeddings or rerank answer is not a conversation and does not cost the same
as the next one: fifty one-document reranks are not fifty fifty-document
reranks. The distribution block therefore needs a second number beside
`requests_by_model` — the `usage.total_tokens` the node itself reported — summed
over exactly the same rolling window.

These tests pin the backend half only: the capture on utility paths, the sum per
(host, model) and per model for the fleet, the honest silence when a body says
nothing or the node failed, and the byte-for-byte relay. The share itself is the
frontend's job and is not asserted here.

The stub oMLX in `tests/support.py` answers embeddings without `usage`, because
until this issue nothing read it. The stub here wraps that app: same health,
models and probe surface, but the utility answers carry `usage` the way oMLX's
`server.py` writes it (last field, after the floats).
"""

from __future__ import annotations

import json
import time
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import Response

from ripple.proxy import _usage_tokens_tail
from tests.support import (Harness, StubState, StubUpstream, build_stub_app,
                           host_config, make_config, stub_model_loaded)

EMB_A = "Qwen3-Embedding-4B-4bit-DWQ"
EMB_B = "bge-m3-4bit"


class UsageStub(StubUpstream):
    """A stub oMLX whose `/v1/embeddings` answer carries `usage`, like oMLX's.

    Everything else — `/health`, `/v1/models`, `/v1/models/status`, the identity
    probe — is the shared stub app, mounted under the two utility routes. That
    keeps the harness honest: RIPPLE sees the same node it sees everywhere, only
    the answer shape changes where this issue lives.
    """

    def __init__(self, state: StubState, *, tokens: int = 20, floats: int = 2,
                 status: int = 200, usage: bool = True, inputs: int = 1) -> None:
        super().__init__(state)
        self.tokens = tokens
        self.floats = floats
        self.status = status
        self.with_usage = usage
        self.inputs = inputs
        self.last_raw: bytes | None = None
        self.app = self._build()

    def _build(self) -> FastAPI:
        base = build_stub_app(self.state)
        app = FastAPI()

        @app.post("/v1/embeddings")
        async def embeddings(request: Request) -> Response:
            body = await request.json()
            self.state.bump("embeddings")
            self.state.embeddings_bodies.append(body)
            if self.status >= 400:
                raw = json.dumps({"error": {"message": f"stub failure {self.status}"}}).encode()
            else:
                payload: dict[str, Any] = {
                    "object": "list",
                    "data": [{"object": "embedding", "index": i,
                              "embedding": [0.5] * self.floats}
                             for i in range(self.inputs)],
                }
                if self.with_usage:
                    # Last, exactly as pydantic emits it — that order is what
                    # the tail scan in `proxy.py` relies on.
                    payload["usage"] = {"prompt_tokens": self.tokens,
                                        "total_tokens": self.tokens}
                raw = json.dumps(payload).encode()
            self.last_raw = raw
            return Response(content=raw, status_code=self.status,
                            media_type="application/json")

        app.mount("/", base)
        return app


@pytest.fixture
def usage_stub():
    """Build a `UsageStub`; every one is stopped at the end of the test."""
    created: list[UsageStub] = []

    def make(**kwargs: Any) -> UsageStub:
        state_kwargs = kwargs.pop("state", {})
        stub = UsageStub(StubState(**state_kwargs), **kwargs)
        stub.start()
        created.append(stub)
        return stub

    yield make
    for stub in created:
        stub.stop()


def _one_host(stub: UsageStub, model: str = EMB_A):
    cfg = make_config([host_config("A", stub.url, node_id=stub.state.node_id)])
    return cfg


async def _embed(harness: Harness, model: str = EMB_A):
    return await harness.client.post("/v1/embeddings",
                                     json={"model": model, "input": "hello"})


def _rows(health: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["name"]: row for row in health["hosts"]}


async def test_work_is_summed_per_node_and_model(usage_stub, ripple_factory):
    """30 x 20 token against 10 x 1000: the counts stay, the work tells the truth.

    Requests: 30 / 10 — the number the block used to weigh. Work: 600 / 10 000,
    the number it weighs now. The percentages are the frontend's arithmetic.
    """
    stub_a = usage_stub(tokens=20, state={"models": [stub_model_loaded(EMB_A, model_type="embedding")]})
    stub_b = usage_stub(tokens=1000, state={"models": [stub_model_loaded(EMB_B, model_type="embedding")]})
    cfg = make_config([host_config("A", stub_a.url, node_id=stub_a.state.node_id),
                       host_config("B", stub_b.url, node_id=stub_b.state.node_id)])
    harness = await ripple_factory(cfg)

    for _ in range(30):
        assert (await _embed(harness, EMB_A)).status_code == 200
    for _ in range(10):
        assert (await _embed(harness, EMB_B)).status_code == 200

    health = await harness.healthz()
    rows = _rows(health)
    assert rows["A"]["requests_by_model"] == {EMB_A: 30}
    assert rows["A"]["work_by_model"] == {EMB_A: 600}
    assert rows["B"]["requests_by_model"] == {EMB_B: 10}
    assert rows["B"]["work_by_model"] == {EMB_B: 10_000}

    # The fleet sum the frontend reads: one model, one token count, whatever
    # node answered.
    assert health["work_by_model"] == {EMB_A: 600, EMB_B: 10_000}
    # One span for both keys — no second window was invented.
    assert "requests_window_seconds" in health
    assert "work_window_seconds" not in health


async def test_a_body_without_usage_counts_a_request_but_no_work(usage_stub, ripple_factory):
    stub = usage_stub(usage=False, state={"models": [stub_model_loaded(EMB_A, model_type="embedding")]})
    harness = await ripple_factory(_one_host(stub))

    assert (await _embed(harness)).status_code == 200

    health = await harness.healthz()
    assert _rows(health)["A"]["requests_by_model"] == {EMB_A: 1}
    assert _rows(health)["A"]["work_by_model"] == {}
    assert health["work_by_model"] == {}


async def test_a_failed_utility_request_counts_no_work(usage_stub, ripple_factory):
    """A node that turns the call away must not look busy."""
    stub = usage_stub(status=500, state={"models": [stub_model_loaded(EMB_A, model_type="embedding")]})
    harness = await ripple_factory(_one_host(stub))

    resp = await _embed(harness)
    # A 5xx is not relayed as-is: `_forward` treats it as a failed hop and the
    # client gets the gateway error. What matters here is that the dispatch was
    # counted and no token entered the work store.
    assert resp.status_code == 502

    health = await harness.healthz()
    assert _rows(health)["A"]["requests_by_model"] == {EMB_A: 1}
    assert _rows(health)["A"]["work_by_model"] == {}
    assert health["work_by_model"] == {}


async def test_a_rejected_utility_request_counts_no_work(usage_stub, ripple_factory):
    """A 4xx is relayed as the node sent it — and still carries no work."""
    stub = usage_stub(status=429, state={"models": [stub_model_loaded(EMB_A, model_type="embedding")]})
    harness = await ripple_factory(_one_host(stub))

    assert (await _embed(harness)).status_code == 429

    health = await harness.healthz()
    assert _rows(health)["A"]["requests_by_model"] == {EMB_A: 1}
    assert _rows(health)["A"]["work_by_model"] == {}


async def test_the_relayed_body_is_byte_identical(usage_stub, ripple_factory):
    """Reading the tail must not rewrite a single byte on the way through."""
    stub = usage_stub(tokens=1536, floats=1536, inputs=3,
                      state={"models": [stub_model_loaded(EMB_A, model_type="embedding")]})
    harness = await ripple_factory(_one_host(stub))

    resp = await _embed(harness)
    assert resp.status_code == 200
    assert stub.last_raw is not None
    assert resp.content == stub.last_raw
    assert int(resp.headers["content-length"]) == len(stub.last_raw)
    # And the capture did happen on these exact bytes.
    assert _rows(await harness.healthz())["A"]["work_by_model"] == {EMB_A: 1536}


async def test_an_entry_outside_the_window_is_not_summed(usage_stub, ripple_factory):
    stub = usage_stub(tokens=40, state={"models": [stub_model_loaded(EMB_A, model_type="embedding")]})
    harness = await ripple_factory(_one_host(stub))
    assert (await _embed(harness)).status_code == 200

    # One entry from long before the served window: it must age out with the
    # requests, not linger in the sum.
    harness.ripple._work_times.append((time.time() - 10_000.0, "A", EMB_A, 999))

    health = await harness.healthz()
    assert _rows(health)["A"]["work_by_model"] == {EMB_A: 40}
    assert health["work_by_model"] == {EMB_A: 40}


def test_the_tail_scan_reads_a_large_body_with_usage_last():
    """1536 floats per input, `usage` after them — read without touching them."""
    payload = {"object": "list",
               "data": [{"object": "embedding", "index": i,
                         "embedding": [0.125] * 2000} for i in range(2)],
               "usage": {"prompt_tokens": 321, "total_tokens": 321}}
    raw = json.dumps(payload).encode()
    assert len(raw) > 4096
    assert _usage_tokens_tail(raw) == 321


def test_the_tail_scan_answers_when_a_full_parse_would_fail():
    """The tail is tried first, and this body proves it: its prefix is no JSON.

    A full `json.loads` of this payload raises, so a `321` can only have come
    from the tail path — the behaviour, not an internal counter.
    """
    raw = (b'{"object": "list", "data": [this is not json' + b"x" * 5000
           + b', "usage": {"prompt_tokens": 321, "total_tokens": 321}}')
    assert _usage_tokens_tail(raw) == 321


def test_no_usage_or_no_total_tokens_is_none_not_zero():
    """Silence stays silence; the page must be able to say "no work data"."""
    assert _usage_tokens_tail(b'{"data": []}') is None
    assert _usage_tokens_tail(b'{"data": [], "usage": null}') is None
    assert _usage_tokens_tail(b'{"data": [], "usage": {"prompt_tokens": 5}}') is None
    assert _usage_tokens_tail(b"") is None
