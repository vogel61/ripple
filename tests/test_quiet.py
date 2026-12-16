"""The measurement window (issue #281): serve only the listed client keys.

A load benchmark of the embedding/reranker path is polluted by every other
operator's request, and node maintenance is the wrong tool: it takes the node out
of the pool and blocks our own load generator with it. The window is the
opposite — the pool serves, but only the keys the measurement belongs to.

The feature is judged on its **return path**: the window is an end stamp in a
file, it expires by a clock comparison (no process, no `finally`), a broken file
means "no window", and nothing in it can lock the operator out of his own
instance. Every test below is one of those sentences.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import yaml

from ripple.config import PlacementConfig, load_config
from ripple.doctor import OK, WARN, _check_quiet
from ripple.proxy import Ripple
from ripple.quiet import Quiet, QuietError, Window, load as load_quiet, save as save_quiet

from tests.support import (StubModel, bearer, chat_body, closed_port, host_config,
                           keyed_config, make_config, wait_until)

ADMIN = bearer("test-admin-key")
MODEL = "m1"
#: The two addresses a test needs: a LAN client (a real, non-exempt caller) and
#: loopback (the operator's own door, which the window must never close).
LAN = ("10.9.8.7", 4711)
LOOPBACK = ("127.0.0.1", 4711)


def _models() -> list[StubModel]:
    return [StubModel(id=MODEL, loaded=True, estimated_size=100_000_000_000)]


# ---------------------------------------------------------------------------
# The harness: one Ripple, two client addresses, restartable
# ---------------------------------------------------------------------------
async def _start(cfg):
    ripple = Ripple(cfg)
    await ripple.fleet.start(warmup=False)
    await wait_until(lambda: all(h.models for h in ripple.fleet.hosts), timeout=15)
    lan = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=ripple.app, client=LAN),
        base_url="http://ripple", timeout=30.0)
    loop = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=ripple.app, client=LOOPBACK),
        base_url="http://ripple", timeout=30.0)
    return SimpleNamespace(ripple=ripple, lan=lan, loop=loop)


@pytest.fixture
async def env(stub_factory, tmp_path):
    """A one-node Ripple with client auth on, two keys and a temp quiet file.

    `env.start()` builds another Ripple from the *same* config — the restart the
    acceptance list asks for — and hands back its own clients.
    """
    stub = stub_factory(models=_models())
    cfg = keyed_config([host_config("n1", stub.url)], str(tmp_path / "keys.yaml"))
    cfg.placement = replace(cfg.placement, quiet_file=str(tmp_path / "quiet.yaml"))
    started = []

    async def start(config=cfg):
        one = await _start(config)
        started.append(one)
        return one

    first = await start()
    keys = {name: first.ripple.keys.create(name, "batch" if name == "bench" else
                                          "interactive").key
            for name in ("bench", "other")}
    yield SimpleNamespace(start=start, first=first, keys=keys, cfg=cfg, stub=stub,
                          path=Path(cfg.placement.quiet_file), tmp_path=tmp_path)
    for one in started:
        await one.lan.aclose()
        await one.loop.aclose()
        await one.ripple.fleet.stop()
        await one.ripple.proxy_client.aclose()
    await asyncio.sleep(0.01)


async def _open(one, *, minutes=30, keys=("bench",), reason="embedding benchmark"):
    return await one.lan.post("/admin/quiet", headers=ADMIN,
                              json={"minutes": minutes, "keys": list(keys),
                                    "reason": reason})


async def _chat(one, key: str, client=None, prompt: str = "hello"):
    return await (client or one.lan).post(
        "/v1/chat/completions", json=chat_body(MODEL, prompt, turns=1),
        headers=bearer(key))


# ---------------------------------------------------------------------------
# 1. Two keys, the window serves one of them
# ---------------------------------------------------------------------------
async def test_a_listed_key_is_served_and_another_is_refused_with_503(env):
    """The acceptance sentence: A is served, B gets 503 + the two headers."""
    resp = await _open(env.first, keys=("bench",))
    assert resp.status_code == 200, resp.text
    opened = resp.json()
    assert opened["open"] is True
    assert opened["keys"] == ["bench"]
    assert opened["reason"] == "embedding benchmark"
    # The answer carries the effective end time, and it is the length that was
    # asked for (a couple of seconds of clock tolerance on either side).
    until = datetime.fromisoformat(opened["until"])
    left = (until - datetime.now().astimezone()).total_seconds()
    assert 30 * 60 - 5 <= left <= 30 * 60 + 5, left
    assert 1795 <= opened["seconds_left"] <= 1800

    served = await _chat(env.first, env.keys["bench"])
    assert served.status_code == 200, served.text
    assert env.stub.state.chat_calls == 1

    refused = await _chat(env.first, env.keys["other"])
    assert refused.status_code == 503
    assert refused.headers["x-ripple-reason"] == "quiet_window"
    retry_after = int(refused.headers["Retry-After"])
    assert 1 <= retry_after <= 1800
    assert refused.json()["error"]["code"] == "quiet_window"
    assert refused.json()["error"]["reason"] == "quiet_window"
    # Refused *before* the node was asked: the measurement stays clean.
    assert env.stub.state.chat_calls == 1

    # …and the count of what was held off is in /healthz for the dashboard.
    health = (await env.first.lan.get("/healthz")).json()
    assert health["quiet"]["open"] is True
    assert health["quiet"]["refused"] == 1
    assert health["quiet"]["keys"] == ["bench"]


async def test_the_refusal_says_how_long_the_window_has_left(env):
    """`Retry-After` is the remaining seconds, not a constant and not zero."""
    opened = (await _open(env.first, minutes=5)).json()
    refused = await _chat(env.first, env.keys["other"])
    assert refused.status_code == 503
    header = int(refused.headers["Retry-After"])
    assert 1 <= header <= 300
    # The same number the window itself computes — one clock, one answer.
    window = env.first.ripple.quiet.active()
    assert abs(header - window.seconds_left()) <= 2


# ---------------------------------------------------------------------------
# 2. The window survives a restart and expires on its own
# ---------------------------------------------------------------------------
async def test_the_window_survives_a_restart_of_the_instance(env):
    """A restart keeps it — the file holds the end stamp, not a flag in memory."""
    assert (await _open(env.first, keys=("bench",))).status_code == 200
    assert env.path.is_file()

    restarted = await env.start()
    assert restarted.ripple is not env.first.ripple
    health = (await restarted.lan.get("/healthz")).json()
    assert health["quiet"]["open"] is True
    assert health["quiet"]["keys"] == ["bench"]

    assert (await _chat(restarted, env.keys["bench"])).status_code == 200
    refused = await _chat(restarted, env.keys["other"])
    assert refused.status_code == 503
    assert refused.headers["x-ripple-reason"] == "quiet_window"


async def test_the_window_ends_by_the_clock_and_no_process_has_to_run(env):
    """The return path: `now < until`, checked on the request, nothing else."""
    assert (await _open(env.first, keys=("bench",))).status_code == 200
    assert (await _chat(env.first, env.keys["other"])).status_code == 503

    # Move the end stamp into the past — as if the window had simply run out
    # while the process was busy. No task, no timer, no shutdown hook.
    env.first.ripple.quiet.window.until = (
        datetime.now().astimezone() - timedelta(seconds=1))
    assert (await _chat(env.first, env.keys["other"])).status_code == 200
    health = (await env.first.lan.get("/healthz")).json()
    assert health["quiet"]["open"] is False
    assert health["quiet"]["until"] is None


async def test_an_expired_file_is_no_window_after_a_restart(env):
    """A stamp in the past is read as "serve everybody", never as "forever"."""
    store = Quiet(path=env.path, max_minutes=240)
    store.window = Window(until=datetime.now().astimezone() - timedelta(minutes=1),
                          keys=["bench"], reason="forgotten")
    save_quiet(store)
    assert env.path.is_file()

    restarted = await env.start()
    assert restarted.ripple.quiet.active() is None
    assert (await _chat(restarted, env.keys["other"])).status_code == 200
    assert (await restarted.lan.get("/healthz")).json()["quiet"]["open"] is False


# ---------------------------------------------------------------------------
# 3. DELETE ends it, and the next request notices
# ---------------------------------------------------------------------------
async def test_delete_ends_the_window_for_the_next_request(env):
    assert (await _open(env.first, keys=("bench",))).status_code == 200
    assert (await _chat(env.first, env.keys["other"])).status_code == 503

    closed = await env.first.lan.delete("/admin/quiet", headers=ADMIN)
    assert closed.status_code == 200
    assert closed.json()["open"] is False
    assert not env.path.exists()          # the file is the state; it is gone

    assert (await _chat(env.first, env.keys["other"])).status_code == 200
    # …and a restart after the delete does not resurrect it either.
    restarted = await env.start()
    assert (await restarted.lan.get("/healthz")).json()["quiet"]["open"] is False
    assert (await _chat(restarted, env.keys["other"])).status_code == 200


# ---------------------------------------------------------------------------
# 4. What must never be opened: an unknown name, an empty list, too long
# ---------------------------------------------------------------------------
async def test_an_unknown_key_name_is_refused_and_no_window_opens(env):
    resp = await _open(env.first, keys=("bench", "typo"))
    assert resp.status_code == 400
    assert "typo" in resp.json()["error"]["message"]
    assert env.first.ripple.quiet.active() is None
    assert not env.path.exists()
    assert (await _chat(env.first, env.keys["other"])).status_code == 200


async def test_an_empty_key_list_is_refused(env):
    """An empty list would refuse every client, including us."""
    resp = await _open(env.first, keys=())
    assert resp.status_code == 400
    assert "at least one" in resp.json()["error"]["message"]
    assert env.first.ripple.quiet.active() is None
    # A body without `keys` at all is the same refusal, not an empty window.
    resp = await env.first.lan.post("/admin/quiet", headers=ADMIN,
                                    json={"minutes": 30})
    assert resp.status_code == 400
    assert env.first.ripple.quiet.active() is None


async def test_a_window_cannot_be_opened_without_client_auth(env):
    """No client auth means no key to serve — the window would refuse everybody."""
    env.cfg.auth = replace(env.cfg.auth, enabled=False)
    open_auth = await env.start()
    resp = await _open(open_auth)
    assert resp.status_code == 400
    assert "auth.enabled" in resp.json()["error"]["message"]
    assert open_auth.ripple.quiet.active() is None


async def test_a_window_longer_than_the_maximum_is_refused(env):
    """240 min by default: a forgotten window must not quiet the fleet for days."""
    assert PlacementConfig().quiet_max_minutes == 240
    resp = await _open(env.first, minutes=241)
    assert resp.status_code == 400
    assert "maximum" in resp.json()["error"]["message"]
    assert env.first.ripple.quiet.active() is None
    # The boundary itself is accepted.
    assert (await _open(env.first, minutes=240)).status_code == 200


async def test_the_maximum_is_configurable(env):
    env.cfg.placement = replace(env.cfg.placement, quiet_max_minutes=5)
    short = await env.start()
    assert (await _open(short, minutes=10)).status_code == 400
    assert (await _open(short, minutes=5)).status_code == 200


async def test_minutes_must_be_a_positive_number(env):
    for bad in (0, -5, "soon", None):
        resp = await _open(env.first, minutes=bad)
        assert resp.status_code == 400, bad
        assert env.first.ripple.quiet.active() is None


# ---------------------------------------------------------------------------
# 5. A file nobody can read is no window
# ---------------------------------------------------------------------------
def test_an_unreadable_file_means_no_window(tmp_path):
    path = tmp_path / "quiet.yaml"
    path.write_text("{not yaml: [", encoding="utf-8")
    store = load_quiet(path)
    assert store.active() is None
    assert store.view()["open"] is False


def test_a_file_without_a_usable_end_stamp_means_no_window(tmp_path):
    path = tmp_path / "quiet.yaml"
    for payload in ({"version": 1},                      # no `until`
                    {"until": "not a stamp", "keys": ["bench"]},
                    {"until": "2030-01-01T00:00:00+01:00"},        # no key list
                    {"until": "2030-01-01T00:00:00+01:00", "keys": []}):
        path.write_text(yaml.safe_dump(payload), encoding="utf-8")
        assert load_quiet(path).active() is None, payload
    # A directory where the file should be is no window either.
    assert load_quiet(tmp_path / "nope" / "quiet.yaml").active() is None


async def test_an_unreadable_file_does_not_quiet_a_running_instance(env):
    env.path.write_text("{{{ not: yaml: [", encoding="utf-8")
    restarted = await env.start()
    assert restarted.ripple.quiet.active() is None
    assert (await _chat(restarted, env.keys["other"])).status_code == 200


# ---------------------------------------------------------------------------
# 6. The expiry arithmetic, on its own
# ---------------------------------------------------------------------------
def test_expiry_arithmetic():
    now = datetime.now().astimezone()
    past = Window(until=now - timedelta(seconds=30), keys=["bench"])
    assert past.active(now) is False
    assert past.seconds_left(now) == 0
    assert past.minutes_left(now) == 0.0

    future = Window(until=now + timedelta(seconds=90), keys=["bench"])
    assert future.active(now) is True
    assert future.seconds_left(now) == 90
    # Rounded up: a `Retry-After: 0` would invite a retry inside the window.
    assert Window(until=now + timedelta(seconds=0.2), keys=["bench"]) \
        .seconds_left(now) == 1
    assert Window(until=now + timedelta(minutes=30), keys=["bench"]) \
        .minutes_left(now) == 30.0


def test_a_window_without_keys_cannot_be_opened(tmp_path):
    store = Quiet(path=tmp_path / "quiet.yaml")
    with pytest.raises(QuietError):
        store.open(minutes=30, keys=[])
    with pytest.raises(QuietError):
        store.open(minutes=30, keys=["bench"], known=["other"])
    assert store.window is None
    # A name that exists is fine, and duplicates collapse.
    window = store.open(minutes=30, keys=["bench", "bench"], known=["bench"])
    assert window.keys == ["bench"]


def test_the_file_carries_the_end_stamp_and_nothing_that_could_be_stale(tmp_path):
    path = tmp_path / "quiet.yaml"
    store = Quiet(path=path)
    store.open(minutes=10, keys=["bench"], reason="rerank benchmark", by="dashboard")
    save_quiet(store)
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert set(raw) == {"version", "until", "keys", "since", "reason", "by"}
    assert raw["keys"] == ["bench"]
    # A fresh reader gets the same window back.
    again = load_quiet(path)
    assert again.active() is not None
    assert again.window.keys == ["bench"]
    assert again.window.reason == "rerank benchmark"


# ---------------------------------------------------------------------------
# 7. The operator is never locked out
# ---------------------------------------------------------------------------
async def test_admin_healthz_dashboard_and_loopback_stay_reachable(env):
    assert (await _open(env.first, keys=("bench",))).status_code == 200

    # /healthz, unkeyed: the page has to be able to say a window is open.
    health = await env.first.lan.get("/healthz")
    assert health.status_code == 200
    assert health.json()["quiet"]["open"] is True

    # The admin surface, with the admin key.
    assert (await env.first.lan.get("/admin/quiet", headers=ADMIN)).status_code == 200
    assert (await env.first.lan.get("/admin/keys", headers=ADMIN)).status_code == 200

    # The dashboard shell and the listing endpoint.
    assert (await env.first.lan.get("/")).status_code == 200
    assert (await env.first.lan.get("/v1/models",
                                    headers=bearer(env.keys["other"]))).status_code == 200

    # Loopback traffic is never held off, whatever key it carries: the operator's
    # own bench on this machine must not be stopped by his own window.
    served = await _chat(env.first, env.keys["other"], client=env.first.loop)
    assert served.status_code == 200


async def test_a_refused_request_is_logged_and_counted_once(env):
    assert (await _open(env.first, keys=("bench",))).status_code == 200
    for _ in range(3):
        assert (await _chat(env.first, env.keys["other"])).status_code == 503
    assert env.first.ripple.quiet_refusals == 3
    # A new window starts its own count.
    assert (await _open(env.first, keys=("bench",))).status_code == 200
    assert env.first.ripple.quiet_refusals == 0


# ---------------------------------------------------------------------------
# `ripple doctor` and the configuration
# ---------------------------------------------------------------------------
def test_doctor_reports_an_open_window_with_its_remaining_time(tmp_path):
    cfg = make_config([host_config("n1", "http://192.0.2.1:8000")])
    cfg.placement = replace(cfg.placement, quiet_file=str(tmp_path / "quiet.yaml"))
    quiet_check = _check_quiet(cfg)
    assert quiet_check.name == "quiet"
    assert quiet_check.status == OK
    assert "no measurement window" in quiet_check.reason

    store = Quiet(path=tmp_path / "quiet.yaml")
    store.open(minutes=30, keys=["bench"], reason="embedding benchmark")
    save_quiet(store)
    quiet_check = _check_quiet(cfg)
    assert quiet_check.status == WARN
    assert "29" in quiet_check.reason or "30" in quiet_check.reason
    assert quiet_check.detail["keys"] == ["bench"]
    assert quiet_check.detail["seconds_left"] > 0


def test_doctor_treats_an_expired_or_unreadable_file_as_no_window(tmp_path):
    cfg = make_config([host_config("n1", "http://192.0.2.1:8000")])
    path = tmp_path / "quiet.yaml"
    cfg.placement = replace(cfg.placement, quiet_file=str(path))

    store = Quiet(path=path)
    store.window = Window(until=datetime.now().astimezone() - timedelta(minutes=1),
                          keys=["bench"])
    save_quiet(store)
    assert _check_quiet(cfg).status == OK

    path.write_text("{broken", encoding="utf-8")
    check = _check_quiet(cfg)
    assert check.status == WARN
    assert "no window" in check.reason


def test_the_new_options_load_from_a_config_file(tmp_path):
    data = {
        "listen_host": "127.0.0.1",
        "listen_port": closed_port(),
        "log_level": "warning",
        "hosts": [{"name": "n1", "addresses": ["http://127.0.0.1:8000"], "weight": 1}],
        "discovery": {"interval_seconds": 3600.0, "timeout_seconds": 2.0},
        "placement": {
            "loading": {"calibration_file": str(tmp_path / "calibration.yaml")},
            "maintenance_file": str(tmp_path / "maintenance.yaml"),
            "model_policy_file": str(tmp_path / "models.yaml"),
            "quiet_file": str(tmp_path / "quiet.yaml"),
            "quiet_max_minutes": 90,
        },
        "stats": {"file": str(tmp_path / "host_stats.json"), "persist": False},
        "auth": {"enabled": False, "keys_file": str(tmp_path / "keys.yaml")},
        "fleet": {"file": str(tmp_path / "runtime.yaml")},
    }
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    cfg = load_config(str(path))
    assert cfg.placement.quiet_file == str(tmp_path / "quiet.yaml")
    assert cfg.placement.quiet_max_minutes == 90.0
    # The defaults are the ones the issue asks for, on an untouched config.
    assert PlacementConfig().quiet_file.endswith("quiet.yaml")
    assert PlacementConfig().quiet_max_minutes == 240.0
