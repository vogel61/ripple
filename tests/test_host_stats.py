"""The per-host ledger (issue #33): idle/prefill/decode time since the start.

The operator asked three questions and every one of them has exactly one honest
source, which is what this file measures:

- **time per node** — sampled from the node itself (`/admin/api/activity`, one
  call per probe tick). The five states are exclusive and add up to the sampled
  window; a tick the node did not answer belongs to no state at all.
- **prefill and decode seconds** — oMLX's own `usage.prompt_eval_duration` and
  `usage.generation_duration`, summed. A response without them is counted in
  `requests_without_usage`, never estimated.
- **the client's wait** — RIPPLE's own wall clock, kept apart from the node's.

Plus the two properties the operator will actually rely on: the ledger survives a
restart, and `POST /admin/stats/reset` zeroes it *and* the file before it
answers.

Since issue #208 the same work counters exist a second time, per client key: the
answer has an author, so the table can say who the fleet is working for. The
five states stay host-only — a node's idle time has no author.
"""

from __future__ import annotations

import json
import logging
import tempfile
from pathlib import Path

import pytest

from ripple.config import (AuthConfig, DiscoveryConfig, ReplicationConfig, StatsConfig)
from ripple.host_stats import (STATES, WORK, HostStats, cross_from_usage,
                              state_from_activity)

from tests.support import (StubModel, bearer, chat_body, host_config, make_config,
                           wait_until)

ADMIN = bearer("test-admin-key")
MODEL = "m1"

# The usage object oMLX really sends (measured 16.11.2026) — the two durations are
# the whole point of this issue.
OMLX_USAGE = {
    "prompt_tokens": 46, "completion_tokens": 16, "time_to_first_token": 0.39,
    "total_time": 0.68, "prompt_eval_duration": 0.39, "generation_duration": 0.3,
    "prompt_tokens_per_second": 119.35, "generation_tokens_per_second": 53.68,
}


# ---------------------------------------------------------------------------
# The state of a tick
# ---------------------------------------------------------------------------
def _activity(prefilling: int = 0, generating: int = 0, loading: bool = False,
              models: int = 1) -> dict:
    return {"active_models": {"models": [
        {"id": f"m{i}", "is_loading": loading, "active_requests": prefilling + generating,
         "prefilling": [{"id": "p"}] * prefilling,
         "generating": [{"id": "g"}] * generating, "idle_seconds": 0.2}
        for i in range(models)],
        "total_active_requests": prefilling + generating}}


def test_each_tick_maps_to_exactly_one_state():
    """The five states are exclusive by construction, not by convention."""
    assert state_from_activity(_activity(prefilling=1)) == "prefill"
    assert state_from_activity(_activity(generating=1)) == "decode"
    assert state_from_activity(_activity(prefilling=1, generating=1)) == "mixed"
    assert state_from_activity(_activity(loading=True)) == "loading"
    assert state_from_activity(_activity()) == "idle"


def test_a_loading_model_is_not_idle():
    """A 453 GB cold load takes about two minutes and is neither idle nor decode.
    The load flag has to win over `idle`, otherwise the operator's "why is the
    node busy at 3 a.m." has no answer in the block."""
    assert state_from_activity(_activity(loading=True, models=2)) == "loading"
    assert state_from_activity(_activity(loading=False, models=2)) == "idle"


def test_an_unreadable_answer_is_not_a_state():
    """A missing `active_models` is not a statement about the node: `None`, so
    the tick contributes to no state instead of to a guessed `idle`."""
    assert state_from_activity(None) is None
    assert state_from_activity({}) is None
    assert state_from_activity({"active_models": "nope"}) is None
    assert state_from_activity({"active_models": {"models": "nope"}}) is None
    assert state_from_activity({"active_models": {"models": []}}) == "idle"


def test_the_five_states_add_up_to_the_sampled_window():
    """The claim the block makes: the columns are a partition of the window.

    A tick is charged to the state that was observed at the *previous* tick — what
    was seen then is what held in between — so the first tick only records an
    observation and contributes no time.
    """
    ledger = HostStats(["A"])
    ledger.sample({"A": "decode"}, now=1000.0)     # observation only
    ledger.sample({"A": "idle"}, now=1010.0)       # 10 s of decode
    ledger.sample({"A": "prefill"}, now=1025.0)    # 15 s of idle
    ledger.sample({"A": "loading"}, now=1035.0)    # 10 s of prefill
    row = ledger.snapshot(now=1035.0)["hosts"][0]
    assert row["decode"] == 10.0
    assert row["idle"] == 15.0
    assert row["prefill"] == 10.0
    assert row["loading"] == 0.0 and row["mixed"] == 0.0
    assert ledger.sampled_seconds == 35.0
    assert sum(row[state] for state in ("idle", "loading", "prefill", "decode",
                                        "mixed")) == pytest.approx(ledger.sampled_seconds)
    assert row["sampled_seconds"] == pytest.approx(ledger.sampled_seconds)


def test_a_host_that_has_never_answered_contributes_nothing():
    """Two nodes, one of them never answering the activity call: the ledger's
    window keeps running, that node's row stays at zero — and the total row sums
    only the windows that really exist, so no share can exceed 100 %."""
    ledger = HostStats(["A", "B"])
    ledger.sample({"A": "decode"}, now=1000.0)
    ledger.sample({"A": "decode"}, now=1010.0)
    snapshot = ledger.snapshot(now=1010.0)
    rows = {row["name"]: row for row in snapshot["hosts"]}
    assert rows["A"]["decode"] == 10.0
    assert rows["B"]["sampled_seconds"] == 0.0
    assert snapshot["total"]["decode"] == 10.0
    assert snapshot["total"]["sampled_seconds"] == 10.0
    assert snapshot["sampled_seconds"] == 10.0


