"""`ripple calibrate` — fill the measured curve early and keep it current (#210).

Since #218 nothing asks the operator to run this: the curve is an optional
cold-start seed, not a condition for a move. The lookup interpolates between
measured levels, holds the total constant above the highest and clamps below the
lowest, so a level the file does not carry is priced rather than refused. The
command is still the way to replace interpolation with measurement in the first
minutes, and it is a thin, sequential driver over the admin API the dashboard
already uses (`ripple/calibration_api.py`), never a second calibration engine.

Why a CLI at all when the dashboard has a button: a sweep takes the node out of
the pool for minutes and wants a quiet machine. The operator runs it from a
terminal, reads one line per finished level, and can stop it with Ctrl-C
knowing that a cancelled sweep writes nothing.

The rules this module keeps:

* **Sequential, never concurrent.** A sweep measures a node nothing else is
  using; two runs at once would measure each other. Without `--node` every
  enabled host is visited one after another.
* **`--load` is the default**, because it is the API's default: an existing
  habit (`ripple calibrate` = the load calibration) must not change meaning.
* **The admin key comes from the configuration** (`auth.admin_key`, resolved
  from `auth.admin_key_file` or `${VAR}` by `load_config`) and is never
  printed — it travels in one request header (FA-15).
* **Every failure names the URL, the status and the next thing to do.**
  Exit 0 only when every requested node finished `done`.

`--prefill` (issue #291) is the third kind and the only one that is *not*
per node: the prefill tour visits one cold 16 000-token prompt per (node, chat
model offered by at least two nodes), sequentially, and writes the measured
rate as that node's `pp_tps` with `source: calibration`. It runs inside the
proxy (`ripple/prefill_tour.py`), because the reading has to land in the ledger
`cold_pp_tps` reads in the same process; this module starts it, polls it and
prints one line per pair. `--dry-run` asks the proxy which pairs it *would*
visit and sends nothing to any node.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

import httpx

from . import __version__
from .config import Config, ConfigError, default_config_path, load_config
from .prefill_tour import TOUR_DEADLINE_SECONDS, TOUR_TOKENS

#: The port `Config` binds by default; only used when the config cannot be
#: read, exactly like `doctor.DEFAULT_URL`.
DEFAULT_URL = "http://127.0.0.1:8010"

#: How often the job is read while it runs. A load calibration takes minutes and
#: a sweep tens of seconds per level, so half a second keeps the level lines
#: prompt without turning the poll into a request per token.
POLL_SECONDS = 0.5

#: What `?what=` accepts — the same set the admin route accepts.
WHAT = ("load", "curve", "both")

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_CONFIG = 2
EXIT_UNREACHABLE = 3
EXIT_UNAUTHORIZED = 4
EXIT_NOT_FOUND = 5
EXIT_CONFLICT = 6
EXIT_CANCELLED = 130

_LABEL_WIDTH = 11


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------
def _line(label: str, text: str) -> None:
    """One fact per line, aligned label — the shape `ripple doctor` prints."""
    print(f"  {label:<{_LABEL_WIDTH}}{text}", flush=True)


def _short(text: str, limit: int = 200) -> str:
    """A server message short enough for one line."""
    flat = " ".join((text or "").split())
    return flat[:limit] + ("…" if len(flat) > limit else "")


def _server_message(response: httpx.Response) -> str:
    """The server's own `error.message`, or its body, or its status line."""
    try:
        payload = response.json()
    except ValueError:
        return _short(response.text) or response.reason_phrase or "no message"
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict) and error.get("message"):
            return str(error["message"])
        if isinstance(error, str) and error:
            return error
        detail = payload.get("detail")
        if detail:
            return _short(str(detail))
    return _short(response.text) or response.reason_phrase or "no message"


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
def _headers(api_key: str) -> Dict[str, str]:
    """Accept JSON, and the key only when there is one (never an empty bearer)."""
    headers = {"accept": "application/json"}
    if api_key:
        headers["authorization"] = f"Bearer {api_key}"
    return headers


