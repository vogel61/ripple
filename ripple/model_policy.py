"""Operator-declared model policy — one state per (host, model), four values.

One decision, and none of them touches oMLX: no model is loaded, unloaded or
patched, RIPPLE only stops using it.

* ``in_service`` — permitted and offered: RIPPLE dispatches this model to this
  host and ``/v1/models`` lists it.
* ``disabled`` — RIPPLE does not dispatch this model to this host any more. The
  model stays in ``/v1/models`` as long as another host offers it, so a client
  that has it in its list keeps working; the request simply lands on the other
  machine.
* ``hidden`` — the model is not offered to clients at all: it disappears from
  ``/v1/models`` once **every** host that lists it hides it. Hermes and opencode
  then lose it from their own list, which is exactly what "do not offer it to
  clients" means — and why the dashboard has to ask before it sets one.
* ``unlisted`` — **not permitted**: neither dispatched nor offered. This is the
  state of every model the operator did not approve, and it is the default for a
  model a seeded node has never been told about.

``permitted == (state == in_service)`` — one mechanism, not two ANDed (issue
#257). ``disabled``, ``hidden`` and ``unlisted`` all stop the dispatch; only
``hidden`` and ``unlisted`` also stop the listing.

Where the state comes from is decided in exactly one place,
``HostRuntime.model_policy_state()``: a rule in this store wins, otherwise the
seed decides (`config.yaml → hosts.<n>.models` names the model → ``in_service``,
does not name it → ``unlisted``). A node **without** a seed (an empty list)
leaves everything it offers in service — that is what the list has always meant
— and `ripple doctor` warns about it, because such a node approves a model
nobody wrote down.

``LEVELS`` is the *policy* level set. It is **not** the routing ladder
`/healthz → models[].level` reports (`cold`, `blocked`, `resilient`, …), which
is a different question about copies of a model across the fleet; see
`docs/routing-state.md`.

**The lock** (issue #21) is a third operator decision, and it is a different
kind: the four states above decide where a model may be *routed*, the lock
decides whether it may be *unloaded*. It is keyed by the model alone, not by
(host, model): what the operator wants to protect is the availability of that
model wherever it is resident, and a per-host flag would be blind to the eviction
that a *request for another model* causes on exactly the host that holds it. So
one lock protects the model on every node it is loaded on, and every path that
empties a node (a dispatch that would evict, a calibration run, a replication
job) refuses while it is in force.

The state is **persisted** (``~/.ripple/models.yaml``, the maintenance store's
pattern). A model switched off for a reason — a broken quantisation, a licence
question, a machine that must not carry it — must not come back because a deploy
restarted RIPPLE. The same holds for the lock: a restart is not an operator
decision to release it. Only the operator endpoints write it; the balancer only
reads, so nothing here can appear on disk behind the operator's back.

**The `allow:` section is migration input and nothing else.** #256 made the
allow-list a second, runtime-editable door next to this store; #257 collapsed the
two into the four states above, because two controls with the same effect are one
too many. An old file still carries ``allow:`` — ``load()`` parses it,
``migrate_allow_section()`` turns it into rules once at start-up, and ``save()``
never writes it again. No routing decision reads it.
"""
from __future__ import annotations

import logging
import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

import yaml

log = logging.getLogger("ripple.model_policy")

VERSION = 1
DEFAULT_FILE = "~/.ripple/models.yaml"

# The four states one (host, model) pair can be in (issue #257). The order is
# the one the admin endpoint and the page offer: in service first, then the three
# ways of saying no, weakest first.
LEVELS = ("in_service", "disabled", "hidden", "unlisted")

# Which states stop the dispatch, and which also keep the model out of
# `/v1/models`. Two tuples rather than two predicates, because both questions are
# asked about a *state* — `Rule` and `HostRuntime.model_policy_state()` — and a
# state this module does not know must never read as "permitted".
BLOCKING_LEVELS = ("disabled", "hidden", "unlisted")
HIDING_LEVELS = ("hidden", "unlisted")