def test_a_host_that_stops_answering_stops_charging():
    """A host missing from `states` is dropped from the observation, not kept
    in its last state (issue #330): the states add up to the time the host was
    actually observed, never to the wall clock since the start."""
    ledger = HostStats(["A", "B"])
    ledger.sample({"A": "decode", "B": "idle"}, now=1000.0)
    ledger.sample({"A": "decode", "B": "idle"}, now=1010.0)   # 10 s each
    ledger.sample({"A": "decode"}, now=1020.0)                # B silent this tick
    ledger.sample({"A": "decode"}, now=1030.0)                # B still silent
    rows = {row["name"]: row for row in ledger.snapshot(now=1030.0)["hosts"]}
    assert rows["A"]["decode"] == 30.0
    assert rows["B"]["idle"] == 10.0
    assert rows["B"]["sampled_seconds"] == 10.0
    assert sum(rows["B"][state] for state in STATES) == pytest.approx(
        rows["B"]["sampled_seconds"])
    # A host that answers again starts charging from its next answer on.
    ledger.sample({"A": "decode", "B": "idle"}, now=1040.0)
    rows = {row["name"]: row for row in ledger.snapshot(now=1040.0)["hosts"]}
    assert rows["B"]["idle"] == 10.0
    ledger.sample({"A": "decode", "B": "idle"}, now=1050.0)
    rows = {row["name"]: row for row in ledger.snapshot(now=1050.0)["hosts"]}
    assert rows["B"]["idle"] == 20.0


def test_a_maintenance_tick_charges_maintenance_seconds():
    """Maintenance time is part of the sampled window, charged instead of a
    state, so the five states plus `maintenance_seconds` add up to
    `sampled_seconds` (issue #330)."""
    ledger = HostStats(["A"])
    ledger.sample({"A": "idle"}, now=1000.0)                   # observation only
    ledger.sample({"A": "idle"}, now=1010.0, maintenance={"A"})  # 10 s maintenance
    ledger.sample({"A": "idle"}, now=1020.0, maintenance={"A"})  # 10 s maintenance
    ledger.sample({"A": "idle"}, now=1030.0)                   # state dropped
    ledger.sample({"A": "idle"}, now=1040.0)                   # 10 s idle
    row = ledger.snapshot(now=1040.0)["hosts"][0]
    assert row["maintenance_seconds"] == 20.0
    assert row["idle"] == 10.0
    assert row["sampled_seconds"] == 30.0
    assert sum(row[state] for state in STATES) + row["maintenance_seconds"] == \
        pytest.approx(row["sampled_seconds"])
    # A maintenance host that does not answer the probe is still booked as
    # maintenance: the window is operator-declared, not guessed from a probe.
    ledger.sample({}, now=1050.0, maintenance={"A"})
    row = ledger.snapshot(now=1050.0)["hosts"][0]
    assert row["maintenance_seconds"] == 30.0
    assert row["sampled_seconds"] == 40.0


def test_maintenance_seconds_survives_a_restart(tmp_path):
    """`maintenance_seconds` is carried by the row and both bucket maps."""
    first = _ledger(tmp_path)
    first.sample({"A": "idle", "B": "idle"}, now=1000.0)
    first.sample({"A": "idle", "B": "idle"}, now=1010.0, maintenance={"B"})
    first.sample({"A": "idle", "B": "idle"}, now=1020.0, maintenance={"B"})
    first.flush(force=True, now=1020.0)

    second = _ledger(tmp_path)
    second.load()
    row = {r["name"]: r for r in second.snapshot(now=1020.0)["hosts"]}["B"]
    assert row["maintenance_seconds"] == 20.0
    assert row["sampled_seconds"] == 20.0
    window = {r["name"]: r
              for r in second.snapshot(now=1020.0, period="24h")["hosts"]}["B"]
    assert window["maintenance_seconds"] == 20.0
    assert window["sampled_seconds"] == 20.0


# ---------------------------------------------------------------------------
# Work counters
# ---------------------------------------------------------------------------
def test_prefill_and_decode_come_from_what_omlx_measured():
    ledger = HostStats(["A"])
    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.68)
    row = ledger.snapshot()["hosts"][0]
    assert row["requests"] == 1
    assert row["prompt_tokens"] == 46
    assert row["completion_tokens"] == 16
    assert row["prefill_seconds"] == 0.39
    assert row["generation_seconds"] == 0.3
    assert row["client_seconds"] == 0.68
    assert row["requests_without_usage"] == 0


