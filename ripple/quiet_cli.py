"""`ripple quiet` — the measurement window from a terminal (issue #283).

`POST /admin/quiet` works (#281), but the only way to reach it was `curl` with the
admin key pasted into the shell. That put the secret into the shell history and
the process list, asked the operator to type a JSON body by hand (quotes, a key
name that must match `keys.yaml` exactly), and answered a typo with a bare 400.
This module is the same feature with the key kept where it belongs.

The rules it keeps:

* **The admin key is never a flag.** It comes from the configuration
  (`auth.admin_key`, which `load_config` resolves from `auth.admin_key_file` or
  `${VAR}` — `config.py`, the `_secret_from` block) and travels in one request
  header. It is not printed, not even with an error, and not in `argv`.
* **One source, three readers.** `status` reads `/healthz → quiet` when the
  proxy answers, and the store file (`ripple/quiet.py`, the same loader
  `ripple doctor` uses) when it does not — and it says which of the two it read.
  Nothing is re-derived from the clock here.
* **Refuse before the request.** An unknown `--key` name, an `open` without
  `--key`/`--all`, and a missing admin key all end here with a sentence and the
  exit code for a usage error; none of them costs a round trip that would only
  answer 400.
* **Exit codes a script can read**: 0 closed, 3 open, 2 usage error (and every
  other failure — an unreachable proxy, a refused request). A script asks "is a
  window open?" without parsing prose.

`--minutes` defaults to 30 (the issue left that open; a window that has to be
given a length every time is a window somebody opens for 240 by accident). It
stays bounded by `placement.quiet_max_minutes` — the store enforces that, and
this module does not duplicate the number.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from typing import Any

import httpx

from . import quiet as store
from .config import Config, ConfigError, default_config_path, load_config
from .keys import KeyStore, KeyStoreError

#: Where the proxy listens unless told otherwise. A literal, not
#: `cfg.listen_port`: `status` has to work on a machine whose configuration is
#: unreadable, and `--base-url` is the one way to point the command somewhere
#: else (a throwaway instance on `:8011`).
DEFAULT_BASE_URL = "http://127.0.0.1:8010"

#: The issue left this open; 30 minutes is a measurement, not an afternoon.
DEFAULT_MINUTES = 30.0

#: A request to the proxy may take a moment (`open` writes a file), but the
#: status read must not hang a shell: two seconds, then the file.
TIMEOUT = 10.0
STATUS_TIMEOUT = 2.0

EXIT_CLOSED = 0
EXIT_USAGE = 2
EXIT_OPEN = 3

_HELP_EPILOG = """\
exit codes:
  0   no measurement window is open
  3   a measurement window is open
  2   usage error — also any failure: unknown --key name, no admin key in the
      configuration, an unreachable proxy, or a request the proxy refused

the admin key comes from the configuration (auth.admin_key, else
auth.admin_key_file); there is no flag for it and it is never printed.

examples:
  ripple quiet
  ripple quiet open --minutes 30 --key bench --reason "embedding benchmark"
  ripple quiet open --minutes 30 --all
  ripple quiet close