def _now() -> datetime:
    return datetime.now().astimezone()


def _parse(text: Any) -> datetime | None:
    if not isinstance(text, str) or not text:
        return None
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    return stamp if stamp.tzinfo else stamp.astimezone()


@dataclass
class Rule:
    """One (host, model) pair and what the operator decided about it."""

    host: str
    model: str
    level: str
    since: datetime = field(default_factory=_now)
    by: str = "operator"
    note: str = ""

    @property
    def blocks_dispatch(self) -> bool:
        """Do the three "no" states stop the dispatch? (`in_service` does not)"""
        return self.level in BLOCKING_LEVELS

    @property
    def hides(self) -> bool:
        """Is the model kept out of `/v1/models` — `hidden` and `unlisted`?"""
        return self.level in HIDING_LEVELS

    def to_dict(self) -> dict[str, Any]:
        return {
            "host": self.host,
            "model": self.model,
            "level": self.level,
            "since": self.since.isoformat(timespec="seconds"),
            "by": self.by,
            "note": self.note,
        }


@dataclass
class Lock:
    """One model the operator wants to stay resident, and why (issue #21).

    Keyed by the model id alone: the lock is about the model's availability, not
    about a machine. `note` is what the operator typed, and it is the text the
    dashboard and `/healthz` show next to the padlock.
    """

    model: str
    since: datetime = field(default_factory=_now)
    by: str = "operator"
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "since": self.since.isoformat(timespec="seconds"),
            "by": self.by,
            "note": self.note,
        }


@dataclass
class AllowList:
    """A legacy ``allow:`` entry — **migration input only** (issue #257).

    #256 wrote one of these per node: the runtime door of the old capability
    question. The four states replaced it, so nothing routes on this any more.
    It exists for two reasons and no third: an old file has to parse, and
    ``migrate_allow_section()`` has to read what was in force before it turns
    that into ``in_service``/``unlisted`` rules. ``save()`` never writes it.

    *Presence* of the entry meant "in force", never the length of the list — an
    empty ``models`` list was the statement "this node carries nothing". The
    migration keeps that distinction: an empty list produces no ``in_service``
    rules at all.
    """

    host: str
    models: list[str] = field(default_factory=list)
    since: datetime = field(default_factory=_now)
    by: str = "operator"


def _clean_models(models: Any) -> list[str]:
    """The list an operator meant: strings, no blanks, no duplicates.

    Order is the operator's and is kept — it is the order the endpoints answer
    with and the order the page shows, and sorting it would be a second opinion
    about a list that is only ever a set. Duplicates would be invisible
    everywhere except in the answer, so they are dropped here once.
    """
    if models is None:
        return []
    if isinstance(models, str):
        models = [models]
    out: list[str] = []
    for model in models:
        text = str(model).strip()
        if text and text not in out:
            out.append(text)
    return out


