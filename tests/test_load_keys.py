"""Two load keys, set while RIPPLE runs (the two-load-keys change).

RIPPLE had one load key — the weight 3 : 2 — but the nodes have two rates: one
for prefill (prompt processing) and one for decode (token generation). An
embedding or a rerank is pure prefill, a chat turn is both, and the two ratios
are not the same on the same pair of machines. Measured 13.12.2026 at the
backends, one after the other:

    embedding prefill, batch 16   M5 10 668 tok/s   M3 2 721 tok/s   3.92 : 1
    chat decode (128 tokens)      M5     51.2       M3    38.7        1.32 : 1

So there are two derived shares (`pp_tps_i / Σ pp_tps`, `tg_tps_i / Σ tg_tps`)
next to the weight, the placement picks one by request class, and the page
prints the target in the model's own key.

The rates are **measurements taken while the fleet runs** — the prefill rate
alone moves with the batch size (3.92 : 1 at batch 16, 3.12 : 1 at batch 64) —
so this file also pins the write path: `POST /admin/nodes/{name}/load_keys`
replaces them on the live config (no restart, the next placement uses them),
`DELETE` gives the weight back, and the overlay keeps them across a restart.
"""

from __future__ import annotations

import pytest
import yaml

from ripple.config import (FleetConfig, apply_overlay, load_overlay, save_overlay)
from ripple.placement import choose

from tests.support import (bearer, chat_body, host_config, keyed_config,
                           stub_model_loaded)

ADMIN = bearer("test-admin-key")
CHAT = "m1"
EMB = "BGE-M3-embedding"

PP_M5, PP_M3 = 10_668.0, 2_721.0
TG_M5, TG_M3 = 51.2, 38.7


def _fleet(stub_factory, *, utility_budget: int = 8):
    """Two nodes, 3 : 2, each carrying the chat model and an embedding model."""
    a = stub_factory(models=[stub_model_loaded(CHAT),
                             stub_model_loaded(EMB, model_type="embedding")])
    b = stub_factory(models=[stub_model_loaded(CHAT),
                             stub_model_loaded(EMB, model_type="embedding")])
    return [
        host_config("alpha", a.url, node_id=a.state.node_id, weight=3,
                    max_inflight=utility_budget,
                    max_inflight_utility=utility_budget),
        host_config("beta", b.url, node_id=b.state.node_id, weight=2,
                    max_inflight=utility_budget,
                    max_inflight_utility=utility_budget),
    ]


def _cfg(tmp_path, hosts, *, persist: bool = True):
    """Auth on (the setter is an admin call) and the overlay inside `tmp_path`."""
    cfg = keyed_config(hosts, str(tmp_path / "keys.yaml"))
    cfg.fleet = FleetConfig(file=str(tmp_path / "runtime.yaml"), persist=persist)
    return cfg


async def _set(harness, name: str, **body):
    return await harness.client.post(f"/admin/nodes/{name}/load_keys",
                                     headers=ADMIN, json=body)


async def _calibrate(harness, *, model: str | None = None):
    """The measured numbers of 13.12.2026, through the endpoint."""
    body = {"model": model} if model else {}
    assert (await _set(harness, "alpha", pp_tps=PP_M5, tg_tps=TG_M5,
                       **body)).status_code == 200
    assert (await _set(harness, "beta", pp_tps=PP_M3, tg_tps=TG_M3,
                       **body)).status_code == 200


