"""A SIGTERM ends the process — the uvicorn bound is the same 15 s (#206).

uvicorn's `timeout_graceful_shutdown` defaults to `None`, which means *no
bound*: on SIGTERM it stops accepting and then waits for the open connections.
A streaming completion never closes on its own, so the process outlived every
stop timeout the operator set — on Linux under systemd a `systemctl restart`
hung for ~15 minutes on live SSE streams and jammed the unit's job queue.

macOS never showed it because `ripple shutdown` sends SIGTERM and then SIGKILL
after 15 s (`service.terminate`). The bound therefore has to live in the server
itself, and it has to be the *same* number as the SIGKILL backstop: two numbers
would drift, and the day they do, the promise in `docs/install.md` is wrong.

Nothing here starts a server, binds a port or sleeps: `uvicorn.run` and the app
are replaced, so the test reads the call that would have been made.
"""

from __future__ import annotations

import inspect
import numbers

import pytest
import uvicorn

import ripple.proxy as proxy
from ripple import __main__ as cli
from ripple import service

from tests.support import host_config, make_config


def _config():
    """A config that reaches nothing: one node on a port nobody listens on."""
    return make_config([host_config("node-a", "http://127.0.0.1:9")])


@pytest.fixture()
def served(monkeypatch):
    """Call `run_foreground` with uvicorn and the app replaced; the kwargs seen."""
    seen: dict = {}
    app = object()

    class _FakeRipple:
        def __init__(self, cfg):
            self.cfg = cfg
            self.app = app

    def fake_run(target, **kwargs):
        seen["app"] = target
        seen.update(kwargs)

    monkeypatch.setattr(proxy, "Ripple", _FakeRipple)
    monkeypatch.setattr(uvicorn, "run", fake_run)
    assert cli.run_foreground(_config()) == 0
    seen["expected_app"] = app
    return seen


def test_the_serve_path_passes_a_graceful_shutdown_bound(served):
    assert served["app"] is served["expected_app"]       # the real app, not a stub arg
    assert "timeout_graceful_shutdown" in served, (
        "uvicorn.run was called without timeout_graceful_shutdown — the default "
        "is no bound, and an open SSE stream then holds the process past any "
        "stop timeout (#206)")


def test_the_bound_is_a_positive_number_of_seconds(served):
    value = served["timeout_graceful_shutdown"]
    assert isinstance(value, numbers.Real) and not isinstance(value, bool)
    assert float(value) > 0


def test_the_bound_is_the_constant_terminate_uses(served):
    value = served["timeout_graceful_shutdown"]
    # One number, defined once: the constant, the SIGKILL backstop on the
    # launchd path, and the server's own bound are the same value.
    assert value == service.STOP_GRACE_SECONDS
    assert (inspect.signature(service.terminate)
            .parameters["seconds"].default) == service.STOP_GRACE_SECONDS
    assert (inspect.signature(service.wait_port_free)
            .parameters["seconds"].default) == service.STOP_GRACE_SECONDS


def test_the_installed_uvicorn_accepts_the_keyword():
    # The floor in pyproject.toml is `uvicorn>=0.27` and the keyword exists
    # since 0.22, so this is a guard, not a dependency change.
    assert "timeout_graceful_shutdown" in inspect.signature(uvicorn.run).parameters
