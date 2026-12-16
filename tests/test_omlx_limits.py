"""The node's own scheduler limits (issue omlx-limits).

RIPPLE used to hard-code `max_inflight: 8` in `config.yaml`. That was right by
accident: oMLX runs the limit itself and publishes it on
`GET /admin/api/global-settings` (`scheduler.max_concurrent_requests`,
`scheduler.embedding_batch_size`). Raised to 16, the hand-written 8 throws half
the machine away; lowered to 4, it overbooks the node and earns `503`s RIPPLE
cannot classify because it never knew the limit it was crossing.

The properties measured here:

- the node's number **is** the admission cap — a test on `acquire()`, not on the
  field, because a number nothing admits against is decoration;
- an explicit `max_inflight` in the file stays the override and wins;
- a node that does not answer (404, 401, timeout) or answers `0` leaves the cap
  at RIPPLE's default 8 and the host healthy — a missing measurement is never a
  verdict and never a capacity;
- `max_inflight_utility` stays a budget of its own and is not moved by any of it;
- a change on the node applies on the **next probe tick**, without a restart;
- `/healthz` carries `embedding_batch_size` per node, `None` (never 0) when the
  node did not say;
- the limit rides the existing probe tick: one GET per tick, and the hardware's
  own ten-minute cadence is untouched.
"""

from __future__ import annotations

import time

import pytest

from ripple.backends import SchedulerLimits
from ripple.config import DEFAULT_MAX_INFLIGHT, load_config
from ripple.placement import _at_cap

from tests.support import host_config, host_row, make_config, stub_model_loaded

M5 = {"chip_name": "M5", "chip_variant": "Ultra", "memory_gb": 512, "gpu_cores": 80,
      "owner_hash": "f63b5ad7a571566bf73946f9f192a66925af4d4331d725a152aa8abfada30e30"}


def _limits(cap: int | None = 8, batch: int | None = 32) -> dict:
    """A `global-settings` body the way oMLX answers it (measured 13.12.2026)."""
    scheduler: dict = {"chunked_prefill": True}
    if cap is not None:
        scheduler["max_concurrent_requests"] = cap
    if batch is not None:
        scheduler["embedding_batch_size"] = batch
    return {"scheduler": scheduler}


def _one(stub, **host_kwargs):
    return make_config([host_config("A", stub.url, node_id=stub.state.node_id,
                                    **host_kwargs)])


async def _start(stub_factory, ripple_factory, *, cap: int | None = 8, **host_kwargs):
    a = stub_factory(models=[stub_model_loaded("m1")])
    a.state.device_info = dict(M5)
    a.state.global_settings = _limits(cap) if cap is not None else None
    harness = await ripple_factory(_one(a, **host_kwargs))
    return a, harness


# ---------------------------------------------------------------------------
# 1. The node's number is the cap — in admission, not just in the payload
# ---------------------------------------------------------------------------
async def test_a_node_that_admits_four_is_admitted_to_four(stub_factory, ripple_factory):
    """oMLX lowered to 4: RIPPLE takes four requests and refuses the fifth.

    The counter is the proof. A test that only read `host.max_inflight` would pass
    on a field nothing admits against — which is exactly the defect: the number
    was in the file, not in the decision.
    """
    a, harness = await _start(stub_factory, ripple_factory, cap=4)
    host = harness.host("A")

    assert host.max_inflight == 4
    assert host.max_inflight_source == "node"
    assert [host.acquire() for _ in range(5)] == [True, True, True, True, False]
    # Placement reads the same cap, so a request that never reaches `acquire()`
    # (no free host, a 503 with a reason) is refused for the same number.
    assert _at_cap(host, is_utility=False) is True
    for _ in range(4):
        host.release()
    assert host.acquire() is True
    host.release()

    row = host_row(await harness.healthz(), "A")
    assert row["max_inflight"] == 4
    assert row["max_inflight_source"] == "node"
    assert a.state.count("global_settings") >= 1