def _unreachable(base: str, exc: Exception) -> int:
    print(f"no RIPPLE on {base} — {type(exc).__name__}: {exc}", file=sys.stderr)
    print("next: `ripple status` shows whether the proxy runs on that port",
          file=sys.stderr)
    return EXIT_UNREACHABLE


def _explain_refusal(response: httpx.Response, base: str, name: str,
                     config_path: str) -> int:
    """Turn a refused POST into one line and an exit code. Returns the code."""
    status = response.status_code
    if status in (401, 403):
        print(f"the admin key was refused (HTTP {status}) on {base} — set "
              f"auth.admin_key (or auth.admin_key_file) in {config_path}",
              file=sys.stderr)
        return EXIT_UNAUTHORIZED
    if status == 404:
        print(f"unknown node {name!r}: {_server_message(response)}",
              file=sys.stderr)
        return EXIT_NOT_FOUND
    if status == 409:
        # The server's sentence is the useful one: a busy node, no resident
        # model, a model lock. Repeating it beats inventing a shorter version.
        print(_server_message(response), file=sys.stderr)
        return EXIT_CONFLICT
    print(f"{name}: HTTP {status} — {_server_message(response)}", file=sys.stderr)
    return EXIT_FAILED


def _start(client: httpx.Client, base: str, name: str, what: str, force: bool,
           headers: Dict[str, str], config_path: str
           ) -> Tuple[Optional[Dict[str, Any]], int]:
    """POST the calibration; 202 means the job runs server-side from here."""
    url = f"{base}/admin/nodes/{quote(name, safe='')}/calibrate"
    params: Dict[str, str] = {"what": what}
    if force:
        params["force"] = "1"
    try:
        response = client.post(url, params=params, headers=headers)
    except httpx.HTTPError as exc:
        return None, _unreachable(base, exc)
    if response.status_code == 202:
        try:
            payload = response.json()
        except ValueError:
            print(f"{name}: the server answered 202 but not JSON — this is not "
                  f"RIPPLE", file=sys.stderr)
            return None, EXIT_FAILED
        return payload if isinstance(payload, dict) else {}, EXIT_OK
    return None, _explain_refusal(response, base, name, config_path)


def _state(client: httpx.Client, base: str, name: str, headers: Dict[str, str]
           ) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
    """GET the job block. Returns (job, error, exit code)."""
    url = f"{base}/admin/nodes/{quote(name, safe='')}/calibration"
    try:
        response = client.get(url, headers=headers)
    except httpx.HTTPError as exc:
        return None, f"{type(exc).__name__}: {exc}", EXIT_UNREACHABLE
    if response.status_code != 200:
        return None, f"HTTP {response.status_code} — {_server_message(response)}", \
            EXIT_FAILED
    try:
        payload = response.json()
    except ValueError:
        return None, "the calibration route answered 200 but not JSON", EXIT_FAILED
    job = payload.get("job") if isinstance(payload, dict) else None
    return (job if isinstance(job, dict) else None), None, EXIT_OK


def _cancel(client: httpx.Client, base: str, name: str,
            headers: Dict[str, str]) -> Tuple[bool, str]:
    """POST the cancel route. Returns (cancelled, message for the operator)."""
    url = f"{base}/admin/nodes/{quote(name, safe='')}/calibrate/cancel"
    try:
        response = client.post(url, headers=headers)
    except httpx.HTTPError as exc:
        return False, f"{type(exc).__name__}: {exc}"
    if response.status_code in (200, 202):
        return True, ""
    return False, _server_message(response)


