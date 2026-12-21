"""`POST /admin/discover` against key-protected nodes (issue #155).

The sweep from the page is `ripple discover --scan` (manual §5.6.2, callout
7.2). Measured on a live instance it reported both nodes as model-less and
without admin rights, because `ripple/proxy.py` called `scan_network` without the
oMLX key: every `/v1/models` probe answered 401, so `models: []` and
`admin: false` were true of *every* build, not of the nodes.

The node here is the keyed stdlib stub from `tests/test_discover.py` — the one
stub in the suite that answers 401 without its key. No new server, and no test
touches a real node.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, List
from urllib.parse import urlparse

import httpx
import pytest
import uvicorn
import yaml
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from ripple.backends import ModelInfo
from ripple.config import (FleetConfig, HostConfig, PlacementConfig,
                           host_from_block, load_config, load_overlay)
from ripple.hosts import HostRuntime
from ripple.init import Node, config_document, secrets_document
from ripple.proxy import Ripple
from ripple.sizes import OffloadInfo
from tests.support import (bearer, chat_body, closed_port, host_config, keyed_config,
                           make_config, prompt_for, StubModel, stub_model_loaded,
                           wait_until)
from tests.test_discover import NodeConfig, StubNode

ADMIN = bearer("test-admin-key")
KEY = "secret"
MODELS = ["DeepSeek-V4.1-Flash-1017-oQ4e-mtp", "Qwen3.5-9B-oQ4e-mtp"]


@pytest.fixture
def keyed_node() -> Any:
    """A stub oMLX node that answers `/v1/models` and `/admin/api/models` only
    with `Bearer secret` — identity stays free."""
    stub = StubNode(NodeConfig(models=list(MODELS), key=KEY, admin=True)).start()
    yield stub
    stub.stop()


def _cfg(tmp_path: Path, hosts: List[Any]) -> Any:
    """The test's own overlay file, never `~/.ripple/runtime.yaml`."""
    cfg = keyed_config(hosts, str(tmp_path / "keys.yaml"))
    cfg.fleet = FleetConfig(file=str(tmp_path / "runtime.yaml"), persist=False,
                            drain_seconds=5.0, drain_poll_seconds=0.01)
    return cfg


def _port(url: str) -> int:
    port = urlparse(url).port
    assert port is not None
    return port


async def _scan(harness: Any, stub: StubNode) -> Any:
    return await harness.client.post("/admin/discover", headers=ADMIN,
                                     json={"cidr": "127.0.0.1/32",
                                           "port": _port(stub.url), "timeout": 1.0})


async def test_the_sweep_reports_the_real_model_count_of_a_keyed_node(
        keyed_node: StubNode, ripple_factory: Callable[..., Any],
        tmp_path: Path) -> None:
    """The fleet's key is the sweep's key: `model_count` means what the manual says.

    The configured host carries the key (`defaults.api_key` lands on it at load),
    so the candidate it finds on the same network must be read with that key —
    the page offered these nodes as model-less and nobody would add one.
    """
    harness = await ripple_factory(
        _cfg(tmp_path, [host_config("A", keyed_node.url, api_key=KEY)]))

    resp = await _scan(harness, keyed_node)

    assert resp.status_code == 200, resp.text
    found = resp.json()["found"]
    assert len(found) == 1
    assert found[0]["model_count"] == len(MODELS), found[0]
    assert found[0]["models"] == sorted(MODELS)
    assert found[0]["admin"] is True
    assert found[0]["reason"] is None


async def test_without_a_key_the_sweep_still_runs_and_says_why_it_is_empty(
        keyed_node: StubNode, ripple_factory: Callable[..., Any],
        tmp_path: Path) -> None:
    """No key configured: identity needs none, so the node is still found — and
    the row names the 401 instead of reading as a node that carries nothing."""
    harness = await ripple_factory(_cfg(tmp_path, [host_config("A", keyed_node.url)]))

    resp = await _scan(harness, keyed_node)

    assert resp.status_code == 200, resp.text
    found = resp.json()["found"]
    assert len(found) == 1
    assert found[0]["model_count"] == 0
    assert found[0]["admin"] is False
    assert "401" in (found[0]["reason"] or ""), found[0]


# ---------------------------------------------------------------------------
# The sampler's key is `replication.admin_key` (issue #159)
# ---------------------------------------------------------------------------
SAMPLING = "no admin key for the per-host state sampling"
OMLX_KEY = "sk-omlx-sampling-test-key"


class _Unreachable:
    """A node that is never asked: any call here means the sampler went on blind."""

    async def get(self, *args: Any, **kwargs: Any) -> Any:
        raise httpx.ConnectError("no route to the node")


