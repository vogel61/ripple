"""The load table per model counts tokens for every model (#240).

Section 2.1 gained a third table — the load per model — and its `Tokens` column
was `—` for every chat model on the operator's fleet, while the requests beside
it were counted. The cause was a gate, not a missing measurement: the series it
read, `work_by_model`, records only embedding and rerank answers, because that
is what the *work share* of #202 weighs (utility work against chat). The
operator's traffic is chat, and almost all of it is streamed, so the table had
nothing to print for the models it exists to describe.

`tokens_by_model` is the second series: every answered request that reports
`usage.total_tokens`, from both the buffered and the streamed path. These tests
pin all three facts — the streamed answer counts, the buffered one counts, and
the utility series keeps its own, narrower meaning.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.support import (Harness, StubState, build_stub_app, host_config,
                           make_config, stub_model_loaded)

CHAT = "DeepSeek-V4.1-Flash-1017-oQ4e-mtp"
EMB = "Qwen3-Embedding-4B-4bit-DWQ"


@pytest.fixture
def fleet(ripple_factory):
    """One node with one chat model and one embedding model, started on demand."""
    created: list[Any] = []

    def make(models: list[dict[str, Any]], **state_kwargs: Any):
        from tests.support import StubUpstream
        stub = StubUpstream(StubState(models=models, **state_kwargs))
        stub.start()
        created.append(stub)
        cfg = make_config([host_config("A", stub.url, node_id=stub.state.node_id)])
        return stub, cfg

    yield make
    for stub in created:
        stub.stop()


def _rows(health: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["name"]: row for row in health["hosts"]}


async def test_a_streamed_answer_carries_its_tokens(fleet, ripple_factory):
    """The normal case, and the one that was silent: `stream: true`.

    oMLX answers with a usage-only chunk because RIPPLE asked for it; the client
    asked for nothing and must not see it. The count lands in `tokens_by_model`
    and nowhere else.
    """
    stub, cfg = fleet([stub_model_loaded(CHAT, model_type="llm")])
    harness: Harness = await ripple_factory(cfg)

    resp = await harness.ok({"model": CHAT, "stream": True,
                             "messages": [{"role": "user", "content": "hi"}]})
    assert "data: [DONE]" in resp.text
    # the client did not ask for usage, so the usage chunk never reached it
    assert '"usage"' not in resp.text
    assert stub.state.usage_chunks_served == 1

    row = _rows(await harness.healthz())["A"]
    assert row["tokens_by_model"] == {CHAT: 15}     # the stub's usage chunk
    # the utility series keeps its own, narrower meaning
    assert row["work_by_model"] == {}


async def test_a_buffered_answer_counts_too(fleet, ripple_factory):
    stub, cfg = fleet([stub_model_loaded(CHAT, model_type="llm")])
    harness: Harness = await ripple_factory(cfg)

    await harness.ok({"model": CHAT, "messages": [{"role": "user", "content": "hi"}]})

    row = _rows(await harness.healthz())["A"]
    assert row["tokens_by_model"] == {CHAT: 16}     # the stub's `usage`
    assert row["work_by_model"] == {}


async def test_the_utility_series_still_counts_only_utility_work(fleet, ripple_factory):
    """Both series see the embedding; only the utility one calls it work.

    Without this, widening the table's source would have silently redefined the
    work share — the column #202 built — as "all tokens".
    """
    stub, cfg = fleet([stub_model_loaded(EMB, model_type="embedding")])
    harness: Harness = await ripple_factory(cfg)

    resp = await harness.client.post("/v1/embeddings",
                                     json={"model": EMB, "input": "hello"})
    assert resp.status_code == 200

    row = _rows(await harness.healthz())["A"]
    # the stub answers embeddings without usage, so neither series has a number
    assert row["tokens_by_model"] == {}
    assert row["work_by_model"] == {}


def test_an_answer_without_usage_is_absent_not_zero(ripple_factory):
    """`None` and a zero are two different answers, and neither is a token count.

    The recording is where this is decided, so it is asserted there: a body
    without `usage` (an older node, a rerank without counts) must leave the
    model out of the series. `0` would put a row in the table that claims the
    model carried nothing, and the table would sort it to the bottom as if it
    had been measured.
    """
    from ripple.proxy import Ripple
    seen: list[Any] = []

    class Host:
        class cfg:
            name = "A"

    ripple = Ripple.__new__(Ripple)
    ripple._token_times = seen
    for value in (None, 0, -1, "abc", {}):
        ripple._note_tokens(Host(), CHAT, value)
    assert seen == []
    ripple._note_tokens(Host(), CHAT, 15)
    assert seen and seen[0][2] == CHAT and seen[0][3] == 15


async def test_a_failed_answer_counts_no_tokens(fleet, ripple_factory):
    stub, cfg = fleet([stub_model_loaded(CHAT, model_type="llm")],
                      chat_status=503)
    harness: Harness = await ripple_factory(cfg)

    resp = await harness.chat({"model": CHAT, "messages": [{"role": "user", "content": "hi"}]})
    assert resp.status_code >= 400

    row = _rows(await harness.healthz())["A"]
    assert row["tokens_by_model"] == {}


def test_the_window_is_the_served_one(ripple_factory):
    """`tokens_by_model` has no window of its own — it uses `requests_window_seconds`.

    Asserted on the payload shape rather than on timing: a second key would let
    the table's count and its request count describe two different spans.
    """
    import inspect
    from ripple.proxy import Ripple
    src = inspect.getsource(Ripple._tokens_by_model)
    assert "SERIES_WINDOW_SECONDS" in src
    assert "_tokens_by_model(self, window_s" in src


async def test_a_reset_clears_the_window_the_table_reads(fleet, ripple_factory, tmp_path):
    """One button, one block, one answer (#240).

    The per-model table and the distribution's request share read the window
    series, not the ledger the button zeroed until 08.12.2026 — so a reset left
    the third table standing unchanged beside two zeroed ones. The sampled
    series is *not* cleared: the chart is a measurement of what the nodes were
    doing, and a reset that blanks it deletes evidence rather than a count.
    """
    from ripple.config import AuthConfig
    from tests.support import bearer
    ADMIN = bearer("test-admin-key")
    stub, cfg = fleet([stub_model_loaded(CHAT, model_type="llm")])
    cfg.auth = AuthConfig(enabled=False, keys_file=str(tmp_path / "keys.yaml"),
                          admin_key="test-admin-key")
    harness: Harness = await ripple_factory(cfg)

    await harness.ok({"model": CHAT, "stream": True,
                      "messages": [{"role": "user", "content": "hi"}]})
    before = _rows(await harness.healthz())["A"]
    assert before["tokens_by_model"] == {CHAT: 15}
    assert before["requests_by_model"] == {CHAT: 1}

    resp = await harness.client.post("/admin/stats/reset", headers=ADMIN)
    assert resp.status_code == 200

    after = _rows(await harness.healthz())["A"]
    assert after["tokens_by_model"] == {}          # the table has no row left
    assert after["requests_by_model"] == {}
    assert after["work_by_model"] == {}