async def test_healthz_carries_both_keys_per_node(stub_factory, ripple_factory,
                                                  tmp_path):
    """`pp_tps` and `tg_tps` beside `weight`, and the two shares they produce.

    The node-level numbers are the 24 h estimate the operator measured from the
    ledger (PP 79 152 / 35 220, TG 50.9 / 41.2) — the fleet's own 2.25 : 1 and
    1.24 : 1. They are what the node row shows; a model with its own rate
    carries its own target on the model row.
    """
    harness = await ripple_factory(_cfg(tmp_path, _fleet(stub_factory)))
    assert (await _set(harness, "alpha", pp_tps=79_152.0, tg_tps=50.9)).status_code == 200
    assert (await _set(harness, "beta", pp_tps=35_220.0, tg_tps=41.2)).status_code == 200

    health = await harness.healthz()
    rows = {row["name"]: row for row in health["hosts"]}

    assert rows["alpha"]["pp_tps"] == 79_152.0
    assert rows["alpha"]["tg_tps"] == 50.9
    assert rows["beta"]["pp_tps"] == 35_220.0
    # 79 152 / 114 372 = 0.6921, 50.9 / 92.1 = 0.5527
    assert rows["alpha"]["target_share_pp"] == 0.6921
    assert rows["beta"]["target_share_pp"] == 0.3079
    assert rows["alpha"]["target_share_tg"] == 0.5527
    # the slot key is untouched
    assert rows["alpha"]["target_share"] == 0.6
    # and the fleet says which keys exist at all
    keys = health["threads"]["load_keys"]
    assert keys["pp"]["calibrated"] is True and keys["tg"]["calibrated"] is True
    assert keys["pp"]["rates"] == {"alpha": 79_152.0, "beta": 35_220.0}


async def test_a_model_row_names_its_key_and_its_target(stub_factory,
                                                        ripple_factory, tmp_path):
    """`models[].currency` is `pp` for an embedding, `tg` for a chat model.

    And the target on the row is that model's share, not the weight: the page
    prints it in the target column, and an embedding measured against the
    decode target is the error the two keys remove.
    """
    harness = await ripple_factory(_cfg(tmp_path, _fleet(stub_factory)))
    await _calibrate(harness)

    health = await harness.healthz()
    models = {row["id"]: row for row in health["models"]}

    assert models[EMB]["currency"] == "pp"
    assert models[CHAT]["currency"] == "tg"
    emb_targets = {row["host"]: row["target_share"] for row in models[EMB]["hosts"]}
    chat_targets = {row["host"]: row["target_share"] for row in models[CHAT]["hosts"]}
    assert emb_targets == {"alpha": 0.7968, "beta": 0.2032}
    assert chat_targets == {"alpha": 0.5695, "beta": 0.4305}


async def test_an_uncalibrated_fleet_has_no_target_on_the_row(stub_factory,
                                                              ripple_factory,
                                                              tmp_path):
    """No rate anywhere means `target_share: null` — the weight is the target.

    The page falls back to `threads.target_share` and labels the column
    `node weight`, which is exactly what it showed before the keys existed.
    """
    harness = await ripple_factory(_cfg(tmp_path, _fleet(stub_factory)))

    health = await harness.healthz()
    rows = {row["name"]: row for row in health["hosts"]}
    assert rows["alpha"]["pp_tps"] is None
    assert rows["alpha"]["target_share_pp"] is None
    assert health["threads"]["load_keys"]["pp"] == {"calibrated": False, "rates": None}
    for model in health["models"]:
        assert all(row["target_share"] is None for row in model["hosts"]), model["id"]


async def test_the_next_placement_uses_the_new_key_without_a_restart(
        stub_factory, ripple_factory, tmp_path):
    """Set the rates, and the very next decision is priced in the new key.

    One request in flight on M5, nothing else. Without a rate every class reads
    the weight and M3 wins (M5 0.2 slots behind, M3 0.8). With the measured
    rates the two classes disagree: in the decode key M5 is 0.139 behind and
    M3 0.861, so the chat turn still goes to M3; in the prefill key M5 is 0.594
    behind and M3 0.406, so the embedding goes to M5. Same state, two keys, two
    answers — and nothing was restarted between them.
    """
    harness = await ripple_factory(_cfg(tmp_path, _fleet(stub_factory)))
    ripple = harness.ripple
    # One request in flight on M5 — the node-level counter the deficit reads.
    assert harness.host("alpha").acquire()

    for model, utility in ((CHAT, False), (EMB, True)):
        before = choose(ripple.fleet, ripple.cfg, ripple.registry, model,
                        thread_key="before", is_utility=utility)
        assert before.host is not None and before.host.cfg.name == "beta"

    await _calibrate(harness)

    chat = choose(ripple.fleet, ripple.cfg, ripple.registry, CHAT, thread_key="c")
    embed = choose(ripple.fleet, ripple.cfg, ripple.registry, EMB,
                   thread_key="e", is_utility=True)
    assert chat.host is not None and chat.host.cfg.name == "beta"
    assert embed.host is not None and embed.host.cfg.name == "alpha"