# ---------------------------------------------------------------------------
# Progress
# ---------------------------------------------------------------------------
class _Progress:
    """What has already been printed, so a poll prints each fact once.

    Keyed by `(model, level)`: a `both` run sweeps model after model, and level 2
    of the second model is not level 2 of the first. A load job has no levels at
    all, so it reports its `step` transitions instead.
    """

    def __init__(self) -> None:
        self.levels: set[Tuple[Optional[str], int]] = set()
        self.done = 0
        self.step: Optional[str] = None

    def absorb(self, job: Dict[str, Any]) -> None:
        curve = job.get("curve")
        if not isinstance(curve, dict):
            step = job.get("step")
            if step and step != self.step:
                self.step = str(step)
                _line("step:", str(step))
            return
        total = int(curve.get("total") or 0)
        model = curve.get("model")
        for entry in curve.get("levels") or []:
            if not isinstance(entry, dict):
                continue
            state = entry.get("state")
            level = int(entry.get("level") or 0)
            key = (model, level)
            if state not in ("done", "skipped") or key in self.levels:
                continue
            self.levels.add(key)
            if state == "skipped":
                print(f"  level {level}/{total} · skipped (no sample)",
                      flush=True)
                continue
            self.done += 1
            print(f"  level {level}/{total} · "
                  f"{float(entry.get('rate') or 0):.1f} tok/s · "
                  f"{int(entry.get('samples') or 0)} samples", flush=True)

    @staticmethod
    def written(job: Dict[str, Any], fallback: int) -> int:
        """Points the job stored — `results` is the truth when it is there."""
        curve = job.get("curve")
        if isinstance(curve, dict) and isinstance(curve.get("results"), dict):
            total = sum(len(points) for points in curve["results"].values()
                        if isinstance(points, dict))
            if total:
                return total
        return fallback


# ---------------------------------------------------------------------------
# One node
# ---------------------------------------------------------------------------
def _run_node(client: httpx.Client, cfg: Config, base: str, name: str, what: str,
              force: bool, headers: Dict[str, str]) -> int:
    """Start one job, follow it to its verdict, print one line per fact."""
    print(f"[{name}]", flush=True)
    started = time.monotonic()
    config_path = str(cfg.source or "the configuration")
    payload, code = _start(client, base, name, what, force, headers, config_path)
    if payload is None:
        return code
    models = [str(m) for m in (payload.get("models") or [])]

    job, error, code = _state(client, base, name, headers)
    if job is None:
        print(f"{name}: the job started but the server reports none — {error}",
              file=sys.stderr)
        return code

    curve = job.get("curve")
    total = int((curve or {}).get("total") or 0) if isinstance(curve, dict) else 0
    if what == "load":
        _line("started:", f"load · models {', '.join(models) or '-'}")
    else:
        levels = f"{total} level(s)" if total else "levels unknown"
        _line("started:", f"{what} · models {', '.join(models) or '-'} · {levels}")

    progress = _Progress()
    while job is not None and job.get("state") == "running":
        progress.absorb(job)
        time.sleep(POLL_SECONDS)
        job, error, code = _state(client, base, name, headers)
        if job is None:
            print(f"{name}: lost the job while it was running — {error}",
                  file=sys.stderr)
            print("the job may still run on the node; `ripple status` shows the "
                  "proxy", file=sys.stderr)
            return code

    progress.absorb(job)
    elapsed = time.monotonic() - started
    state = job.get("state")
    if state == "failed":
        print(f"  {'failed:':<{_LABEL_WIDTH}}{job.get('error') or 'the job failed'}"
              f" · {elapsed:.1f} s", file=sys.stderr)
        return EXIT_FAILED
    if state != "done":
        print(f"  {'failed:':<{_LABEL_WIDTH}}the job ended in state {state!r}"
              f" · {elapsed:.1f} s", file=sys.stderr)
        return EXIT_FAILED

    if isinstance(curve, dict):
        path = Path(cfg.placement.curve_file).expanduser()
        points = _Progress.written(job, progress.done)
        _line("done:", f"{points} level(s) written · {path} · {elapsed:.1f} s")
    else:
        path = Path(cfg.placement.loading.calibration_file).expanduser()
        _line("done:", f"load curve written · {path} · {elapsed:.1f} s")
    if job.get("error"):
        # A `done` job can still carry a report about the node (a model that
        # would not come back). The measurement stands; the sentence does not
        # belong in a success line.
        _line("warning:", str(job["error"]))
    return EXIT_OK


