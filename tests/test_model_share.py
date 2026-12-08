"""`threads.model_share` — the per-model split the placement steers (#238).

The defect this pins: `threads.actual_share` is the **fleet's** node-wide share,
and the Distribution block printed it inside a block titled with a model name.
Measured live on 2026-12-08: DeepSeek served 46 requests on one node and none on
the other, held one slot on each, and the block read 50:50 — because the fleet's
40 slots happened to be 20/20.
"""
from __future__ import annotations

import asyncio

from ripple.config import AffinityConfig

from tests.support import (chat_body, host_config, make_config, prompt_for,
                           stub_model_loaded)


def _cfg(hosts, **kw):
    return make_config(hosts, affinity=AffinityConfig(min_prompt_tokens=1), **kw)


async def test_two_models_split_differently_get_different_shares(
        stub_factory, ripple_factory):
    """`big` holds one slot on each node, `small` only on one.

    The fleet's own share is 2/3 to 1/3 — and that is exactly the number the
    block used to print for both models. `model_share` says .5/.5 for `big` and
    1.0 for `small` on the node that holds it.
    """
    a = stub_factory(models=[stub_model_loaded("big"), stub_model_loaded("small")])
    b = stub_factory(models=[stub_model_loaded("big"), stub_model_loaded("small")])
    harness = await ripple_factory(_cfg([
        host_config("A", a.url, node_id=a.state.node_id, weight=1),
        host_config("B", b.url, node_id=b.state.node_id, weight=1),
    ]))

    first = await harness.ok(chat_body("big", prompt_for(0), turns=2))
    await asyncio.sleep(0.02)
    second = await harness.ok(chat_body("big", prompt_for(1), turns=2))
    assert {first.headers["x-ripple-host"],
            second.headers["x-ripple-host"]} == {"A", "B"}

    third = await harness.ok(chat_body("small", prompt_for(2), turns=2))
    small_host = third.headers["x-ripple-host"]

    share = (await harness.healthz())["threads"]
    assert share["model_share"]["big"] == {"A": 0.5, "B": 0.5}
    # the model with a slot on one node only: no 0.0 for the other node, no key
    assert share["model_share"]["small"] == {small_host: 1.0}
    # and the fleet's own share is a different number, which is the whole point
    assert share["actual_share"]["A"] == round(2 / 3, 4)
    assert share["actual_share"]["B"] == round(1 / 3, 4)


async def test_a_model_with_no_slot_anywhere_is_absent(stub_factory, ripple_factory):
    """Not `{A: 0.0, B: 0.0}` — a model nobody holds has no share, and a row of
    zeros under "actual" would claim it was measured."""
    a = stub_factory(models=[stub_model_loaded("big")])
    b = stub_factory(models=[stub_model_loaded("big")])
    harness = await ripple_factory(_cfg([
        host_config("A", a.url, node_id=a.state.node_id, weight=1),
        host_config("B", b.url, node_id=b.state.node_id, weight=1),
    ]))
    await harness.ok(chat_body("big", prompt_for(0), turns=2))

    share = (await harness.healthz())["threads"]["model_share"]
    assert set(share) == {"big"}
    assert share["big"] == {"A": 1.0}


async def test_a_silent_conversation_still_counts(stub_factory, ripple_factory):
    """Raw slots, not the balancer's decayed weight.

    The block counts `N of M slots` two lines above the share; a decayed share
    next to a raw count contradicts it. Measured on the first build of this key
    (2026-12-08): a conversation silent for five minutes read `1 of 40 slots`
    and `Ist 0,0 %` in the same row. Where the slots are is a report; where new
    work should go is the placement's business.
    """
    a = stub_factory(models=[stub_model_loaded("big")])
    b = stub_factory(models=[stub_model_loaded("big")])
    harness = await ripple_factory(_cfg([
        host_config("A", a.url, node_id=a.state.node_id, weight=1),
        host_config("B", b.url, node_id=b.state.node_id, weight=1),
    ]))
    await harness.ok(chat_body("big", prompt_for(0), turns=2),
                     headers={"X-Session-Id": "sA"})
    await asyncio.sleep(0.02)
    await harness.ok(chat_body("big", prompt_for(1), turns=2),
                     headers={"X-Session-Id": "sB"})

    # a long silence changes nothing about where the slots are
    await asyncio.sleep(1.2)
    share = (await harness.healthz())["threads"]["model_share"]["big"]
    assert share == {"A": 0.5, "B": 0.5}
