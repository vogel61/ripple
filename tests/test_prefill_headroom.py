"""Prefill headroom before dispatch (issue #327).

Measured 2026-12-10 on alpha, from oMLX's own log:

    omlx.scheduler: needs prefill headroom before throttling
      (reason=adaptive_prefill_throttle, current=446.48GB, predicted=13.97GB,
       target=459.84GB)
    omlx.engine_pool: Evicting idle model 'DeepSeek-V4.1-Flash-1017-oQ4e-mtp'
      for prefill headroom on 'Qwen4-35B-A3B-oQ5h-mtp'

DeepSeek was locked in RIPPLE; the lock is a veto on RIPPLE's unloads and
placement, and oMLX's prefill guard never reads it. #247 made the eviction
visible, this is the prevention: `target − Σ resident_size(loaded engines)`
against the reserve the prompt's prefill needs, checked before dispatch.

The numbers are the incident's, in the unit oMLX prints (GiB):
`loaded 446.48`, `target 459.84` (so `ceiling = target / 0.95`), prompt
`213,270` tokens, reserve `13.97`. `13.97 GiB / 213,270 = 70,335 B/token` is
`placement.PREFILL_BYTES_PER_TOKEN`. `docs/routing-state.md` names the same
incident and the same 13.97 GB.
"""

from __future__ import annotations

import pytest

from ripple.backends import ModelInfo
from ripple.config import HostConfig
from ripple.hosts import HostRuntime
from ripple.model_policy import Lock, ModelPolicy
from ripple.placement import (PREFILL_BYTES_PER_TOKEN, TIER_COLD_LOAD,
                              TIER_CONFLICT, TIER_EVICT_IDLE, TIER_RESIDENT,
                              admit, choose, prefill_headroom, prefill_reserve,
                              prefill_veto, residency_tier, resident_engine_bytes)
from ripple.registry import ThreadRegistry
from ripple.config import AffinityConfig

from tests.support import make_config, stub_model_loaded

GIB = 1024 ** 3
DEEPSEEK = "DeepSeek-V4.1-Flash-1017-oQ4e-mtp"
QWEN4 = "Qwen4-35B-A3B-oQ5h-mtp"

#: The incident, as oMLX logged it (GiB, because oMLX divides by 1024**3).
LOADED_GB = 446.48
TARGET_GB = 459.84
PROMPT_TOKENS = 213_270
RESERVE_GB = 13.97

#: `target = hard_threshold × ceiling`, so the ceiling the log implies.
CEILING = int(TARGET_GB * GIB / 0.95)
#: Two resident engines that sum to 446.48 GiB: the locked DeepSeek (406.28)
#: and the Qwen4 the 213 k prompt was for (40.20).
DEEPSEEK_LOADED = int(406.28 * GIB)
QWEN4_LOADED = int(40.20 * GIB)


def _policy(*names: str) -> ModelPolicy:
    """A store with these models locked and no rules: the seed decides states."""
    return ModelPolicy(locks={name: Lock(model=name) for name in names})


class _ResidencyCapabilities:
    """Only the capability set matters: the forecast asks for residency signals."""

    capabilities = frozenset({"residency", "models", "slots"})


def _loaded(model: str, size: int) -> ModelInfo:
    return ModelInfo(id=model, available=True, loaded=True, estimated_size=size)


def _host(name: str, *, models: list[ModelInfo] | None = None,
          ceiling: int | None = CEILING, guard: bool = True,
          weight: float = 1.0, locks: tuple[str, ...] = ()) -> HostRuntime:
    """A host with the observable prefill inputs and no HTTP."""
    cfg = HostConfig(name=name, addresses=[f"http://{name}.test:8000"],
                     weight=weight)
    h = HostRuntime(cfg=cfg, client=None)
    h.healthy = True
    h.status = "healthy"
    h.identity_ok = True
    h.ceiling_bytes = ceiling
    h.guard_enabled = guard
    h.backend = _ResidencyCapabilities()  # type: ignore[assignment]
    h.policy = _policy(*locks) if locks else None
    for m in models or []:
        h.models[m.id] = m
    return h


class _Fleet:
    def __init__(self, *hosts: HostRuntime) -> None:
        self.hosts = list(hosts)

    def get(self, name: str) -> HostRuntime | None:
        for h in self.hosts:
            if h.cfg.name == name:
                return h
        return None


