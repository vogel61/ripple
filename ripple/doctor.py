"""`ripple doctor` — one command that says what is missing (issue #63).

Why this module exists: `deploy/verify-ripple.command` answered "is this machine
healthy?" for the person who built it — a fixed port, a fixed key path, a shell
script that assumes the checkout it sits in and the operator's own habits.
Someone who installs RIPPLE from a bundle has none of that: they do not know
which file is missing, whether the port is taken by something else, or whether
the configured nodes answer at all.

Doctor walks the same ground inside the program: one line per check, `OK` /
`WARN` / `FAIL` (and `SKIP` where a check cannot run), a short reason an
outsider can act on, and a summary with an exit code a script can read.

What it is *not*: a second configuration parser. Validation stays in
`ripple/config.py`, reached through `load_config` — the same call `ripple
--check` (`__main__.run_check`) makes — and the node probes use the real
`OmlxBackend`, the same code the proxy uses. Doctor only asks the questions
`--check` does not: is the port free, does the key store have the right mode,
does a real completion come back.

Exit code 0 when nothing is FAIL. A WARN is a working installation with a
limitation: no admin rights on a node is the normal case for someone who does
not hold oMLX's own key, and it must not read as a broken install.

No secret ever reaches the output: a key is named by its path and its mode,
never by its value (FA-15).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import socket
import stat
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

import yaml
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx

from . import __version__
from .backends import (Backend, Health, ModelInfo, OmlxBackend,
                       OpenAICompatibleBackend)
from .config import (Config, ConfigError, FleetOverlay, HostConfig,
                     default_config_path, empty_env_warning, load_config,
                     load_overlay, parse_pp_curve)
from .curve import CurveStore, seed_report
from .hosts import ordered_addresses
from .keys import KeyStore, KeyStoreError
from .model_policy import load as load_model_policy
from .prefill_tour import (CALIBRATION_CONSEQUENCE, unpriced_pairs,
                           unpriced_utility_pairs)
from .quiet import load as load_quiet
from .sites import is_local_address, network_summary
from .sizes import derive_resident_size
from .utility import is_utility_type

# The floor measured on the cold-start machine (Python 3.9.6: every module
# imports). Deliberately a constant and not read from `pyproject.toml`: a bundle
# or a plain checkout may not carry the file, and a doctor that cannot answer
# its first question without a build file is not a doctor. #60 writes the same
# number into `requires-python`.
MIN_PYTHON = (3, 9)

OK = "OK"
WARN = "WARN"
FAIL = "FAIL"
SKIP = "SKIP"

_RULE = "─" * 72
# The longest check name is "completion" — keep the column readable for a
# terminal and stable for a diff.
_NAME_WIDTH = 10
_STATUS_WIDTH = 5


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------
@dataclass
class Check:
    """One line of the report. `name` is stable, the reason is for a human."""

    name: str
    status: str
    reason: str
    detail: Dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"check": self.name, "status": self.status,
                               "reason": self.reason}
        if self.detail:
            out["detail"] = dict(self.detail)
        return out


@dataclass
class Report:
    config_path: str = ""
    url: str = ""
    checks: List[Check] = field(default_factory=list)

    def add(self, check: Check) -> None:
        self.checks.append(check)

    def count(self, status: str) -> int:
        return sum(1 for c in self.checks if c.status == status)

    @property
    def failed(self) -> List[Check]:
        return [c for c in self.checks if c.status == FAIL]

    @property
    def exit_code(self) -> int:
        return 1 if self.failed else 0

    def as_dict(self) -> Dict[str, Any]:
        return {
            "version": __version__,
            "config": self.config_path,
            "url": self.url,
            "checks": [c.as_dict() for c in self.checks],
            "summary": {
                "checks": len(self.checks),
                "ok": self.count(OK),
                "warn": self.count(WARN),
                "fail": self.count(FAIL),
                "skipped": self.count(SKIP),
            },
            "exit_code": self.exit_code,
        }


def render(report: Report) -> str:
    """The text report: header, one line per check, summary."""
    lines = [
        f"RIPPLE {__version__} — doctor",
        f"config: {report.config_path}   proxy: {report.url}",
        _RULE,
    ]
    for check in report.checks:
        lines.append(f"{check.status:<{_STATUS_WIDTH}}{check.name:<{_NAME_WIDTH}} "
                     f"{check.reason}")
    lines.append(_RULE)
    summary = (f"{len(report.checks)} checks: {report.count(OK)} OK, "
               f"{report.count(WARN)} WARN, {report.count(FAIL)} FAIL")
    if report.count(SKIP):
        summary += f", {report.count(SKIP)} skipped"
    lines.append(summary)
    if report.failed:
        lines.append(f"Result: FAILED — {len(report.failed)} check(s) need attention.")
    elif report.count(WARN):
        lines.append("Result: OK — warnings only, nothing is broken.")
    else:
        lines.append("Result: OK — nothing to fix.")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _headers(api_key: str = "") -> Dict[str, str]:
    """Accept JSON, and the key only when there is one (never an empty bearer)."""
    headers = {"accept": "application/json"}
    if api_key:
        headers["authorization"] = f"Bearer {api_key}"
    return headers


def _ms(value: Optional[float]) -> str:
    return f"{value:.1f} ms" if value is not None else "? ms"


def _short(response: httpx.Response, limit: int = 120) -> str:
    """A response body short enough for one line — the reason, not a dump."""
    text = " ".join((response.text or "").split())
    return text[:limit] + ("…" if len(text) > limit else "")


def _host_port(url: str) -> Tuple[str, int]:
    parsed = urlparse(url)
    host = parsed.hostname or "127.0.0.1"
    if parsed.port:
        return host, parsed.port
    return host, 443 if parsed.scheme == "https" else 80


def _is_local(host: str) -> bool:
    return host in ("localhost", "127.0.0.1", "::1")


def _listening(host: str, port: int, timeout: float) -> bool:
    """Is something accepting connections there?

    A connect attempt instead of `bind()`: it answers the question doctor
    actually has ("is a RIPPLE reachable here?") and needs no privileges, while
    `bind()` would have to guess whether `0.0.0.0` and `127.0.0.1` collide.
    """
    try:
        with socket.create_connection((host, port), timeout=min(timeout, 3.0)):
            return True
    except OSError:
        return False


def _port_owner(port: int) -> Optional[str]:
    """`name (pid N)` of the local process listening on `port`, or None.

    `lsof`/`ps` are the only dependency-free way to name a foreign process on
    macOS and Linux. When they are missing the caller says "a process this tool
    could not identify" — a FAIL without a PID is still a FAIL.
    """
    try:
        found = subprocess.run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
                               capture_output=True, text=True, timeout=5.0)
    except (OSError, subprocess.SubprocessError):
        return None
    pids = [line.strip() for line in (found.stdout or "").splitlines()
            if line.strip().isdigit()]
    if not pids:
        return None
    pid = pids[0]
    name = ""
    try:
        ps = subprocess.run(["ps", "-p", pid, "-o", "comm="],
                            capture_output=True, text=True, timeout=5.0)
        name = (ps.stdout or "").strip()
    except (OSError, subprocess.SubprocessError):
        name = ""
    return f"{name or 'unknown process'} (pid {pid})"


def _backend_for(host: HostConfig, address: str, client: httpx.AsyncClient,
                 timeout: float) -> Backend:
    if host.backend == "openai_compatible":
        return OpenAICompatibleBackend(address, host.api_key, client=client,
                                       timeout=timeout)
    return OmlxBackend(address, host.api_key, client=client, timeout=timeout)


# ---------------------------------------------------------------------------
# 1. Python
# ---------------------------------------------------------------------------
def _check_python() -> Check:
    have = sys.version_info
    text = f"{have.major}.{have.minor}.{have.micro}"
    need = ".".join(str(n) for n in MIN_PYTHON)
    if (have.major, have.minor) >= MIN_PYTHON:
        return Check("python", OK, f"{text} (requires >= {need})",
                     {"version": text, "required": need})
    return Check("python", FAIL,
                 f"{text} is older than the required {need} — "
                 f"install a newer interpreter and recreate the venv",
                 {"version": text, "required": need})


# ---------------------------------------------------------------------------
# 2. Configuration
# ---------------------------------------------------------------------------
def _check_config(path: str) -> Tuple[Check, Optional[Config]]:
    """Validate through `load_config` — the same call `ripple --check` makes.

    A second parser here would drift from the one the proxy starts with, and
    then doctor would bless a file the proxy refuses. `run_check` itself is not
    invoked: it starts a Fleet and prints the routing table, which is the
    `--check` report, not a list of gaps. The validation both paths share is
    `load_config`, and `cfg.warnings` is what it collected.
    """
    try:
        cfg = load_config(path)
    except ConfigError as exc:
        message = str(exc)
        if str(Path(path).expanduser()) not in message:
            message = f"{path}: {message}"
        return Check("config", FAIL,
                     f"{message} (the full report is `python -m ripple "
                     f"--config {path} --check`)", {"path": path}), None
    except OSError as exc:
        return Check("config", FAIL, f"{path}: {exc}", {"path": path}), None

    hosts = len(cfg.hosts)
    if cfg.warnings:
        more = (f" (+{len(cfg.warnings) - 1} more, see --json)"
                if len(cfg.warnings) > 1 else "")
        return Check("config", WARN,
                     f"{path} — {hosts} host(s), warning: {cfg.warnings[0]}{more}",
                     {"path": path, "hosts": hosts,
                      "warnings": list(cfg.warnings)}), cfg
    return Check("config", OK, f"{path} — {hosts} host(s), no warnings",
                 {"path": path, "hosts": hosts}), cfg


def _env_checks(cfg: Config) -> List[Check]:
    """One line per `${VAR}` that expanded to nothing (issue #153).

    `_check_config` folds every warning into a single line — "warning: <first>
    (+N more)" — and the empty key is the one warning that must not be folded:
    the operator has to read "the variable is empty" before they read the 401
    from every node. Same sentence `load_config` appends, by construction; the
    field and the variable are named, the value never.
    """
    return [Check("config env", WARN, empty_env_warning(where, name))
            for where, name in cfg.empty_env]


def _check_secrets(cfg: Config) -> Check:
    """Is this `config.yaml` safe to paste into a forum? (issue #179)

    The configuration is the file an operator sends along when `ripple --check`
    complains — and a literal credential inside it travels with the message.
    `ripple init` writes references into a 0600 secret file instead; a literal
    that is still there is an older file, and this check says which fields.
    """
    # The file as written, not the loaded configuration: `load_config` resolves
    # the `*_file` references, so the resolved values would look like literals.
    try:
        raw = yaml.safe_load(Path(cfg.source).read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        return Check("secrets", SKIP, f"cannot read the file as written: {exc}")
    if not isinstance(raw, dict):
        return Check("secrets", SKIP, "the file is not a mapping")

    literal: list[str] = []
    defaults = raw.get("defaults") or {}
    if isinstance(defaults, dict) and defaults.get("api_key"):
        literal.append("defaults.api_key")
    for section, name in (("auth", "auth.admin_key"),
                          ("replication", "replication.admin_key")):
        block = raw.get(section) or {}
        if isinstance(block, dict) and block.get("admin_key"):
            literal.append(name)
    for host in raw.get("hosts") or []:
        if not isinstance(host, dict):
            continue
        name = host.get("name", "?")
        if host.get("api_key"):
            literal.append(f"hosts[{name}].api_key")
        rep = host.get("replication") or {}
        if isinstance(rep, dict) and rep.get("api_key"):
            literal.append(f"hosts[{name}].replication.api_key")
    if not literal:
        return Check("secrets", OK,
                     "no credential in this file — it can be pasted as it is; "
                     "the keys are named by `*_key_file` references")
    return Check(
        "secrets", WARN,
        f"this file carries {len(literal)} credential(s) in plain text "
        f"({', '.join(literal[:3])}{' …' if len(literal) > 3 else ''}) — "
        f"whoever receives the file receives the keys. `ripple init --force` "
        f"writes them to ~/.ripple/secrets.yaml (mode 0600) and leaves "
        f"references behind; it backs both files up first")


def _check_seed(cfg: Config) -> Check:
    """Which nodes have no seed — and therefore permit everything they offer.

    `config.yaml → hosts.<n>.models` is the seed of the one policy state (issue
    #257): a model it names is `in_service`, one it does not name is `unlisted`.
    An **empty** list is the older statement "everything this node offers", and
    it is the one hole left in the default-deny guard: a freshly pulled 453.6 GB
    model is routable there the moment the node lists it — the eviction incident
    of 2026-12-10 that #257 exists to prevent, without a second list.

    A WARN and never a FAIL: a fleet that has always run this way keeps working,
    and the operator decides when to write the list down. The sentence says what
    to put where, because "no seed" is not a word `config.yaml` uses.
    """
    open_hosts = [host.name for host in cfg.hosts if not host.models]
    detail: Dict[str, Any] = {
        "nodes": open_hosts,
        "field": "hosts.<name>.models",
        "config": str(cfg.source),
    }
    if not open_hosts:
        return Check("seed", OK,
                     "every node names its models in `hosts[].models` — a model "
                     "that list does not name is not permitted (default-deny)",
                     detail)
    shown = ", ".join(open_hosts[:3]) + (" …" if len(open_hosts) > 3 else "")
    return Check(
        "seed", WARN,
        f"{shown}: no `models:` list in config.yaml, so this node permits every "
        f"model it offers — a model pulled tomorrow is routable there without a "
        f"rule. Name the models under `hosts.<name>.models` to close it "
        f"({len(open_hosts)} node(s))", detail)


def _check_policy_seed(cfg: Config) -> Check:
    """Does the store disagree with the seed — and which side wins? (issue #257)

    One state per (host, model): a rule in `~/.ripple/models.yaml` wins,
    otherwise `config.yaml → hosts.<n>.models` decides. That precedence is the
    design, but it also means the two files can say different things and neither
    one alone shows it: the config names a model the store has switched off, or
    the store approves a model the deployment record has never heard of.

    WARN, never FAIL: the store is allowed to win — that is what makes a model
    approvable without editing `config.yaml` and restarting — but the operator
    has to be able to see where the deployment record stopped describing the
    fleet. The detail carries both directions separately so a caller does not
    have to parse the sentence.
    """
    store = load_model_policy(cfg.placement.model_policy_file)
    approved: list[Dict[str, str]] = []
    denied: list[Dict[str, str]] = []
    for host in cfg.hosts:
        seeded = set(host.models)
        for (name, model), rule in sorted(store.rules.items()):
            if name != host.name:
                continue
            if rule.level == "in_service" and seeded and model not in seeded:
                # A model the seed does not name, approved at runtime: the
                # legitimate way to widen a node without a restart.
                approved.append({"node": name, "model": model})
            elif rule.level == "unlisted" and model in seeded:
                # The seed says this node carries it, the store says no. The
                # store wins, so the deployment record is now wrong.
                denied.append({"node": name, "model": model})
    detail: Dict[str, Any] = {
        "file": str(cfg.placement.model_policy_file),
        "approved": approved,
        "denied": denied,
        "in_force": "store",
    }
    if not approved and not denied:
        return Check("policy", OK,
                     "the store and `hosts[].models` agree — no rule contradicts "
                     "the seed", detail)
    parts: list[str] = []
    if approved:
        pairs = ", ".join(f"{p['node']}/{p['model']}" for p in approved[:3])
        parts.append(f"{len(approved)} model(s) approved at runtime that "
                     f"config.yaml does not name ({pairs}"
                     f"{' …' if len(approved) > 3 else ''})")
    if denied:
        pairs = ", ".join(f"{p['node']}/{p['model']}" for p in denied[:3])
        parts.append(f"{len(denied)} model(s) the seed names but the store marks "
                     f"`unlisted` ({pairs}{' …' if len(denied) > 3 else ''})")
    return Check(
        "policy", WARN,
        "; ".join(parts) + ". The store wins — the seed applies only where no "
        "rule exists. `DELETE /admin/nodes/<node>/models/<model>` drops a rule "
        "and hands the pair back to `hosts[].models`", detail)


def _check_plist(config_path: str) -> Check:
    """Does the installed launchd job carry an oMLX key nobody needs? (issue #185)

    The plist is the one place a credential used to land outside
    `~/.ripple/secrets.yaml`: `install-service` copied the key into
    `EnvironmentVariables`, which puts it into every backup of `~/Library`. A
    configuration that names its key itself (`defaults.api_key_file`) does not
    need it there — and a configuration that asks for `${OMLX_API_KEY}` does.
    Both directions are wrong in a way the operator cannot see without this line.
    """
    from .service import label, needs_env_key, plist_path   # noqa: WPS433

    path = plist_path(label())
    if not path.is_file():
        return Check("plist", SKIP,
                     f"no launchd job installed ({path.name} does not exist); "
                     f"`ripple -perm` installs one")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return Check("plist", SKIP, f"cannot read {path}: {exc.strerror or exc}")

    carries = "OMLX_API_KEY" in text
    wanted = needs_env_key(Path(config_path))
    if carries and not wanted:
        return Check(
            "plist", WARN,
            f"{path} carries the oMLX key in plain text, but the configuration "
            f"names its own key (defaults.api_key_file) — every backup of "
            f"~/Library carries a copy",
            {"path": str(path), "next": "ripple -perm"})
    if wanted and not carries:
        return Check(
            "plist", WARN,
            f"{path} has no OMLX_API_KEY, but the configuration asks for "
            f"${{OMLX_API_KEY}} — the job reads no model list",
            {"path": str(path), "next": "ripple -perm"})
    return Check("plist", OK,
                 f"{path} — no key inside" if not carries
                 else f"{path} — carries $OMLX_API_KEY, which the configuration asks for",
                 {"path": str(path)})


def _check_rebind(cfg: Config) -> Check:
    """Which enabled nodes can price a move, and which are still unmeasured.

    An inventory, not a finding (issue #218). A move costs one cold prefill on
    the destination, priced as `prompt_tokens / pp_tps`
    (`placement.plan_rebind`) — and a node with no rate is no longer skipped:
    the fleet sends one background probe (512 prompt tokens, `max_tokens: 1`,
    ~2 s, once per host and model per
    `placement.migrate.probe_cooldown_seconds`) and the decision says
    `measuring` until the number arrives. So an unpriced fleet does balance;
    setting `hosts[].pp_tps` only saves the first move its probe.

    Never a `WARN`: nothing here is the operator's to fix. `SKIP` when
    rebinding is off, or when there is no destination at all (one enabled
    node, issue #176); `OK` otherwise, naming the priced and unpriced nodes.
    """
    rebind = cfg.placement.rebind
    if not rebind.enabled:
        return Check("rebind", SKIP,
                     "placement.rebind.enabled is false — no move to price")
    if len([h for h in cfg.hosts if h.enabled]) < 2:
        # A move needs a destination (issue #176): with one node there is nowhere
        # to move to, so a missing prefill rate is not a finding.
        return Check("rebind", SKIP,
                     "one enabled node — a move needs a destination, so there "
                     "is nothing to price")
    priced, unpriced = cfg.rebind_prefill_rates()
    if priced:
        detail: Dict[str, Any] = {"priced": priced}
        if unpriced:
            detail["unpriced"] = unpriced
            reason = (f"{', '.join(priced)} can be priced; "
                      f"{', '.join(unpriced)} has no prefill rate yet — it is "
                      f"probed (~2 s) when a move needs it")
        else:
            reason = (f"{', '.join(priced)} can be priced — every enabled node "
                      f"has a prefill rate")
        return Check("rebind", OK, reason, detail)
    return Check("rebind", OK,
                 "no node has a configured prefill rate — the first move probes "
                 "one (~2 s) and says `measuring` until it has the number",
                 {"unpriced": unpriced})


# ---------------------------------------------------------------------------
# 2c. The prefill calibration (issues #292, #294)
# ---------------------------------------------------------------------------
class _NodeWords:
    """What the running fleet says each (node, model) is — issue #294.

    A model's type exists nowhere else: `hosts[].models` names a model and never
    types it, and a type is the node's own claim (`/healthz → models[].hosts[].type`,
    issue #193). Holding it as the service said it — no defaulting, no guessing —
    is what lets the prefill check use `utility.is_utility_type`, the same
    classifier the dispatcher and the dashboard banner use, instead of a second
    opinion that could disagree with them.
    """

    def __init__(self, rows: Dict[str, Dict[str, Dict[str, Any]]],
                 models: Optional[Dict[str, Dict[str, Any]]] = None) -> None:
        self.rows = rows
        # The model-level rows `/healthz → models[]` carries, keyed by id: the
        # completion probe picks from them (issue #301) — the same payload the
        # types come from, so there is no second reader to disagree with it.
        self.models = models or {}

    def type_of(self, host: str, model: str) -> str:
        """The node's word, or `""` when it was never asked or did not say."""
        return str(((self.rows.get(host) or {}).get(model) or {}).get("type") or "")

    @property
    def untyped(self) -> bool:
        """The service answered and typed nothing — no fact to judge a pair with.

        True when `/healthz` lists no model, and true when it lists models but
        labels none of them: a proxy that has just started has not probed its
        nodes, and an oMLX that never reports `model_type` never will. Either
        way doctor is in the same position as with no service at all — it would
        have to read every `""` as "chat", which is the bug (#294).
        """
        return not any(entry.get("type")
                       for row in self.rows.values() for entry in row.values())

    def resident(self, host: str, model: str) -> Optional[bool]:
        """Whether the node holds the model now; `None` when it said nothing."""
        entry = (self.rows.get(host) or {}).get(model)
        return None if entry is None else bool(entry.get("loaded"))

    def model_type(self, model: str) -> str:
        """The fleet's word for a model's type, or `\"\"` when nobody said."""
        entry = self.models.get(model) or {}
        if entry.get("type"):
            return str(entry["type"])
        for host_row in entry.get("hosts") or []:
            if host_row.get("type"):
                return str(host_row["type"])
        return ""

    def model_routable(self, model: str) -> bool:
        """Whether any node holds the model now — a probe costs no load."""
        entry = self.models.get(model) or {}
        return bool(entry.get("routable")
                    or any(h.get("routable") for h in entry.get("hosts") or []))

    def model_locked(self, model: str) -> bool:
        """Whether the model is locked, at model level or on any host."""
        entry = self.models.get(model) or {}
        return bool(entry.get("lock")
                    or any(h.get("lock") for h in entry.get("hosts") or []))

    def model_blocked(self, model: str) -> bool:
        """Whether `/healthz` marks the model `blocked` — no node can load it."""
        return (self.models.get(model) or {}).get("level") == "blocked"


def _node_words(payload: Any) -> Optional[_NodeWords]:
    """Read `/healthz → models[].hosts[]` into a `_NodeWords`; `None` if absent.

    A payload with no model rows is still an *answer* (`_NodeWords({})`): the
    difference between "nobody to ask" and "asked, and the fleet lists nothing"
    is exactly the difference between a SKIP and a real check, so the two are
    never folded together.
    """
    if not isinstance(payload, dict):
        return None
    rows = payload.get("models")
    if not isinstance(rows, list):
        return None
    words: Dict[str, Dict[str, Dict[str, Any]]] = {}
    models: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        model = str(row.get("id") or "")
        if not model:
            continue
        host_rows: List[Dict[str, Any]] = []
        for host_row in row.get("hosts") or []:
            if not isinstance(host_row, dict):
                continue
            name = str(host_row.get("host") or "")
            if not name:
                continue
            entry = {
                "type": str(host_row.get("type") or ""),
                "loaded": bool(host_row.get("loaded")),
                "lock": bool(host_row.get("lock")),
                "routable": bool(host_row.get("routable")),
            }
            words.setdefault(name, {})[model] = {
                "type": entry["type"], "loaded": entry["loaded"],
            }
            host_rows.append({"host": name, **entry})
        models[model] = {
            "type": str(row.get("type") or ""),
            "lock": bool(row.get("lock")),
            "routable": bool(row.get("routable")),
            "level": str(row.get("level") or ""),
            "hosts": host_rows,
        }
    return _NodeWords(words, models)


class _DeclaredHost:
    """One configured node as `unpriced_pairs` reads it — the file, plus the node.

    What the operator declared (`hosts[].models`) is what makes a model a pair:
    two enabled nodes naming it. What the file cannot say is a model's *type*,
    so the running fleet is asked once (`_NodeWords`, issue #294) and its answer
    is passed through untouched. With no service, `words` is `None` and
    `model_type` is `""` — "the node did not say", which `is_utility_type` reads
    as not-utility by design; that is why the check SKIPs in that case instead
    of warning about pairs it cannot judge.
    """

    def __init__(self, cfg: HostConfig, words: Optional[_NodeWords] = None) -> None:
        self.cfg = cfg
        self.words = words
        self.resolved_address = cfg.addresses[0] if cfg.addresses else None
        # `loaded=True` for every declared model on purpose: `unpriced_pairs`
        # drops a pair a tour would have to load first (the banner offers only
        # what a tour would do now), and doctor's job is the opposite — keep
        # listing every pair, resident or not, and say which need a load
        # (`_NodeWords.resident`, read beside the list and never as a filter).
        self.models = {model: ModelInfo(id=model, loaded=True)
                       for model in cfg.models}

    def model_type(self, model: str) -> str:
        return "" if self.words is None else self.words.type_of(self.cfg.name, model)


def _pair_price(cfg: Config, overlay: FleetOverlay, host: HostConfig,
                model: str) -> float | None:
    """This pair's prefill price as a start would see it, or `None`.

    Three sources, in the order `_pp_price` reads them: the **runtime overlay**
    (where the tour and the estimator write) — the measured size curve or the
    scalar rate — and then `config.yaml`. Doctor loads
    the configuration with `load_config`, which deliberately does not merge the
    overlay (`Ripple.__init__` does that), so the file has to be read here or the
    check would call every calibrated pair unpriced.
    """
    entry = overlay.load_keys.get(host.name) or {}
    model_entry = (entry.get("models") or {}).get(model) or {}
    own = model_entry.get("pp_tps")
    if own and float(own) > 0:
        return float(own)
    # A measured prefill size curve prices every prompt size (issue #290), so
    # the pair has a price even without the scalar rate.
    curve = model_entry.get("pp_curve")
    if isinstance(curve, dict) and curve:
        try:
            parsed = parse_pp_curve(curve, f"load_keys.{host.name}.models.{model}.pp_curve")
        except ConfigError:  # an invalid curve is not a price
            parsed = {}
        if parsed:
            return float(next(iter(parsed.values())))
    node = entry.get("pp_tps")
    if node and float(node) > 0:
        return float(node)
    return cfg.load_key_rate(host, "pp", model)


def _check_calibration(cfg: Config, overlay: FleetOverlay,
                       words: Optional[_NodeWords] = None) -> Check:
    """Which (node, model) pairs have no prefill price — a WARN (issues #292, #294).

    The offer's own sentence, and the same definition the dashboard banner uses
    (`prefill_tour.unpriced_pairs`): a chat model on two enabled nodes without a
    price is a pair that can move and cannot be priced. A decline silences the
    banner and **not** this line — the pair still has no price, and doctor is the
    place that says so.

    A pair is only a pair if its model is chat work, and *that* is not in the
    configuration: `hosts[].models` names a model and never types it. So the
    type comes from the running fleet (`words`, `/healthz → models[].type`,
    issue #294) and is judged by `utility.is_utility_type` — the classifier the
    dispatcher and the banner use, so the two cannot disagree about what a pair
    is. They may disagree about *residency*, and each says so: the banner offers
    only what a tour would measure now, while this line keeps every pair and
    names the ones that need a load first.

    `SKIP` when the configuration cannot answer it (fewer than two enabled
    nodes, or no model declared on two of them), and when no service is running
    to ask for the types — a WARN that named an embedding as an unpriced chat
    model was the bug (#294). `OK` when every pair is priced; `WARN` otherwise,
    with `CALIBRATION_CONSEQUENCE` quoted verbatim.
    """
    hosts = [_DeclaredHost(host, words) for host in cfg.hosts if host.enabled]
    if len(hosts) < 2:
        return Check("prefill", SKIP,
                     "one enabled node — a move needs a destination, so no pair "
                     "has a price to lose")
    if words is None:
        # No service answered. `model_type` would be "" for every model, and ""
        # is "the node did not say" — not a classification — so every pair would
        # be treated as chat, including the embeddings and rerankers that have
        # no thread to move and no prefill to price. Naming those was the bug;
        # a guess is worse than a sentence that says why doctor cannot answer.
        return Check("prefill", SKIP,
                     "the configuration does not type models, and no service is "
                     "running to ask — a pair is only a pair if its model is "
                     "chat work, and doctor will not guess that about an "
                     "embedding or a reranker")
    if words.untyped:
        # A service answered but typed nothing: `/healthz` carries no model at
        # all (a proxy that has just started has not probed its nodes), or it
        # carries them with an empty `type`. Same missing fact as above, said
        # with the one that differs — and the same refusal to guess.
        return Check("prefill", SKIP,
                     "the configuration does not type models, and the service "
                     "reports no type for any model — `/healthz → models[].type` "
                     "is empty, so doctor cannot tell a chat model from an "
                     "embedding or a reranker")
    priced = lambda host, model: _pair_price(cfg, overlay, host.cfg, model) is not None
    # The pairs that exist, before the decline filter: a declined pair still has
    # no price, and this line is where that stays visible.
    unpriced = unpriced_pairs(hosts, priced=priced)
    if not unpriced:
        if not any(priced(host, model)
                   for host in hosts for model in host.cfg.models):
            # Nothing to price *and* nothing priced: the configuration does not
            # name a model on two nodes, so doctor has no pair to look at. Not a
            # finding — the dashboard reads the real pairs from the nodes.
            return Check("prefill", SKIP,
                         "no model is declared on two enabled nodes — doctor "
                         "cannot read the pairs offline; the dashboard reads "
                         "them from the nodes")
        return Check("prefill", OK,
                     "every (node, model) pair with two providers carries a "
                     "prefill price")
    declined = sorted(f"{pair.host}:{pair.model}" for pair in unpriced
                      if pair.model in overlay.calibration_declined_for(pair.host))
    open_pairs = [pair for pair in unpriced
                  if f"{pair.host}:{pair.model}" not in declined]
    named = ", ".join(f"{pair.host}:{pair.model}" for pair in open_pairs or unpriced)
    reason = (f"no prefill price for {named} — {CALIBRATION_CONSEQUENCE}; "
              f"start the tour with `ripple calibrate --prefill`")
    if declined:
        reason += (f" (declined at the page: {', '.join(declined)} — the banner "
                   f"stays quiet, the price is still missing)")
    # Which of them a tour could not measure as it stands (issue #294): the
    # banner leaves those out because it offers only what a tour would do now,
    # and this line keeps them — with the reason they are not offered, so the
    # two surfaces read as one story instead of two.
    need_load = [pair for pair in open_pairs
                 if words.resident(pair.host, pair.model) is False]
    if need_load:
        reason += (f"; {len(need_load)} of them need a load first "
                   f"({', '.join(f'{p.host}:{p.model}' for p in need_load)}) — a "
                   f"tour never loads a model it was not asked for")
    return Check("prefill", WARN, reason,
                 {"unpriced": [pair.as_dict() for pair in open_pairs],
                  "declined": declined,
                  "need_load": [pair.as_dict() for pair in need_load],
                  "typed_by": "service"})


def _check_utility(cfg: Config, overlay: FleetOverlay,
                   words: Optional[_NodeWords] = None) -> Check:
    """Which utility models have no prefill price — a WARN (issue #300).

    An embedding or reranker is priced in `pp`, and its target share falls
    back to the weights until a pp rate exists. The prefill tour skips every
    utility model by design (`prefill_tour.select_pairs`), so the only author
    that can produce the rate is the estimator — and only after
    `placement.estimator.min_minutes` cold minutes of its traffic.

    The predicate is `prefill_tour.unpriced_utility_pairs`, the same one
    `/healthz → calibration.utility` reads: enabled hosts, the node's own type
    judged by `utility.is_utility_type`, a model on at least two enabled
    hosts, and a host without a price in the same chain as `_pair_price`.

    `SKIP` uses the same two reasons as the `prefill` check: fewer than two
    enabled nodes, or no service / no type to judge a pair with. `OK` when
    every utility pair on two providers carries a price; `WARN` otherwise,
    naming the pairs and the consequence.
    """
    hosts = [_DeclaredHost(host, words) for host in cfg.hosts if host.enabled]
    if len(hosts) < 2:
        return Check("utility", SKIP,
                     "one enabled node — a share needs a second provider, so no "
                     "utility rate is missing")
    if words is None:
        return Check("utility", SKIP,
                     "the configuration does not type models, and no service is "
                     "running to ask — doctor will not guess whether a model is "
                     "a utility one")
    if words.untyped:
        return Check("utility", SKIP,
                     "the configuration does not type models, and the service "
                     "reports no type for any model — `/healthz → models[].type` "
                     "is empty, so doctor cannot tell a chat model from an "
                     "embedding or a reranker")
    priced = lambda host, model: _pair_price(cfg, overlay, host.cfg, model) is not None
    pairs = unpriced_utility_pairs(hosts, priced=priced)
    detail: Dict[str, Any] = {
        "pairs": [pair.as_dict() for pair in pairs],
        "typed_by": "service",
    }
    if not pairs:
        return Check("utility", OK,
                     "every utility model on two enabled nodes carries a "
                     "prefill price", detail)
    minutes = int(cfg.placement.estimator.min_minutes)
    named = ", ".join(f"{pair.host}:{pair.model}" for pair in pairs)
    reason = (
        f"no prefill price for {named} — the share falls back to the weight "
        f"share until the estimator has {minutes} cold minutes of that "
        f"model's traffic (source `estimated`); no tour visits a utility model; "
        f"set a rate with `POST /admin/nodes/<node>/load_keys` (`model`, "
        f"`pp_tps`)")
    return Check("utility", WARN, reason, detail)


# ---------------------------------------------------------------------------
# 2b. Curve (issue #210)
# ---------------------------------------------------------------------------
class _CurveView:
    """One configured node as `seed_report` reads it, without a probe.

    Doctor runs in its own process: there is no live `Fleet`, no `SeriesRing`
    and no thread that could hold a slot. The two facts the inventory needs are
    on disk anyway — which models the operator declared per node
    (`hosts[].models`) and what the curve file measured — so this view supplies
    them and reports every declared model as resident. `in_pool` and
    `identity_ok` are assumed: a node that is down is a `node` finding, and
    doctor already reports it on its own line.
    """

    def __init__(self, cfg: HostConfig, store: CurveStore) -> None:
        self.cfg = cfg
        self.store = store
        self.in_pool = True
        self.identity_ok = True
        self.models = {model: ModelInfo(id=model, loaded=True)
                       for model in cfg.models}

    def model_available(self, model: str) -> bool:
        return model in self.models

    def model_type(self, model: str) -> str:
        # Doctor has no probe: the configuration names models, it does not type
        # them. An empty string is "the node did not say", which
        # `utility.is_utility_type` does not read as utility — the same default
        # the dispatcher uses for a node that labels nothing.
        return ""

    def curve_key(self) -> str:
        return self.cfg.node_id or self.cfg.name

    def curve(self, window_s: Optional[float] = None,
              model: Optional[str] = None) -> Dict[float, float]:
        if model is None:
            return {}
        return {level: point.rate
                for level, point in
                self.store.points(self.curve_key(), model).items()}


def _check_curve(cfg: Config) -> Check:
    """How many levels the curve holds — informational, not a verdict (#218).

    A missing level is no longer a finding: `placement._curve_rate` reads the
    curve as a total, so one measured point prices every concurrency (isotonic
    repair, interpolation between levels, saturation above the highest, clamp
    below the lowest). What is left to report is the inventory, and the one
    thing an operator has to act on is a **damaged file** — `store.error` — which
    costs every node its seed until it is fixed.

    `SKIP` when rebinding is off or a move has no destination (the same reasons
    `_check_rebind` skips); `WARN` only for a damaged file; `OK` otherwise, with
    the level count in the detail.
    """
    rebind = cfg.placement.rebind
    if not rebind.enabled:
        return Check("curve", SKIP,
                     "placement.rebind.enabled is false — no move to price")
    if len([h for h in cfg.hosts if h.enabled]) < 2:
        return Check("curve", SKIP,
                     "one enabled node — a move needs a destination")
    store = CurveStore.load(cfg.placement.curve_file)
    view = SimpleNamespace(hosts=[_CurveView(host, store)
                                  for host in cfg.hosts if host.enabled],
                           curves=store)
    report = seed_report(view, cfg)
    levels = report["levels"]
    if store.error:
        return Check("curve", WARN,
                     "the curve file is damaged — every node is priced from "
                     "interpolation until it is fixed",
                     {"file_error": store.error, "levels": levels})
    if not any(per_model for per_model in levels.values()):
        # No model declared on two nodes (an empty allow-list means "everything
        # the node offers", which doctor cannot know without a probe) — nothing
        # to inventory, and not a finding.
        return Check("curve", SKIP,
                     "no model is declared on two enabled nodes — doctor cannot "
                     "read the curve for them offline")
    total = sum(len(model_levels) for per_model in levels.values()
                for model_levels in per_model.values())
    nodes = sum(1 for per_model in levels.values() if per_model)
    return Check("curve", OK,
                 f"the curve holds {total} measured level(s) across {nodes} "
                 f"node(s) — a missing level is interpolated",
                 {"levels": total, "by_host": levels})


def _check_quiet(cfg: Config) -> Check:
    """Is a measurement window open, and for how much longer (issue #281)?

    Read from the file, not from the running proxy: doctor must answer this
    question on a machine whose proxy is stopped, and it must answer the one
    question that matters after a forgotten window — *how long is left*. `WARN`,
    never `FAIL`: a window is a deliberate state, and a doctor that fails on it
    would turn a measurement into a broken installation. A file that cannot be
    read is a `WARN` too, because that is exactly the state in which the operator
    believes a window is open and it is not.
    """
    path = Path(cfg.placement.quiet_file).expanduser()
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else None
    except (OSError, yaml.YAMLError) as exc:
        return Check("quiet", WARN,
                     f"{path} cannot be read ({type(exc).__name__}) — treated as "
                     f"no window", {"path": str(path)})
    if raw is None:
        return Check("quiet", OK, "no measurement window open", {"path": str(path)})
    if not isinstance(raw, dict):
        return Check("quiet", WARN,
                     f"{path} is not a mapping — treated as no window",
                     {"path": str(path)})
    store = load_quiet(path, max_minutes=cfg.placement.quiet_max_minutes)
    window = store.active()
    if window is None:
        return Check("quiet", OK,
                     f"no measurement window open (the stamp in {path.name} has "
                     f"expired)", {"path": str(path), "until": raw.get("until")})
    detail = {"path": str(path), "until": window.until.isoformat(timespec="seconds"),
              "seconds_left": window.seconds_left(), "keys": list(window.keys),
              "reason": window.reason}
    return Check("quiet", WARN,
                 f"measurement window open for {window.minutes_left():g} more "
                 f"minute(s) — keys {' '.join(window.keys)}"
                 + (f", {window.reason}" if window.reason else ""), detail)


# ---------------------------------------------------------------------------
# 3. Port
# ---------------------------------------------------------------------------
async def _check_port(client: httpx.AsyncClient, url: str,
                      timeout: float) -> Tuple[Check, bool, Optional[Dict[str, Any]]]:
    """Free, serving RIPPLE, or held by someone else.

    Returns the check, whether a RIPPLE answers at `url`, and the `/healthz`
    payload that answered — the later checks (dashboard, completion) need the
    verdict to decide between a real check and a `SKIP`, and the prefill
    check needs the payload's `models[].type` (issue #294). One probe, three
    answers: a second request for the same payload would be a second opinion.
    """
    host, port = _host_port(url)
    base = url.rstrip("/")
    if not _listening(host, port, timeout):
        return Check("port", OK,
                     f"port {port} on {host} is free — RIPPLE can bind it",
                     {"port": port}), False, None

    payload: Optional[Dict[str, Any]] = None
    try:
        response = await client.get(base + "/healthz", timeout=timeout)
        if response.status_code == 200:
            data = response.json()
            if (isinstance(data, dict) and data.get("ok") is True
                    and "hosts" in data and "capabilities" in data):
                payload = data
    except (httpx.HTTPError, ValueError, OSError):
        payload = None

    if payload is not None:
        version = str(payload.get("version") or __version__)
        return Check("port", OK,
                     f"port {port} is already serving RIPPLE {version}",
                     {"port": port, "ripple": True}), True, payload

    owner: Optional[str] = None
    if _is_local(host):
        owner = _port_owner(port)
        who = owner or "a process this tool could not identify"
    else:
        who = "another process on that host"
    return Check("port", FAIL,
                 f"port {port} is held by {who} — RIPPLE cannot bind it",
                 {"port": port, "owner": owner}), False, None


# ---------------------------------------------------------------------------
# 4-6. Nodes: reachable, identity, admin rights
# ---------------------------------------------------------------------------
@dataclass
class NodeProbe:
    """What one configured host answered. `health is None` means unreachable."""

    host: HostConfig
    address: Optional[str] = None
    backend: Optional[Backend] = None
    health: Optional[Health] = None
    error: Optional[str] = None
    node_id: Optional[str] = None
    admin_status: Optional[int] = None
    admin_error: Optional[str] = None
    # Offload metadata and the status rows (#320): the same two answers the
    # host derives `size_uncertain` from. `available` | `absent` | `unavailable`
    # is the host-level state `/healthz` exposes as `offload_metadata`.
    offload_state: Optional[str] = None
    offload_info: Dict[str, Any] = field(default_factory=dict)
    residency: Optional[Dict[str, Any]] = None

    @property
    def reached(self) -> bool:
        return self.health is not None


async def _probe_host(host: HostConfig, client: httpx.AsyncClient,
                timeout: float) -> NodeProbe:
    """Walk the address list in order; the first address that answers wins.

    The order is `hosts.ordered_addresses` — the same one the proxy uses, so the
    address this report calls "the one RIPPLE reaches the node on" is the address
    it really uses (issue #67: the site is derived from that address). The
    identity filter is left out on purpose: doctor wants to *report* a node_id
    mismatch, so an address that answers is the right address even when its
    identity is wrong.
    """
    probe = NodeProbe(host=host)
    if not host.enabled:
        return probe
    for address in ordered_addresses(host.addresses):
        backend = _backend_for(host, address, client, timeout)
        health = await backend.health()
        if health.error is None:
            probe.address, probe.backend, probe.health = address, backend, health
            break
        probe.error = f"{address}: {health.error}"
    if probe.backend is None or probe.address is None:
        return probe

    if isinstance(probe.backend, OmlxBackend):
        probe.node_id = await probe.backend.identity()
        await _probe_admin(probe, client, timeout)
        # The admin offload list and the status rows are what the host derives
        # `size_uncertain` from (#320). Doctor asks the node directly, so the
        # line works before a proxy runs, and keeps the same precedence as
        # `HostRuntime._read_offload_metadata`.
        try:
            metadata = await probe.backend.offload_metadata()
        except (httpx.HTTPError, ValueError, OSError):
            metadata = None
        if metadata is None:
            probe.offload_state = "unavailable"
        else:
            probe.offload_info = metadata
            probe.offload_state = ("available"
                                   if any(info.present for info in metadata.values())
                                   else "absent")
        try:
            probe.residency = await probe.backend.residency()
        except (httpx.HTTPError, ValueError, OSError):
            probe.residency = None
    return probe


async def _probe_admin(probe: NodeProbe, client: httpx.AsyncClient,
                       timeout: float) -> None:
    """Ask one admin route. The status is the answer; the key is never echoed."""
    assert probe.address is not None
    try:
        response = await client.get(probe.address.rstrip("/") + "/admin/api/activity",
                                    headers=_headers(probe.host.api_key),
                                    timeout=timeout)
    except (httpx.HTTPError, OSError) as exc:
        probe.admin_error = f"{type(exc).__name__}: {exc}"
        return
    probe.admin_status = response.status_code


def _sampling_admin_key(cfg: Config, host: HostConfig) -> str:
    """The key the per-host state sampling would use for this host (issue #159).

    Same resolution as `replication.endpoint_for` — the host's own
    `replication.api_key`, otherwise `replication.admin_key` — and deliberately
    *not* the client key this probe used. Doctor can reach `/admin/api/activity`
    with `defaults.api_key`; the sampler cannot, which is exactly the gap the
    admin line has to say out loud instead of reporting `OK`.
    """
    rep = getattr(host, "replication", None)
    return str(getattr(rep, "api_key", "") or cfg.replication.admin_key or "")


def _node_checks(probes: List[NodeProbe], cfg: Config) -> List[Check]:
    """Three groups, in the order of the issue: reach, identity, admin."""
    reach: List[Check] = []
    identity: List[Check] = []
    admin: List[Check] = []

    for probe in probes:
        name = probe.host.name
        if not probe.host.enabled:
            for group, group_name in ((reach, "node"), (identity, "identity"),
                                      (admin, "admin")):
                group.append(Check(group_name, SKIP,
                                   f"{name}: disabled in the config"))
            continue

        # 4. reachable, with the measured latency
        if probe.health is None:
            reach.append(Check("node", FAIL,
                               f"{name}: unreachable — {probe.error or 'no address answered'}",
                               {"host": name, "address": probe.host.addresses[0]}))
        elif probe.health.healthy:
            reach.append(Check("node", OK,
                               f"{name}: {probe.address} answered in "
                               f"{_ms(probe.health.rtt_ms)}",
                               {"host": name, "address": probe.address,
                                "rtt_ms": probe.health.rtt_ms}))
        else:
            reach.append(Check("node", WARN,
                               f"{name}: {probe.address} answered in "
                               f"{_ms(probe.health.rtt_ms)} but reports not healthy",
                               {"host": name, "address": probe.address,
                                "rtt_ms": probe.health.rtt_ms}))

        # 5. the node_id the config believes in
        if probe.health is None:
            identity.append(Check("identity", SKIP,
                                  f"{name}: not checked, node unreachable"))
        elif not isinstance(probe.backend, OmlxBackend):
            identity.append(Check("identity", SKIP,
                                  f"{name}: backend {probe.host.backend} has no "
                                  f"node_id endpoint"))
        elif not probe.host.node_id:
            identity.append(Check("identity", WARN,
                                  f"{name}: no node_id in the config — the address "
                                  f"counts as identity (RB-9)"))
        elif probe.node_id is None:
            identity.append(Check("identity", WARN,
                                  f"{name}: node_id unreadable on {probe.address} — "
                                  f"cannot verify the config"))
        elif probe.node_id == probe.host.node_id:
            identity.append(Check("identity", OK,
                                  f"{name}: node_id {probe.node_id} matches the config",
                                  {"host": name, "node_id": probe.node_id}))
        else:
            identity.append(Check("identity", FAIL,
                                  f"{name}: node reports node_id {probe.node_id}, "
                                  f"the config says {probe.host.node_id}",
                                  {"host": name, "seen": probe.node_id,
                                   "configured": probe.host.node_id}))

        # 6. admin rights — 401/403 is the normal case, not a failure
        if probe.health is None:
            admin.append(Check("admin", SKIP,
                               f"{name}: not checked, node unreachable"))
        elif not isinstance(probe.backend, OmlxBackend):
            admin.append(Check("admin", SKIP,
                               f"{name}: backend {probe.host.backend} has no admin API"))
        elif probe.admin_status is None:
            admin.append(Check("admin", WARN,
                               f"{name}: admin endpoint did not answer "
                               f"({probe.admin_error or 'no response'})"))
        elif probe.admin_status == 200:
            # The probe used the client key, the sampler reads
            # `replication.admin_key`. Saying OK while the curves stay empty is
            # the contradiction this line exists to avoid (issue #159).
            if _sampling_admin_key(cfg, probe.host):
                admin.append(Check("admin", OK,
                                   f"{name}: admin rights (HTTP 200 on /admin/api/activity)"))
            else:
                admin.append(Check(
                    "admin", WARN,
                    f"{name}: admin rights (HTTP 200 on /admin/api/activity) with the "
                    f"client key, but the per-host state sampling reads "
                    f"replication.admin_key, which is unset — the state curves stay "
                    f"empty; set it to the same oMLX key",
                    {"host": name, "sampling_admin_key": False}))
        elif probe.admin_status in (401, 403):
            admin.append(Check("admin", WARN,
                               f"{name}: read-only, no admin rights "
                               f"(HTTP {probe.admin_status}) — set hosts[].api_key "
                               f"to oMLX's own key for admin features"))
        else:
            admin.append(Check("admin", WARN,
                               f"{name}: /admin/api/activity answered HTTP "
                               f"{probe.admin_status}"))
    return reach + identity + admin


# ---------------------------------------------------------------------------
# 6b. Offload metadata and size uncertainty (issue #320)
# ---------------------------------------------------------------------------
def _offload_checks(probes: List[NodeProbe]) -> List[Check]:
    """Offload metadata readability and `size_uncertain` — two WARNs (#320).

    A host whose admin model list (`GET /admin/api/models`) cannot be read
    has `offload_state == "unavailable"`: offload metadata is unknown, and
    the way out is the same oMLX admin key the `admin` line names
    (`hosts[].api_key`). A model whose offload is active without a published
    byte figure reads `size_uncertain`: the full checkpoint estimate is what
    the forecast uses, and oMLX publishes no offloaded size for it
    (jundot/omlx#6669).

    The values come from the node itself (the same two answers the host
    derives them from), so these lines work before a proxy is running.
    `SKIP` when a node is disabled, unreachable, a foreign backend, or its
    model status is unreadable; `OK` otherwise.
    """
    offload: List[Check] = []
    resident: List[Check] = []
    for probe in probes:
        name = probe.host.name
        if not probe.host.enabled:
            offload.append(Check("offload", SKIP, f"{name}: disabled in the config"))
            resident.append(Check("resident", SKIP, f"{name}: disabled in the config"))
            continue
        if probe.health is None:
            offload.append(Check("offload", SKIP,
                                 f"{name}: not checked, node unreachable"))
            resident.append(Check("resident", SKIP,
                                  f"{name}: not checked, node unreachable"))
            continue
        if not isinstance(probe.backend, OmlxBackend):
            offload.append(Check("offload", SKIP,
                                 f"{name}: backend {probe.host.backend} has no admin API"))
            resident.append(Check("resident", SKIP,
                                  f"{name}: backend {probe.host.backend} has no model status"))
            continue

        if probe.offload_state == "unavailable":
            offload.append(Check(
                "offload", WARN,
                f"{name}: offload metadata unknown — GET /admin/api/models is "
                f"unreadable (401, 404 or timeout); set hosts[].api_key to "
                f"oMLX's own key for admin features",
                {"host": name, "offload_metadata": "unavailable"}))
        elif probe.offload_state == "available":
            offload.append(Check(
                "offload", OK,
                f"{name}: offload metadata read (offload fields present)",
                {"host": name, "offload_metadata": "available"}))
        else:
            offload.append(Check(
                "offload", OK,
                f"{name}: offload metadata absent — the admin list carries no "
                f"offload fields (older oMLX)",
                {"host": name, "offload_metadata": probe.offload_state or "unavailable"}))

        if probe.residency is None:
            resident.append(Check(
                "resident", SKIP,
                f"{name}: model status unreadable — size_uncertain cannot be derived"))
            continue
        uncertain = []
        for model, info in probe.residency.items():
            offload_info = probe.offload_info.get(model)
            if info.source_model_id:
                offload_info = probe.offload_info.get(info.source_model_id, offload_info)
            estimate = derive_resident_size(info, offload_info)
            if estimate.uncertain:
                uncertain.append((model, info.estimated_size))
        if not uncertain:
            resident.append(Check(
                "resident", OK,
                f"{name}: no model runs offload without a published size",
                {"host": name}))
            continue
        for model, estimated in uncertain:
            amount = (f"{estimated / 1e9:.1f} GB"
                      if isinstance(estimated, (int, float)) else "an unknown size")
            resident.append(Check(
                "resident", WARN,
                f"{name}: {model} — oMLX publishes no offloaded size for it "
                f"(jundot/omlx#6669); the full estimate {amount} is used",
                {"host": name, "model": model, "estimated_size": estimated,
                 "size_uncertain": True}))
    return offload + resident


# ---------------------------------------------------------------------------
# 7. The declared site against the address that answers (issue #67)
# ---------------------------------------------------------------------------
def _site_checks(cfg: Config, probes: List[NodeProbe]) -> List[Check]:
    """Is each node where the configuration says it is?

    The claim is `hosts[].site`; the fact is the address that actually answered
    (`probe.address`, the same address the proxy would use). Three answers, and
    they are different things:

    * the address is inside the declared site's networks — OK, and the line says
      which network confirmed it;
    * the address is inside *another* site's networks — one WARN naming both
      sites. This is the case of the M5 that declares `SA` and is reached over
      `198.51.100.49`, which belongs to the site-b site;
    * the address is in no network at all — one WARN naming the site and its
      networks. The claim is not contradicted, it is unconfirmed, and the
      operator usually forgot a network.

    And one case that is not a comparison at all (issue #76): a node reached over
    loopback is *this* machine. Loopback is in no site's networks — and putting
    it there would make every site contain every machine — so the line is `SKIP`
    and it says that, whether or not a `site:` was declared. Reporting `OK` here
    would claim a check that compared nothing; reporting `WARN` would blame the
    operator for the normal single-machine install that `ripple init` writes.

    Nothing here touches placement: the site is a location, not a routing rule
    (issue #67 point 5).
    """
    if not cfg.sites and not any(p.host.site for p in probes):
        return [Check("site", SKIP,
                      "no site declared — nothing to check (a site is a name plus "
                      "the networks it contains)")]

    checks: List[Check] = []
    for probe in probes:
        host = probe.host
        name = host.name
        declared = cfg.site_of(host)
        if host.site and declared is None:
            checks.append(Check("site", WARN,
                                f"{name}: site {host.site!r} is not defined under "
                                f"'sites' — the declaration cannot be checked",
                                {"host": name, "site": host.site}))
            continue
        if declared is None:
            if is_local_address(probe.address):
                checks.append(Check("site", SKIP,
                                    f"{name}: reached over loopback "
                                    f"({probe.address}) — this machine; a site "
                                    f"names networks and loopback is in none, so "
                                    f"nothing was compared",
                                    {"host": name, "address": probe.address,
                                     "local": True}))
            else:
                checks.append(Check("site", SKIP, f"{name}: no site declared"))
            continue
        if probe.address is None:
            checks.append(Check("site", SKIP,
                                f"{name}: not checked, node unreachable"))
            continue
        if is_local_address(probe.address):
            # Not contradicted, only unconfirmable — and the normal single-machine
            # install, so a WARN would be blaming the operator (issue #76).
            checks.append(Check("site", SKIP,
                                f"{name}: declares site {declared.label} "
                                f"({declared.id}), but is reached over loopback "
                                f"({probe.address}) — this machine; loopback is in "
                                f"no network, so the claim stays unconfirmed",
                                {"host": name, "address": probe.address,
                                 "declared": declared.id, "local": True}))
            continue
        derived = cfg.site_for_address(probe.address)
        if derived is None:
            checks.append(Check("site", WARN,
                                f"{name}: declares site {declared.label} "
                                f"({declared.id}), but {probe.address} is in none of "
                                f"its networks ({network_summary(declared)})",
                                {"host": name, "address": probe.address,
                                 "declared": declared.id, "derived": None}))
        elif derived.id == declared.id:
            checks.append(Check("site", OK,
                                f"{name}: {probe.address} is in {declared.label} "
                                f"({declared.id}), as declared",
                                {"host": name, "address": probe.address,
                                 "declared": declared.id, "derived": derived.id}))
        else:
            checks.append(Check("site", WARN,
                                f"{name}: declares site {declared.label} "
                                f"({declared.id}), but {probe.address} is reached in "
                                f"{derived.label} ({derived.id}) — the node is not "
                                f"where the configuration says",
                                {"host": name, "address": probe.address,
                                 "declared": declared.id, "derived": derived.id}))
    return checks


# ---------------------------------------------------------------------------
# 8. Key store
# ---------------------------------------------------------------------------
def _check_keys(cfg: Config) -> Tuple[Check, Optional[KeyStore]]:
    """Exists, mode 0600, parses through the real `KeyStore`, admin key set.

    Missing file: WARN when auth is on (every client is refused until a key
    exists), OK when auth is off (nothing needs a store). Corrupt file: FAIL —
    the proxy itself refuses to start on it. No admin key: WARN, the `/admin`
    routes are simply locked.
    """
    path = Path(cfg.auth.keys_file).expanduser()
    label = str(path)

    if path.exists() and not path.is_file():
        return Check("keys", FAIL, f"{label} — not a regular file",
                     {"path": label}), None
    try:
        store = KeyStore(path, cfg.auth.admin_key)
    except KeyStoreError as exc:
        return Check("keys", FAIL, str(exc), {"path": label}), None

    if not path.exists():
        admin = ("admin key set" if store.admin_key_set
                 else "no admin key either (/admin stays locked)")
        if cfg.auth.enabled:
            return Check("keys", WARN,
                         f"{label} — missing; every client key is refused until "
                         f"one is created, {admin}", {"path": label}), store
        return Check("keys", OK,
                     f"{label} — missing, but auth is off (no key store needed), "
                     f"{admin}", {"path": label}), store

    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except OSError as exc:
        return Check("keys", WARN, f"{label} — mode unreadable ({exc})",
                     {"path": label}), store

    keys = len(store.keys)
    parts = [f"{label} — {keys} key(s)", f"mode {mode:04o}"]
    status = OK
    if store.admin_key_set:
        parts.append("admin key set")
    else:
        status = WARN
        parts.append("no admin key (/admin stays locked)")
    reason = ", ".join(parts)
    if mode != 0o600:
        status = WARN
        reason += f" — should be 0600: chmod 600 {label}"
    return Check("keys", status, reason,
                 {"path": label, "mode": f"{mode:04o}", "keys": keys,
                  "admin_key": store.admin_key_set}), store


# ---------------------------------------------------------------------------
# 9. Dashboard
# ---------------------------------------------------------------------------
async def _check_dashboard(client: httpx.AsyncClient, url: str, serving: bool,
                           timeout: float) -> Check:
    base = url.rstrip("/")
    if not serving:
        return Check("dashboard", SKIP, f"no RIPPLE on {base} — skipped")
    try:
        health = await client.get(base + "/healthz", timeout=timeout)
    except (httpx.HTTPError, OSError) as exc:
        return Check("dashboard", FAIL,
                     f"{base}/healthz did not answer ({type(exc).__name__}: {exc})")
    if health.status_code != 200:
        return Check("dashboard", FAIL,
                     f"{base}/healthz answered HTTP {health.status_code}")
    try:
        payload = health.json()
    except ValueError:
        return Check("dashboard", FAIL,
                     f"{base}/healthz answered 200 but not JSON — this is not RIPPLE")
    if (not isinstance(payload, dict) or "hosts" not in payload
            or "capabilities" not in payload):
        return Check("dashboard", FAIL,
                     f"{base}/healthz is not RIPPLE's payload "
                     f"(no hosts/capabilities)")

    try:
        page = await client.get(base + "/", timeout=timeout)
    except (httpx.HTTPError, OSError) as exc:
        return Check("dashboard", FAIL,
                     f"{base}/ did not answer ({type(exc).__name__}: {exc})")
    if page.status_code != 200:
        return Check("dashboard", FAIL,
                     f"{base}/ answered HTTP {page.status_code}")
    html = page.text or ""
    if "<html" not in html.lower() or "ripple" not in html.lower():
        return Check("dashboard", FAIL,
                     f"{base}/ answered 200 but not the dashboard page "
                     f"({len(html)} bytes)")
    hosts = [h for h in (payload.get("hosts") or []) if isinstance(h, dict)]
    healthy = sum(1 for h in hosts if h.get("status") == "healthy")
    return Check("dashboard", OK,
                 f"{base}: /healthz 200, dashboard page {len(html) / 1024:.1f} kB, "
                 f"{healthy}/{len(hosts)} node(s) healthy",
                 {"bytes": len(html), "hosts": len(hosts), "healthy": healthy})


# ---------------------------------------------------------------------------
# 10. A real completion
# ---------------------------------------------------------------------------
def _client_token(cfg: Optional[Config], store: Optional[KeyStore]) -> str:
    """The first enabled client key, so doctor can call an auth-protected proxy.

    Used, never printed: it travels in one request header and is not part of
    the report, the JSON or any log line (FA-15).
    """
    if cfg is None or store is None or not cfg.auth.enabled:
        return ""
    for key in store.keys:
        if key.enabled:
            return key.key
    return ""


# The completion probe: one word asked for, the word required back (issue #82).
#
# `max_tokens` is measured, not rounded. Against the live fleet's reasoning
# model (DeepSeek-V4.1-Flash) a five-token budget went entirely into the
# reasoning channel — `content: ""`, `finish_reason: "length"`, 26-43
# characters of reasoning — and the same held at 6, 8 and 10 tokens (0 of 3
# runs visible at each). At 12 one run of three produced the word; from 16 on
# every run did. 16 is where the text starts appearing; 64 is where it keeps
# appearing: 43 runs of 43 returned `ok`, using 9-26 completion tokens and
# stopping by itself. 32 was enough in 18 of 19 — that one empty answer is why
# the probe does not sit at "twice the worst case": a false finding at every
# start costs more than 48 tokens nobody spends, because a model that stops
# early never uses the budget (a non-reasoning model, Qwen3.5-9B, answers `ok`
# in one token at 5 or at 64).
_PROBE_PROMPT = "Reply with the single word ok."
_PROBE_WORD = "ok"
_PROBE_MAX_TOKENS = 64


def _choose_probe_model(models: List[str],
                        words: Optional[_NodeWords]) -> Tuple[Optional[str], str, str]:
    """Which model the completion probe should ask — issue #301.

    `/v1/models` is sorted and lists everything a healthy node offers and the
    policy permits, cold loads included; its first entry is not a model anyone
    asked for. The probe is an end-to-end proof of a *chat completion*, so it
    picks from what `/healthz` says about the fleet, in this order:

    (a) a chat model some node holds now (`routable`) — the probe costs no load;
    (b) else a chat model that is `locked` and not `blocked` — its load is
        wanted anyway, and the lock is the operator's own promise that it
        belongs;
    (c) else the first chat model `/v1/models` names that is not `blocked`;
    (d) no chat model at all (an embeddings/reranker-only fleet), or every chat
        model is `blocked` by the memory guard — `(None, status, reason)` says
        so in the check's own words instead of reporting an unrelated 503.

    Utility models (embedding, reranker) are never candidates: the probe sends a
    chat completion and `utility.is_utility_type` is the classifier the
    dispatcher uses. With no `/healthz` answer (`words is None`) the old
    behaviour is kept: the first model `/v1/models` names.

    Returns `(model, "", "")` to probe, or `(None, status, reason)` to stop.
    """
    if words is None:
        return models[0], "", ""
    chat = [m for m in models if not is_utility_type(words.model_type(m))]
    if not chat:
        return (None, FAIL,
                "no chat model — the fleet offers only utility models "
                "(embedding or reranker), so nothing can answer a chat "
                "completion probe")
    for pick in (lambda m: words.model_routable(m),
                 lambda m: words.model_locked(m) and not words.model_blocked(m)):
        chosen = [m for m in chat if pick(m)]
        if chosen:
            return chosen[0], "", ""
    loadable = [m for m in chat if not words.model_blocked(m)]
    if loadable:
        return loadable[0], "", ""
    return (None, SKIP,
            "no chat model is routable and none can be loaded — every node "
            "refuses the load (the memory is held by a locked model or the "
            "ceiling is full); nothing was probed")


async def _check_completion(client: httpx.AsyncClient, url: str,
                            cfg: Optional[Config], store: Optional[KeyStore],
                            serving: bool, timeout: float,
                            words: Optional[_NodeWords] = None) -> Check:
    """Send one chat completion through the proxy as an end-to-end proof.

    The model is chosen by `_choose_probe_model` (issue #301): a routable chat
    model first, so the probe costs no load; a locked one next; never a utility
    model; and never an unrelated 503 for a cold model nobody asked for.
    """
    base = url.rstrip("/")
    if not serving:
        return Check("completion", SKIP, f"no RIPPLE on {base} — skipped")
    headers = _headers(_client_token(cfg, store))

    try:
        listing = await client.get(base + "/v1/models", headers=headers,
                                   timeout=timeout)
    except (httpx.HTTPError, OSError) as exc:
        return Check("completion", FAIL,
                     f"/v1/models did not answer ({type(exc).__name__}: {exc})")
    if listing.status_code == 401:
        return Check("completion", FAIL,
                     "HTTP 401 on /v1/models — auth is on and no usable client "
                     "key was found")
    if listing.status_code != 200:
        return Check("completion", FAIL,
                     f"/v1/models answered HTTP {listing.status_code}")
    try:
        payload = listing.json()
    except ValueError:
        return Check("completion", FAIL, "/v1/models answered 200 but not JSON")
    models = [str(m["id"]) for m in (payload.get("data") or [])
              if isinstance(m, dict) and m.get("id")]
    if not models:
        return Check("completion", FAIL,
                     "no routable model — no configured node offers one")

    model, stop_status, stop_reason = _choose_probe_model(models, words)
    if model is None:
        return Check("completion", stop_status, stop_reason)
    body = {"model": model,
            "messages": [{"role": "user", "content": _PROBE_PROMPT}],
            "max_tokens": _PROBE_MAX_TOKENS}
    started = time.perf_counter()
    try:
        response = await client.post(base + "/v1/chat/completions", json=body,
                                     headers=headers, timeout=timeout)
    except httpx.TimeoutException:
        return Check("completion", FAIL,
                     f"{model}: no answer within {timeout:g} s — the node may "
                     f"still be loading it")
    except (httpx.HTTPError, OSError) as exc:
        return Check("completion", FAIL,
                     f"{model}: request failed ({type(exc).__name__}: {exc})")
    elapsed = (time.perf_counter() - started) * 1000.0
    if response.status_code != 200:
        return Check("completion", FAIL,
                     f"{model}: HTTP {response.status_code} — {_short(response)}")
    try:
        completed = response.json()
    except ValueError:
        completed = None
    if not isinstance(completed, dict) or not completed.get("choices"):
        return Check("completion", FAIL,
                     f"{model}: HTTP 200 but no choices in the answer")
    host = response.headers.get("x-ripple-host") or ""
    # Read the answer, not just its envelope (issue #82): a node that returns
    # `choices` with an empty message is the failure the cold start hit, and it
    # looks exactly like a healthy node to a check that only counts choices.
    choice = completed["choices"][0]
    choice = choice if isinstance(choice, dict) else {}
    message = choice.get("message") or {}
    raw = message.get("content")
    text = raw.strip() if isinstance(raw, str) else ""
    finish = str(choice.get("finish_reason") or "")
    detail = {"model": model, "ms": round(elapsed, 1), "host": host,
              "finish_reason": finish, "content_chars": len(text)}
    if not text:
        if finish == "length":
            return Check("completion", FAIL,
                         f"{model}: the node answers, but the answer is empty — "
                         f"a reasoning model spent the whole "
                         f"{_PROBE_MAX_TOKENS}-token budget on its reasoning "
                         f"channel; raise max_tokens or clients see empty "
                         f"replies", detail)
        return Check("completion", FAIL,
                     f"{model}: the node answers with an empty message "
                     f"(finish_reason {finish or 'missing'})", detail)
    reason = f"{model} answered in {elapsed:.0f} ms" + (f" via {host}" if host else "")
    if _PROBE_WORD not in text.lower():
        # Text came back, so the node serves — it just did not answer the probe.
        return Check("completion", WARN,
                     f"{reason} — but not with {_PROBE_WORD!r}: {text[:40]!r}",
                     detail)
    return Check("completion", OK, f"{reason} ({text[:20]!r})", detail)


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------
DEFAULT_URL = "http://127.0.0.1:8010"


def _proxy_url(cfg: Optional[Config]) -> str:
    """The proxy to check when `--url` was not given: the one this config starts.

    The port the proxy binds is `cfg.listen_port`, so an installation on 8013
    must not be probed on 8010 — the fixed default belongs to `Config`'s own
    default, not to doctor. A config that cannot be loaded has no port to read:
    fall back to the default so the remaining checks still run and the config
    line reports the failure.
    """
    if cfg is None:
        return DEFAULT_URL
    return f"http://127.0.0.1:{cfg.listen_port}"


async def diagnose(config_path: str, url: Optional[str],
                   timeout: float) -> Report:
    config_check, cfg = _check_config(config_path)
    # `--url` wins; without it the URL is derived from the configuration, so
    # the `proxy:` line names the instance that was actually checked.
    effective_url = url if url is not None else _proxy_url(cfg)

    report = Report(config_path=config_path, url=effective_url)
    report.add(_check_python())
    report.add(config_check)

    async with httpx.AsyncClient(timeout=timeout) as client:
        # The port line is asked first and *added* at its pinned position, after
        # the configuration lines: the order of the report is a contract
        # (`test_json_report_is_machine_readable`), and its answer is needed
        # before them — `serving` decides whether the model types exist to be
        # read (issue #294) and whether the proxy checks can run at all. Its own
        # client, so the report's order does not force one giant block around
        # the configuration lines; the probe block below opens the one that
        # carries the rest.
        port_check, serving, health = await _check_port(client, effective_url, timeout)
        # What each node calls each model (issue #294): a type exists only at the
        # node (`/healthz → models[].type`), and the prefill line is the one
        # configuration check that cannot be answered without it. No payload is
        # `None`, which that check answers with a SKIP and its reason — never a
        # failure of its own, and never a guess.
        words = _node_words(health) if serving else None

    if cfg is not None:
        # Each empty `${VAR}` as its own line (issue #153) — before the probes,
        # so "the variable is empty" is read before their 401.
        for check in _env_checks(cfg):
            report.add(check)
        # Configuration-derived, no probe needed (issue #81): does anything in
        # this fleet give a move a price at all?
        report.add(_check_rebind(cfg))
        # …and does the measured curve carry the levels that price is read at
        # (issue #210)? Right after `rebind`: the two answer one question.
        report.add(_check_curve(cfg))
        # …and does every pair that can move carry a prefill price at all
        # (issue #292)? A pair without one is the offer the dashboard makes, and
        # a declined offer still has no price — this line keeps saying so.
        overlay = load_overlay(cfg.fleet.file)
        report.add(_check_calibration(cfg, overlay, words))
        # …and do utility models (embeddings, rerankers) have a pp price
        # (issue #300)? No tour visits them, so the estimator is the only
        # author until cold minutes of their traffic exist — say so.
        report.add(_check_utility(cfg, overlay, words))
        # …and is a measurement window open right now (issue #281)? A window is
        # the state that outlives the process which set it, so the tool an
        # operator already runs is where a forgotten one has to show up.
        report.add(_check_quiet(cfg))
        # …and would this file be safe to share? (issue #179)
        report.add(_check_secrets(cfg))
        # …and does this file give the default-deny guard a seed at all (issue
        # #257)? A node without `hosts[].models` permits everything it offers.
        report.add(_check_seed(cfg))
        # …and does the store contradict that seed? The store wins per pair, so a
        # disagreement is invisible in either file alone.
        report.add(_check_policy_seed(cfg))
        # …and does the installed job still carry a key it no longer needs? (#185)
        report.add(_check_plist(config_path))

    report.add(port_check)
    async with httpx.AsyncClient(timeout=timeout) as client:
        store: Optional[KeyStore] = None
        if cfg is not None:
            # Concurrently: one dead node must not add its timeout to the next.
            probes = await asyncio.gather(*[_probe_host(host, client, timeout)
                                            for host in cfg.hosts])
            for check in _node_checks(list(probes), cfg):
                report.add(check)
            # Offload metadata and `size_uncertain` (issue #320), after the
            # admin line they depend on and before the site check.
            for check in _offload_checks(list(probes)):
                report.add(check)
            # The declared site against the address that actually answered
            # (issue #67) — after the probes, because the address is their fact.
            for check in _site_checks(cfg, list(probes)):
                report.add(check)
            keys_check, store = _check_keys(cfg)
            report.add(keys_check)
        else:
            report.add(Check("rebind", SKIP,
                             "no configuration — nothing to price"))
            report.add(Check("curve", SKIP,
                             "no configuration — nothing to calibrate"))
            report.add(Check("prefill", SKIP,
                             "no configuration — no pair to price"))
            report.add(Check("utility", SKIP,
                             "no configuration — no pair to price"))
            report.add(Check("quiet", SKIP,
                             "no configuration — no window file to read"))
            report.add(Check("node", SKIP, "no configuration — nothing to probe"))
            report.add(Check("identity", SKIP,
                             "no configuration — nothing to verify"))
            report.add(Check("admin", SKIP, "no configuration — nothing to ask"))
            report.add(Check("offload", SKIP, "no configuration — nothing to ask"))
            report.add(Check("resident", SKIP, "no configuration — nothing to ask"))
            report.add(Check("site", SKIP,
                             "no configuration — no declared site to check"))
            report.add(Check("keys", SKIP, "no configuration — no key store path"))

        report.add(await _check_dashboard(client, effective_url, serving, timeout))
        report.add(await _check_completion(client, effective_url, cfg, store,
                                           serving, timeout, words))
    return report


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ripple doctor",
        description="Check an installation of RIPPLE: one line per check, exit 0 "
                    "when nothing is FAIL.")
    parser.add_argument("-c", "--config", default=default_config_path(),
                        help="path to the YAML configuration (default: config.yaml)")
    parser.add_argument("--url", default=None,
                        help="base URL of the running proxy "
                             "(default: http://127.0.0.1:<listen_port> from "
                             "the configuration)")
    parser.add_argument("--json", action="store_true",
                        help="print the report as JSON instead of lines")
    parser.add_argument("--timeout", type=float, default=10.0,
                        help="seconds per network check (default: 10)")
    args = parser.parse_args(argv)

    report = asyncio.run(diagnose(args.config, args.url, args.timeout))
    if args.json:
        print(json.dumps(report.as_dict(), indent=2))
    else:
        print(render(report))
    return report.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