class ModelPolicy:
    """The rules, keyed by (host name, model id), and the locks by model id.

    Host **names** and model ids are what the operator sees in the dashboard and
    what the admin endpoints take — the same choice the maintenance store makes,
    and for the same reason: a rename is exactly when the rule has to be looked
    at again. The lock has no host in its key, because it is about the model.
    """

    def __init__(self, path: str | Path | None = None,
                 rules: dict[tuple[str, str], Rule] | None = None,
                 locks: dict[str, Lock] | None = None,
                 allow: dict[str, "AllowList"] | None = None) -> None:
        self.path = Path(path).expanduser() if path else None
        self.rules: dict[tuple[str, str], Rule] = dict(rules or {})
        self.locks: dict[str, Lock] = dict(locks or {})
        self.allow: dict[str, AllowList] = dict(allow or {})

    # -- reads -------------------------------------------------------------
    def rule(self, host: str, model: str) -> Rule | None:
        return self.rules.get((host, model))

    def level(self, host: str, model: str) -> str | None:
        rule = self.rule(host, model)
        return rule.level if rule is not None else None

    def blocks(self, host: str, model: str) -> bool:
        """Does a **stored rule** stop the dispatch of `model` to `host`?

        Only the store is asked: a pair with no rule is decided by the seed, and
        that answer lives in `HostRuntime.model_policy_state()` — the one
        decision point (issue #257). This method is the store's half of it.
        """
        rule = self.rule(host, model)
        return rule is not None and rule.blocks_dispatch

    def hides(self, host: str, model: str) -> bool:
        """Does a **stored rule** keep `model` out of `/v1/models` for this host?

        `hidden` and `unlisted` do; the seed's answer is again
        `HostRuntime.model_policy_state()`'s to give.
        """
        rule = self.rule(host, model)
        return rule is not None and rule.hides

    def for_host(self, host: str) -> dict[str, Rule]:
        return {model: rule for (name, model), rule in self.rules.items()
                if name == host}

    # -- reads: the lock (issue #21) ---------------------------------------
    def lock(self, model: str) -> Lock | None:
        return self.locks.get(str(model))

    def locked(self, model: str) -> bool:
        """Is `model` protected from being unloaded?"""
        return str(model) in self.locks

    def locked_models(self) -> list[str]:
        """Every locked model id, sorted — the shape the endpoints report."""
        return sorted(self.locks)

    # -- reads: the legacy allow section (migration only, issue #257) ------
    def allow_list(self, host: str) -> list[str] | None:
        """The legacy runtime list for `host`, or None — **migration input only**.

        Nothing routes on this: the answer to "may this host carry the model" is
        `HostRuntime.model_policy_state()`. The method survives so an old file
        parses and `migrate_allow_section()` can read what was in force. `None`
        is "no runtime list", an **empty list** is "this node carried nothing".
        """
        entry = self.allow.get(host)
        return list(entry.models) if entry is not None else None

    def allow_hosts(self) -> list[str]:
        """Every host with a legacy runtime list, sorted — migration input only."""
        return sorted(self.allow)

    def __len__(self) -> int:
        return len(self.rules)

    # -- writes ------------------------------------------------------------
    def set(self, host: str, model: str, level: str, *, by: str = "operator",
            note: str = "") -> Rule:
        """Set (or replace) the state of one pair. The newer decision wins.

        All four levels are writable, and a write of ``in_service`` is a real
        rule — not a deletion: it is how a model the seed does not name gets
        approved without editing `config.yaml` and restarting. ``clear()`` is the
        way back to the seed.
        """
        if level not in LEVELS:
            raise ValueError(f"unknown level {level!r} — one of {', '.join(LEVELS)}")
        rule = Rule(host=host, model=model, level=level, since=_now(), by=by,
                    note=note)
        self.rules[(host, model)] = rule
        return rule

    def clear(self, host: str, model: str) -> bool:
        return self.rules.pop((host, model), None) is not None

    def set_lock(self, model: str, *, by: str = "operator", note: str = "") -> Lock:
        """Lock `model` (idempotent: re-locking refreshes the stamp and the note)."""
        lock = Lock(model=str(model), since=_now(), by=by, note=note)
        self.locks[str(model)] = lock
        return lock

    def clear_lock(self, model: str) -> bool:
        """Unlock. `False` when there was nothing to release."""
        return self.locks.pop(str(model), None) is not None

    # -- writes: the legacy allow section is gone (issue #257) --------------
    # `set_allow_list`, `add_allowed`, `remove_allowed` and `drop_allow_list`
    # wrote the second door. A write of `in_service` is a real rule now — that is
    # how a model the seed does not name gets approved — so `set()` covers what
    # they used to do, one (host, model) pair at a time.