"""


# -- small helpers ----------------------------------------------------------
def _headers(admin_key: str) -> dict[str, str]:
    """Accept JSON, and the key only when there is one (never an empty bearer)."""
    headers = {"accept": "application/json"}
    if admin_key:
        headers["authorization"] = f"Bearer {admin_key}"
    return headers


def _base(args: argparse.Namespace) -> str:
    return (args.base_url or DEFAULT_BASE_URL).rstrip("/")


def _local(stamp: Any) -> str:
    """An ISO stamp from the store or `/healthz`, in local time.

    Both readers carry the offset (`quiet.py` writes `astimezone()` stamps), so
    `astimezone()` here is a conversion, not a guess — and a reader that shows
    the operator a UTC hour would be wrong by the offset of his own machine.
    """
    if not stamp:
        return "—"
    try:
        return datetime.fromisoformat(str(stamp)).astimezone().strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return str(stamp)


def _status_lines(view: dict, source: str, *, refused: int | None) -> list[str]:
    """The status as a human reads it — one field per line, no JSON.

    `refused` is `None` when the counter could not be read: it lives in the
    running proxy (`Ripple.quiet_refusals`) and is in no file, so a status read
    from the store says so instead of printing a zero that would be a lie.
    """
    open_now = bool(view.get("open"))
    lines = [f"measurement window: {'open' if open_now else 'closed'}"]
    if open_now:
        lines += [
            f"  {'until':<9} {_local(view.get('until'))} local",
            f"  {'since':<9} {_local(view.get('since'))} local",
            f"  {'left':<9} {view.get('minutes_left')} min "
            f"({view.get('seconds_left')} s)",
            f"  {'keys':<9} {', '.join(view.get('keys') or []) or '—'}",
            f"  {'reason':<9} {view.get('reason') or '—'}",
        ]
        lines.append(f"  {'refused':<9} {refused} request(s) in this window"
                     if refused is not None else
                     f"  {'refused':<9} unknown — the counter lives in the proxy")
    lines.append(f"  {'read from':<9} {source}")
    return lines


def _read_healthz(base: str) -> dict | None:
    """`/healthz → quiet`, or `None` when no proxy answers there.

    Only the `quiet` object is read, and only when it is a mapping: an older
    instance without the block is *not* a window, and a status that invented one
    would be worse than the file read that follows.
    """
    try:
        response = httpx.get(base + "/healthz", timeout=STATUS_TIMEOUT)
    except (httpx.HTTPError, OSError):
        return None
    if response.status_code != 200:
        return None
    try:
        payload = response.json()
    except ValueError:
        return None
    view = payload.get("quiet") if isinstance(payload, dict) else None
    return view if isinstance(view, dict) and "open" in view else None


def _config_or_none(path: str) -> Config | None:
    """The configuration, or nothing — `status` answers without one.

    A stopped proxy on a machine whose `config.yaml` is broken is exactly the
    moment somebody asks whether a window is open; the store file has a default
    path for that case (`quiet.DEFAULT_FILE`), the same one the proxy uses.
    """
    try:
        return load_config(path)
    except (ConfigError, OSError):
        return None


def _quiet_path(cfg: Config | None) -> str:
    return cfg.placement.quiet_file if cfg is not None else store.DEFAULT_FILE


def _store_view(cfg: Config | None) -> tuple[dict, str]:
    """The window as the store file describes it — the loader `doctor` uses."""
    path = _quiet_path(cfg)
    loaded = store.load(path, max_minutes=(cfg.placement.quiet_max_minutes
                                           if cfg is not None
                                           else store.DEFAULT_MAX_MINUTES))
    return loaded.view(), str(path)


def _refusal(message: str) -> int:
    print(f"ripple quiet: {message}", file=sys.stderr)
    return EXIT_USAGE


def _request_failed(base: str, response: httpx.Response) -> int:
    """Name the URL, the status and the reason the proxy gave, if it gave one."""
    detail = ""
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict) and error.get("message"):
            detail = f": {error['message']}"
        elif isinstance(error, str):
            detail = f": {error}"
    return _refusal(f"{base} answered {response.status_code}{detail}")


# -- verbs ------------------------------------------------------------------
def _status(args: argparse.Namespace) -> int:
    base = _base(args)
    view = _read_healthz(base)
    if view is not None:
        source, refused = base + "/healthz", int(view.get("refused") or 0)
    else:
        cfg = _config_or_none(args.config)
        view, path = _store_view(cfg)
        refused = None
        source = (f"{path} — no proxy answered at {base}/healthz, so this is the "
                  f"store file, not the running instance")
    for line in _status_lines(view, source, refused=refused):
        print(line)
    return EXIT_OPEN if view.get("open") else EXIT_CLOSED


def _requested_keys(args: argparse.Namespace, cfg: Config) -> tuple[list[str], str]:
    """The key list for `open`, or a sentence saying why there is none.

    A name outside the store is refused here, before the request: the API answers
    it with a 400 that names the typo and nothing else, and the operator then has
    to open `keys.yaml` to find out what he meant. The available names are the
    answer he needs, and this is the only place that has them without a request.
    """
    try:
        keys = KeyStore(cfg.auth.keys_file).list()
    except (KeyStoreError, OSError) as exc:
        return [], f"cannot read the key store ({cfg.auth.keys_file}): {exc}"
    known = [k.name for k in keys]
    names: list[str] = []
    if args.all:
        names = [k.name for k in keys if k.enabled]
    for name in args.key or []:
        if name not in names:
            names.append(name)
    unknown = [n for n in names if n not in known]
    if unknown:
        available = ", ".join(known) if known else "none — the key store is empty"
        return [], (f"unknown client key(s): {', '.join(unknown)} — available: "
                    f"{available}")
    # A named key that is switched off is allowed (the API allows it too) but it
    # is worth a line: the window then serves one key fewer than the operator
    # thinks, and the refusal that follows names `quiet_refused`, not "disabled".
    off = [k.name for k in keys if not k.enabled and k.name in names]
    if off:
        print(f"ripple quiet: note — {', '.join(off)} is disabled in the key "
              f"store; the window lists it, but no request can carry it",
              file=sys.stderr)
    if not names:
        # The sentence is the API's, taken from the store instead of copied: an
        # `open` with an empty list would refuse every client, us included.
        try:
            store.Quiet().open(minutes=args.minutes, keys=[])
        except store.QuietError as exc:
            return [], str(exc)
    return names, ""


def _open(args: argparse.Namespace) -> int:
    try:
        cfg = load_config(args.config)
    except (ConfigError, OSError) as exc:
        return _refusal(f"configuration error: {exc}")
    admin_key = cfg.auth.admin_key
    if not admin_key:
        return _refusal(
            f"no admin key in {cfg.source} — set auth.admin_key_file (or "
            f"auth.admin_key); the key is never a flag")

    names, problem = _requested_keys(args, cfg)
    if problem:
        return _refusal(problem)

    base = _base(args)
    body = {"minutes": args.minutes, "keys": names,
            "reason": args.reason or "", "by": "cli"}
    try:
        response = httpx.post(base + "/admin/quiet", json=body,
                              headers=_headers(admin_key), timeout=TIMEOUT)
    except (httpx.HTTPError, OSError) as exc:
        return _refusal(f"{base} is not reachable ({type(exc).__name__}) — the "
                        f"window is NOT open")
    if response.status_code != 200:
        return _request_failed(base, response)
    view = response.json() if response.content else {}
    if not isinstance(view, dict):
        view = {}
    for line in _status_lines(view, base + "/admin/quiet",
                              refused=int(view.get("refused") or 0)):
        print(line)
    return EXIT_OPEN if view.get("open") else EXIT_CLOSED


def _close(args: argparse.Namespace) -> int:
    try:
        cfg = load_config(args.config)
    except (ConfigError, OSError) as exc:
        return _refusal(f"configuration error: {exc}")
    admin_key = cfg.auth.admin_key
    if not admin_key:
        return _refusal(
            f"no admin key in {cfg.source} — set auth.admin_key_file (or "
            f"auth.admin_key); the key is never a flag")
    base = _base(args)
    try:
        response = httpx.delete(base + "/admin/quiet",
                                headers=_headers(admin_key), timeout=TIMEOUT)
    except (httpx.HTTPError, OSError) as exc:
        return _refusal(f"{base} is not reachable ({type(exc).__name__}) — the "
                        f"window may still be open")
    if response.status_code != 200:
        return _request_failed(base, response)
    view = response.json() if response.content else {}
    if not isinstance(view, dict):
        view = {}
    for line in _status_lines(view, base + "/admin/quiet", refused=None):
        print(line)
    return EXIT_CLOSED if not view.get("open") else EXIT_OPEN


# -- parser -----------------------------------------------------------------
def _parser() -> argparse.ArgumentParser:
    """`ripple quiet [open|close|status]` — `status` is the bare word.

    `--base-url` and `--config` sit on the parent *and* on each verb: `ripple
    quiet --base-url x` and `ripple quiet open --base-url x` must both work. The
    verbs declare theirs with `default=argparse.SUPPRESS` on purpose — argparse
    parses a subparser into a namespace of its own and copies every attribute
    over the parent's, so a plain `default=None` on the verb would wipe the value
    the parent had already read.
    """
    parser = argparse.ArgumentParser(
        prog="ripple quiet",
        description="The measurement window: which client keys the proxy serves, "
                    "for how long. `ripple quiet` alone prints the status.",
        epilog=_HELP_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-c", "--config", default=default_config_path(),
                        help="path to the YAML configuration (default: "
                             "~/.ripple/config.yaml, else ./config.yaml)")
    parser.add_argument("--base-url", default=None, metavar="URL",
                        help=f"base URL of the proxy (default {DEFAULT_BASE_URL})")
    verbs = parser.add_subparsers(dest="verb", metavar="{open,close,status}")

    def add_common(sub: argparse.ArgumentParser) -> None:
        sub.add_argument("-c", "--config", default=argparse.SUPPRESS,
                         help="path to the YAML configuration")
        sub.add_argument("--base-url", default=argparse.SUPPRESS, metavar="URL",
                         help=f"base URL of the proxy (default {DEFAULT_BASE_URL})")

    p_status = verbs.add_parser("status", help="what the window is doing (the "
                                               "default when no verb is given)")
    add_common(p_status)

    p_open = verbs.add_parser("open", help="serve only the given client keys")
    p_open.add_argument("--minutes", type=float, default=DEFAULT_MINUTES,
                        metavar="N", help=f"how long, in minutes (default "
                                          f"{DEFAULT_MINUTES:g})")
    p_open.add_argument("--key", action="append", default=[], metavar="NAME",
                        help="a client key to serve (repeatable)")
    p_open.add_argument("--all", action="store_true",
                        help="every enabled key in the key store — nobody is "
                             "refused")
    p_open.add_argument("--reason", default="", metavar="TEXT",
                        help="why the window is open (shown in the dashboard and "
                             "in the log)")
    add_common(p_open)

    p_close = verbs.add_parser("close", help="end the window now")
    add_common(p_close)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    verb = args.verb or "status"
    if verb == "open":
        return _open(args)
    if verb == "close":
        return _close(args)
    return _status(args)