def _installed(tmp_path: Path, *, omlx_key: str = OMLX_KEY,
               keep_replication: bool = True) -> Any:
    """The configuration `ripple init` writes — or the same one without the key.

    `keep_replication=False` drops the `replication:` section: the shape of a
    pre-#159 install and of every hand-written configuration that fills only
    `defaults.api_key`.
    """
    nodes = [Node(name="A", addresses=["http://127.0.0.1:9"])]
    document = config_document(
        port=closed_port(), nodes=nodes,
        api_key=omlx_key, admin_key="test-admin-key", home=tmp_path)
    # …and the 0600 file the document points into (issue #179): a config with a
    # reference and no file behind it is a read-limited install, which is what
    # the third test in this group is about.
    secrets_path = tmp_path / ".ripple" / "secrets.yaml"
    secrets_path.parent.mkdir(parents=True, exist_ok=True)
    secrets_path.write_text(secrets_document(omlx_key, nodes, "test-admin-key"),
                            encoding="utf-8")
    if not keep_replication:
        document.pop("replication", None)
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return load_config(path)


class _Host:
    """What `_activity_state` reads from a `HostRuntime`: the config and the address."""

    def __init__(self, host_cfg: Any) -> None:
        self.cfg = host_cfg
        self.resolved_address = host_cfg.addresses[0]


def _sampler(cfg: Any) -> Any:
    """A `Ripple` carrying only what `_activity_state` reads — no server, no port."""
    ripple = object.__new__(Ripple)
    ripple.cfg = cfg
    ripple._activity_warned = False
    ripple.proxy_client = _Unreachable()
    return ripple


async def test_the_installed_config_emits_no_admin_key_warning(tmp_path, caplog):
    """Issue #159: what `init` writes is enough for the per-host state sampling.

    Before this, the install filled `defaults.api_key` only, and the first start
    logged `host_stats: no oMLX admin key` while `ripple doctor` reported admin
    rights as OK on the same file.
    """
    cfg = _installed(tmp_path)
    assert cfg.replication.admin_key == cfg.hosts[0].api_key

    with caplog.at_level(logging.WARNING):
        assert await _sampler(cfg)._activity_state(_Host(cfg.hosts[0])) is None

    assert SAMPLING not in caplog.text


async def test_only_defaults_api_key_warns_once_and_names_both_fields(tmp_path,
                                                                     caplog):
    """The warning says which key is missing and that the client key is there."""
    cfg = _installed(tmp_path, keep_replication=False)
    assert cfg.hosts[0].api_key and not cfg.replication.admin_key
    ripple = _sampler(cfg)

    with caplog.at_level(logging.WARNING):
        await ripple._activity_state(_Host(cfg.hosts[0]))
        await ripple._activity_state(_Host(cfg.hosts[0]))       # one warning, not one per tick

    said = [r.getMessage() for r in caplog.records if SAMPLING in r.getMessage()]
    assert len(said) == 1, said
    assert "replication.admin_key is unset" in said[0]
    assert "defaults.api_key" in said[0]
    assert "state curves stay empty" in said[0]


async def test_without_either_key_the_warning_says_both_are_unset(tmp_path, caplog):
    """An install without any key is told so, in the same terms."""
    cfg = _installed(tmp_path, omlx_key="", keep_replication=False)

    with caplog.at_level(logging.WARNING):
        await _sampler(cfg)._activity_state(_Host(cfg.hosts[0]))

    said = [r.getMessage() for r in caplog.records if SAMPLING in r.getMessage()]
    assert len(said) == 1, said
    assert "defaults.api_key is unset too" in said[0]


# ---------------------------------------------------------------------------
# The node's own key on the way in (issue #161)
# ---------------------------------------------------------------------------
NODE_KEY = "sk-node-own-key"
NODE_MODELS = ["DeepSeek-V4.1-Flash-1017-oQ4e-mtp", "Qwen3.5-9B-oQ4e-mtp"]


class _NodeHandler(BaseHTTPRequestHandler):
    """An oMLX node that answers identity and `/health` for free.

    `/v1/models` and `/v1/models/status` only with `Bearer sk-node-own-key` —
    the shape of the real nodes (FA-23): `/health` is open, the model list is
    not, which is why a node added without its key arrives with `models=0`.
    """

    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:      # noqa: A002
        return

    def do_GET(self) -> None:                                    # noqa: N802
        cfg: dict[str, Any] = self.server.cfg                     # type: ignore[attr-defined]
        path = urlparse(self.path).path
        keyed = self.headers.get("authorization") == f"Bearer {NODE_KEY}"
        status, body = 200, {}
        if path == "/health":
            body = {"status": "healthy", "engine_pool": {
                "final_ceiling": 525_360_213_856, "current_model_memory": 0,
                "model_count": len(cfg["models"]), "loaded_count": 0}}
        elif path == "/api/cluster/node_id":
            body = {"node_id": cfg["node_id"], "version": "0.8.0"}
        elif path == "/v1/models" and keyed:
            body = {"object": "list",
                    "data": [{"id": m, "object": "model"} for m in cfg["models"]]}
        elif path == "/v1/models/status" and keyed:
            body = {"models": [{"id": m, "loaded": False} for m in cfg["models"]]}
        elif path in ("/v1/models", "/v1/models/status"):
            status, body = 401, {"detail": "Unauthorized"}
        else:
            status, body = 404, {"detail": "Not Found"}
        payload = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class _KeyedNode:
    """The stub node above on 127.0.0.1:<ephemeral>."""

    def __init__(self, models: List[str], node_id: str = "node-161") -> None:
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _NodeHandler)
        self.server.daemon_threads = True
        self.server.cfg = {"models": list(models), "node_id": node_id}  # type: ignore[attr-defined]
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self.server.serve_forever,
                                        name="ripple-stub-node-161", daemon=True)

    def __enter__(self) -> "_KeyedNode":
        self._thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=5.0)