def test_the_cached_part_of_the_prompt_is_counted_where_it_arrives():
    """`cached_tokens` is part of the prompt, and the ledger has to keep it.

    Without the number a minute that measured a prefix cache is
    indistinguishable from one that measured the machine: oMLX reports the
    prompt in full and only the uncached part's evaluation time (issue #285).
    Read in the shape oMLX sends it (`prompt_tokens_details.cached_tokens`) and
    in the top-level one, nested first — `stats.usage_observation` reads both
    for the same reason.
    """
    ledger = HostStats(["A"])
    ledger.record("A", usage={**OMLX_USAGE, "prompt_tokens": 4540,
                              "prompt_tokens_details": {"cached_tokens": 4538}},
                  client_seconds=0.11, model=MODEL, at=1000.0)
    ledger.record("A", usage={**OMLX_USAGE, "prompt_tokens": 4540},
                  client_seconds=1.23, model=MODEL, at=1060.0)
    ledger.record("A", usage={**OMLX_USAGE, "prompt_tokens": 1000,
                              "cached_tokens": 990},
                  client_seconds=0.2, model=MODEL, at=1120.0)

    row = ledger.host("A")
    assert row.cached_tokens == 4538 + 990
    assert row.prompt_tokens == 4540 + 4540 + 1000
    # per minute and per model: a row that states nothing counts as 0
    minutes = row.model_minutes(MODEL, start=0, end=1200)
    assert [m.get("cached_tokens", 0) for m in minutes] == [4538, 0, 990]
    # and in the payload the page reads
    assert ledger.snapshot()["hosts"][0]["cached_tokens"] == 4538 + 990


def test_a_ledger_from_before_cached_tokens_loads_as_zero(tmp_path, caplog):
    """A file without the field is not a finding: absent reads as 0.

    There is no version bump for a new ledger field in this project, and none is
    wanted: a `host_stats.json` written before issue #285 loads, keeps its
    numbers, logs nothing, and starts counting the cache from the next request.
    """
    path = tmp_path / "host_stats.json"
    path.write_text(json.dumps({
        "version": 1, "started_at": 1000.0, "reset_at": None,
        "sampled_seconds": 600.0,
        "hosts": [{"name": "A", "requests": 2, "prompt_tokens": 900,
                   "completion_tokens": 40, "prefill_seconds": 0.9,
                   "generation_seconds": 0.5,
                   "buckets_m": {"16": {"requests": 2, "prompt_tokens": 900}}}],
    }), encoding="utf-8")
    ledger = HostStats(["A"], path=path, persist=True)

    with caplog.at_level("INFO"):
        ledger.load()

    assert [r for r in caplog.records if r.levelname in ("WARNING", "ERROR")] == []
    row = ledger.host("A")
    assert row.prompt_tokens == 900 and row.cached_tokens == 0
    assert row.buckets_m[16].get("cached_tokens", 0) == 0
    assert ledger.snapshot()["hosts"][0]["cached_tokens"] == 0


def test_a_response_without_usage_is_counted_and_never_split():
    """No usage object (client abort, error, a backend that does not measure) or
    a plain OpenAI usage without the two durations: the tokens may be known, the
    split is not. It is counted and left alone — a real run estimated 25 000
    tokens against 82 510 actual, which is why nothing here is estimated."""
    ledger = HostStats(["A"])
    ledger.record("A", usage=None, client_seconds=2.5)
    ledger.record("A", usage={"prompt_tokens": 12, "completion_tokens": 4},
                  client_seconds=1.5, ok=False)
    row = ledger.snapshot()["hosts"][0]
    assert row["requests"] == 2
    assert row["errors"] == 1
    assert row["prompt_tokens"] == 12
    assert row["completion_tokens"] == 4
    assert row["prefill_seconds"] == 0.0
    assert row["generation_seconds"] == 0.0
    assert row["requests_without_usage"] == 2
    assert row["client_seconds"] == 4.0        # the client's wait is kept


def test_a_request_that_never_reached_the_node_is_an_error_not_a_request():
    ledger = HostStats(["A"])
    ledger.error("A")
    row = ledger.snapshot()["hosts"][0]
    assert row["requests"] == 0 and row["errors"] == 1
    for period in ("15m", "24h"):
        windowed = ledger.snapshot(period=period)
        row = windowed["hosts"][0]
        assert row["requests"] == 0 and row["errors"] == 1, period
        assert windowed["fleet"]["errors"] == windowed["total"]["errors"] == 1
    assert ledger.snapshot()["fleet"]["errors"] == ledger.snapshot()["total"]["errors"]


def test_errors_in_two_different_minutes_both_land_in_the_window_totals():
    ledger = HostStats(["A"])
    first, second, now = 1_800_000_000.0, 1_800_000_060.0, 1_800_000_120.0
    ledger.error("A", at=first)
    ledger.error("A", at=second)
    for period in ("15m", "24h", "30d"):
        windowed = ledger.snapshot(now=now, period=period)
        assert windowed["hosts"][0]["errors"] == 2, period
        assert windowed["hosts"][0]["requests"] == 0, period
        assert windowed["total"]["errors"] == 2, period
        assert windowed["fleet"]["errors"] == 2, period
    assert ledger.snapshot(now=now)["hosts"][0]["errors"] == 2


def test_the_cross_check_is_read_from_the_nodes_own_totals():
    assert cross_from_usage({"totals": {"requests": 5, "prefill_seconds": 1.5,
                                        "generation_seconds": 2.5}}) == {
        "requests": 5, "prefill_seconds": 1.5, "generation_seconds": 2.5}
    # A field the node does not report stays zero instead of failing the row.
    assert cross_from_usage({"totals": {"requests": 5}})["prefill_seconds"] == 0.0
    assert cross_from_usage(None) is None
    assert cross_from_usage({"no": "totals"}) is None


# ---------------------------------------------------------------------------
# Persistence and reset
# ---------------------------------------------------------------------------
def _ledger(tmp_path: Path, *, name: str = "hs.json", persist: bool = True) -> HostStats:
    return HostStats(["A", "B"], path=tmp_path / name, persist=persist,
                     flush_seconds=0.0)