# ---------------------------------------------------------------------------
# The prefill tour (issue #291)
# ---------------------------------------------------------------------------
def _tour_call(client: httpx.Client, base: str, headers: Dict[str, str], *,
               names: List[str], allow_load: bool, deadline: float,
               dry_run: bool) -> Tuple[Optional[Dict[str, Any]], int]:
    """POST the tour (or its plan). Returns (view, exit code)."""
    params: Dict[str, Any] = {"allow_load": "1" if allow_load else "",
                              "deadline": f"{deadline:g}"}
    if dry_run:
        params["dry_run"] = "1"
    url = f"{base}/admin/prefill-tour"
    try:
        response = client.post(url, params=params, headers=headers,
                               timeout=httpx.Timeout(30.0, connect=10.0))
    except httpx.HTTPError as exc:
        return None, _unreachable(base, exc)
    if response.status_code not in (200, 202):
        if response.status_code == 409:
            print(_server_message(response), file=sys.stderr)
            return None, EXIT_CONFLICT
        return None, _explain_refusal(response, base, "prefill tour",
                                      str(client.base_url or ""))
    try:
        view = response.json()
    except ValueError:
        print(f"{base}: the tour route answered {response.status_code} but not "
              f"JSON — this is not RIPPLE", file=sys.stderr)
        return None, EXIT_FAILED
    return (view if isinstance(view, dict) else {}), EXIT_OK


def _tour_state(client: httpx.Client, base: str, headers: Dict[str, str]
                ) -> Tuple[Optional[Dict[str, Any]], int]:
    try:
        response = client.get(f"{base}/admin/prefill-tour", headers=headers,
                              timeout=httpx.Timeout(10.0, connect=5.0))
    except httpx.HTTPError as exc:
        print(f"lost the tour — {type(exc).__name__}: {exc}", file=sys.stderr)
        return None, EXIT_UNREACHABLE
    if response.status_code != 200:
        print(f"{base}/admin/prefill-tour: HTTP {response.status_code} — "
              f"{_server_message(response)}", file=sys.stderr)
        return None, EXIT_FAILED
    try:
        view = response.json()
    except ValueError:
        return None, EXIT_FAILED
    return (view if isinstance(view, dict) else {}), EXIT_OK


def _print_pair_lines(view: Dict[str, Any], seen: set) -> None:
    """One line per finished pair, printed once — the tour's own order.

    The report is cumulative and the poll repeats it, so the caller keeps a set
    of what it already printed; a pair is keyed by `(host, model)` and the kind
    of verdict, because a pair can be visited in one tour and skipped in the
    next one.
    """
    for kind, label in (("visited", None), ("failed", "failed"), ("skipped", "skipped")):
        for entry in view.get(kind) or []:
            if not isinstance(entry, dict):
                continue
            host, model = entry.get("host"), entry.get("model")
            if kind == "skipped" and not host:
                # Model-level skip: one line, printed from `notes` below.
                continue
            key = (kind, host, model)
            if key in seen:
                continue
            seen.add(key)
            progress = entry.get("progress") or view.get("progress") or ""
            if kind == "visited":
                print(f"  {progress:>6} · {host} · {model} · "
                      f"{int(entry.get('prompt_tokens') or 0)} tokens · "
                      f"{float(entry.get('rate') or 0):.1f} tok/s", flush=True)
            else:
                print(f"  {progress:>6} · {host} · {model} · {label} — "
                      f"{entry.get('reason') or ''}", flush=True)