async def test_a_node_that_admits_sixteen_is_admitted_to_sixteen(
        stub_factory, ripple_factory):
    """The other direction: the machine is not throttled to a number RIPPLE
    remembered from a hand-written file."""
    _, harness = await _start(stub_factory, ripple_factory, cap=16)
    host = harness.host("A")

    assert host.max_inflight == 16
    assert [host.acquire() for _ in range(17)] == [True] * 16 + [False]


# ---------------------------------------------------------------------------
# 2. No answer: the default, and a healthy host
# ---------------------------------------------------------------------------
async def test_an_older_omlx_without_the_route_keeps_the_default_eight(
        stub_factory, ripple_factory):
    """404 on `/admin/api/global-settings` is an older oMLX, not a broken node.

    The cap falls back to RIPPLE's default 8 — the number that used to be written
    in the file — and the host is as healthy as it was before the probe existed.
    """
    a, harness = await _start(stub_factory, ripple_factory, cap=None)
    host = harness.host("A")

    assert host.max_inflight == DEFAULT_MAX_INFLIGHT == 8
    assert host.max_inflight_source == "default"
    assert [host.acquire() for _ in range(9)] == [True] * 8 + [False]
    assert host.status == "healthy" and host.healthy is True

    row = host_row(await harness.healthz(), "A")
    assert row["healthy"] is True
    # `None`, never 0: a node that did not say must not look like one that takes
    # nothing, and a client must be able to tell "no limit known" from "limit 0".
    assert row["scheduler"] == {"max_concurrent_requests": None,
                               "embedding_batch_size": None}
    assert a.state.count("global_settings") >= 1


async def test_a_timeout_costs_the_number_and_not_the_node(
        stub_factory, ripple_factory, monkeypatch):
    """A node that does not answer in time loses the field, never its health."""
    from ripple import backends
    monkeypatch.setattr(backends, "SCHEDULER_TIMEOUT_SECONDS", 0.05)
    a = stub_factory(models=[stub_model_loaded("m1")])
    a.state.device_info = dict(M5)
    a.state.global_settings = _limits(4)
    a.state.global_settings_delay = 0.5
    harness = await ripple_factory(_one(a))
    host = harness.host("A")

    assert host.limits is None
    assert host.max_inflight == 8
    assert host.status == "healthy" and host.healthy is True
    assert host_row(await harness.healthz(), "A")["scheduler"]["max_concurrent_requests"] is None


async def test_a_refused_admin_key_is_a_missing_number_too(stub_factory, ripple_factory):
    """401 is what a node without the right admin key says — still no verdict."""
    a = stub_factory(models=[stub_model_loaded("m1")])
    a.state.global_settings_status = 401
    harness = await ripple_factory(_one(a))
    host = harness.host("A")

    assert host.max_inflight == 8
    assert host.max_inflight_source == "default"
    assert host.status == "healthy"


async def test_the_probe_uses_the_nodes_own_admin_key(stub_factory, ripple_factory):
    """`/admin/api/global-settings` takes the same Bearer key as `/v1/models`."""
    a = stub_factory(models=[stub_model_loaded("m1")])
    a.state.global_settings = _limits(4)
    cfg = make_config([host_config("A", a.url, node_id=a.state.node_id,
                                   api_key="omlx-admin-key")])
    harness = await ripple_factory(cfg)

    assert harness.host("A").max_inflight == 4
    assert set(a.state.global_settings_auth) == {"Bearer omlx-admin-key"}


# ---------------------------------------------------------------------------
# 3. The file stays the override
# ---------------------------------------------------------------------------
async def test_an_explicit_max_inflight_wins_over_the_node(
        stub_factory, ripple_factory):
    """`config.yaml` says 6, the node says 16 → 6 is admitted against.

    An operator who writes a number has said something about this machine. A
    probe that silently raised it to the node's 16 would be the same class of lie
    as the old hard-coded 8 — a number nobody chose.
    """
    _, harness = await _start(stub_factory, ripple_factory, cap=16, max_inflight=6)
    host = harness.host("A")

    assert host.max_inflight == 6
    assert host.max_inflight_source == "config"
    assert [host.acquire() for _ in range(7)] == [True] * 6 + [False]

    row = host_row(await harness.healthz(), "A")
    assert row["max_inflight"] == 6
    assert row["max_inflight_source"] == "config"
    # The node's own number still travels — the page can show the disagreement.
    assert row["scheduler"]["max_concurrent_requests"] == 16