def _add_cfg(tmp_path: Path) -> Any:
    """A fleet of one unreachable host and an overlay file this test owns.

    The node under test is *not* in it: it is the one `POST /admin/nodes` adds,
    which is the whole point — nothing about it may come from `defaults`.
    """
    cfg = keyed_config([host_config("A", "http://127.0.0.1:9")],
                       str(tmp_path / "keys.yaml"))
    cfg.fleet = FleetConfig(file=str(tmp_path / "runtime.yaml"), persist=True,
                            drain_seconds=5.0, drain_poll_seconds=0.01)
    return cfg


# ---------------------------------------------------------------------------
# A refused admin key says that it is a refused key (issue #156)
# ---------------------------------------------------------------------------
REFUSED = {"cidr": "127.0.0.1/32", "port": 9, "timeout": 0.5}


async def test_a_refused_admin_key_carries_the_admin_step_and_a_stable_code(
        ripple_factory: Callable[..., Any], tmp_path: Path, caplog) -> None:
    """#156: the 401 names the condition, so the page can name it too.

    Measured on a live instance after `ripple init --force`: four identical
    `admin_denied` lines and a page that said only "admin key required" — true,
    and useless, because the tab was holding the *previous* key. The marker is
    the fix: `step: "admin"` is what `nodeError()` maps to its own sentence,
    `code` is the stable half, and the message stays as it was.
    """
    harness = await ripple_factory(
        _cfg(tmp_path, [host_config("A", "http://127.0.0.1:9")]))

    with caplog.at_level(logging.WARNING):
        resp = await harness.client.post("/admin/discover",
                                         headers=bearer("the-previous-key"),
                                         json=REFUSED)

    assert resp.status_code == 401, resp.text
    err = resp.json()["error"]
    assert err["message"] == "admin key required"
    assert err["step"] == "admin", err
    assert err["code"] == "admin_key_refused", err
    # the key itself never reaches the log, and the refusal is still logged
    assert "admin_denied" in caplog.text
    assert "the-previous-key" not in caplog.text


async def test_the_model_lock_keeps_403_and_carries_the_same_marker(
        ripple_factory: Callable[..., Any], tmp_path: Path) -> None:
    """The 403 is the same condition, not a second one: same step, same code."""
    harness = await ripple_factory(
        _cfg(tmp_path, [host_config("A", "http://127.0.0.1:9")]))

    resp = await harness.client.post("/admin/models/Qwen3.5-9B-oQ4e-mtp/lock",
                                     headers=bearer("the-previous-key"))

    assert resp.status_code == 403, resp.text
    err = resp.json()["error"]
    assert err["message"] == "admin key required"
    assert err["step"] == "admin", err
    assert err["code"] == "admin_key_refused", err


async def test_the_rate_limited_answer_keeps_its_own_code(
        ripple_factory: Callable[..., Any], tmp_path: Path) -> None:
    """A blocked address is not a refused key: `429` names the wait instead."""
    harness = await ripple_factory(
        _cfg(tmp_path, [host_config("A", "http://127.0.0.1:9")]))

    for _ in range(harness.ripple.admin_limits.limit):
        first = await harness.client.post("/admin/discover",
                                          headers=bearer("wrong"), json=REFUSED)
        assert first.status_code == 401, first.text
    blocked = await harness.client.post("/admin/discover",
                                        headers=bearer("wrong"), json=REFUSED)

    assert blocked.status_code == 429, blocked.text
    assert blocked.json()["error"]["code"] == "admin_rate_limited"
    assert "retry in" in blocked.json()["error"]["message"]