def _run_prefill(cfg: Config, base: str, names: List[str],
                 headers: Dict[str, str], args: argparse.Namespace) -> int:
    """Drive the tour over the admin API: start, poll, print, summarise."""
    deadline = TOUR_DEADLINE_SECONDS if args.deadline is None else float(args.deadline)
    if deadline < 0:
        print("configuration error: --deadline must not be negative",
              file=sys.stderr)
        return EXIT_CONFIG
    with httpx.Client(timeout=httpx.Timeout(30.0, connect=10.0)) as client:
        view, code = _tour_call(client, base, headers, names=names,
                                allow_load=args.allow_load, deadline=deadline,
                                dry_run=args.dry_run)
        if view is None:
            return code
        for line in view.get("notes") or []:
            print(f"  {line}", flush=True)
        if args.dry_run:
            pairs = view.get("pairs") or []
            for pair in pairs:
                print(f"  would visit · {pair.get('host')} · {pair.get('model')}",
                      flush=True)
            for entry in view.get("skipped") or []:
                print(f"  would skip  · {entry.get('reason')}", flush=True)
            print(f"dry run: {len(pairs)} pair(s) would be visited, "
                  f"{len(view.get('skipped') or [])} skipped — nothing was sent")
            return EXIT_OK

        seen: set = set()
        _print_pair_lines(view, seen)
        started = time.monotonic()
        while view.get("state") in ("starting", "running"):
            time.sleep(POLL_SECONDS)
            view, code = _tour_state(client, base, headers)
            if view is None:
                return code
            _print_pair_lines(view, seen)
        elapsed = time.monotonic() - started

    visited = view.get("visited") or []
    skipped = view.get("skipped") or []
    failed = view.get("failed") or []
    state = view.get("state")
    _line("visited:", f"{len(visited)}/{view.get('total') or 0} pair(s)")
    if skipped:
        _line("skipped:", f"{len(skipped)} pair(s) — see the lines above")
    if failed:
        _line("failed:", f"{len(failed)} pair(s) — see the lines above")
    _line("elapsed:", f"{elapsed:.1f} s (deadline {deadline:g} s)")
    if state == "deadline":
        print("the tour stopped at its deadline; the pairs it did visit are "
              "written", file=sys.stderr)
    if failed or state == "deadline":
        print("result: FAILED — at least one pair was not measured", file=sys.stderr)
        return EXIT_FAILED
    print(f"result: OK — {len(visited)} node rate(s) written with "
          f"source: calibration")
    return EXIT_OK


# ---------------------------------------------------------------------------
# Argument parsing and the driver
# ---------------------------------------------------------------------------
def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ripple calibrate",
        description="Run a node calibration through the running proxy: the load "
                    "curve, the decode sweep, both, or the prefill tour "
                    "(--prefill, issue #291).")
    parser.add_argument("-c", "--config", default=default_config_path(),
                        help="path to the YAML configuration (default: "
                             "~/.ripple/config.yaml, else ./config.yaml)")
    parser.add_argument("--url", default=None,
                        help="base URL of the running proxy (default: "
                             "http://127.0.0.1:<listen_port> from the configuration)")
    which = parser.add_mutually_exclusive_group()
    which.add_argument("--curve", dest="what", action="store_const", const="curve",
                       help="the decode sweep that fills the concurrency curve")
    which.add_argument("--load", dest="what", action="store_const", const="load",
                       help="the load calibration (the default)")
    which.add_argument("--both", dest="what", action="store_const", const="both",
                       help="the load calibration, then the decode sweep")
    which.add_argument("--prefill", dest="what", action="store_const",
                       const="prefill",
                       help="the prefill tour: one cold 16 000-token prompt per "
                            "(node, chat model offered by >= 2 nodes), written as "
                            "the node's pp_tps with source: calibration (#291)")
    parser.add_argument("--node", action="append", metavar="NAME",
                        help="one node, repeatable; default: every enabled host")
    parser.add_argument("--allow-load", action="store_true",
                        help="--prefill: also visit a node whose model is not "
                             "resident (that request may load it — expensive)")
    parser.add_argument("--deadline", type=float, default=None, metavar="SECONDS",
                        help=f"--prefill: wall-clock bound for the whole tour "
                             f"(default {TOUR_DEADLINE_SECONDS:g})")
    parser.add_argument("--dry-run", action="store_true",
                        help="--prefill: print the pairs that would be visited "
                             "and send nothing")
    parser.add_argument("--force", action="store_true",
                        help="calibrate a node that holds bound threads "
                             "(force=1; does not override a model lock)")
    return parser