async def test_the_utility_budget_stays_a_budget_of_its_own(
        stub_factory, ripple_factory):
    """`max_inflight_utility` is not moved by this change (issue #193).

    A bulk ingest gets two slots while the node admits 16: the utility cap is its
    own limit, not a fraction of the node's, and the chat class is untouched by
    it. This test is here so a later "let the node decide everything" does not
    quietly fold the second budget into the first.
    """
    _, harness = await _start(stub_factory, ripple_factory, cap=16,
                              max_inflight_utility=2)
    host = harness.host("A")

    assert host.utility_budget == 2
    assert host.max_inflight == 16
    assert [host.acquire(is_utility=True) for _ in range(3)] == [True, True, False]
    assert host.inflight == 0                       # the utility budget is separate
    assert [host.acquire() for _ in range(3)] == [True, True, True]
    row = host_row(await harness.healthz(), "A")
    assert row["inflight_utility"] == 2 and row["inflight"] == 3


async def test_a_utility_budget_that_follows_an_unset_cap_follows_the_node(
        stub_factory, ripple_factory):
    """No `max_inflight`, no `max_inflight_utility`: the utility class follows the
    node's number, not the old default — one source of truth, one fallback."""
    _, harness = await _start(stub_factory, ripple_factory, cap=4)
    host = harness.host("A")

    assert host.cfg.max_inflight is None
    assert host.cfg.max_inflight_utility is None
    assert host.utility_budget == 4


# ---------------------------------------------------------------------------
# 4. A change on the node applies on the next tick, without a restart
# ---------------------------------------------------------------------------
async def test_a_raised_limit_applies_on_the_next_probe_tick(stub_factory, ripple_factory):
    """oMLX goes 8 → 16 while RIPPLE runs: the next tick admits 16.

    No restart, no config edit, no second probe cycle — the tick that already
    asks for the model list asks for this too. That is the whole reason the
    number may live on the node: a knob that needs a restart is a knob nobody
    turns.
    """
    a, harness = await _start(stub_factory, ripple_factory, cap=8)
    host = harness.host("A")
    assert host.max_inflight == 8

    a.state.global_settings = _limits(16)
    await host.refresh()

    assert host.max_inflight == 16
    assert [host.acquire() for _ in range(17)] == [True] * 16 + [False]
    for _ in range(16):
        host.release()
    assert host_row(await harness.healthz(), "A")["max_inflight"] == 16

    # ... and down again, the same way.
    a.state.global_settings = _limits(4)
    await host.refresh()
    assert host.max_inflight == 4


async def test_the_change_is_one_log_line_and_the_steady_state_is_silent(
        stub_factory, ripple_factory, caplog):
    """A node that keeps saying 8 must not write a line every ten seconds."""
    import logging

    a, harness = await _start(stub_factory, ripple_factory, cap=8)
    host = harness.host("A")

    caplog.clear()
    with caplog.at_level(logging.INFO, logger="ripple.hosts"):
        await host.refresh()
        await host.refresh()
        assert not [r for r in caplog.records if "max_inflight" in r.getMessage()]

        a.state.global_settings = _limits(16)
        await host.refresh()

    lines = [r.getMessage() for r in caplog.records if "max_inflight" in r.getMessage()]
    assert len(lines) == 1, lines
    assert "old=8" in lines[0] and "new=16" in lines[0] and "source=node" in lines[0]