# -- file ------------------------------------------------------------------
def load(path: str | Path = DEFAULT_FILE) -> ModelPolicy:
    """Read the policy file. Missing or broken is simply "nothing switched off".

    A corrupt file must never keep RIPPLE from starting. The models then stay
    available, which is the state a missing file describes too — the wrong way
    round (starting with every model hidden because a YAML line broke) would
    take the whole fleet's model list down.
    """
    p = Path(path).expanduser()
    store = ModelPolicy(path=p)
    if not p.is_file():
        return store
    try:
        raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        log.warning("model_policy_unreadable path=%s error=%s — nothing disabled",
                    p, exc)
        return store
    if not isinstance(raw, dict):
        log.warning("model_policy_invalid path=%s — root is not a mapping", p)
        return store
    hosts = raw.get("models")
    if isinstance(hosts, dict):
        for host, entries in hosts.items():
            if not isinstance(entries, dict):
                continue
            for model, entry in entries.items():
                if not isinstance(entry, dict):
                    continue
                level = str(entry.get("level") or "")
                if level not in LEVELS:
                    # Written by hand, or by a version that knew a level this one
                    # does not: ignoring it would silently re-enable the model.
                    log.warning("model_policy_unknown_level host=%s model=%s level=%s",
                                host, model, level or "-")
                    continue
                store.rules[(str(host), str(model))] = Rule(
                    host=str(host), model=str(model), level=level,
                    since=_parse(entry.get("since")) or _now(),
                    by=str(entry.get("by") or "operator"),
                    note=str(entry.get("note") or ""),
                )
    # The locks (issue #21) live in the same file, one level up: they belong to
    # the model, not to a (host, model) pair.
    locks = raw.get("locks")
    if isinstance(locks, dict):
        for model, entry in locks.items():
            if not isinstance(entry, dict):
                # `locks: {m1: true}` reads as "locked, nothing else known" —
                # a hand edit must not silently release the model.
                if entry is True:
                    store.locks[str(model)] = Lock(model=str(model))
                continue
            store.locks[str(model)] = Lock(
                model=str(model),
                since=_parse(entry.get("since")) or _now(),
                by=str(entry.get("by") or "operator"),
                note=str(entry.get("note") or ""),
            )
    # The legacy allow section (issue #256, replaced by the four states in #257):
    # host -> {models, since, by}. Parsed so an old file still loads and the
    # one-time migration can read it; nothing routes on it. The *presence* of the
    # host is what put the list in force, so an entry without `models` is an
    # empty list and not "no list" — the one reading that could otherwise turn a
    # truncated file into "everything allowed again".
    allow = raw.get("allow")
    if isinstance(allow, dict):
        for host, entry in allow.items():
            if not isinstance(entry, dict):
                # A hand edit that is not the documented shape. Falling back to
                # the config door is the loud-but-safe choice the rest of this
                # loader makes: the node keeps working, and the log says why.
                log.warning("model_policy_invalid_allow host=%s — expected a "
                            "mapping, ignored (config allow-list applies)", host)
                continue
            models = entry.get("models")
            if models is None:
                log.warning("model_policy_allow_without_models host=%s — in "
                            "force as an empty list (the node carries nothing)",
                            host)
            elif not isinstance(models, list):
                log.warning("model_policy_invalid_allow host=%s models=%r — "
                            "expected a list, read as empty", host, models)
            store.allow[str(host)] = AllowList(
                host=str(host),
                models=_clean_models(models),
                since=_parse(entry.get("since")) or _now(),
                by=str(entry.get("by") or "operator"),
            )
    return store