def _select_nodes(cfg: Config, requested: Optional[List[str]]) -> Tuple[List[str], str]:
    """The nodes to visit, or ([], the configuration error to print)."""
    known = [h.name for h in cfg.hosts]
    if requested:
        unknown = [name for name in requested if name not in known]
        if unknown:
            return [], (f"unknown node(s): {', '.join(unknown)} — the configuration "
                        f"knows {', '.join(known) or 'no nodes'}")
        disabled = [h.name for h in cfg.hosts
                    if h.name in requested and not h.enabled]
        if disabled:
            return [], (f"node(s) disabled in the configuration: "
                        f"{', '.join(disabled)} — enable them in {cfg.source} "
                        f"or name another node")
        # Keep the operator's order, drop a name given twice.
        return list(dict.fromkeys(requested)), ""
    enabled = [h.name for h in cfg.hosts if h.enabled]
    if not enabled:
        return [], f"no enabled node in {cfg.source} — nothing to calibrate"
    return enabled, ""


def main(argv: Optional[List[str]] = None) -> int:
    args = _parser().parse_args(argv)
    what = args.what or "load"          # the API's default, and the old habit

    if what != "prefill" and (args.allow_load or args.deadline is not None
                              or args.dry_run):
        # Refuse before a round trip: these three only mean something to the
        # tour, and silently ignoring them would look like they were honoured.
        print("configuration error: --allow-load, --deadline and --dry-run "
              "belong to --prefill", file=sys.stderr)
        return EXIT_CONFIG

    try:
        cfg = load_config(args.config)
    except (ConfigError, OSError) as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return EXIT_CONFIG

    names, problem = _select_nodes(cfg, args.node)
    if problem:
        print(f"configuration error: {problem}", file=sys.stderr)
        return EXIT_CONFIG

    base = (args.url or f"http://127.0.0.1:{cfg.listen_port}").rstrip("/")
    headers = _headers(cfg.auth.admin_key)

    # Flushed so a redirected run keeps its order: stderr is unbuffered and
    # would otherwise print a refusal before the header that explains it.
    print(f"RIPPLE {__version__} — calibrate", flush=True)
    print(f"config: {cfg.source}   proxy: {base}", flush=True)
    print(f"what: {what}   nodes: {len(names)} ({', '.join(names)})", flush=True)
    if what in ("curve", "both"):
        print(f"levels: {cfg.placement.curve.levels} × "
              f"{cfg.placement.curve.samples_per_level} sample(s) "
              f"(placement.curve)", flush=True)
    if what == "prefill":
        print(f"tour: {TOUR_TOKENS}-token cold prompt per pair · "
              f"deadline {TOUR_DEADLINE_SECONDS if args.deadline is None else args.deadline:g} s"
              f" · allow-load {'yes' if args.allow_load else 'no'}"
              f"{' · DRY RUN' if args.dry_run else ''}", flush=True)
        return _run_prefill(cfg, base, names, headers, args)

    worst = EXIT_OK
    name = names[0] if names else ""
    try:
        with httpx.Client(timeout=httpx.Timeout(30.0, connect=10.0)) as client:
            for name in names:
                code = _run_node(client, cfg, base, name, what, args.force, headers)
                if code != EXIT_OK:
                    worst = code
                    if code in (EXIT_UNREACHABLE, EXIT_UNAUTHORIZED):
                        # Nothing after this can work either: the same URL and
                        # the same key are used for every node.
                        print(f"stopped: {name} failed and the next node would "
                              f"fail the same way", file=sys.stderr)
                        break
    except KeyboardInterrupt:
        # Ctrl-C is a request to stop, not a crash: tell the server, then say
        # what the guarantee actually was.
        with httpx.Client(timeout=httpx.Timeout(30.0, connect=10.0)) as client:
            cancelled, message = _cancel(client, base, name, headers)
        if cancelled:
            print(f"\ncancelled: the sweep on {name} stopped and nothing was "
                  f"written — the curve file is unchanged.", file=sys.stderr)
        else:
            print(f"\ninterrupted: the run on {name} could not be cancelled — "
                  f"{message}", file=sys.stderr)
        return EXIT_CANCELLED

    if worst == EXIT_OK:
        print(f"result: OK — {len(names)} node(s) calibrated")
    else:
        print(f"result: FAILED — at least one node did not finish; see above",
              file=sys.stderr)
    return worst


if __name__ == "__main__":
    raise SystemExit(main())