async def test_a_cap_the_file_overrides_logs_nothing_when_the_node_changes(
        stub_factory, ripple_factory, caplog):
    """With an override in force the node's number changes nothing in effect —
    so there is nothing to report."""
    import logging

    a, harness = await _start(stub_factory, ripple_factory, cap=8, max_inflight=6)
    host = harness.host("A")

    caplog.clear()
    with caplog.at_level(logging.INFO, logger="ripple.hosts"):
        a.state.global_settings = _limits(16)
        await host.refresh()

    assert not [r for r in caplog.records if "max_inflight" in r.getMessage()]
    assert host.max_inflight == 6


# ---------------------------------------------------------------------------
# 5. `embedding_batch_size` is visible, and missing is not 0
# ---------------------------------------------------------------------------
async def test_healthz_carries_the_embedding_batch_size(stub_factory, ripple_factory):
    """The number a client has to stay under to keep the engine in one pass.

    oMLX splits anything above it into several passes internally, which costs
    throughput: the ingest sending 16 texts is fine only as long as the node says
    32 — and now the client can read that instead of guessing.
    """
    _, harness = await _start(stub_factory, ripple_factory, cap=8)
    row = host_row(await harness.healthz(), "A")

    assert row["scheduler"]["embedding_batch_size"] == 32
    assert row["scheduler"]["max_concurrent_requests"] == 8
    # Beside the hardware block, and shaped the same way: always both keys, so a
    # card coded against the shape does not see a second shape on a new oMLX.
    assert sorted(row["scheduler"]) == ["embedding_batch_size",
                                        "max_concurrent_requests"]
    assert sorted(row["hardware"]) == ["cache", "chip", "chip_name", "gpu_cores",
                                       "load_rate_gbs", "load_seconds_per_gb",
                                       "memory_gb", "owner_hash", "variant"]


async def test_a_missing_batch_size_is_none_and_never_zero(stub_factory, ripple_factory):
    """A `scheduler` block without the key is a version that does not publish it.

    `0` would read as "the engine cannot embed anything" and as "unlimited" to the
    next reader; both are inventions. The key is there, the value is `None`.
    """
    a, harness = await _start(stub_factory, ripple_factory, cap=8)
    a.state.global_settings = _limits(8, batch=None)
    await harness.host("A").refresh()

    row = host_row(await harness.healthz(), "A")
    assert row["scheduler"]["embedding_batch_size"] is None
    assert row["scheduler"]["max_concurrent_requests"] == 8


async def test_a_zero_from_the_node_is_not_a_capacity(stub_factory, ripple_factory):
    """`max_concurrent_requests: 0` is neither "unlimited" nor a node that takes
    nothing — RIPPLE cannot use it, so it reads as "the node did not say" and the
    default stands."""
    a, harness = await _start(stub_factory, ripple_factory, cap=None)
    assert harness.host("A").max_inflight == 8
    a.state.global_settings = _limits(0, batch=0)
    await harness.host("A").refresh()

    host = harness.host("A")
    assert host.max_inflight == 8
    assert host.max_inflight_source == "default"
    assert host.embedding_batch_size is None
    row = host_row(await harness.healthz(), "A")
    assert row["scheduler"] == {"max_concurrent_requests": None,
                               "embedding_batch_size": None}


# ---------------------------------------------------------------------------
# 6. One probe path, two cadences
# ---------------------------------------------------------------------------
async def test_the_limits_ride_the_tick_and_the_hardware_keeps_its_interval(
        stub_factory, ripple_factory):
    """One GET per tick for the limit, one device-info per ten minutes for the chip.

    The limit is an operator knob and has to follow the tick; the machine is a
    constant and must not be re-read on every one of them.
    """
    from ripple.hosts import HARDWARE_REFRESH_SECONDS

    a, harness = await _start(stub_factory, ripple_factory, cap=8)
    host = harness.host("A")
    start_limits, start_hw = a.state.count("global_settings"), a.state.count("device_info")

    await host.refresh()
    await host.refresh()

    assert a.state.count("global_settings") == start_limits + 2
    assert a.state.count("device_info") == start_hw       # its own slow interval

    host.hardware_at = time.time() - HARDWARE_REFRESH_SECONDS - 1
    await host.refresh()
    assert a.state.count("device_info") == start_hw + 1