def test_a_test_config_never_points_at_the_operator_ledger():
    """Same rule as the maintenance windows and the model policy: a test must not
    read or write `~/.ripple/host_stats.json`. The live file is the operator's
    measured history — a test would inherit a fleet that is not its own."""
    cfg = make_config([host_config("alpha", "http://192.0.2.11:8000")])
    assert not str(cfg.stats.file).startswith(str(Path.home()))
    assert str(cfg.stats.file).startswith(tempfile.gettempdir())
    # …and nothing is written at all unless a test asks for the file.
    assert cfg.stats.persist is False


def test_the_ledger_survives_a_restart(tmp_path):
    first = _ledger(tmp_path)
    first.record("A", usage=OMLX_USAGE, client_seconds=0.7)
    first.sample({"A": "decode", "B": "idle"}, now=1000.0)
    first.sample({"A": "decode", "B": "idle"}, now=1010.0)
    first.flush(force=True)

    second = _ledger(tmp_path)
    second.load()
    row = second.snapshot(now=1010.0)["hosts"][0]
    assert row["requests"] == 1
    assert row["prefill_seconds"] == 0.39
    assert row["decode"] == 10.0
    assert second.sampled_seconds == 10.0


def test_the_cumulative_read_and_a_wide_window_agree_on_one_request():
    """One delta feeds the counters and both bucket maps (issue #259), so a
    request counted once is the same request in the cumulative read and in a
    30-day window. The two only ever differ about the span, never the work."""
    ledger = HostStats(["A"])
    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.7, key_name="alice",
                  model="m1")
    reset = ledger.snapshot()
    month = ledger.snapshot(period="30d")
    for field in WORK:
        assert month["models_total"][field] == reset["models_total"][field], field
    assert month["keys"] == reset["keys"]
    assert month["hosts"] == reset["hosts"]
    assert month["models"][0]["name"] == "m1"


def test_a_missing_or_broken_file_means_zeros_and_one_note(tmp_path, caplog):
    """A first start has no file and a half-written one must not stop the
    service — zeros, and one note per start, not per host.

    A missing ledger is the normal first start and is not a warning (issue
    #175): a fresh install should not open with one. A broken file still is.
    """
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="ripple"):
        missing = _ledger(tmp_path)
        missing.load()
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings == [], [r.getMessage() for r in warnings]
    notes = [r for r in caplog.records
             if r.levelno == logging.INFO and "starting from zero" in r.getMessage()]
    assert len(notes) == 1, [r.getMessage() for r in caplog.records]
    assert missing.snapshot()["hosts"][0]["requests"] == 0

    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="ripple"):
        ledger = _ledger(tmp_path, name="broken.json")
        ledger.load()
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1, [r.getMessage() for r in warnings]
    assert ledger.snapshot()["hosts"][0]["requests"] == 0


def test_reset_zeroes_everything_and_sets_the_moment(tmp_path):
    ledger = _ledger(tmp_path)
    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.7)
    ledger.sample({"A": "decode"}, now=1000.0)
    ledger.sample({"A": "decode"}, now=1010.0)
    at = ledger.reset(now=2000.0)
    snapshot = ledger.snapshot(now=2000.0)
    assert snapshot["reset_at"] == at == 2000.0
    assert snapshot["sampled_seconds"] == 0.0
    for row in snapshot["hosts"] + [snapshot["total"]]:
        assert row["requests"] == 0 and row["decode"] == 0.0
        assert row["prefill_seconds"] == 0.0 and row["client_seconds"] == 0.0
    # The file holds zeros when the call returns — a crash right after the click
    # cannot bring the old numbers back.
    on_disk = json.loads((tmp_path / "hs.json").read_text(encoding="utf-8"))
    assert on_disk["reset_at"] == 2000.0
    assert [row["requests"] for row in on_disk["hosts"]] == [0, 0]


def test_the_file_is_written_atomically(tmp_path):
    """`.tmp` + rename: a reader sees the old file or the new one, never half of
    one — the ledger is read by the next start of the service."""
    ledger = _ledger(tmp_path)
    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.7)
    ledger.flush(force=True)
    assert (tmp_path / "hs.json").is_file()
    assert not (tmp_path / "hs.json.tmp").exists()


# ---------------------------------------------------------------------------
# Work per client key (issue #208)
# ---------------------------------------------------------------------------
def test_key_rows_accumulate_per_name_and_the_unkeyed_request_has_its_own():
    """The same counters, one row per key name, and `None` is a row like any
    other: a loopback request without a key is not an unknown key."""
    ledger = HostStats(["A"])
    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.7, key_name="alice")
    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.5, key_name="alice")
    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.4, key_name="hermes",
                  ok=False)
    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.2)

    keys = {row["name"]: row for row in ledger.snapshot()["keys"]}
    assert set(keys) == {"alice", "hermes", None}
    assert keys["alice"]["requests"] == 2
    assert keys["alice"]["prompt_tokens"] == 92
    assert keys["alice"]["prefill_seconds"] == pytest.approx(0.78)
    assert keys["hermes"]["requests"] == 1
    assert keys["hermes"]["errors"] == 1
    assert keys[None]["requests"] == 1 and keys[None]["errors"] == 0