async def test_a_node_added_with_its_own_key_reads_its_model_list(
        ripple_factory: Callable[..., Any], tmp_path: Path) -> None:
    """#161: the key the flow asks for is the key the node is read with.

    Measured before this: `node_added name=192.0.2.9 … models=0` on a machine
    carrying 23 models, because a node inherits nothing from `defaults` and the
    flow never asked for the key. With it in the body the model list is read and
    the response says how many models the node carries.
    """
    with _KeyedNode(NODE_MODELS) as node:
        harness = await ripple_factory(_add_cfg(tmp_path))

        resp = await harness.client.post("/admin/nodes", headers=ADMIN,
                                         json={"address": node.url,
                                               "api_key": NODE_KEY})

        assert resp.status_code == 201, resp.text
        answer = resp.json()
        assert answer["models"] == len(NODE_MODELS), answer
        assert answer["models_error"] is None, answer
        host_cfg = harness.ripple.cfg.host(answer["node"]["name"])
        assert host_cfg is not None and host_cfg.api_key == NODE_KEY

        # The overlay keeps it, so a restart rebuilds the same host (#161):
        # `host_block()` writes the key, `load_overlay`/`host_from_block` read it.
        block = load_overlay(tmp_path / "runtime.yaml").hosts[answer["node"]["name"]]
        assert block["api_key"] == NODE_KEY, block
        rebuilt = host_from_block(block, {}, 0)
        assert rebuilt.api_key == NODE_KEY
        assert rebuilt.addresses == [node.url]


async def test_a_node_added_without_a_key_is_read_only_and_says_why(
        ripple_factory: Callable[..., Any], tmp_path: Path, caplog) -> None:
    """Empty is a valid answer — but `models=0` then means *unreadable*.

    The response and the `node_added` line both name the 401 instead of leaving
    "0 models" to read as "the machine carries nothing" (issue #161).
    """
    with _KeyedNode(NODE_MODELS) as node:
        harness = await ripple_factory(_add_cfg(tmp_path))

        with caplog.at_level(logging.WARNING):
            resp = await harness.client.post("/admin/nodes", headers=ADMIN,
                                             json={"address": node.url})

        assert resp.status_code == 201, resp.text
        answer = resp.json()
        assert answer["models"] == 0
        assert "401" in (answer["models_error"] or ""), answer
        said = [r.getMessage() for r in caplog.records
                if "node_added" in r.getMessage()]
        assert len(said) == 1, said
        assert "model list unreadable" in said[0], said[0]
        assert "401" in said[0], said[0]
        assert "keyed=no" in said[0], said[0]
        # read-only, not silently empty: the host is in the fleet, without a key
        host_cfg = harness.ripple.cfg.host(answer["node"]["name"])
        assert host_cfg is not None and not host_cfg.api_key


async def test_the_preview_reads_the_model_list_with_the_key_it_is_given(
        ripple_factory: Callable[..., Any], tmp_path: Path) -> None:
    """"23 models" before adding, not "0 models" after (#161).

    The preview is the same read as the add, so it must send the same key — and
    when it is given none it says so (`keyed: false`) instead of pretending the
    node is empty.
    """
    with _KeyedNode(NODE_MODELS) as node:
        harness = await ripple_factory(_add_cfg(tmp_path))

        keyed = await harness.client.post(
            "/admin/nodes?dry_run=true", headers=ADMIN,
            json={"address": node.url, "api_key": NODE_KEY})
        assert keyed.status_code == 200, keyed.text
        assert keyed.json()["model_count"] == len(NODE_MODELS), keyed.json()
        assert keyed.json()["keyed"] is True
        assert keyed.json()["step"] is None

        blind = await harness.client.post(
            "/admin/nodes?dry_run=true", headers=ADMIN, json={"address": node.url})
        assert blind.status_code == 200, blind.text
        assert blind.json()["model_count"] == 0
        assert blind.json()["keyed"] is False
        assert "401" in (blind.json()["models_error"] or ""), blind.json()
        # and nothing was written by either call
        assert harness.ripple.cfg.host("127.0.0.1") is None
        assert not (tmp_path / "runtime.yaml").exists()


# ---------------------------------------------------------------------------
# The dispatch line for a request that can run for hours (issue #211)
#
# Measured on 05.12.2026: five non-streaming requests with `max_tokens` set to
# the whole context window ran for ~68 minutes each. The request log is written
# at completion, so for an hour the log said nothing at all — the fleet looked
# idle while oMLX was decoding at 73 tok/s. A request whose `max_tokens` can
# keep a node busy for hours now says so when it is dispatched.
# ---------------------------------------------------------------------------
def _request_starts(caplog: Any) -> List[str]:
    return [r.getMessage() for r in caplog.records
            if r.name == "ripple.request" and r.getMessage().startswith("request_start")]


async def test_a_long_request_says_so_while_it_runs(stub_factory, ripple_factory,
                                                    caplog) -> None:
    """`max_tokens >= 8192`: one line at dispatch, with `agent=`."""
    caplog.set_level(logging.INFO, logger="ripple.request")
    a = stub_factory(models=[stub_model_loaded("m1")])
    harness = await ripple_factory(make_config(
        [host_config("A", a.url, node_id=a.state.node_id, weight=1)]))

    await harness.ok(chat_body("m1", prompt_for(0), turns=1, max_tokens=8192),
                     headers={"user-agent": 'weird "agent"\t2'})

    lines = _request_starts(caplog)
    assert len(lines) == 1, lines
    line = lines[0]
    assert "model=m1" in line
    assert "host=A" in line
    assert "prompt_tokens=" in line
    assert "max_tokens=8192" in line
    assert "key=-" in line                      # no key on a loopback request
    assert "client=" in line
    # The header is not ours: quotes gone, whitespace and the tab to `_`.
    assert "agent=weird_agent_2" in line, line