async def test_the_budget_stays_the_hard_limit_with_a_measured_key(
        stub_factory, ripple_factory, tmp_path):
    """A 0.797 prefill share does not buy a ninth embedding on a spent budget.

    The key decides *whom* the work prefers; `utility_budget` decides whether
    the node may take it at all (issue #193), and that order must not change.
    """
    harness = await ripple_factory(_cfg(tmp_path, _fleet(stub_factory, utility_budget=2)))
    await _calibrate(harness)
    ripple = harness.ripple
    m5 = harness.host("alpha")

    assert m5.acquire(is_utility=True) and m5.acquire(is_utility=True)

    decision = choose(ripple.fleet, ripple.cfg, ripple.registry, EMB,
                      thread_key="ingest", is_utility=True)
    assert decision.host is not None
    assert decision.host.cfg.name == "beta", decision.error_message


async def test_the_calibration_survives_a_restart(stub_factory, ripple_factory,
                                                  tmp_path):
    """The rates land in `runtime.yaml` under `load_keys:` and come back.

    Written per (node, model) — `load_keys.<node>.models.<model>.pp_tps` — and
    as the node's own number without a model. A restart re-reads both.
    """
    harness = await ripple_factory(_cfg(tmp_path, _fleet(stub_factory)))
    assert (await _set(harness, "alpha", pp_tps=PP_M5, tg_tps=TG_M5,
                       model=EMB)).status_code == 200
    assert (await _set(harness, "beta", pp_tps=PP_M3, tg_tps=TG_M3,
                       model=EMB)).status_code == 200
    assert (await _set(harness, "alpha", tg_tps=50.9)).status_code == 200

    raw = yaml.safe_load((tmp_path / "runtime.yaml").read_text(encoding="utf-8"))
    assert raw["load_keys"]["alpha"] == {
        "tg_tps": 50.9, "models": {EMB: {"pp_tps": PP_M5, "tg_tps": TG_M5}}}
    assert raw["load_keys"]["beta"]["models"][EMB]["pp_tps"] == PP_M3

    fresh = _cfg(tmp_path, _fleet(stub_factory))
    assert apply_overlay(fresh, load_overlay(tmp_path / "runtime.yaml")) == []
    m5 = fresh.host("alpha")
    assert m5 is not None
    assert m5.model_rates[EMB] == {"pp_tps": PP_M5, "tg_tps": TG_M5}
    assert m5.tg_tps == 50.9
    assert fresh.target_share(m5, "pp", EMB) == pytest.approx(0.7968, abs=1e-4)


async def test_a_page_click_does_not_drop_the_calibration(stub_factory,
                                                          ripple_factory, tmp_path):
    """The overlay is rewritten by every page action; the keys must ride along.

    `save_overlay` writes the whole document, so `load_keys` is part of it — a
    weight change (here through the same overlay object) keeps the rates.
    """
    harness = await ripple_factory(_cfg(tmp_path, _fleet(stub_factory)))
    await _calibrate(harness)

    overlay = harness.ripple.overlay
    overlay.override("alpha", weight=2.5)
    save_overlay(overlay)

    raw = yaml.safe_load((tmp_path / "runtime.yaml").read_text(encoding="utf-8"))
    assert raw["hosts"]["overrides"]["alpha"]["weight"] == 2.5
    assert raw["load_keys"]["alpha"]["pp_tps"] == PP_M5