def _registry() -> ThreadRegistry:
    return ThreadRegistry(AffinityConfig())


def _incident_host(name: str = "alpha", **kw) -> HostRuntime:
    """The 10.12 host: DeepSeek locked, Qwen4 resident, 446.48 GiB loaded."""
    return _host(name, models=[_loaded(DEEPSEEK, DEEPSEEK_LOADED),
                               _loaded(QWEN4, QWEN4_LOADED)],
                 locks=(DEEPSEEK,), **kw)


# -- the arithmetic ---------------------------------------------------------
def test_the_reserve_reproduces_the_10_12_measurement():
    """13.97 GiB of reserve for 213,270 tokens, to the tenth of a GB the log
    prints. The constant is measured, not fitted: 13.97 GiB / 213,270."""
    assert prefill_reserve(PROMPT_TOKENS) == int(PROMPT_TOKENS
                                                 * PREFILL_BYTES_PER_TOKEN)
    assert prefill_reserve(PROMPT_TOKENS) / GIB == pytest.approx(RESERVE_GB,
                                                                 abs=0.01)
    assert prefill_reserve(0) == 0
    assert prefill_reserve(-5) == 0


def test_headroom_is_target_minus_the_loaded_engines():
    """`headroom = target − Σ resident_size(loaded engines)` — 13.36 GiB on
    the incident host, which is less than the 13.97 GiB the prompt needs."""
    host = _incident_host()
    assert resident_engine_bytes(host) == DEEPSEEK_LOADED + QWEN4_LOADED
    headroom = prefill_headroom(host)
    assert headroom / GIB == pytest.approx(TARGET_GB - LOADED_GB, abs=0.02)
    assert headroom < prefill_reserve(PROMPT_TOKENS)
    assert prefill_veto(host, PROMPT_TOKENS) is not None


def test_one_engine_counted_once_in_the_headroom():
    """A warm profile row (`X:agent`) carries its base engine's full size and
    must not be summed a second time (GitHub #48, issue #195)."""
    base = _loaded(DEEPSEEK, DEEPSEEK_LOADED)
    profile = ModelInfo(id=DEEPSEEK + ":agent", available=True, loaded=True,
                        estimated_size=DEEPSEEK_LOADED,
                        source_model_id=DEEPSEEK)
    host = _host("alpha", models=[base, profile, _loaded(QWEN4, QWEN4_LOADED)])
    assert resident_engine_bytes(host) == DEEPSEEK_LOADED + QWEN4_LOADED
    assert prefill_veto(host, PROMPT_TOKENS) is not None


# -- the decision -----------------------------------------------------------
def test_the_10_12_host_is_not_chosen():
    """The incident: alpha has 13.36 GiB of headroom and the prompt needs
    13.97. The other host holds the same model with room, so the request goes
    there — the host that would have lost its locked DeepSeek is not chosen."""
    m5 = _incident_host("alpha", weight=3.0)
    m3 = _host("beta", weight=2.0,
               models=[_loaded(DEEPSEEK, int(100.0 * GIB)),
                       _loaded(QWEN4, QWEN4_LOADED)])
    fleet = _Fleet(m5, m3)
    cfg = make_config([m5.cfg, m3.cfg])

    # without the prompt size nothing changes: the resident M5 still wins
    quiet = choose(fleet, cfg, _registry(), QWEN4, thread_key="k",
                   prompt_tokens=0)
    assert quiet.host is m5
    assert quiet.reason == "resident"

    decision = choose(fleet, cfg, _registry(), QWEN4, thread_key="k",
                      prompt_tokens=PROMPT_TOKENS)
    assert decision.host is m3
    assert decision.reason == "resident"
    cand = next(c for c in decision.candidates if c.host is m5)
    assert cand.tier == TIER_CONFLICT
    assert cand.prefill is True
    assert cand.headroom_bytes == prefill_headroom(m5)
    assert cand.reserve_bytes == prefill_reserve(PROMPT_TOKENS)


def test_a_short_prompt_is_not_vetoed():
    """13.36 GiB of headroom fits a 1,000-token prompt (0.07 GB reserve): the
    guard is about this prompt's prefill, not about a host being full."""
    host = _incident_host()
    assert prefill_veto(host, 1_000) is None
    cand = residency_tier(host, QWEN4, make_config([host.cfg]), _registry(),
                          prompt_tokens=1_000)
    assert cand.tier == TIER_RESIDENT
    assert cand.prefill is False