async def test_a_short_request_writes_no_dispatch_line(stub_factory, ripple_factory,
                                                       caplog) -> None:
    """Below the threshold the completion line is the whole story."""
    caplog.set_level(logging.INFO, logger="ripple.request")
    a = stub_factory(models=[stub_model_loaded("m1")])
    harness = await ripple_factory(make_config(
        [host_config("A", a.url, node_id=a.state.node_id, weight=1)]))

    await harness.ok(chat_body("m1", prompt_for(0), turns=1, max_tokens=1024))
    await harness.ok(chat_body("m1", prompt_for(1), turns=1))       # no max_tokens
    await harness.ok(chat_body("m1", prompt_for(2), turns=1, max_tokens="many"))

    assert _request_starts(caplog) == []


def test_the_agent_field_is_fitted_for_one_line() -> None:
    """A header cannot break the line, and a missing one is `-`."""
    from ripple.proxy import _agent

    class _Request:
        def __init__(self, value: str | None) -> None:
            self.headers = {} if value is None else {"user-agent": value}

    assert _agent(None) == "-"
    assert _agent(_Request(None)) == "-"
    assert _agent(_Request("")) == "-"
    assert _agent(_Request("curl/8.7.1")) == "curl/8.7.1"

    agent = _agent(_Request('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) '
                            'AppleWebKit/605.1.15\ninjected=yes'))
    assert len(agent) <= 40
    assert " " not in agent and "\n" not in agent
    assert agent.startswith("Mozilla/5.0_(Macintosh;")
    assert "injected" not in agent


# ---------------------------------------------------------------------------
# A client that goes away cancels its generation (issue #212)
#
# Measured 05.12.2026: twelve requests ran for 1–1.5 hours with prompts of 51–98
# tokens. RIPPLE's own socket for the last one was CLOSED while oMLX still
# reported `generating` at 207 060 tokens after 76 minutes — the client was
# gone, the node kept decoding. A control experiment against oMLX directly
# showed the fix: a generation whose client disconnects disappears from
# `activity` within 3 s. So RIPPLE only has to cancel its own request, and the
# stub below records exactly that — whether the upstream connection was closed.
# ---------------------------------------------------------------------------
class _WatchingNode:
    """An oMLX-shaped node whose completion never finishes on its own.

    The completion handler waits for `http.disconnect` and sets `closed`, which
    is what a real node observes when RIPPLE cancels its request (oMLX aborts
    the generation then). Everything the fleet reads to place a request is
    answered statically.
    """

    def __init__(self, *, context_len: int = 32768) -> None:
        self.context_len = context_len
        self.bodies: List[dict[str, Any]] = []
        self.closed = threading.Event()          # non-streaming
        self.streaming_closed = threading.Event()
        self.url = ""
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self.app = self._build()

    def _build(self) -> FastAPI:
        app = FastAPI()

        @app.get("/health")
        async def health() -> dict[str, Any]:
            return {"status": "healthy", "engine_pool": {
                "final_ceiling": 1 << 40, "current_model_memory": 0,
                "model_count": 1, "loaded_count": 1}}

        @app.get("/v1/models")
        async def models() -> dict[str, Any]:
            return {"object": "list", "data": [
                {"id": "m1", "object": "model",
                 "max_model_len": self.context_len, "model_type": "llm"}]}

        @app.get("/v1/models/status")
        async def models_status() -> dict[str, Any]:
            return {"models": [{
                "id": "m1", "loaded": True, "pinned": False,
                "estimated_size": 0, "actual_size": 0,
                "max_context_window": self.context_len, "engine_type": "llm",
                "last_access": 0.0, "is_loading": False,
                "loading_started_at": None}]}

        @app.get("/api/cluster/node_id")
        async def node_id() -> dict[str, Any]:
            return {"node_id": "node-212", "version": "0.8.0"}

        @app.post("/v1/chat/completions")
        async def chat(request: Request) -> Any:
            body = await request.json()
            self.bodies.append(body)
            if body.get("stream"):
                return StreamingResponse(self._trickle(request),
                                         media_type="text/event-stream")
            while not await request.is_disconnected():
                await asyncio.sleep(0.01)
            self.closed.set()
            return JSONResponse({"id": "never-sent"})

        return app

    async def _trickle(self, request: Request):
        """One token every 20 ms, until the response is closed or cancelled.

        The `finally` is the signal: Starlette cancels a streaming response when
        its client disconnects, so the generator ends without reaching any line
        after the loop — exactly what a node sees when RIPPLE closes the stream.
        """
        i = 0
        try:
            while not await request.is_disconnected():
                chunk = {"id": "c", "object": "chat.completion.chunk",
                         "model": "m1",
                         "choices": [{"index": 0, "delta": {"content": f"t{i} "}}]}
                yield f"data: {json.dumps(chunk)}\n\n".encode()
                i += 1
                await asyncio.sleep(0.02)
        finally:
            self.streaming_closed.set()

    def __enter__(self) -> "_WatchingNode":
        server = uvicorn.Server(uvicorn.Config(
            self.app, host="127.0.0.1", port=0, log_config=None,
            access_log=False, lifespan="off", timeout_graceful_shutdown=1))
        thread = threading.Thread(target=server.run, name="stub-node-212", daemon=True)
        thread.start()
        deadline = time.monotonic() + 10
        while not server.started:
            if not thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("watching node failed to start")
            time.sleep(0.005)
        self._server, self._thread = server, thread
        port = server.servers[0].sockets[0].getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        return self

    def __exit__(self, *exc: Any) -> None:
        server, thread = self._server, self._thread
        self._server = self._thread = None
        if server is None:
            return
        server.should_exit = True
        if thread is not None:
            thread.join(timeout=10)


