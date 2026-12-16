"""The measurement window (issue #281) — serve only the listed client keys.

Node maintenance (`ripple/maintenance.py`) takes a node out of the pool, which
also stops our own load generator. A *measurement* needs the opposite: the pool
keeps serving, but only for the keys that are part of the measurement. Any other
client is refused at once with `503` and `x-ripple-reason: quiet_window`, so the
measurement contains only work that belongs to it and the other operator learns
immediately why he is not being served instead of waiting for a slow answer.

**The return path is the whole feature.** The maintenance incident of 06.12.2026
was state that outlived the process which set it and had no way back. So:

- the window is an **end timestamp** in a file, written before the first request
  is refused — a restart keeps it, and nothing has to run in a `finally`;
- the check is `now < until`, evaluated on every request: an expired window is
  no window even if no process ever touched the file again;
- a missing, unreadable or non-mapping file means "no window" — never
  "window forever" (the same rule as `maintenance.load`);
- `minutes` is bounded by `placement.quiet_max_minutes` (default 240), so a
  forgotten window cannot quiet the fleet for a week;
- the key list may not be empty and every name must exist in the key store: an
  empty list would block everybody, including us.

What is *not* affected, on purpose: the admin endpoints, `/healthz`, the
dashboard and loopback traffic (`proxy._quiet_refusal`). The window is a
measurement, not a lockout — the operator keeps every door he needs to end it.
"""
from __future__ import annotations

import logging
import math
import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

import yaml

log = logging.getLogger("ripple.quiet")

VERSION = 1
DEFAULT_FILE = "~/.ripple/quiet.yaml"
#: The ceiling for `minutes`, unless `placement.quiet_max_minutes` says otherwise.
DEFAULT_MAX_MINUTES = 240.0


class QuietError(ValueError):
    """A window that must not be opened (bad length, unknown or empty key list)."""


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
class Window:
    """One measurement window: an end stamp and the keys it serves."""

    until: datetime
    keys: list[str] = field(default_factory=list)
    since: datetime = field(default_factory=_now)
    reason: str = ""
    by: str = "operator"

    def active(self, now: datetime | None = None) -> bool:
        # The whole return path in one comparison: no process has to run for
        # this to become False.
        return (now or _now()) < self.until

    def seconds_left(self, now: datetime | None = None) -> int:
        """Whole seconds until `until`, never negative.

        Rounded up: `Retry-After: 0` would invite an immediate retry that is
        still inside the window.
        """
        left = (self.until - (now or _now())).total_seconds()
        return max(0, int(math.ceil(left)))

    def minutes_left(self, now: datetime | None = None) -> float:
        return round(self.seconds_left(now) / 60.0, 1)

    def allows(self, key_name: str | None) -> bool:
        """Is `key_name` one of the keys this window serves?"""
        return key_name is not None and key_name in self.keys

    def to_dict(self, now: datetime | None = None) -> dict[str, Any]:
        now = now or _now()
        return {
            "open": self.active(now),
            "until": self.until.isoformat(timespec="seconds"),
            "since": self.since.isoformat(timespec="seconds"),
            "seconds_left": self.seconds_left(now),
            "minutes_left": self.minutes_left(now),
            "keys": list(self.keys),
            "reason": self.reason,
            "by": self.by,
        }