def test_no_host_with_headroom_refuses_with_prefill_headroom():
    """When every host would have to evict for this prompt, the answer is 503
    with the new reason — not a dispatch that loses the locked model."""
    m5 = _incident_host("alpha", weight=3.0)
    m3 = _incident_host("beta", weight=2.0)
    fleet = _Fleet(m5, m3)
    cfg = make_config([m5.cfg, m3.cfg])

    decision = choose(fleet, cfg, _registry(), QWEN4, thread_key="k",
                      prompt_tokens=PROMPT_TOKENS)
    assert decision.host is None
    assert decision.reason == "prefill_headroom"
    assert decision.error_status == 503
    message = decision.error_message or ""
    assert "213270" in message
    assert "14.0 GB" in message          # the reserve, 13.97 GiB
    assert "alpha" in message and "beta" in message
    assert "13.4 GB" in message          # the headroom, 13.36 GiB


def test_a_200k_prompt_still_goes_where_there_is_room():
    """A 200 k prompt is legitimate: it is refused only when no host can take it
    without an eviction. On this host 200 k needs 13.1 GiB and only 12.3 GiB are
    free, so the request lands on the host with room — and is served there."""
    m5 = _host("alpha", weight=3.0, locks=(DEEPSEEK,),
               models=[_loaded(DEEPSEEK, int(407.30 * GIB)),
                       _loaded(QWEN4, QWEN4_LOADED)])
    m3 = _host("beta", weight=2.0,
               models=[_loaded(DEEPSEEK, int(100.0 * GIB)),
                       _loaded(QWEN4, QWEN4_LOADED)])
    fleet = _Fleet(m5, m3)
    cfg = make_config([m5.cfg, m3.cfg])
    assert prefill_veto(m5, 200_000) is not None
    assert prefill_veto(m3, 200_000) is None
    decision = choose(fleet, cfg, _registry(), QWEN4, thread_key="k",
                      prompt_tokens=200_000)
    assert decision.host is m3
    assert decision.reason == "resident"


def test_the_guard_is_off_without_the_inputs():
    """No ceiling / guard off: the node checks nothing, so RIPPLE has no
    forecast and must not invent one (the FA-18 rule: unknown is not a no)."""
    off = _incident_host("alpha", ceiling=0, guard=False)
    assert prefill_headroom(off) is None
    assert prefill_veto(off, PROMPT_TOKENS) is None
    cand = residency_tier(off, QWEN4, make_config([off.cfg]), _registry(),
                          prompt_tokens=PROMPT_TOKENS)
    assert cand.tier == TIER_RESIDENT
    assert cand.prefill is False


def test_a_cold_load_that_evicts_idle_is_unchanged():
    """A cold load that already has to unload an idle model (`evict_idle`) is
    oMLX's own bargain, not this veto: the tier hierarchy stays as it was."""
    qwen4 = ModelInfo(id=QWEN4, available=True, loaded=False,
                      estimated_size=int(40.2 * GIB))
    deepseek = _loaded(DEEPSEEK, int(420.0 * GIB))
    host = _host("alpha", models=[deepseek, qwen4],
                 ceiling=int(459.84 * GIB / 0.95), locks=())
    cand = residency_tier(host, QWEN4, make_config([host.cfg]), _registry(),
                          prompt_tokens=PROMPT_TOKENS)
    assert cand.tier == TIER_EVICT_IDLE
    assert cand.prefill is False


# -- the bound thread -------------------------------------------------------
def test_admit_vetoes_a_bound_host_that_cannot_prefill():
    """A thread bound to the incident host is refused for this prompt by
    `admit()` too — the bound path is where the 10.12 request actually ran."""
    m5 = _incident_host("alpha")
    m3 = _host("beta", models=[_loaded(QWEN4, QWEN4_LOADED)])
    fleet = _Fleet(m5, m3)
    ok, why = admit(fleet, m5, QWEN4, prompt_tokens=PROMPT_TOKENS)
    assert ok is False
    assert "213270" in (why or "")
    assert "needs" in (why or "")
    # without a prompt size the gate is exactly what it was
    assert admit(fleet, m5, QWEN4)[0] is True