class _Client:
    """A request driven straight into the ASGI app, disconnect included.

    `httpx.ASGITransport` cannot simulate a mid-flight disconnect: its `receive`
    waits for the response to complete before it ever answers `http.disconnect`.
    So the test owns the receive channel: the body once, then a disconnect as
    soon as `leave()` is called — the exact sequence a killed curl produces.
    """

    def __init__(self, app: Any, path: str, body: dict[str, Any]) -> None:
        self.app = app
        self.path = path
        self.payload = json.dumps(body).encode()
        self.gone = asyncio.Event()
        self.messages: List[dict[str, Any]] = []
        self.status: int | None = None
        self.task: asyncio.Task[Any] | None = None
        self._body_sent = False

    async def _receive(self) -> dict[str, Any]:
        if not self._body_sent:
            self._body_sent = True
            return {"type": "http.request", "body": self.payload, "more_body": False}
        await self.gone.wait()
        return {"type": "http.disconnect"}

    async def _send(self, message: dict[str, Any]) -> None:
        self.messages.append(message)
        if message["type"] == "http.response.start":
            self.status = int(message["status"])

    def leave(self) -> None:
        """The client is gone: every receive from here on says `disconnect`."""
        self.gone.set()

    def start(self) -> "_Client":
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/" + self.path,
            "raw_path": ("/" + self.path).encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [(b"host", b"ripple"),
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(self.payload)).encode())],
            "client": ("127.0.0.1", 45678),
            "server": ("127.0.0.1", 8011),
        }
        self.task = asyncio.create_task(self.app(scope, self._receive, self._send),
                                        name="test-client-212")
        return self

    async def finish(self, timeout: float = 10.0) -> None:
        assert self.task is not None
        await asyncio.wait_for(self.task, timeout)


def _release_calls(host: Any) -> dict[str, int]:
    """Count the two calls that hand a slot back — one each, never two."""
    calls = {"release": 0, "end_phase": 0}
    release, end_phase = host.release, host.end_phase

    def counting_release(*args: Any, **kwargs: Any) -> Any:
        calls["release"] += 1
        return release(*args, **kwargs)

    def counting_end_phase(*args: Any, **kwargs: Any) -> Any:
        calls["end_phase"] += 1
        return end_phase(*args, **kwargs)

    host.release = counting_release
    host.end_phase = counting_end_phase
    return calls


def _request_lines(caplog: Any) -> List[str]:
    return [r.getMessage() for r in caplog.records if r.name == "ripple.request"]


def _watchers() -> List[asyncio.Task[Any]]:
    return [t for t in asyncio.all_tasks()
            if t.get_name() == "ripple-client-watch" and not t.done()]


async def test_a_client_that_disconnects_cancels_the_upstream_request(
        ripple_factory: Callable[..., Any], caplog: Any) -> None:
    """#212: the socket closes, the slot comes back, and the log says why.

    The node here never answers on its own, so the request can only end by
    RIPPLE cancelling it — which is exactly what a disconnected client must
    cause. `closed` is the proof that the upstream connection did not stay open.
    """
    caplog.set_level(logging.INFO, logger="ripple.request")
    with _WatchingNode() as node:
        harness = await ripple_factory(make_config(
            [host_config("A", node.url, node_id="node-212")]))
        host = harness.host("A")
        calls = _release_calls(host)
        client = _Client(harness.ripple.app, "v1/chat/completions",
                         chat_body("m1", prompt_for(0), turns=1)).start()

        await wait_until(lambda: bool(node.bodies), timeout=5.0)
        assert host.inflight == 1, "the request should hold the slot while it runs"

        client.leave()
        await client.finish()

        await wait_until(lambda: node.closed.is_set(), timeout=5.0)
        assert host.inflight == 0
        assert host.phases == {}
        assert calls == {"release": 1, "end_phase": 1}, calls
        assert client.status == 499

        lines = _request_lines(caplog)
        assert len(lines) == 1, lines
        assert "client_gone" in lines[0], lines[0]
        assert "status=499" in lines[0], lines[0]
        assert "duration_ms=" in lines[0], lines[0]
        assert _watchers() == []