class Quiet:
    """The one open window (at most), plus the file it survives a restart in."""

    def __init__(self, path: str | Path | None = None, *,
                 window: Window | None = None,
                 max_minutes: float = DEFAULT_MAX_MINUTES) -> None:
        self.path = Path(path).expanduser() if path else None
        self.window: Window | None = window
        self.max_minutes = float(max_minutes or DEFAULT_MAX_MINUTES)

    # -- reads -------------------------------------------------------------
    def active(self, now: datetime | None = None) -> Window | None:
        win = self.window
        return win if win is not None and win.active(now) else None

    def view(self, now: datetime | None = None) -> dict[str, Any]:
        """The `/healthz → quiet` shape — the same keys whether open or not.

        A closed or expired window keeps the shape with `open: false` and empty
        fields, so the dashboard never has to guess at a missing field. An
        expired stamp is *closed*: the window is over the moment the clock says
        so, whether or not the file has been cleaned up yet.
        """
        win = self.active(now)
        if win is None:
            return {"open": False, "until": None, "since": None,
                    "seconds_left": 0, "minutes_left": 0.0,
                    "keys": [], "reason": "", "by": ""}
        return win.to_dict(now)

    # -- writes ------------------------------------------------------------
    def open(self, *, minutes: float | int | None, keys: Iterable[str],
             reason: str = "", by: str = "operator",
             known: Iterable[str] | None = None,
             now: datetime | None = None) -> Window:
        """Open a window, replacing any open one.

        `known` is the set of client-key names that exist; a name outside it is
        refused, because a window that lists a typo would serve nobody but the
        typo's owner. An empty list is refused for the same reason the issue
        gives: it blocks everybody, us included.
        """
        try:
            span = float(minutes)          # type: ignore[arg-type]
        except (TypeError, ValueError):
            raise QuietError("minutes must be a number") from None
        if not math.isfinite(span) or span <= 0:
            raise QuietError("minutes must be greater than 0")
        if span > self.max_minutes:
            raise QuietError(f"minutes {span:g} exceeds the maximum of "
                             f"{self.max_minutes:g} (placement.quiet_max_minutes)")
        names: list[str] = []
        for entry in keys or []:
            name = str(entry).strip()
            if not name:
                raise QuietError("key names must not be empty")
            if name not in names:
                names.append(name)
        if not names:
            raise QuietError("keys must name at least one client key — an empty "
                             "list would refuse every client, including us")
        if known is not None:
            have = set(known)
            unknown = [n for n in names if n not in have]
            if unknown:
                raise QuietError("unknown client key(s): " + ", ".join(unknown))
        start = now or _now()
        win = Window(until=start + timedelta(minutes=span), keys=names,
                     since=start, reason=str(reason or ""), by=str(by or "operator"))
        self.window = win
        return win

    def close(self) -> bool:
        """End the window now. Returns whether one was open."""
        had = self.active() is not None
        self.window = None
        return had

    def prune(self, now: datetime | None = None) -> bool:
        """Drop an expired window. Returns whether the file must be removed."""
        win = self.window
        if win is None or win.active(now):
            return False
        self.window = None
        return True


# -- file ------------------------------------------------------------------
def load(path: str | Path = DEFAULT_FILE, *,
         max_minutes: float = DEFAULT_MAX_MINUTES) -> Quiet:
    """Read the quiet file. Missing, broken or expired is simply "no window".

    A corrupt file must never quiet the fleet: the state a missing file
    describes is "serve everybody", and that is what a broken file gets too.
    """
    p = Path(path).expanduser()
    store = Quiet(path=p, max_minutes=max_minutes)
    if not p.is_file():
        return store
    try:
        raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        log.warning("quiet_unreadable path=%s error=%s — no window", p, exc)
        return store
    if not isinstance(raw, dict):
        log.warning("quiet_invalid path=%s — root is not a mapping", p)
        return store
    until = _parse(raw.get("until"))
    if until is None:
        log.warning("quiet_invalid path=%s — no usable `until`", p)
        return store
    keys = raw.get("keys")
    if not isinstance(keys, list) or not [k for k in keys if str(k).strip()]:
        log.warning("quiet_invalid path=%s — no key list", p)
        return store
    window = Window(
        until=until,
        keys=[str(k).strip() for k in keys if str(k).strip()],
        since=_parse(raw.get("since")) or _now(),
        reason=str(raw.get("reason") or ""),
        by=str(raw.get("by") or "operator"),
    )
    if not window.active():
        # Expired while nobody was looking: no window, and no reason to keep the
        # file. Not deleted here — `load()` is also called by `ripple doctor`,
        # which must not write anything.
        log.info("quiet_expired path=%s until=%s", p,
                 until.isoformat(timespec="seconds"))
        return store
    store.window = window
    return store


def save(store: Quiet, path: str | Path | None = None) -> None:
    """Write the end stamp atomically with mode 0600 (operator data).

    Only the end stamp and the keys are written; `since`/`reason`/`by` are for
    the reader. A closed window removes the file: a file that is not there is
    the one state nothing can misread.
    """
    target = Path(path or store.path or DEFAULT_FILE).expanduser()
    win = store.window
    if win is None:
        try:
            target.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            log.warning("quiet_unlink_failed path=%s error=%s", target, exc)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": VERSION,
        "until": win.until.isoformat(timespec="seconds"),
        "keys": list(win.keys),
        "since": win.since.isoformat(timespec="seconds"),
        "reason": win.reason,
        "by": win.by,
    }
    text = yaml.safe_dump(payload, sort_keys=False, allow_unicode=True)
    fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=".quiet-", suffix=".tmp")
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