def test_the_key_rows_add_up_to_the_host_total():
    """The one comparison the table exists for: every answered request is in
    exactly one key row, so the column sums to the host total. A request counted
    twice — or once per call site — would break it, which is why `record()` is
    the only writer of both rows."""
    ledger = HostStats(["A", "B"])
    for key_name in ("alice", "alice", "hermes", None, "alice"):
        ledger.record("A", usage=OMLX_USAGE, client_seconds=0.5, key_name=key_name)
    ledger.record("B", usage=None, client_seconds=1.0, key_name="hermes")
    snapshot = ledger.snapshot()

    assert sum(row["requests"] for row in snapshot["keys"]) == \
        snapshot["total"]["requests"] == 6
    assert snapshot["keys_total"]["requests"] == 6
    for field in ("errors", "prompt_tokens", "completion_tokens",
                  "requests_without_usage"):
        assert sum(row[field] for row in snapshot["keys"]) == \
            snapshot["total"][field], field
    assert snapshot["keys_total"]["prefill_seconds"] == pytest.approx(
        snapshot["total"]["prefill_seconds"])


def test_a_key_row_carries_no_state_columns():
    """`idle`/`loading`/`prefill`/`decode`/`mixed` are states of a node over
    time. A token is not a node, and charging a node's idle time to whoever
    happened to ask next would be an allocation nobody measured."""
    ledger = HostStats(["A"])
    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.7, key_name="alice")
    row = ledger.snapshot()["keys"][0]
    assert set(row) == {"name"} | set(WORK)
    assert "sampled_seconds" not in row


def test_the_key_rows_are_ranked_by_requests_with_the_unkeyed_row_in_place():
    """Read as a ranking: most requests first. The row without a key is sorted
    like any other — it is a caller too, just an anonymous one."""
    ledger = HostStats(["A"])
    for key_name, times in ((None, 1), ("hermes", 3), ("alice", 2)):
        for _ in range(times):
            ledger.record("A", usage=OMLX_USAGE, client_seconds=0.5, key_name=key_name)
    assert [row["name"] for row in ledger.snapshot()["keys"]] == \
        ["hermes", "alice", None]


def test_reset_zeroes_the_key_rows_and_the_file(tmp_path):
    """The endpoint's promise covers both tables: when the call returns, the
    file on disk holds zeros for the keys too. The rows stay — a zeroed row says
    "this caller has done nothing since", which is the question that was asked."""
    ledger = _ledger(tmp_path)
    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.7, key_name="alice")
    ledger.record("A", usage=OMLX_USAGE, client_seconds=0.7)

    at = ledger.reset(now=2000.0)
    snapshot = ledger.snapshot(now=2000.0)
    assert {row["name"] for row in snapshot["keys"]} == {"alice", None}
    assert [row["requests"] for row in snapshot["keys"]] == [0, 0]
    assert snapshot["keys_total"]["requests"] == 0
    assert snapshot["keys_total"]["client_seconds"] == 0.0
    on_disk = json.loads((tmp_path / "hs.json").read_text(encoding="utf-8"))
    assert on_disk["reset_at"] == at == 2000.0
    assert [row["requests"] for row in on_disk["keys"]] == [0, 0]
    assert [row["name"] for row in on_disk["keys"]] == ["alice", None]


def test_the_key_rows_survive_a_restart(tmp_path):
    """Same file, same numbers: the token table is history like the host table,
    so a restart must not start it from zero again."""
    first = _ledger(tmp_path)
    first.record("A", usage=OMLX_USAGE, client_seconds=0.7, key_name="alice")
    first.record("A", usage=OMLX_USAGE, client_seconds=0.7)
    first.flush(force=True)
    # The file's own order is stable and readable: by name, `null` last.
    on_disk = json.loads((tmp_path / "hs.json").read_text(encoding="utf-8"))
    assert [row["name"] for row in on_disk["keys"]] == ["alice", None]

    second = _ledger(tmp_path)
    second.load()
    keys = {row["name"]: row for row in second.snapshot()["keys"]}
    assert keys["alice"]["requests"] == 1
    assert keys["alice"]["prefill_seconds"] == pytest.approx(0.39)
    assert keys[None]["requests"] == 1


def test_a_ledger_without_a_keys_section_loads_as_an_empty_table(tmp_path, caplog):
    """A file written before this change is not broken: the section is optional,
    the version stays 1, and its absence means an empty table — not a warning,
    not a migration. The numbers start at zero and count forward."""
    path = tmp_path / "old.json"
    path.write_text(json.dumps({
        "version": 1, "started_at": 1000.0, "reset_at": None,
        "sampled_seconds": 10.0,
        "hosts": [{"name": "A", "requests": 3, "decode": 10.0, "sampled_seconds": 10.0}],
    }), encoding="utf-8")
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="ripple"):
        ledger = _ledger(tmp_path, name="old.json")
        ledger.load()

    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING] == []
    snapshot = ledger.snapshot()
    assert snapshot["keys"] == []
    assert snapshot["keys_total"]["requests"] == 0
    assert snapshot["hosts"][0]["requests"] == 3      # the old numbers still load
    ledger.flush(force=True)
    assert json.loads(path.read_text(encoding="utf-8"))["version"] == 1


# ---------------------------------------------------------------------------
# Through the service
# ---------------------------------------------------------------------------
def _models() -> list[StubModel]:
    return [StubModel(id=MODEL, loaded=True, estimated_size=100_000_000_000)]