async def test_a_normal_request_is_never_reported_as_client_gone(
        stub_factory: Callable[..., Any], ripple_factory: Callable[..., Any],
        caplog: Any) -> None:
    """The watcher must not turn a finished request into a disconnect (#212)."""
    caplog.set_level(logging.INFO, logger="ripple.request")
    a = stub_factory(models=[stub_model_loaded("m1")])
    harness = await ripple_factory(make_config(
        [host_config("A", a.url, node_id=a.state.node_id)]))
    host = harness.host("A")
    calls = _release_calls(host)

    await harness.ok(chat_body("m1", prompt_for(0), turns=1))

    lines = _request_lines(caplog)
    assert len(lines) == 1, lines
    assert "client_gone" not in lines[0], lines[0]
    assert "status=200" in lines[0], lines[0]
    assert calls == {"release": 1, "end_phase": 1}, calls
    assert host.inflight == 0
    # Give a cancelled watcher a turn to be observed as gone.
    await asyncio.sleep(0.3)
    assert _watchers() == []


async def test_a_streaming_client_that_disconnects_closes_the_upstream(
        ripple_factory: Callable[..., Any], caplog: Any) -> None:
    """#212, streaming: the open response is closed, not read to the end.

    A stream is already open when the client leaves, so the send race of the
    non-streaming path cannot help: the read has to be interrupted and the
    upstream response closed.
    """
    caplog.set_level(logging.INFO, logger="ripple.request")
    with _WatchingNode() as node:
        harness = await ripple_factory(make_config(
            [host_config("A", node.url, node_id="node-212")]))
        host = harness.host("A")
        calls = _release_calls(host)
        client = _Client(harness.ripple.app, "v1/chat/completions",
                         chat_body("m1", prompt_for(0), turns=1,
                                   stream=True)).start()

        await wait_until(lambda: bool(node.bodies), timeout=5.0)
        await asyncio.sleep(0.1)          # let a few tokens flow
        assert host.inflight == 1

        client.leave()
        await client.finish()

        await wait_until(lambda: node.streaming_closed.is_set(), timeout=5.0)
        assert host.inflight == 0
        assert calls == {"release": 1, "end_phase": 1}, calls
        lines = _request_lines(caplog)
        assert any("client_gone" in line for line in lines), lines
        assert _watchers() == []


async def test_a_finished_stream_is_not_reported_as_client_gone(
        stub_factory: Callable[..., Any], ripple_factory: Callable[..., Any],
        caplog: Any) -> None:
    """The streaming watcher must stay quiet when the body reaches its end."""
    caplog.set_level(logging.INFO, logger="ripple.request")
    a = stub_factory(models=[stub_model_loaded("m1")])
    harness = await ripple_factory(make_config(
        [host_config("A", a.url, node_id=a.state.node_id)]))
    host = harness.host("A")
    calls = _release_calls(host)

    resp = await harness.chat(chat_body("m1", prompt_for(0), turns=1, stream=True))
    assert resp.status_code == 200
    assert "data: [DONE]" in resp.text

    lines = _request_lines(caplog)
    assert lines and not any("client_gone" in line for line in lines), lines
    assert calls == {"release": 1, "end_phase": 1}, calls
    assert host.inflight == 0
    await asyncio.sleep(0.3)
    assert _watchers() == []


# ---------------------------------------------------------------------------
# `max_tokens`: a default when the client names none, a refusal above the window
# (issue #212)
# ---------------------------------------------------------------------------
async def test_a_body_without_max_tokens_gets_the_configured_default(
        stub_factory: Callable[..., Any], ripple_factory: Callable[..., Any]) -> None:
    """#212: with a ceiling configured, the proxy decides it — not the node."""
    a = stub_factory(models=[stub_model_loaded("m1")])
    harness = await ripple_factory(make_config(
        [host_config("A", a.url, node_id=a.state.node_id)],
        placement=PlacementConfig(max_tokens_default=16384)))

    await harness.ok(chat_body("m1", prompt_for(0), turns=1))

    assert a.state.chat_bodies[-1]["max_tokens"] == 16384


async def test_the_shipped_default_leaves_a_silent_body_alone(
        stub_factory: Callable[..., Any], ripple_factory: Callable[..., Any]) -> None:
    """The shipped default is 0, on purpose: half of all clients never name a
    `max_tokens`, and a substituted ceiling cuts the answers of the majority.
    The runaway it would bound is ended by the disconnect watcher instead."""
    a = stub_factory(models=[stub_model_loaded("m1")])
    harness = await ripple_factory(make_config(
        [host_config("A", a.url, node_id=a.state.node_id)]))

    await harness.ok(chat_body("m1", prompt_for(0), turns=1))

    assert "max_tokens" not in a.state.chat_bodies[-1]