async def test_the_delete_route_gives_the_weight_back(stub_factory, ripple_factory,
                                                      tmp_path):
    """Forget a model's rate: its target is the weight again, the node keeps its own."""
    harness = await ripple_factory(_cfg(tmp_path, _fleet(stub_factory)))
    await _calibrate(harness, model=EMB)
    assert (await _set(harness, "alpha", pp_tps=PP_M5)).status_code == 200

    resp = await harness.client.delete(
        f"/admin/nodes/alpha/load_keys?model={EMB}", headers=ADMIN)
    assert resp.status_code == 200, resp.text
    assert resp.json()["calibrated"]["models"][EMB]["pp"] == {"beta": PP_M3}
    # the node's own key is a different entry and survives
    assert harness.ripple.cfg.host("alpha").pp_tps == PP_M5

    resp = await harness.client.delete("/admin/nodes/alpha/load_keys",
                                       headers=ADMIN)
    assert resp.status_code == 200, resp.text
    m5 = harness.ripple.cfg.host("alpha")
    assert m5.pp_tps is None and m5.tg_tps is None


async def test_an_unknown_node_and_a_zero_rate_are_refused(stub_factory,
                                                           ripple_factory, tmp_path):
    """404 for a name that is not in the fleet, 400 for a number that is not a rate."""
    harness = await ripple_factory(_cfg(tmp_path, _fleet(stub_factory)))

    missing = await _set(harness, "nope", pp_tps=100.0)
    assert missing.status_code == 404, missing.text
    zero = await _set(harness, "alpha", pp_tps=0)
    assert zero.status_code == 400, zero.text
    assert "not a rate" in zero.json()["error"]["message"]
    empty = await _set(harness, "alpha")
    assert empty.status_code == 400, empty.text


async def test_the_fleet_view_lists_both_keys(stub_factory, ripple_factory, tmp_path):
    """`GET /admin/load_keys`: the rates, the shares they produce, the weights."""
    harness = await ripple_factory(_cfg(tmp_path, _fleet(stub_factory)))
    await _calibrate(harness)

    resp = await harness.client.get("/admin/load_keys", headers=ADMIN)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["keys"]["pp"]["rates"] == {"alpha": PP_M5, "beta": PP_M3}
    assert body["shares"]["pp"] == {"alpha": 0.7968, "beta": 0.2032}
    assert body["shares"]["tg"] == {"alpha": 0.5695, "beta": 0.4305}
    assert body["weights"] == {"alpha": 3.0, "beta": 2.0}


async def test_the_setter_needs_the_admin_key(stub_factory, ripple_factory,
                                              tmp_path):
    """A measurement is a write: without the key the endpoint refuses it."""
    harness = await ripple_factory(_cfg(tmp_path, _fleet(stub_factory)))

    resp = await harness.client.post("/admin/nodes/alpha/load_keys",
                                     json={"pp_tps": 1000.0})
    assert resp.status_code in (401, 403), resp.text
    assert harness.ripple.cfg.host("alpha").pp_tps is None


async def test_healthz_carries_the_warm_latency_of_a_pair(stub_factory,
                                                          ripple_factory,
                                                          tmp_path):
    """The warm half of the prefill is a payload field of its own (#288).

    `threads.load_keys` says what a cold prefill costs; `threads.warm_pp` says
    how long the same prompt takes when the prefix cache holds it. Two units,
    two keys — the page must never divide one by the other, so the payload does
    not offer a combined number to divide.

    The row is written straight into the ledger because a stub backend cannot
    deliver a cache hit: what is being pinned here is the read path from the
    minute grid to `/healthz`, not oMLX.
    """
    import time

    harness = await ripple_factory(_cfg(tmp_path, _fleet(stub_factory)))
    harness.ripple.host_stats.host("alpha").add_model_work(
        CHAT, {"requests": 1, "prompt_tokens": 4540, "cached_tokens": 4538,
               "prefill_seconds": 0.11, "completion_tokens": 40,
               "generation_seconds": 1.2}, at=time.time())

    health = await harness.healthz()
    warm = health["threads"]["warm_pp"][CHAT]["alpha"]
    assert warm == {"ttft_s": 0.11, "minutes": 1, "cached": 4538, "prompt": 4540}
    # the pair that never had a warm minute is absent, not zero
    assert "beta" not in health["threads"]["warm_pp"][CHAT]
    # and no rate is derived from the latency anywhere in the payload
    assert "warm_pp_tps" not in health["threads"]