def _cfg(tmp_path, hosts, *, stats: StatsConfig | None = None,
         discovery: DiscoveryConfig | None = None):
    # Client auth stays off (the chat calls in these tests carry no key), the
    # admin key is set: the reset endpoint is the thing under test.
    cfg = make_config(hosts)
    cfg.auth = AuthConfig(enabled=False, keys_file=str(tmp_path / "keys.yaml"),
                          admin_key="test-admin-key")
    cfg.replication = ReplicationConfig(admin_key="omlx-admin-key")
    if stats is not None:
        cfg.stats = stats
    if discovery is not None:
        cfg.discovery = discovery
    return cfg


async def test_a_request_lands_in_the_ledger_with_what_omlx_measured(
        tmp_path, stub_factory, ripple_factory):
    """Streamed: the usage chunk oMLX sends carries the two durations, and the
    ledger takes them as they are."""
    stub = stub_factory(models=_models())
    cfg = _cfg(tmp_path, [host_config("A", stub.url, node_id=stub.state.node_id)])
    harness = await ripple_factory(cfg)
    await harness.ok(chat_body(MODEL, stream=True))

    row = (await harness.healthz())["load"]["hosts"][0]
    assert row["name"] == "A"
    assert row["requests"] == 1
    assert row["prefill_seconds"] == pytest.approx(0.02)
    assert row["generation_seconds"] == pytest.approx(0.058)
    assert row["prompt_tokens"] == 12 and row["completion_tokens"] == 3
    # `client_seconds` is RIPPLE's wall clock, rounded to milliseconds in the
    # payload: a stub on loopback answers in well under 0.5 ms, so 0.0 is a
    # correct answer, not a missing measurement. Asserting `> 0` made this test
    # fail whenever the machine was idle (measured 16.11.2026).
    assert row["client_seconds"] >= 0
    assert row["requests_without_usage"] == 0


async def test_a_response_without_the_durations_stays_unsplit(
        tmp_path, stub_factory, ripple_factory):
    """The stub's plain (non-streamed) answer carries a plain OpenAI usage — the
    tokens are counted, the split is not, and the counter says so."""
    stub = stub_factory(models=_models())
    cfg = _cfg(tmp_path, [host_config("A", stub.url, node_id=stub.state.node_id)])
    harness = await ripple_factory(cfg)
    await harness.ok(chat_body(MODEL))

    row = (await harness.healthz())["load"]["hosts"][0]
    assert row["requests"] == 1
    assert row["prompt_tokens"] == 12
    assert row["prefill_seconds"] == 0.0 and row["generation_seconds"] == 0.0
    assert row["requests_without_usage"] == 1
    assert row["client_seconds"] >= 0   # see the note above: a loopback stub can round to 0.0


async def test_the_ledger_is_in_stats_as_well_as_in_healthz(
        tmp_path, stub_factory, ripple_factory):
    """One shape, two endpoints — the page and an operator with curl must not be
    able to disagree."""
    stub = stub_factory(models=_models())
    cfg = _cfg(tmp_path, [host_config("A", stub.url, node_id=stub.state.node_id)])
    harness = await ripple_factory(cfg)
    await harness.ok(chat_body(MODEL))
    health = (await harness.healthz())["load"]
    stats = (await harness.stats())["host_stats"]
    assert stats["hosts"][0]["requests"] == health["hosts"][0]["requests"] == 1
    assert stats["started_at"] == health["started_at"]


async def test_a_keyed_request_lands_on_its_key_row(tmp_path, stub_factory,
                                                     ripple_factory):
    """Through the whole path: the key is resolved once in the handler, carried
    into `_record_usage`, and shows up in both payloads with the host total
    agreeing. The token itself is nowhere in the payload."""
    stub = stub_factory(models=_models())
    cfg = _cfg(tmp_path, [host_config("A", stub.url, node_id=stub.state.node_id)])
    cfg.auth = AuthConfig(enabled=True, keys_file=str(tmp_path / "keys.yaml"),
                          admin_key="test-admin-key")
    harness = await ripple_factory(cfg)
    key = harness.ripple.keys.create("alice", "interactive")

    await harness.ok(chat_body(MODEL), headers=bearer(key.key))

    load = (await harness.healthz())["load"]
    assert [row["name"] for row in load["keys"]] == ["alice"]
    assert load["keys"][0]["requests"] == 1
    assert load["keys"][0]["prompt_tokens"] == 12
    assert load["keys_total"]["requests"] == load["total"]["requests"] == 1
    assert "name" not in load["keys_total"]
    assert key.key not in json.dumps(load)
    # One shape, two endpoints — `/stats` carries the same table.
    stats = (await harness.stats())["host_stats"]
    assert stats["keys"] == load["keys"]
    assert stats["keys_total"] == load["keys_total"]