def save(store: ModelPolicy, path: str | Path | None = None) -> None:
    """Write atomically with mode 0600 (operator data, next to a running proxy)."""
    target = Path(path or store.path or DEFAULT_FILE).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    grouped: dict[str, dict[str, dict[str, Any]]] = {}
    for rule in store.rules.values():
        grouped.setdefault(rule.host, {})[rule.model] = {
            "level": rule.level,
            "since": rule.since.isoformat(timespec="seconds"),
            "by": rule.by,
            "note": rule.note,
        }
    payload: dict[str, Any] = {"version": VERSION, "models": grouped}
    if store.locks:
        # Only written when there is a lock, so a fleet that never uses the
        # feature keeps the file it has always had.
        payload["locks"] = {model: lock.to_dict()
                            for model, lock in sorted(store.locks.items())}
    if store.allow:
        # Should never reach a write: `migrate_allow_section()` clears the
        # section at start-up, before any endpoint can save. Writing the rules
        # while the section is still in force would drop it from the file without
        # turning it into rules, so say it out loud instead of losing it quietly.
        log.warning("model_policy_allow_unmigrated hosts=%s — not written; the "
                    "section is migration input only",
                    ",".join(sorted(store.allow)))

    text = yaml.safe_dump(payload, sort_keys=False, allow_unicode=True)
    fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=".models-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    store.path = target


# -- migration (issue #257) -------------------------------------------------
MIGRATION_BY = "migration"


def migrate_allow_section(policy: ModelPolicy, hosts: Iterable[Any]) -> int:
    """Turn a legacy ``allow:`` section into rules — once, at start-up (#257).

    Before #257 a pair was permitted when it was on the allow-list **and** the
    policy did not forbid it. The four states collapse that AND into one value,
    so an old store has to be translated or a list that was in force would
    silently become "no seed, everything permitted". The translation gives the
    old answer for every pair on a node that has a seed:

    * every model on a host's ``allow`` list becomes a rule ``in_service``
      (only where no rule exists — a rule written after #257 is newer than the
      list and wins);
    * every model of that host's **seed** (`config.yaml → hosts.<n>.models`)
      that is *not* on the list becomes a rule ``unlisted`` — the old runtime
      list excluded it, and only an explicit rule can say that now;
    * then the section is cleared and the file is written once.

    It is idempotent: the second call finds no section and writes nothing. Paths
    come from the caller — `policy.path`, which `load()` set from the
    configuration — and a store without a path is never written, so no code path
    here can reach `~/.ripple` behind the caller's back.

    One limit, stated rather than papered over: a host whose seed is **empty**
    has nothing to enumerate, so only the allow-listed models get rules and the
    rest stay ``in_service`` through the open seed — the old runtime list could
    express "everything else is out" and a list of rules cannot express a
    complement. `ripple doctor` names such a node (`seed` check), which is the
    one state where this migration is not equivalent.
    """
    if not policy.allow:
        return 0
    seed = {str(getattr(h, "name", "")): list(getattr(h, "models", ()) or ())
            for h in hosts}
    # A host with a list but **no seed** cannot be translated: the list said
    # "everything else is out", and rules cannot say a complement. Consuming the
    # section anyway would turn every unnamed model from out to in — silently,
    # and with the evidence gone. Measured 2026-12-12: a run against the live
    # store with a fleet that had no seeds wrote 36 `in_service` rules, dropped
    # the section, and lost the two models the operator had taken off the list.
    # So the section stays until every host in it can be read, and `doctor`
    # names the node that is holding it up.
    stuck = [host for host, entry in policy.allow.items() if not seed.get(host)]
    if stuck:
        log.warning("model_policy_allow_unmigrated hosts=%s — no seed in config.yaml, "
                    "the allow: section stays until it can be read",
                    ",".join(sorted(stuck)))
        return 0
    written = 0
    for host, entry in sorted(policy.allow.items()):
        allowed = list(entry.models)
        for model in allowed:
            if policy.rule(host, model) is None:
                policy.set(host, model, "in_service", by=MIGRATION_BY,
                           note="from the allow list (#257)")
                written += 1
        for model in seed.get(host, ()):
            if model in allowed or policy.rule(host, model) is not None:
                continue
            policy.set(host, model, "unlisted", by=MIGRATION_BY,
                       note="not on the allow list (#257)")
            written += 1
    policy.allow.clear()
    if policy.path is not None:
        save(policy)
    log.warning("model_policy_migrated hosts=%d rules=%d path=%s",
                len(seed), written, policy.path or "-")
    return written