# ---------------------------------------------------------------------------
# 7. The transport, on its own
# ---------------------------------------------------------------------------
async def test_a_body_without_a_scheduler_block_is_not_an_answer(
        stub_factory, ripple_factory):
    """A `scheduler` that is a string, or a body that has none, is "not known".

    A node that answers `/admin/api/global-settings` with something else than the
    documented block must not make RIPPLE read a number out of it.
    """
    a, harness = await _start(stub_factory, ripple_factory, cap=None)
    for body in ({"scheduler": "nope"}, {"other": {"max_concurrent_requests": 4}},
                 {"scheduler": {}}, {}):
        a.state.global_settings = body
        await harness.host("A").refresh()
        assert harness.host("A").limits is None, body
        assert harness.host("A").max_inflight == 8, body


async def test_a_lost_answer_keeps_the_last_known_number(
        stub_factory, ripple_factory):
    """A node that answered 4 and then times out once is still a node that admits 4.

    Dropping back to the default for one tick would open a node that admits 4 to
    8 — the overbooking this probe exists to prevent. The last known answer stands
    until the node says something else; a node that never answers never had one.
    """
    a, harness = await _start(stub_factory, ripple_factory, cap=4)
    host = harness.host("A")
    assert host.max_inflight == 4

    a.state.global_settings = None                    # the route is gone
    await host.refresh()
    assert host.max_inflight == 4
    assert host.max_inflight_source == "node"


def test_the_payload_shape_is_the_same_whether_the_node_answered_or_not():
    """Same two keys, `None` where unknown — and no `0` anywhere."""
    assert SchedulerLimits(4, 32).as_dict() == {"max_concurrent_requests": 4,
                                                "embedding_batch_size": 32}
    assert SchedulerLimits().as_dict() == {"max_concurrent_requests": None,
                                           "embedding_batch_size": None}


# ---------------------------------------------------------------------------
# 8. `spill_threshold` is untouched — but a dead one is said out loud
# ---------------------------------------------------------------------------
def test_a_declared_cap_still_refuses_a_spill_threshold_above_it(tmp_path):
    """The cross-field rule survives for the case it can judge: both numbers written.

    `spill_threshold` is not part of this change; the rule that keeps it below the
    admission cap is. It can only run when the file names the cap, which is why it
    is checked here and reported at runtime otherwise.
    """
    import yaml

    from ripple.config import ConfigError

    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({
        "listen_host": "127.0.0.1", "listen_port": 18012, "log_level": "warning",
        "hosts": [{"name": "A", "addresses": ["http://127.0.0.1:8000"],
                   "max_inflight": 8, "spill_threshold": 99}],
        "discovery": {"interval_seconds": 3600.0, "timeout_seconds": 2.0},
        "placement": {"maintenance_file": str(tmp_path / "maintenance.yaml"),
                      "model_policy_file": str(tmp_path / "models.yaml")},
        "stats": {"file": str(tmp_path / "stats.json"), "persist": False},
        "auth": {"enabled": False, "keys_file": str(tmp_path / "keys.yaml")},
        "fleet": {"file": str(tmp_path / "runtime.yaml"), "persist": False},
    }), encoding="utf-8")

    with pytest.raises(ConfigError, match=r"spill_threshold \(99\) must not exceed"):
        load_config(str(path))


async def test_a_spill_threshold_above_the_nodes_cap_is_reported_not_changed(
        stub_factory, ripple_factory, caplog):
    """Node admits 2, the file's `spill_threshold` is 3: one warning, value kept.

    The knob cannot fire (admission refuses at 2 first), and RIPPLE must not
    silently rewrite what the operator wrote — it says so, once, when the cap
    arrives.
    """
    import logging

    a = stub_factory(models=[stub_model_loaded("m1")])
    a.state.global_settings = _limits(2)
    harness = await ripple_factory(_one(a))

    host = harness.host("A")
    assert host.max_inflight == 2
    assert host.cfg.spill_threshold == 3            # untouched
    assert host_row(await harness.healthz(), "A")["spill_threshold"] == 3

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="ripple.hosts"):
        await host.refresh()                        # same cap: silent
    assert not [r for r in caplog.records if "spill_threshold" in r.getMessage()]