async def test_the_sampler_reads_the_node_and_the_cross_check(
        tmp_path, stub_factory, ripple_factory):
    """One tick per `discovery.interval_seconds`: the node's own state, then its
    own SQLite count, both in `/healthz → load`."""
    stub = stub_factory(models=_models(), activity_generating=1,
                        usage_requests=431, usage_prefill_seconds=1400.5,
                        usage_generation_seconds=4700.5)
    cfg = _cfg(tmp_path, [host_config("A", stub.url, node_id=stub.state.node_id)],
               discovery=DiscoveryConfig(interval_seconds=0.5, timeout_seconds=2.0))
    harness = await ripple_factory(cfg)
    harness.ripple.start_host_stats()
    await wait_until(lambda: stub.state.count("activity") >= 3, timeout=10)

    # The cross-check is only read for a period the node can answer for (#268):
    # `reset` has no node span, so the page asks for `7d` here.
    await harness.healthz(period="7d")
    await wait_until(lambda: "7d" in harness.ripple.host_stats.cross, timeout=10)
    load = (await harness.healthz(period="7d"))["load"]
    assert load["sampled_seconds"] > 0
    row = load["hosts"][0]
    # Two ticks observed "decode", so the interval between them is decode time.
    assert row["decode"] > 0
    assert row["idle"] == 0.0
    # The node's own count, read once and labelled with its range. The test
    # ledger is seconds old against a 7 d span, so the row is honest about the
    # coverage instead of inviting a comparison (issue #269).
    assert load["cross"]["range"] == "7d"
    assert load["cross"]["comparable"] is False
    assert load["cross"]["reason"] == "ledger_shorter"
    assert load["cross"]["coverage_seconds"] < load["cross"]["window_seconds"]
    assert set(stub.state.usage_ranges) == {"7d"}
    assert load["cross"]["hosts"][0]["requests"] == 431
    assert load["cross"]["hosts"][0]["prefill_seconds"] == pytest.approx(1400.5)
    assert load["cross"]["total"]["generation_seconds"] == pytest.approx(4700.5)
    assert load["cross"]["error"] is None
    # The oMLX admin key, not the client key RIPPLE passes through.
    assert set(stub.state.admin_auth) == {"Bearer omlx-admin-key"}


async def test_a_node_that_refuses_the_activity_call_stays_out(
        tmp_path, stub_factory, ripple_factory):
    """A 401 on the admin API is not `idle`: the tick is dropped, the row's
    window stays at zero — while the cross-check, which the node does answer,
    still arrives."""
    stub = stub_factory(models=_models(), activity_status=401, usage_requests=431)
    cfg = _cfg(tmp_path, [host_config("A", stub.url, node_id=stub.state.node_id)],
               discovery=DiscoveryConfig(interval_seconds=0.5, timeout_seconds=2.0))
    harness = await ripple_factory(cfg)
    harness.ripple.start_host_stats()
    await wait_until(lambda: stub.state.count("activity") >= 2, timeout=10)
    await harness.healthz(period="7d")
    await wait_until(lambda: "7d" in harness.ripple.host_stats.cross, timeout=10)
    load = (await harness.healthz(period="7d"))["load"]
    row = load["hosts"][0]
    assert row["idle"] == 0.0 and row["sampled_seconds"] == 0.0
    assert load["cross"]["hosts"][0]["requests"] == 431


async def test_without_an_admin_key_the_sampler_does_not_even_ask(
        tmp_path, stub_factory, ripple_factory):
    """The oMLX admin key is what makes the activity call possible at all. Without
    it the sampler stays blind (one warning, not one per tick) and the cross-check
    says why it has no numbers."""
    stub = stub_factory(models=_models())
    cfg = _cfg(tmp_path, [host_config("A", stub.url, node_id=stub.state.node_id)],
               discovery=DiscoveryConfig(interval_seconds=0.5, timeout_seconds=2.0))
    cfg.replication = ReplicationConfig(admin_key="")
    harness = await ripple_factory(cfg)
    harness.ripple.start_host_stats()
    await harness.healthz(period="7d")
    await wait_until(lambda: "7d" in harness.ripple.host_stats.cross
                     and harness.ripple.host_stats.cross["7d"]["error"] is not None,
                     timeout=10)
    assert stub.state.count("activity") == 0
    assert stub.state.count("usage") == 0
    load = (await harness.healthz(period="7d"))["load"]
    assert load["cross"]["error"] == "no oMLX admin key configured"
    assert load["cross"]["hosts"][0]["requests"] == 0


async def test_the_reset_endpoint_needs_the_admin_key(
        tmp_path, stub_factory, ripple_factory):
    stub = stub_factory(models=_models())
    cfg = _cfg(tmp_path, [host_config("A", stub.url, node_id=stub.state.node_id)])
    harness = await ripple_factory(cfg)
    await harness.ok(chat_body(MODEL))

    refused = await harness.client.post("/admin/stats/reset")
    assert refused.status_code == 401
    assert (await harness.healthz())["load"]["hosts"][0]["requests"] == 1

    ok = await harness.client.post("/admin/stats/reset", headers=ADMIN)
    assert ok.status_code == 200
    body = ok.json()
    assert body["reset_at"] > 0
    load = (await harness.healthz())["load"]
    assert load["reset_at"] == body["reset_at"]
    assert load["hosts"][0]["requests"] == 0
    assert load["window_seconds"] == pytest.approx(0.0, abs=5.0)


async def test_the_reset_writes_the_file_before_it_answers(
        tmp_path, stub_factory, ripple_factory):
    """The promise of the endpoint: when the call returns, the file on disk
    already holds zeros."""
    path = tmp_path / "ledger.json"
    stub = stub_factory(models=_models())
    cfg = _cfg(tmp_path, [host_config("A", stub.url, node_id=stub.state.node_id)],
               stats=StatsConfig(file=str(path), persist=True, flush_seconds=600.0))
    harness = await ripple_factory(cfg)
    await harness.ok(chat_body(MODEL))
    harness.ripple.host_stats.flush(force=True)
    assert json.loads(path.read_text(encoding="utf-8"))["hosts"][0]["requests"] == 1

    ok = await harness.client.post("/admin/stats/reset", headers=ADMIN)
    assert ok.status_code == 200
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk["hosts"][0]["requests"] == 0
    assert on_disk["reset_at"] == pytest.approx(ok.json()["reset_at"])