def test_prefill_veto_is_none_for_a_host_with_room():
    m3 = _host("beta", models=[_loaded(QWEN4, QWEN4_LOADED)])
    assert prefill_veto(m3, PROMPT_TOKENS) is None


def test_a_cold_host_is_not_a_destination_for_a_prefill_veto():
    """`choose()` on the other host must not turn the veto into a cold load:
    a host that does not hold the model is not a fallback for this prompt."""
    m5 = _incident_host("alpha", weight=3.0)
    m3 = _host("beta", weight=2.0,
               models=[ModelInfo(id=QWEN4, available=True, loaded=False,
                                 estimated_size=int(40.2 * GIB))])
    fleet = _Fleet(m5, m3)
    cfg = make_config([m5.cfg, m3.cfg])
    decision = choose(fleet, cfg, _registry(), QWEN4, thread_key="k",
                      prompt_tokens=PROMPT_TOKENS)
    # M5 is vetoed; M3 is cold and loads — the caller (proxy) refuses instead
    # of dispatching a 40 GB load, see `prefill_refusal`.
    assert decision.host is m3
    assert decision.reason == "cold_load"


# -- through the proxy ------------------------------------------------------
#: 213,270 tokens at 4 chars/token (`registry.estimate_tokens`) is 853,080
#: characters of user text; the first characters stay distinct per thread.
LONG_PROMPT = "w" * (4 * PROMPT_TOKENS)

#: The incident's target as a ceiling: `target = 0.95 × ceiling`.
INCIDENT_CEILING = int(TARGET_GB * GIB / 0.95)


async def test_issue327_a_bound_thread_moves_to_the_host_with_headroom(
        stub_factory, ripple_factory):
    """The 10.12 request on the bound path: A holds 446.48 GiB of a 459.84 GiB
    target, the prompt needs 13.97 GiB, so the thread goes to B (which holds
    the model and has room) instead of evicting A's locked model."""
    from tests.support import chat_body, host_config, make_config, prompt_for

    full = int(LOADED_GB * GIB)
    a = stub_factory(models=[stub_model_loaded("m1", estimated_size=full)],
                     final_ceiling=INCIDENT_CEILING)
    b = stub_factory(models=[stub_model_loaded("m1", estimated_size=int(100 * GIB))],
                     final_ceiling=INCIDENT_CEILING)
    harness = await ripple_factory(make_config([
        host_config("A", a.url, node_id=a.state.node_id, weight=3),
        host_config("B", b.url, node_id=b.state.node_id, weight=2),
    ]))

    first = await harness.ok(chat_body("m1", prompt_for(0), turns=2))
    assert first.headers["x-ripple-host"] == "A"
    thread = first.headers["x-ripple-thread"]

    # the same thread (same opening message), with a 213 k-token follow-up
    big = {"model": "m1", "messages": [
        {"role": "user", "content": prompt_for(0)},
        {"role": "assistant", "content": "answer 1"},
        {"role": "user", "content": LONG_PROMPT},
    ]}
    second = await harness.ok(big)
    assert second.headers["x-ripple-host"] == "B"
    assert second.headers["x-ripple-thread"] == thread
    assert a.state.chat_calls == 1, "the bound host was not asked to prefill"
    assert b.state.chat_calls == 1


async def test_issue327_both_hosts_full_is_a_503_prefill_headroom(
        stub_factory, ripple_factory):
    """No host can take the prompt without an eviction: 503 with the new
    reason, and the node is never asked to prefill."""
    from tests.support import chat_body, host_config, make_config, prompt_for

    full = int(LOADED_GB * GIB)
    a = stub_factory(models=[stub_model_loaded("m1", estimated_size=full)],
                     final_ceiling=INCIDENT_CEILING)
    b = stub_factory(models=[stub_model_loaded("m1", estimated_size=full)],
                     final_ceiling=INCIDENT_CEILING)
    harness = await ripple_factory(make_config([
        host_config("A", a.url, node_id=a.state.node_id, weight=3),
        host_config("B", b.url, node_id=b.state.node_id, weight=2),
    ]))

    response = await harness.chat(chat_body("m1", prompt_for(0) + LONG_PROMPT,
                                            turns=2))
    assert response.status_code == 503
    error = response.json()["error"]
    assert error["reason"] == "prefill_headroom"
    assert "213" in error["message"] and "headroom" in error["message"]
    assert a.state.chat_calls == 0 and b.state.chat_calls == 0