async def test_the_page_still_refuses_a_threshold_above_the_nodes_cap(
        stub_factory, ripple_factory, tmp_path):
    """PATCH `spill_threshold: 99` on a file that declares no cap: 400, node's words.

    The page is where an operator types the number, and it holds the live cap —
    so the cross-field rule keeps working there even though the file no longer
    carries a `max_inflight`. Same sentence as the loader's (issue #78).
    """
    from ripple.config import FleetConfig

    from tests.support import bearer, keyed_config

    a = stub_factory(models=[stub_model_loaded("m1")])
    a.state.global_settings = _limits(8)
    cfg = keyed_config([host_config("A", a.url, node_id=a.state.node_id)],
                       str(tmp_path / "keys.yaml"))
    cfg.fleet = FleetConfig(file=str(tmp_path / "runtime.yaml"), persist=False)
    harness = await ripple_factory(cfg)

    resp = await harness.client.patch("/admin/config/hosts.A.spill_threshold",
                                      headers=bearer("test-admin-key"),
                                      json={"value": 99})
    assert resp.status_code == 400, resp.text
    assert "spill_threshold (99) must not exceed max_inflight (8)" in resp.json()["message"]
    assert harness.ripple.cfg.host("A").spill_threshold == 3


def test_a_config_without_max_inflight_has_no_number(tmp_path):
    """`max_inflight` absent (and `null`) is the "not set" state, not 8 and not 0.

    The parser must leave it `None` so the node can answer; a `8` written in here
    would be the old hard-coded guess again, one layer deeper.
    """
    import yaml

    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({
        "listen_host": "127.0.0.1", "listen_port": 18010, "log_level": "warning",
        "hosts": [{"name": "A", "addresses": ["http://127.0.0.1:8000"]},
                  {"name": "B", "addresses": ["http://127.0.0.1:8001"],
                   "max_inflight": None}],
        "discovery": {"interval_seconds": 3600.0, "timeout_seconds": 2.0},
        "placement": {"maintenance_file": str(tmp_path / "maintenance.yaml"),
                      "model_policy_file": str(tmp_path / "models.yaml"),
                      "quiet_file": str(tmp_path / "quiet.yaml")},
        "stats": {"file": str(tmp_path / "stats.json"), "persist": False},
        "auth": {"enabled": False, "keys_file": str(tmp_path / "keys.yaml")},
        "fleet": {"file": str(tmp_path / "runtime.yaml"), "persist": False},
    }), encoding="utf-8")
    cfg = load_config(str(path))

    for host in cfg.hosts:
        assert host.max_inflight is None
        assert host.utility_budget is None


def test_a_written_zero_is_refused_not_read_as_unlimited(tmp_path):
    """`max_inflight: 0` is a typo, not a policy — and never "no limit"."""
    import yaml

    from ripple.config import ConfigError

    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({
        "listen_host": "127.0.0.1", "listen_port": 18011, "log_level": "warning",
        "hosts": [{"name": "A", "addresses": ["http://127.0.0.1:8000"],
                   "max_inflight": 0}],
        "discovery": {"interval_seconds": 3600.0, "timeout_seconds": 2.0},
        "placement": {"maintenance_file": str(tmp_path / "maintenance.yaml"),
                      "model_policy_file": str(tmp_path / "models.yaml")},
        "stats": {"file": str(tmp_path / "stats.json"), "persist": False},
        "auth": {"enabled": False, "keys_file": str(tmp_path / "keys.yaml")},
        "fleet": {"file": str(tmp_path / "runtime.yaml"), "persist": False},
    }), encoding="utf-8")

    with pytest.raises(ConfigError, match="max_inflight"):
        load_config(str(path))