def test_the_config_reads_the_stats_block(tmp_path):
    """A new block, documented in config.example.yaml — and every default works
    for an existing file, so nothing has to be added to upgrade."""
    from ripple.config import load_config
    path = tmp_path / "config.yaml"
    path.write_text(
        "hosts:\n  - name: A\n    addresses: [http://127.0.0.1:1]\n"
        "stats:\n  file: ~/.ripple/other.json\n  persist: false\n  flush_seconds: 90\n",
        encoding="utf-8")
    cfg = load_config(path)
    assert cfg.stats.file == "~/.ripple/other.json"
    assert cfg.stats.persist is False
    assert cfg.stats.flush_seconds == 90.0
    assert cfg.summary()["stats"]["persist"] is False

    path.write_text("hosts:\n  - name: A\n    addresses: [http://127.0.0.1:1]\n",
                    encoding="utf-8")
    defaults = load_config(path).stats
    assert defaults.file == StatsConfig().file
    assert defaults.persist is True
    assert defaults.flush_seconds == 30.0


# ---------------------------------------------------------------------------
# The warm half: a latency, never a rate (issue #288)
# ---------------------------------------------------------------------------
# The same prompt twice on M5, 14.12.2026: cold 4 540 tokens in 1.23 s
# (3 677 tok/s), warm 4 540 tokens in 0.11 s with 4 538 of them from the prefix
# cache. The warm minute measures the cache, not the machine — `4540 / 0.11` is
# 41 000 tok/s and `(4540 - 4538) / 0.11` is 18 tok/s, both overhead. So a warm
# minute is read for the time to the first token and for nothing else.

def _warm_ledger() -> HostStats:
    """Three minutes of one (node, model): one warm, one cold, one half-cached."""
    ledger = HostStats(["A"])
    ledger.record("A", usage={**OMLX_USAGE, "prompt_tokens": 4540,
                              "prompt_tokens_details": {"cached_tokens": 4538},
                              "prompt_eval_duration": 0.11},
                  client_seconds=0.11, model=MODEL, at=1000.0)
    ledger.record("A", usage={**OMLX_USAGE, "prompt_tokens": 4540,
                              "prompt_tokens_details": {"cached_tokens": 0},
                              "prompt_eval_duration": 1.23},
                  client_seconds=1.23, model=MODEL, at=1060.0)
    ledger.record("A", usage={**OMLX_USAGE, "prompt_tokens": 1000,
                              "cached_tokens": 990,
                              "prompt_eval_duration": 0.2},
                  client_seconds=0.2, model=MODEL, at=1120.0)
    return ledger


def test_the_warm_median_counts_only_minutes_the_cache_held():
    """The cold minute is the price of the machine, not the warm latency.

    Median over the *warm* minutes only: 0.11 s and 0.2 s → 0.155 s. The cold
    minute's 1.23 s is not in it, and the sums `cached`/`prompt` belong to the
    two minutes the median rests on.
    """
    warm = _warm_ledger().host("A").warm_prefill(MODEL, start=0, end=2000)
    assert warm["minutes"] == 2
    assert warm["ttft_s"] == pytest.approx(0.155)
    assert warm["cached"] == 4538 + 990
    assert warm["prompt"] == 4540 + 1000


def test_a_pair_without_a_warm_minute_has_no_number():
    """No warm minute is `None`, not 0 s: the two are different claims.

    A pair nobody has asked twice has no latency to report, and a zero would
    read as "instant" — the one thing a cold first turn is not.
    """
    ledger = HostStats(["A"])
    ledger.record("A", usage={**OMLX_USAGE, "prompt_tokens": 4540,
                              "prompt_tokens_details": {"cached_tokens": 0},
                              "prompt_eval_duration": 1.23},
                  client_seconds=1.23, model=MODEL, at=1000.0)
    assert ledger.host("A").warm_prefill(MODEL, start=0, end=2000) is None
    assert ledger.warm_report(now=2000.0) == {}


def test_a_minute_without_the_counter_is_not_a_warm_minute():
    """A minute written before #285 states no `cached_tokens` — it is unknown.

    Reading the absence as "cold" is what `is_cold_prompt` does for a live
    observation; in the ledger it means the counter did not exist yet (issue
    #289). Either way it is not a warm minute, so it cannot lift a median.
    """
    ledger = HostStats(["A"])
    ledger.host("A").add_model_work(MODEL, {"requests": 1, "prompt_tokens": 4540,
                                            "prefill_seconds": 0.11},
                                    at=1000.0)
    assert ledger.host("A").warm_prefill(MODEL, start=0, end=2000) is None


def test_the_warm_report_is_keyed_by_model_then_node():
    """`{model: {host: {...}}}` — the shape `/healthz → threads.warm_pp` serves.

    Two nodes, one of them with a warm minute: the pair with data appears, the
    other pair is absent instead of carrying a zero.
    """
    ledger = _warm_ledger()
    ledger.add_host("B")
    report = ledger.warm_report(now=2000.0)
    assert list(report) == [MODEL]
    assert list(report[MODEL]) == ["A"]
    assert report[MODEL]["A"]["ttft_s"] == pytest.approx(0.155)
    assert set(report[MODEL]["A"]) == {"ttft_s", "minutes", "cached", "prompt"}