async def test_a_configured_default_is_what_reaches_the_node(
        stub_factory: Callable[..., Any], ripple_factory: Callable[..., Any]) -> None:
    a = stub_factory(models=[stub_model_loaded("m1")])
    harness = await ripple_factory(make_config(
        [host_config("A", a.url, node_id=a.state.node_id)],
        placement=PlacementConfig(max_tokens_default=4096)))

    await harness.ok(chat_body("m1", prompt_for(0), turns=1))

    assert a.state.chat_bodies[-1]["max_tokens"] == 4096


async def test_a_clients_own_max_tokens_is_untouched(
        stub_factory: Callable[..., Any], ripple_factory: Callable[..., Any]) -> None:
    a = stub_factory(models=[stub_model_loaded("m1")])
    harness = await ripple_factory(make_config(
        [host_config("A", a.url, node_id=a.state.node_id)]))

    await harness.ok(chat_body("m1", prompt_for(0), turns=1, max_tokens=4000))

    assert a.state.chat_bodies[-1]["max_tokens"] == 4000


async def test_a_default_of_zero_sends_no_max_tokens_at_all(
        stub_factory: Callable[..., Any], ripple_factory: Callable[..., Any]) -> None:
    """0 is the off switch: the body goes on as it arrived."""
    a = stub_factory(models=[stub_model_loaded("m1")])
    harness = await ripple_factory(make_config(
        [host_config("A", a.url, node_id=a.state.node_id)],
        placement=PlacementConfig(max_tokens_default=0)))

    await harness.ok(chat_body("m1", prompt_for(0), turns=1))

    assert "max_tokens" not in a.state.chat_bodies[-1]


async def test_a_utility_call_is_not_given_a_completion_budget(
        stub_factory: Callable[..., Any], ripple_factory: Callable[..., Any]) -> None:
    """An embedding has no `max_tokens`; the default must not invent one."""
    a = stub_factory(models=[StubModel(id="e1", loaded=True, model_type="embedding")])
    harness = await ripple_factory(make_config(
        [host_config("A", a.url, node_id=a.state.node_id)]))

    resp = await harness.client.post("/v1/embeddings",
                                     json={"model": "e1", "input": ["hello"]})
    assert resp.status_code == 200, resp.text

    assert "max_tokens" not in a.state.embeddings_bodies[-1]


async def test_a_max_tokens_above_the_context_window_is_refused(
        stub_factory: Callable[..., Any], ripple_factory: Callable[..., Any]) -> None:
    """#212: refused with both numbers, before a node is asked to try."""
    a = stub_factory(models=[stub_model_loaded("m1", context_len=32768)])
    harness = await ripple_factory(make_config(
        [host_config("A", a.url, node_id=a.state.node_id)]))

    resp = await harness.chat(chat_body("m1", prompt_for(0), turns=1,
                                        max_tokens=32769))

    assert resp.status_code == 400, resp.text
    message = resp.json()["error"]["message"]
    assert "32769" in message and "32768" in message, message
    assert a.state.chat_calls == 0


async def test_a_max_tokens_at_the_context_window_is_left_to_the_node(
        stub_factory: Callable[..., Any], ripple_factory: Callable[..., Any]) -> None:
    """Only *above* the window is impossible; the boundary is not RIPPLE's to move."""
    a = stub_factory(models=[stub_model_loaded("m1", context_len=32768)])
    harness = await ripple_factory(make_config(
        [host_config("A", a.url, node_id=a.state.node_id)]))

    resp = await harness.chat(chat_body("m1", prompt_for(0), turns=1,
                                        max_tokens=32768))

    assert resp.status_code == 200, resp.text
    assert a.state.chat_bodies[-1]["max_tokens"] == 32768


# ---------------------------------------------------------------------------
# The cold-load supervision prices the resident plan (issue #319)
# ---------------------------------------------------------------------------
def test_supervise_load_takes_size_gb_from_the_resident_plan() -> None:
    """The ETA of a cold load is priced on the resident bytes, not the file.

    443.0 GB checkpoint with a 230.1 GB forced offload plan: the load reads
    only the resident weights, so the loading state must carry 230.1 GB.
    """
    host = HostRuntime(
        cfg=HostConfig(name="A", addresses=["http://a.test:8000"]), client=None)
    host.models["big"] = ModelInfo(id="big", available=True, loaded=False,
                                   estimated_size=443_000_000_000)
    host.offload_info["big"] = OffloadInfo(
        present=True, table_family="deepseek_v41_engram", table_forced=True,
        table_resident_bytes=443_000_000_000,
        table_mmap_bytes=230_100_000_000)
    ripple = object.__new__(Ripple)
    ripple.stats = SimpleNamespace(loads_supervised=0)

    ripple._supervise_load(host, "big")

    assert host.loading is not None
    assert host.loading["size_gb"] == 230.1
    assert ripple.stats.loads_supervised == 1
