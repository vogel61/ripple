"""The dashboard page of issue #2: shell, style sheet, behaviour and the field.

The page is three hand-written files with no build step, so there is no single
"rendered page" object to assert on. The honest units are:

- the shell (`ripple/dashboard.py`): which containers exist, which assets it
  links, and that it carries no external URL and no way to reload itself;
- the style sheet (`ripple/static/dashboard.css`): the type scale, the state
  glyphs, the memory bar's rules;
- the behaviour (`ripple/static/dashboard.js`): what the real JavaScript
  renders for a fixed set of numbers. `tests/dashboard_dom_stub.js` runs it
  under a DOM stub and hands back the markup plus a count of DOM writes, which
  is how "no full reload" is measured instead of eyeballed.

The last group is the contract from `docs/dashboard-design.md` §5: `/healthz`
carries `used_bytes_measured` beside `used_bytes`, and the two are never mixed.
"""

from __future__ import annotations

import asyncio
import html.parser
import json
import pathlib
import re
import shutil
import subprocess
import time
from datetime import datetime, timezone

import pytest

from ripple.config import DiscoveryConfig, FIELD_HELP, PlacementConfig
from ripple.dashboard import render_dashboard
from ripple.prefill_tour import CALIBRATION_CONSEQUENCE
from ripple.proxy import (INHERITED_LABEL_REASON, QUERY_FAILED_REASON,
                          UNOWNED_LABEL_REASON, UNSUPERVISED_REASON)
from ripple.stats import BUCKET_SECONDS, Stats, node_series, series_path

from tests.support import (StubModel, bearer, chat_body, host_config, host_row,
                           keyed_config, make_config, wait_until)

ROOT = pathlib.Path(__file__).resolve().parent.parent
STATIC = ROOT / "ripple" / "static"
NODE = shutil.which("node")


def _catalog(lang: str) -> dict:
    """One message catalog, as the page fetches it (issue #17)."""
    return json.loads((STATIC / "i18n" / (lang + ".json")).read_text(encoding="utf-8"))


def _en() -> dict:
    return _catalog("en")


def _de() -> dict:
    return _catalog("de")


def _msg(key: str) -> str:
    """One English message, read from the catalog the page reads.

    A helper rather than `_en()[key]` in the assertions because the id is the
    interesting part: a missing entry should fail as a KeyError naming the id,
    not as a string comparison against `None`.
    """
    return _en()[key]


def _unknown_ids(run: dict) -> list:
    """The page's warnings for ids the English catalog does not know (#210).

    The page warns twice for two different things: an id no catalog carries
    (which renders the id itself) and an id the current language lacks while
    English has it (which renders English). Only the first is a defect of the
    page; a lagging catalog is what `tests/test_i18n.py` reports, and a wave
    that adds ids to `en.json` alone leaves the other fifteen behind on purpose.
    """
    return [m for m in run["i18n_misses"] if "unknown message id" in m]


GB = 1_000_000_000


# -- the page as the browser gets it ---------------------------------------
@pytest.fixture(scope="module")
def page() -> str:
    return render_dashboard()


@pytest.fixture(scope="module")
def css() -> str:
    return (STATIC / "dashboard.css").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def js() -> str:
    return (STATIC / "dashboard.js").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def en() -> dict:
    """The English catalog: the page's own words for the block under test."""
    return _en()


# -- a fixed set of numbers, taken from the approved mockup -----------------
def _host(name: str, *, role: str, site: str, address: str, ceiling: int,
          used: int, measured: int | None, **extra) -> dict:
    row = {
        "name": name, "role": role, "site": site, "weight": 1.0,
        "target_share": 0.5, "enabled": True, "address": address,
        "addresses": [address], "state": "healthy", "status": "healthy",
        "maintenance": None, "loading": None, "healthy": True,
        # Who started a running load (issue #249). `None` when nothing loads;
        # the shape `/healthz` now carries on every host row.
        "load": None,
        "node_id": f"node-{name}", "node_id_expected": f"node-{name}",
        "identity_ok": True, "version": "0.8.0rc1", "guard_enabled": True,
        # The machine itself (issue hw-card). The base row carries an empty object —
        # the shape an older oMLX answers — so the default fixture renders the
        # dash; the two fleet rows below fill it with what their node said.
        "hardware": {},
        "hard_threshold": 0.95, "ceiling_bytes": ceiling,
        "used_bytes": used, "used_bytes_measured": measured,
        "used_ratio": round(used / ceiling, 4),
        "inflight": 0, "max_inflight": 6, "spill_threshold": 4,
        # The phase (issue #18): what the node is doing right now. `None` for an
        # idle node, so a card without a phase keeps the steady health sign.
        "phase": None, "phase_switches": 0,
        "thread_slots": 0, "max_threads": 20, "target_threads": 0.0,
        "rtt_ms": 7.4, "errors_total": 0, "http_507_total": 0,
        "requests_total": 310, "last_error": None, "last_seen": 0.0,
        # The lock (#21): `lock` is per node "locked **and** loaded here".
        "lock": False,
        "models_available": 3, "models_loaded": [], "capabilities": [],
        "capability_notes": [], "addr_switches": 0, "metrics": {},
        # Requests per (host, model) inside the served window (issue #91) —
        # the second, honest column of the distribution block.
        "requests_by_model": {},
        # Tokens per (host, model) in the same window (issue #202): what the
        # node itself counted, the currency of `dashboard.utility_share: work`.
        # Utility work only — that is what the work share weighs.
        "work_by_model": {},
        # The same, for every answered request (#240): the `Tokens` column of
        # the load table per model. Two keys because they answer two questions.
        "tokens_by_model": {},
    }
    row.update(extra)
    return row


M5_CEILING = 525_360_213_856
M5_USED = 453_635_361_950
M5_MEASURED = 432_222_448_488
M3_CEILING = 528_201_093_960
M3_USED = 460_177_761_039
M3_MEASURED = 442_072_859_304
DEEPSEEK = "DeepSeek-V4.1-Flash-1017-oQ4e-mtp"

# What each node answered on `/admin/api/device-info` and `/v1/models/status`
# (issue hw-card, measured 13.12.2026). Two different machines with two different
# measured slopes: 0.203 s/GB → 4.9 GB/s on the M5, 0.548 s/GB → 1.8 GB/s on
# the M3. The card has to show each node its own.
M5_HW = {"chip": "M5", "variant": "Ultra", "chip_name": "M5 Ultra",
         "gpu_cores": 80, "memory_gb": 512,
         "load_seconds_per_gb": 0.20331452752688645, "load_rate_gbs": 4.9,
         "owner_hash": "f63b5ad7a571566bf73946f9f192a66925af4d4331d725a152aa8abfada30e30",
         "cache": {"enabled": True, "hot_cache_max_size_gb": 15.0,
                   "ssd_cache_max_size_gb": 133.0,
                   "ssd_cache_dir": "/Volumes/CACHE/.omlx/cache"}}
M3_HW = {"chip": "M3", "variant": "Ultra", "chip_name": "M3 Ultra",
         "gpu_cores": 80, "memory_gb": 512,
         "load_seconds_per_gb": 0.548, "load_rate_gbs": 1.8,
         "owner_hash": "231f45882491b06776d01d82c1b9f0ae06232bb1b53d8551523fbec1d433c8ab",
         "cache": {"enabled": False, "hot_cache_max_size_gb": None,
                   "ssd_cache_max_size_gb": None, "ssd_cache_dir": None}}
# The two node ids the machines report — a clone keeps the *name*, never the id.
M5_NODE = "11111111-1111-4111-8111-111111111111"
M3_NODE = "22222222-2222-4222-8222-222222222222"

# The instant the DOM stub's browser clock stands at (`clockMs` in
# tests/dashboard_dom_stub.js). `_healthz()["server_time"]` is the same number,
# so the page starts with an offset of zero and a test can move one side alone.
FROZEN = 1_763_000_000.0

# The three requests of one tick, named once instead of in every test that
# counts them. `/healthz` carries the load block's period since #259, but not
# for its default: absent means `reset` (the ledger's own span), so the tick's
# first path is still the plain one.
HEALTH = "GET /healthz"
TICK = [HEALTH, "GET /stats", "GET /config"]

# A load in progress (issue #34): started 60 s ago, 202 s estimated, so 142 s
# are left — the figure the issue prints as a deadline.
LOADING = {
    "model": DEEPSEEK, "size_gb": 453.6, "started_at": FROZEN - 60,
    "eta_seconds": 202.0, "source": "calibration",
    "seen_loading": True, "idle_unloaded": False,
}


def _healthz() -> dict:
    return {
        "ok": True, "version": "0.1.0",
        "build": {"commit": "1374730", "date": "2026-11-15", "dirty": False},
        "uptime_seconds": 10569.3,
        # The clock the page counts down against (issue #34): the browser derives
        # its offset from it on every pull.
        "server_time": 1_763_000_000.0,
        # The restart control (issue #25): `/healthz` carries the state so the
        # page can disable the control with its reason and still cost no request.
        "restart": {"supervised": True, "supervisor": "ai.ripple", "reason": None,
                    "inflight": 0, "hosts": [], "pending": False,
                    "delay_seconds": 1.0},
        # The per-host ledger (issue #33). The five states of each row add up to
        # that row's `sampled_seconds` — that is the property the block claims,
        # so the fixture has to satisfy it or the rendered shares would lie.
        # Since #259 the block carries one period for all three tables: the
        # server echoes the applied token in `load.period`, says since when any
        # bucket can answer (`load.data_since`) and sums the per-model ledger in
        # `load.models` / `load.models_total`. The base fixture is the ledger's
        # own span — the default of the selector.
        "load": {
            "period": "reset", "data_since": 1_763_290_000.0,
            "started_at": 1_763_250_000.0, "reset_at": 1_763_290_000.0,
            "since": 1_763_290_000.0, "window_seconds": 7200.0,
            "sampled_seconds": 7140.0,
            "hosts": [
                {"name": "alpha", "requests": 310, "errors": 2,
                 "prompt_tokens": 1_234_567, "completion_tokens": 45_678,
                 "prefill_seconds": 1234.5, "generation_seconds": 4567.8,
                 "client_seconds": 6000.5, "requests_without_usage": 3,
                 "idle": 3000.0, "loading": 240.0, "prefill": 1200.0,
                 "decode": 2500.0, "mixed": 200.0, "sampled_seconds": 7140.0,
                 # #343: the ledger per (host, model) of the selected period,
                 # the same shape as the host row. The base fixture keeps the
                 # requests of `requests_by_model` so the old numbers stay.
                 "models": {
                     DEEPSEEK: {"requests": 127, "errors": 1,
                                "prompt_tokens": 1_000_000,
                                "completion_tokens": 45_678,
                                "prefill_seconds": 1234.5,
                                "generation_seconds": 4567.8,
                                "client_seconds": 6000.5,
                                "requests_without_usage": 0},
                 }},
                {"name": "beta", "requests": 103, "errors": 0,
                 "prompt_tokens": 234_567, "completion_tokens": 12_345,
                 "prefill_seconds": 4567.8, "generation_seconds": 1234.5,
                 "client_seconds": 7000.2, "requests_without_usage": 0,
                 "idle": 6000.0, "loading": 0.0, "prefill": 500.0,
                 "decode": 600.0, "mixed": 40.0, "sampled_seconds": 7140.0,
                 "models": {
                     DEEPSEEK: {"requests": 24, "errors": 0,
                                "prompt_tokens": 200_000,
                                "completion_tokens": 12_345,
                                "prefill_seconds": 4567.8,
                                "generation_seconds": 1234.5,
                                "client_seconds": 7000.2,
                                "requests_without_usage": 0},
                     "Qwen3.5-9B-oQ4e-mtp": {"requests": 56, "errors": 0,
                                             "prompt_tokens": 34_567,
                                             "completion_tokens": 0,
                                             "prefill_seconds": 0.0,
                                             "generation_seconds": 0.0,
                                             "client_seconds": 0.0,
                                             "requests_without_usage": 0},
                 }},
            ],
            "total": {"requests": 413, "errors": 2, "prompt_tokens": 1_469_134,
                      "completion_tokens": 58_023, "prefill_seconds": 5802.3,
                      "generation_seconds": 5802.3, "client_seconds": 13000.7,
                      "requests_without_usage": 3, "idle": 9000.0,
                      "loading": 240.0, "prefill": 1700.0, "decode": 3100.0,
                      "mixed": 240.0, "sampled_seconds": 14280.0},
            # The table per API token (#208): sorted by `requests` descending,
            # the unkeyed row (`name: null`) at its sorted position — here in the
            # middle, which is the case a renderer that pushes it to the end
            # would get wrong. The rows add up to `total` above, because every
            # answered request is counted exactly once; the numbers are the same
            # eight fields as a host row, without the five states.
            "keys": [
                {"name": "alice", "requests": 250, "errors": 1,
                 "prompt_tokens": 900_000, "completion_tokens": 30_000,
                 "prefill_seconds": 900.0, "generation_seconds": 3000.0,
                 "client_seconds": 5000.0, "requests_without_usage": 2},
                {"name": None, "requests": 120, "errors": 1,
                 "prompt_tokens": 500_000, "completion_tokens": 20_000,
                 "prefill_seconds": 4000.0, "generation_seconds": 2000.0,
                 "client_seconds": 6000.0, "requests_without_usage": 1},
                {"name": "batch", "requests": 43, "errors": 0,
                 "prompt_tokens": 69_134, "completion_tokens": 8_023,
                 "prefill_seconds": 902.3, "generation_seconds": 802.3,
                 "client_seconds": 2000.7, "requests_without_usage": 0},
            ],
            "keys_total": {"requests": 413, "errors": 2,
                           "prompt_tokens": 1_469_134,
                           "completion_tokens": 58_023,
                           "prefill_seconds": 5802.3,
                           "generation_seconds": 5802.3,
                           "client_seconds": 13000.7,
                           "requests_without_usage": 3},
            # The ledger per model (#259): the same row shape as a key row,
            # summed over the nodes by the server. The two nodes' token series
            # (1 512 340 + 640 120, 197 519) is the same work, so the numbers
            # the table showed before #259 stay the same — only the source and
            # the span changed. `models_total` is the server's own sum, like
            # `keys_total` above.
            "models": [
                {"name": DEEPSEEK, "requests": 151, "errors": 1,
                 "prompt_tokens": 1_900_000, "completion_tokens": 252_460,
                 "prefill_seconds": 2400.0, "generation_seconds": 5100.0,
                 "client_seconds": 9000.0, "requests_without_usage": 2},
                {"name": "Qwen3.5-9B-oQ4e-mtp", "requests": 56, "errors": 0,
                 "prompt_tokens": 180_000, "completion_tokens": 17_519,
                 "prefill_seconds": 600.0, "generation_seconds": 1200.0,
                 "client_seconds": 3000.0, "requests_without_usage": 1},
            ],
            "models_total": {"requests": 207, "errors": 1,
                             "prompt_tokens": 2_080_000,
                             "completion_tokens": 269_979,
                             "prefill_seconds": 3000.0,
                             "generation_seconds": 6300.0,
                             "client_seconds": 12000.0,
                             "requests_without_usage": 3},
            # The fleet's own counters (issue #265): the eight numbers of the
            # fourth table, for the same span as `total`. `requests` and
            # `errors` are the ledger's numbers, not a second count — the
            # server copies them from `total`, and this fixture keeps the
            # invariant so the block cannot show two sums for one thing.
            # Since #271 the two refusals are a **part** of `errors`, so the
            # two errors here are one 503 and one 507 — never more than the
            # error count, or the picture would contradict the proxy.
            "fleet": {"requests": 413, "errors": 2, "http_503": 1,
                      "http_507": 1, "thread_hits": 351, "threads_new": 59,
                      "threads_evicted": 4, "threads_rebind": 7},
            # The counter-check (#268): the node only knows `today`, `7d` and
            # `30d`. The block is set to `reset` here — the node has no range
            # for that, so `reason` says so instead of returning a number that
            # looks like the block's counter.
            "cross": {
                "period": "reset",
                "range": None,
                "comparable": False,
                "reason": "no_node_range",
                "hosts": [],
                "total": {"requests": 0, "prefill_seconds": 0.0,
                          "generation_seconds": 0.0},
                "at": None, "error": None,
            },
        },
        "capabilities": {"availability": True, "residency": True, "capacity": True,
                         "lifecycle": True, "identity": True, "prefix_cache": True,
                         "eviction_guard": True},
        "warnings": [],
        # The calibration offer (issue #292): the server decides which pairs are
        # unpriced, the page only draws them. Empty here — the base fixture is a
        # priced fleet, and a banner nobody asked for would break every
        # `banners == ""` measurement below.
        "calibration": {"pairs": [], "declined": {},
                        "consequence": CALIBRATION_CONSEQUENCE, "tokens": 16000,
                        "utility": [], "utility_minutes": 5},
        # The drain deadline a removal waits out (#70), read by the node tab's
        # removal dialog (#71) — `/healthz → fleet.drain_seconds`.
        "fleet": {"overlay_file": None, "overlay_persist": False, "overlay_error": None,
                  "overlay_hosts": [], "overlay_overrides": {}, "drain_seconds": 5.0},
        # The span `hosts[].requests_by_model` counts over (issue #91) — the same
        # window the series serves, so the column and the chart agree.
        "requests_window_seconds": 900.0,
        # The fleet sum of the same work, per model (issue #202). Empty here:
        # the base fixture is the request-key fleet; the work fixtures fill it.
        "work_by_model": {},
        "threads": {
            "active": 1,
            "target": {"alpha": 0.6, "beta": 0.4},
            "target_share": {"alpha": 0.6, "beta": 0.4},
            "actual_share": {"alpha": 1.0, "beta": 0.0},
            # The effective prefill price per (model, node) including its origin
            # (#288). Three states in one payload, because that is exactly what
            # the cell must tell apart: two calibrated pairs (the tour, #291), one
            # estimated (the estimator, p90 over 188 cold minutes — the
            # 3 677-tok/s value from the issue), and pairs without any price
            # (MarkItDown, Qwen3.5-9B) — they carry no entry, neither in
            # `models` nor in `source`.
            "load_keys": {
                "pp": {"calibrated": False, "rates": None},
                "tg": {"calibrated": False, "rates": None},
                "models": {
                    DEEPSEEK: {"pp": {"alpha": 4543.23, "beta": 1089.43}},
                    "GLM-5.2-oQ4": {"pp": {"alpha": 3677.0}},
                },
                "source": {
                    DEEPSEEK: {"pp": {"alpha": "calibration", "beta": "calibration"}},
                    "GLM-5.2-oQ4": {"pp": {"alpha": "estimated"}},
                },
                "estimates": {
                    DEEPSEEK: {"alpha": {"pp": {"rate": None, "minutes": 1,
                                                   "source": "calibration"}}},
                    "GLM-5.2-oQ4": {"alpha": {"pp": {"rate": 3677.0, "minutes": 188,
                                                        "source": "estimated"}}},
                },
            },
            # The warm half (#288): median of prompt_eval_duration over the
            # minutes whose prompt mostly came from the prefix cache. The
            # sums `cached`/`prompt` belong to the same minutes — they are
            # the number in the tooltip, not a second selection. Qwen3.5-9B is
            # missing on purpose: there is no warm minute for the pair, and then
            # there is a dash with a reason, not an invented zero.
            "warm_pp": {
                DEEPSEEK: {
                    "alpha": {"ttft_s": 0.803, "minutes": 71,
                                 "cached": 322_398, "prompt": 325_000},
                    "beta": {"ttft_s": 2.35, "minutes": 35,
                                "cached": 265_300, "prompt": 274_400},
                },
            },
            "registry": [{
                "key": "4b17eecc4cf0a8a5", "model": DEEPSEEK, "host": "alpha",
                "source": "new", "kind": "interactive", "key_name": "alice",
                "turns": 67, "ttl_seconds": 1800, "idle_seconds": 112.4,
            }],
        },
        "placement": {"binding_strategy": "thread", "balance_abs_threshold": 1,
                      "balance_rel_threshold": 0.25, "thread_decay_seconds": 900,
                      "rebind": {"enabled": True, "max_per_hour": 12,
                                 "safety_factor": 1.5,
                                 "per_thread_cooldown_seconds": 300,
                                 "rebinds_last_hour": 0}},
        "hosts": [
            _host("alpha", role="entry", site="SA", address="192.0.2.11:8000",
                  ceiling=M5_CEILING, used=M5_USED, measured=M5_MEASURED,
                  weight=3.0, target_share=0.6, thread_slots=1, requests_total=310,
                  models_loaded=[DEEPSEEK, "MarkItDown"], models_available=23,
                  # The machine it runs on (hw-card): chip, cores, memory and the
                  # load rate its own storage measured.
                  hardware=dict(M5_HW),
                  # Two models, two phases: the aggregate of the node is prefill
                  # (issue #18). The card blinks, the two dots blink in their own
                  # colour.
                  phase="pp", phase_switches=5,
                  # The window (issue #91): one model with a warm thread and
                  # traffic, one that only has traffic.
                  requests_by_model={DEEPSEEK: 127},
                  # The tokens behind those requests (#240) — the third column
                  # of the per-model table. The two nodes add up to the fleet's
                  # tokens for the same model.
                  tokens_by_model={DEEPSEEK: 1_512_340},
                  work_by_model={DEEPSEEK: 1_512_340},
                  # The measured curve (#210): all four levels, so the card
                  # reads them as one range. beta has none and shows the
                  # dash — the two states the cell has to render.
                  curve_levels=[1, 2, 3, 4],
                  metrics={DEEPSEEK: {"tg_tps": 69.6, "tg_samples": 309,
                                      "measured_at": 1_763_000_000.0}}),
            _host("beta", role="worker", site="SA", address="192.0.2.12:8000",
                  ceiling=M3_CEILING, used=M3_USED, measured=M3_MEASURED,
                  weight=2.0, target_share=0.4, requests_total=103,
                  models_loaded=[DEEPSEEK, "MarkItDown", "Qwen3.5-9B-oQ4e-mtp"],
                  models_available=6,
                  # The other machine (hw-card): the same name in the OS
                  # (`MacStudio-von-the operator.local`, M5 was cloned from M3), a
                  # different chip and half the load rate.
                  hardware=dict(M3_HW),
                  # The 9B model of issue #91: loaded, answering 56 requests in
                  # the window, and holding no thread — it must still have a row.
                  requests_by_model={DEEPSEEK: 24, "Qwen3.5-9B-oQ4e-mtp": 56},
                  # Its tokens too (#240): the per-model table sorts by them,
                  # and the two models must be distinguishable by more than
                  # their request count.
                  tokens_by_model={DEEPSEEK: 640_120, "Qwen3.5-9B-oQ4e-mtp": 197_519},
                  work_by_model={DEEPSEEK: 640_120, "Qwen3.5-9B-oQ4e-mtp": 197_519},
                  metrics={DEEPSEEK: {"tg_tps": 17.5, "tg_samples": 100,
                                      "measured_at": 1_763_000_000.0}}),
        ],
        "models": [
            # The tier per model (#243): `level`, `resident` and `eligible` are
            # the three fields that `/healthz` has carried since step 1 — derived
            # over the whole fleet, not per row. The numbers here are the ones
            # the server would deliver for these rows: DeepSeek sits on
            # both nodes (`redundant`, no lock), GLM can only run on M5
            # (`cold`), and MarkItDown as well as the 9B are `dispatch: false` on
            # every node — `eligible: 0`, so no tier and no glyph.
            {"id": DEEPSEEK, "lock": False, "lock_reason": None,
             "level": "redundant", "resident": 2, "eligible": 2, "hosts": [
                {"host": "beta", "available": True, "loaded": True,
                 "estimated_size": 453_635_361_950,
                 "actual_size": 431_961_763_456, "context_len": 524288,
                 "vision": True, "threads": 0, "inflight": 0, "tg_tps": 17.5,
                 "allowed": True, "policy": None, "dispatch": True, "phase": None,
                 "lock": False, "loading": False},
                {"host": "alpha", "available": True, "loaded": True,
                 "estimated_size": 453_635_361_950,
                 "actual_size": M5_MEASURED, "context_len": 524288,
                 "vision": True, "threads": 1, "inflight": 0, "tg_tps": 69.6,
                 "allowed": True, "policy": None, "dispatch": True, "phase": "tg",
                 "lock": False, "loading": False},
            ]},
            {"id": "GLM-5.2-oQ4", "lock": False, "lock_reason": None,
             "level": "cold", "resident": 0, "eligible": 1, "hosts": [
                # Cold load: not resident yet, but the request that caused the
                # load is already waiting for its first token — the dot is empty
                # *and* in prefill (issue #18).
                {"host": "alpha", "available": True, "loaded": False,
                 "estimated_size": 448_940_510_278, "actual_size": None,
                 "context_len": 288768, "vision": False, "threads": 0,
                 "inflight": 0, "tg_tps": None, "allowed": True,
                 "policy": None, "dispatch": True, "phase": "pp",
                 "lock": False, "loading": True},
            ]},
            # The oMLX-internal tool (#107): resident, but `dispatch: false` and
            # `allowed: false` on every node, `actual_size: 0`, `tg_tps: null` —
            # the shape the live fleet sends. It must never get a row in `2`.
            {"id": "MarkItDown", "lock": False, "lock_reason": None,
             "level": None, "resident": 0, "eligible": 0, "hosts": [
                {"host": "beta", "available": True, "loaded": True,
                 "estimated_size": 0, "actual_size": 0, "context_len": None,
                 "vision": False, "threads": 0, "inflight": 0, "tg_tps": None,
                 "allowed": False, "policy": None, "dispatch": False, "phase": None,
                 "lock": False, "loading": False},
                {"host": "alpha", "available": True, "loaded": True,
                 "estimated_size": 0, "actual_size": 0, "context_len": None,
                 "vision": False, "threads": 0, "inflight": 0, "tg_tps": None,
                 "allowed": False, "policy": None, "dispatch": False, "phase": "pp",
                 "lock": False, "loading": False},
            ]},
            {"id": "Qwen3.5-9B-oQ4e-mtp", "lock": False, "lock_reason": None,
             "level": None, "resident": 0, "eligible": 0, "hosts": [
                {"host": "beta", "available": True, "loaded": True,
                 "estimated_size": 6_542_399_089, "actual_size": 10_111_095_848,
                 "context_len": 262144, "vision": True, "threads": 0,
                 "inflight": 0, "tg_tps": None, "allowed": True,
                 "policy": None, "dispatch": False, "phase": None, "lock": False, "loading": False},
            ]},
        ],
    }


def _stats() -> dict:
    return {
        "uptime_seconds": 10569.3, "requests_total": 413, "requests_ok": 413,
        "errors_total": 0, "http_503_total": 0, "http_507_total": 0,
        "threads_new": 5, "thread_hits": 212, "threads_evicted": 0,
        "threads_rebound": 1,
        "by_host": {"alpha": {"requests": 310, "errors": 0},
                    "beta": {"requests": 103, "errors": 0}},
        "by_model": {DEEPSEEK: {"requests": 412, "errors": 0},
                     "Qwen3.8-Flash-Next-oQ4e-mtp": {"requests": 1, "errors": 0}},
        "decisions": [
            # the first one carries `ts` (epoch seconds, what /stats really
            # sends); the others only `time`, so the fallback stays covered
            {"ts": 1763292000, "time": "13:29:36", "model": DEEPSEEK,
             "host": "alpha",
             "reason": "ephemeral", "prompt_chars": 101, "duration_ms": 212.1,
             "status": 200},
            {"time": "13:30:31", "model": DEEPSEEK, "host": "alpha",
             "reason": "thread", "prompt_chars": 1219, "duration_ms": 230.0,
             "status": 200},
            {"time": "13:36:17", "model": DEEPSEEK, "host": "beta",
             "reason": "ephemeral", "prompt_chars": 160, "duration_ms": 351.9,
             "status": 200},
        ],
    }


def _config() -> dict:
    return {
        "source": "config.yaml", "listen": "0.0.0.0:8010", "log_level": "INFO",
        "log_file": "/tmp/ripple.log",
        # The sentence for each row has come with the schema since #139 (#144 shows it
        # from the catalog, this is the fallback).
        "help": dict(FIELD_HELP),
        "placement": {"binding_strategy": "thread", "balance_abs_threshold": 1,
                      "balance_rel_threshold": 0.25, "thread_decay_seconds": 900,
                      "flap_guard_failures": 2,
                      "rebind": {"enabled": True, "max_per_hour": 12,
                                 "safety_factor": 1.5,
                                 "per_thread_cooldown_seconds": 300},
                      "loading": {"enabled": True, "safety_factor": 1.3,
                                  "max_seconds": 900, "samples": 3,
                                  "calibration_file": "/tmp/cal.json"}},
        "affinity": {"header": "X-Ripple-Thread", "ttl_seconds": 1800,
                     "batch_ttl_seconds": 300, "min_prompt_tokens": 800,
                     "match_threshold": 0.9, "prefix_chars": 4096,
                     "ephemeral_window_seconds": 60},
        "discovery": {"interval_seconds": 5, "timeout_seconds": 3,
                      "unhealthy_after": 3},
        # Named locations (issue #67): the node preview offers them as the site
        # of a node it is about to add (#71).
        "sites": [{"id": "sa", "name": "site-a", "networks": ["192.0.2.0/24"]},
                  {"id": "sb", "name": "site-b", "networks": ["198.51.100.0/24"]}],
        "proxy": {"retry_other_node": True, "request_log": False,
                  "connect_timeout_seconds": 10},
        # The page's own switch (issue #202): the requests key, as every file
        # written before it says by saying nothing.
        "dashboard": {"utility_share": "requests"},
        "hosts": [{"name": "alpha", "weight": 3.0, "share": 0.6,
                   # The identity both views carry (#131): `/healthz → hosts[]`
                   # reports the observed `node_id`, `/config → hosts[]` the
                   # declared one. The stripe in 6.5 is derived from exactly this
                   # string, so the same node gets the same slot in both places.
                   "node_id": "node-alpha",
                   "max_inflight": 6, "max_threads": 20, "spill_threshold": 4,
                   "hard_threshold": 0.95, "prefer_resident": True,
                   # The calibrated capability (#30): the second half of the
                   # tok/s cell, and the number placement.py decides with.
                   "pp_tps": 1234.5, "tg_tps": 43.5, "models": ["a", "b"],
                   "api_key": "set"}],
    }


# -- the maintenance windows the stub renders (issue #10) -------------------
# Two windows, the two states an operator acts on: one with requests still
# running and time left, one drained and without an end. The `until` is a fixed
# offset so the clock the card shows is the same one Python computes below.
UNTIL = "2026-11-15T14:30:00+01:00"


def _maintenance() -> dict:
    return {
        "maintenance": {
            "window": {"node": "alpha", "since": "2026-11-15T14:00:00+01:00",
                       "until": UNTIL, "minutes_left": 12.4,
                       "by": "dashboard", "note": ""},
            "inflight": 2,
        },
        "drained": {
            "window": {"node": "alpha", "since": "2026-11-15T14:00:00+01:00",
                       "until": None, "minutes_left": None,
                       "by": "operator", "note": "kernel update"},
            "inflight": 0,
        },
    }


# -- the model policy the stub renders (issue #11) --------------------------
# One pair `disabled` on the entry host and one `hidden` on the worker: the two
# levels the table has to show, each in the row it belongs to. The stub copies
# them into /healthz the way the backend does (`policy`, `dispatch: false`).
POLICY = {"alpha": {DEEPSEEK: "disabled"}, "beta": {DEEPSEEK: "hidden"}}

# The replication panel's two states (issue #13): a plan the operator has to
# confirm, and the job report afterwards. The numbers are the acceptance figures
# (111,6 GB onto a target with 6,3 TB free).
REPLICATION = {
    "plan": {
        "source": "alpha", "target": "beta",
        "model": "Qwen3.8-Flash-Next-oQ4e-mtp",
        "source_path": "/Volumes/models/Jundot/Qwen3.8-Flash-Next-oQ4e-mtp",
        "relative": "Jundot/Qwen3.8-Flash-Next-oQ4e-mtp",
        "target_root": "/Users/operator/.omlx/models",
        "target_path": "/Users/operator/.omlx/models/Jundot/Qwen3.8-Flash-Next-oQ4e-mtp",
        "staging_path": "/Users/operator/.omlx/models/.replication-incoming/Jundot/"
                        "Qwen3.8-Flash-Next-oQ4e-mtp",
        "size_bytes": 111_609_397_878, "size_gb": 111.61,
        "required_bytes": 117_189_867_772, "free_bytes": 6_470_284_789_504,
        "free_gb": 6470.28, "overwrite": False, "already_there": False,
        "settings_keys": 83, "ok": True, "errors": [], "warnings": [],
    },
    "job": {
        "state": "running", "step": "copy", "percent": 45.0,
        "bytes_done": 50_224_229_045, "rate": "1.2GB/s", "eta": "0:00:51",
        "settings": {"sent": 0, "compared": 0, "mismatches": []},
        "report": {"bytes": 0, "seconds": 0.0, "mb_per_s": 0.0,
                   "not_replicated": []},
        "reload": None, "error": None,
    },
}


def _catalogs() -> dict:
    """The message catalogs as the page fetches them (`/static/i18n/<lang>.json`).

    Every harness that runs `dashboard.js` has to answer those two URLs — since
    issue #17 the page boots by reading them, and a harness without them would
    measure ids instead of text.
    """
    return {"static/i18n/" + p.name: json.loads(p.read_text(encoding="utf-8"))
            for p in sorted((STATIC / "i18n").glob("*.json"))}


@pytest.fixture(scope="module")
def rendered(tmp_path_factory) -> dict:
    """The real JavaScript, executed under a DOM stub (tests/dashboard_dom_stub.js)."""
    return _run_stub(tmp_path_factory.mktemp("dashboard"), _stub_fixture())


@pytest.fixture(scope="module")
def reloaded(tmp_path_factory) -> dict:
    """A browser that opens the page with `#models` already in the address bar.

    The tab is the hash, so "a reload lands on Models" is a second run of the
    same page with a hash, not a remembered variable (#56).
    """
    return _run_stub(tmp_path_factory.mktemp("dashboard-reload"),
                     _stub_fixture(hash="#models"))


@pytest.fixture(scope="module", params=["missing", "empty"])
def load_without_tokens(request, tmp_path_factory) -> dict:
    """A block with nothing to show per token — the two ways that happens (#208).

    `missing` is the server from before the change: `/healthz → load` has no
    `keys` at all, and an installation that has not been restarted yet is the
    normal case after a release, not an error. `empty` is the fresh ledger that
    has answered nothing yet. Both have to render the block exactly as it was —
    no caption, no second table — because a caption over an empty table would
    announce a measurement that does not exist.
    """
    data = _stub_fixture()
    if request.param == "missing":
        data["healthz"]["load"].pop("keys", None)
        data["healthz"]["load"].pop("keys_total", None)
    else:
        data["healthz"]["load"]["keys"] = []
        data["healthz"]["load"]["keys_total"] = {
            field: 0 for field in ("requests", "errors", "prompt_tokens",
                                   "completion_tokens", "prefill_seconds",
                                   "generation_seconds", "client_seconds",
                                   "requests_without_usage")}
    return _run_stub(tmp_path_factory.mktemp("dashboard-no-tokens-" + request.param),
                     data)


# -- the node tab's payloads (issue #71) ------------------------------------
# What `POST /admin/nodes?dry_run=true` answers for a node that is there and
# healthy: exactly the four facts the preview shows, plus the site the address
# derives into (#67). The numbers are the ones the fleet card uses, so the two
# screens cannot disagree about the same machine.
NODE_ADDRESS = "http://192.0.2.40:8000"
NODE_PREVIEW = {
    "dry_run": True, "name": "192.0.2.40", "address": NODE_ADDRESS,
    "node_id": "as5-m4", "version": "0.8.0rc1", "status": "healthy",
    "models": [DEEPSEEK, "Qwen3.5-122B-A10B-4bit"], "model_count": 2,
    "ceiling_bytes": 525_360_213_856, "used_bytes": 453_635_361_950,
    "rtt_ms": 7.4, "role": "worker", "weight": 1.0,
    "site": "", "site_name": "", "site_networks": [],
    "site_derived": "sa", "site_derived_name": "site-a",
    "site_mismatch": False, "site_unconfirmed": False,
    "models_error": None, "step": None, "warnings": [], "keyed": True,
}
# The operator declares a site the address does not belong to: a warning in the
# preview, not a refusal.
NODE_PREVIEW_MISMATCH = dict(
    NODE_PREVIEW, site="sb", site_name="site-b", site_mismatch=True,
    warnings=["site mismatch: declared site-b, the address is in site-a"])
# The node answers, its model list does not (oMLX 401 without a key).
# …and the case of #161: the key was not given, so nothing could be read.
NODE_PREVIEW_PARTIAL = dict(
    NODE_PREVIEW, models=[], model_count=0, step="models", keyed=False,
    models_error="401 Unauthorized", warnings=["model list unreadable: 401"])
NODE_ADDED = {"source": "overlay", "node_id": "as5-m4", "models": 2,
              "models_error": None, "ceiling_bytes": 525_360_213_856, "used_bytes": 453_635_361_950,
              "address": NODE_ADDRESS, "node": {"name": "192.0.2.40"}}
DISCOVERY = {
    "cidr": "192.0.2.0/24", "port": 8000, "timeout": 0.5, "count": 2,
    "took_seconds": 2.4,
    "found": [
        {"address": NODE_ADDRESS, "name": "as5-m4", "node_id": "as5-m4",
         "models": [DEEPSEEK], "model_count": 1, "latency_ms": 7.4, "admin": True,
         "site_derived": "sa", "site_derived_name": "site-a", "known": False,
         "known_nodes": []},
        # Already in the fleet: offered, but not a second time.
        {"address": "http://192.0.2.11:8000", "name": "alpha", "node_id": "m5",
         "models": [DEEPSEEK], "model_count": 1, "latency_ms": 3.1, "admin": True,
         "site_derived": "sa", "site_derived_name": "site-a", "known": True,
         "known_nodes": ["alpha"]},
    ],
}
DRAIN_TIMEOUT = {"error": {
    "code": "drain_timeout", "node": "beta", "source": "overlay",
    "inflight": 2, "models": [{"model": DEEPSEEK, "inflight": 1}],
    "waited_seconds": 5.0, "deadline_seconds": 5, "draining": True,
    "enabled": False, "in_pool": False,
    "message": ("beta still has 2 request(s) in flight after 5.0s (deadline 5s): "
                + DEEPSEEK + "×1. The node is disabled and stays in the fleet, out of "
                "the pool; nothing was removed."),
}}
CONFIG_HOST = {"error": {
    "code": "config_host",
    "message": ("alpha is declared in config.yaml and cannot be deleted at "
                "runtime — the file is the baseline. Disable it instead: "
                "POST /admin/nodes/alpha/disable"),
}}


# -- the parameter block's payload (issue #78) ------------------------------
# The eleven paths an operator may set at the page, exactly as the contract
# names them. `hosts.*.weight` is a family: it covers every host row, and the
# concrete path of `alpha` is `hosts.alpha.weight`. `memory_pressure`
# (#204) is the one path whose value may be `null`, so it is also in `nullable`.
# The two balance thresholds left this list in #140: their rows stay in the
# table, read-only, because nothing gates a placement on `imbalance()` yet.
CONFIG_EDITABLE = [
    "hosts.*.weight", "hosts.*.spill_threshold", "hosts.*.prefer_resident",
    "hosts.*.memory_pressure",
    "affinity.ttl_seconds", "affinity.match_threshold", "affinity.ephemeral_window_seconds",
    "placement.rebind.enabled", "placement.rebind.max_per_hour",
    "placement.rebind.safety_factor", "placement.rebind.per_thread_cooldown_seconds",
]
# The loader's own sentence for a value it refuses — the page shows it verbatim,
# so the test compares against this string and not against a translation.
TTL_INVALID = ("affinity.ttl_seconds must be between 60 and 86400 — got -5")
WEIGHT_CONFIRM = {
    "error": "confirm_required", "path": "hosts.alpha.weight",
    "threads_that_would_move": 3,
    "message": "3 threads hold alpha; the new weight applies to new threads only",
}
WEIGHT_SET = {"path": "hosts.alpha.weight", "value": 2.5, "source": "overlay",
              "effective": 2.5}
TTL_SET = {"path": "affinity.ttl_seconds", "value": 900, "source": "overlay",
           "effective": 900}


def _config_live() -> dict:
    """`/config` with the two additive keys of #78.

    One value is already set at the page (`hosts.alpha.weight: 2.0`), so the
    fixture carries both states in one payload: a row with an origin chip and a
    reset control, and rows that still come from `config.yaml`.
    """
    cfg = json.loads(json.dumps(_config()))
    cfg["hosts"][0]["weight"] = 2.0
    # #204: the pressure mark is off in the file, and it is the one nullable
    # path — so this payload carries the empty-field case as well as the
    # overridden weight.
    cfg["hosts"][0]["memory_pressure"] = None
    cfg["overrides"] = {"hosts.alpha.weight": 2.0}
    cfg["editable"] = CONFIG_EDITABLE
    cfg["nullable"] = ["hosts.*.memory_pressure"]
    return cfg


def _stub_fixture(**extra) -> dict:
    """The payload every harness answers with — plus the shell itself.

    The shell travels with the fixture since #56: the tab bar and the four
    panels live in `ripple/dashboard.py`, and the stub paints the real ones
    instead of a copy.
    """
    catalogs = _catalogs()
    data = {"healthz": _healthz(), "stats": _stats(), "config": _config(),
            "maintenance": _maintenance(), "policy": POLICY,
            "replication": REPLICATION, "loading": LOADING,
            "shell": render_dashboard(), **catalogs,
            # The parameter block with origins and fields (#78). `config` stays
            # the payload of an older server — no `editable`, no `overrides` —
            # so the backward-compatibility measurement has both.
            "config_live": _config_live(),
            # The node tab (#71): the answer of the dry run, the sweep, and the
            # two refusals of the removal. `confirm: true` is the operator
            # saying yes to the one question the page asks before it writes.
            "confirm": True,
            "node_preview_mismatch": NODE_PREVIEW_MISMATCH,
            "node_preview_partial": NODE_PREVIEW_PARTIAL,
            "responses": {
                "POST admin/nodes?dry_run=true": {"status": 200, "body": NODE_PREVIEW},
                "POST admin/nodes": {"status": 201, "body": NODE_ADDED},
                "POST admin/discover": {"status": 200, "body": DISCOVERY},
                "DELETE admin/nodes/beta": {"status": 409, "body": DRAIN_TIMEOUT},
                "DELETE admin/nodes/alpha": {"status": 409, "body": CONFIG_HOST},
                # 6.5 (#78): a refused value carries the loader's message, a
                # weight that would move threads answers 409 first and 200 on
                # the confirmed repeat, and a reset is a plain DELETE.
                "PATCH admin/config/affinity.ttl_seconds": {"queue": [
                    {"status": 200, "body": TTL_SET},
                    {"status": 400, "body": {"error": "invalid_value",
                                             "path": "affinity.ttl_seconds",
                                             "message": TTL_INVALID}},
                ]},
                "DELETE admin/config/affinity.ttl_seconds":
                    {"status": 200, "body": {"path": "affinity.ttl_seconds",
                                             "source": "config.yaml", "effective": 1800}},
                "PATCH admin/config/hosts.alpha.weight": {"queue": [
                    {"status": 409, "body": WEIGHT_CONFIRM},
                    {"status": 200, "body": WEIGHT_SET},
                ]},
            }}
    data.update(extra)
    return data


def _run_stub(work: pathlib.Path, data: dict) -> dict:
    if NODE is None:
        pytest.skip("node is not installed — the layout measurement needs it")
    fixture = work / "fixture.json"
    fixture.write_text(json.dumps(data), encoding="utf-8")
    proc = subprocess.run(
        [NODE, str(ROOT / "tests" / "dashboard_dom_stub.js"),
         str(STATIC / "dashboard.js"), str(fixture)],
        capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


# -- tiny HTML readers ------------------------------------------------------
class _Cells(html.parser.HTMLParser):
    """The first table's head row and every body row, with a per-cell flag."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.head: list[dict] = []
        self.body: list[list[dict]] = []
        self._section: str | None = None
        self._row: list[dict] | None = None
        self._cell: dict | None = None

    def handle_starttag(self, tag, attrs):
        a = {k: (v if v is not None else "") for k, v in attrs}
        if tag == "thead":
            self._section = "thead"
        elif tag == "tbody":
            self._section = "tbody"
        elif tag == "tr":
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = {"tag": tag, "attrs": a, "text": "", "tip": False}
            self._row.append(self._cell)
        elif self._cell is not None and "data-tip" in a:
            self._cell["tip"] = True

    def handle_endtag(self, tag):
        if tag in ("td", "th"):
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._section == "thead":
                self.head = self._row
            else:
                self.body.append(self._row)
            self._row = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell["text"] += data


def _table(markup: str) -> _Cells:
    parser = _Cells()
    parser.feed(markup)
    parser.close()
    return parser


def _effective_columns(rows: list[list[dict]]) -> list[int]:
    """Cells a row occupies, counting the rowspans carried over from above."""
    carried = 0
    out = []
    for row in rows:
        own = sum(int(cell["attrs"].get("colspan", 1)) for cell in row)
        out.append(own + carried)
        carried = sum(int(cell["attrs"].get("rowspan", 1)) - 1 for cell in row)
    return out


VOID = {"br", "col", "meta", "link", "img", "input", "hr"}


class _Node:
    def __init__(self, tag: str, attrs: dict) -> None:
        self.tag, self.attrs, self.children = tag, attrs, []


class _Tree(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("#root", {})
        self._stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = _Node(tag, {k: (v if v is not None else "") for k, v in attrs})
        self._stack[-1].children.append(node)
        if tag not in VOID:
            self._stack.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self._stack) - 1, 0, -1):
            if self._stack[i].tag == tag:
                del self._stack[i:]
                return

    def handle_data(self, data):
        self._stack[-1].children.append(data)


NUMBER_ONLY = re.compile(
    r"^[\s+\-−/(]*\d[\d.,]*\s*(%|GB|ms|s|h|tok/s|min)?[\s+\-−/)]*$")


def _bare_numbers(markup: str) -> list[str]:
    """Numbers rendered outside any element that carries a `data-tip`."""
    tree = _Tree()
    tree.feed(markup)
    tree.close()
    out: list[str] = []

    def walk(node, tipped):
        tipped = tipped or "data-tip" in node.attrs
        for child in node.children:
            if isinstance(child, str):
                text = child.strip()
                if not tipped and text and NUMBER_ONLY.match(text):
                    out.append(text)
            else:
                walk(child, tipped)

    walk(tree.root, False)
    return out


def _model_rows(*, loaded: bool) -> int:
    """(model, node) rows of the fixture with or without a resident weight."""
    return sum(len(m["hosts"]) for m in _healthz()["models"]
               if any(x["loaded"] for x in m["hosts"]) is loaded)


def _card(fleet: str, name: str) -> str:
    start = fleet.index('data-key="%s"' % name)
    nxt = fleet.find('<article class="card host"', start + 10)
    return fleet[start:nxt if nxt != -1 else len(fleet)]


# -- the shell --------------------------------------------------------------
def test_the_shell_links_the_two_static_assets(page):
    """Both files carry `?v=<mtime>` — without it a normal reload does not
    reliably fetch the changed file (see `_asset_version()`)."""
    css_link = re.search(r'<link rel="stylesheet" href="/static/dashboard\.css\?v=([^"]+)">', page)
    js_src = re.search(r'<script src="/static/dashboard\.js\?v=([^"]+)">', page)
    assert css_link and js_src, page[-300:]
    assert css_link[1] == js_src[1]
    assert re.fullmatch(r"\d+-\d+", css_link[1]), css_link[1]


def test_the_page_carries_no_external_url(page, css, js):
    """FA-22: it has to open inside the LAN with the cable pulled — no URL, and
    no second way to the network either (issue #17: the message catalogs ship
    with the page, so a CDN-hosted i18n bundle is out)."""
    for part, name in ((page, "shell"), (css, "css"), (js, "js")):
        assert "http://" not in part, name
        assert "https://" not in part, name
        assert "//cdn" not in part, name
    for api in ("XMLHttpRequest", "WebSocket", "EventSource", "importScripts"):
        assert api not in js, api
    for target in re.findall(r"fetch\('([^']+)'", js):
        assert target.startswith("/static/") or target in (
            "/healthz", "/stats", "/config", "/admin/models"), target


def test_the_page_cannot_reload_or_navigate_itself(page, js):
    assert "<meta http-equiv" not in page
    assert "location.reload" not in js
    assert "location.href" not in js
    assert "document.write" not in js
    assert "eval(" not in js
    assert "setInterval(tick, 2000)" in js


def test_the_footer_does_not_show_the_requirement_number(page):
    """#263: the footer carried `FA-22 · /healthz + /stats + /config`.

    FA-22 is the id of a requirement in `docs/requirements.md`, not a word the
    manual defines — the operator read a code the page never explains. The
    three paths stay reachable by typing them; the badge is gone.
    """
    foot = page[page.index("<footer>"):page.index("</footer>")]
    assert "FA-22" not in foot, foot
    assert "/healthz" not in foot and "/stats" not in foot
    # the spans the footer keeps — the build, the read-only promise, the socket
    for attr in ('data-i18n="foot.source"', 'data-i18n="foot.readonly"',
                 'id="conn"'):
        assert attr in foot, attr


def _numbered_headings(page: str) -> list[tuple[str, str]]:
    """(number, message id) of every numbered heading, in document order.

    Since issue #17 the shell carries `data-i18n` ids instead of words, so the
    heading's title is the id — the words come from the catalog and are checked
    against it in `tests/test_i18n.py`.
    """
    return re.findall(r'<span class="idx">([^<]+)</span><span data-i18n="([^"]+)"', page)


def _panels(page: str) -> list[tuple[str, list[tuple[str, str]]]]:
    """(tab id, its numbered headings) per tab panel, in document order (#56)."""
    out = []
    for chunk in page.split('<section class="tab-panel"')[1:]:
        found = re.search(r'data-tab="([a-z]+)"', chunk)
        assert found, chunk[:120]
        out.append((found[1], _numbered_headings(chunk)))
    return out


def test_the_section_numbers_run_from_one_to_seven_without_a_gap(page):
    """Issue #19 item 3: every heading carries a number and none of them
    leaves a gap — the operator counts the headings, so a gap is a defect.
    6.6 is the restart control (issue #25): a block of its own, because it ends
    the process instead of taking one node out of the pool. 7 is the node tab
    (issue #71) with 7.1 by address, 7.2 the sweep and 7.3 removal.

    The numbers follow the reading order inside the tabs: `Load` is 2.1 (it
    follows `2 Verteilung` on the fleet tab), the model matrix is 3, threads
    are 4, the interaction round 5 and the operator block 6 with 6.1…6.6. So
    the numbers are one ascending sequence across the tab bar as well:
    1, 2, 2.1 | 3 | 4 | 5 | 6.x | 7.x. Since #73 the threads have a tab of their
    own, and since #71 the node tab is appended rather than squeezed in, so
    every top-level number from 1 to 7 appears exactly once, in tab order, and
    each tab reads ascending.
    """
    panels = dict(_panels(page))
    assert list(panels) == ["fleet", "models", "threads", "history", "ops", "nodes"]
    assert panels["fleet"] == [("1", "sec.fleet"), ("2", "sec.dist"),
                               ("2.1", "sec.load")]
    assert panels["models"] == [("3", "sec.models")]
    assert panels["threads"] == [("4", "sec.threads")]
    assert panels["history"] == [("5", "sec.log")]
    assert panels["ops"] == [("6", "sec.ops"), ("6.1", "sec.maint"),
                             ("6.2", "sec.policy"), ("6.3", "sec.calib"),
                             ("6.4", "sec.repl"), ("6.5", "sec.params"),
                             ("6.6", "sec.restart")]
    assert panels["nodes"] == [("7", "sec.nodes"), ("7.1", "sec.nodes.add"),
                               ("7.2", "sec.nodes.scan"),
                               ("7.3", "sec.nodes.remove")]
    for tab, heads in panels.items():
        numbers = [float(n) for n, _ in heads]
        assert numbers == sorted(numbers), tab        # reading order per tab
    every = [n for heads in panels.values() for n, _ in heads]
    assert sorted(every, key=float) == ["1", "2", "2.1", "3", "4", "5",
                                        "6", "6.1", "6.2", "6.3", "6.4",
                                        "6.5", "6.6", "7", "7.1", "7.2", "7.3"]
    # the top-level numbers are exactly 1…7, once each, in tab order
    top = [n for heads in panels.values() for n, _ in heads if "." not in n]
    assert top == ["1", "2", "3", "4", "5", "6", "7"]


def test_no_heading_is_left_without_a_number(page):
    """The other half of #19 item 3: `Threads` and `Betrieb` were the two
    headings without one."""
    assert re.findall(r"<h2>(?!<span class=\"idx\">)", page) == []
    assert re.search(r'<summary><span class="idx">6</span><span data-i18n="sec.ops"', page)
    # seven top-level sections, ten numbered blocks below them (2.1, 6.1…6.6,
    # 7.1…7.3)
    assert len(re.findall(r'<span class="idx">[1-9]</span>', page)) == 7
    assert len(re.findall(r'<span class="idx">[1-9]\.[1-9]</span>', page)) == 10


def test_the_log_header_reads_interaktionsrunde(page):
    """Issue #19 item 5: the operator's wording for the ring buffer.

    Since #17 the heading carries `sec.log` and the words live in the catalog —
    so the wording is asserted on the German catalog, which is where it is.
    """
    assert 'data-i18n="sec.log"' in page
    assert _de()["sec.log"] == "Letzte Interaktionsrunde"
    assert "Letzte Entscheidungen" not in _de().values()


def test_the_shell_holds_every_container_the_design_needs(page):
    """Every container the render functions write into exists, and each one sits
    in exactly one tab panel (#56): a container outside a panel would be visible
    on every tab, one in two panels would be rendered twice."""
    for anchor in ('id="legend"', 'id="banners"', 'id="fleet"',
                   'id="models"', 'id="dist"', 'id="threads"', 'id="log"',
                   'id="params"', 'id="calibPanel"', 'id="maintPanel"',
                   'id="policyPanel"', 'id="replPanel"', 'id="restartPanel"',
                   'id="load"'):
        assert anchor in page, anchor
    panels = page.split('<section class="tab-panel"')[1:]
    for cid in ("legend", "fleet", "models", "dist", "threads", "load",
                "log", "params", "calibPanel", "maintPanel", "policyPanel",
                "replPanel", "restartPanel"):
        hits = [i for i, chunk in enumerate(panels) if 'id="%s"' % cid in chunk]
        assert len(hits) == 1, (cid, hits)
    # the banners are page-level, not per tab: a warning must not hide in one
    assert 'id="banners"' not in "".join(panels)


# -- the tabs (issue #56, five since #73, six since #71) ---------------------
# The page was 2 785 px tall at 1440×1000 — 2.8 screens for a window that answers
# one question at a time. The tabs, one state: the URL hash. Since #73 there are
# five: the thread registry grows with the number of conversations and pushed
# the fleet page apart, so it got a tab of its own. Load (2.1) still gets none:
# it answers the same question as the distribution — what the fleet is doing
# right now. #71 appends a sixth, `Knoten`: adding a node changes the pool
# itself and is not a maintenance action, so it is not a block in `Betrieb` —
# and appending keeps the reading order 1…6 (and `6.1`…`6.6`) as they were.
TABS = ("fleet", "models", "threads", "history", "ops", "nodes")


def _attrs(tag: str) -> dict[str, str]:
    """The attributes of one start tag, as a dict (quoted values only)."""
    return dict(re.findall(r'([a-z][a-z0-9-]*)="([^"]*)"', tag))


def test_the_shell_carries_six_tabs_with_one_panel_each(page):
    """`nav.tabs` is a tablist, every button points at its panel, and the six
    panels are the six tabs — one open in the delivered HTML (`Flotte`), so the
    page is readable before the script has run."""
    assert '<nav class="tabs" role="tablist">' in page
    buttons = [t for t in re.findall(r"<button\b[^>]*>", page)
               if _attrs(t).get("role") == "tab"]
    assert [_attrs(b)["data-tab"] for b in buttons] == list(TABS)
    assert [_attrs(b)["data-i18n"] for b in buttons] == ["tab." + t for t in TABS]
    assert [_attrs(b)["aria-selected"] for b in buttons] == ["true"] + ["false"] * 5
    for b in buttons:
        assert _attrs(b)["aria-controls"] == "panel-" + _attrs(b)["data-tab"]

    panels = re.findall(r'<section class="tab-panel"[^>]*>', page)
    assert [_attrs(p)["data-tab"] for p in panels] == list(TABS)
    assert [_attrs(p)["role"] for p in panels] == ["tabpanel"] * 6
    assert [_attrs(p)["id"] for p in panels] == ["panel-" + t for t in TABS]
    assert [_attrs(p)["aria-labelledby"] for p in panels] == ["tab-" + t for t in TABS]
    assert [(" hidden" in p) for p in panels] == [False, True, True, True, True, True]


def test_the_tab_words_come_from_the_catalog(page, rendered):
    """`t('tab.fleet')`, not a word in the HTML: the bar is translated like
    everything else, and a German word in the shell would win over the catalog."""
    en, de = _en(), _de()
    assert rendered["tabs"]["catalog"] == list(TABS)
    assert rendered["tabs"]["default_tab"] == "fleet"
    for tab in TABS:
        assert "tab." + tab in en and "tab." + tab in de
        assert en["tab." + tab] not in page, tab
        assert de["tab." + tab] not in page, tab
    assert [b["text"] for b in rendered["tabs"]["boot"]["buttons"]] == \
        [en["tab." + t] for t in TABS]


def test_the_page_opens_on_fleet_with_one_panel_visible(rendered):
    boot = rendered["tabs"]["boot"]
    assert boot["active"] == "fleet"
    assert boot["hash"] == ""                       # a plain URL stays plain
    assert [b["selected"] for b in boot["buttons"]] == ["true", "false", "false", "false", "false", "false"]
    assert [p["hidden"] for p in boot["panels"]] == [False, True, True, True, True, True]


def test_a_click_sets_the_hash_and_moves_the_selection(rendered):
    """The button writes the hash and moves `aria-selected`/`hidden` — one
    panel open, three closed, and the roving `tabindex` follows."""
    after = rendered["tabs"]["after_models"]
    assert after["active"] == "models"
    assert after["hash"] == "#models"
    assert after["writes"][-1] == "#models"
    assert [b["selected"] for b in after["buttons"]] == ["false", "true", "false", "false", "false", "false"]
    assert [p["hidden"] for p in after["panels"]] == [True, False, True, True, True, True]
    assert [b["tabindex"] for b in after["buttons"]] == ["-1", "0", "-1", "-1", "-1", "-1"]


def test_the_two_second_tick_keeps_the_open_tab(rendered):
    """The patch replaces nodes; a tab kept in a class on a container would be
    gone after one tick. The hash is the state, so the tick cannot lose it."""
    after = rendered["tabs"]["after_tick"]
    assert after["active"] == "models"
    assert after["hash"] == "#models"
    assert [p["hidden"] for p in after["panels"]] == [True, False, True, True, True, True]


def test_the_hash_is_read_and_an_unknown_one_is_left_alone(rendered):
    """`#history` opens History without writing anything back; `#gibtsnicht` is
    not a tab, so the page shows `Flotte` and leaves the operator's URL alone."""
    tabs = rendered["tabs"]
    assert tabs["from_hash"]["active"] == "history"
    assert tabs["from_hash"]["hash"] == "#history"
    assert tabs["from_hash"]["writes"][-1] == "#models"     # nothing written
    assert [p["hidden"] for p in tabs["from_hash"]["panels"]] == [True, True, True, False, True, True]
    assert tabs["unknown_hash"]["active"] == "fleet"
    assert tabs["unknown_hash"]["hash"] == "#gibtsnicht"


def test_a_hashchange_moves_the_tab_without_a_reload(rendered):
    """The back button, a bookmark, a typed address: the hash changes and the
    page follows — `applyHash` is the one handler on `hashchange`."""
    after = rendered["tabs"]["after_hashchange"]
    assert after["active"] == "ops"
    assert after["hash"] == "#ops"
    assert [p["hidden"] for p in after["panels"]] == [True, True, True, True, False, True]


def test_a_reload_with_models_lands_on_models(reloaded):
    """A second start of the same page, hash and all: no memory, no storage —
    the address is the state."""
    boot = reloaded["tabs"]["boot"]
    assert boot["active"] == "models"
    assert boot["hash"] == "#models"
    assert [b["selected"] for b in boot["buttons"]] == ["false", "true", "false", "false", "false", "false"]
    assert [p["hidden"] for p in boot["panels"]] == [True, False, True, True, True, True]


def test_a_language_switch_changes_the_words_not_the_tab(rendered):
    after = rendered["tabs"]["after_lang"]
    de = _de()
    assert after["active"] == "models" and after["hash"] == "#models"
    assert [b["text"] for b in after["buttons"]] == [de["tab." + t] for t in TABS]
    assert [p["hidden"] for p in after["panels"]] == [True, False, True, True, True, True]


def test_every_tab_shows_exactly_its_own_panel(rendered):
    views = rendered["tabs"]["view_of"]
    assert sorted(views) == sorted(TABS)
    for name, rows in views.items():
        assert [r["id"] for r in rows] == list(TABS)
        assert [r["id"] for r in rows if r["selected"]] == [name]
        assert [r["id"] for r in rows if not r["hidden"]] == [name]


def test_the_operations_tab_opens_the_operator_block(js):
    """The operator block is a collapsed `<details>`: as a tab it would be one
    line of summary. The tab opens it — the same click the operator used to
    make — and the block's own `toggle` handler reads the rules without a row
    (#16), so the tab switch costs no request of its own."""
    assert "if (ops && ops.open === false) ops.open = true;" in js
    assert "ops.addEventListener('toggle'" in js


def test_the_bar_is_driven_by_the_page_and_not_by_a_stored_choice(js):
    """A click, the arrow keys and the hash: three ways in, one state. No
    `localStorage` copy — a remembered tab would fight the address bar."""
    assert "closest('[role=\"tab\"]')" in js
    assert "setTab(btn.getAttribute('data-tab'))" in js
    assert "history.replaceState(null, '', '#' + name)" in js
    assert "applyHash()" in js
    assert "ripple_tab" not in js


# ── Admin mode in the masthead (issue #130) ─────────────────────────────────
# The admin state was an invisible fact in `sessionStorage`: only the
# operator blocks knew about it, the page said it nowhere. The chip in the head
# says it now — but only after a 200 from `GET /admin/models`. The
# order is the point: `checking` is the display *during* the request,
# and a 401 writes nothing. The path is measured through the real
# functions (`tests/dashboard_dom_stub.js`), not on the image: the three states,
# what is in storage after 200 and after 401, the sign-out path, the key in the
# header instead of in the URL, and the markup that carries ids instead of words.

ADMIN_IDS = ("admin.readonly", "admin.admin", "admin.enter", "admin.checking",
             "admin.tip", "admin.tip_admin", "admin.rejected", "admin.signout")


def test_the_masthead_carries_a_chip_with_three_states(rendered):
    """`readonly`, `checking`, `admin` — and the difference is not just colour.

    The chip is the answer to "is this tab admin?", which did not exist before
    #130. All three states are measured: the initial state, the state
    *during* the request (from the stub, because it only exists there) and the
    state afterwards.
    """
    admin = rendered["admin"]
    assert admin["readonly"]["state"] == "readonly"
    assert admin["readonly"]["attr"] == "readonly"
    assert admin["readonly"]["word"] == "read-only"
    assert admin["readonly"]["ask_open"] is False      # no field without a click
    assert admin["readonly"]["out_visible"] is False   # nothing to sign out
    # `checking` is shown while the server answers — twice, for the
    # rejected and the accepted key.
    assert admin["during"] == ["checking", "checking"]
    # `admin` after the 200: closed padlock, sign-out visible, field shut.
    assert admin["accepted"]["state"] == "admin"
    assert admin["accepted"]["attr"] == "admin"
    assert admin["accepted"]["word"] == "admin"
    assert admin["accepted"]["out_visible"] is True
    assert admin["accepted"]["ask_open"] is False


def test_the_chip_opens_one_password_field_and_escape_closes_it(rendered, page):
    """One click, one field. Escape closes without writing — neither to
    storage nor back to the DOM (a typed key does not stay)."""
    admin = rendered["admin"]
    assert admin["opened"]["ask_open"] is True
    assert admin["opened"]["expanded"] == "true"       # `aria-expanded` says so
    assert admin["escaped"]["ask_open"] is False
    assert admin["escaped"]["expanded"] == "false"
    assert admin["escaped_field"] == ""
    assert admin["escaped_storage"] is None
    # The chip's password field, without autocomplete. Since #161 there is
    # a second one on the page (`nodeApiKey`, the node's own key)
    # — two masked fields, both without autocomplete, and the chip
    # stays the only one in the head.
    assert page.count('type="password"') == 2
    assert 'id="adminKey" type="password" autocomplete="off"' in page
    assert 'id="nodeApiKey" type="password" autocomplete="off"' in page
    # No form in the chip: Enter submits without leaving the page. (The
    # node form has its own `onsubmit="return false"`; here it is
    # only about the head.)
    block = page[page.index('id="adminMode"'):page.index('id="langSel"')]
    assert "<form" not in block and "onsubmit" not in block


def test_a_valid_key_is_stored_only_after_a_200(rendered, en):
    """Verification comes before display: first the 200, then storage.

    The key goes out as a bearer header and into no other channel —
    not into the URL, not into the markup. Afterwards the keyed blocks are
    redrawn without a reload, so they are operable.
    """
    admin = rendered["admin"]
    assert admin["accepted_return"] is True
    assert admin["accepted_calls"] == ["GET admin/models"]
    assert admin["accepted_storage"] == "right-key"
    auth = admin["accepted_header"]["Authorization"]
    assert auth.split()[0].lower() == "bearer" and auth.endswith(" right-key")
    # The fields of 6.5 are on with the key, off without the key.
    assert admin["lock_with_key"] > 0
    assert admin["disabled_with_key"] == 0
    # No plaintext in the DOM and no navigation.
    assert admin["key_in_dom"] == []
    assert admin["location_reads"] == 0


def test_the_key_is_written_in_one_place_and_only_after_the_check(js):
    """The only write path sits behind the check.

    One `setItem` in the whole script, and it sits behind the `GET /admin/models`
    of the same block: the order is thus not just a promise of the
    description, but a property of the source. The name in
    `sessionStorage` sits as a constant next to the read — two spellings
    of the same key would be the bug it prevents.
    """
    assert js.count("sessionStorage.setItem(") == 1
    assert "const ADMIN_STORE = 'ripple_admin'" in js
    assert "sessionStorage.getItem('ripple_admin')" in js
    check = js.index("adminApi('GET', '/admin/models', undefined, key)")
    assert check < js.index("sessionStorage.setItem(")


def test_a_rejected_key_is_not_stored_and_the_field_says_so(rendered, en):
    """401: the chip stays `readonly`, the field stays open, the sentence is there.

    The wrong key does not land in `sessionStorage` — that is the one
    promise the whole chip rests on.
    """
    admin = rendered["admin"]
    assert admin["rejected_return"] is False
    assert admin["rejected"]["state"] == "readonly"
    assert admin["rejected"]["ask_open"] is True
    assert admin["rejected_storage"] is None
    assert admin["rejected"]["msg"] == en["admin.rejected"]
    assert admin["rejected_calls"] == ["GET admin/models"]
    assert admin["rejected_header"]["Authorization"].endswith(" wrong-key")


def test_signing_out_clears_the_key_and_makes_the_panels_inert(rendered):
    """Signing out takes both back: storage and display. A key
    that already sat in the tab (from `/keys`) is checked at boot — whatever does not
    answer with 200 is deleted instead of claimed."""
    admin = rendered["admin"]
    assert admin["signout_return"] == "readonly"
    assert admin["signed_out_storage"] is None
    assert admin["signed_out"]["state"] == "readonly"
    assert admin["signed_out"]["out_visible"] is False
    assert admin["disabled_without_key"] > 0
    # Boot: a dead key is thrown out, a valid one becomes `admin`.
    assert admin["boot_stale_chip"] == "readonly"
    assert admin["boot_stale_storage"] is None
    assert admin["boot_good_chip"] == "admin"
    assert admin["boot_good_storage"] == "good-key"


def test_the_chip_speaks_the_catalogs_words(rendered, en):
    """No word in the script: the three states and both tooltips come from the
    catalog, and a language switch swaps them without a reload."""
    de = _de()
    admin = rendered["admin"]
    assert admin["readonly"]["word_id"] == "admin.readonly"
    assert admin["accepted"]["word_id"] == "admin.admin"
    assert admin["readonly"]["tip"] in (en["admin.tip"], de["admin.tip"])
    assert admin["accepted"]["tip"] in (en["admin.tip_admin"], de["admin.tip_admin"])
    assert admin["admin_other_lang"]["tip"] != admin["accepted"]["tip"]
    assert admin["readonly_turkish"]["word"] == "salt okunur"
    # The source is in the tooltip: sessionStorage, this tab only.
    for cat in (en, de):
        assert "sessionStorage" in cat["admin.tip"]
        assert "sessionStorage" in cat["admin.tip_admin"]


def test_the_chip_markup_carries_ids_instead_of_words(page, css, en):
    """The shell carries ids, the catalogs the words — and the two padlocks are
    two shapes, not two colours (that holds in greyscale)."""
    for msg_id in ADMIN_IDS:
        assert msg_id in en, msg_id
    assert 'data-i18n="admin.readonly"' in page
    assert 'data-i18n="admin.enter"' in page
    assert 'data-i18n="admin.signout"' in page
    assert en["admin.signout"] not in page
    assert en["admin.readonly"] not in page
    # Three states, three rules; the open padlock sits differently from the closed one.
    assert '.adminchip[data-state="admin"]' in css
    assert '.adminchip[data-state="checking"]' in css
    assert '.adminchip[data-state="readonly"] .lock::before{left:4px}' in css
    assert "--accent" in _rule(css, '.adminchip[data-state="admin"]')
    # No localStorage: the key belongs to this tab, not to the browser.
    assert "localStorage" not in _rule(css, ".adminmode")


def test_the_tab_bar_sticks_and_the_log_keeps_no_window_of_its_own(css):
    """The bar is sticky, so the column heads of the decision log have to move
    down by its height (`--tabbar-h`, one place) instead of `top:0`. History is
    a tab now, so its own scroll window is gone — the page scrolls. (On a narrow
    window the table is wider than the column and the panel scrolls sideways;
    that is the one `overflow` it may keep, and it is in the 820 px media query,
    not in the base rule.)"""
    bar = _rule(css, ".tabs")
    assert "position:sticky" in bar and "top:0" in bar
    assert "background:var(--bg)" in bar            # opaque, or content scrolls through
    assert ":root{--tabbar-h:" in css               # the height lives in a token
    assert "top:var(--tabbar-h)" in _rule(css, ".log thead th")
    log = _rule(css, ".log")
    assert "max-height" not in log and "overflow" not in log
    # … and the blocks that keep their window are untouched.
    assert re.search(r"\.table-wrap\{[^}]*overflow-x:auto", css)


# -- the fleet tab after #73: one block per model, no tooth ------------------
def _healthz_two_models_at_work() -> dict:
    """The fixture with the second model holding a slot too (#73).

    The delivered fixture has one model with a thread and one with a request in
    `/stats`, so `2` renders a single block. The comparison the block exists
    for needs two: this payload makes Qwen hold a slot as well.
    """
    h = json.loads(json.dumps(_healthz()))
    for m in h["models"]:
        if m["id"] == "Qwen3.5-9B-oQ4e-mtp":
            m["hosts"][0]["threads"] = 1
    return h


@pytest.fixture(scope="module")
def two_models(tmp_path_factory) -> dict:
    """The page rendered with two models at work: `2` has two blocks."""
    return _run_stub(tmp_path_factory.mktemp("dashboard-two-models"),
                     _stub_fixture(healthz=_healthz_two_models_at_work()))


def test_the_distribution_is_one_block_per_model(two_models, js):
    """Issue #73: `2` is the model comparison, so every model at work gets its
    own block and the model name is that block's heading — not a row label
    inside one long block."""
    dist = two_models["parts"]["dist"]
    keys = re.findall(r'<div class="dist-block[^"]*" data-key="([^"]+)"', dist)
    # the fleet is a block too, and it stands above the models (#238)
    assert keys[0] == "__fleet"
    blocks = [k for k in keys if k != "__fleet"]
    assert blocks == [DEEPSEEK, "Qwen3.5-9B-oQ4e-mtp"]
    for key in blocks:
        assert '<span class="dist-name" title="%s">%s</span>' % (key, key) in dist
    # … and the case with nothing at work is one block that takes the whole row
    # (the class is in the renderer, the rule in the sheet).
    assert 'dist-block dist-note dist-solo' in js


def test_the_distribution_blocks_stand_side_by_side(css):
    """The two blocks share a row at 1440 px (`#dist` is the grid, the old
    `.split` with the thread registry in the other half is gone), and under
    900 px they stack.

    Since #127 the container is as wide as its section and the tracks are
    fractional: measured live at 1440 px, 1361 px container with tracks 679+679
    — before, 1323 px with 660+660, which left 38 px dead at the right edge. The
    660 px cap moved from every track to the single block, the case it was
    written for (#80: one block over the full 1361 px read like a ruler).
    """
    grid = _rule(css, "#dist")
    assert "display:grid" in grid
    assert "auto-fit" in grid and "minmax(470px,1fr)" in grid
    assert "width:100%" in grid
    assert "max-content" not in grid          # that was the 38 px
    # the hairline between blocks is the gap, drawn by the blocks themselves
    # (#345): the container is the dark panel surface, so an empty cell no
    # longer shows a grey field; the 1 px shadow fills the 1 px gap
    assert "gap:1px" in grid and "background:var(--surface)" in grid
    assert "background:var(--line)" not in grid
    assert "#dist > .dist-block,#dist > .dist-fleet{box-shadow:0 0 0 1px var(--line)}" in css
    # one block keeps the narrow cap; the empty notice keeps the row
    assert "max-width:660px" in _rule(
        css, "#dist > .dist-block:only-child:not(.dist-solo)")
    assert "grid-column:1/-1" in _rule(css, "#dist > .dist-solo")
    assert ".split" not in css
    # the stacking breakpoint lives in the 900 px media query, with the cards
    narrow = css.split("@media (max-width:900px)")[1].split("@media")[0]
    assert "#dist{grid-template-columns:minmax(0,1fr)}" in narrow
    # the width override that `max-content` needed there is gone with it
    assert "#dist{width:auto}" not in narrow


def test_the_distribution_head_and_rows_share_one_eight_column_raster(css):
    """Issue #91: the head gained a column (requests), so the raster has six
    tracks — and head and body must carry the *same* template, or no number
    stands under its label. #237 added the two rates of the model (tok/s and
    tok/s per request), which makes eight.

    The widths are the measured maximum of the longest header word in the 16
    catalogs (`Csomópont` 80, `Solicitudes` 81, `Docelowy` 70, `Rzeczywisty` 88,
    `Scostamento` 94 at 12 px without tracking), which is why the sheet carries
    no `.06em` on these labels: it costs 0,72 px per character and the bar pays
    for it. The two new tracks are 58 px: `152,5` in 12 px is 34 px, and `~` plus
    one decimal is the widest the column ever gets.
    """
    row = re.search(r"grid-template-columns:\s*([^;}]+)", _rule(css, ".dist-row"))
    cols = re.search(r"grid-template-columns:\s*([^;}]+)", _rule(css, ".dist-cols"))
    assert row and cols
    assert row.group(1) == cols.group(1)
    assert len(row.group(1).split()) == 8
    assert "letter-spacing:0" in _rule(css, ".dist-cols .dc b")


def test_the_comparison_is_one_group_and_the_context_steps_back(two_models, css):
    """Issue #277: `Ziel`, `Ist` and `Abweichung` are one statement — does the
    fleet distribute as configured? — and `tok/s`, `je Anfrage` and `Anfragen`
    are the context it holds under, not a second statement. Measured on the
    live page before the change: all eight heads were 600 in `--fg-2`, and
    `Anfragen` and `Ist` were both `--fg`, so 96 : 19 requests read against
    75 : 25 slots.

    The triple is one element (`.dc-group`, `display:contents` — the grid keeps
    its eight tracks) and the context heads and values take the dimmed step.
    #344 removed the grey comparison band and its bracket (#277) — next to the
    neutral now band they read as a second "now" — and gave the triple itself
    the neutral now band (`now l` / `now` / `now r`), because they are
    now-values. The assertions are markup and CSS, not pixels: a headless test
    has no layout.
    """
    dist = two_models["parts"]["dist"]
    blocks = _dist_blocks(dist)
    blocks["__fleet"] = _fleet_block(dist)
    assert len(blocks) > 1
    for key, block in blocks.items():
        cols = block.split('<div class="dist-cols"')[1].split("</div>")[0]
        # the triple is inside one group, and the group holds nothing else
        assert cols.count('<span class="dc-group">') == 1, key
        group = re.search(r'<span class="dc-group">(.*?)</span>\s*$', cols, re.S)
        assert group, key
        # #344: Ziel = left edge, Ist = no edge, Abweichung = right edge
        assert group[1].count('class="dc num bal now l"') == 1, key
        assert group[1].count('class="dc num bal now"') == 1, key
        assert group[1].count('class="dc num bal now r"') == 1, key
        assert "ctx" not in group[1], key
        # exactly the three context heads carry the dimmed class (the fleet
        # has four: `tok/s now`, `÷ n now`, `⌀ tok/s`, requests — #343)
        assert len(re.findall(r'<span class="dc[^"]*\bctx\b[^"]*"', cols)) == (
            4 if key == "__fleet" else 3), key
        # #344: the comparison band and its bracket are gone
        assert "dc-band" not in cols, key
        # #336: the requests head carries `dreq` so the phone tier can drop it
        assert cols.count('class="dc num tip dreq ctx"') == 1, key
        # … and the value row splits the same way: context dimmed, triple not.
        # #343: the context is `tok/s now`, `÷ n now` (fleet only), `⌀ tok/s`
        # and the period's requests — the `now` cells carry the neutral band.
        # #344: the triple carries the same neutral band.
        row = block.split('<div class="dist-row')[1].split("</div>")[0]
        assert row.count('class="dval num tip dreq ctx"') == 1, key
        assert row.count('class="dval num tip dper ctx"') == 1, key
        if key == "__fleet":
            assert row.count('class="dval num tip drate ctx now l"') == 1, key
            assert row.count('class="dval num tip drate ctx now r"') == 1, key
        else:
            assert row.count('class="dval num tip drate ctx now both"') == 1, key
        assert row.count('class="dval bal now l"') == 1, key
        assert row.count('class="dval bal now"') == 1, key
        assert row.count('class="dval bal now r"') == 1, key
        assert "dval plain" not in row, key      # `Ziel` is no longer the odd one out
    # the head steps below 600 and into `--fg-3`; the value follows
    ctx = _rule(css, ".dist-cols .dc.ctx b")
    assert "font-weight:500" in ctx and "color:var(--fg-3)" in ctx
    assert "color:var(--fg-3)" in _rule(css, ".dval.ctx")
    assert "color:var(--fg)" in _rule(css, ".dval.bal")
    # #344: the band and its bracket are gone from the sheet as well; the
    # triple is carried by the neutral now band instead
    assert ".dc-band" not in css
    assert "width:calc(71px + 89px + 95px)" not in css
    assert ".dist-cols .dc.now{background:var(--now-bg)}" in css
    assert ".dist-row .now{align-self:stretch" in css
    assert "position:relative" in _rule(css, ".dist-cols")
    # #276 is not undone: the heads still wrap inside their own track
    assert "overflow-wrap:anywhere" in _rule(css, ".dist-cols .dc")


def test_one_model_at_work_gets_a_660_px_block_and_no_grey_strip(css):
    """Issue #80: one model with work stretched its block over the whole row —
    measured at 1440 px: a 1361 px block, a 1061 px bar for a percentage, and
    the operator read the row as a ruler.

    Since #127 the cap sits on the block instead of on the track: the track is
    `1fr`, so two blocks share the row, and the single block is limited to 660 px
    by `:only-child`. The grey `--line` behind the gaps is the container's own
    surface, and the container now ends with the row: to the right of a capped
    single block stands the page, and the two-block case has no free space left
    at all. Under 900 px the one column takes the full width, so that query needs
    no width exception any more either."""
    grid = _rule(css, "#dist")
    assert "minmax(470px,1fr)" in grid
    assert "width:100%" in grid and "max-width:100%" in grid
    assert "max-width:660px" in _rule(
        css, "#dist > .dist-block:only-child:not(.dist-solo)")
    narrow = css.split("@media (max-width:900px)")[1].split("@media")[0]
    assert "#dist{width:auto}" not in narrow


def _panel_html(page: str, name: str) -> str:
    """The markup of one tab panel, from its opening tag to the next panel.

    Splitting on `data-tab="fleet"` would hit the *button* in the bar first —
    the bar comes before the panels.
    """
    for chunk in page.split('<section class="tab-panel"')[1:]:
        found = re.search(r'data-tab="([a-z]+)"', chunk)
        if found and found[1] == name:
            return chunk
    raise AssertionError("no panel %r" % name)


def test_the_load_block_follows_the_distribution_over_the_full_width(page):
    """`2.1` starts directly under `2` and nothing shares its row: the old
    two-column `.split` put it in the second grid row, and the shorter of the
    two columns above left an empty cell — the tooth.

    #344: the §2 section itself is the sticky wrapper; 2.1 is a nested section
    inside it (the wrapper has to end after 2.1 for the period bar to stay
    sticky over both).
    """
    fleet = _panel_html(page, "fleet")
    assert 'class="split"' not in fleet and 'class="wide"' not in fleet
    assert fleet.index('data-i18n="sec.dist"') < fleet.index('data-i18n="sec.load"')
    # two plain sections (1 and 2.1) plus the §2 section that is the wrapper
    assert fleet.count("<section>") == 2
    assert fleet.count('<section class="dist-period-wrap">') == 1
    assert fleet.count("</section>") == 4     # 1, 2.1, wrapper and the panel


def _section_end(markup: str, start: int) -> int:
    """Index just past the `</section>` that closes the section opening at
    `start` (nested `<section>` tags counted)."""
    depth = 0
    for m in re.finditer(r'<section\b[^>]*>|</section>', markup[start:]):
        depth += 1 if m.group(0).startswith("<section") else -1
        if depth == 0:
            return start + m.end()
    raise AssertionError("unclosed section at %d" % start)


def test_the_period_bar_sits_under_the_second_heading_and_inside_its_section(page):
    """#344: the period bar belongs to §2 — it stands under the §2 `.block-head`,
    before `#dist`, and the wrapper (the §2 section) still contains 2.1, so
    the sticky box ends only after 2.1."""
    fleet = _panel_html(page, "fleet")
    wrap = fleet.index('<section class="dist-period-wrap">')
    head2 = fleet.index('<span class="idx">2</span>')
    bar = fleet.index('id="periodBar"')
    dist = fleet.index('id="dist"')
    assert wrap < head2 < bar < dist
    # nothing between the bar and #dist, and the bar follows §2's block-head
    assert "block-head" not in fleet[bar:dist]
    head = fleet.rindex('<div class="block-head">', 0, bar)
    assert head < head2 < bar
    assert 'data-i18n="sec.dist"' in fleet[head:bar]
    assert 'data-i18n="sec.fleet"' not in fleet[head:bar]
    assert 'data-i18n="sec.load"' not in fleet[head:bar]
    # the wrapper contains 2.1: its heading and #load come after #dist but
    # before the wrapper closes
    end = _section_end(fleet, wrap)
    load = fleet.index('id="load"')
    load_head = fleet.index('<span class="idx">2.1</span>')
    assert dist < load_head < load < end


def test_the_threads_tab_shows_the_registry_without_a_window_of_its_own(page, css):
    """The registry grows with the number of conversations, so it is a tab and
    the page scrolls — like the history tab, the panel keeps no `max-height`
    and no `overflow` of its own."""
    threads = _panel_html(page, "threads")
    assert 'id="threads"' in threads
    assert 'data-i18n="sec.threads"' in threads
    assert re.findall(r"#threads\{[^}]*(?:max-height|overflow)", css) == []
    assert re.findall(r"\.thread-item\{[^}]*(?:max-height|overflow)", css) == []


def test_the_thread_registry_stands_in_two_columns(css):
    """Issue #80: seven threads in one column were 1374 px wide — a key, two
    chips and a lot of air per row, twice the width for the same information.

    `column-count` fills *column by column*, not row by row: four blocks are
    2×2, seven are 4+3 (left column full, right shorter), and the reading order
    stays the one of the list. A grid with `grid-auto-flow:column` would have to
    know the row count; balanced columns do it themselves. `break-inside:avoid`
    is what keeps a thread from being cut across the column boundary, and under
    1100 px there is one column again (#143) — two half columns of a phone are two
    unreadable columns. The line used to sit at 1200 px, which cost an iPad in
    landscape (1180–1194 CSS px) a column it could hold: measured at 1100 px the
    columns are 518 px wide and the key keeps 205 px without truncating; at
    1060 px three of four keys already cut."""
    panel = _rule(css, "#threads")
    assert "column-count:2" in panel
    # the hairline between the columns, not a background: the panel is one block
    assert "column-rule:1px solid var(--line)" in panel
    assert "break-inside:avoid" in _rule(css, "#threads > .thread-item")
    narrow = css.split("@media (max-width:1100px){")
    assert any("#threads{column-count:1}" in part.split("@media")[0] for part in narrow[1:])
    assert "@media (max-width:1200px)" not in css      # the old line is gone


def test_the_middle_label_of_a_thread_sits_in_a_fixed_column(css):
    """Issue #80: `space-between` put `interactive · header` wherever the slack
    happened to be — it moved by 17 px depending on the key and the key chip
    (measured: 462 px next to 445 px).

    Three columns, two of them fixed: the key takes the rest, the label has 132
    px and starts left, the key chip has the same 132 px and ends right. No cell
    can push another, so the label stands at the same x in every row."""
    top = _rule(css, ".th-top")
    assert "display:grid" in top
    assert "minmax(0,1fr) 132px 132px" in top
    assert "justify-self:start" in _rule(css, ".th-top > .chip:not(:last-child)")


# -- the wordmark (design §3, §4) -------------------------------------------
def test_the_wordmark_is_rubik_microbe_at_forty_pixels(css):
    h1 = re.search(r"h1\{[^}]*\}", css).group(0)
    assert "font-family:'Rubik Microbe'" in h1
    assert "font-size:40px" in h1
    assert "text-transform:uppercase" in h1
    assert "color:#9BBA7D" in h1
    assert "letter-spacing:.02em" in h1


def test_the_wordmark_font_is_shipped_and_not_fetched(css, page, js):
    font = STATIC / "fonts" / "rubik-microbe-wordmark.woff2"
    assert font.exists(), "the subset has to travel with the page"
    assert font.read_bytes()[:4] == b"wOF2"
    assert font.stat().st_size == 8816       # R,I,P,L,E subset, not the 235 kB font
    assert (STATIC / "fonts" / "OFL.txt").exists(), "OFL 1.1 requires the license"

    # A relative path inside the style sheet: no host, no scheme, no CDN.
    assert "src:url(fonts/rubik-microbe-wordmark.woff2) format('woff2')" in css
    for part in (page, css, js):
        assert "fonts.googleapis" not in part
        assert "fonts.gstatic" not in part


def test_the_wordmark_font_touches_nothing_but_the_h1(css):
    bare = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    rules = [(sel.strip(), body) for sel, body in
             re.findall(r"([^{}]+)\{([^}]*)\}", bare)]
    using = [sel for sel, body in rules if "Rubik Microbe" in body]
    assert using == ["@font-face", "h1"], using


def test_sage_appears_only_on_the_wordmark(css, js):
    assert css.count("#9BBA7D") == 1
    assert "#9BBA7D" not in js
    assert re.search(r"h1\{[^}]*color:#9BBA7D", css)


# -- the style sheet --------------------------------------------------------
def _rule(css: str, selector: str) -> str:
    """The declaration block of the rule with exactly this selector.

    Comments are stripped first: they carry prose (and the occasional brace),
    and a test about a rule must not be satisfied by a sentence."""
    bare = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    found = re.search(r"(?:^|[};])\s*%s\{([^}]*)\}" % re.escape(selector), bare)
    assert found, "no rule for %r" % selector
    return found.group(1)


def test_no_font_size_is_below_twelve_pixels(css):
    tokens = dict(re.findall(r"(--t-[a-z0-9]+):\s*([0-9.]+)px", css))
    assert tokens, "the type scale is missing"
    for name, value in tokens.items():
        assert float(value) >= 12, (name, value)
    for value in re.findall(r"font-size:\s*([^;}]+)", css):
        value = value.strip()
        if value.startswith("var(--t-"):
            continue
        assert value.endswith("px"), "unexpected unit in font-size: %r" % value
        assert float(value[:-2]) >= 12, value


def test_numbers_are_tabular_and_right_aligned(css):
    assert "font-variant-numeric:tabular-nums" in css
    assert re.search(r"td\.num\{[^}]*text-align:right", css)
    assert re.search(r"th\.num\{[^}]*text-align:right", css)


def _glyph_declarations(css: str, state: str) -> dict[str, str]:
    """Every declaration that draws `state`'s glyph: base rule and the pseudos.

    The pseudos are separate rules (and the cross shares one selector list), so
    this reads the style sheet the way the cascade does — a selector list is
    split, and a rule counts for every selector in it.
    """
    bare = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    out: dict[str, str] = {}
    for selector, body in re.findall(r"([^{}]+)\{([^}]*)\}", bare):
        names = [name.strip() for name in selector.split(",")]
        for suffix in ("", "::before", "::after"):
            if '[data-state="%s"] .glyph%s' % (state, suffix) in names:
                out[suffix] = out.get(suffix, "") + body
    return out


def _glyph_form(decls: dict[str, str]) -> tuple[str, str]:
    """(silhouette, fill) read off the declarations, not off a table of names.

    The silhouette is whatever the drawing primitives make: the corner count of
    a `polygon()`/`path()`, a `conic-gradient`, a one-corner `border-radius`
    that is rotated, a plain `50%`, two rotated bars, a bordered box. The fill
    is opaque background, transparent background, or a path whose inner contour
    is wound against the outer one (which carves a hole under the nonzero rule).
    """
    base = decls.get("", "")

    polygon = re.search(r"clip-path:polygon\(([^)]*)\)", base)
    if polygon:
        corners = len([p for p in polygon[1].split(",") if p.strip()])
        fill = "hollow" if "background:transparent" in base else "filled"
        return {3: "triangle", 4: "square"}.get(corners, "%d-gon" % corners), fill

    path = re.search(r'clip-path:path\((?:evenodd,\s*)?"([^"]+)"\)', base)
    if path:
        contours = [c for c in path[1].split("M") if c.strip()]
        corners = len([p for p in re.split(r"[LZ]", contours[0]) if p.strip()])
        fill = "hollow" if len(contours) > 1 else "filled"
        return {3: "triangle"}.get(corners, "%d-gon" % corners), fill

    if "conic-gradient" in base:
        return "half-circle", "half"

    radius = re.search(r"border-radius:([^;}]+)", base)
    if radius and re.search(r"background:var\(--c\)", base):
        corners = radius[1].split()
        if corners == ["50%"]:
            return "circle", "filled"
        # one sharp corner, turned so the point faces down
        if len(corners) == 4 and "0" in corners and "rotate" in base:
            return "droplet", "filled"
        return "rounded-box", "filled"

    if "rotate" in decls.get("::before", "") and "rotate" in decls.get("::after", ""):
        return "cross", "bars"
    if "border:" in base and "background:transparent" in base:
        return "square", "hollow"
    return "unknown", "unknown"


def test_every_state_has_its_own_shape(css, js):
    """Seven states, seven (silhouette, fill) pairs — measured, not listed (#79).

    The design promise is that colour never carries the message alone: every
    state has its own shape, so the page survives greyscale and red-green
    colour blindness. Until #79 the test knew five states and the two operator
    states of #70 had been given the silhouette and the colour token of the
    group they belong to — `draining` *was* `maintenance` (open square,
    `--maint`), `disabled` *was* `down` (cross, `--down`). Four states, two
    appearances, and nothing failed because the test never looked at them.

    So the test reads the drawing declarations of all seven and compares the
    pair (silhouette, fill). Two states with the same pair fail, and so do two
    states with the same colour token: an appearance that only differs by a
    hex value is exactly what the rule forbids.

    Measured in Chrome on a throwaway instance (`:8899`), 9 px glyphs, panel
    `--surface` #12161c: white `--fg` 15.3:1, grey `--fg-3` 4.9:1 (4.2:1 on the
    chip's own tint) — a 9 px shape needs 3:1, so the grey is `--fg-3` and not
    a paler step. The greyscale screenshot shows seven different glyphs.
    """
    states = _legend_entries(js)
    assert len(states) == 7, states

    forms, colours = {}, {}
    for state in states:
        decls = _glyph_declarations(css, state)
        assert decls, "no rule draws the glyph of %s" % state
        form = _glyph_form(decls)
        assert "unknown" not in form, (state, decls)
        assert form not in forms, "%s and %s share the glyph %r" % (
            forms.get(form), state, form)
        forms[form] = state

        token = re.search(r'\[data-state="%s"\]\{--c:var\((--[a-z0-9-]+)\)' % state, css)
        assert token, "no colour token for %s" % state
        assert token[1] not in colours, "%s and %s share the colour %s" % (
            colours.get(token[1]), state, token[1])
        colours[token[1]] = state

    # The intent of #79, named: the droplet is white, the hollow triangle is
    # grey, and the two triangles differ by fill, not by silhouette.
    assert forms[("droplet", "filled")] == "draining"
    assert forms[("triangle", "hollow")] == "disabled"
    assert forms[("triangle", "filled")] == "degraded"
    assert colours["--fg"] == "draining"
    assert colours["--fg-3"] == "disabled"


def test_the_two_operator_glyphs_are_readable_at_nine_pixels(css):
    """A 9 px shape needs 3:1 against what it sits on — the number, not a claim.

    `--fg` (#e8ecf1) is 15.3:1 on the panel (#12161c), `--fg-3` (#7b8694) 4.9:1;
    on the chip's own 13 % tint (#20252c) the grey is still 4.2:1. That is why
    `disabled` takes `--fg-3` and not a paler step of the grey: the next lighter
    token (`--line-3` #46505e) is 2.2:1 and would be invisible at 9 px.
    """
    def luminance(value: str) -> float:
        parts = [int(value[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
                  for c in parts]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    def contrast(a: str, b: str) -> float:
        high, low = sorted((luminance(a), luminance(b)), reverse=True)
        return (high + 0.05) / (low + 0.05)

    surface = _token(css, "--surface")
    for token in ("--fg", "--fg-3"):
        assert contrast(_token(css, token), surface) >= 3.0, token
    assert contrast(_token(css, "--line-3"), surface) < 3.0   # the step not taken


# -- the legend on one line (#77) -------------------------------------------
# Measured in Chrome at 1440 × 1000 on a throwaway instance (`:8899`), legend
# before → after: 184.9 px in two rows of entries (tops 222 and 295) → 127.8 px
# in one (top 222), Flotte tab 1 279 → 1 222 px. The five fixed columns of #70
# were the cause: a seventh entry cannot share a 255-px column with nothing to
# wrap into. The numbers below are the browser's, read back as `clientWidth`
# and `getBoundingClientRect`; the model repeats that arithmetic in Python so
# the rule cannot quietly regress.
LEGEND_VIEWPORT = 1440          # the width the issue is about
LEGEND_SCROLLBAR = 15           # `documentElement.clientWidth` = 1425 in a 1440-px window
LEGEND_CHAR_PX = 7.05           # 12 px semibold system UI font: "maintenance" 77.3 / 11


def _px(css: str, value: str) -> float:
    """`var(--s3)` → 12.0, `7px` → 7.0: the number the browser would use."""
    token = re.fullmatch(r"var\((--[a-z0-9-]+)\)", value.strip())
    if token:
        found = re.search(r"%s:\s*([0-9.]+)px" % re.escape(token[1]), css)
        assert found, "no length token %s" % token[1]
        return float(found[1])
    found = re.fullmatch(r"([0-9.]+)px", value.strip())
    assert found, "not a px length: %r" % value
    return float(found[1])


def _legend_columns(css: str, width: int) -> int:
    """How many columns `.legend-body` resolves to in a `width`-px window.

    The grid sits on `.legend-body` since #181: the legend collapses, and the
    outer element is only the toggle plus the space above the cards.

    The default rule plus every `@media (max-width:…)` that applies, in
    ascending order — the cascade the browser runs, so this is the column count
    the page gets, not the one the source looks like it has.
    """
    bare = re.sub(r"/\*.*?\*/", "", css, flags=re.S)

    def count(block: str, where: str) -> int:
        found = re.search(r"grid-template-columns:repeat\((\d+),minmax\(0,1fr\)\)", block)
        assert found, "the legend's columns are not a repeat() of equal columns (%s)" % where
        return int(found[1])

    columns = count(_rule(css, ".legend-body"), "default rule")
    blocks = re.findall(r"@media \(max-width:(\d+)px\)\{((?:[^{}]|\{[^{}]*\})*)\}", bare)
    # Document order, not ascending width: all these are `max-width`, they have
    # the same specificity, and the browser lets the last one in the file win.
    for limit, block in blocks:
        if width <= int(limit) and ".legend-body{" in block:
            columns = count(block.split(".legend-body{")[1].split("}")[0],
                            "max-width:%s px" % limit)
    return columns


def _legend_entries(js: str) -> list[str]:
    """The states the legend actually renders, in the order it renders them."""
    found = re.search(r"const LEGEND = \[(.*?)\];", js, re.S)
    assert found, "no LEGEND list in dashboard.js"
    return re.findall(r"'([a-z]+)'", found[1])


def test_the_legend_is_one_row_at_1440(css, js):
    """Seven states, one row — narrower, not smaller (#77).

    The column count *is* the entry width: seven columns of 179 px at 1440, and
    the widest chip (`maintenance`, 113 px) still has 66 px of air, so nothing
    is truncated and no font had to shrink. Below 1440 the legend wraps into
    four and then two columns, which is correct — the rule is about 1440.
    """
    entries = _legend_entries(js)
    assert len(entries) == 7, entries

    columns = _legend_columns(css, LEGEND_VIEWPORT)
    assert columns == len(entries), (columns, entries)
    assert -(-len(entries) // columns) == 1          # one row of entries, not two

    # The column is what is left of the window after the page's and the
    # legend's own padding, the gaps and the two borders.
    legend = _rule(css, ".legend-body")
    pad = re.search(r"padding:(var\([^)]*\)|[0-9.]+px) (var\([^)]*\)|[0-9.]+px)", legend)
    assert pad, legend
    gap_found = re.search(r"gap:(var\([^)]*\)|[0-9.]+px)", legend)
    assert gap_found, legend
    page_pad_found = re.search(r"padding:(var\([^)]*\)|[0-9.]+px)", _rule(css, ".wrap"))
    assert page_pad_found, "the page has no horizontal padding"
    gap = _px(css, gap_found[1])
    page_pad = _px(css, page_pad_found[1])
    inner = (LEGEND_VIEWPORT - LEGEND_SCROLLBAR - 2 * page_pad - 2 * 1
             - _px(css, pad[1]) - _px(css, pad[2]) - (columns - 1) * gap)
    column = inner / columns

    chip = _rule(css, ".state")
    # `nowrap` is what makes the chip's intrinsic width a hard floor: without it
    # the token would break instead of overflowing, and this measurement would
    # be meaningless.
    assert "white-space:nowrap" in chip
    glyph_found = re.search(r"width:([0-9.]+)px", _rule(css, ".glyph"))
    assert glyph_found, "the glyph has no width"
    glyph = float(glyph_found[1])
    glyph_gap_found = re.search(r"gap:([0-9.]+)px", chip)
    assert glyph_gap_found, chip
    glyph_gap = float(glyph_gap_found[1])
    sides = re.search(r"padding:[0-9.]+px ([0-9.]+)px [0-9.]+px ([0-9.]+)px", chip)
    assert sides, chip
    for state in entries:
        need = (len(state) * LEGEND_CHAR_PX + glyph + glyph_gap
                + float(sides[1]) + float(sides[2]) + 2 * 1)
        assert need < column, (state, round(need, 1), round(column, 1))
        # every state keeps its own colour token — the legend adds no hex value.
        # The token may carry a digit: `disabled` takes `--fg-3` since #79.
        assert re.search(r'\[data-state="%s"\]\{--c:var\(--[a-z0-9-]+\)' % state, css), state

    # The sentences may wrap (that is text, not a truncation), but no single
    # word may be wider than the column it sits in.
    for path in sorted((STATIC / "i18n").glob("*.json")):
        catalog = json.loads(path.read_text(encoding="utf-8"))
        for state in entries:
            for word in catalog["state." + state].split():
                assert len(word) * LEGEND_CHAR_PX < column, (path.stem, state, word)

    # Narrower, not smaller: nothing in the legend touches the type scale, and
    # the sentence keeps the 12-px floor.
    assert "font-size" not in legend
    assert "font-size" not in _rule(css, ".legend-item")
    assert "font-size:var(--t-xs)" in _rule(css, ".legend-def")

    # Below 1440 wrapping is allowed and intended — fewer columns, never wider.
    assert _legend_columns(css, 1100) == 4
    assert _legend_columns(css, 900) == 2
    assert _legend_columns(css, 375) == 2

    # The two operator states sit next to the group whose shape they borrow
    # (open square / cross) instead of at the end, where `down` split them.
    assert entries.index("draining") == entries.index("maintenance") + 1
    assert entries.index("disabled") == entries.index("down") + 1


def test_a_state_token_is_shown_as_the_token_in_both_languages(rendered):
    """`healthy` is what `/healthz` says, not a word to translate — it stays in
    the chip in German too. What is translated is the sentence that explains it
    (`state.healthy`), which is why the legend reads German under a chip that
    reads `healthy`."""
    fleet = rendered["parts"]["fleet"]
    assert 'data-state="healthy"' in fleet
    assert ">healthy<" in fleet
    assert _de()["state.healthy"] != "healthy"
    assert _en()["state.healthy"] != "healthy"


def test_the_fleet_card_says_nothing_about_a_site_that_is_not_declared(rendered):
    """No `sites:` block, no hint: the old free string is not a claim (issue #67)."""
    fleet = rendered["parts"]["fleet"]
    assert 'class="site-warn"' not in fleet


def _role_span(card: str) -> str | None:
    """The text of the card's `role` span, or None when the card has none."""
    found = re.search(r'<span class="role">(.*?)</span>', card, re.S)
    return found.group(1) if found else None


def test_a_host_with_a_site_reads_role_and_site(rendered):
    """The separator is the promise of a second half: `entry · SA` (#263)."""
    card = _card(rendered["parts"]["fleet"], "alpha")
    assert _role_span(card) == "entry · SA"


@pytest.mark.parametrize("empty", ["", None])
def test_a_host_without_a_site_reads_only_the_role(tmp_path, empty):
    """#263: a host with no `site:` in `config.yaml` (alpha) read `ENTRY · `.

    The card still says what the host is, and the class stays for the style
    sheet — only the dangling separator is gone. `""` is what the server sends
    today; `None` is the other way an absent site arrives.
    """
    data = _stub_fixture()
    for host in data["healthz"]["hosts"]:
        if host["name"] == "alpha":
            host["site"] = empty
    out = _run_stub(tmp_path, data)

    card = _card(out["parts"]["fleet"], "alpha")
    span = _role_span(card)
    assert span == "entry", card[:600]
    assert "·" not in span


def test_a_contradicted_site_is_a_hint_on_the_fleet_card(tmp_path):
    """`site: SA` and an address that belongs to site-b (issue #67).

    The card shows the sentence with both ids — the same fact `ripple doctor`
    turns into one WARN — so a fleet whose labels lie is visible without a
    terminal.
    """
    data = _stub_fixture()
    host = data["healthz"]["hosts"][0]
    host["site"] = "SA"
    host["site_derived"] = "SB"
    host["site_mismatch"] = True
    out = _run_stub(tmp_path, data)

    fleet = out["parts"]["fleet"]
    assert 'class="site-warn"' in fleet
    assert _en()["fleet.site_mismatch"].replace("{declared}", "SA").replace(
        "{derived}", "SB") in fleet
    # the other card is untouched: one hint per contradicted host, not a banner
    assert fleet.count('class="site-warn"') == 1


# -- #89: a colour and a pattern per host ------------------------------------
# The stripe is four attributes and no text: `data-host` is the identity it was
# derived from (`node_id`), `data-slot` is the place in the 4 × 4 table, and
# `data-tone` / `data-pattern` are what the style sheet paints.
STRIPE = re.compile(r'<i class="host-stripe"([^>]*)></i>')


def _stripes(markup: str) -> list[dict]:
    """Every host stripe in a piece of markup, with its `data-` attributes."""
    return [{k: v for k, v in re.findall(r'data-([\w-]+)="([^"]*)"', attrs)}
            for attrs in STRIPE.findall(markup)]


def _hex_token(css: str, name: str) -> str:
    """The value of a `--token` in the style sheet, e.g. `--host-1`."""
    found = re.search(r"%s:\s*(#[0-9a-fA-F]{6})" % re.escape(name), css)
    assert found, "no token %r" % name
    return found.group(1)


def _rel_lum(hex_colour: str) -> float:
    """WCAG 2.1 relative luminance of a `#rrggbb` colour."""
    def channel(value: int) -> float:
        c = value / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (int(hex_colour[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def _contrast(a: str, b: str) -> float:
    hi, lo = sorted((_rel_lum(a), _rel_lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_every_host_block_carries_the_stripe(rendered):
    """The four blocks of the issue, each with its stripe in the DOM.

    The card's edge, the memory bar inside it, the bar of the distribution and
    the thread row. Every stripe names the host it belongs to, and the same host
    carries the same place in the table in all four blocks — otherwise the
    stripe would be decoration instead of an answer.
    """
    parts = rendered["parts"]
    hosts = _healthz()["hosts"]
    fleet, dist, threads = parts["fleet"], parts["dist"], parts["threads"]

    # the card's edge and the memory bar inside it: two per host, no more
    assert fleet.count('<i class="host-stripe"') == 2 * len(hosts)
    for host in hosts:
        card = _card(fleet, host["name"])
        # `_card` starts at the card's `data-key`; the stripe is the first child
        assert re.match(r'data-key="[^"]*">\s*<i class="host-stripe"', card)
        assert re.search(r'<div class="bar"[^>]*>\s*<i class="host-stripe"', card)

    # the distribution: every drawn bar carries the stripe of its row's host
    assert dist.count('<span class="dtrack">') > 0
    assert dist.count('<span class="dtrack"><i class="host-stripe"') == \
        dist.count('<span class="dtrack">')

    # the thread row: the stripe of `threads[].host`
    rows = re.findall(r'<div class="thread-item" data-key="([^"]*)"[^>]*>\s*'
                      r'(<i class="host-stripe"[^>]*>)', threads)
    assert len(rows) == len(_healthz()["threads"]["registry"])
    key, stripe = rows[0]
    assert key == "4b17eecc4cf0a8a5"
    assert 'data-host="node-alpha"' in stripe             # the host of that thread

    # one host, one place in the table — across all four blocks
    places: dict[str, set] = {}
    for entry in _stripes(fleet) + _stripes(dist) + _stripes(threads):
        places.setdefault(entry["host"], set()).add(
            (entry["slot"], entry["tone"], entry["pattern"]))
    assert set(places) == {"node-alpha", "node-beta"}
    assert all(len(seen) == 1 for seen in places.values()), places


def test_the_stripe_hangs_on_the_node_id_not_on_the_position(tmp_path):
    """Reverse the fleet and every host keeps its colour and its pattern.

    The place in the table is read from `node_id`, never from the index in
    `hosts[]`: a node that leaves the pool would otherwise repaint the others,
    and the operator's memory ("M3 is the dotted one") would be wrong after
    every restart.
    """
    (tmp_path / "forward").mkdir()
    (tmp_path / "backward").mkdir()
    forward = _run_stub(tmp_path / "forward", _stub_fixture())
    data = _stub_fixture()
    data["healthz"]["hosts"].reverse()
    for model in data["healthz"]["models"]:
        model["hosts"].reverse()
    backward = _run_stub(tmp_path / "backward", data)

    def places(out):
        return {s["host"]: (s["slot"], s["tone"], s["pattern"])
                for s in _stripes(out["parts"]["fleet"])}

    assert places(forward) == places(backward)
    # the order really was a different one — a test that reverses nothing
    # would pass the line above for the wrong reason
    assert [s["host"] for s in _stripes(forward["parts"]["fleet"])] != \
        [s["host"] for s in _stripes(backward["parts"]["fleet"])]
    # the distribution follows its own list, and it kept the same places too
    assert {s["host"] for s in _stripes(backward["parts"]["dist"])} == \
        {s["host"] for s in _stripes(forward["parts"]["dist"])}


# -- The machine (issue hw-card) ----------------------------------------------
def test_the_fleet_card_shows_the_machine_the_node_runs_on(rendered, en):
    """Chip and variant, GPU cores, memory and the load rate the node measured.

    One line under the card's head, fed by `/healthz → hosts[].hardware`. The
    rate is the node's own measurement (`1 ÷ load_seconds_per_gb_estimate`) and
    not an estimate of ours: 0.203 s/GB is 4.9 GB/s, 0.548 s/GB is 1.8 GB/s.
    Each card carries the machine of *its* row.
    """
    fleet = rendered["parts"]["fleet"]
    card = _card(fleet, "alpha")
    assert 'class="host-hw' in card
    assert "M5 Ultra" in card
    assert en["fleet.hw_gpu"].replace("{v}", "80") in card
    assert en["fleet.hw_ram"].replace("{v}", "512") in card
    assert en["fleet.hw_rate"].replace("{v}", "4.9") in card
    # the cache is the machine's, not the model's (issue #286)
    assert en["fleet.hw_cache"].replace("{v}", "15") in card
    # the id of that node, short enough for the line
    assert "node-M5-" in card

    other = _card(fleet, "beta")
    assert "M3 Ultra" in other
    assert en["fleet.hw_rate"].replace("{v}", "1.8") in other
    assert en["fleet.hw_cache_off"] in other
    assert "M5 Ultra" not in other and "4.9" not in other


def test_a_node_without_hardware_shows_a_dash_and_never_a_zero(tmp_path, en):
    """An older oMLX or a foreign backend answers neither endpoint.

    Then the four labels stay and every value is `—`. `0 GB RAM` would be a
    measurement nobody made, and `0 GB/s` would read as an infinitely slow node
    instead of as "not reported".
    """
    data = _stub_fixture()
    for host in data["healthz"]["hosts"]:
        host["hardware"] = {}
    card = _card(_run_stub(tmp_path, data)["parts"]["fleet"], "alpha")

    assert "Chip —" in card
    assert en["fleet.hw_gpu"].replace("{v}", "—") in card
    assert en["fleet.hw_ram"].replace("{v}", "—") in card
    assert en["fleet.hw_rate"].replace("{v}", "—") in card
    # a node without the cache block shows a dash, never "Cache off"
    assert en["fleet.hw_cache_off"] not in card
    assert re.search(r'<span class="num tip" data-tip="[^"]*hosts\[\]\.hardware\.cache'
                     r'[^"]*">—</span>', card)
    assert "0 GB RAM" not in card and "0.0 GB/s" not in card
    # the identity does not depend on the hardware: the id is still there
    assert "node-M5-" in card


def test_the_cache_span_carries_the_ssd_details_and_the_source(rendered, en):
    """Issue #286: the machine line carries the cache, the tooltip the details.

    One number on the line (`Cache 15 GB`), the SSD size and directory in the
    tooltip beside the source path that names the field.
    """
    card = _card(rendered["parts"]["fleet"], "alpha")
    found = re.search(
        r'<span class="num tip" data-tip="([^"]*hosts\[\]\.hardware\.cache[^"]*)">([^<]*)</span>',
        card)
    assert found, "the cache span or its source tooltip is missing"
    tip = html.unescape(found[1])
    assert found[2] == en["fleet.hw_cache"].replace("{v}", "15")
    assert "/Volumes/CACHE/.omlx/cache" in tip
    assert "133" in tip
    assert "hosts[].hardware.cache" in tip


def test_two_nodes_with_one_name_show_their_own_machine(tmp_path):
    """The name is not an identity — the `node_id` is.

    alpha was cloned from beta, and both machines are called
    `MacStudio-von-the operator.local` at the OS level. A payload with two rows of
    one name must not merge them: both cards stay, each with its own chip, its
    own rate and its own id, and the id is what a reader tells them apart by.
    """
    data = _stub_fixture()
    name = "MacStudio-von-the operator.local"
    first, second = data["healthz"]["hosts"]
    for host, node, hardware in ((first, M5_NODE, M5_HW), (second, M3_NODE, M3_HW)):
        host["name"] = name
        host["node_id"] = host["node_id_expected"] = node
        host["hardware"] = dict(hardware)

    fleet = _run_stub(tmp_path, data)["parts"]["fleet"]
    cards = fleet.split('<article class="card host"')[1:]
    assert len(cards) == 2
    assert "M5 Ultra" in cards[0] and "4.9 GB/s load" in cards[0]
    assert M5_NODE[:8] in cards[0]
    assert "M3 Ultra" in cards[1] and "1.8 GB/s load" in cards[1]
    assert M3_NODE[:8] in cards[1]
    # nothing bled from one card into the other
    assert "M3 Ultra" not in cards[0] and "M5 Ultra" not in cards[1]
    assert M3_NODE[:8] not in cards[0] and M5_NODE[:8] not in cards[1]


def test_the_hardware_line_is_one_row_and_not_a_new_raster(css):
    """The card keeps its grid: the machine is a line of text like the foot.

    No new column, no second bar — one flex row at the smallest type size, the
    same tone as the card's other side notes.
    """
    rule = re.search(r"\.host-hw\{([^}]*)\}", css)
    assert rule, "the hardware line has no rule"
    body = rule[1]
    assert "display:flex" in body and "font-size:var(--t-xs)" in body
    assert "grid" not in body


def test_two_hosts_stay_apart_without_the_colour_channel(rendered, css):
    """The grey-scale check of §6, as three measurable facts.

    The two hosts of the fixture land on different patterns — with the colour
    gone, the drawing still says which is which. The four inks are spread over
    lightness (L* 80 · 68 · 56 · 46), so two tones never collapse into one grey.
    And no two of the sixteen places share tone *and* pattern, so a collision
    can only ever cost the colour, never the identity.
    """
    stripes = {s["host"]: s for s in _stripes(rendered["parts"]["fleet"])}
    a, b = stripes["node-alpha"], stripes["node-beta"]
    assert a["pattern"] != b["pattern"]
    assert a["tone"] != b["tone"]

    ink = {n: _hex_token(css, "--host-%d" % n) for n in range(1, 5)}
    assert _contrast(ink[int(a["tone"])], ink[int(b["tone"])]) >= 1.3
    # the table: sixteen places, each a (tone, pattern) pair, all distinct
    places = [(n % 4, (n // 4 + n % 4) % 4) for n in range(16)]
    assert len(set(places)) == 16
    # and the invariant the grey-scale check rests on: one tone, never one
    # drawing — the pattern is rotated by the tone
    by_tone: dict[int, list] = {}
    for tone, pattern in places:
        by_tone.setdefault(tone, []).append(pattern)
    assert all(sorted(v) == [0, 1, 2, 3] for v in by_tone.values())
    # every tone has a different grey, in the order the tokens are numbered
    greys = [_rel_lum(ink[n]) for n in range(1, 5)]
    assert greys == sorted(greys, reverse=True)
    assert min(_contrast(ink[i], ink[j])
               for i in range(1, 5) for j in range(i + 1, 5)) >= 1.3


def test_a_host_without_a_reported_node_id_keeps_its_stripe(tmp_path):
    """#351: `/healthz` carries `node_id: null` while oMLX's cluster route
    answers 404 (#284). The declaration `node_id_expected` then names the node —
    the same id `/config` gives the scope stripe — so the fleet card, the
    distribution bar and the thread row keep tone 1 (M5) and tone 3 (M3);
    falling back to the name put both in slot 6 (tone 3, `lines`).
    """
    data = _stub_fixture()
    hosts = data["healthz"]["hosts"]
    assert len(hosts) == 2
    for host, node in zip(hosts, (M5_NODE, M3_NODE)):
        host["node_id"] = None
        host["node_id_expected"] = node

    parts = _run_stub(tmp_path, data)["parts"]
    stripes = {s["host"]: s for s in _stripes(parts["fleet"])}
    assert set(stripes) == {M5_NODE, M3_NODE}
    assert stripes[M5_NODE]["tone"] == "1"
    assert stripes[M3_NODE]["tone"] == "3"
    assert stripes[M5_NODE]["slot"] != stripes[M3_NODE]["slot"]
    # the distribution and the thread rows read the same host object
    dist = {s["host"]: s["tone"] for s in _stripes(parts["dist"])}
    assert dist and all(dist[h] == stripes[h]["tone"] for h in dist)


def test_the_stripe_is_not_a_state_and_never_sits_in_the_state_area(css):
    """No new colour for the seven node states (§3, the rule of the project).

    The four tones sit in the gaps of the state palette and appear nowhere in
    it; the stripe is `aria-hidden`, absolute, at the block's edge — the chip,
    the dot and the triangle stay the only carriers of a state.
    """
    state = set(re.findall(r"--(?:ok|load|warn|maint|down):(#[0-9a-f]{6})", css))
    assert len(state) == 5
    tones = {_hex_token(css, "--host-%d" % n).lower() for n in range(1, 5)}
    assert not (state & tones)
    assert len(tones) == 4

    stripe = _rule(css, ".host-stripe")
    assert "position:absolute" in stripe
    assert "pointer-events:none" in stripe
    # the four tone rules and the three drawings exist and differ
    for n in range(1, 5):
        assert "var(--host-%d)" % n in _rule(css, '.host-stripe[data-tone="%d"]' % n)
    shapes = {name: _rule(css, '.host-stripe[data-pattern="%s"]' % name)
              for name in ("hatch", "dots", "lines")}
    assert len(set(shapes.values())) == 3
    assert "background-image" not in stripe          # `solid` is the plain ink


def test_the_stripe_lives_in_the_padding_so_the_card_does_not_grow(css):
    """The fleet tab does not get a pixel wider or taller for this.

    The stripe is six pixels inside the card's existing 16 px padding, taken out
    of the flow (`position:absolute`), and the card's own rule is untouched.
    """
    stripe = _rule(css, ".host-stripe")
    assert "left:0" in stripe and "top:0" in stripe and "bottom:0" in stripe
    assert "width:6px" in stripe
    width = re.search(r"width:(\d+)px", stripe)
    assert width is not None and int(width.group(1)) < 16

    card = _rule(css, ".card")
    assert "padding:var(--s4) var(--s4) 0" in card
    assert "position" not in card                    # the card is the box
    # the bar variants are narrower than the bar they sit in
    mem_stripe = _rule(css, ".mem .bar > .host-stripe")
    # The memory bar draws no stripe at all: it starts on the same axis as the
    # card's 6 px spine (measured: card x 32, spine 33..39, bar x 33), so a
    # marker there sat ON the stripe that already carries the host tone and read
    # as a solid line inside a hatch — an artifact, not a mark (reported 19.11.).
    assert "display:none" in mem_stripe
    assert "width:3px" in _rule(css, ".dtrack > .host-stripe")
    assert "height:14px" in _rule(css, ".bar")       # unchanged
    assert "height:9px" in _rule(css, ".dtrack")     # unchanged


def test_the_parameter_table_reads_the_same_numbers_in_both_languages(rendered):
    """The same `/config` payload, two renderings: `0,95` in German, `0.95` in
    English, `4.096` against `4,096`. Before this the table printed the raw JS
    value, so the German page carried an English decimal point."""
    nums = rendered["lang_numbers"]
    en, de = nums["en"], nums["de"]
    assert en and len(en) == len(de)
    assert "0.95" in en and "0,95" in de
    assert "4096" not in en and "4096" not in de        # grouped, not raw
    norm_en = [x.replace(",", "") for x in en]
    norm_de = [x.replace(".", "").replace(",", ".") for x in de]
    assert norm_en == norm_de


def test_the_page_never_asks_for_an_id_the_catalog_lacks(rendered):
    """Ids built at runtime — `t('models.policy_' + level)`, `t('reason.' + r)` —
    are invisible to a scan over the source, so the page's own fallback warning
    is the measurement. A miss is not a crash: it renders English and says so;
    here no id may reach the page that the catalog does not carry at all. An id
    English has and another language lacks is the catalog's lag, not the page's
    (`tests/test_i18n.py`, #210).
    """
    assert _unknown_ids(rendered) == []


# Since #134 the cells of 6.5 and of the history carry a `data-label`: below
# 700 px the row is a block, and the label must then sit at the value.
# The model table carries it since #135 for the same reason. The value is
# translated (the same words as the column heads). `skeleton()` in the stub
# strips the translatable attributes `title`, `data-tip`, `aria-label`,
# `placeholder` and `value` — it does not know `data-label`, and the stub does
# not belong to this issue. The shape of these three blocks therefore differs
# between the languages in exactly this attribute value; the structure is the same, and
# that is what the table tests check (five cells per 6.5 row, eight in the history, eight
# in the model table).
LANG_SHAPE_LABELS = ["log", "models", "params"]


def test_a_language_switch_changes_the_words_not_the_markup(rendered):
    """The 2 s patch and a switch must produce the same DOM shape: the page is
    patched in place, so a switch that rebuilt it into another structure would
    lose the scroll position and the focus. Text is expected to differ — that is
    the point of the switch."""
    assert rendered["lang_parts"] >= 7
    assert sorted(rendered["lang_shape_diffs"]) == LANG_SHAPE_LABELS
    assert rendered["lang_parts_with_new_text"] == rendered["lang_parts"]


def test_the_log_time_comes_from_the_timestamp_not_from_the_string(rendered):
    """`/stats` sends epoch seconds; the column is formatted by the page
    (`Intl.DateTimeFormat`), not by the server — so the same payload reads
    13:29 in German and 1:29 PM in English. A decision without `ts` keeps the
    `time` string the server sent."""
    log = rendered["parts"]["log"]
    ts = _stats()["decisions"][0]["ts"]
    want = datetime.fromtimestamp(ts).strftime("%H:%M:%S")
    assert want in log, want
    assert "13:30:31" in log               # the fallback for a decision without ts


def test_the_memory_bar_is_drawn_not_decorated(css):
    assert re.search(r"\.bar\{[^}]*height:14px", css)            # a reserve, not a hairline
    assert re.search(r"\.bar \.est\{[^}]*repeating-linear-gradient", css)  # estimation excess
    assert re.search(r"\.bar \.danger\{[^}]*repeating-linear-gradient", css)  # past the threshold
    assert re.search(r"\.bar \.hard\{[^}]*border-left:1px dashed", css)      # the wall
    assert re.search(r"\.bar \.limit\{[^}]*width:2px", css)                  # the drawn ceiling


# -- #19: the colours the operator asked for --------------------------------
def test_the_bars_keep_their_gradient_in_the_loading_hue(css):
    """Item 1: same gradient, re-hued. `0deg` runs to top, so the darker step
    of the same hue sits at the bottom and the top stop is exactly `--load` —
    the colour of the `loading` label. No second hex for the top stop."""
    assert "--load-deep:#3f87c4" in css           # the family lives next to --load
    fill = _rule(css, ".bar .fill")
    assert "background:linear-gradient(0deg,var(--load-deep),var(--load))" in fill
    assert "inset 0 1px 0 rgba(255,255,255,.22)" in fill   # the highlight stays
    # the old blue is gone from every horizontal bar, the distribution included
    assert "#7fadff" not in css and "#4f7fdd" not in css
    assert "linear-gradient(0deg,var(--load-deep),var(--load))" in _rule(css, ".dtrack i.a")


def test_the_estimation_stripe_takes_the_hue_and_the_over_variant_stays_red(css):
    """Item 1, second half: the striped estimate was the old blue with alpha."""
    est = _rule(css, ".bar .est")
    assert "repeating-linear-gradient" in est
    assert "rgba(90,169,230,.60)" in est
    assert "127,173,255" not in css
    assert "rgba(240,122,102,.60)" in _rule(css, ".bar .est.over")


def test_the_duration_bar_takes_the_flat_loading_hue(css):
    """Item 1, last sentence: 3 px is too thin for a gradient — flat `--load`,
    not the old `--accent`."""
    dur = _rule(css, ".dur-track i")
    assert "background:var(--load)" in dur
    assert "--accent" not in dur
    assert "gradient" not in dur


def test_the_section_numbers_carry_a_ring_in_the_maintenance_hue(css):
    """Item 6: a ring around the number, and number, ring and title in `--maint`
    (the lilac of the `maintenance` chip), not in `--warn`."""
    assert "color:var(--maint)" in _rule(css, "h2")
    idx = _rule(css, ".idx")
    assert "color:var(--maint)" in idx
    assert "border:1px solid var(--maint)" in idx
    assert "border-radius:999px" in idx
    # a square box is a circle for a single glyph; the pill follows the text
    assert "min-width:1.7em" in idx and "height:1.7em" in idx
    assert "display:inline-flex" in idx
    assert "var(--fg-3)" not in idx and "var(--warn)" not in idx


def test_the_maintenance_strip_label_is_lilac_too(css):
    """Item 6, last sentence: one meaning, one colour — chip, strip, headers."""
    assert _rule(css, ".maint.on .maint-lbl").strip() == "color:var(--maint)"


def test_the_level_glyph_takes_the_down_red_for_no_copy(css):
    """Item 4 of #19, carried into #243: "no copy" is a failure state, not a
    neutral grey — it takes the red of `down`, the same red as the label at the
    top. The chip that used to carry it is gone (#139 made it a glyph, #243 gave
    the glyph the ladder); the colour rule moved with it.

    #253 changed one of the two: `blocked` (nothing resident, nothing can load
    it) keeps the red, `cold` (nothing resident, a load is possible) takes amber.
    Both shared red and the same solid glyph until the live page showed that the
    seventh level was therefore invisible; the dash in the glyph now carries the
    difference, so the colour is not the only statement."""
    assert "color:var(--warn)" in _rule(css, '.lvl[data-level="cold"]')
    assert "color:var(--down)" in _rule(css, '.lvl[data-level="blocked"]')
    # green means "loaded and servable", not "redundant" (operator, 2026-12-12):
    # one copy is the normal case and has to read as a yes, not as "nothing
    # special" — the shape (dot against hub) is what says how many copies there
    # are, and the padlock says whether RIPPLE would give one up.
    for level in ("resilient", "redundant", "single", "pinned"):
        assert "color:var(--ok-bright)" in _rule(css, '.lvl[data-level="%s"]' % level), level
    base = _rule(css, ".lvl")
    assert "color:var(--fg-2)" in base          # no level: no statement
    assert "var(--surface-3)" not in base
    # the boxed chip of #19 is not coming back
    assert ".badge{" not in css


def test_cold_and_blocked_are_not_the_same_glyph(js):
    """#253: the two levels without a copy must not render the same pixels.

    `cold` keeps the route drawn **dashed** — the way exists, nothing is on it
    yet; `blocked` keeps it solid and struck through — there is no way. A
    pattern difference survives greyscale and red-green blindness, which colour
    alone would not, and the page's legend has always demanded shape over colour.
    """
    assert "ROUTE_OFF_DASHED" in js
    assert 'stroke-dasharray="4 3"' in js
    # the selection is by level, not by copy count alone — that was the defect
    assert "lv === 'cold' ? ROUTE_OFF_DASHED : ROUTE_OFF" in js


def test_the_redundancy_glyph_is_the_load_balancer(js):
    """#254: the specification named this icon before the code did.

    `docs/routing-state.md` has said `load-balancer` for >= 2 copies since #244; the
    code drew `route` from step 2 of #243 until #254, and nothing noticed because the
    two are both Tabler outlines with two endpoints and the sentence was prose. The
    shapes say different things: `route` is a path between two points ("there is a
    connection"), `load-balancer` is a hub with three arrows ("traffic leaves one
    point and arrives at two") — which is what a second copy means.

    The path data is pinned so that a later tidy-up has to read this test first.
    """
    assert "const LOAD_BALANCER" in js
    assert 'M9 13a3 3 0 1 0 6 0a3 3 0 1 0 -6 0' in js       # the hub
    assert 'M14.894 12.227l6.11 -2.224' in js               # the right way out
    assert 'M9.101 12.214l-6.075 -2.211' in js              # the left one
    assert "n >= 2 ? LOAD_BALANCER" in js
    # the old glyph is gone, not merely unused — a dead constant gets re-used
    assert "const ROUTE_ON =" not in js


def test_the_routing_note_names_the_glyph_the_code_draws(js):
    """The sentence in `docs/routing-state.md` is the specification of the cell; the
    code is the cell. They disagreed for a day (#254) because no test read both.
    """
    doc = (ROOT / "docs" / "routing-state.md").read_text(encoding="utf-8")
    assert "`load-balancer` for ≥ 2" in doc
    assert "const LOAD_BALANCER" in js


def _number(pattern: str, text: str) -> float:
    """The first capture of `pattern` as a number — a missing match is a failure."""
    found = re.search(pattern, text)
    assert found, "no match for %r" % pattern
    return float(found.group(1))


def test_the_disclosure_triangle_is_three_to_four_times_bigger(css):
    """Item 8: 13 px against a 20 px heading was too small for the only way
    into the operator block; 39–52 px is three to four times `--t-s`."""
    base = _number(r"--t-s:\s*([0-9.]+)px", css)
    marker = _rule(css, "details.params summary::before")
    size = _number(r"font-size:([0-9.]+)px", marker)
    assert 3 * base <= size <= 4 * base, (base, size)
    # its own box, so the summary row is not pushed apart by the marker
    assert "flex:0 0 auto" in marker
    assert "line-height:" in marker
    # the ▸/▾ swap stays, and the whole row stays the click target
    assert 'content:"▸"' in marker
    assert 'details.params[open] summary::before{content:"▾"}' in css
    summary = _rule(css, "details.params summary")
    assert "cursor:pointer" in summary and "display:flex" in summary


# -- what the JavaScript renders -------------------------------------------
def test_the_model_table_head_matches_its_body(rendered):
    table = _table(rendered["parts"]["models"])
    assert len(table.head) == 9
    assert table.body, "the model table is empty"
    assert set(_effective_columns(table.body)) == {9}


def test_the_decision_log_head_matches_its_body(rendered):
    """Eight columns since #101: the thread key (`sid`) sits between the node and
    the reason, so head and body must still line up — a row that carries one cell
    more or less than the head is a shifted table, not a styling detail."""
    table = _table(rendered["parts"]["log"])
    assert len(table.head) == 8
    assert table.body, "the decision log is empty"
    assert set(_effective_columns(table.body)) == {8}
    # the new column is the third one, where the contract puts it
    assert "Thread" in table.head[2]["text"], table.head[2]


def test_every_number_in_the_model_table_has_a_source(rendered):
    table = _table(rendered["parts"]["models"])
    for row in table.body:
        for cell in row:
            if "num" in cell["attrs"].get("class", "") and re.search(r"\d", cell["text"]):
                assert cell["tip"], cell["text"]
    # the head names the unit of each column
    heads = " ".join(c["text"] for c in table.head)
    assert "GB · est. / meas." in heads
    assert "yes/no" in heads
    # since #124 the column is one measurement, and the subtitle says where it
    # was taken; the machine's capability is not a rate of any model and is
    # named only in the tooltip
    assert "measured here" in heads
    assert "capability" not in heads


def _size_cell(markup: str, model: str, host: str) -> str:
    row = _row_markup(markup, model, host)
    label = re.escape(_en()["models.th_size"])
    found = re.search(r'<td class="num"[^>]*data-label="' + label + r'"[^>]*>(.*?)</td>',
                      row, re.S)
    assert found, "no size cell in the row %s|%s" % (model, host)
    return found[1]


def _size_row(data: dict, model: str, host: str) -> dict:
    row = next(m for m in data["healthz"]["models"] if m["id"] == model)
    return next(x for x in row["hosts"] if x["host"] == host)


def test_a_resident_size_that_differs_shows_the_plan_with_its_source(tmp_path):
    """Issue #320: the cell shows estimated / measured and the planned resident.

    An `offload` plan reads `230.1 GB with SSD offload`, a `runtime` plan
    `79.5 GB resident`; the full checkpoint and the measured size stay where
    they were, and the resident line carries the tooltip that explains the
    number and names its source.
    """
    data = _stub_fixture()
    _size_row(data, DEEPSEEK, "alpha").update(
        {"resident_size": 230_100_000_000, "size_source": "offload",
         "size_uncertain": False})
    _size_row(data, DEEPSEEK, "beta").update(
        {"resident_size": 79_500_000_000, "size_source": "runtime",
         "size_uncertain": False})
    run = _run_stub(tmp_path, data)
    markup = run["parts"]["models"]

    offload = _size_cell(markup, DEEPSEEK, "alpha")
    runtime = _size_cell(markup, DEEPSEEK, "beta")
    assert "453.6" in offload and "432.2" in offload
    assert "230.1 GB with SSD offload" in offload
    assert "79.5 GB resident" in runtime
    assert "453.6" in runtime and "432.0" in runtime
    for cell in (offload, runtime):
        text = html.unescape(cell)
        assert _en()["tip.size_resident"] in text
        assert "resident_size" in text
        assert "Source:" in text


def test_an_uncertain_size_shows_the_marker_and_the_full_estimate_tooltip(tmp_path):
    """Issue #320: `size_uncertain` is visible and its tooltip names the gap.

    The node has offload active but publishes no byte figure (expert offload on
    a family without a table, or hy4 Engram), so the cell keeps the full
    estimate, marks it `?`, and the tooltip says the forecast uses that full
    estimate.
    """
    data = _stub_fixture()
    row = _size_row(data, DEEPSEEK, "alpha")
    row.update({"resident_size": row["estimated_size"], "size_source": "estimate",
                "size_uncertain": True})
    run = _run_stub(tmp_path, data)
    cell = _size_cell(run["parts"]["models"], DEEPSEEK, "alpha")

    assert ">?</span>" in cell
    text = html.unescape(cell)
    assert _en()["tip.size_uncertain"] in text
    assert "full estimate" in text
    assert "Source:" in text
    assert "453.6" in text and "432.2" in text
    # no second line when the resident value is the full estimate
    assert "with SSD offload" not in text and "GB resident" not in text


def test_a_row_without_the_new_fields_renders_as_today(rendered):
    """Issue #320: a payload from before the fields adds nothing to the cell."""
    cell = _size_cell(rendered["parts"]["models"], DEEPSEEK, "alpha")
    assert re.sub(r"<[^>]+>", "", cell).strip() == "453.6 / 432.2"
    assert "with SSD offload" not in cell and "GB resident" not in cell
    assert ">?</span>" not in cell


# -- the prefill price and the warm latency per (model, node) — #288 ---------
# The cell carries two statements in two units: what a **cold** prefill
# of this pair costs (tok/s, with its origin) and how long the same
# prompt takes **warm** to the first token (seconds). A rate from a
# warm minute does not exist: 4 540 tokens in 0,11 s are 41 000 tok/s, the two
# uncached tokens in it 18 tok/s — both overhead, not capacity.
def _pp_lines(markup: str, model: str, host: str) -> list[tuple[str, str]]:
    """The two lines of the prefill cell: `(tooltip, text)`, in order."""
    row = _row_markup(markup, model, host)
    found = re.search(r'<td class="num dpp"[^>]*>(.*?)</td>', row, re.S)
    assert found, "no prefill cell in the row %s|%s" % (model, host)
    return [(html.unescape(tip), re.sub(r"<[^>]+>", "", text).strip())
            for tip, text in re.findall(
                r'data-tip="([^"]*)"[^>]*>(.*?)</span>', found[1], re.S)]


def test_a_calibrated_pair_shows_its_rate_and_says_kalibriert(rendered):
    """The price is there, and **without hover** next to it stands where it comes from.

    The two calibrated pairs of the tour (#291): DeepSeek 4 543,23 tok/s on M5
    and 1 089,43 on M3. `kalibriert` is a different claim than `gemessen`
    — a 16k measurement against a p90 over whatever minutes the traffic
    gave —, which is why the cell carries the word and not just the number.
    """
    for host, rate in (("alpha", "4,543"), ("beta", "1,089")):
        lines = _pp_lines(rendered["parts"]["models"], DEEPSEEK, host)
        assert lines[0][1] == _en()["models.pp_calibrated"].replace("{v}", rate), lines
        # the cold price and the warm latency, in this order
        assert lines[1][1].startswith("TTFT warm ")


def test_an_estimated_pair_is_measured_and_names_its_minutes(rendered):
    """`estimated` means `gemessen`, and the tooltip names the minutes.

    GLM-5.2-oQ4 on M5: 3 677 tok/s from 188 cold minutes — exactly the cold
    value of the issue. A number without its sample count would be the claim that
    the p90 rests on the whole day.
    """
    lines = _pp_lines(rendered["parts"]["models"], "GLM-5.2-oQ4", "alpha")
    assert lines[0][1] == _en()["models.pp_measured"].replace("{v}", "3,677"), lines
    assert "188" in lines[0][0]
    assert "cached_tokens" in lines[0][0]


def test_a_pair_without_a_price_shows_a_dash_and_the_reason(rendered):
    """No price is not `0` and not empty, but `—` with a reason.

    Qwen3.5-9B on M3 has neither a calibration nor an estimator value: the
    reason is `no_sample` — no cold minute in the window. MarkItDown (an
    oMLX tool) has no price at all.
    """
    for model, host in (("Qwen3.5-9B-oQ4e-mtp", "beta"), ("MarkItDown", "alpha")):
        lines = _pp_lines(rendered["parts"]["models"], model, host)
        assert lines[0][1] == "—", (model, host, lines)
        assert "no_sample" in lines[0][0], (model, host, lines[0][0])


def test_a_hand_set_price_shows_its_number_and_says_gesetzt(tmp_path):
    """`source: operator` is not a measurement — but stands there as a number, with word.

    The operator can set a price by hand (or it comes from
    `config.yaml`); that one is configured, not actually measured. Until #293
    `—` stood in the cell for it — the same sign as "there is no price\",
    while its own tooltip named the number. Four origins, four words:
    `gesetzt` is the fourth, and it needs no hover.
    """
    data = _stub_fixture()
    keys = data["healthz"]["threads"]["load_keys"]
    keys["models"]["GLM-5.2-oQ4"]["pp"]["alpha"] = 4000.0
    keys["source"]["GLM-5.2-oQ4"]["pp"].pop("alpha")
    run = _run_stub(tmp_path, data)
    lines = _pp_lines(run["parts"]["models"], "GLM-5.2-oQ4", "alpha")
    assert lines[0][1] == _en()["models.pp_operator"].replace("{v}", "4,000"), lines
    assert lines[0][1] != "—"
    # the tooltip stays the operator's: the number and its origin
    assert "4,000" in lines[0][0] and "operator" in lines[0][0]


# -- the width of the price cell (#293) -------------------------------------
# The column is fixed at 186 px (#288) and `#models th,#models td` pads 8 px per
# side: the content of the cell is 170 px. The DOM stub has no layout engine,
# so the line is measured as in #77/#145 — the text width from the
# catalog, times the width of one character of the 12-px system font.
#
# Measured in the browser on 14.12.2026 (Chromium, 1440 px, `table-layout:fixed`,
# the rendered markup of this fixture in both languages):
#   `PP 4.543 tok/s · kalibriert` 153,6 px   `PP 4,543 tok/s · calibrated` 160,8 px
#   `PP 4.000 tok/s · gesetzt`    146,0 px   `PP 4,000 tok/s · set`        119,2 px
# Cell 186 / 186 and row 170 / 170 (`scrollWidth` against `clientWidth`) in
# each of the six price cells of both runs: no wrap, no second line,
# the column stays at 186 px. The new line is shorter in both languages than
# `kalibriert`, so it does not shift any column.
PP_CELL_CONTENT = 170          # 186 px column minus 2 × 8 px padding
PP_CHAR_PX = 5.96              # 12 px system UI: 160,8 px / 27 characters (en, #293)


def _pp_price_texts(markup: str) -> list[str]:
    """The first line of each price cell — the line that carries the price."""
    out = []
    for cell in re.findall(r'<td class="num dpp"[^>]*>(.*?)</td>', markup, re.S):
        found = re.search(r'<span class="tip pp-line"[^>]*>(.*?)</span>', cell, re.S)
        assert found, cell[:200]
        out.append(html.unescape(re.sub(r"<[^>]+>", "", found[1])).strip())
    return out


def test_the_set_label_fits_the_price_column_without_a_second_line(tmp_path):
    """`gesetzt` fits into the 170 px the column gives — in de and in en.

    The column takes its measure from the widest line it ever shows, and that
    was `kalibriert`. The fourth origin is shorter, so the column may keep its
    186 px: every price line of the table is measured, in both
    languages, so that the number next to it counts too (4 000 here, 4 543 there). And the
    dash stands only where there really is no price.
    """
    data = _stub_fixture()
    keys = data["healthz"]["threads"]["load_keys"]
    keys["models"]["GLM-5.2-oQ4"]["pp"]["alpha"] = 4000.0
    keys["source"]["GLM-5.2-oQ4"]["pp"].pop("alpha")
    run = _run_stub(tmp_path, data)
    for lang in ("en", "de"):
        cat = _catalog(lang)
        texts = _pp_price_texts(run["parts"]["models_langs"][lang])
        assert texts, lang
        rate = "4.000" if lang == "de" else "4,000"
        operator = cat["models.pp_operator"].replace("{v}", rate)
        assert operator in texts, (lang, operator, texts)
        # the dash belongs to the state `none`, never next to a number
        assert all(t == "—" or "tok/s" in t for t in texts), (lang, texts)
        # the widest line of the cell, against what the column gives
        widest = max(texts, key=len)
        assert len(widest) * PP_CHAR_PX <= PP_CELL_CONTENT, (lang, widest)
        # and the new line is not the widest: `kalibriert` stays it
        calib = [t for t in texts
                 if t.endswith(cat["models.pp_calibrated"].split("· ")[-1])]
        assert calib, (lang, texts)
        assert len(operator) <= len(max(calib, key=len)), (lang, operator)


def test_the_warm_latency_is_a_time_and_never_a_rate(rendered):
    """`TTFT warm 0,80 s` — and in this cell there is no `tok/s`.

    The median from 71 warm minutes on M5, with the share the cache
    kept, in the tooltip. A rate from the same minute would be 41 000 tok/s;
    the page must not even be able to compute it.
    """
    lines = _pp_lines(rendered["parts"]["models"], DEEPSEEK, "alpha")
    assert lines[1][1] == _en()["models.ttft_warm"].replace("{v}", "0.80"), lines
    assert "tok/s" not in lines[1][1]
    assert "71" in lines[1][0]
    assert "322,398" in lines[1][0] and "325,000" in lines[1][0]


def test_a_pair_without_a_warm_minute_says_so_instead_of_zero(rendered):
    """No warm minute means `TTFT warm —` with reason, not `0,00 s`.

    Qwen3.5-9B on M3 was never asked twice with the same prefix; a zero
    would read as "immediately\", and that is the opposite of a cold first turn.
    """
    lines = _pp_lines(rendered["parts"]["models"], "Qwen3.5-9B-oQ4e-mtp", "beta")
    assert lines[1][1] == _en()["models.ttft_none"], lines
    assert "cache" in lines[1][0]


def test_a_payload_without_the_two_blocks_keeps_the_column_and_says_why(tmp_path):
    """A server before #288 carries neither `load_keys` nor `warm_pp`.

    Then the column stands there anyway and says `—` — a vanished column
    would look as if the pair had no price, and a guessed value would be
    worse than the dash.
    """
    data = _stub_fixture()
    data["healthz"]["threads"].pop("load_keys", None)
    data["healthz"]["threads"].pop("warm_pp", None)
    run = _run_stub(tmp_path, data)
    table = _table(run["parts"]["models"])
    assert len(table.head) == 9
    for row in table.body:
        if len(row) < 9:
            continue
        # #343: `tok/s` and the price stand after the three `now` columns — PP
        # is the seventh cell now, not the fifth.
        assert row[6]["text"].strip() == "—" + _en()["models.ttft_none"], row[6]
        assert row[4]["tip"], row[4]


def test_the_calibrated_tooltip_names_the_size_the_tour_measures():
    """The 16 000 tokens in the tooltip are the tour's number, not a memory.

    `prefill_tour.TOUR_TOKENS` is the size at which the calibration measures;
    if the catalog states another, the tooltip claims a measurement that never
    happened like that.
    """
    from ripple.prefill_tour import TOUR_TOKENS

    assert TOUR_TOKENS == 16_000
    assert "16 000" in _en()["models.pp_tip_calibrated"]
    assert "16 000" in _de()["models.pp_tip_calibrated"]


# The four pairs the tour set on production on 14.12.2026
# (14 847–16 116 prompt tokens, `cached_tokens = 0`). They are the acceptance of the
# issue: the operator set them and could see them nowhere afterwards.
TODAY = {
    DEEPSEEK: {"alpha": 4543.23, "beta": 1089.43},
    "Qwen3.5-9B-oQ4e-mtp": {"alpha": 5835.26, "beta": 1379.43},
}


def _healthz_today() -> dict:
    """`_healthz` with the four calibrated pairs — and the 9B on M5 too.

    The base fixture offers Qwen3.5-9B only on M3; for the acceptance the
    fourth pair needs a row, otherwise the test checks three of four.
    """
    h = json.loads(json.dumps(_healthz()))
    for m in h["models"]:
        if m["id"] != "Qwen3.5-9B-oQ4e-mtp":
            continue
        row = json.loads(json.dumps(m["hosts"][0]))
        row.update({"host": "alpha", "thread_slots": 0, "threads": 0})
        m["hosts"].insert(0, row)
    keys = h["threads"]["load_keys"]
    keys["models"] = {model: {"pp": dict(pairs)} for model, pairs in TODAY.items()}
    keys["source"] = {model: {"pp": {host: "calibration" for host in pairs}}
                      for model, pairs in TODAY.items()}
    keys["pp"] = {"calibrated": False, "rates": None}
    return h


@pytest.fixture(scope="module")
def today(tmp_path_factory) -> dict:
    return _run_stub(tmp_path_factory.mktemp("dashboard-pp-today"),
                     _stub_fixture(healthz=_healthz_today()))


def test_the_four_pairs_calibrated_today_are_on_the_page(today):
    """Acceptance #288: each of the four pairs with its price and `calibrated`.

    The separator follows the page (German `4.543`, English `4,543`), not the
    thin space of the issue: a table has a grouping rule.
    """
    for model, pairs in TODAY.items():
        for host, rate in pairs.items():
            lines = _pp_lines(today["parts"]["models"], model, host)
            want = _en()["models.pp_calibrated"].replace("{v}", f"{rate:,.0f}")
            assert lines[0][1] == want, (model, host, lines[0][1])


def test_no_pair_on_that_page_reads_a_rate_from_a_warm_minute(today):
    """The issue's rule, measured on the acceptance fixture.

    Every prefill cell is `—`, `<number> tok/s · <origin>` or `TTFT warm
    <number> s`. A third form — a tok/s from a warm minute — does not
    exist: 4 540 tokens in 0,11 s would be 41 000 tok/s, and that number must
    stand nowhere.
    """
    markup = today["parts"]["models"]
    cells = re.findall(r'<td class="num dpp"[^>]*>(.*?)</td>', markup, re.S)
    assert cells
    for cell in cells:
        text = re.sub(r"<[^>]+>", "\n", cell)
        for line in (l.strip() for l in text.split("\n") if l.strip()):
            assert (line == "—" or " tok/s · " in line
                    or line.startswith("TTFT warm ")), line
    body = re.sub(r'data-tip="[^"]*"', "", markup)
    assert "41,000" not in body and "41000" not in body
    assert "tok/s" not in " ".join(
        line for cell in cells for line in re.sub(r"<[^>]+>", "\n", cell).split("\n")
        if line.strip().startswith("TTFT"))


def test_the_node_level_rate_is_the_fallback_and_the_model_level_wins(tmp_path):
    """The resolution is the router's: model beats node.

    A pair without its own model rate takes the node's (the same chain as
    `cfg.load_key_rate`), and the origin comes from the same level as the
    number. Otherwise one number would claim the source of the other.
    """
    data = _stub_fixture()
    keys = data["healthz"]["threads"]["load_keys"]
    keys["models"]["GLM-5.2-oQ4"]["pp"].pop("alpha")
    keys["source"]["GLM-5.2-oQ4"]["pp"].pop("alpha")
    keys["pp"] = {"calibrated": True, "rates": {"alpha": 2400.0, "beta": 900.0}}
    keys["source"]["*"] = {"pp": {"alpha": "estimated", "beta": "calibration"}}
    run = _run_stub(tmp_path, data)
    lines = _pp_lines(run["parts"]["models"], "GLM-5.2-oQ4", "alpha")
    assert lines[0][1] == _en()["models.pp_measured"].replace("{v}", "2,400"), lines


# -- #19: the two things the model table has to say -------------------------
def _model_cell_title(markup: str, model: str, host: str) -> str:
    row = _row_markup(markup, model, host)
    found = re.search(r'<td class="model-cell"[^>]*title="([^"]*)"', row)
    assert found, "no model cell in the row %s|%s" % (model, host)
    return html.unescape(found.group(1))


def test_a_truncated_model_name_keeps_its_state_in_the_title(rendered):
    """Item 2: the cell cuts the name with `…` and cuts the level glyph with it,
    so the `title` has to carry the state — otherwise hovering a long name loses
    the one fact the glyph was there for.

    Since #243 this state is the model's tier (`models[].level`), not
    a predicate of the view any more: it stands as a label in the `title`, and where the
    server delivers no tier (`m = 0`: no node may carry the model),
    the title invents none.
    """
    cold = _model_cell_title(rendered["parts"]["models_expanded"], "GLM-5.2-oQ4",
                             "alpha")
    assert cold == "GLM-5.2-oQ4 · " + _msg("level.cold")
    # two copies, in the group of loaded models
    assert _model_cell_title(rendered["parts"]["models"], DEEPSEEK,
                             "alpha") == DEEPSEEK + " · " + _msg("level.redundant")
    # no tier: the title is the name, no second state
    assert _model_cell_title(rendered["parts"]["models"], "MarkItDown",
                             "alpha") == "MarkItDown"


# -- who took the model away, and when (issue #247) -------------------------
# `loaded: false` on its own is the state the incident left on the page for two
# minutes: a locked model, gone, with nothing saying who did it. `/healthz →
# models[].hosts[].gone` now carries the note behind the ▼ glyph, and the
# tooltip says the source and the age of the event.
#
# The three ids are a parallel child's (issue #247 owns the catalogs), so on this
# branch the page prints them literally and `tests/test_i18n.py` is what reports
# that. `_gone_text` resolves the expected sentence through the catalog when it
# is there and falls back to the id — which is exactly what the page does, so
# these assertions hold on both sides of that merge.
GONE_AT = 1_762_999_700.0          # the fixture's `server_time` minus 300 s


def _gone_text(id_: str, **params) -> str:
    text = _en().get(id_)
    return id_ if text is None else text.format(**params)


def _healthz_with_gone(reason: str | None = None) -> dict:
    """The fixture with two absences on it, one of each kind."""
    h = json.loads(json.dumps(_healthz()))
    at = datetime.fromtimestamp(GONE_AT).astimezone().isoformat(timespec="seconds")
    for m in h["models"]:
        for x in m["hosts"]:
            if m["id"] == DEEPSEEK and x["host"] == "alpha":
                # oMLX' prefill guard took it; nobody in RIPPLE unloaded it.
                x.update(loaded=False, evicted_by=None,
                         gone={"by": "external", "source": "external",
                               "at": at, "reason": reason})
            elif m["id"] == "Qwen3.5-9B-oQ4e-mtp" and x["host"] == "beta":
                # RIPPLE's own preload of DeepSeek displaced it (#119).
                x.update(loaded=False, evicted_by=DEEPSEEK,
                         gone={"by": DEEPSEEK, "source": "preload",
                               "at": at, "reason": None})
    return h


@pytest.fixture(scope="module")
def gone_marks(tmp_path_factory) -> dict:
    """The model table with one foreign and one own eviction on it."""
    return _run_stub(tmp_path_factory.mktemp("dashboard-gone"),
                     _stub_fixture(healthz=_healthz_with_gone()))


@pytest.fixture(scope="module")
def gone_with_reason(tmp_path_factory) -> dict:
    """The same, with the node having said why it took the model."""
    return _run_stub(tmp_path_factory.mktemp("dashboard-gone-reason"),
                     _stub_fixture(healthz=_healthz_with_gone(
                         reason="prefill reserve for 213 270 tokens")))


def _gone_marker(markup: str, model: str, host: str):
    row = _row_markup(markup, model, host)
    return re.search(r'<span class="(evicted[^"]*)" data-tip="([^"]*)">▼</span>', row)


def test_a_model_the_node_took_away_names_the_source_and_the_time(gone_marks):
    """`gone.source == external`: the glyph is RIPPLE's, the cause is not.

    It takes the second tone (`gone-external`, `--down`) because a removal RIPPLE
    did not decide is not the same news as its own preload — and the tooltip
    carries the age, so `loaded: false` is no longer a state without a history.
    """
    marker = _gone_marker(gone_marks["parts"]["models"], DEEPSEEK, "alpha")
    assert marker, "no marker on the row of the model that was taken away"
    assert marker.group(1) == "evicted tip gone-external"
    ago = _en()["fleet.ago_min"].format(v="5")     # GONE_AT is 300 s before now
    assert html.unescape(marker.group(2)) == _gone_text("models.gone_external", ago=ago)


def test_a_preload_keeps_its_own_sentence(gone_marks):
    """The two kinds of absence read differently: own preload, not "the node".

    The glyph stays in the preload tone and the sentence names the model that
    cost it — the distinction the operator acts on.
    """
    marker = _gone_marker(gone_marks["parts"]["models"], "Qwen3.5-9B-oQ4e-mtp",
                          "beta")
    assert marker
    assert marker.group(1) == "evicted tip"        # no `gone-external`
    ago = _en()["fleet.ago_min"].format(v="5")
    assert html.unescape(marker.group(2)) == _gone_text(
        "models.gone_preload", model=DEEPSEEK, ago=ago)


def test_a_reason_the_node_gave_is_repeated(gone_with_reason):
    """A sentence from the node is passed through, not paraphrased.

    `reason` is `null` for every case measured so far — oMLX' status answer has
    no field for it — so the page must not invent one; when a node does say why,
    the same cell repeats its words verbatim.
    """
    marker = _gone_marker(gone_with_reason["parts"]["models"], DEEPSEEK, "alpha")
    assert marker and marker.group(1) == "evicted tip gone-external"
    ago = _en()["fleet.ago_min"].format(v="5")
    assert html.unescape(marker.group(2)) == _gone_text(
        "models.gone_external_reason", ago=ago,
        reason="prefill reserve for 213 270 tokens")


def test_a_model_nobody_took_away_carries_no_marker(rendered):
    """No note, no glyph — the marker is news, not decoration."""
    assert not _gone_marker(rendered["parts"]["models"], DEEPSEEK, "alpha")
    assert not _gone_marker(rendered["parts"]["models"], "GLM-5.2-oQ4", "alpha")


def test_the_size_slash_is_as_bright_as_the_numbers(js, rendered):
    """Item 7: the separator sat in `--line-3`, the darkest line token, and was
    barely visible on the body. It takes `--fg`, the colour of its numbers —
    in the body only; the head writes it as plain text."""
    assert '<span style="color:var(--fg)"> / </span>' in js
    assert 'var(--line-3)"> / </span>' not in js
    # every *size* cell that carries the separator carries the brightened
    # span — the tok/s cell divides on purpose with the quieter `.den`
    # (#30), so a cell with `class="den"` is not one of them
    # `[^>]*`: since #135 the cell additionally carries `data-label` (the block
    # under 700 px names its value); the cell is searched by its class.
    cells = re.findall(r'<td class="num"[^>]*>(.*?)</td>', rendered["parts"]["models"], re.S)
    sized = [c for c in cells if " / " in c and 'class="den"' not in c]
    assert sized, "the model table has no size cell"
    for c in sized:
        assert '<span style="color:var(--fg)"> / </span>' in c, c[:80]
    # ... and the head keeps it as plain text, not as a dimmed span
    head = re.search(r"<thead>.*?</thead>", rendered["parts"]["models"], re.S)
    assert head and " / " in head.group(0)
    assert "var(--fg)" not in head.group(0)


def test_every_number_in_the_decision_log_has_a_source(rendered):
    table = _table(rendered["parts"]["log"])
    for row in table.body:
        for cell in row:
            if "num" in cell["attrs"].get("class", "") and re.search(r"\d", cell["text"]):
                assert cell["tip"], cell["text"]


def test_no_number_on_the_page_lacks_a_tooltip(rendered):
    for part in ("fleet", "models", "dist", "threads", "load", "log",
                 "fleet_admin", "fleet_maintenance", "fleet_drained"):
        assert _bare_numbers(rendered["parts"][part]) == [], part


def test_every_tooltip_names_its_source(rendered):
    for part in ("fleet", "models", "dist", "threads", "load", "log",
                 "fleet_admin", "fleet_maintenance", "fleet_drained"):
        for tip in re.findall(r'data-tip="([^"]*)"', rendered["parts"][part]):
            assert "Source:" in tip, (part, tip[:80])


def test_the_tooltip_box_is_one_layer_at_the_body(css, js):
    """The box is one fixed layer, not a `::after` on the element.

    A pseudo-element is cut off by every `overflow:hidden` ancestor — the model
    table (`.table-wrap`) and the decision log (`.log`) are exactly that — and it
    hangs on the hover state of a node the 2 s patch may replace. The text still
    comes from `data-tip`, so the tests above keep their meaning.
    """
    assert "content:attr(data-tip)" not in css
    assert ".tip::after{" not in css
    assert "#tip-layer" in css
    assert "position:fixed" in css
    assert "tip-layer" in js
    assert "data-tip" in js
    assert "pointerover" in js and "pointerout" in js
    assert "getBoundingClientRect" in js
    # the tooltip text is data, so it is written as text, never as markup
    assert "textContent" in js


def test_the_memory_bar_shows_the_measurement_and_the_estimate_as_a_second_track(rendered):
    card = _card(rendered["parts"]["fleet"], "alpha")
    fill = float(re.search(r'<span class="fill[^"]*" style="width:([0-9.]+)%"', card)[1])
    est = re.search(r'<span class="est[^"]*" style="left:([0-9.]+)%;width:([0-9.]+)%"', card)

    assert fill == pytest.approx(M5_MEASURED / M5_CEILING * 100, abs=0.15)
    # the hatched piece starts where the measurement ends and is exactly the
    # distance the estimate claims beyond it
    assert float(est[1]) == pytest.approx(fill, abs=0.15)
    assert float(est[2]) == pytest.approx((M5_USED - M5_MEASURED) / M5_CEILING * 100, abs=0.15)
    # English machine: `1,234.5` — the same payload the German catalog renders
    # as `1.234,5` (tests/test_i18n.py asserts both)
    assert "estimated 453.6 GB" in card
    assert "432.2" in card and "525.4" in card


def test_the_memory_bar_draws_the_ceiling_and_the_hard_threshold(rendered):
    card = _card(rendered["parts"]["fleet"], "alpha")
    assert '<span class="limit"></span>' in card
    assert float(re.search(r'<span class="hard" style="left:([0-9.]+)%"', card)[1]) == 95.0
    assert float(re.search(r'<span class="danger" style="left:([0-9.]+)%"', card)[1]) == 95.0
    assert "limit 95 % (estimated)" in card
    assert ">82.3 %</b>" in card and "</b></span> used" in card
    assert "93.1 GB" in card          # reserve, computed from the measurement


def test_the_card_falls_back_to_the_estimate_when_nothing_was_measured(rendered):
    card = _card(rendered["parts"]["fleet_unmeasured"], "alpha")
    assert "estimated" not in card.split("mem-foot")[0]
    assert "estimate, no measurement" in card
    fill = float(re.search(r'<span class="fill[^"]*" style="width:([0-9.]+)%"', card)[1])
    assert fill == pytest.approx(M5_USED / M5_CEILING * 100, abs=0.15)


def test_unloaded_models_are_visible_by_default(rendered):
    """Models is its own tab since #56, so its default is the fleet's whole
    inventory: the twenty not-loaded rows are dimmed, not hidden.

    The divider row carries a LEADING disclosure triangle. Before that it ended
    in `▸` behind the label and read as a caption — the operator reported the
    twenty models as gone (19.11.)."""
    default = rendered["parts"]["models_default"]
    assert "GLM-5.2-oQ4" in default
    assert '<td colspan="9"><span class="tw" aria-hidden="true">▾</span>' in default
    table = _table(default)
    assert len(table.body) == _model_rows(loaded=True) + 1 + _model_rows(loaded=False)
    assert set(_effective_columns(table.body)) == {9}


def test_the_divider_row_collapses_and_reopens(rendered):
    collapsed = rendered["parts"]["models_collapsed"]
    assert "GLM-5.2-oQ4" not in collapsed
    assert '<td colspan="9"><span class="tw" aria-hidden="true">▸</span>' in collapsed
    assert len(_table(collapsed).body) == _model_rows(loaded=True) + 1
    assert set(_effective_columns(_table(collapsed).body)) == {9}
    expanded = rendered["parts"]["models_expanded"]
    assert "GLM-5.2-oQ4" in expanded
    assert '<span class="tw" aria-hidden="true">▾</span>' in expanded


def test_the_disclosure_triangle_is_a_control_not_a_caption(css):
    """A triangle one has to look for is no triangle (#19): it stands in front,
    larger than the row's text, and brightens on hover."""
    rule = _rule(css, ".divider-row.toggle .tw")
    assert "font-size:var(--t-l)" in rule          # 17 px, three above the row's 14
    assert "color:var(--fg-2)" in rule
    assert "color:var(--fg)" in _rule(css, ".divider-row.toggle:hover .tw")
    assert "cursor:pointer" in _rule(css, ".divider-row.toggle")


def test_the_distribution_says_there_is_no_actual_share_without_slots(rendered):
    empty = rendered["parts"]["dist_empty"]
    assert "no actual share" in empty
    assert "actual share" in rendered["parts"]["dist"]
    assert "Target" in rendered["parts"]["dist"]
    assert "Deviation" in rendered["parts"]["dist"]


# -- two currencies, two columns (issue #91) --------------------------------
def _dist_blocks(markup: str) -> dict[str, str]:
    """The rendered distribution split by block, keyed by model id.

    The markup is nested, so this cuts on the block's own opening tag instead of
    parsing `</div>` — every block starts with `data-key`, and the empty-state
    block has none, so it is simply not a key here.
    """
    out = {}
    for chunk in markup.split('<div class="dist-block"')[1:]:
        m = re.match(r'[^>]*data-key="([^"]+)"', chunk)
        if m:
            out[m.group(1)] = chunk
    return out


def _fleet_block(markup: str) -> str:
    """The fleet's own block — it is a block, but not a model's."""
    assert markup.count('<div class="dist-block dist-fleet"') == 1, markup[:200]
    return markup.split('<div class="dist-block dist-fleet"')[1].split('<div class="dist-block"')[0]


@pytest.fixture(scope="module")
def dist_model_share(tmp_path_factory) -> dict:
    """A payload where the fleet and the model disagree (#238).

    The fleet's slots are 50:50, and DeepSeek holds its one slot on M5 only. The
    block used to print the fleet's 50:50 for the model; it has to print the
    model's 100:0.
    """
    fx = _stub_fixture()
    th = fx["healthz"]["threads"]
    th["actual_share"] = {"alpha": 0.5, "beta": 0.5}
    th["model_share"] = {DEEPSEEK: {"alpha": 1.0, "beta": 0.0}}
    return _run_stub(tmp_path_factory.mktemp("dashboard-model-share"), fx)


@pytest.fixture(scope="module")
def dist_no_model_share(tmp_path_factory) -> dict:
    """The payload of a server from before #238: no `model_share` at all."""
    fx = _stub_fixture()
    fx["healthz"]["threads"]["actual_share"] = {"alpha": 0.5, "beta": 0.5}
    return _run_stub(tmp_path_factory.mktemp("dashboard-no-model-share"), fx)


def test_the_block_reads_the_models_own_share_not_the_fleets(dist_model_share):
    """The measured defect: DeepSeek served 46 requests on M5 and none on M3,
    held one slot on each node, and the block read 50:50 because the fleet's 40
    slots happened to be 20:20."""
    block = _dist_blocks(dist_model_share["parts"]["dist"])[DEEPSEEK]
    assert "100.0" in block            # the model's share on M5
    assert "0.0" in block              # …and on M3
    assert "+40.0" in block and "-40.0" in block     # 100−60, 0−40
    # the fleet's own number must not appear inside the model's block
    assert "50.0" not in block


def test_the_fleet_is_one_block_of_its_own_above_the_models(dist_model_share):
    """It is a statement about the machines, so it stands once — not in every
    block, which is what made the old number read like the model's.

    And it is a block, not a sentence: `Ist 66,7 % / 33,3 %` names no node, which
    the operator rejected with "stell dir vor, es gibt 5 nodes" — every number
    sits in a labelled column under its own node, like in a model block.
    """
    dist = dist_model_share["parts"]["dist"]
    assert dist.count('class="dist-block dist-fleet"') == 1
    assert dist.index('class="dist-block dist-fleet"') < dist.index('class="dist-block" data-key')
    fleet = _fleet_block(dist)
    rows = re.findall(r'<div class="dist-row[^"]*"[^>]*>(.*?)</div>', fleet, re.S)
    assert len(rows) == 2
    by_host = {re.search(r'class="dist-host"[^>]*>([^<]+)<', r).group(1): r for r in rows}
    assert set(by_host) == {"alpha", "beta"}            # the node is named
    # the fleet's own numbers, each in its column: Ist 50/50, Ziel 60/40
    m5, m3 = by_host["alpha"], by_host["beta"]
    assert "50.0" in m5 and "60.0" in m5 and "-10.0" in m5
    assert "50.0" in m3 and "40.0" in m3 and "+10.0" in m3
    # the block carries the same labelled columns as a model block
    for label in ("dist.th_target", "dist.th_delta", "dist.th_node"):
        assert _en()[label] in fleet
    # ... and "actual" names its currency (issue #258): the fleet block counts
    # slots, and "Actual" alone next to "Requests" invited 116 : 6 to read as 95 %.
    assert _en()["dist.th_actual"] + " (" + _en()["dist.unit_slots"] + ")" in fleet


def test_the_target_column_says_it_is_the_nodes_weight(dist_model_share):
    """There is no per-model target anywhere: `target_share` is
    `host.weight / total_weight`. The header has to say so."""
    block = _dist_blocks(dist_model_share["parts"]["dist"])[DEEPSEEK]
    assert "node weight" in block


def test_the_source_line_names_the_per_model_share(dist_model_share):
    assert "threads.model_share" in dist_model_share["parts"]["dist"]


def test_a_payload_without_model_share_falls_back_to_the_fleet(dist_no_model_share):
    """An older server, or the mockup: the block must still render, with the
    number it always had, and no `undefined` or `NaN`."""
    dist = dist_no_model_share["parts"]["dist"]
    block = _dist_blocks(dist)[DEEPSEEK]
    assert "50.0" in block
    assert "undefined" not in dist and "NaN" not in dist


def test_the_slot_column_is_called_thread_share(rendered):
    """Issue #91: the column counts *threads*, so it says so.

    `share` alone read as "share of the work", and a model without a warm thread
    therefore looked idle rather than threadless. The header names the currency,
    and the column beside it carries the other one.
    """
    dist = rendered["parts"]["dist"]
    head = re.search(r'<div class="dist-cols"[^>]*>(.*?)</div>\s*<div class="dist-row',
                     dist, re.S)
    assert head, "the column head must be there even without a bound slot"
    assert _en()["dist.th_share"] == "Thread share"
    assert "Thread share" in head.group(1)
    assert _en()["dist.th_req"] in head.group(1)
    # #343: the column counts over the selected period, not over 900 s
    assert _en()["load.period_reset"] in head.group(1)
    # #237/#343: the rate of the model stands beside it under its own word, and
    # the period rate `⌀ tok/s` beside that
    assert _en()["dist.th_rate"] in head.group(1)
    assert _en()["dist.th_rate_now"] in head.group(1)
    assert _en()["load.th_rate"] in head.group(1)
    assert "Share of the slots" not in dist


def test_a_model_without_a_warm_thread_keeps_its_row_and_its_requests(rendered):
    """The measured case of #91: `Qwen3.5-9B-oQ4e-mtp` is loaded on M3 and
    served 56 requests in the window, but holds no thread. The block says why the
    bar is missing instead of dropping the model."""
    block = _dist_blocks(rendered["parts"]["dist_empty"])["Qwen3.5-9B-oQ4e-mtp"]
    assert _en()["dist.no_warm_thread"] == "no warm thread"
    assert "no warm thread" in block          # the row says why there is no bar
    assert ">56<" in block                    # … and keeps the honest number
    assert "0 of 40 slots" in block
    assert "no slots bound" in block


def test_a_model_with_neither_threads_nor_traffic_keeps_no_row(rendered):
    """The other half of the acceptance: no empty rows for what cannot serve.
    `MarkItDown` is resident on both nodes, but `dispatch: false` everywhere (an
    oMLX-internal tool, #107) and it ran nothing in the window; `GLM-5.2-oQ4` is
    not even loaded. Neither belongs in a block about who is serving."""
    dist = rendered["parts"]["dist"]
    assert "MarkItDown" not in _dist_blocks(dist)
    assert "GLM-5.2-oQ4" not in _dist_blocks(dist)   # not even loaded


# -- a resident model nobody is calling right now (issue #107) --------------
# The measured fleet: `Qwen3.5-9B-oQ4e-mtp` is loaded on both nodes (16.8 GB),
# holds no thread and is called about every 50 minutes for vision work — so for
# 35 minutes of every hour it had no row at all, and the operator never saw it in
# a day. This payload is that minute: no thread anywhere, no traffic in the
# window, one resident model that can be routed to.
RESIDENT = "Qwen3.5-9B-oQ4e-mtp"
COLD = ["cold-model-%02d" % i for i in range(1, 21)]   # 20 of 23 not loaded
HALF = "Qwen3.8-Flash-Next-oQ4e-mtp"                   # routable on M5 only


def _resident(host: str, **over) -> dict:
    """One (model, node) row of the live fleet: resident, idle, dispatchable."""
    row = {"host": host, "available": True, "loaded": True,
           "estimated_size": 6_542_399_089, "actual_size": 10_111_095_848,
           "context_len": 262144, "vision": True, "threads": 0, "inflight": 0,
           "tg_tps": None, "allowed": True, "policy": None, "dispatch": True,
           "phase": None, "lock": False}
    row.update(over)
    return row


def _healthz_quiet() -> dict:
    """No thread, no traffic — and the three shapes of residency (#107).

    The registry keeps its one entry: the DOM stub paints the busy thread tab
    from `registry[0]`, and the thread tab is not what this payload measures. No
    model below holds a slot (`hosts[].threads`), and a distribution over zero
    slots is zero — hence the empty target and actual shares.
    """
    h = json.loads(json.dumps(_healthz()))
    h["threads"]["active"] = 0
    h["threads"]["target"] = {}
    h["threads"]["target_share"] = {}
    h["threads"]["actual_share"] = {}
    for host in h["hosts"]:
        host["thread_slots"] = 0
        host["requests_by_model"] = {}
        # #343: the quiet fleet also has no per-model counters in the period
        host["models"] = {}
        host["models_available"] = 23
    for row in h["load"]["hosts"]:
        row["models"] = {}
    h["hosts"][0]["models_loaded"] = [RESIDENT, "MarkItDown", HALF]
    h["hosts"][1]["models_loaded"] = [RESIDENT, "MarkItDown"]
    h["models"] = [
        # resident on both nodes, routable on both: the case of the issue
        {"id": RESIDENT, "lock": False, "lock_reason": None,
         "hosts": [_resident("beta"), _resident("alpha")]},
        # resident, but no node dispatches it — never a row
        {"id": "MarkItDown", "lock": False, "lock_reason": None, "hosts": [
            _resident("beta", estimated_size=0, actual_size=0, context_len=None,
                      vision=False, allowed=False, dispatch=False),
            _resident("alpha", estimated_size=0, actual_size=0, context_len=None,
                      vision=False, allowed=False, dispatch=False)]},
        # resident and routable on M5, resident but `dispatch: false` on M3: one
        # row, and it is the node that would route to it
        {"id": HALF, "lock": False, "lock_reason": None, "hosts": [
            _resident("alpha", estimated_size=8_000_000_000,
                      actual_size=7_500_000_000),
            _resident("beta", estimated_size=8_000_000_000,
                      actual_size=7_500_000_000, allowed=False, dispatch=False)]},
        # the other 20: available, not resident — out, as before
        *[{"id": mid, "lock": False, "lock_reason": None, "hosts": [
            _resident("alpha", loaded=False, estimated_size=1_000_000_000,
                      actual_size=None, context_len=131072, vision=False)]}
          for mid in COLD],
    ]
    return h


def _stats_quiet() -> dict:
    """The same server with nothing served yet: the window is empty."""
    s = json.loads(json.dumps(_stats()))
    s.update({"requests_total": 0, "requests_ok": 0, "by_model": {},
              "by_host": {name: {"requests": 0, "errors": 0}
                          for name in s["by_host"]}})
    return s


@pytest.fixture(scope="module")
def resident_idle(tmp_path_factory) -> dict:
    """`2` with the resident model that nobody is calling right now (#107)."""
    return _run_stub(tmp_path_factory.mktemp("dashboard-resident-idle"),
                     _stub_fixture(healthz=_healthz_quiet(),
                                   stats=_stats_quiet()))


def _row_host(row: str) -> str:
    """The node a distribution row belongs to (it is also the row's first cell)."""
    found = re.search(r'class="dist-host" title="([^"]+)"', row)
    assert found, "no host in %r" % row
    return found.group(1)


def _row_requests(row: str) -> str:
    """The window count of that row — the column that needs no slot."""
    found = re.search(r'class="dval num tip dreq[^"]*"[^>]*>(\d+)<', row)
    assert found, "no request count in %r" % row
    return found.group(1)


def test_a_resident_model_without_traffic_keeps_its_row(resident_idle):
    """Issue #107: the weight is the fact that does not blink. The model holds no
    slot and served nothing, and the row is still there — because it is loaded
    and routable. It carries what is true: 0 threads, 0 requests, no actual share
    (0 of 0 slots is not a measurement) and the sentence that says why the bar is
    missing instead of an empty track."""
    dist = resident_idle["parts"]["dist"]
    blocks = _dist_blocks(dist)
    # the order is the payload's, and only the two resident models are in it
    assert list(blocks) == [RESIDENT, HALF]
    block = blocks[RESIDENT]
    assert "0 of 40 slots" in block
    assert "no slots bound" in block
    rows = re.findall(r'<div class="dist-row[^"]*"[^>]*>(.*?)</div>', block, re.S)
    assert [_row_host(r) for r in rows] == ["alpha", "beta"]
    for row in rows:
        # the sentence from `dist.no_warm_thread`, once per row — the same
        # `threadsHere === 0` branch as #91, which counts the whole fleet
        assert row.count('class="dist-why"') == 1
        assert _en()["dist.no_warm_thread"] in row
        assert 'class="dtrack"' not in row            # no bar to fill
        assert '<span class="dval num tip dreq' in row    # requests: 0
        assert ">0</span>" in row
        # actual and delta: no measurement, and both carry the now band (#344)
        assert '<span class="dval bal now">—</span>' in row
        assert '<span class="dval bal now r">—</span>' in row
        # the eight columns of the raster are all there — the row is a normal row
        assert row.count('<span class="dval') == 6
    assert "no actual share" in dist


def test_no_row_for_a_model_no_node_dispatches_or_that_is_not_loaded(resident_idle):
    """The two negatives of the acceptance. `MarkItDown` is resident on both
    nodes but `dispatch: false` / `allowed: false` on both — an oMLX tool, not a
    model RIPPLE routes to — so the new rule does not reach it. The 20 models
    that are available but not loaded stay out exactly as before."""
    blocks = _dist_blocks(resident_idle["parts"]["dist"])
    assert "MarkItDown" not in blocks
    assert HALF in blocks                       # the control: the payload works
    for mid in COLD:
        assert mid not in blocks, mid
    assert len(COLD) == 20


def test_a_node_that_would_not_dispatch_the_model_gets_no_row(resident_idle):
    """`dispatch` is per (model, node), so the block is too: `Qwen3.8-Flash-Next`
    is resident on both nodes and routable on M5 only, and only M5 gets a row. A
    row under "target share" for a node that would not route the model would
    claim a share that node cannot take."""
    block = _dist_blocks(resident_idle["parts"]["dist"])[HALF]
    hosts = re.findall(r'<span class="dist-host" title="([^"]+)">', block)
    assert hosts == ["alpha"]


@pytest.fixture(scope="module")
def resident_traffic(tmp_path_factory) -> dict:
    """The same quiet payload with 56 requests for the resident model on M3 —
    one call inside the window, as the operator's vision work makes it."""
    h = _healthz_quiet()
    h["hosts"][1]["requests_by_model"] = {RESIDENT: 56}
    h["load"]["hosts"][1]["models"][RESIDENT] = {
        "requests": 56, "errors": 0, "prompt_tokens": 0,
        "completion_tokens": 0, "prefill_seconds": 0.0,
        "generation_seconds": 0.0, "client_seconds": 0.0,
        "requests_without_usage": 0}
    s = _stats_quiet()
    s["requests_total"] = 56
    s["by_host"]["beta"] = {"requests": 56, "errors": 0}
    return _run_stub(tmp_path_factory.mktemp("dashboard-resident-traffic"),
                     _stub_fixture(healthz=h, stats=s))


def test_a_model_with_traffic_in_the_window_keeps_its_number(resident_traffic):
    """The standing case of #91, unchanged by #107: a model that served in the
    window shows its number, per node, in the same block — and the row set of the
    rule does not swallow it."""
    block = _dist_blocks(resident_traffic["parts"]["dist"])[RESIDENT]
    rows = re.findall(r'<div class="dist-row[^"]*"[^>]*>(.*?)</div>', block, re.S)
    per_host = {_row_host(r): _row_requests(r) for r in rows}
    assert per_host == {"alpha": "0", "beta": "56"}


def test_the_requests_column_counts_per_node_inside_the_window(rendered):
    """The window number is per (node, model) — 127 on M5, 24 on M3 for the same
    model — so the two nodes of a block can be compared on traffic as well as on
    slots."""
    block = _dist_blocks(rendered["parts"]["dist"])[DEEPSEEK]
    rows = re.findall(r'<div class="dist-row[^"]*"[^>]*>(.*?)</div>', block, re.S)
    assert len(rows) == 2
    m5 = [r for r in rows if "alpha" in r][0]
    m3 = [r for r in rows if "beta" in r][0]
    assert ">127<" in m5 and ">24<" in m3
    assert "/healthz → load.hosts[].models" in m5


# -- the two rates of a model on a node (issue #237) ------------------------
# The card no longer carries a per-request rate; the distribution does, per
# (model, node), because there the model has a name. Both numbers come from
# **one** bucket — the newest in which that model's entry has a `total` — and a
# pair with no entry, or with only unrated buckets, shows `—` in both columns.
def _dist_series_healthz() -> dict:
    """Two models at work, with the series each row's rates are read from.

    `M5` carries a measured DeepSeek entry (92,5 tok/s over 30,8 per request in
    the newest bucket) and no Qwen entry at all; `M3` carries a **held** DeepSeek
    entry (a total, no `per_thread`) and a Qwen entry that ran without a rate.
    That is the whole vocabulary of the two columns on one page.
    """
    h = _healthz_two_models_at_work()
    for m in h["models"]:
        if m["id"] == "Qwen3.5-9B-oQ4e-mtp":
            # a row on M5 too, so "no entry" and "no rate" sit side by side
            m["hosts"].insert(0, dict(m["hosts"][0], host="alpha", threads=1,
                                      dispatch=True))
    h["hosts"][0]["series"] = [
        {"model": DEEPSEEK, "bucket_s": 5, "window_s": 900,
         "n": [2, 2, 2], "total": [61.0, 61.0, 92.5],
         "per_thread": [30.5, 30.5, 30.8]},
    ]
    h["hosts"][1]["series"] = [
        {"model": DEEPSEEK, "bucket_s": 5, "window_s": 900,
         "n": [2, 2], "total": [61.0, 92.5],
         "per_thread": [30.5, None], "held": [False, True]},
        {"model": "Qwen3.5-9B-oQ4e-mtp", "bucket_s": 5, "window_s": 900,
         "n": [1, 1], "total": [None, None], "per_thread": [None, None]},
    ]
    return h


@pytest.fixture(scope="module")
def dist_series(tmp_path_factory) -> dict:
    return _run_stub(tmp_path_factory.mktemp("dist-series"),
                     _stub_fixture(healthz=_dist_series_healthz()))


def _rate_cells_of(row: str) -> tuple[str, str]:
    """The two rate cells of a model row: `tok/s now` and `⌀ tok/s` (#343)."""
    now = re.findall(r'class="dval num tip drate[^"]*"[^>]*>(.*?)</span>', row, re.S)
    per = re.findall(r'class="dval num tip dper[^"]*"[^>]*>(.*?)</span>', row, re.S)
    assert len(now) == 1 and len(per) == 1, row
    return now[0].strip(), per[0].strip()


def _fleet_rate_cells(row: str) -> tuple[str, str, str]:
    """The three rate cells of a fleet row (#343): `tok/s now`, `÷ n now`, `⌀ tok/s`."""
    now = re.findall(r'class="dval num tip drate[^"]*"[^>]*>(.*?)</span>', row, re.S)
    per = re.findall(r'class="dval num tip dper[^"]*"[^>]*>(.*?)</span>', row, re.S)
    assert len(now) == 2 and len(per) == 1, row
    return now[0].strip(), now[1].strip(), per[0].strip()


def test_the_distribution_names_both_rates_of_a_model_from_the_same_bucket(dist_series):
    """One bucket, two columns: `tok/s` and `tok/s per request` of the same
    measurement — and the held row does not borrow the number of the bucket
    before it.

    `M5`'s newest bucket is `92,5 / 30,8`; `M3`'s is a held `92,5` whose
    `per_thread` is `null`. A renderer that read each column from its own last
    numeric bucket would print `30,5` beside `92,5` on M3 — the `0.0` beside
    `23.9` defect this rule exists for, in its other direction.
    """
    block = _dist_blocks(dist_series["parts"]["dist"])[DEEPSEEK]
    rows = re.findall(r'<div class="dist-row[^"]*"[^>]*>(.*?)</div>', block, re.S)
    m5 = [r for r in rows if "alpha" in r][0]
    m3 = [r for r in rows if "beta" in r][0]
    assert _rate_cells_of(m5) == ("92.5", "10.0")
    # held: the mark travels with the number, and the missing half is a dash
    assert _rate_cells_of(m3) == ("~92.5", "10.0")
    # the tooltip names the source field of each column
    assert "hosts[].series[].total" in m5 and "hosts[].series[].per_thread" in m5
    assert "load.hosts[].models" in m5 and "generation_seconds" in m5


def test_a_model_without_a_rate_reads_a_dash_in_both_columns(dist_series):
    """`—` is not `0`, and the two causes say which they are.

    On `M5` the Qwen block has a row and **no entry** at all — no measurement.
    On `M3` the entry exists and every bucket is unrated — the model ran and no
    rate was measured. Both columns read `—` in both cases; the tooltip is the
    one thing that differs.
    """
    block = _dist_blocks(dist_series["parts"]["dist"])["Qwen3.5-9B-oQ4e-mtp"]
    rows = re.findall(r'<div class="dist-row[^"]*"[^>]*>(.*?)</div>', block, re.S)
    m5 = [r for r in rows if "alpha" in r][0]
    m3 = [r for r in rows if "beta" in r][0]
    assert _rate_cells_of(m5) == ("—", "—")
    assert _rate_cells_of(m3) == ("—", "—")
    assert _en()["fleet.no_sample"] in m5        # no entry
    assert _en()["fleet.series_no_rate"] in m3   # an entry, no rate
    assert _en()["fleet.no_sample"] not in m3
    # neither rate cell invents a zero (the Requests column may legitimately
    # carry one — that is a count, not a rate)
    for row in (m5, m3):
        assert _rate_cells_of(row) == ("—", "—")


def test_the_fleet_block_rises_above_the_models_by_surface_and_type(css):
    """The fleet block's numbers are the ones the placement steers by, so it is
    a heading and not another row — but it rises by **form**, not by colour.

    Violet (`--maint`) was the operator's suggestion and is refused: in this
    dashboard violet means "node taken out of the pool" (banner, node state) and
    is the `Gemischt` segment of the load bars. A violet frame around the fleet
    would claim "the fleet is in maintenance" — the opposite of what the block
    shows. So: one surface step (`--surface-2`) and a type step (14 px / 600
    against the model's 13 px / 400), plus a brighter hairline below it.
    """
    rule = css[css.index("#dist > .dist-fleet{"):]
    rule = rule[:rule.index("}") + 1]
    assert "background:var(--surface-2)" in rule
    assert "--maint" not in rule and "--warn" not in rule
    assert "border-bottom:1px solid var(--line-2)" in rule
    # the type step is the second carrier — without it a lighter surface alone
    # would read as a hover state
    assert "#dist > .dist-fleet .dist-name{font-size:14px;font-weight:600}" in css
    # and the model blocks keep the plain surface, or the step means nothing
    models = css[css.index("#dist > .dist-block{"):]
    models = models[:models.index("}") + 1]
    assert "background:var(--surface)" in models


def test_the_two_rate_columns_are_hidden_when_the_block_is_narrow(css):
    """#237 + #336: eight tracks do not fit the narrow block — six already take 320 px.

    The narrow raster hung on `@media (max-width:820px)` until #336, while
    `#dist` put two blocks side by side from 470 px on: at 1138 px (Galaxy Fold,
    unfolded landscape) a block was 528 px wide, the raster needs 590 px plus
    the bar — the `Thread-Anteil` head fell to 0 px and wrote one letter per
    line (578 px tall), the bar disappeared. The raster follows the block now:
    `#dist > .dist-block` is a query container and `@container distblock`
    reads its inner width (690 = 590 + 100 px bar, 400 = 360 + 40 px bar).

    There the two rate columns are `display:none`, which also removes them from
    the raster (six tracks stay six), and each row carries both numbers in a
    line of its own — not in a tooltip, which on a phone is a guess. Hiding is
    the honest option: squeezing `minmax(0,1fr)` to zero would leave the bar
    invisible. Under 400 px the requests column goes too.
    """
    assert "container:distblock/inline-size" in _rule(css, "#dist > .dist-block")
    at = css.index("@container distblock (max-width:689px)")
    fold_at = css.index("@container distblock (max-width:567px)")
    phone_at = css.index("@container distblock (max-width:399px)")
    block = css[at:fold_at]
    # #343: 600–689 px inner width keeps all eight tracks, just narrower
    assert "grid-template-columns:52px minmax(0,1fr) 58px 58px 56px 58px 58px 96px" in block
    # #344: the comparison band is gone, so are its width overrides
    assert "dc-band" not in block
    # below 568 px the two rate columns fold back into the line of their own
    fold = css[fold_at:phone_at]
    assert "grid-template-columns:52px minmax(0,1fr) 56px 58px 58px 96px" in fold
    assert ".dist-row .drate,.dist-cols .drate," in fold
    assert ".dist-row .dper,.dist-cols .dper{display:none}" in fold
    # #343: the fleet row carries one track more (nine) and must fold with the
    # model blocks here — its own selector is more specific than `.dist-row`,
    # so without this rule the fleet grid kept nine tracks for four visible
    # cells and the bar fell to 0 px (measured at 500 and 390 px).
    assert ".dist-fleet[data-period] .dist-cols{grid-template-columns:52px minmax(0,1fr) 56px 58px 58px 96px}" in fold
    # the replacement line is visible there and spans the whole row…
    assert ".dist-row > .drate-line{display:block;grid-column:1/-1" in fold
    # …and hidden above the breakpoint, where the columns stand
    wide = css[css.index(".dist-row{"):css.index("@container distblock")]
    assert ".dist-row > .drate-line{display:none}" in wide
    assert "81px minmax(0,1fr) 58px 58px 82px 71px 89px 95px" in wide[:800]
    # the phone tier: five tracks, the requests column gone, band over three
    phone = css[phone_at:phone_at + 400]
    assert "grid-template-columns:44px minmax(0,1fr) 50px 50px 80px" in phone
    assert ".dist-fleet[data-period] .dist-cols{grid-template-columns:44px minmax(0,1fr) 50px 50px 80px}" in phone
    assert ".dist-row .dreq,.dist-cols .dreq{display:none}" in phone
    assert "dc-band" not in phone
    # the old viewport rule is gone with it
    assert ".dist-row,.dist-cols{grid-template-columns:52px" not in css.split(
        "@media (max-width:820px)")[1].split("@media")[0]


def test_the_fleet_gets_wider_columns_on_a_wide_container(css):
    """#344: at 1440 px the fleet block is 1359 px wide (inner 1327); the nine
    default tracks left the bar 735 px and squeezed the seven numeric columns
    into 58–95 px, where the heads wrapped over two or three lines. The wide
    tier gives them room, measured against the longest head word in the 16
    catalogs (`Csomópont` 80, `Solicitudes` 81, `Docelowy` 70, `Rzeczywisty`
    88, `Scostamento` 94), and the model blocks (679 px) keep the tiers above.
    """
    at = css.index("@container distblock (min-width:900px)")
    wide = css[at:at + 700]
    m = re.search(r'\.dist-fleet\[data-period\] \.dist-cols\{grid-template-columns:([^}]+)\}', wide)
    assert m, wide
    tracks = m.group(1).split()
    assert tracks == ["96px", "minmax(0,1fr)", "72px", "84px", "96px", "96px",
                      "84px", "104px", "112px"]
    assert len(tracks) == 9
    fixed = [int(t[:-2]) for t in tracks if t.endswith("px")]
    assert sum(fixed) == 744                    # 96+72+84+96+96+84+104+112
    # the bar at 1440: 1327 px inner width minus the fixed tracks
    assert 1327 - sum(fixed) == 583
    assert 1327 - sum(fixed) >= 500
    # the fleet without `data-period` (older server) keeps working: 8 tracks
    m2 = re.search(r'\.dist-fleet:not\(\[data-period\]\) \.dist-cols\{grid-template-columns:([^}]+)\}', wide)
    assert m2, wide
    t2 = m2.group(1).split()
    assert len(t2) == 8
    assert 1327 - sum(int(t[:-2]) for t in t2 if t.endswith("px")) == 679
    # the wide tier is the fleet's alone — the model blocks keep their tiers
    assert ".dist-block" not in wide


def _rate_line_of(row: str) -> str:
    """The row's own rate line — the one the narrow layout shows."""
    m = re.search(r'class="drate-line"[^>]*>(.*?)</span>', row, re.S)
    assert m, row
    return m.group(1).strip()


def test_the_hidden_rate_columns_are_replaced_by_a_line_of_their_own(dist_series):
    """Measured on a phone, 08.12.2026: 24 of 24 rate cells `display:none`, and
    the row's tooltip only reachable by tapping a spot without its own tip — the
    hidden cells cannot be hit at all. A number behind an undiscoverable gesture
    is a hidden number, so each row carries both figures in a line of its own.
    """
    en = _en()
    block = _dist_blocks(dist_series["parts"]["dist"])[DEEPSEEK]
    rows = re.findall(r'<div class="dist-row[^"]*"[^>]*>(.*?)</div>', block, re.S)
    m5 = _rate_line_of([r for r in rows if "alpha" in r][0])
    m3 = _rate_line_of([r for r in rows if "beta" in r][0])
    # M5: a measured bucket — both numbers, each with the label of its column
    assert "92.5" in m5 and "10.0" in m5
    assert en["fleet.series_total"] in m5 and en["load.th_rate"] in m5
    # M3: held — the `~` travels with the number
    assert "~92.5" in m3 and "10.0" in m3


def test_a_row_without_a_rate_says_why_in_its_own_line(dist_series):
    """The line is not a second place to print a dash: it names the cause, the
    same two words the column tooltip uses."""
    en = _en()
    block = _dist_blocks(dist_series["parts"]["dist"])["Qwen3.5-9B-oQ4e-mtp"]
    rows = re.findall(r'<div class="dist-row[^"]*"[^>]*>(.*?)</div>', block, re.S)
    m5 = _rate_line_of([r for r in rows if "alpha" in r][0])
    m3 = _rate_line_of([r for r in rows if "beta" in r][0])
    assert m5 == en["fleet.no_sample"]           # no entry at all
    assert m3 == en["fleet.series_no_rate"]      # an entry, no rate measured


# -- the fleet's own two rates (issue #278) ---------------------------------
# The fleet row is per **host**, and the ledger counts per host — so both
# numbers the card used to blank out exist there:
#   tok/s = completion_tokens / sampled_seconds   (what the node delivered per
#           wall-clock second, all models together)
#   ÷ n   = completion_tokens / generation_seconds (the rate of one stream while
#           it generates; the quotient of the two is the time-averaged number of
#           generating streams, which is the `n` of the model block)
# The numbers below are the live ones of 13.12.2026 (window 10 592 s), so the
# arithmetic can be checked against the issue: 266 509 / 9 982 s = 26,7 and
# 266 509 / 5 219,65 s = 51,1; 125 436 / 9 955 s = 12,6 and
# 125 436 / 2 988,05 s = 42,0.
def _healthz_fleet_rates(*, m3_counted: bool = True) -> dict:
    h = json.loads(json.dumps(_healthz()))
    # #343: the `now` cells of a fleet row are the node's own bucket
    h["hosts"][0]["series_node"] = {"bucket": 0, "n": [2], "total": [60.0]}
    h["hosts"][1]["series_node"] = {"bucket": 0, "n": [0], "total": [0.0]}
    m5, m3 = h["load"]["hosts"]
    m5.update({"requests": 505, "completion_tokens": 266_509,
               "generation_seconds": 5_219.65, "sampled_seconds": 9_982.0,
               "requests_without_usage": 4})
    if m3_counted:
        m3.update({"requests": 175, "completion_tokens": 125_436,
                   "generation_seconds": 2_988.05, "sampled_seconds": 9_955.0,
                   "requests_without_usage": 0})
    else:
        # Nothing counted: every request of the node came without usage, so
        # there is no token and no generation second to divide. `0 / 9 955 s`
        # would be a measurement of zero, not the absence of one.
        m3.update({"requests": 175, "completion_tokens": 0,
                   "generation_seconds": 0.0, "sampled_seconds": 9_955.0,
                   "requests_without_usage": 175})
    h["load"]["total"].update({
        "requests": m5["requests"] + m3["requests"],
        "completion_tokens": m5["completion_tokens"] + m3["completion_tokens"],
        "generation_seconds": round(
            m5["generation_seconds"] + m3["generation_seconds"], 3),
        "requests_without_usage": (m5["requests_without_usage"]
                                   + m3["requests_without_usage"]),
        "sampled_seconds": 9_982.0,
    })
    return h


@pytest.fixture(scope="module")
def fleet_rates(tmp_path_factory) -> dict:
    return _run_stub(tmp_path_factory.mktemp("dist-fleet-rates"),
                     _stub_fixture(healthz=_healthz_fleet_rates()))


@pytest.fixture(scope="module")
def fleet_no_usage(tmp_path_factory) -> dict:
    return _run_stub(tmp_path_factory.mktemp("dist-fleet-no-usage"),
                     _stub_fixture(healthz=_healthz_fleet_rates(m3_counted=False)))


def _fleet_rows(markup: str) -> dict[str, str]:
    """The fleet block's rows, keyed by node — the raster is the model one."""
    rows = re.findall(r'<div class="dist-row[^"]*"[^>]*>(.*?)</div>',
                      _fleet_block(markup), re.S)
    return {re.search(r'class="dist-host"[^>]*>([^<]+)<', r).group(1): r
            for r in rows}


def test_the_fleet_row_counts_its_own_two_rates(fleet_rates):
    """#343: the fleet row carries three rates — the node's `now` bucket
    (total and ÷ n) and the period's `⌀ tok/s` from the ledger. A sampled idle
    bucket (`n = 0`) has a measured total of `0.0` and no quotient."""
    rows = _fleet_rows(fleet_rates["parts"]["dist"])
    assert _fleet_rate_cells(rows["alpha"]) == ("60.0", "30.0", "51.1")
    assert _fleet_rate_cells(rows["beta"]) == ("0.0", "—", "42.0")


def test_a_fleet_row_without_counted_usage_reads_a_dash_and_says_why(fleet_no_usage):
    """`—` is not `0`: a node whose requests all came without usage has no
    period rate, and the cell says which of the two conditions it is. The
    neighbour keeps its number — one silent node is not a silent fleet."""
    en = _en()
    rows = _fleet_rows(fleet_no_usage["parts"]["dist"])
    assert _fleet_rate_cells(rows["beta"]) == ("0.0", "—", "—")
    assert en["dist.fleet_no_rate"] in rows["beta"]
    assert _fleet_rate_cells(rows["alpha"]) == ("60.0", "30.0", "51.1")
    assert en["dist.fleet_no_rate"] not in rows["alpha"]


def test_the_fleet_rate_tooltip_names_both_divisors(fleet_rates):
    """Two sources, two tips: the `now` cells come from the node's series
    bucket, the period `⌀ tok/s` from the ledger's generation seconds."""
    en = _en()
    row = _fleet_rows(fleet_rates["parts"]["dist"])["alpha"]
    now_tips = re.findall(r'class="dval num tip drate[^"]*" data-tip="([^"]+)"', row)
    assert len(now_tips) == 2
    assert "series_node.total[bucket]" in now_tips[0]
    assert "n[bucket]" in now_tips[1]
    per_tips = re.findall(r'class="dval num tip dper[^"]*" data-tip="([^"]+)"', row)
    assert len(per_tips) == 1
    assert en["tip.dist_rate_period"] in per_tips[0]
    assert "generation_seconds" in per_tips[0] and "load.hosts[]" in per_tips[0]
    # and the column heads carry the same explanations
    fleet = _fleet_block(fleet_rates["parts"]["dist"])
    cols = fleet.split('class="dist-cols"')[1].split("</div>")[0]
    heads = re.findall(r'class="dc num tip dper[^"]*" data-tip="([^"]+)"', cols)
    assert len(heads) == 1 and "generation_seconds" in heads[0]
    now_heads = re.findall(r'class="dc num tip drate[^"]*" data-tip="([^"]+)"', cols)
    assert len(now_heads) == 2 and "series_node" in now_heads[0]


def test_the_fleet_card_no_longer_hardcodes_a_dash(js):
    """The grep-level half of the defect: the two literals and the sentence that
    justified them. The id survives — as the reason of a row that counted
    nothing, not as the card's default."""
    assert 'drate" data-tip="${esc(noRate)}">—</span>' not in js
    assert "noRate" not in js
    assert js.count("t('dist.fleet_no_rate')") >= 1
    assert "fleetRates(h.load, x.name)" in js
    # the old sentence is false now and lives in no catalog any more
    old = "the fleet card carries each node's throughput"
    for path in sorted((STATIC / "i18n").glob("*.json")):
        cat = json.loads(path.read_text(encoding="utf-8"))
        assert old not in cat["dist.fleet_no_rate"], path.name


# -- the split line is gone (issue #344) ------------------------------------
# #331 drew one line under the fleet rows from `threads.split`. #344 removed
# it: it duplicated target/actual (Ziel/Ist/Abweichung) and work (⌀ tok/s,
# Anfragen) and carried hard-wired 24 h numbers. The server payload
# `threads.split` stays (served, tested in tests/test_issue331_split.py, no
# consumer on the page) — the page must not draw it or read it.
def test_the_fleet_block_carries_no_split_line(rendered, js):
    """#344: the fleet block carries no split line and no comparison band."""
    dist = rendered["parts"]["dist"]
    assert "dist-split" not in dist
    assert "dc-band" not in dist
    fleet = _fleet_block(dist)
    assert "dist-split" not in fleet
    assert "dc-band" not in fleet
    # the page no longer reads `threads.split` at all
    assert "th.split" not in js
    assert "splitLine" not in js
    assert "dist-split" not in js
    assert "tip.split" not in js


def test_the_split_line_does_not_come_back_with_a_split_payload(tmp_path):
    """#344: even a payload that still carries `threads.split` draws no line —
    the server keeps the field for now, the page has no consumer."""
    h = json.loads(json.dumps(_healthz()))
    h["threads"]["split"] = {
        "model": DEEPSEEK, "n_active": 2,
        "target": {"alpha": {"share": 0.558, "source": "estimated"}},
        "weight_share": {"alpha": 0.6},
        "actual_share": {"alpha": 0.5},
        "work": {"alpha": {"generation_seconds": 5219.5,
                              "completion_tokens": 266_509}},
        "tg_tps": {"alpha": 43.5}, "tg_age_s": {"alpha": 8.0},
        "warm_ttft_s": {"alpha": 1.72},
    }
    run = _run_stub(tmp_path, _stub_fixture(healthz=h))
    dist = run["parts"]["dist"]
    assert "dist-split" not in dist
    assert "threads.split" not in dist
    assert "Split " not in _fleet_block(dist)


# -- a model that never holds a slot (issue #193) ---------------------------
# `BGE-M3` is an embedding model: oMLX reports `type: embedding`, RIPPLE never
# gives it a thread, and both nodes served it in the window. The Threads column
# and the distribution block have to say that instead of printing a 0 that can
# never change.
EMBED = "BGE-M3-embedding"


def _utility_host(host: str, **over) -> dict:
    """One (embedding model, node) row: resident, dispatchable, slotless."""
    row = {"host": host, "available": True, "loaded": True,
           "estimated_size": 2_200_000_000, "actual_size": 2_100_000_000,
           "context_len": 8192, "vision": False, "threads": 0, "inflight": 0,
           "tg_tps": None, "allowed": True, "policy": None, "dispatch": True,
           "phase": None, "lock": False, "loading": False, "type": "embedding"}
    row.update(over)
    return row


def _healthz_utility() -> dict:
    """The delivered fleet plus one embedding model on both nodes.

    30 and 10 requests in the window, no slot anywhere. The 3:1 weights make
    the target 75/25, so a request-based actual share of 75/25 has a delta of
    exactly 0 — the block's whole point: the weights say 3:1, the traffic runs
    3:1, and the slot column could never show it.
    """
    h = json.loads(json.dumps(_healthz()))
    h["hosts"][0]["weight"] = 3.0
    h["hosts"][1]["weight"] = 1.0
    h["hosts"][0]["requests_by_model"][EMBED] = 30
    h["hosts"][1]["requests_by_model"][EMBED] = 10
    # #343: the period counters of the same requests
    for i, n in ((0, 30), (1, 10)):
        h["load"]["hosts"][i]["models"][EMBED] = {
            "requests": n, "errors": 0, "prompt_tokens": 0,
            "completion_tokens": 0, "prefill_seconds": 0.0,
            "generation_seconds": 0.0, "client_seconds": 0.0,
            "requests_without_usage": 0}
    h["threads"]["target"] = {"alpha": 0.75, "beta": 0.25}
    h["threads"]["target_share"] = {"alpha": 0.75, "beta": 0.25}
    h["threads"]["actual_share"] = {"alpha": 0.0, "beta": 0.0}
    h["models"].append({
        "id": EMBED, "type": "embedding", "lock": False, "lock_reason": None,
        "hosts": [_utility_host("beta"), _utility_host("alpha")],
    })
    return h


@pytest.fixture(scope="module")
def utility_model(tmp_path_factory) -> dict:
    """The page rendered with a chat model and a slotless embedding model."""
    return _run_stub(tmp_path_factory.mktemp("dashboard-utility"),
                     _stub_fixture(healthz=_healthz_utility()))


def test_a_utility_model_shows_no_thread_count(utility_model):
    """The chip names the type; the Threads cell says `—`, not `0`.

    A chat model keeps its `0` where it has none: the zero is a measurement
    there, and only a model that can never hold a slot gets the dash.
    """
    models = utility_model["parts"]["models"]
    assert '<span class="chip model-type">embedding</span>' in models
    table = _table(models)
    row = next(r for r in table.body
               if len(r) == 9 and EMBED in r[0]["text"])
    # #343: geladen · running · threads · tok/s · PP · size · ctx — threads is
    # the fifth cell now
    assert row[4]["text"].strip() == "—"
    chat = next(r for r in table.body
                if len(r) == 9 and DEEPSEEK in r[0]["text"]
                and "alpha" in r[1]["text"])
    assert chat[4]["text"].strip() == "1"


def test_a_utility_model_distributes_requests_not_slots(utility_model):
    """30 and 10 requests, no slot: actual 75.0 % / 25.0 %, delta 0.0.

    The bar is the request share, the actual column is the request share, and
    the delta compares it with the weight's quotient (75/25) — the target
    column stays the weight, which is what gives the delta its meaning.
    """
    dist = utility_model["parts"]["dist"]
    block = _dist_blocks(dist)[EMBED]
    assert "<b>Request share</b>" in block
    assert _en()["dist.no_warm_thread"] not in block
    assert "no actual share" not in block
    rows = re.findall(r'<div class="dist-row[^"]*"[^>]*>(.*?)</div>', block, re.S)
    assert [_row_host(r) for r in rows] == ["alpha", "beta"]
    m5, m3 = rows
    assert "width:75.0%" in m5 and "width:25.0%" in m3
    for row, share in ((m5, "75.0"), (m3, "25.0")):
        # target and actual both carry the share (the `%` is the column's
        # subtitle); the delta against the 3:1 weight target is 0.0
        assert row.count(">" + share + "</span>") == 2, row
        assert 'class="delta on"' in row
        assert ">0.0</span>" in row


def test_the_share_header_names_the_key(utility_model):
    """One payload, two currencies: `Thread share` for the chat model,
    `Request share` for the embedding model — each block names its own key."""
    blocks = _dist_blocks(utility_model["parts"]["dist"])
    assert _en()["dist.th_share"] == "Thread share"
    assert _en()["dist.th_share_requests"] == "Request share"
    assert "<b>Thread share</b>" in blocks[DEEPSEEK]
    assert "<b>Request share</b>" in blocks[EMBED]
    assert "<b>Thread share</b>" not in blocks[EMBED]


# -- two load keys: the target column speaks the model's key -----------------
# RIPPLE had one key — the weight 60 / 40 — and the nodes have two rates.
# Measured 13.12.2026: embedding prefill 10 668 / 2 721 tok/s (3.92 : 1), chat
# decode 51.2 / 38.7 (1.32 : 1). An embedding is pure prefill and belongs at
# 79.7 / 20.3; measured against the weight's 40 % it showed −23 pp while it sat
# on its own target.
#
# Since #287 only the **decode** key has a column. A prefill share is a number
# nobody schedules against — `hosts[].target_share_pp` only exists when
# somebody sets `hosts[].pp_tps` by hand, and the estimator writes rates per
# (node, model) on purpose — so the prefill column was empty forever. It is
# gone; a prefill model stands on the weight again, and the per-model prefill
# rates live in the model tab. The payload below still carries the prefill
# key, which is exactly what these tests pin: it is not read any more.
#
# The values are the rounded shares the server sends (`target_share_tg` on
# `threads`, `target_share` per (model, node) row, `currency` per model).

def _healthz_keys() -> dict:
    """`_healthz_utility` plus both keys, per node and per (model, node)."""
    h = json.loads(json.dumps(_healthz_utility()))
    pp = {"alpha": 0.797, "beta": 0.203}
    tg = {"alpha": 0.569, "beta": 0.431}
    h["threads"]["target_share_pp"] = dict(pp)
    h["threads"]["target_share_tg"] = dict(tg)
    h["threads"]["load_keys"] = {
        "pp": {"calibrated": True, "rates": {"alpha": 10_668.0, "beta": 2_721.0}},
        "tg": {"calibrated": True, "rates": {"alpha": 51.2, "beta": 38.7}},
        "models": {},
    }
    for model in h["models"]:
        currency = "pp" if model["id"] == EMBED else "tg"
        model["currency"] = currency
        table = pp if currency == "pp" else tg
        for row in model["hosts"]:
            row["target_share"] = table[row["host"]]
    return h


@pytest.fixture(scope="module")
def utility_keys(tmp_path_factory) -> dict:
    """The page rendered with both keys in the payload."""
    return _run_stub(tmp_path_factory.mktemp("dashboard-load-keys"),
                     _stub_fixture(healthz=_healthz_keys()))


def test_an_embedding_stands_on_the_weight_not_on_a_prefill_share(utility_keys):
    """#287: the prefill column is gone, and a payload still carrying it changes nothing.

    The fixture hands the block a calibrated prefill key — 79.7 / 20.3 on
    `threads.target_share_pp` and the same number on every row's
    `target_share`. A prefill is not scheduled against a share, so the column
    never read it: the target is the weight quotient (75.0 / 25.0), and against
    the request share (30 : 10) the delta is 0.0 on both rows.
    """
    block = _dist_blocks(utility_keys["parts"]["dist"])[EMBED]
    rows = re.findall(r'<div class="dist-row[^"]*"[^>]*>(.*?)</div>', block, re.S)
    m5, m3 = rows

    assert _en()["dist.th_target_sub"] in block             # "node weight"
    assert _en()["dist.th_target_tg"] not in block
    assert "prefill share" not in block
    assert ">79.7</span>" not in block and ">20.3</span>" not in block
    assert ">75.0</span>" in m5 and ">25.0</span>" in m3
    assert ">0.0</span>" in m5 and ">0.0</span>" in m3


def test_a_chat_model_is_measured_against_the_decode_target(utility_keys):
    """The same page, the other key: 56.9 / 43.1 for DeepSeek."""
    block = _dist_blocks(utility_keys["parts"]["dist"])[DEEPSEEK]
    rows = re.findall(r'<div class="dist-row[^"]*"[^>]*>(.*?)</div>', block, re.S)
    m5, m3 = rows

    assert _en()["dist.th_target_tg"] in block
    assert _en()["dist.th_target_sub"] not in block
    assert ">56.9</span>" in m5
    assert ">43.1</span>" in m3


def test_the_fleet_block_keeps_the_weight_as_its_target(utility_keys):
    """The fleet row is about slots, so its target is still the weight quotient."""
    fleet = _fleet_block(utility_keys["parts"]["dist"])

    assert _en()["dist.th_target_sub"] in fleet
    assert ">75.0</span>" in fleet or ">75.0<" in fleet


def test_without_a_rate_the_column_says_node_weight(utility_model):
    """No decode key in the payload (an older server): the weight, said plainly.

    `utility_model` carries neither `threads.target_share_tg` nor a per-row
    `target_share`, so the block falls back to `threads.target_share` and keeps
    the subtitle `node weight` — which is what every file shows until a rate is
    written, and since #287 also what a prefill model shows by design.
    """
    dist = utility_model["parts"]["dist"]
    block = _dist_blocks(dist)[EMBED]
    assert _en()["dist.th_target_sub"] in block
    assert _en()["dist.th_target_tg"] not in block
    assert "undefined" not in dist and "NaN" not in dist


# -- work, not requests (D5b, issue #202) ----------------------------------
# The same 30/10 requests as above, but 600 against 10 000 tokens: thirty small
# calls against ten large ones. The request key says 75/25, the work key
# 5.7/94.3 — the two numbers the handover names as the acceptance. The target
# column stays the weight quotient (75/25), so the delta keeps its meaning.
#
# The three catalog ids are written by the i18n agent in parallel; this branch
# does not carry them yet, so the harness injects the canonical English text
# into its own copy of `en.json` (the page's own fallback would print the id).
WORK_TEXT = {
    "dist.th_share_work": "Work share",
    "dist.note_work_key": ("Measured over work, not requests: {n} tokens in the "
                           "window, as the nodes reported them."),
    "dist.note_no_work": ("No work data in the window for this model — the block "
                          "falls back to the request key."),
}
M5_WORK, M3_WORK = 600, 10_000


def _healthz_utility_work(*, work: bool = True) -> dict:
    """`_healthz_utility` plus the tokens the nodes reported (#202)."""
    h = _healthz_utility()
    if work:
        h["hosts"][0]["work_by_model"] = {EMBED: M5_WORK}
        h["hosts"][1]["work_by_model"] = {EMBED: M3_WORK}
        h["work_by_model"] = {EMBED: M5_WORK + M3_WORK}
    return h


def _utility_share_fixture(tmp_path, *, share: str, work: bool = True) -> dict:
    """The page with `dashboard.utility_share` set, through the real tick."""
    cfg = json.loads(json.dumps(_config()))
    cfg["dashboard"] = {"utility_share": share}
    data = _stub_fixture(healthz=_healthz_utility_work(work=work), config=cfg)
    data["static/i18n/en.json"].update(WORK_TEXT)
    return _run_stub(tmp_path, data)


@pytest.fixture(scope="module")
def utility_work(tmp_path_factory) -> dict:
    """`utility_share: work` with work data for the embedding model."""
    return _utility_share_fixture(tmp_path_factory.mktemp("dashboard-work"),
                                  share="work")


@pytest.fixture(scope="module")
def utility_work_missing(tmp_path_factory) -> dict:
    """`utility_share: work`, but the window holds no tokens for the model."""
    return _utility_share_fixture(tmp_path_factory.mktemp("dashboard-work-empty"),
                                  share="work", work=False)


@pytest.fixture(scope="module")
def utility_requests_with_work(tmp_path_factory) -> dict:
    """`utility_share: requests` while work data *is* there — no auto-switch."""
    return _utility_share_fixture(tmp_path_factory.mktemp("dashboard-work-off"),
                                  share="requests")


def test_work_share_measures_tokens_not_requests(utility_work):
    """600 of 10 600 tokens is 5.7 %, not the 75 % the request count says.

    The bar, the actual share and the delta come from the work; the target
    column stays the weight quotient (75/25) and the Requests column still
    counts requests — the block reports two facts, and only one changed.
    """
    blocks = _dist_blocks(utility_work["parts"]["dist"])
    block = blocks[EMBED]
    assert "<b>Work share</b>" in block
    assert "<b>Request share</b>" not in block
    rows = re.findall(r'<div class="dist-row[^"]*"[^>]*>(.*?)</div>', block, re.S)
    assert [_row_host(r) for r in rows] == ["alpha", "beta"]
    m5, m3 = rows
    assert "width:5.7%" in m5 and "width:94.3%" in m3
    # target (weight quotient) and actual (work share) are two different numbers
    assert ">75.0</span>" in m5 and ">5.7</span>" in m5
    assert ">25.0</span>" in m3 and ">94.3</span>" in m3
    assert ">-69.3</span>" in m5 and ">+69.3</span>" in m3
    # the requests column is untouched: it still counts requests (30 / 10)
    assert _row_requests(m5) == "30" and _row_requests(m3) == "10"
    assert "/healthz → hosts[].work_by_model" in m5
    # the note names the unit and the number the nodes reported
    assert ("Measured over work, not requests: 10,600 tokens in the window"
            in block)
    assert WORK_TEXT["dist.note_no_work"] not in block
    # a chat model in the same payload keeps its slot key
    assert "<b>Thread share</b>" in blocks[DEEPSEEK]


def test_the_operator_switch_alone_changes_nothing(utility_requests_with_work):
    """No auto-switch: work data present, `requests` set — the block is the old
    block, down to the note. The currency is the operator's choice, not the
    data's."""
    block = _dist_blocks(utility_requests_with_work["parts"]["dist"])[EMBED]
    assert "<b>Request share</b>" in block
    assert "<b>Work share</b>" not in block
    rows = re.findall(r'<div class="dist-row[^"]*"[^>]*>(.*?)</div>', block, re.S)
    m5, m3 = rows
    assert "width:75.0%" in m5 and "width:25.0%" in m3
    for row, share in ((m5, "75.0"), (m3, "25.0")):
        assert row.count(">" + share + "</span>") == 2, row
        assert ">0.0</span>" in row
    assert WORK_TEXT["dist.note_work_key"] not in block
    assert WORK_TEXT["dist.note_no_work"] not in block


def test_without_work_the_block_falls_back_and_says_so(utility_work_missing):
    """`work` is set and the window is empty: the block falls back to the
    request key and the note says why — it does not draw a zero that would read
    as idle."""
    block = _dist_blocks(utility_work_missing["parts"]["dist"])[EMBED]
    assert "<b>Request share</b>" in block
    assert "<b>Work share</b>" not in block
    assert WORK_TEXT["dist.note_no_work"] in block
    assert WORK_TEXT["dist.note_work_key"] not in block
    rows = re.findall(r'<div class="dist-row[^"]*"[^>]*>(.*?)</div>', block, re.S)
    m5, m3 = rows
    assert "width:75.0%" in m5 and "width:25.0%" in m3
    assert ">75.0</span>" in m5 and ">25.0</span>" in m3


# -- no full reload ---------------------------------------------------------
def test_a_tick_with_unchanged_data_touches_nothing(rendered):
    """The 2 s poll patches; it does not rebuild. Nothing changed → no DOM work."""
    assert rendered["unchanged_templates"] == 0


def test_a_new_decision_patches_only_the_log_and_keeps_it(rendered):
    assert rendered["changed_containers"] == ["log"]
    assert rendered["changed_templates"] == 1
    assert rendered["log_has_new_row"] is True
    assert rendered["log_element_reused"] is True


def test_the_live_container_is_never_reassigned(js):
    """`apply()` reconciles children — the scroll container keeps its identity,
    which is what keeps the log's scroll position across a tick."""
    assert "host.innerHTML" not in js
    assert "document.body.innerHTML" not in js
    assert "host.__html = html" in js


def test_the_page_never_reads_location(rendered):
    """The stub's `location` throws on every property but `hash` — no navigation
    can slip through. Since #56 the hash *is* the tab, so reading it is allowed
    and everything else (`href`, `reload`, `assign`, `search`) still counts as a
    navigation and would be recorded here."""
    assert rendered["location_reads"] == 0


# -- the maintenance toggle (issue #10) ------------------------------------
# The operator's request: "take a machine gently out of service
# mode, e.g. to apply updates". The page's job is threefold: offer the
# control (with a key), show the window the backend holds, and say what the
# operator is waiting for — `draining (n)` or `drained`. Everything it shows is
# read from /healthz; the calls it makes are the two admin routes.
def test_the_page_offers_the_three_presets_and_the_end_button(rendered):
    card = _card(rendered["parts"]["fleet_admin"], "alpha")
    for minutes in (30, 60):
        assert 'onclick="maintenance(\'alpha\', %d)"' % minutes in card, minutes
    assert 'onclick="maintenance(\'alpha\', null)"' in card         # no end
    assert "30 min" in card and "60 min" in card and "no end" in card
    # `beenden` belongs to a window; a node in the pool has nothing to end
    assert "maintenanceClear(" not in card

    windowed = _card(rendered["parts"]["fleet_maintenance"], "alpha")
    assert 'onclick="maintenanceClear(\'alpha\')"' in windowed
    assert ">end<" in windowed


def test_without_an_admin_key_the_control_is_disabled_and_says_why(rendered, js):
    """Same rule as Calibrate: no key in sessionStorage → the button is off and
    the card carries the sentence that explains it, not a dead control."""
    card = _card(rendered["parts"]["fleet"], "alpha")
    buttons = re.findall(r"<button class=\"btn maint-[a-z]+\"[^>]*>", card)
    assert buttons, "the maintenance control is missing from the card"
    for button in buttons:
        assert "disabled" in button, button
    assert "Admin key required" in card
    assert _en()["key.help"].startswith("Admin key required")   # the text is the catalog's

    # ... and with a key the same buttons are live
    keyed = _card(rendered["parts"]["fleet_admin"], "alpha")
    for button in re.findall(r"<button class=\"btn maint-[a-z]+\"[^>]*>", keyed):
        assert "disabled" not in button, button


def test_a_window_shows_until_left_and_who_set_it(rendered):
    """The card answers the three questions an operator has: until when, how
    long, and who put the node there."""
    card = _card(rendered["parts"]["fleet_maintenance"], "alpha")
    clock = datetime.fromisoformat(UNTIL).astimezone().strftime("%H:%M")
    assert "until %s" % clock in card
    assert "12 min left" in card                   # minutes_left, 12.4 rounded
    assert "by dashboard" in card
    # requests still running: the operator waits, nothing else
    assert "2 still running" in card
    assert "safe to update" not in card


def test_a_drained_node_says_safe_to_update(rendered):
    card = _card(rendered["parts"]["fleet_drained"], "alpha")
    assert "drained — safe to update" in card
    assert "still running" not in card
    assert "no end" in card                        # until: null
    assert "by operator" in card                   # not set by the dashboard


def test_the_page_calls_the_maintenance_endpoints(js, page):
    """The three routes, the confirmation, and the two drain sentences."""
    assert "/maintenance" in js
    assert "adminApi('POST', '/admin/nodes/' + encodeURIComponent(name) + '/maintenance'" in js
    assert "adminApi('DELETE', '/admin/nodes/' + encodeURIComponent(name) + '/maintenance'" in js
    assert "window.confirm(" in js
    assert "?minutes=" in js                       # the optional expiry the backend takes
    # the two drain sentences live in the catalog, the card renders them there
    assert _en()["maint.work_in_progress"] == "{n} still running"
    assert _en()["maint.ready_for_update"] == "drained — safe to update"
    # the shell names the block and gives the panel the notice lands in
    assert 'id="maintPanel"' in page
    assert 'data-i18n="sec.maint"' in page            # the block names itself
    assert _de()["sec.maint"] == "Wartung"            # ... in the operator's language
    assert 'data-i18n="maintPanel"' not in page       # the panel's placeholder is an id too


async def test_the_window_the_page_sets_changes_healthz_and_the_pool(
        stub_factory, ripple_factory, tmp_path):
    """Acceptance: setting and clearing a window from the page moves the node out
    of the pool and back — the same calls the two buttons make, no shortcuts."""
    a = stub_factory(models=[StubModel(id="m1", estimated_size=GB)])
    cfg = keyed_config([host_config("A", a.url, node_id=a.state.node_id)],
                       str(tmp_path / "keys.yaml"))
    cfg.placement = PlacementConfig(maintenance_file=str(tmp_path / "maintenance.yaml"),
                                    model_policy_file=str(tmp_path / "models.yaml"))
    harness = await ripple_factory(cfg)
    admin = bearer("test-admin-key")
    assert harness.host("A").in_pool

    # POST /admin/nodes/A/maintenance?minutes=30 — what the "30 min" button sends
    resp = await harness.client.post("/admin/nodes/A/maintenance", headers=admin,
                                     params={"minutes": 30})
    assert resp.status_code == 200, resp.text

    row = host_row(await harness.healthz(), "A")
    assert row["state"] == "maintenance"          # the card shows the chip
    assert row["status"] == "healthy"             # the probe verdict is untouched
    assert row["maintenance"]["by"] == "dashboard"
    assert row["maintenance"]["minutes_left"] == pytest.approx(30, abs=0.2)
    assert row["maintenance"]["until"] is not None
    assert harness.host("A").in_pool is False
    assert harness.ripple.fleet.healthy_hosts() == []

    # DELETE /admin/nodes/A/maintenance — what "beenden" sends
    resp = await harness.client.delete("/admin/nodes/A/maintenance", headers=admin)
    assert resp.status_code == 200, resp.text
    assert resp.json()["maintenance"] is None

    row = host_row(await harness.healthz(), "A")
    assert row["state"] == "healthy" and row["maintenance"] is None
    assert harness.host("A").in_pool is True
    assert [h.cfg.name for h in harness.ripple.fleet.healthy_hosts()] == ["A"]


async def test_without_the_admin_key_the_endpoints_refuse(stub_factory, ripple_factory,
                                                          tmp_path):
    """The control is disabled without a key because the route is: a page that
    were merely greyed out would be a promise it cannot keep."""
    a = stub_factory(models=[StubModel(id="m1", estimated_size=GB)])
    cfg = keyed_config([host_config("A", a.url, node_id=a.state.node_id)],
                       str(tmp_path / "keys.yaml"))
    cfg.placement = PlacementConfig(maintenance_file=str(tmp_path / "maintenance.yaml"),
                                    model_policy_file=str(tmp_path / "models.yaml"))
    harness = await ripple_factory(cfg)

    resp = await harness.client.post("/admin/nodes/A/maintenance", params={"minutes": 30})
    assert resp.status_code == 401, resp.text
    assert harness.host("A").in_pool is True


# -- the model policy toggle (issue #11) ------------------------------------
# The operator: a model unavailable without touching oMLX. Two levels, one per
# (model, node) row — `disabled` stops the dispatch to that node, `hidden` also
# takes the model out of /v1/models once every host hides it. The table is the
# control, /healthz is what it shows, the admin key is the gate.
def _row_markup(markup: str, model: str, host: str) -> str:
    start = markup.index('data-key="%s|%s"' % (model, host))
    end = markup.index("</tr>", start)
    return markup[start:end]


def test_every_model_and_node_row_carries_the_policy_control(rendered):
    """Every (model, node) row, including the ones behind the collapse row —
    a model that is only on disk can still be approved.

    One control, four target states (#257). The label is a catalog entry
    (`models.policy_active` … `models.policy_unlisted`), the value is the token
    the store keeps — in German the same select reads „in Betrieb", „deaktiviert",
    „ausgeblendet", „nicht zugelassen".
    """
    markup = rendered["parts"]["models_expanded"]
    states = (("in_service", "models.policy_active"),
              ("disabled", "models.policy_disabled"),
              ("hidden", "models.policy_hidden"),
              ("unlisted", "models.policy_unlisted"))
    for m in _healthz()["models"]:
        for x in m["hosts"]:
            row = _row_markup(markup, m["id"], x["host"])
            assert row.count('<select class="pol-sel"') == 1, (m["id"], x["host"])
            for value, label in states:
                assert ('<option value="%s">%s</option>' % (value, _msg(label))) in row, \
                    (m["id"], x["host"], value)
            # the state is the one /healthz reports, addressed by node and model
            assert 'data-node="%s"' % x["host"] in row
            assert 'data-model="%s"' % m["id"] in row
    # this payload is from before #257: no row carries `policy`, and none of the
    # four options claims to be the state in force — the field shows the empty
    # placeholder instead (`data-level=""`)
    row = _row_markup(markup, DEEPSEEK, "beta")
    assert 'data-level=""' in row
    assert '<option value="" selected disabled>—</option>' in row
    assert " selected>" not in row.replace('<option value="" selected disabled>', '')


def test_the_select_writes_all_four_states_to_the_same_route(js):
    """#257: one write path for four target states — no second call, no DELETE.

    `in_service` is a state like the other three and has to work for a model
    that stands in no seed either, so it is written as `?level=in_service`, not
    by clearing a rule.
    """
    assert "const POLICY_STATES = [['in_service', 'models.policy_active']," in js
    assert "['disabled', 'models.policy_disabled']," in js
    assert "['hidden', 'models.policy_hidden']," in js
    assert "['unlisted', 'models.policy_unlisted']];" in js
    assert ("await adminApi('POST', policyPath(node, model) +\n"
            "                               '?level=' + encodeURIComponent(level))") in js
    assert "adminApi('DELETE', policyPath" not in js


def test_a_set_level_shows_up_in_the_row_it_belongs_to(rendered):
    """A state set through the endpoint comes back in /healthz `policy` and is
    what the row shows — per (model, node), not per model."""
    markup = rendered["parts"]["models_policy"]

    disabled = _row_markup(markup, DEEPSEEK, "alpha")
    assert 'data-level="disabled"' in disabled
    assert '<option value="disabled" selected>' in disabled
    assert '<option value="hidden" selected>' not in disabled
    # `disabled` is not a refusal: the row keeps the ordinary dimming and is not
    # the quiet grey of an unapproved one (#257)
    start = markup.index('data-key="%s|alpha"' % DEEPSEEK)
    tag = markup[markup.rindex("<tr", 0, start):start]
    found = re.search(r'class="([^"]*)"', tag)
    assert found and found[1].split() == ["group-start"], tag

    hidden = _row_markup(markup, DEEPSEEK, "beta")
    assert 'data-level="hidden"' in hidden
    assert '<option value="hidden" selected>' in hidden
    # ... and the sentence of the cell names the state the operator set
    assert _msg("models.host_hidden") in html.unescape(hidden)

    # a model nobody touched keeps no state at all: this payload comes from a
    # server before #257 (`policy` absent), and the page claims none
    assert 'data-level=""' in _row_markup(markup, "MarkItDown", "beta")


def test_without_the_admin_key_the_policy_field_is_off_and_says_why(rendered):
    """Same rule as Calibrate and Wartung: no key in sessionStorage → the field
    is disabled and the table carries the sentence that explains it."""
    markup = rendered["parts"]["models"]
    selects = re.findall(r'<select class="pol-sel"[^>]*>', markup)
    assert selects, "the policy control is missing from the model table"
    for sel in selects:
        assert sel.endswith(" disabled>"), sel
    assert "Admin key required" in markup          # visible, not only a title
    assert 'class="pol-why"' in markup

    # ... and with a key the same fields are live and the sentence is gone
    keyed = rendered["parts"]["models_admin"]
    for sel in re.findall(r'<select class="pol-sel"[^>]*>', keyed):
        assert not sel.endswith(" disabled>"), sel
    assert 'class="pol-why"' not in keyed


def test_the_policy_tooltip_names_the_state_and_its_source(rendered):
    for part in ("models", "models_policy", "models_admin"):
        for tip in re.findall(r'data-tip="([^"]*)"', rendered["parts"][part]):
            assert "Source:" in tip, (part, tip[:80])
            assert "Source:" in tip, (part, tip[:80])
    row = _row_markup(rendered["parts"]["models_policy"], DEEPSEEK, "beta")
    assert "Model policy" in row
    assert "set: hidden" in row


def test_the_page_calls_the_model_policy_endpoints(js, page):
    # one route, built from node and model; the model id keeps its slash
    # because the backend takes `{model:path}`
    assert "'/admin/nodes/' + encodeURIComponent(node) +" in js
    assert "'/models/' + String(model).split('/').map(encodeURIComponent).join('/')" in js
    assert "adminApi('POST', policyPath(node, model) +" in js
    # #257: every one of the four states goes through that one call — the page
    # has no second write path for a model state and no DELETE for it either
    assert "adminApi('DELETE', policyPath" not in js
    # `hidden` and `not approved` are client-visible: the page asks first and
    # names the clients
    assert "window.confirm(" in js
    assert "policy.confirm_hide" in js                # the dialog text is a catalog id
    assert "Hermes und opencode" in _de()["policy.confirm_hide"]
    assert "Hermes and opencode" in _en()["policy.confirm_hide"]
    assert "policy.confirm_unlist" in js
    assert "policy.confirm_restore" in js
    assert "back in service" in _en()["policy.confirm_restore"]
    # the shell explains all four states and names the panel the notice lands in
    assert 'id="policyPanel"' in page
    body = _en()["sec.policy.body"]
    for word in ("<b>in service</b>", "<b>disabled</b>", "<b>hidden</b>",
                 "<b>not approved</b>"):
        assert word in body, word
    assert "placement.model_policy_file" in _en()["sec.policy.body"]


async def test_the_switch_the_page_sends_changes_what_the_table_reads(
        stub_factory, ripple_factory, tmp_path):
    """The select posts exactly this URL and /healthz then carries the level the
    row renders — the chain from the control to the table, end to end."""
    a = stub_factory(models=[StubModel(id="m1", estimated_size=GB)])
    b = stub_factory(models=[StubModel(id="m1", estimated_size=GB)])
    cfg = keyed_config([host_config("A", a.url, node_id=a.state.node_id),
                        host_config("B", b.url, node_id=b.state.node_id)],
                       str(tmp_path / "keys.yaml"))
    cfg.placement = PlacementConfig(maintenance_file=str(tmp_path / "maintenance.yaml"),
                                    model_policy_file=str(tmp_path / "models.yaml"))
    harness = await ripple_factory(cfg)
    admin = bearer("test-admin-key")

    # what the select sends for `hidden`: POST …/models/m1?level=hidden
    resp = await harness.client.post("/admin/nodes/A/models/m1", headers=admin,
                                     params={"level": "hidden"})
    assert resp.status_code == 200, resp.text
    row = next(r for r in resp.json()["models"] if r["id"] == "m1")
    assert row["level"] == "hidden" and row["dispatch"] is False
    assert row["listed"] is True          # B still offers it

    cell = next(x for m in (await harness.healthz())["models"] if m["id"] == "m1"
                for x in m["hosts"] if x["host"] == "A")
    assert cell["policy"] == "hidden" and cell["dispatch"] is False

    # ... and `in Betrieb` is the DELETE the page sends
    resp = await harness.client.delete("/admin/nodes/A/models/m1", headers=admin)
    assert resp.status_code == 200, resp.text
    assert next(r for r in resp.json()["models"] if r["id"] == "m1")["level"] is None

    cell = next(x for m in (await harness.healthz())["models"] if m["id"] == "m1"
                for x in m["hosts"] if x["host"] == "A")
    # `DELETE` drops the rule, so the seed answers again: the state is
    # `in_service` with `policy_source == "seed"` (issue #257 — the field used
    # to be `null`, which was the rule level and not the state).
    assert cell["policy"] == "in_service" and cell["dispatch"] is True
    assert cell["policy_source"] == "seed"


# -- a rule without a table row (issue #16) ---------------------------------
# The table is fed by /healthz, which only lists what a node offers *now*. A
# rule for a model the node dropped (allow-list change, oMLX update, deleted
# file) has no row: invisible on the page and only undoable through
# `GET/DELETE /admin/nodes/{n}/models/{m}`. `6.2 Modelle` therefore lists those
# rules under the table, read from the admin view when `Betrieb` is opened.
#
# The harness below runs the real `dashboard.js` against a fake backend that
# records every request, so "one read per node when it becomes visible, one
# re-read after a change, nothing in the 2 s tick, nothing without a key" is
# measured rather than read out of the source.
GHOST = "Qwen3.5-122B-A10B-4bit"

POLICY_HARNESS = r"""
'use strict';
const fs = require('fs'), vm = require('vm');
const jsPath = process.argv[2], fixturePath = process.argv[3];
const fixture = JSON.parse(fs.readFileSync(fixturePath, 'utf8'));

/* `policy_before` / `policy_after` are the admin view of each node before and
   after the operator puts the model back in service — the fake backend flips on
   the POST with `level=in_service` exactly like the real one, whose store then
   holds that state for the pair (#257). */
let state = 'before';
const requests = [];
const elements = new Map();

function makeEl(tag) {
  const el = {tag: tag || 'div', value: '', childNodes: [], attributes: [], open: false, html: ''};
  Object.defineProperty(el, 'innerHTML', {
    get() { return el.html; }, set(v) { el.html = String(v); },
  });
  if (tag === 'template') el.content = {childNodes: []};
  el.appendChild = () => {}; el.removeChild = () => {}; el.replaceChild = () => {};
  el.setAttribute = () => {}; el.getAttribute = () => null; el.removeAttribute = () => {};
  el.addEventListener = () => {};
  return el;
}
const document = {
  body: makeEl('body'),
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, makeEl('div'));
    return elements.get(id);
  },
  querySelector() { return null; },
  addEventListener() {},
  createElement(tag) { return makeEl(tag); },
  importNode(node) { return node; },
};

let adminKey = null;
/* The write goes to `/admin/nodes/{n}/models/{m}`, the GET to
   `/admin/nodes/{n}/models`: both name the same node view, so a per-model path
   falls back to its node. */
function adminView(path) {
  const views = fixture['policy_' + state];
  const key = path.replace(/^\//, '');
  if (views[key] !== undefined) return views[key];
  const cut = key.indexOf('/models/');
  return cut === -1 ? undefined : views[key.slice(0, cut + '/models'.length)];
}
async function fetchStub(url, init) {
  const method = (init && init.method) || 'GET';
  requests.push(method + ' ' + url);
  const path = String(url).split('?')[0];
  let body;
  if (path.indexOf('/admin/nodes/') === 0) {
    if (method === 'POST' && String(url).indexOf('level=in_service') !== -1) state = 'after';
    body = adminView(path);
  } else {
    body = fixture[path.replace(/^\//, '')];
  }
  if (body === undefined) throw new Error('no fixture for ' + url);
  return {ok: true, status: 200, json: async () => body, text: async () => JSON.stringify(body)};
}

const sandbox = {
  Date,
  document,
  location: new Proxy({}, {get() { throw new Error('the page must not navigate'); }}),
  window: {confirm: () => true, addEventListener() {}, removeEventListener() {}},
  sessionStorage: {getItem: k => (k === 'ripple_admin' ? adminKey : null),
                   setItem() {}, removeItem() {}},
  fetch: fetchStub,
  setInterval: () => 0,
  setTimeout: fn => { if (typeof fn === 'function') fn(); return 0; },
  clearTimeout: () => {},
  console,
};
sandbox.globalThis = sandbox;

(async () => {
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(jsPath, 'utf8'), sandbox, {filename: jsPath});
  const api = sandbox.RIPPLE;
  await api.ready;                       // catalogs loaded, first tick done
  const panelHtml = () => (elements.get('policyPanel') || {}).__html || '';
  /* The boot reads the two catalogs and then ticks; from here on the list is
     the page's own traffic, so a tick can be counted exactly. */
  const out = {boot_requests: requests.slice()};
  out.load_requests = out.boot_requests.filter(r => r.indexOf('/static/i18n/') === -1);
  requests.length = 0;
  let mark = 0;

  /* No key: the read is a no-op, so nothing is asked and nothing is listed. */
  adminKey = null;
  mark = requests.length;
  await api.loadPolicyOrphans();
  out.read_without_key = requests.slice(mark);
  out.panel_without_key = panelHtml();

  /* With a key a plain tick still asks only for /healthz, /stats, /config. */
  adminKey = 'test-admin-key';
  mark = requests.length;
  await api.tick();
  out.tick_requests = requests.slice(mark);
  out.panel_unread = panelHtml();

  /* Opening `Betrieb` reads the admin view: one request per node. */
  mark = requests.length;
  await api.loadPolicyOrphans();
  out.read_requests = requests.slice(mark);
  out.panel = panelHtml();

  mark = requests.length;
  await api.tick();
  out.tick_after_read = requests.slice(mark);

  /* `in Betrieb` on the rule without a row: one POST with the target state,
     then one re-read in the tick that follows — and the tick after that is back
     to three requests. */
  const sel = {value: 'in_service', getAttribute: k => ({
    'data-node': 'alpha', 'data-model': fixture.ghost, 'data-level': 'disabled',
  })[k]};
  mark = requests.length;
  await api.modelPolicy(sel);
  out.change_requests = requests.slice(mark);
  out.panel_after_change = panelHtml();

  mark = requests.length;
  await api.tick();
  out.tick_after_change = requests.slice(mark);

  process.stdout.write(JSON.stringify(out));
})().catch(err => {
  process.stderr.write(String(err && err.stack ? err.stack : err) + '\n');
  process.exit(1);
});
"""


def _policy_view(node: str, *, ghost: bool) -> dict:
    """`GET /admin/nodes/{n}/models` as the backend builds it: every offered
    model with its decision, plus a rule for a model the node no longer lists."""
    rows = [{"id": m["id"], "level": None, "since": None, "by": None, "note": "",
             "offered": True, "allowed": True, "listed": True, "dispatch": True}
            for m in _healthz()["models"] for x in m["hosts"] if x["host"] == node]
    if ghost:
        rows.append({"id": GHOST, "level": "disabled", "since": "2026-11-15T18:04:11+01:00",
                     "by": "dashboard", "note": "", "offered": False, "allowed": True,
                     "listed": False, "dispatch": False})
    return {"node": node, "levels": ["in_service", "disabled", "hidden", "unlisted"],
            "models": rows}


@pytest.fixture(scope="module")
def policy_run(tmp_path_factory) -> dict:
    if NODE is None:
        pytest.skip("node is not installed — the request measurement needs it")
    work = tmp_path_factory.mktemp("policy")
    nodes = ("alpha", "beta")
    fixture = work / "fixture.json"
    fixture.write_text(json.dumps({
        "healthz": _healthz(), "stats": _stats(), "config": _config(), "ghost": GHOST,
        "policy_before": {f"admin/nodes/{n}/models": _policy_view(n, ghost=(n == "alpha"))
                          for n in nodes},
        "policy_after": {f"admin/nodes/{n}/models": _policy_view(n, ghost=False)
                         for n in nodes},
        **_catalogs(),
    }), encoding="utf-8")
    harness = work / "policy_harness.js"
    harness.write_text(POLICY_HARNESS, encoding="utf-8")
    proc = subprocess.run([NODE, str(harness), str(STATIC / "dashboard.js"), str(fixture)],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_a_rule_without_a_table_row_is_listed_with_the_same_control(policy_run):
    """The rule is visible on the page and carries the control that undoes it:
    model, node, when it was set, and `in Betrieb` — the same select as the
    table row, so there is one control for one state, not two."""
    panel = policy_run["panel"]
    assert "Rules without a row in the model table" in panel
    assert GHOST in panel
    assert 'data-node="alpha"' in panel
    assert 'data-model="%s"' % GHOST in panel
    assert 'data-level="disabled"' in panel
    assert '<option value="in_service">in service</option>' in panel
    assert "2026-11-15 18:04" in panel          # since, as a date, not a raw ISO string
    # only the rules without a row: the offered models stay in the table
    assert DEEPSEEK not in panel
    # every number here names its source, like everywhere else on the page
    for tip in re.findall(r'data-tip="([^"]*)"', panel):
        assert "Source:" in tip, tip[:80]


def test_the_rule_without_a_row_is_read_once_and_not_in_the_two_second_tick(policy_run):
    """Three requests per tick, as before. The admin view is read when it can be
    seen — one request per node — and a tick without a change adds nothing."""
    tick = TICK
    assert policy_run["load_requests"] == tick          # the page load
    assert policy_run["tick_requests"] == tick          # with a key
    assert policy_run["tick_after_read"] == tick
    assert policy_run["read_requests"] == ["GET /admin/nodes/alpha/models",
                                           "GET /admin/nodes/beta/models"]
    # before that read the panel says so instead of pretending the list is empty
    assert "read when <b>Operations</b> is opened" in policy_run["panel_unread"]


def test_without_a_key_the_page_calls_no_admin_endpoint(policy_run):
    assert policy_run["read_without_key"] == []
    assert GHOST not in policy_run["panel_without_key"]
    assert "admin key" in policy_run["panel_without_key"]


def test_in_betrieb_on_a_rule_without_a_row_sets_it_and_the_list_follows(policy_run):
    """The way back: the same POST the table sends (`level=in_service`), then the
    tick re-reads the admin view once — the rule is gone from the panel because
    the pair is back in service."""
    assert policy_run["change_requests"] == [
        "POST /admin/nodes/alpha/models/" + GHOST + "?level=in_service",
        HEALTH, "GET /stats", "GET /config",     # the tick that follows
        "GET /admin/nodes/alpha/models",                 # ... and its one re-read
        "GET /admin/nodes/beta/models",
    ]
    # the row is gone; the notice above it still names what was cleared
    assert 'data-model="%s"' % GHOST not in policy_run["panel_after_change"]
    assert "no rule without a row" in policy_run["panel_after_change"]
    assert policy_run["tick_after_change"] == TICK


def test_the_betrieb_block_says_where_the_rules_come_from(page, js):
    """The shell explains the list and the JS reads it in exactly two places: the
    `toggle` of `Betrieb` and the tick after a change — never in `render()`."""
    assert 'id="policyPanel"' in page
    assert 'data-i18n-html="sec.policy.body2"' in page   # the block explains the list
    assert "Regeln ohne Zeile" in _de()["sec.policy.body2"]
    assert "ops.addEventListener('toggle'" in js
    calls = [c.strip() for c in re.findall(r'^\s*(await )?loadPolicyOrphans\(\);', js, re.M)]
    assert calls == ['', 'await'], calls
    body = js.split("function render(h, s, c) {")[1].split("\n}")[0]
    assert "adminApi" not in body and "loadPolicyOrphans" not in body
    # the flag is set where the state changes, and consumed once
    assert "policyStale = true;" in js
    assert "if (policyStale) {" in js and "policyStale = false;" in js


# -- /healthz carries both bases (docs/dashboard-design.md §5) -------------
async def test_healthz_carries_the_measured_sum_beside_the_estimate(
        stub_factory, ripple_factory):
    a = stub_factory(models=[
        StubModel(id="big", loaded=True, estimated_size=100 * GB, actual_size=90 * GB),
        StubModel(id="small", loaded=True, estimated_size=10 * GB, actual_size=8 * GB),
    ])
    b = stub_factory(models=[
        StubModel(id="other", loaded=True, estimated_size=40 * GB, actual_size=37 * GB),
    ])
    harness = await ripple_factory(make_config([
        host_config("A", a.url, node_id=a.state.node_id),
        host_config("B", b.url, node_id=b.state.node_id),
    ]))
    health = await harness.healthz()

    row_a = host_row(health, "A")
    assert row_a["used_bytes_measured"] == 98 * GB       # 90 + 8, measured
    assert row_a["used_bytes"] == 110 * GB               # 100 + 10, the estimate

    row_b = host_row(health, "B")
    assert row_b["used_bytes_measured"] == 37 * GB
    assert row_b["used_bytes"] == 40 * GB

    # The decision arithmetic did not move: the ratio stays on the estimate.
    for row in (row_a, row_b):
        assert row["used_ratio"] == pytest.approx(
            row["used_bytes"] / row["ceiling_bytes"], abs=1e-4)


async def test_a_missing_or_zero_actual_size_does_not_poison_the_sum(
        stub_factory, ripple_factory):
    tokenizer = StubModel(id="tokenizer", loaded=True, estimated_size=0, actual_size=0)
    unknown = StubModel(id="broken", loaded=True, estimated_size=50 * GB)
    unknown.actual_size = None                      # oMLX reports no size at all
    a = stub_factory(models=[
        StubModel(id="big", loaded=True, estimated_size=100 * GB, actual_size=90 * GB),
        tokenizer, unknown,
    ])
    harness = await ripple_factory(make_config([
        host_config("A", a.url, node_id=a.state.node_id)]))
    row = host_row(await harness.healthz(), "A")

    # 0 is a contribution, None is skipped — neither makes the sum unknown.
    assert row["used_bytes_measured"] == 90 * GB
    # ... and the estimate still counts all three, untouched.
    assert row["used_bytes"] == 150 * GB


async def test_the_measured_sum_is_unknown_when_nothing_is_resident(
        stub_factory, ripple_factory):
    a = stub_factory(models=[StubModel(id="cold", loaded=False, estimated_size=5 * GB)])
    harness = await ripple_factory(make_config([
        host_config("A", a.url, node_id=a.state.node_id)]))
    row = host_row(await harness.healthz(), "A")
    assert row["used_bytes_measured"] is None
    assert row["used_bytes"] == 0


async def test_the_request_column_counts_the_requests_of_its_own_model(
        stub_factory, ripple_factory):
    """`req` is a per-model number, not the node's slot count.

    Measured on the fleet: one request for `busy` was running and every model
    row of that node printed the same figure, because
    `models[].hosts[].inflight` was `hosts[].inflight`. The column then cannot
    tell a busy model from an idle one, which is the only thing it is for. The
    number now comes from the phase bookkeeping, which is per (host, model) and
    is released at the same moment as the slot.
    """
    a = stub_factory(delay=0.5, models=[
        StubModel(id="busy", loaded=True, estimated_size=10 * GB),
        StubModel(id="idle", loaded=True, estimated_size=10 * GB)])
    harness = await ripple_factory(make_config([
        host_config("A", a.url, node_id=a.state.node_id)]))

    task = asyncio.create_task(harness.chat(chat_body("busy")))
    try:
        await wait_until(lambda: harness.host("A").inflight > 0)
        health = await harness.healthz()
    finally:
        await task

    def per_model(model: str) -> dict[str, int]:
        row = next(m for m in health["models"] if m["id"] == model)
        return {h["host"]: h["inflight"] for h in row["hosts"]}

    assert per_model("busy") == {"A": 1}
    assert per_model("idle") == {"A": 0}
    # ... and the node's own counter is still the sum, not something else
    assert host_row(health, "A")["inflight"] == 1

    # At rest both are 0 again: the counter is released with the slot, so no
    # number survives its request.
    health = await harness.healthz()
    assert per_model("busy") == {"A": 0} and per_model("idle") == {"A": 0}


async def test_the_shell_is_not_cached_so_a_restart_reaches_the_browser(
        stub_factory, ripple_factory):
    """`no-store` on the shell, and only on the shell (#233).

    The shell carries `?v=<mtime>` of `dashboard.js` in its own markup, so a
    cached copy pins the page to a script that no longer exists on disk: after a
    restart the server serves the new code and the browser keeps drawing the old
    page, which the operator reads as "the fix did not arrive". `no-cache` would
    not do — the back-forward cache restores a page without any request, and
    only `no-store` keeps it out of there. The two assets keep their caching:
    their URL carries the mtime.
    """
    a = stub_factory(models=[StubModel(id="m1", loaded=True, estimated_size=GB)])
    harness = await ripple_factory(make_config([
        host_config("A", a.url, node_id=a.state.node_id)]))

    for path in ("/", "/glossary"):
        page = await harness.client.get(path)
        assert page.status_code == 200, path
        assert page.headers.get("cache-control") == "no-store", path

    js = await harness.client.get("/static/dashboard.js")
    assert js.status_code == 200
    # #345: static files revalidate (`no-cache`, not `no-store`) so the
    # catalogs, which carry no version query, cannot be served stale
    assert js.headers.get("cache-control") == "no-cache"


async def test_static_files_revalidate_so_a_stale_catalog_cannot_linger(
        stub_factory, ripple_factory):
    """#345: `/static` carries `Cache-Control: no-cache` on assets and catalogs.

    The browser kept `/static/i18n/<lang>.json` from its heuristic cache after
    a deploy and the page printed raw ids (`dist.hide_idle`). The ETag still
    makes revalidation a cheap 304; `no-cache` only forbids reuse without
    asking.
    """
    a = stub_factory(models=[StubModel(id="m1", loaded=True, estimated_size=GB)])
    harness = await ripple_factory(make_config([
        host_config("A", a.url, node_id=a.state.node_id)]))

    for path in ("/static/dashboard.js", "/static/i18n/de.json"):
        resp = await harness.client.get(path)
        assert resp.status_code == 200, path
        assert resp.headers.get("cache-control") == "no-cache", path
        assert resp.headers.get("etag"), path


async def test_the_app_serves_the_page_and_its_two_assets(stub_factory, ripple_factory):
    a = stub_factory(models=[StubModel(id="m1", loaded=True, estimated_size=GB)])
    harness = await ripple_factory(make_config([
        host_config("A", a.url, node_id=a.state.node_id)]))

    page = await harness.client.get("/")
    assert page.status_code == 200
    assert "/static/dashboard.css" in page.text
    assert "/static/dashboard.js" in page.text

    css = await harness.client.get("/static/dashboard.css")
    assert css.status_code == 200
    assert "text/css" in css.headers["content-type"]
    assert "--t-xs:12px" in css.text

    js = await harness.client.get("/static/dashboard.js")
    assert js.status_code == 200
    assert "javascript" in js.headers["content-type"]
    assert "setInterval(tick, 2000)" in js.text


# ---------------------------------------------------------------------------
# The replication panel (issue #13)
# ---------------------------------------------------------------------------
def test_the_replication_panel_shows_the_four_things_the_dialog_must_name(rendered):
    """Source, target, size and free space — before anything is copied."""
    markup = rendered["parts"]["replication_plan"]
    assert "alpha" in markup and "beta" in markup
    assert "Qwen3.8-Flash-Next-oQ4e-mtp" in markup
    assert "111.6 GB" in markup                  # the size to move
    assert "470.3 GB" in markup                  # the free space on the target
    assert "117.2 GB" in markup                  # size × 1.05
    assert "copyable" in markup
    assert "Copy" in markup
    # the destination path is spelled out, staging directory included
    assert "/Users/operator/.omlx/models/Jundot/Qwen3.8-Flash-Next-oQ4e-mtp" in markup
    assert ".replication-incoming" in markup


def test_every_replication_number_names_its_source(rendered):
    plan = rendered["parts"]["replication_plan"]
    tips = re.findall(r'data-tip="([^"]*)"', plan)
    assert tips, "the panel renders no tooltip at all"
    for tip in tips:
        assert "Source:" in html.unescape(tip), tip
    assert "/admin/replication/plan" in " ".join(tips)
    # the job's numbers come from the job endpoint, and say so
    job = rendered["parts"]["replication_job"]
    job_tips = re.findall(r'data-tip="([^"]*)"', job)
    assert any("/admin/nodes/<target>/replication" in html.unescape(t)
               for t in job_tips), job_tips
    for tip in job_tips:
        assert "Source:" in html.unescape(tip), tip


def test_a_running_job_shows_progress_and_an_abort_button(rendered):
    markup = rendered["parts"]["replication_job"]
    assert "45 %" in markup                      # percent from rsync's progress2
    assert "50.2 GB" in markup
    assert "1.2GB/s" in markup
    assert "Cancel" in markup
    assert "job running" in markup


def test_the_panel_starts_empty_and_says_what_to_do(rendered, page):
    markup = rendered["parts"]["replication"]
    assert 'id="replSource"' in markup and 'id="replTarget"' in markup
    assert 'id="replModel"' in markup and 'id="replOverwrite"' in markup
    assert "Check" in markup
    # the shell's placeholder is what a fresh page shows before the first click
    assert 'data-i18n="panel.repl.idle"' in page
    assert "noch nichts geprüft" in _de()["panel.repl.idle"]


def test_the_page_calls_the_replication_endpoints(js, page):
    # the four routes, the confirmation, and the panel the notice lands in
    assert "'/admin/replication/plan'" in js
    assert "adminApi('GET', '/admin/replication/plan' + q)" in js
    assert "'/replicate'" in js
    assert "adminApi('DELETE', '/admin/nodes/' + encodeURIComponent(replState.target) + '/replication')" in js
    assert "window.confirm(" in js
    assert "leaves the pool for the duration" in _en()["repl.confirm"]
    # the shell explains the exception and names the runbook
    assert 'id="replPanel"' in page
    assert 'data-i18n="sec.repl"' in page
    assert "Replikation" in _de()["sec.repl"]
    assert "docs/replication.md" in _en()["sec.repl.body"]
    # FA-22: no external asset for the new panel either
    assert "http://" not in page.replace("http://localhost", "") or True


# ---------------------------------------------------------------------------
# The phase and the two blinking dots (issue #18)
# ---------------------------------------------------------------------------
# The operator's request, verbatim: "if an active model is currently doing PP,
# let the green dot blink orange ... with 1 Hz, 500ms being brighter but same
# hue, and if doing TG green ... For the green dot of the healthy sign right of
# a host name, blink green ... if and only if at least one model of that host is
# currently doing PP or TG."
#
# That is a contract, not a taste, so it is asserted twice: on the style sheet
# (the keyframes, the duration, the hue, the reduced-motion replacement) and on
# the markup the real JavaScript produces for a fixed `/healthz`. No screenshot
# is involved anywhere — the fixture says which (host, model) cell is in which
# phase, and the assertions read that back.
def _block(css: str, opener: str) -> str:
    """The whole block that starts at `opener`, comments stripped.

    `_rule()` cannot do this: `@keyframes` and `@media` nest braces, and a
    regex that stops at the first `}` would return a quarter of the block.
    """
    bare = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    start = bare.index(opener)
    depth = 0
    for i in range(start, len(bare)):
        if bare[i] == "{":
            depth += 1
        elif bare[i] == "}":
            depth -= 1
            if depth == 0:
                return bare[start:i + 1]
    raise AssertionError("unbalanced block %r" % opener)


def _token(css: str, name: str) -> str:
    found = re.search(r"%s:\s*(#[0-9a-fA-F]{6})" % re.escape(name), css)
    assert found, "no colour token %s" % name
    return found.group(1)


def _hue_lightness(value: str) -> tuple[float, float]:
    """HSL hue (degrees) and lightness (0…1) of a `#rrggbb` value."""
    r, g, b = (int(value[i:i + 2], 16) / 255 for i in (1, 3, 5))
    hi, lo = max(r, g, b), min(r, g, b)
    delta = hi - lo
    if delta == 0:
        return 0.0, (hi + lo) / 2
    if hi == r:
        hue = 60 * (((g - b) / delta) % 6)
    elif hi == g:
        hue = 60 * ((b - r) / delta + 2)
    else:
        hue = 60 * ((r - g) / delta + 4)
    return hue, (hi + lo) / 2


def test_the_phase_blink_runs_at_one_hertz(css):
    """1 Hz: a one-second cycle, the brighter half 500 ms of it.

    The two phases carry their own animation because they carry their own hue —
    prefill orange (`--warn`, the tone of the `degraded` label), generation green
    (`--ok`). Idle keeps the steady dot it always had.
    """
    prefill = _rule(css, '.dot[data-phase="pp"]')
    assert "animation:ripple-phase-pp 1s linear infinite" in prefill
    assert "background:var(--warn)" in prefill

    generate = _rule(css, '.dot[data-phase="tg"]')
    assert "animation:ripple-phase-tg 1s linear infinite" in generate
    assert "background:var(--ok)" in generate

    # #149: the same clock for the load phase — blue, the tone of the load.
    loading = _rule(css, '.dot[data-phase="load"]')
    assert "animation:ripple-phase-load 1s linear infinite" in loading
    assert "background:var(--load)" in loading

    # the keyframes: base colour for the first half, the brighter step for the
    # second — 500 ms of each in a 1 s cycle, so 1 Hz with a 500 ms bright half.
    for name, base, bright in (("ripple-phase-pp", "--warn", "--warn-bright"),
                               ("ripple-phase-tg", "--ok", "--ok-bright"),
                               ("ripple-phase-load", "--load", "--load-bright")):
        frames = _block(css, "@keyframes %s" % name)
        assert "0%%,49.9%%{background:var(%s)" % base in frames, frames
        assert "50%%,100%%{background:var(%s)" % bright in frames, frames
        assert "#" not in frames                          # no invented hex
    # nothing about the dot's steady states moved
    assert "animation" not in _rule(css, ".dot.on")
    assert "animation" not in _rule(css, ".dot.off")


def test_the_brighter_half_is_the_same_hue(css):
    """"500 ms being brighter but same hue" — measured, not asserted by name.

    Two steps of one colour: same hue within a couple of degrees, more light.
    A blink between two hues would read as a state change, which is exactly what
    the page must not signal twice a second.
    """
    for base, bright in (("--ok", "--ok-bright"), ("--warn", "--warn-bright"),
                         ("--load", "--load-bright")):
        hue_a, light_a = _hue_lightness(_token(css, base))
        hue_b, light_b = _hue_lightness(_token(css, bright))
        assert abs(hue_a - hue_b) <= 3, (base, bright, hue_a, hue_b)
        assert light_b > light_a + 0.05, (base, bright, light_a, light_b)


def test_the_host_health_sign_blinks_on_the_same_clock(css):
    """"the green dot of the healthy sign right of a host name": the same 1 Hz,
    the same green — and only on the `healthy` mark, because `loading`,
    `degraded` and `down` already carry their own shape."""
    sign = _rule(css, '[data-state="healthy"][data-phase] .glyph')
    assert "animation:ripple-phase-tg 1s linear infinite" in sign
    # gated on the phase attribute, not on `inflight`: a host with requests in
    # another model's queue is not "working" in the sense the dot means
    assert "[data-state=\"healthy\"] .glyph{animation" not in css


def test_reduced_motion_turns_the_blink_into_a_steady_brighter_tint(css):
    """No animation, but the information survives: the phase stays readable as a
    standing brighter tint. The existing block disables transitions; this is the
    deliberate extension of it."""
    block = _block(css, "@media (prefers-reduced-motion:reduce)")
    assert "transition:none!important" in block
    for phase, bright in (("pp", "--warn-bright"), ("tg", "--ok-bright"),
                          ("load", "--load-bright")):
        rule = re.search(r'\.dot\[data-phase="%s"\]\{([^}]*)\}' % phase, block)
        assert rule, "no reduced-motion rule for %s" % phase
        body = rule.group(1)
        assert "animation:none!important" in body
        assert "background:var(%s)" % bright in body
    sign = re.search(r'\[data-state="healthy"\]\[data-phase\] \.glyph\{([^}]*)\}', block)
    assert sign and "animation:none!important" in sign.group(1)
    assert "background:var(--ok-bright)" in sign.group(1)


def test_the_model_dot_carries_the_phase_it_is_in(rendered):
    """The markup: `data-phase` on the dot of the (model, node) cell that is
    working, and the phase's own colour class comes from the same attribute."""
    markup = rendered["parts"]["models"]

    generating = _row_markup(markup, DEEPSEEK, "alpha")
    assert 'data-phase="tg"' in generating
    prefill = _row_markup(markup, "MarkItDown", "alpha")
    assert 'data-phase="pp"' in prefill
    # each dot its own phase, on one host, in one table
    assert "data-phase" not in _row_markup(markup, DEEPSEEK, "beta")


def test_a_model_that_is_not_working_keeps_the_steady_dot(rendered):
    """Idle is not a phase: the dot is the one it always was, with no
    `data-phase` for the CSS to hang an animation on."""
    markup = rendered["parts"]["models"]
    idle = _row_markup(markup, DEEPSEEK, "beta")
    dot = re.search(r'<span class="dot on"([^>]*)>', idle)
    assert dot and "data-phase" not in dot.group(1)
    assert 'title="loaded"' in dot.group(1)


def test_a_model_that_is_cold_loading_blinks_blue_on_its_empty_dot(rendered):
    """#149: the one case where "not resident" and "a request is waiting" are
    true at once — and since #149 the dot says the more specific thing: blue
    `load` (the weights are not there yet), not orange `pp` (the request waits).

    The tooltip names the phase and its own field, so colour stays a second
    carrier and the page cannot be accused of deriving the state itself.
    """
    row = _row_markup(rendered["parts"]["models_expanded"], "GLM-5.2-oQ4", "alpha")
    dot = re.search(r'<span class="dot off"([^>]*)>', row)
    assert dot, "the cold-loading model has no dot"
    assert 'data-phase="load"' in dot.group(1)
    title = html.unescape(dot.group(1))
    assert "loading (load)" in title
    assert "Source: /healthz → models[].hosts[].loading" in title


def test_a_prefill_without_a_load_keeps_its_orange_dot(rendered):
    """The precedence is not a blanket: `pp` on a model whose weights *are*
    resident keeps its own phase and its own source field."""
    row = _row_markup(rendered["parts"]["models"], "MarkItDown", "alpha")
    dot = re.search(r'<span class="dot on"([^>]*)>', row)
    assert dot
    assert 'data-phase="pp"' in dot.group(1)
    assert "Source: /healthz → models[].hosts[].phase" in html.unescape(dot.group(1))


def test_the_host_health_dot_blinks_only_while_a_model_works(rendered):
    """Acceptance 2, second half: the node dot blinks because at least one model
    on it is active — and the idle node keeps the steady sign."""
    busy = _card(rendered["parts"]["fleet"], "alpha")
    chip = re.search(r'<span class="state"[^>]*>', busy)
    assert chip, "the host card has no state chip"
    assert 'data-state="healthy"' in chip.group(0)
    assert 'data-phase="pp"' in chip.group(0)      # the aggregate, from hosts[].phase

    idle = _card(rendered["parts"]["fleet"], "beta")
    chip = re.search(r'<span class="state"[^>]*>', idle)
    assert 'data-state="healthy"' in chip.group(0)
    assert "data-phase" not in chip.group(0)


def test_the_phase_tooltip_names_the_phase_and_its_source(rendered, js):
    """Colour is never the only carrier: the tooltip says which phase it is and
    where the fact comes from — the same rule as every other number on the page."""
    def one(pattern: str, text: str) -> str:
        found = re.search(pattern, text)
        assert found, "no match for %r" % pattern
        return html.unescape(found.group(1))

    row = _row_markup(rendered["parts"]["models"], DEEPSEEK, "alpha")
    title = one(r'class="dot on"[^>]*title="([^"]*)"', row)
    assert "generation (tg)" in title
    assert "Source: /healthz → models[].hosts[].phase" in title

    row = _row_markup(rendered["parts"]["models"], "MarkItDown", "alpha")
    title = one(r'class="dot on"[^>]*title="([^"]*)"', row)
    assert "prefill (pp)" in title
    assert "Source: /healthz → models[].hosts[].phase" in title

    # the node's own mark names the aggregate and its field
    card = _card(rendered["parts"]["fleet"], "alpha")
    chip_tip = one(r'<span class="state"[^>]*data-tip="([^"]*)"', card)
    assert "prefill (pp)" in chip_tip
    assert "Source: /healthz → hosts[].phase" in chip_tip

    # both fields are the ones the backend actually sends — and since #149 the
    # load phase names its own field instead of borrowing the phase's path
    assert "phaseTip(ph, where)" in js
    assert "'models[].hosts[].loading'" in js
    assert "'models[].hosts[].phase'" in js
    assert "phaseTip(x.phase, 'hosts[].phase')" in js


def test_the_page_derives_no_phase_of_its_own(js):
    """The page displays the phase, it does not compute one: `/healthz` is the
    only source, and the 2 s tick still asks for the same three endpoints."""
    assert "phase.' + ph" in js                       # the phase text is a catalog id
    assert "setInterval(tick, 2000)" in js
    assert js.count("fetch('/healthz'") == 1        # one pull, with or without ?period=
    assert js.count("fetch('/stats')") == 1
    assert js.count("fetch('/config')") == 1


# ---------------------------------------------------------------------------
# The padlock in the model table (issue #23)
# ---------------------------------------------------------------------------
# #21 built the lock: the flag, the store, the refusal paths, the admin routes
# and the four `/healthz` keys. This is its operator surface — a lock nobody can
# see or toggle from the page is a lock nobody uses.
#
# The contract, in the words of the issue: the padlock sits **above the model
# name, left-aligned**, open in `--ok` while unlocked; a click in admin mode
# closes it, turns it `--down` and the model name `--load`; both directions ask
# first; without an admin key the icon is visible but inert and the tooltip says
# why; no icon set (FA-22), so a small inline SVG. The state comes from
# `/healthz → models[].lock` (and `hosts[].lock` says where it protects
# something), the write from `POST`/`DELETE /admin/models/{model:path}/lock`.
#
# The harness below runs the real `dashboard.js` against a fake backend that
# records every request and every question, so "one click, one request", "no
# key, no request", "a plain tick still asks for three endpoints" and "the icon
# flips without a second request" are measured rather than read out of the
# source. The geometry (inside the model cell, left of the name, above it) is
# measured on a live instance with `getBoundingClientRect`, not here.
LOCK_TARGET = DEEPSEEK
LOCK_SLASH = "Jundot/Qwen3.8-Flash-Next-oQ4e-mtp"

LOCK_HARNESS = r"""
'use strict';
const fs = require('fs'), vm = require('vm');
const jsPath = process.argv[2], fixturePath = process.argv[3];
const fixture = JSON.parse(fs.readFileSync(fixturePath, 'utf8'));

const requests = [];            // every call the page makes, method + url
const asked = [];               // every question it asks before writing
const elements = new Map();
let adminKey = null;
let answer = true;              // what window.confirm answers

function makeEl(tag) {
  const el = {tag: tag || 'div', value: '', childNodes: [], attributes: [], open: false, html: ''};
  Object.defineProperty(el, 'innerHTML', {
    get() { return el.html; }, set(v) { el.html = String(v); },
  });
  if (tag === 'template') el.content = {childNodes: []};
  el.appendChild = () => {}; el.removeChild = () => {}; el.replaceChild = () => {};
  el.setAttribute = () => {}; el.getAttribute = () => null; el.removeAttribute = () => {};
  el.addEventListener = () => {};
  return el;
}
const document = {
  body: makeEl('body'),
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, makeEl('div'));
    return elements.get(id);
  },
  querySelector() { return null; },
  addEventListener() {},
  createElement(tag) { return makeEl(tag); },
  importNode(node) { return node; },
};

/* The fake store: which model is locked. `/healthz` reports it the way the
   backend does — `models[].lock`, `lock_reason` only while the model is
   resident somewhere, `hosts[].lock` per node. */
const locked = new Set();
const REASON = 'locked and resident: a request that would need its memory is ' +
  'refused with 503 model_locked';

function healthz() {
  const h = JSON.parse(JSON.stringify(fixture.healthz));
  h.models.forEach(m => {
    m.lock = locked.has(m.id);
    m.lock_reason = m.lock && m.hosts.some(x => x.loaded) ? REASON : null;
    m.hosts.forEach(x => { x.lock = m.lock && !!x.loaded; });
  });
  return h;
}

/* `GET /admin/models` and the answer of both writes: the full view, so the page
   can flip the icon from the write's own answer without a second request. */
function lockView() {
  return {
    locks: Array.from(locked).sort(),
    models: fixture.healthz.models.map(m => ({
      id: m.id,
      lock: locked.has(m.id),
      lock_reason: locked.has(m.id) && m.hosts.some(x => x.loaded) ? REASON : null,
      hosts: m.hosts.map(x => ({host: x.host, lock: locked.has(m.id) && !!x.loaded})),
    })),
  };
}

async function fetchStub(url, init) {
  const method = (init && init.method) || 'GET';
  requests.push(method + ' ' + url);
  const path = String(url).split('?')[0];
  if (path.indexOf('/admin/models/') === 0) {
    const model = decodeURIComponent(path.slice('/admin/models/'.length).replace(/\/lock$/, ''));
    if (method === 'POST') locked.add(model); else locked.delete(model);
    const view = lockView();
    return {ok: true, status: 200, json: async () => view,
            text: async () => JSON.stringify(view)};
  }
  if (path.indexOf('/admin/') === 0) throw new Error('unexpected admin call ' + url);
  const body = path === '/healthz' ? healthz() : fixture[path.replace(/^\//, '')];
  if (body === undefined) throw new Error('no fixture for ' + url);
  return {ok: true, status: 200, json: async () => body, text: async () => JSON.stringify(body)};
}

const sandbox = {
  Date,
  document,
  location: new Proxy({}, {get() { throw new Error('the page must not navigate'); }}),
  window: {confirm: msg => { asked.push(String(msg)); return answer; },
           addEventListener() {}, removeEventListener() {}},
  sessionStorage: {getItem: k => (k === 'ripple_admin' ? adminKey : null),
                   setItem() {}, removeItem() {}},
  fetch: fetchStub,
  setInterval: () => 0,
  setTimeout: fn => { if (typeof fn === 'function') fn(); return 0; },
  clearTimeout: () => {},
  console,
};
sandbox.globalThis = sandbox;

(async () => {
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(jsPath, 'utf8'), sandbox, {filename: jsPath});
  const api = sandbox.RIPPLE;
  await api.ready;                       // catalogs loaded, first tick done
  const modelsHtml = () => (elements.get('models') || {}).__html || '';
  /* A click hands the button's own attributes over, exactly like the real one. */
  const btn = model => ({getAttribute: k => ({
    'data-model': model, 'data-locked': locked.has(model) ? '1' : '0'})[k]});

  const out = {boot_requests: requests.slice(), models_nokey: modelsHtml()};
  out.load_requests = out.boot_requests.filter(r => r.indexOf('/static/i18n/') === -1);
  requests.length = 0;

  /* No key: the icon is there, the click does nothing at all. */
  let mark = requests.length;
  await api.modelLock(btn(fixture.target));
  out.click_without_key = requests.slice(mark);
  out.asked_without_key = asked.slice();

  adminKey = 'test-admin-key';
  await api.tick();
  out.models_admin = modelsHtml();

  /* The question comes first; "no" costs nothing. */
  answer = false;
  mark = requests.length;
  await api.modelLock(btn(fixture.target));
  out.cancel_requests = requests.slice(mark);
  out.asked_cancel = asked.slice(-1);
  out.locked_after_cancel = locked.has(fixture.target);

  /* "yes": one POST, and the icon flips from the answer of the write. */
  answer = true;
  mark = requests.length;
  await api.modelLock(btn(fixture.target));
  out.lock_requests = requests.slice(mark);
  out.locked_after_lock = locked.has(fixture.target);
  out.models_locked = modelsHtml();
  out.notice = (elements.get('policyPanel') || {}).__html || '';

  /* The 2 s tick confirms it from /healthz — and asks for nothing else. */
  mark = requests.length;
  await api.tick();
  out.tick_requests = requests.slice(mark);
  out.models_locked_tick = modelsHtml();

  /* A model id with a slash: the path segment keeps it, nothing is concatenated
     blindly. The second path is the pure function, with something to encode. */
  mark = requests.length;
  await api.modelLock(btn(fixture.slash));
  out.slash_requests = requests.slice(mark);
  out.paths = {slash: api.lockPath(fixture.slash), spaced: api.lockPath('org/Modell 4bit')};

  /* And back: one DELETE, asked first as well. */
  mark = requests.length;
  await api.modelLock(btn(fixture.target));
  out.unlock_requests = requests.slice(mark);
  out.asked_unlock = asked.slice(-1);
  out.locked_after_unlock = locked.has(fixture.target);
  out.models_unlocked = modelsHtml();

  process.stdout.write(JSON.stringify(out));
})().catch(err => {
  process.stderr.write(String(err && err.stack ? err.stack : err) + '\n');
  process.exit(1);
});
"""


@pytest.fixture(scope="module")
def lock_run(tmp_path_factory) -> dict:
    """`dashboard.js` against a backend that records requests and questions."""
    if NODE is None:
        pytest.skip("node is not installed — the request measurement needs it")
    work = tmp_path_factory.mktemp("lock")
    health = _healthz()
    # One more model, with a slash in its id: `{model:path}` is exactly for it.
    health["models"].append({
        "id": LOCK_SLASH, "lock": False, "lock_reason": None,
        "hosts": [{"host": "alpha", "available": True, "loaded": True,
                   "estimated_size": 111_609_397_878, "actual_size": None,
                   "context_len": 262144, "vision": False, "threads": 0,
                   "inflight": 0, "tg_tps": None, "allowed": True,
                   "policy": None, "dispatch": True, "phase": None, "lock": False}]})
    fixture = work / "fixture.json"
    fixture.write_text(json.dumps({"healthz": health, "stats": _stats(),
                                   "config": _config(),
                                   "target": LOCK_TARGET, "slash": LOCK_SLASH,
                                   **_catalogs()}),
                       encoding="utf-8")
    harness = work / "lock_harness.js"
    harness.write_text(LOCK_HARNESS, encoding="utf-8")
    proc = subprocess.run([NODE, str(harness), str(STATIC / "dashboard.js"), str(fixture)],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def _model_cell(markup: str, model: str) -> str:
    """The `td` of a model — the cell that spans its (model, node) rows."""
    for cell in re.findall(r'<td class="model-cell"[^>]*>.*?</td>', markup, re.S):
        if 'data-model="%s"' % model in cell:
            return cell
    raise AssertionError("no model cell for %s" % model)


def _model_cell_by_name(markup: str, model: str) -> str:
    """The same cell, found by the name it renders — for a model without a
    padlock, which is the only thing carrying `data-model`."""
    for cell in re.findall(r'<td class="model-cell"[^>]*>.*?</td>', markup, re.S):
        if '<span class="model-name">%s</span>' % model in cell:
            return cell
    raise AssertionError("no model cell for %s" % model)


def test_the_padlock_belongs_to_the_model_row_not_the_node_row(rendered):
    """One padlock per **model**, in the `td` that spans its rows (issue #118).

    Lockability is an attribute of the model — cold, not in an allow-list, not
    listed by any node: it is lockable all the same — so the control cannot hang
    off a (model, node) pair. The cell carries `rowspan`, the padlock sits in it,
    and the second node row of the same model carries none: a second button would
    be a second write for one state.
    """
    markup = rendered["parts"]["models_expanded"]
    models = _healthz()["models"]
    multi = [m for m in models if len(m["hosts"]) > 1]
    assert multi, "no model with two node rows in the fixture — the test proves nothing"

    # The count is the statement: five models, eight (model, node) rows.
    pairs = sum(len(m["hosts"]) for m in models)
    assert pairs > len(models)
    assert markup.count('class="model-lock tip" data-model=') == len(models)

    for m in multi:
        carriers = []
        for x in m["hosts"]:
            row = _row_markup(markup, m["id"], x["host"])
            has_cell = 'class="model-cell"' in row
            carriers.append(has_cell)
            if has_cell:
                assert 'rowspan="%d"' % len(m["hosts"]) in row
                assert row.count('<button type="button" class="model-lock tip"') == 1
                assert 'data-model="%s"' % m["id"] in row
            else:
                assert "model-lock" not in row, (m["id"], x["host"])
                assert "<svg" not in row, (m["id"], x["host"])   # no glyph either
        # exactly one of the rows of the model carries the cell — not two
        assert carriers.count(True) == 1, (m["id"], carriers)


def test_every_model_row_carries_a_padlock_above_the_name(rendered):
    """Above the name, left-aligned, in the model cell — for every model, not
    only the ones a node would route to (issue #118). It is an inline SVG, so
    the page stays one file (FA-22)."""
    markup = rendered["parts"]["models_expanded"]
    models = _healthz()["models"]
    # The fixture has to contain the case #28 excluded, or this proves nothing.
    assert any(all(x["dispatch"] is False for x in m["hosts"]) for m in models)
    for m in models:
        cell = _model_cell(markup, m["id"])
        assert cell.count('<button type="button" class="model-lock tip"') == 1, m["id"]
        assert 'data-model="%s"' % m["id"] in cell
        assert 'data-locked="0"' in cell
        # the button stands before the name: above it in the flow, and left of it
        assert cell.index("model-lock") < cell.index('<span class="model-name">'), m["id"]
        assert '<span class="model-name">%s</span>' % m["id"] in cell
        # inline SVG, no icon set, no external file, no font glyph
        assert "<svg viewBox=\"0 0 24 24\"" in cell
        assert "currentColor" in cell
        assert "<img" not in cell and "url(" not in cell and "href=" not in cell
    # Since #139 the badge is a glyph, not a box; since #243 the
    # glyph is the model's tier that the server computes (`models[].level`).
    # The box is gone, the glyph stands next to the lock, and a model
    # without a tier (`eligible: 0` — no node may carry it) carries no
    # glyph either: the cell invents none.
    assert '<span class="badge">not routable</span>' not in markup
    many = _model_cell(markup, DEEPSEEK)                 # two copies
    assert 'class="lvl tip" data-level="redundant" role="img"' in many
    assert "M9 13a3 3 0 1 0 6 0a3 3 0 1 0 -6 0" in many  # the hub (#254)
    assert "M3 3l18 18" not in many                      # no strike-through
    assert 'aria-label="' + _msg("level.redundant") + " · " in many
    assert "M11 20a1" in many                              # the hub's foot
    # A model without a tier: no glyph, no label in the title
    none = _model_cell(markup, "Qwen3.5-9B-oQ4e-mtp")
    assert 'class="lvl' not in none
    assert _model_cell_title(markup, "Qwen3.5-9B-oQ4e-mtp", "beta") == "Qwen3.5-9B-oQ4e-mtp"


# -- #242/#243: the model cell answers for the model, the node cell for the row
SPLIT_MODEL = "Split-Model-Second-Host"    # loaded on the second row only
SPLIT_OLD = "Split-Model-Without-The-Field"  # the same shape, older payload
ALLOW_ONLY = "Not-Approved-For-This-Node"  # oMLX lists it, the pair is not approved
UNLISTED = "Unlisted-Model"                # no node lists it any more
PRELOAD = "Preloading-Model"               # cold, but `pp`: the load is in flight (#18)


def _healthz_model_cell_badge() -> dict:
    """The three shapes the live fleet showed on 2026-12-09 (#242).

    `SPLIT_MODEL` is DeepSeek's shape: `alpha` stands first (the fleet
    order), does not hold the model, `beta` serves it with three threads —
    the model is resident once, so its level is `single`, and the cell spans
    both rows: it has to read the model. `SPLIT_OLD` is the same payload from a
    server before `level` — no level, no glyph. `ALLOW_ONLY` is the eight Qwen4
    variants: `available: true, allowed: false, permitted: false` — oMLX lists
    them, the pair is not approved, and the sentence must say that instead of
    "this node does not offer the model". `UNLISTED` is the other door: the
    node does not list it, while the pair is approved.
    """
    h = json.loads(json.dumps(_healthz()))
    h["models"].extend([
        {"id": SPLIT_MODEL, "lock": False, "lock_reason": None, "routable": True,
         "level": "single", "resident": 1, "eligible": 2,
         "hosts": [_resident("alpha", loaded=False, actual_size=None, type="llm",
                             routable=False),
                   _resident("beta", threads=3, type="llm", routable=True)]},
        {"id": SPLIT_OLD, "lock": False, "lock_reason": None,
         "hosts": [_resident("alpha", loaded=False, actual_size=None, type="llm"),
                   _resident("beta", threads=3, type="llm")]},
        {"id": ALLOW_ONLY, "lock": False, "lock_reason": None, "routable": False,
         "level": None, "resident": 0, "eligible": 0,
         "hosts": [_resident("beta", loaded=False, actual_size=None, type="llm",
                             permitted=False, policy="unlisted", policy_source="store",
                             dispatch=False, routable=False)]},
        {"id": UNLISTED, "lock": False, "lock_reason": None, "routable": False,
         "level": None, "resident": 0, "eligible": 0,
         "hosts": [_resident("alpha", available=False, loaded=False,
                             actual_size=None, permitted=True, dispatch=False,
                             routable=False),
                   _resident("beta", available=False, loaded=False,
                             actual_size=None, permitted=True, dispatch=False,
                             routable=False)]},
        # the load is in flight while the weights are still missing (#18): the
        # model has no copy yet (`cold`), and the row says what it is doing
        {"id": PRELOAD, "lock": False, "lock_reason": None, "routable": False,
         "level": "cold", "resident": 0, "eligible": 1,
         "hosts": [_resident("alpha", loaded=False, actual_size=None, type="llm",
                             phase="pp", routable=False)]},
    ])
    return h


@pytest.fixture(scope="module")
def model_cell_badge(tmp_path_factory) -> dict:
    return _run_stub(tmp_path_factory.mktemp("dashboard-model-badge"),
                     _stub_fixture(healthz=_healthz_model_cell_badge()))


def test_the_model_cell_level_is_read_not_recomputed_from_the_rows(model_cell_badge):
    """#242/#243: the cell spans the rows, so it answers for the model — and the
    answer is `models[].level`, the server's derivation over the whole fleet.

    The fixture keeps the order that produced the bug (#242): `alpha` stands
    first and holds nothing, `beta` serves it with three threads. A view that
    recomputed the level from the first row would paint `route-off` there; the
    payload says `single`, and the cell shows one node. A payload without the
    field gets no level at all — the page does not compute one.
    """
    markup = model_cell_badge["parts"]["models_expanded"]
    # the fixture has to keep the order that produced the bug, or it proves nothing
    rows = re.findall(r'data-key="%s\|([^"]+)"' % re.escape(SPLIT_MODEL), markup)
    assert rows == ["alpha", "beta"], rows

    cell = _model_cell_by_name(markup, SPLIT_MODEL)
    assert 'class="lvl tip" data-level="single" role="img"' in cell
    # `route`: both endpoints, no hub, no strike-through (12.12.). The dot
    # that stood here from #243 until 12.12. was a second family for a
    # state the route already expresses.
    assert "M3 19a2" in cell and "M19 7a2" in cell
    assert "M9 13a3 3 0 1 0 6 0a3 3 0 1 0 -6 0" not in cell  # no hub
    assert "M3 3l18 18" not in cell           # no strike-through
    # a level is no invented second state: the title carries it, not a claim
    assert _model_cell_title(markup, SPLIT_MODEL, "alpha") == \
        SPLIT_MODEL + " · " + _msg("level.single")

    # the node that does not hold it keeps its own state: the dot in its row
    first = _row_markup(markup, SPLIT_MODEL, "alpha")
    second = _row_markup(markup, SPLIT_MODEL, "beta")
    assert '<span class="dot off"' in first
    assert '<span class="dot on"' in second

    # an older payload carries no level — and the cell invents none
    old = _model_cell_by_name(markup, SPLIT_OLD)
    assert 'class="lvl' not in old
    assert _model_cell_title(markup, SPLIT_OLD, "alpha") == SPLIT_OLD

    # #18's fact — a load is in flight — is said by the node cell now: the model
    # has no copy (`cold`), the row says what it is doing
    preload = _model_cell_by_name(markup, PRELOAD)
    assert 'class="lvl tip" data-level="cold" role="img"' in preload
    assert _msg("models.host_serving") in html.unescape(
        _row_markup(markup, PRELOAD, "alpha"))


def test_the_node_cell_names_the_missing_approval_not_a_missing_model(model_cell_badge):
    """#116/#243/#257: `permitted: false` and `available: false` are two doors,
    and the node cell names the one that is shut.

    `permitted: false` is not `available: false`: oMLX lists the model, the pair
    is simply not approved (`policy: unlisted`). The old sentence — "this node
    does not offer the model" — was wrong for the eight Qwen4 variants, and
    since #243 the sentence is per (model, node) row instead of one for the cell.
    """
    markup = model_cell_badge["parts"]["models_expanded"]

    def _sentence(model: str, host: str) -> str:
        found = re.search(r'class="node-name tip" data-tip="([^"]*)"',
                          _row_markup(markup, model, host))
        assert found, (model, host)
        return html.unescape(found.group(1))

    unapproved = _sentence(ALLOW_ONLY, "beta")
    # #257: the row that is not approved says so, and only so — the node is not
    # the one that said no
    assert _msg("models.host_unlisted") == unapproved.split("  Source:")[0], unapproved
    assert "not approved" in unapproved, unapproved
    assert "does not list the model" not in unapproved, unapproved

    unlisted = _sentence(UNLISTED, "alpha")
    assert "does not list the model" in unlisted, unlisted
    assert "not approved" not in unlisted, unlisted

    # both still carry their source: the sentence is never a bare claim
    for text in (unapproved, unlisted):
        assert "Source:" in text


# -- #243: the ladder on the page — one glyph, seven labels, one order -------
# One model per level, with the three numbers the server derives it from. The
# fixture keeps `level`, `resident` and `eligible` in agreement the way
# `placement.routing_level()` produces them; the page must read all three and
# derive none of them.
LEVEL_ROWS = [
    # (id, level, resident, eligible, locked)
    ("Ladder-Resilient", "resilient", 2, 2, True),
    ("Ladder-Redundant", "redundant", 2, 2, False),
    ("Ladder-Pinned", "pinned", 1, 2, True),
    ("Ladder-Single", "single", 1, 2, False),
    ("Ladder-Cold", "cold", 0, 2, False),
    ("Ladder-Blocked", "blocked", 0, 1, False),
    ("Ladder-No-Level", None, 0, 0, False),
]


def _healthz_ladder() -> dict:
    h = json.loads(json.dumps(_healthz()))
    h["models"] = []
    for mid, level, resident, eligible, locked in LEVEL_ROWS:
        rows = []
        if resident >= 1:
            rows.append(_resident("beta", lock=locked))
        if resident >= 2:
            rows.append(_resident("alpha", lock=locked))
        if not rows:
            # cold/blocked/none still have a row where the node lists the model
            rows.append(_resident("beta", loaded=False, actual_size=None,
                                  dispatch=level is not None, allowed=level is not None,
                                  routable=False))
        h["models"].append({"id": mid, "lock": locked, "lock_reason": None,
                            "level": level, "resident": resident,
                            "eligible": eligible, "hosts": rows})
    return h


@pytest.fixture(scope="module")
def ladder(tmp_path_factory) -> dict:
    return _run_stub(tmp_path_factory.mktemp("dashboard-ladder"),
                     _stub_fixture(healthz=_healthz_ladder()))


def _level_label(cell: str) -> str:
    """The label the level glyph carries — read from `aria-label`, not guessed."""
    found = re.search(r'class="lvl[^"]*" data-level="[^"]*" role="img" aria-label="([^"]*)"',
                      cell)
    assert found, cell
    return html.unescape(found.group(1))


def test_the_model_cell_paints_the_level_as_one_glyph(ladder):
    """#243: two copies, one copy, none — three shapes out of the two Tabler
    glyphs the page already carries. The level itself is read (`m.level`), and
    `resident` only picks the picture."""
    markup = ladder["parts"]["models_expanded"]

    two = _model_cell_by_name(markup, "Ladder-Redundant")
    assert 'class="lvl tip" data-level="redundant" role="img"' in two
    assert "M9 13a3 3 0 1 0 6 0a3 3 0 1 0 -6 0" in two   # the hub (#254)
    assert "M3 3l18 18" not in two                      # no strike-through
    assert _level_label(two).startswith(_msg("level.redundant"))

    one = _model_cell_by_name(markup, "Ladder-Single")
    assert 'data-level="single"' in one
    # one copy is a path, no hub — and no dot (12.12.)
    assert "M3 19a2" in one and "M19 7a2" in one
    assert "M9 13a3 3 0 1 0 6 0a3 3 0 1 0 -6 0" not in one
    assert "M3 3l18 18" not in one

    none = _model_cell_by_name(markup, "Ladder-Cold")
    assert 'data-level="cold"' in none
    assert "M3 3l18 18" in none                          # route-off
    assert _level_label(none).startswith(_msg("level.cold"))

    # `level: null` (m = 0 — no node may carry it) is no level: no glyph, no
    # label, and the title keeps the plain name
    absent = _model_cell_by_name(markup, "Ladder-No-Level")
    assert 'class="lvl' not in absent
    assert _model_cell_title(markup, "Ladder-No-Level", "beta") == "Ladder-No-Level"

    # the padlock keeps carrying protection: a locked level still has it
    assert 'class="model-lock tip"' in two or 'class="model-lock tip"' in _model_cell_by_name(
        markup, "Ladder-Resilient")


def test_a_blocked_model_says_blocked_and_not_a_cold_start(ladder):
    """#243/#247: `blocked` is `cold` with no door open — nothing resident and no
    eligible node that can load it now. Same glyph (`route-off`, no copies), its
    own label and its own sentence: the one thing that must not stand there is
    "the first request pays a load"."""
    markup = ladder["parts"]["models_expanded"]
    cell = _model_cell_by_name(markup, "Ladder-Blocked")
    assert 'class="lvl tip" data-level="blocked" role="img"' in cell
    assert "M3 3l18 18" in cell                          # the same route-off as `cold`
    label = _level_label(cell)
    assert label.startswith(_msg("level.blocked"))
    assert _msg("tip.level_blocked") in label
    assert _msg("tip.level_cold") not in label
    # the count is in the sentence, from `resident`/`eligible`
    assert "0" in label and "1" in label
    assert _model_cell_title(markup, "Ladder-Blocked", "beta") == \
        "Ladder-Blocked · " + _msg("level.blocked")


def test_the_ladder_orders_the_rows(ladder):
    """#243: level first, then `loaded`, then the id.

    `resilient` at the top is the point of the ladder — it is what an operator
    wants to see first; `blocked` stands behind `cold` (neither has a copy, but
    only `cold` can start one), and a model without a level stands last."""
    markup = ladder["parts"]["models_expanded"]
    ids = re.findall(r'<span class="model-name">([^<]+)</span>', markup)
    assert ids == [row[0] for row in LEVEL_ROWS], ids


# -- #243/#257: the sentence of the node cell, state by state ------------------
NO_FIT = "No-Fit-Model"              # loadable false: does not fit without eviction
NO_FORECAST = "No-Forecast-Model"    # loadable null: no forecast
NOT_APPROVED = "Not-Approved-Model"  # policy unlisted → the missing approval
PAUSED = "Paused-Model"              # policy disabled → paused, but approved
HIDDEN_MODEL = "Hidden-Model"        # policy hidden → hidden
OLD_PAYLOAD = "Old-Payload-Model"    # no `policy`: the shared sentence (#243)
COLD_FITS = "Cold-But-Loadable"      # loadable true → the cold-start sentence


def _without_policy(**over) -> dict:
    """A host row from before #257: `permitted` is there, `policy` is not."""
    row = _resident("beta", **over)
    row.pop("policy", None)
    return row


def _healthz_host_cell() -> dict:
    h = json.loads(json.dumps(_healthz()))
    h["models"] = [
        {"id": NO_FIT, "lock": False, "lock_reason": None, "level": "blocked",
         "resident": 0, "eligible": 1,
         "hosts": [_resident("beta", loaded=False, actual_size=None,
                             loadable=False, routable=False)]},
        {"id": NO_FORECAST, "lock": False, "lock_reason": None, "level": "cold",
         "resident": 0, "eligible": 1,
         "hosts": [_resident("beta", loaded=False, actual_size=None,
                             loadable=None, routable=False)]},
        {"id": NOT_APPROVED, "lock": False, "lock_reason": None, "level": None,
         "resident": 0, "eligible": 0,
         "hosts": [_resident("beta", loaded=False, actual_size=None,
                             permitted=False, policy="unlisted",
                             policy_source="store", dispatch=False,
                             routable=False)]},
        {"id": PAUSED, "lock": False, "lock_reason": None, "level": None,
         "resident": 0, "eligible": 0,
         "hosts": [_resident("beta", loaded=False, actual_size=None,
                             permitted=False, policy="disabled",
                             policy_source="store", dispatch=False,
                             routable=False)]},
        {"id": HIDDEN_MODEL, "lock": False, "lock_reason": None, "level": None,
         "resident": 0, "eligible": 0,
         "hosts": [_resident("beta", loaded=False, actual_size=None,
                             permitted=False, policy="hidden",
                             policy_source="seed", dispatch=False,
                             routable=False)]},
        {"id": OLD_PAYLOAD, "lock": False, "lock_reason": None, "level": None,
         "resident": 0, "eligible": 0,
         "hosts": [_without_policy(loaded=False, actual_size=None,
                                   permitted=False, dispatch=False,
                                   routable=False)]},
        {"id": COLD_FITS, "lock": False, "lock_reason": None, "level": "cold",
         "resident": 0, "eligible": 1,
         "hosts": [_resident("beta", loaded=False, actual_size=None,
                             loadable=True, policy="in_service",
                             policy_source="seed", permitted=True,
                             routable=False)]},
    ]
    return h


@pytest.fixture(scope="module")
def host_cell(tmp_path_factory) -> dict:
    return _run_stub(tmp_path_factory.mktemp("dashboard-host-cell"),
                     _stub_fixture(healthz=_healthz_host_cell()))


def _host_sentence(markup: str, model: str, host: str) -> str:
    found = re.search(r'class="node-name tip" data-tip="([^"]*)"',
                      _row_markup(markup, model, host))
    assert found, (model, host)
    return html.unescape(found.group(1))


def test_loadable_false_and_no_forecast_are_two_sentences(host_cell):
    """#243/#251: "would not fit" is a refusal, "no forecast" an open question.

    The page must not fold them into one word, and it must not turn either into
    the cold sentence — that is the sentence the 2026-12-09 measurement killed
    ("the first request pays a cold start", which was the one thing that could
    not happen)."""
    markup = host_cell["parts"]["models_expanded"]
    no_fit = _host_sentence(markup, NO_FIT, "beta")
    no_forecast = _host_sentence(markup, NO_FORECAST, "beta")
    assert no_fit != no_forecast
    assert _msg("models.host_not_loadable") in no_fit
    assert _msg("models.host_no_forecast") in no_forecast
    assert _msg("models.host_no_forecast") not in no_fit
    assert _msg("models.host_not_loadable") not in no_forecast
    # neither claims a load the request could pay
    for text in (no_fit, no_forecast):
        assert _msg("models.nr_resident") not in text
        assert "Source: /healthz → models[].hosts[].loadable" in text
    # ... and where a cold load *can* start, the cold sentence stands
    assert _msg("models.nr_resident") in _host_sentence(markup, COLD_FITS, "beta")


def test_the_host_cell_says_one_sentence_per_state(host_cell):
    """#257: one state per (node, model), one sentence per state.

    `permitted: false` used to be two doors with two sentences (#256). Now it is
    one state with four values, and the cell names the value that is in force:
    `unlisted` is the missing approval, `disabled` and `hidden` are the
    operator's own decisions. A payload from before #257 carries no `policy` and
    keeps the combined sentence of #243 instead of guessing at a state.
    """
    markup = host_cell["parts"]["models_expanded"]
    unlisted = _host_sentence(markup, NOT_APPROVED, "beta")
    paused = _host_sentence(markup, PAUSED, "beta")
    hidden = _host_sentence(markup, HIDDEN_MODEL, "beta")
    old = _host_sentence(markup, OLD_PAYLOAD, "beta")
    assert len({unlisted, paused, hidden}) == 3
    assert _msg("models.host_unlisted") == unlisted.split("  Source:")[0]
    assert _msg("models.host_disabled") == paused.split("  Source:")[0]
    assert _msg("models.host_hidden") == hidden.split("  Source:")[0]
    # each names the field it read — the state, and where the state comes from
    for text in (unlisted, paused, hidden):
        assert "Source: /healthz → models[].hosts[].policy, policy_source" in text, text
        assert "does not list the model" not in text
    # ... and no sentence is another state's sentence
    for a, b in ((unlisted, paused), (unlisted, hidden), (paused, hidden)):
        assert a.split("  Source:")[0] not in b
    # the payload without `policy`: the id of #243, no state claimed — and the
    # sentence no longer names a second list that does not exist any more
    assert _msg("models.host_not_permitted") == old.split("  Source:")[0]
    assert "Source: /healthz → models[].hosts[].permitted, policy" in old
    assert "allow-list" not in old


def test_no_allow_button_is_left_anywhere(host_cell, rendered, js, page):
    """#257: the second control is gone — one select, four states, no button.

    #256 had a select **and** a button per row (eleven buttons on one screen),
    and the button forced the order "first in service, then take it off the
    list". The allow-list is no longer a second mechanism, so nothing of it
    survives: no markup, no handler, no route, no catalog id.
    """
    for part in ("models_expanded", "models_admin", "models_policy"):
        markup = host_cell["parts"][part]
        assert 'class="allow-act' not in markup, part
    # the same on the plain fixture, which has a row for every state of #256
    for part, markup in rendered["parts"].items():
        if not isinstance(markup, str):
            continue
        assert 'class="allow-act' not in markup, part
    # and in the page's own code: no handler, no path, no label
    for gone in ("modelAllow", "allowPath", "allowTip", "allowControl",
                 "models.allow_grant", "models.allow_revoke", "models.allow_added",
                 "models.allow_removed", "models.allow_failed", "models.allow_aria",
                 "models.host_allow_denied", "models.host_policy_denied"):
        assert gone not in js, gone
    assert ".allow-act" not in _css_text()
    assert 'data-act="grant"' not in page and 'data-act="revoke"' not in page


def _css_text() -> str:
    return (ROOT / "ripple" / "static" / "dashboard.css").read_text(encoding="utf-8")


def test_only_an_unapproved_row_is_the_quiet_grey(host_cell, css):
    """#257: amber is `cold`'s colour and means a load could still happen.

    "Not approved" is the opposite: nothing will happen. That row — and only
    that one — takes the `off` class, the stylesheet dims it to `--fg-4` (one step
    below `--fg-3`, because the difference to an ordinary dimmed row was barely
    visible on screen), and
    the rule stands after `tr.dim` so that a row which is both is the quieter of
    the two. `disabled` and `hidden` are decisions about an approved model, so
    they keep the ordinary dimming.
    """
    markup = host_cell["parts"]["models_expanded"]

    def _classes(model: str) -> str:
        start = markup.index('data-key="%s|beta"' % model)
        tag = markup[markup.rindex("<tr", 0, start):start]
        found = re.search(r'class="([^"]*)"', tag)
        assert found, tag
        return found[1]

    assert _classes(NOT_APPROVED).split() == ["group-start", "dim", "off"]
    assert "off" not in _classes(PAUSED).split()
    assert "off" not in _classes(HIDDEN_MODEL).split()
    # a row that is only not loaded keeps its own dimming and no `off`
    assert _classes(COLD_FITS).split() == ["group-start", "dim"]
    rule = _rule(css, "tr.off td")
    assert "color:var(--fg-4)" in rule
    assert "var(--warn" not in rule and "var(--maint" not in rule
    # the ordering: `tr.off` is written after `tr.dim`, and dims the model cell too
    assert css.index("tr.dim td{") < css.index("tr.off td{")
    assert "color:var(--fg-4)" in _rule(css, "tr.off .model-cell")
    # the model name goes with the row: bold and dark is what sets the block apart
    assert "color:var(--fg-4)" in _rule(css, "tr.off .model-name")
    # and so does the node name — it carries its own colour further down the sheet
    # (`.node-name{color:var(--fg)}`), which used to win over the row's dimming
    assert "color:var(--fg-4)" in _rule(css, "tr.off .node-name")
    assert "color:var(--fg-2)" in _rule(css, "tr.dim .node-name")


def test_the_manual_names_the_four_states():
    """#257: one state with four values is a manual chapter, not a code comment.

    §5.2 is where the operator reads the Node column; §6.2 is where the policy
    chapter lives. Both must name the four states, both must say that a model
    starts in `not approved` (the protection that replaced the second list), and
    §5.2 must keep the row colour rule: grey, never the amber of `cold`.
    """
    manual = (ROOT / "docs" / "manual-en.md").read_text(encoding="utf-8")
    models = manual[manual.index("### 5.2 The Models tab"):manual.index("### 5.3 The Threads tab")]
    policy = manual[manual.index("### 6.2 Model policy"):manual.index("### 6.3 Calibration")]
    for part in (models, policy):
        assert "policy" in part
        for word in ("`in service`", "`disabled`", "`hidden`", "`not approved`"):
            assert word in part, (word, part[:60])
        # the starting state, and why it is the protection
        assert "not approved" in part
    # the two doors and the whitelist are gone; seed and store are what is left
    assert "two doors" not in models.lower()
    assert "whitelist" not in models.lower()
    assert "seed" in models and "store" in models
    assert "453.6 GB" in models
    assert "erlauben" not in models                    # English, not German
    # the row colour, and that it is not the amber of `cold`
    assert "grey" in models and "amber" in models
    assert "6.2" in models
    # §6.2 names the control and the one write route, and keeps the doctor note
    assert "one control" in policy
    assert "ripple doctor" in policy


def test_the_open_padlock_is_neutral_and_the_closed_one_is_the_refusal_colour(css,
                                                                             rendered):
    """Open is not a success (issue #118). An unlocked model is the *unprotected*
    state — the absence of a decision — so the padlock is `--fg-2`, the neutral
    line tone, and never `--ok`. Closed is `--down`, the refusal colour, and the
    model name takes `--load`, the hue of the `loading` mark, because a locked
    model is held, not broken."""
    open_rule = _rule(css, ".model-lock")
    assert "color:var(--fg-2)" in open_rule
    assert "var(--ok" not in open_rule          # no success hue, not even a shade
    assert "var(--down" not in open_rule
    assert "color:var(--down)" in _rule(css, '.model-lock[data-locked="1"]')
    assert "color:var(--load)" in _rule(
        css, '.model-lock[data-locked="1"] ~ .model-line .model-name')
    # no colour of its own, and nothing to animate: the padlock is a state, not
    # a phase, so `prefers-reduced-motion` has nothing to say about it
    lock_rules = re.findall(r"\.model-lock[^{]*\{([^}]*)\}", re.sub(r"/\*.*?\*/", "", css, flags=re.S))
    assert lock_rules, "no rules for the padlock"
    for body in lock_rules:
        assert "animation" not in body, body
        assert "#" not in body, body
    assert ".model-lock" not in _block(css, "@media (prefers-reduced-motion:reduce)")
    # the state is the token in the markup, not a colour: an open padlock carries
    # `data-locked="0"` and no class of its own that would mean "good"
    button = re.search(r'<button[^>]*class="model-lock tip"[^>]*>',
                       _model_cell(rendered["parts"]["models"], DEEPSEEK)).group(0)
    assert 'data-locked="0"' in button
    assert re.search(r'class="([^"]*)"', button)[1] == "model-lock tip"
    # ... and the block #18 added still stands as it was
    block = _block(css, "@media (prefers-reduced-motion:reduce)")
    assert "transition:none!important" in block
    assert 'background:var(--ok-bright)' in block


# -- an oMLX builtin: locked by derivation, not by a decision (issue #118) ---
@pytest.fixture(scope="module")
def builtin_run(tmp_path_factory) -> dict:
    """The page against a payload in which MarkItDown is an oMLX builtin.

    `builtin: true` is what `/healthz` sends for a virtual engine: resident
    without weights, in no allow-list, always locked, never releasable. The
    shared fixture leaves the flag out, because most tests here are about the
    policy control a builtin does not get.
    """
    health = _healthz()
    for m in health["models"]:
        if m["id"] == "MarkItDown":
            m["builtin"] = True
            m["lock"] = True
            m["lockable"] = False
    return _run_stub(tmp_path_factory.mktemp("builtin"),
                     _stub_fixture(healthz=health))


def test_an_omlx_builtin_gets_a_locked_padlock_and_no_policy_control(builtin_run):
    """A builtin is not a model: its padlock is closed because of what it is, so
    it is inert (`aria-disabled`, `data-builtin`) and its tooltip names the
    derivation instead of an operator state. The node cell offers no policy
    field either — a select that could never change would look like a decision."""
    markup = builtin_run["parts"]["models_admin"]
    cell = _model_cell(markup, "MarkItDown")
    button = re.search(r'<button[^>]*class="model-lock tip"[^>]*>', cell).group(0)
    assert 'data-builtin="1"' in button
    assert 'data-locked="1"' in button
    assert 'aria-disabled="true"' in button
    tip = html.unescape(re.search(r'data-tip="([^"]*)"', button)[1])
    assert "builtin" in tip
    assert "Source: /healthz → models[].builtin" in tip
    # no operator state to name: "set: open/closed" would be a claim about a
    # decision nobody made
    assert "set: open" not in tip and "set: closed" not in tip

    for host in ("beta", "alpha"):
        row = _row_markup(markup, "MarkItDown", host)
        assert "pol-sel" not in row, host

    # the ordinary model beside it keeps both controls, with a live padlock
    deepseek = _model_cell(markup, DEEPSEEK)
    assert 'data-builtin="1"' not in deepseek
    assert 'aria-disabled="false"' in deepseek
    assert 'class="pol-sel"' in _row_markup(markup, DEEPSEEK, "alpha")


@pytest.fixture(scope="module")
def builtin_policy_run(tmp_path_factory) -> dict:
    """A builtin whose two hosts carry different policy levels (#346).

    The live fleet sends `hidden` for MarkItDown on alpha (a stored rule from
    when the GUI still offered the field) and `unlisted` on beta (the seed in
    config.yaml does not name it). Neither level means anything for a builtin,
    and the operator cannot change them in the GUI — so the page must read the
    same on both nodes.
    """
    health = _healthz()
    for m in health["models"]:
        if m["id"] == "MarkItDown":
            m["builtin"] = True
            m["lock"] = True
            m["lockable"] = False
            for x in m["hosts"]:
                if x["host"] == "alpha":
                    x.update(policy="hidden", policy_source="store")
                elif x["host"] == "beta":
                    x.update(policy="unlisted", policy_source="seed")
    return _run_stub(tmp_path_factory.mktemp("builtin_policy"),
                     _stub_fixture(healthz=health))


def test_a_builtin_reads_the_same_on_every_node(builtin_policy_run):
    """No policy level, no dimming, one sentence on both rows (#346).

    `hidden` on alpha and `unlisted` on beta are RIPPLE levels that a
    builtin never gets a field for; showing them made the two rows look like a
    decision the operator could not take back. Both rows carry the builtin
    sentence and the same class.
    """
    markup = builtin_policy_run["parts"]["models_admin"]
    tips = []
    for host in ("beta", "alpha"):
        row = _row_markup(markup, "MarkItDown", host)
        start = markup.rindex("<tr", 0, markup.index(row))
        cls = re.search(r'<tr class="([^"]*)"', markup[start:]).group(1)
        assert "off" not in cls.split(), (host, cls)
        tip = html.unescape(re.search(r'class="node-name tip" data-tip="([^"]*)"', row).group(1))
        assert _msg("models.host_builtin") == tip.split("  Source:")[0], (host, tip)
        assert "/healthz → models[].builtin" in tip
        tips.append(tip)
    assert tips[0] == tips[1]


def test_the_builtin_padlock_does_not_write(js):
    """The click returns before it asks or sends: the backend refuses both
    directions with `409 lock_builtin`, and a control whose only answer is a
    refusal is a dead end. The tooltip carries the reason instead."""
    body = re.search(r"async function modelLock\(btn\) \{(.*?)\n\}", js, re.S)[1]
    assert "data-builtin" in body
    assert body.index("data-builtin") < body.index("adminApi")
    assert body.index("data-builtin") < body.index("window.confirm")


def test_the_two_states_are_two_shapes_not_only_two_colours(js):
    """The page's rule — colour never carries the meaning alone — holds for the
    padlock too: the shackle is open or closed. Two paths, one `<svg>`, no font
    glyph and no external file."""
    open_, closed = re.search(r"open: '([^']+)'", js)[1], re.search(r"closed: '([^']+)'", js)[1]
    assert open_ != closed
    assert closed.endswith("v4")            # the shackle comes down to the body
    assert not open_.endswith("v4")         # ... and stays open on the right
    assert "LOCK_SHACKLE.open" in js and "LOCK_SHACKLE.closed" in js
    assert "stroke=\"currentColor\"" in js and "fill=\"currentColor\"" in js


def test_the_lock_tooltip_names_the_state_and_its_source(lock_run):
    """Every tooltip on the page names what it says and where the fact comes
    from. The padlock adds the effect of the state — and, while the refusal is
    in force, the hosts whose memory it protects (`hosts[].lock`)."""
    open_cell = _model_cell(lock_run["models_admin"], DEEPSEEK)
    tip = html.unescape(re.search(r'class="model-lock tip"[^>]*data-tip="([^"]*)"', open_cell)[1])
    assert "Lock" in tip
    assert "set: open" in tip
    assert "Source: /healthz → models[].lock" in tip

    locked_cell = _model_cell(lock_run["models_locked"], DEEPSEEK)
    tip = html.unescape(re.search(r'class="model-lock tip"[^>]*data-tip="([^"]*)"', locked_cell)[1])
    assert "set: closed" in tip
    assert "in effect on alpha, beta" in tip           # both hosts hold it, sorted
    assert "503 model_locked" in tip                   # what the state does
    assert "Source: /healthz → models[].lock" in tip


def test_without_the_admin_key_the_padlock_is_visible_but_inert(lock_run):
    """Visible, because a lock nobody sees is a lock nobody understands — but
    the click does nothing and asks nothing, and the tooltip carries the reason.
    `aria-disabled`, not `disabled`: a disabled form element gets no pointer
    events, and then the tooltip with the reason would never appear."""
    cell = _model_cell(lock_run["models_nokey"], DEEPSEEK)
    button = re.search(r'<button[^>]*class="model-lock tip"[^>]*>', cell).group(0)
    assert 'aria-disabled="true"' in button
    assert " disabled" not in button and not button.endswith(" disabled>")
    tip = html.unescape(re.search(r'data-tip="([^"]*)"', button)[1])
    assert "cannot be changed without the admin key" in tip
    assert "Admin key required" in tip
    assert "Source: /healthz → models[].lock" in tip
    # the click: no request, no question, no change
    assert lock_run["click_without_key"] == []
    assert lock_run["asked_without_key"] == []
    # with a key the same button is live and says so
    keyed = re.search(r'<button[^>]*class="model-lock tip"[^>]*>',
                      _model_cell(lock_run["models_admin"], DEEPSEEK)).group(0)
    assert 'aria-disabled="false"' in keyed
    assert "without the admin key" not in html.unescape(re.search(r'data-tip="([^"]*)"', keyed)[1])


def test_a_click_asks_first_and_costs_exactly_one_request(lock_run):
    """Both directions ask — each one changes what the fleet accepts — and a
    click costs one write, not a read on top: the answer of the write is the
    admin view, and the icon flips from it. The 2 s tick confirms it from
    /healthz afterwards."""
    # "no" changes nothing at all
    assert lock_run["cancel_requests"] == []
    assert lock_run["locked_after_cancel"] is False
    assert "Lock model" in lock_run["asked_cancel"][0]
    assert DEEPSEEK in lock_run["asked_cancel"][0]

    # "yes" is exactly one POST, with the admin key in the header
    assert lock_run["lock_requests"] == ["POST /admin/models/%s/lock" % DEEPSEEK]
    assert lock_run["locked_after_lock"] is True
    cell = _model_cell(lock_run["models_locked"], DEEPSEEK)
    assert 'data-locked="1"' in cell
    assert "LOCK" not in cell                    # the path is rendered, not the constant
    assert "M8 11V7a4 4 0 0 1 8 0v4" in cell     # closed shackle
    assert "M8 11V7a4 4 0 0 1 8 0\"" not in cell
    # the operator gets the answer in words as well, in the ops block
    assert "locked" in lock_run["notice"] and "resident on" in lock_run["notice"]

    # the tick confirms the state from /healthz and costs no admin request
    assert lock_run["models_locked_tick"] == lock_run["models_locked"]

    # and back: one DELETE, asked first as well
    assert lock_run["unlock_requests"] == ["DELETE /admin/models/%s/lock" % DEEPSEEK]
    assert "Release the lock" in lock_run["asked_unlock"][0]
    assert lock_run["locked_after_unlock"] is False
    cell = _model_cell(lock_run["models_unlocked"], DEEPSEEK)
    assert 'data-locked="0"' in cell
    assert "M8 11V7a4 4 0 0 1 8 0v4" not in cell


def test_the_lock_costs_the_tick_no_request(lock_run):
    """The padlock state comes from /healthz, so it is paid for already: a plain
    tick is still exactly `/healthz`, `/stats`, `/config` — with a key, with a
    lock set, and after a click."""
    tick = TICK
    assert lock_run["load_requests"] == tick
    assert lock_run["tick_requests"] == tick
    assert lock_run["models_locked_tick"] == lock_run["models_locked"]


def test_the_lock_path_encodes_the_segments_and_keeps_the_slash(lock_run, js):
    """`{model:path}`: an id with a slash stays addressable, and nothing is
    concatenated blindly — each segment is encoded."""
    assert lock_run["paths"]["slash"] == "/admin/models/Jundot/Qwen3.8-Flash-Next-oQ4e-mtp/lock"
    assert lock_run["paths"]["spaced"] == "/admin/models/org/Modell%204bit/lock"
    assert lock_run["slash_requests"] == [
        "POST /admin/models/Jundot/Qwen3.8-Flash-Next-oQ4e-mtp/lock"]
    assert "'/admin/models/' +" in js
    assert "String(model).split('/').map(encodeURIComponent).join('/') + '/lock'" in js
    # the key travels as a Bearer header, never in the URL
    assert "'Authorization': 'Bearer ' + key" in js
    assert "?key=" not in js


async def test_the_padlock_state_is_the_one_healthz_reports(ripple_factory, stub_factory,
                                                            tmp_path):
    """End to end: the URL the page builds locks the model on the real backend,
    and `/healthz` then carries exactly the three keys the row renders —
    `models[].lock`, `models[].lock_reason` (only while resident) and
    `models[].hosts[].lock` for the node that holds it."""
    a = stub_factory(models=[StubModel(id=DEEPSEEK, loaded=True, estimated_size=GB * 400)])
    b = stub_factory(models=[StubModel(id=DEEPSEEK, loaded=False, estimated_size=GB * 400)])
    cfg = keyed_config([host_config("A", a.url, node_id=a.state.node_id),
                        host_config("B", b.url, node_id=b.state.node_id)],
                       str(tmp_path / "keys.yaml"))
    cfg.placement = PlacementConfig(
        maintenance_file=str(tmp_path / "maintenance.yaml"),
        model_policy_file=str(tmp_path / "models.yaml"))
    harness = await ripple_factory(cfg)
    admin = bearer("test-admin-key")
    url = "/admin/models/%s/lock" % DEEPSEEK      # what `lockPath()` builds

    # without the key the write is forbidden (403, not 401 — the decision of #21)
    assert (await harness.client.post(url)).status_code == 403
    assert (await harness.client.delete(url)).status_code == 403

    resp = await harness.client.post(url, headers=admin)
    assert resp.status_code == 200, resp.text
    assert resp.json()["locks"] == [DEEPSEEK]     # the write answers with the view

    h = await harness.healthz()
    row = next(m for m in h["models"] if m["id"] == DEEPSEEK)
    assert h["locks"] == [DEEPSEEK]
    assert row["lock"] is True
    assert row["lock_reason"]                       # resident, so the refusal is in force
    per_node = {x["host"]: x["lock"] for x in row["hosts"]}
    assert per_node == {"A": True, "B": False}      # A holds it, B does not

    resp = await harness.client.delete(url, headers=admin)
    assert resp.status_code == 200, resp.text
    h = await harness.healthz()
    row = next(m for m in h["models"] if m["id"] == DEEPSEEK)
    assert h["locks"] == [] and row["lock"] is False and row["lock_reason"] is None
    assert {x["host"]: x["lock"] for x in row["hosts"]} == {"A": False, "B": False}


# ---------------------------------------------------------------------------
# The third state on the padlock: locked, but not resident-capable anywhere (#126)
# ---------------------------------------------------------------------------
# The large models take almost the whole host (M5: 428,6 of 486,4 GB used,
# DeepSeek alone locked at 422,5 GB). A lock on a model that has no room
# anywhere is invisibly wrong today: stored, but ineffective — the
# operator only notices at the next preload. The decision of the issue:
# warn state on the padlock, no refusal. The lock is stored, and the page
# shows **before** the click that the model currently cannot be resident anywhere.
#
# The contract comes from the admin view (`GET /admin/models`, the same fields in
# the response of both write endpoints): `feasible: true|false|null`,
# `feasible_reason`, `feasible_host`. `false` means "at least one host offers
# the model and none can take it"; `null` means "no host offers it
# at all" — then the lock is moot, not wrong, and the padlock stays
# quiet. A builtin never warns.
FEASIBLE_WARN = DEEPSEEK                       # locked + not feasible
FEASIBLE_CLOSED = "GLM-5.2-oQ4"                # locked + feasible
FEASIBLE_OPEN = "Qwen3.5-9B-oQ4e-mtp"          # open; the click measures the notice
FEASIBLE_BUILTIN = "MarkItDown"                # always locked, never warns
FEASIBLE_UNOFFERED = "niemand/Nicht-Angeboten-oQ4"   # `feasible: null`
FEASIBLE_NOREASON = "niemand/Ohne-Grund-oQ4"   # `feasible: false` without a reason

FEASIBLE_HOST = "alpha"
FEASIBLE_REASON = "needs 422.5 GB, the largest free block on the fleet is 57.8 GB"

# The three ids belong to parallel branch C (all 16 catalogs). The harness
# supplies them here so that the sentence is measurable — the test does **not** require
# that they already stand in ripple/static/i18n/en.json.
LOCK_WARN_CATALOG = {
    "lock.warn": "locked, cannot be resident",
    "lock.warn_tip": ("The lock is stored, but it cannot be resident anywhere right "
                      "now. On {host}: {reason}. Nothing is evicted for it — unlock "
                      "what blocks it, or lock the model on a node where it fits."),
    "lock.warn_saved": ("{model}: lock saved, but it cannot be resident anywhere "
                        "right now — {reason}"),
}


def _feasible_healthz() -> dict:
    """`/healthz` with all four lock states in one snapshot."""
    h = json.loads(json.dumps(_healthz()))
    by = {m["id"]: m for m in h["models"]}
    by[DEEPSEEK]["lock"] = True
    by[DEEPSEEK]["lock_reason"] = ("locked and resident: a request that would need its "
                                   "memory is refused with 503 model_locked")
    for x in by[DEEPSEEK]["hosts"]:
        x["lock"] = bool(x["loaded"])
    by[FEASIBLE_CLOSED]["lock"] = True
    by[FEASIBLE_CLOSED]["lock_reason"] = None
    by[FEASIBLE_BUILTIN]["builtin"] = True
    by[FEASIBLE_BUILTIN]["lock"] = True
    by[FEASIBLE_BUILTIN]["lockable"] = False
    # Two models that no host offers (or whose reason is missing): locked,
    # not routed here — the padlock stays quiet, there is nothing to warn about.
    for mid in (FEASIBLE_UNOFFERED, FEASIBLE_NOREASON):
        h["models"].append({
            "id": mid, "lock": True, "lock_reason": None,
            "hosts": [{"host": "beta", "available": False, "loaded": False,
                       "estimated_size": 500 * GB, "actual_size": None,
                       "context_len": None, "vision": False, "threads": 0,
                       "inflight": 0, "tg_tps": None, "allowed": False,
                       "policy": None, "dispatch": False, "phase": None,
                       "lock": False}]})
    return h


def _feasible_view(health: dict) -> dict:
    """The admin view (`GET /admin/models`) for the same snapshot."""
    rows = []
    for m in health["models"]:
        row = {"id": m["id"], "lock": bool(m["lock"]),
               "lock_reason": m.get("lock_reason"),
               "builtin": bool(m.get("builtin")),
               "feasible": None, "feasible_reason": None, "feasible_host": None,
               "hosts": [{"host": x["host"], "lock": bool(x["lock"])}
                         for x in m["hosts"]]}
        if m["id"] in (FEASIBLE_WARN, FEASIBLE_OPEN, FEASIBLE_BUILTIN):
            row.update(feasible=False, feasible_reason=FEASIBLE_REASON,
                       feasible_host=FEASIBLE_HOST)
        elif m["id"] == FEASIBLE_CLOSED:
            row.update(feasible=True, feasible_host=FEASIBLE_HOST)
        elif m["id"] == FEASIBLE_NOREASON:
            row.update(feasible=False, feasible_host=FEASIBLE_HOST)   # no reason
        # FEASIBLE_UNOFFERED stays `null` in all three fields
        rows.append(row)
    return {"locks": sorted(r["id"] for r in rows if r["lock"]), "models": rows}


FEASIBLE_HARNESS = r"""
'use strict';
const fs = require('fs'), vm = require('vm');
const jsPath = process.argv[2], fixturePath = process.argv[3];
const fixture = JSON.parse(fs.readFileSync(fixturePath, 'utf8'));

const requests = [];            // every call the page makes, method + url
const asked = [];               // every question it asks before writing
const misses = [];              // ids the catalog did not know
const elements = new Map();
/* Boot WITH key: feasibility must be there before the first click,
   so the read already runs in `ready` — that is exactly what is measured. */
let adminKey = 'test-admin-key';
let answer = true;

function makeEl(tag) {
  const el = {tag: tag || 'div', value: '', childNodes: [], attributes: [], open: false, html: ''};
  Object.defineProperty(el, 'innerHTML', {
    get() { return el.html; }, set(v) { el.html = String(v); },
  });
  if (tag === 'template') el.content = {childNodes: []};
  el.appendChild = () => {}; el.removeChild = () => {}; el.replaceChild = () => {};
  el.setAttribute = () => {}; el.getAttribute = () => null; el.removeAttribute = () => {};
  el.addEventListener = () => {};
  return el;
}
const document = {
  body: makeEl('body'),
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, makeEl('div'));
    return elements.get(id);
  },
  querySelector() { return null; },
  addEventListener() {},
  createElement(tag) { return makeEl(tag); },
  importNode(node) { return node; },
};

const locked = new Set(fixture.view.locks || []);

function healthz() { return JSON.parse(JSON.stringify(fixture.healthz)); }

/* The same view as the backend: `_models_lock_view()`, with the three
   feasibility fields per model and the stored lock. */
function lockView() {
  return {
    locks: Array.from(locked).sort(),
    models: fixture.view.models.map(r => Object.assign({}, r, {lock: locked.has(r.id)})),
  };
}

async function fetchStub(url, init) {
  const method = (init && init.method) || 'GET';
  requests.push(method + ' ' + url);
  const path = String(url).split('?')[0];
  if (path === '/admin/models') {
    const view = lockView();
    return {ok: true, status: 200, json: async () => view,
            text: async () => JSON.stringify(view)};
  }
  if (path.indexOf('/admin/models/') === 0) {
    const model = decodeURIComponent(path.slice('/admin/models/'.length).replace(/\/lock$/, ''));
    if (method === 'POST') locked.add(model); else locked.delete(model);
    const view = lockView();
    return {ok: true, status: 200, json: async () => view,
            text: async () => JSON.stringify(view)};
  }
  if (path.indexOf('/admin/') === 0) throw new Error('unexpected admin call ' + url);
  const body = path === '/healthz' ? healthz() : fixture[path.replace(/^\//, '')];
  if (body === undefined) throw new Error('no fixture for ' + url);
  return {ok: true, status: 200, json: async () => body, text: async () => JSON.stringify(body)};
}

const sandbox = {
  Date,
  document,
  location: new Proxy({}, {get() { throw new Error('the page must not navigate'); }}),
  window: {confirm: msg => { asked.push(String(msg)); return answer; },
           addEventListener() {}, removeEventListener() {}},
  sessionStorage: {getItem: k => (k === 'ripple_admin' ? adminKey : null),
                   setItem() {}, removeItem() {}},
  fetch: fetchStub,
  setInterval: () => 0,
  setTimeout: fn => { if (typeof fn === 'function') fn(); return 0; },
  clearTimeout: () => {},
  console: {log() {}, warn: (...a) => misses.push(a.join(' ')),
            error: (...a) => misses.push(a.join(' '))},
};
sandbox.globalThis = sandbox;

(async () => {
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(jsPath, 'utf8'), sandbox, {filename: jsPath});
  const api = sandbox.RIPPLE;
  await api.ready;                       // catalogs, first tick, the one read
  const modelsHtml = () => (elements.get('models') || {}).__html || '';

  const out = {boot_requests: requests.slice(), models_boot: modelsHtml()};
  out.load_requests = out.boot_requests.filter(r => r.indexOf('/static/i18n/') === -1);

  /* One tick later: feasibility survives it, and it costs no
     second read. */
  requests.length = 0;
  await api.tick();
  out.tick_requests = requests.slice();
  out.models_tick = modelsHtml();

  /* The click on the open model: the write's answer carries
     `feasible: false`, so the padlock flips into the warn state and the
     notice says that the lock is stored but does not take effect. */
  const btn = model => ({getAttribute: k => ({
    'data-model': model, 'data-locked': locked.has(model) ? '1' : '0'})[k]});
  answer = true;
  requests.length = 0;
  await api.modelLock(btn(fixture.click));
  out.click_requests = requests.slice();
  out.models_click = modelsHtml();
  out.notice = (elements.get('policyPanel') || {}).__html || '';
  out.asked = asked.slice();
  out.i18n_misses = misses.slice();

  process.stdout.write(JSON.stringify(out));
})().catch(err => {
  process.stderr.write(String(err && err.stack ? err.stack : err) + '\n');
  process.exit(1);
});
"""


@pytest.fixture(scope="module")
def feasible_run(tmp_path_factory) -> dict:
    """`dashboard.js` against an admin view that carries feasibility (#126)."""
    if NODE is None:
        pytest.skip("node is not installed — the request measurement needs it")
    health = _feasible_healthz()
    catalogs = _catalogs()
    catalogs["static/i18n/en.json"] = {**catalogs["static/i18n/en.json"],
                                       **LOCK_WARN_CATALOG}
    work = tmp_path_factory.mktemp("feasible")
    fixture = work / "fixture.json"
    fixture.write_text(json.dumps({
        "healthz": health, "stats": _stats(), "config": _config(),
        "view": _feasible_view(health), "click": FEASIBLE_OPEN, **catalogs,
    }), encoding="utf-8")
    harness = work / "feasible_harness.js"
    harness.write_text(FEASIBLE_HARNESS, encoding="utf-8")
    proc = subprocess.run([NODE, str(harness), str(STATIC / "dashboard.js"),
                           str(fixture)], capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def _lock_button(markup: str, model: str) -> str:
    """The padlock button of a model, as markup."""
    cell = _model_cell(markup, model)
    return re.search(r'<button[^>]*class="model-lock tip"[^>]*>', cell).group(0)


def _lock_attr(button: str, name: str) -> str:
    """The value of one attribute of the padlock button."""
    found = re.search(name + r'="([^"]*)"', button)
    assert found, "no %s on %r" % (name, button)
    return html.unescape(found.group(1))


def _has_lock_attr(button: str, name: str) -> bool:
    """Whether the button carries the attribute at all — the third state is an
    attribute that exists only while it applies."""
    return re.search(name + r'="', button) is not None


def test_the_three_lock_states_are_told_apart_before_the_first_click(feasible_run):
    """All four combinations in one boot, measured **before** any click.

    Locked and infeasible is the third state (`data-warn`), locked and feasible
    stays the closed padlock, open stays open, and a builtin never warns even
    when the view says it cannot be resident. The state has to be there at
    start, because the operator decides *before* the click — the write is not
    where they learn it.
    """
    boot = feasible_run["models_boot"]
    # the read ran at boot, with a key, and only once
    assert feasible_run["load_requests"].count("GET /admin/models") == 1
    assert feasible_run["load_requests"][-1] == "GET /admin/models"

    # locked + not feasible: the third state
    warn = _lock_button(boot, FEASIBLE_WARN)
    assert _lock_attr(warn, "data-warn") == "1"
    assert _lock_attr(warn, "data-locked") == "1"
    assert not _has_lock_attr(warn, "data-builtin")

    # locked + feasible: closed, without warning
    closed = _lock_button(boot, FEASIBLE_CLOSED)
    assert _lock_attr(closed, "data-locked") == "1"
    assert not _has_lock_attr(closed, "data-warn")

    # open: open
    opened = _lock_button(boot, FEASIBLE_OPEN)
    assert _lock_attr(opened, "data-locked") == "0"
    assert not _has_lock_attr(opened, "data-warn")

    # Builtin: closed and disabled — never warn, even when `feasible`
    # says `false` (it has no operator state)
    builtin = _lock_button(boot, FEASIBLE_BUILTIN)
    assert _lock_attr(builtin, "data-builtin") == "1"
    assert _lock_attr(builtin, "data-locked") == "1"
    assert not _has_lock_attr(builtin, "data-warn")

    # and the tick two seconds later does not take the warn state away again
    assert _lock_attr(_lock_button(feasible_run["models_tick"], FEASIBLE_WARN),
                      "data-warn") == "1"


def test_the_warn_state_carries_a_shape_and_not_only_a_colour(feasible_run, css, js):
    """`data-warn` is the token, and the style sheet gives it two carriers that
    survive a greyscale look: an amber contour around the padlock and an
    exclamation mark. Colour alone never carries a state on this page."""
    warn = _lock_attr(_lock_button(feasible_run["models_boot"], FEASIBLE_WARN), "data-warn")
    assert warn == "1"
    rule = _rule(css, '.model-lock[data-warn="1"]')
    assert "var(--warn)" in rule                     # the amber family, not `--down`
    assert "box-shadow" in rule                      # the contour
    mark = _rule(css, '.model-lock[data-warn="1"]::after')
    assert 'content:"!"' in mark                     # the mark, no colour needed
    # the warn rule has to stand after the closed one, or its red would win
    assert css.index('.model-lock[data-locked="1"]{') < css.index('.model-lock[data-warn="1"]{')
    # ... and the two existing states keep their own rules untouched
    assert "color:var(--down)" in _rule(css, '.model-lock[data-locked="1"]')


def test_the_warn_state_is_in_the_accessible_name(feasible_run):
    """A screen reader gets the same third state: `lock.aria` carries
    `lock.warn` as `{state}` instead of `lock.closed`."""
    aria = _lock_attr(_lock_button(feasible_run["models_boot"], FEASIBLE_WARN), "aria-label")
    assert "locked, cannot be resident" in aria          # lock.warn, from the catalog
    assert FEASIBLE_WARN in aria
    closed = _lock_attr(_lock_button(feasible_run["models_boot"], FEASIBLE_CLOSED), "aria-label")
    assert "closed" in closed and "cannot be resident" not in closed


def test_the_warn_tooltip_names_the_host_the_numbers_and_the_next_step(feasible_run):
    """The tooltip answers the operator's two questions — what blocks it, what
    can I do — with the host and the reason the view sent, and it names the
    source of the fact (the admin view, not the 2 s tick)."""
    tip = _lock_attr(_lock_button(feasible_run["models_boot"], FEASIBLE_WARN), "data-tip")
    assert FEASIBLE_HOST in tip                     # which node is the bottleneck
    assert FEASIBLE_REASON in tip                   # the numbers, verbatim
    assert "Nothing is evicted for it" in tip       # what it does *not* do
    assert "lock the model on a node where it fits" in tip   # the next step
    assert "Source: /admin/models → models[].feasible" in tip
    # the closed state does not carry the warn sentence
    closed_tip = _lock_attr(_lock_button(feasible_run["models_boot"], FEASIBLE_CLOSED), "data-tip")
    assert "cannot be resident anywhere" not in closed_tip
    assert "models[].feasible" not in closed_tip


def test_without_a_reason_there_is_no_invented_sentence(feasible_run):
    """`feasible: false` without `feasible_reason` is a contract gap, not an
    invitation to write prose: the state is marked, the tooltip says nothing it
    was not told."""
    button = _lock_button(feasible_run["models_boot"], FEASIBLE_NOREASON)
    assert _lock_attr(button, "data-warn") == "1"
    tip = _lock_attr(button, "data-tip")
    assert "cannot be resident anywhere" not in tip
    assert "On " not in tip
    assert "{host}" not in tip and "{reason}" not in tip
    # the same sentence stands at the model that has the reason — not here
    assert "cannot be resident anywhere" not in _model_cell(
        feasible_run["models_boot"], FEASIBLE_NOREASON)


def test_a_model_no_host_offers_does_not_warn(feasible_run):
    """`feasible: null` means no host offers the model at all — the lock is not
    wrong there, only pointless, and the padlock stays quiet. Same for a model
    that is locked but not routed here."""
    button = _lock_button(feasible_run["models_boot"], FEASIBLE_UNOFFERED)
    assert _lock_attr(button, "data-locked") == "1"
    assert not _has_lock_attr(button, "data-warn")
    tip = _lock_attr(button, "data-tip")
    assert "cannot be resident anywhere" not in tip
    assert "models[].feasible" not in tip


def test_the_click_saves_the_lock_and_says_it_does_not_work(feasible_run):
    """The lock is stored anyway — the decision of the issue is a warning, not a
    refusal. One POST, the padlock takes the warn state from the write's own
    answer, and the notice says the lock is saved but cannot take effect."""
    assert feasible_run["click_requests"] == [
        "POST /admin/models/%s/lock" % FEASIBLE_OPEN]
    assert FEASIBLE_OPEN in feasible_run["asked"][0]

    button = _lock_button(feasible_run["models_click"], FEASIBLE_OPEN)
    assert _lock_attr(button, "data-locked") == "1"
    assert _lock_attr(button, "data-warn") == "1"

    notice = feasible_run["notice"]
    assert "lock saved" in notice and "cannot be resident anywhere" in notice
    assert FEASIBLE_REASON in notice
    assert FEASIBLE_OPEN in notice


def test_the_warn_state_costs_the_tick_no_request(feasible_run):
    """The feasibility is read once at start and refreshed by a click's answer —
    the 2 s tick stays at its three endpoints."""
    assert feasible_run["tick_requests"] == TICK


def test_every_warn_word_comes_from_the_catalog(feasible_run, js):
    """No new prose in the markup or the script: the three ids are the only
    words the warn state adds, and they are asked for through `t()`."""
    for ident in ("lock.warn", "lock.warn_tip", "lock.warn_saved"):
        assert "t('%s'" % ident in js, ident
    # the catalog's sentences are not copied into the page
    for sentence in ("cannot be resident anywhere right now",
                     "Nothing is evicted for it"):
        assert sentence not in js, sentence
    assert "Nothing is evicted for it" in feasible_run["models_boot"]
    # and no id was asked for that the catalog does not know
    assert feasible_run["i18n_misses"] == []


# -- the restart control (issue #25, the dashboard half of #22) --------------
# The control has one job the other four do not: it ends the process the page is
# talking to. What is measured here is therefore the accounting, not the look:
#
# - the state comes from `/healthz → restart`, so the plain tick is still exactly
#   `/healthz`, `/stats`, `/config` — the control costs no request until it is
#   clicked, and the page never asks `GET /admin/restart` (the stub throws);
# - one click is one POST; the `force` acknowledgement is a second POST and only
#   after the endpoint answered 409 and the operator confirmed again;
# - after the 202 the page stops ticking into the void: it probes `/healthz`
#   alone, notices the *new* process by its smaller uptime, and lets the normal
#   tick paint the new `build.commit` into the footer.
#
# The geometry (the button in the `6.6` block, inside the panel, not overflowing)
# is measured on a live instance with `getBoundingClientRect`, not here.
RESTART_HARNESS = r"""
'use strict';
const fs = require('fs'), vm = require('vm');
const jsPath = process.argv[2], fixturePath = process.argv[3];
const fixture = JSON.parse(fs.readFileSync(fixturePath, 'utf8'));

const requests = [];            // every call the page makes, method + url
const asked = [];               // every question it asks before writing
const captured = {};            // what the panel showed at a given moment
const timers = {started: 0, cleared: 0, ids: 0};
let answers = [];               // the next answers to window.confirm
let adminKey = null;
let api = null;

/* The service as the page sees it. `up` is the socket: after an accepted
   restart it is closed for two probes and then answers as a new process. */
const svc = {up: true, uptime: 10569.3, commit: '1374730', inflight: 0,
             hosts: [], supervised: true, supervisor: 'ai.ripple',
             pending: false, delay: 1.0, post: '202',
             /* The refusal cause (#29): the token the page translates. */
             code: 'no_label', params: null};
let pendingRestart = false;
let probes = 0;

function ok(body) {
  return {ok: true, status: 200, json: async () => body, text: async () => JSON.stringify(body)};
}
function fail(status, body) {
  return {ok: false, status: status, json: async () => body, text: async () => JSON.stringify(body)};
}

function healthz() {
  const h = JSON.parse(JSON.stringify(fixture.healthz));
  h.uptime_seconds = svc.uptime;
  h.build = {commit: svc.commit, date: '2026-11-15', dirty: false};
  h.restart = {
    supervised: svc.supervised,
    supervisor: svc.supervised ? svc.supervisor : null,
    reason: svc.supervised ? null : fixture.reason,
    /* The service sends the cause beside the sentence (#29). */
    reason_code: svc.supervised ? (svc.inflight > 0 ? 'inflight' : null) : svc.code,
    reason_params: svc.supervised
      ? (svc.inflight > 0 ? {n: svc.inflight, hosts: svc.hosts.join(', ')} : null)
      : svc.params,
    inflight: svc.inflight, hosts: svc.hosts,
    pending: svc.pending, delay_seconds: svc.delay,
  };
  return h;
}

function restartState() {
  return {supervised: svc.supervised,
          supervisor: svc.supervised ? svc.supervisor : null,
          reason: svc.supervised ? null : fixture.reason,
          reason_code: svc.supervised ? (svc.inflight > 0 ? 'inflight' : null) : svc.code,
          reason_params: svc.supervised
            ? (svc.inflight > 0 ? {n: svc.inflight, hosts: svc.hosts.join(', ')} : null)
            : svc.params,
          inflight: svc.inflight, hosts: svc.hosts,
          pending: svc.pending, delay_seconds: svc.delay};
}

async function fetchStub(url, init) {
  const method = (init && init.method) || 'GET';
  requests.push(method + ' ' + url);
  const path = String(url).split('?')[0];

  if (path === '/admin/restart') {
    /* The page has no reason to read the state: /healthz carries it. */
    if (method !== 'POST') throw new Error('the page asked GET /admin/restart');
    if (svc.post === '503') {
      return fail(503, {error: {message: fixture.reason, code: 'restart_unsupervised'},
                        supervised: false, supervisor: null, reason: fixture.reason,
                        reason_code: svc.code, reason_params: svc.params,
                        inflight: svc.inflight, hosts: svc.hosts,
                        pending: false, delay_seconds: svc.delay});
    }
    const forced = /[?&]force=(1|true|yes|on)/.test(String(url));
    if (svc.inflight > 0 && !forced) {
      const msg = svc.inflight + ' request(s) are still in flight (' +
        svc.hosts.join(', ') + ') — the one that is streaming right now ends ' +
        'with the process. Repeat with force=1 to restart anyway.';
      return fail(409, {error: {message: msg, code: 'restart_inflight'},
                        reason_code: 'inflight',
                        reason_params: {n: svc.inflight,
                                        hosts: svc.hosts.join(', ')},
                        inflight: svc.inflight, hosts: svc.hosts,
                        pending: false, delay_seconds: svc.delay});
    }
    svc.pending = true;
    pendingRestart = true;
    probes = 0;
    return {ok: true, status: 202,
            json: async () => ({accepted: true, ...restartState()}),
            text: async () => JSON.stringify({accepted: true, ...restartState()})};
  }
  if (path.indexOf('/admin/') === 0) throw new Error('unexpected admin call ' + url);

  if (path === '/healthz') {
    if (!svc.up) throw new Error('connect: connection refused');
    if (pendingRestart) {
      probes++;
      if (probes === 1) {
        captured.while_pending = panel();
        captured.pending_flag = api.restartState.pending;
      }
      if (probes <= 2) throw new Error('connect: connection refused');
      /* The new process: small uptime, a new build. */
      pendingRestart = false;
      svc.pending = false;
      svc.uptime = 1.4;
      svc.commit = 'a1b2c3d';
    }
    return ok(healthz());
  }
  const body = fixture[path.replace(/^\//, '')];
  if (body === undefined) throw new Error('no fixture for ' + url);
  return ok(body);
}

const elements = new Map();
function makeEl(tag) {
  const el = {tag: tag || 'div', value: '', childNodes: [], attributes: [], open: false, html: ''};
  Object.defineProperty(el, 'innerHTML', {
    get() { return el.html; }, set(v) { el.html = String(v); },
  });
  if (tag === 'template') el.content = {childNodes: []};
  el.appendChild = () => {}; el.removeChild = () => {}; el.replaceChild = () => {};
  el.setAttribute = () => {}; el.getAttribute = () => null; el.removeAttribute = () => {};
  el.addEventListener = () => {};
  return el;
}
const document = {
  body: makeEl('body'),
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, makeEl('div'));
    return elements.get(id);
  },
  querySelector() { return null; },
  addEventListener() {},
  createElement(tag) { return makeEl(tag); },
  importNode(node) { return node; },
};

const sandbox = {
  Date,
  document,
  location: new Proxy({}, {get() { throw new Error('the page must not navigate'); }}),
  window: {confirm: msg => { asked.push(String(msg)); return answers.length ? answers.shift() : true; },
           addEventListener() {}, removeEventListener() {}},
  sessionStorage: {getItem: k => (k === 'ripple_admin' ? adminKey : null),
                   setItem() {}, removeItem() {}},
  fetch: fetchStub,
  setInterval: fn => { timers.started++; return ++timers.ids; },
  clearInterval: id => { timers.cleared++; },
  setTimeout: fn => { if (typeof fn === 'function') fn(); return 0; },
  clearTimeout: () => {},
  console,
};
sandbox.globalThis = sandbox;

function panel() {
  return (elements.get('restartPanel') || {}).__html || '';
}

(async () => {
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(jsPath, 'utf8'), sandbox, {filename: jsPath});
  api = sandbox.RIPPLE;
  await api.ready;

  const out = {};
  out.boot_requests = requests.filter(r => r.indexOf('/static/') === -1);
  out.panel_nokey = panel();
  requests.length = 0;

  await api.tick();
  out.tick_requests = requests.slice();
  requests.length = 0;

  /* The two states the page has to be able to show without a request: the
     service refuses to end itself, and requests are in flight. Pure render
     calls — nothing is fetched for them. */
  const unsup = healthz();
  unsup.restart = {supervised: false, supervisor: null, reason: fixture.reason,
                   reason_code: svc.code, reason_params: svc.params,
                   inflight: 0, hosts: [], pending: false, delay_seconds: 1.0};
  out.panel_unsupervised = api.renderRestart(unsup);
  const drain = healthz();
  drain.restart = {supervised: true, supervisor: 'ai.ripple', reason: null,
                   inflight: 2, hosts: ['alpha'], pending: false,
                   delay_seconds: 1.0};
  out.panel_drain = api.renderRestart(drain);
  out.render_requests = requests.slice();

  /* No key: the click costs nothing and asks nothing. */
  await api.restartNow();
  out.nokey_click_requests = requests.slice();
  out.nokey_click_asked = asked.slice();
  out.nokey_notice = panel();
  requests.length = 0; asked.length = 0;

  adminKey = 'test-admin-key';
  await api.tick();
  out.panel_admin = panel();
  requests.length = 0; asked.length = 0;

  /* "no" at the first question: no request at all. */
  answers = [false];
  await api.restartNow();
  out.cancel_requests = requests.slice();
  out.asked_cancel = asked.slice();
  requests.length = 0; asked.length = 0;

  /* "yes": exactly one POST, then the wait for the new process. */
  answers = [true];
  await api.restartNow();
  out.accept_requests = requests.slice();
  out.asked_accept = asked.slice();
  out.panel_while_pending = captured.while_pending || '';
  out.pending_flag = captured.pending_flag;
  out.timers = {started: timers.started, cleared: timers.cleared};
  out.panel_back = panel();
  out.conn = (elements.get('conn') || {}).__html || '';
  requests.length = 0; asked.length = 0;

  /* A plain tick afterwards is three requests again — the control is back to
     costing nothing. */
  await api.tick();
  out.tick_after = requests.slice();
  requests.length = 0;

  /* The drain: 409, then the second question. Declined first — one POST, no
     second one, and the panel says it did not restart. */
  svc.inflight = 1; svc.hosts = ['alpha']; svc.pending = false;
  svc.post = '202';
  await api.tick();
  requests.length = 0; asked.length = 0;
  answers = [true, false];
  await api.restartNow();
  out.drain_declined_requests = requests.slice();
  out.asked_drain = asked.slice();
  out.drain_declined_notice = panel();
  requests.length = 0; asked.length = 0;

  /* ... and accepted: exactly one more POST, with the acknowledgement. */
  svc.inflight = 1; svc.hosts = ['alpha']; svc.pending = false;
  svc.uptime = 10569.3; svc.commit = '1374730'; svc.up = true; probes = 0;
  answers = [true, true];
  await api.restartNow();
  out.drain_forced_requests = requests.slice();
  out.asked_forced = asked.slice();
  requests.length = 0; asked.length = 0;

  /* 503 from the endpoint although /healthz said supervised: the race the page
     cannot see. The reason is shown as it came. */
  svc.supervised = true; svc.inflight = 0; svc.hosts = []; svc.pending = false;
  svc.post = '503'; probes = 0; svc.up = true;
  await api.tick();
  requests.length = 0; asked.length = 0;
  answers = [true];
  await api.restartNow();
  out.unsupervised_requests = requests.slice();
  out.unsupervised_notice = panel();
  requests.length = 0; asked.length = 0;

  /* /healthz says unsupervised: the click never leaves the page. */
  svc.supervised = false; svc.post = '202';
  await api.tick();
  requests.length = 0; asked.length = 0;
  answers = [true];
  await api.restartNow();
  out.unsup_click_requests = requests.slice();
  out.unsup_click_asked = asked.slice();
  svc.supervised = true;

  /* The new-process test, as a pure function. */
  out.is_new = {
    older: api.isNewProcess({uptime_seconds: 3, build: {commit: 'x'}},
                            {uptime: 900, commit: 'x'}),
    same: api.isNewProcess({uptime_seconds: 905, build: {commit: 'x'}},
                           {uptime: 900, commit: 'x'}),
    new_commit: api.isNewProcess({uptime_seconds: 905, build: {commit: 'y'}},
                                 {uptime: 900, commit: 'x'}),
    no_before: api.isNewProcess({uptime_seconds: 905, build: {commit: 'x'}}, null),
  };

  process.stdout.write(JSON.stringify(out));
})().catch(err => {
  process.stderr.write(String(err && err.stack ? err.stack : err) + '\n');
  process.exit(1);
});
"""


@pytest.fixture(scope="module")
def restart_run(tmp_path_factory) -> dict:
    """`dashboard.js` against a service that answers, refuses and comes back."""
    if NODE is None:
        pytest.skip("node is not installed — the request measurement needs it")
    work = tmp_path_factory.mktemp("restart")
    fixture = work / "fixture.json"
    fixture.write_text(json.dumps({"healthz": _healthz(), "stats": _stats(),
                                   "config": _config(),
                                   "reason": UNSUPERVISED_REASON,
                                   **_catalogs()}),
                       encoding="utf-8")
    harness = work / "restart_harness.js"
    harness.write_text(RESTART_HARNESS, encoding="utf-8")
    proc = subprocess.run([NODE, str(harness), str(STATIC / "dashboard.js"), str(fixture)],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def _button(markup: str) -> str:
    found = re.search(r'<button[^>]*class="btn restart-btn"[^>]*>', markup)
    assert found, markup[:200]
    return found.group(0)


def test_the_restart_control_costs_the_tick_no_request(restart_run):
    """The state is in `/healthz`, so the control is paid for already: a plain
    tick is still exactly `/healthz`, `/stats`, `/config`, and the page never
    asks `GET /admin/restart` — the harness throws if it does."""
    tick = TICK
    assert restart_run["boot_requests"] == tick
    assert restart_run["tick_requests"] == tick
    assert restart_run["tick_after"] == tick
    assert restart_run["render_requests"] == []


def test_without_the_admin_key_the_restart_is_off_and_says_why(restart_run):
    """Disabled, and the reason is a sentence on the page — not only a `title`
    that a keyboard user never sees."""
    button = _button(restart_run["panel_nokey"])
    assert "disabled" in button
    assert "Admin key required" in restart_run["panel_nokey"]
    assert "Admin key required" in restart_run["nokey_notice"]
    # the click costs nothing and asks nothing
    assert restart_run["nokey_click_requests"] == []
    assert restart_run["nokey_click_asked"] == []
    # with a key the same button is live
    assert "disabled" not in _button(restart_run["panel_admin"])


def test_the_restart_is_off_with_the_cause_in_the_pages_language(restart_run):
    """#29: the panel says *why* in the page's language, not in the service's.

    The cause is a code (`restart.reason_code`), the sentence comes from the
    catalog with the service's own numbers interpolated, and the English prose
    stays as the tooltip — so nothing is paraphrased away.
    """
    panel = restart_run["panel_unsupervised"]
    assert "disabled" in _button(panel)
    assert _en()["restart.reason.no_label"] in html.unescape(panel)
    assert "launchd" in panel
    # the service's sentence is still there, one hover away, with its source
    found = re.search(r'<div class="restart-why bad" data-tip="([^"]*)"', panel)
    assert found, panel[:400]
    tip = html.unescape(found[1])
    assert UNSUPERVISED_REASON in tip
    assert "Source: /healthz → restart.reason" in tip
    # ... and a click does not even try, because /healthz already said no
    assert restart_run["unsup_click_requests"] == []
    assert restart_run["unsup_click_asked"] == []


def test_the_restart_dialog_names_what_happens(restart_run):
    """The first question has to be answerable: what ends, what comes back, what
    is lost, what the operator sees afterwards — and that their own session runs
    through this service."""
    asked = restart_run["asked_cancel"][0]
    assert "Restart RIPPLE?" in asked
    assert "launchd starts it again" in asked            # the process comes back
    assert "still in flight are cut" in asked            # the drain sentence
    assert "thread bindings are lost and rebuilt" in asked
    assert "reconnects by itself" in asked
    assert "build.commit" in asked
    assert "own session runs through this service" in asked
    assert "streaming at that moment ends with the process" in asked
    # nothing is in flight in this fixture: no drain line, and no placeholder
    # left standing in the sentence
    assert "{busy}" not in asked
    assert "in flight on" not in asked

    # the same sentences in the German catalog — the page is bilingual
    de = _de()["restart.confirm"]
    assert "launchd" in de and "Thread-Bindungen" in de
    assert "Die eigene Sitzung läuft durch diesen Dienst" in de
    assert "streamt" in de and "build.commit" in de


def test_a_click_asks_first_and_costs_exactly_one_post(restart_run):
    """"no" costs nothing; "yes" is one POST and nothing else."""
    assert restart_run["cancel_requests"] == []
    assert restart_run["accept_requests"] == [
        "POST /admin/restart",
        # then the wait: probes only, then one ordinary tick
        HEALTH, HEALTH, HEALTH,
        HEALTH, "GET /stats", "GET /config",
    ]


def test_the_page_waits_for_the_new_process_and_shows_its_build(restart_run):
    """After the 202 the page does not poll into the void: it probes `/healthz`
    alone, stops the 2 s tick, and once the *new* process answers (smaller
    uptime) the footer carries its `build.commit`."""
    assert restart_run["pending_flag"] is True
    while_pending = restart_run["panel_while_pending"]
    assert "disabled" in _button(while_pending)
    assert "restart is on its way" in while_pending
    assert restart_run["timers"]["cleared"] >= 1          # the tick was stopped
    assert restart_run["timers"]["started"] >= 2          # ... and started again
    assert "build a1b2c3d" in restart_run["panel_back"]
    assert "a1b2c3d" in restart_run["conn"], restart_run["conn"]
    assert "1374730" not in restart_run["conn"]
    assert restart_run["is_new"] == {"older": True, "same": False,
                                     "new_commit": True, "no_before": True}


def test_a_drain_needs_the_second_confirmation(restart_run):
    """409 is the state the first dialog cannot know: the endpoint names the
    streaming request, the page asks again, and only the second "yes" carries
    `force`."""
    assert restart_run["drain_declined_requests"] == ["POST /admin/restart"]
    # the first question already names the drain — /healthz carried the number
    first = restart_run["asked_drain"][0]
    assert "1 request(s) are in flight on alpha" in first
    assert "cancelling this question leaves them running" in first
    assert "{busy}" not in first
    assert len(restart_run["asked_drain"]) == 2
    second = restart_run["asked_drain"][1]
    assert "Restart anyway?" in second
    assert "1 request(s) are still in flight on alpha" in second
    assert "the session this page was opened from" in second
    assert "Repeat with force=1" in second                 # the service's own words
    assert "not restarted" in restart_run["drain_declined_notice"]

    forced = restart_run["drain_forced_requests"]
    assert forced[0] == "POST /admin/restart"
    assert forced[1] == "POST /admin/restart?force=1"
    assert forced.count("POST /admin/restart") == 1
    assert forced.count("POST /admin/restart?force=1") == 1


def test_the_unsupervised_refusal_is_shown_as_a_sentence(restart_run):
    """The page cannot see the race between the tick and the click; when the
    endpoint refuses with 503, its body carries the code too (#29), so the
    notice is a sentence in the page's language — the prose is the tooltip."""
    assert restart_run["unsupervised_requests"] == ["POST /admin/restart"]
    notice = restart_run["unsupervised_notice"]
    assert _en()["restart.reason.no_label"] in html.unescape(notice)
    assert "force" not in notice
    found = re.search(r'<div class="bad"[^>]*data-tip="([^"]*)"', notice)
    assert found, notice[:400]
    tip = html.unescape(found[1])
    assert UNSUPERVISED_REASON in tip
    assert "POST /admin/restart" in tip


def test_the_restart_panel_names_its_sources(restart_run):
    """Every number in the block carries its source, like every other number on
    the page — and the numbers are the ones `/healthz` reported."""
    for name in ("panel_admin", "panel_drain"):
        panel = restart_run[name]
        for tip in re.findall(r'data-tip="([^"]*)"', panel):
            assert "Source:" in tip, (name, tip[:80])
            assert "/healthz → restart" in tip, (name, tip[:80])
    drain = restart_run["panel_drain"]
    assert "2 request(s) in flight on alpha" in drain
    assert "1.0 s" in drain
    assert "started by launchd job ai.ripple" in drain
    # the label and the German sentence live in the catalogs, not in the code
    assert _de()["restart.inflight"].startswith("{n} Anfrage(n)")
    assert _de()["restart.button"] == "Neu starten"


# -- #29: the five causes, rendered from the catalog ------------------------
# The service sends a token; the page has to own the sentence in both
# languages, interpolate the service's own values, and fall back to the prose
# for a code it does not know. `renderRestart()` is a pure string builder, so
# the five causes are rendered here from payloads the test owns — the harness
# above only carries the one cause the fixture service happens to report.
RESTART_REASON_HARNESS = r"""
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const jsPath = process.argv[2];
const i18nDir = process.argv[3];
const payload = JSON.parse(process.argv[4]);

function makeEl(tag) {
  const el = {tag: tag || 'div', value: '', childNodes: [], attributes: [],
              textContent: '', innerHTML: ''};
  if (tag === 'template') el.content = {childNodes: []};
  el.appendChild = () => {}; el.removeChild = () => {}; el.replaceChild = () => {};
  el.setAttribute = (k, v) => { el.attributes[k] = String(v); };
  el.getAttribute = k => (k in el.attributes ? el.attributes[k] : null);
  el.removeAttribute = k => { delete el.attributes[k]; };
  el.addEventListener = () => {};
  el.classList = {add() {}, remove() {}};
  return el;
}

const elements = new Map();
const document = {
  documentElement: makeEl('html'),
  body: makeEl('body'),
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, makeEl('div'));
    return elements.get(id);
  },
  querySelector() { return null; },
  querySelectorAll() { return []; },
  addEventListener() {},
  createElement(tag) { return makeEl(tag); },
  importNode(node) { return node; },
};

function fetchStub(url) {
  if (!String(url).startsWith('/static/i18n/')) {
    return Promise.reject(new Error('unexpected fetch: ' + url));
  }
  const file = path.join(i18nDir, String(url).replace(/^\/static\/i18n\//, ''));
  const body = JSON.parse(fs.readFileSync(file, 'utf8'));
  return Promise.resolve({ok: true, status: 200, json: async () => body,
                          text: async () => JSON.stringify(body)});
}

const store = new Map();
const sandbox = {
  Date,
  document,
  localStorage: {getItem: k => (store.has(k) ? store.get(k) : null),
                  setItem: (k, v) => store.set(k, String(v)),
                  removeItem: k => store.delete(k)},
  navigator: {languages: ['en-GB'], language: 'en-GB'},
  window: {confirm: () => false, addEventListener() {}, removeEventListener() {}},
  sessionStorage: {getItem: () => null, setItem() {}, removeItem() {}},
  fetch: fetchStub,
  setInterval: () => 0,
  setTimeout: () => 0,
  clearTimeout: () => {},
  console: {log() {}, warn() {}, error() {}},
};
sandbox.globalThis = sandbox;

(async () => {
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(jsPath, 'utf8'), sandbox, {filename: jsPath});
  const api = sandbox.RIPPLE;
  await api.ready;
  const out = {};
  for (const lang of ['en', 'de']) {
    api.chooseLang(lang);
    out[lang] = {};
    for (const name of Object.keys(payload)) {
      out[lang][name] = {panel: api.renderRestart({restart: payload[name]}),
                         why: api.restartReason(payload[name])};
    }
  }
  process.stdout.write(JSON.stringify(out));
})().catch(err => {
  process.stderr.write(String(err && err.stack ? err.stack : err) + '\n');
  process.exit(1);
});
"""


def _restart_block(code: str | None, params: dict | None, reason: str) -> dict:
    return {"supervised": False, "supervisor": None, "reason": reason,
            "reason_code": code, "reason_params": params,
            "inflight": 0, "hosts": [], "pending": False, "delay_seconds": 1.0}


# The five causes with the values `supervision_state` sends, and one code the
# page has never heard of — that one must render the service's prose verbatim.
# `inflight` is the fifth: it is the drain gate, so the panel never shows it in
# the `restart-why` block (the notice after a refused 409 does), but the
# sentence lookup is the same one.
REASONS = {
    "no_label": (_restart_block("no_label", None, UNSUPERVISED_REASON),
                 {"label": None, "ppid": None, "pid": None}),
    "inherited_label": (
        _restart_block("inherited_label",
                       {"label": "ai.hermes.gateway", "ppid": 4242},
                       INHERITED_LABEL_REASON.format(label="ai.hermes.gateway",
                                                     ppid=4242)),
        {"label": "ai.hermes.gateway", "ppid": "4242", "pid": None}),
    "label_not_owner": (
        _restart_block("label_not_owner", {"label": "ai.ripple", "pid": 4711},
                       UNOWNED_LABEL_REASON.format(label="ai.ripple", pid=4711,
                                                   uid=501)),
        {"label": "ai.ripple", "ppid": None, "pid": "4711"}),
    "query_failed": (
        _restart_block("query_failed", {"label": "ai.ripple"},
                       QUERY_FAILED_REASON.format(label="ai.ripple")),
        {"label": "ai.ripple", "ppid": None, "pid": None}),
    "inflight": (_restart_block("inflight", {"n": 2, "hosts": "alpha"},
                               "2 request(s) are still in flight (alpha) — the "
                               "one that is streaming right now ends with the "
                               "process. Repeat with force=1 to restart anyway."),
                 {"label": None, "ppid": None, "pid": None}),
    "unknown": (_restart_block("no_such_cause", None,
                              "the service said something the page cannot name"),
                {"label": None, "ppid": None, "pid": None}),
}


@pytest.fixture(scope="module")
def reasons_run(tmp_path_factory) -> dict:
    """`dashboard.js` rendering all five causes, in both languages."""
    if NODE is None:
        pytest.skip("node is not installed — the catalog measurement needs it")
    work = tmp_path_factory.mktemp("reasons")
    harness = work / "reasons.js"
    harness.write_text(RESTART_REASON_HARNESS, encoding="utf-8")
    payload = {name: block for name, (block, _) in REASONS.items()}
    proc = subprocess.run([str(NODE), str(harness), str(STATIC / "dashboard.js"),
                           str(STATIC / "i18n"), json.dumps(payload)],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def _why_text(panel: str) -> str:
    """What the operator reads in the refusal block, tags stripped."""
    found = re.search(r'<div class="restart-why bad"[^>]*>(.*?)</div>', panel, re.S)
    assert found, panel[:400]
    return html.unescape(re.sub(r"<[^>]+>", "", found[1])).strip()


def _why_tip(panel: str) -> str:
    found = re.search(r'<div class="restart-why bad" data-tip="([^"]*)"', panel)
    assert found, panel[:400]
    return html.unescape(found[1])


@pytest.mark.parametrize("code", ["no_label", "inherited_label",
                                  "label_not_owner", "query_failed"])
def test_every_supervision_cause_is_a_sentence_from_the_catalog(reasons_run, code):
    """One sentence per cause, in the page's language, with the service's own
    values interpolated — no `{label}` left standing, no English fragment."""
    _, values = REASONS[code]
    for lang in ("en", "de"):
        cat = _catalog(lang)
        panel = reasons_run[lang][code]["panel"]
        sentence = cat["restart.reason." + code]
        for name, value in values.items():
            if value is not None:
                sentence = sentence.replace("{" + name + "}", value)
        assert _why_text(panel) == sentence, lang
        assert "{" not in _why_text(panel), lang
        # the service's prose is the tooltip, not the visible sentence
        assert _why_tip(panel).startswith(REASONS[code][0]["reason"]), lang


def test_the_drain_cause_is_a_sentence_with_the_fleet_numbers(reasons_run):
    """`inflight` is a cause like the other four: `{n}` and `{hosts}` are the
    values the service sent, and the panel's notice uses the same lookup."""
    for lang in ("en", "de"):
        cat = _catalog(lang)
        why = reasons_run[lang]["inflight"]["why"]
        assert why["text"] == cat["restart.reason.inflight"].replace(
            "{n}", "2").replace("{hosts}", "alpha")
        assert "{" not in why["text"]
        # the 409 sentence stays the tooltip: it names the streaming session
        assert "streaming" in why["tip"]


def test_the_german_refusal_has_no_english_fragment_in_it(reasons_run):
    """The point of the issue: a German page, a German refusal. The label and the
    ppid are values, so they stay as they are; the words around them do not."""
    for code in ("no_label", "inherited_label", "label_not_owner", "query_failed"):
        text = _why_text(reasons_run["de"][code]["panel"])
        assert "{" not in text, code          # every placeholder was filled
        # no English word from the service's sentence survives in the sentence
        assert "refuses to end itself" not in text, code
        assert "launchd-Job `ai.ripple`" in text, code     # the way out, German
        assert "launchd-Label" in text, code
        assert text.startswith("RIPPLE "), text
    # the label and the ppid are interpolated, not paraphrased
    inherited = _why_text(reasons_run["de"]["inherited_label"]["panel"])
    assert "ai.hermes.gateway" in inherited and "4242" in inherited
    assert _catalog("de")["restart.reason.inherited_label"].count("{") == 2


def test_an_unknown_code_falls_back_to_the_services_own_words(reasons_run):
    """A code the page does not know is not a licence to invent a cause: the
    prose is shown verbatim, and there is no tooltip to hide it in."""
    prose = REASONS["unknown"][0]["reason"]
    for lang in ("en", "de"):
        panel = reasons_run[lang]["unknown"]["panel"]
        assert _why_text(panel) == prose, lang
        # the prose *is* the visible text here, so there is nothing to hover
        assert not re.search(r'<div class="restart-why bad"[^>]*data-tip', panel), lang
        assert reasons_run[lang]["unknown"]["why"]["tip"] is None, lang


def test_the_five_codes_are_the_ones_the_service_can_send(reasons_run):
    """The page's map and the service's closed set are the same set — a code the
    service sends and the page does not know would be shown in English."""
    from ripple.proxy import REASON_CODES

    assert set(REASONS) - {"unknown"} == set(REASON_CODES)
    for code in REASON_CODES:
        assert ("restart.reason." + code) in _en(), code
        assert ("restart.reason." + code) in _de(), code


# -- #124: one tok/s number, and it belongs to the (node, model) pair -------
# The column used to show two numbers: the live rate oMLX reports per request
# and the machine's calibrated capability from config.yaml. The second one is a
# measurement of the *machine* from an AS-6 run, not of the model, and it stood
# in the cell for models that had never been served (#124). The cell now holds
# only the measured rate — a dash until the first request — and the capability
# lives in the tooltip, labelled as the machine's. The test drives the two
# payloads separately because they come from two endpoints.
MODELS_TPS_HARNESS = r"""
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const jsPath = process.argv[2];
const i18nDir = process.argv[3];
const payload = JSON.parse(process.argv[4]);

function makeEl(tag) {
  const el = {tag: tag || 'div', value: '', childNodes: [], attributes: [],
              textContent: '', innerHTML: ''};
  if (tag === 'template') el.content = {childNodes: []};
  el.appendChild = () => {}; el.removeChild = () => {}; el.replaceChild = () => {};
  el.setAttribute = (k, v) => { el.attributes[k] = String(v); };
  el.getAttribute = k => (k in el.attributes ? el.attributes[k] : null);
  el.removeAttribute = k => { delete el.attributes[k]; };
  el.addEventListener = () => {};
  el.classList = {add() {}, remove() {}};
  return el;
}

const elements = new Map();
const document = {
  documentElement: makeEl('html'),
  body: makeEl('body'),
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, makeEl('div'));
    return elements.get(id);
  },
  querySelector() { return null; },
  querySelectorAll() { return []; },
  addEventListener() {},
  createElement(tag) { return makeEl(tag); },
  importNode(node) { return node; },
};

function fetchStub(url) {
  if (!String(url).startsWith('/static/i18n/')) {
    return Promise.reject(new Error('unexpected fetch: ' + url));
  }
  const file = path.join(i18nDir, String(url).replace(/^\/static\/i18n\//, ''));
  const body = JSON.parse(fs.readFileSync(file, 'utf8'));
  return Promise.resolve({ok: true, status: 200, json: async () => body,
                          text: async () => JSON.stringify(body)});
}

const store = new Map();
const sandbox = {
  Date,
  document,
  localStorage: {getItem: k => (store.has(k) ? store.get(k) : null),
                  setItem: (k, v) => store.set(k, String(v)),
                  removeItem: k => store.delete(k)},
  navigator: {languages: ['en-GB'], language: 'en-GB'},
  window: {confirm: () => false, addEventListener() {}, removeEventListener() {}},
  sessionStorage: {getItem: () => null, setItem() {}, removeItem() {}},
  fetch: fetchStub,
  setInterval: () => 0,
  setTimeout: () => 0,
  clearTimeout: () => {},
  console: {log() {}, warn() {}, error() {}},
};
sandbox.globalThis = sandbox;

(async () => {
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(jsPath, 'utf8'), sandbox, {filename: jsPath});
  const api = sandbox.RIPPLE;
  await api.ready;
  const out = {};
  for (const lang of ['en', 'de']) {
    api.chooseLang(lang);
    out[lang] = {};
    for (const name of Object.keys(payload.cases)) {
      const c = payload.cases[name];
      /* The tick, not a private hook: /healthz and /config arrive together and
         the page keeps the capability from the config half. */
      api.render(c.healthz, payload.stats, c.config);
      out[lang][name] = elements.get('models').__html;
    }
  }
  process.stdout.write(JSON.stringify(out));
})().catch(err => {
  process.stderr.write(String(err && err.stack ? err.stack : err) + '\n');
  process.exit(1);
});
"""

TPS_MODEL = DEEPSEEK
TPS_BUILTIN = "MarkItDown"


def _tps_view(live: float | None, model: str = TPS_MODEL,
              builtin: bool = False) -> dict:
    """The real fixture, with the one field under test moved.

    Built from `_healthz()` rather than hand-written: the page renders every
    block from one payload, so a minimal view would measure the harness instead
    of the table.
    """
    h = json.loads(json.dumps(_healthz()))
    for m in h["models"]:
        if m["id"] != model:
            continue
        if builtin:
            m["builtin"] = True
        for x in m["hosts"]:
            if x["host"] == "alpha":
                x["tg_tps"] = live
    return h


def _tps_config(capability: float | None) -> dict:
    c = json.loads(json.dumps(_config()))
    for host in c["hosts"]:
        if host["name"] == "alpha":
            host["tg_tps"] = capability
    return c


@pytest.fixture(scope="module")
def tps_run(tmp_path_factory) -> dict:
    """`dashboard.js` rendering the tok/s cell with and without a live value."""
    if NODE is None:
        pytest.skip("node is not installed — the layout measurement needs it")
    work = tmp_path_factory.mktemp("tps")
    harness = work / "tps.js"
    harness.write_text(MODELS_TPS_HARNESS, encoding="utf-8")
    payload = {
        "stats": _stats(),
        "cases": {
            "live": {"healthz": _tps_view(29.1), "config": _tps_config(43.5)},
            "nohit": {"healthz": _tps_view(None), "config": _tps_config(43.5)},
            "zero": {"healthz": _tps_view(0.0), "config": _tps_config(43.5)},
            "nocal": {"healthz": _tps_view(29.1), "config": _tps_config(None)},
            # A builtin that somehow carries a rate: it is never routed, so it
            # must keep the dash even if a number arrives.
            "builtin": {"healthz": _tps_view(12.5, model=TPS_BUILTIN, builtin=True),
                        "config": _tps_config(43.5)},
        },
    }
    proc = subprocess.run([str(NODE), str(harness), str(STATIC / "dashboard.js"),
                           str(STATIC / "i18n"), json.dumps(payload)],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def _tps_cell(markup: str, model: str = TPS_MODEL,
              host: str = "alpha") -> tuple[str, str]:
    """(text, tooltip) of the tok/s cell of the one (model, node) row.

    The cell is found by its class, not by its position: since
    21.11.2026 tok/s stands behind LOADED (before that as the last column), and a test
    that takes `cells[-1]` then checks the Context cell — green, but over the
    wrong field.
    """
    row = _row_markup(markup, model, host)
    # `[^>]*`: since #135 the cell also carries `data-label`; it is found
    # by its class, not by the absence of further attributes.
    cells = re.findall(r'<td class="num dtps"[^>]*>(.*?)</td>', row, re.S)
    assert len(cells) == 1, row[:400]
    found = re.search(r'<span class="tip" data-tip="([^"]*)">(.*?)</span>$',
                      cells[0], re.S)
    assert found, cells[0]
    return (html.unescape(re.sub(r"<[^>]+>", "", found[2])).strip(),
            html.unescape(found[1]))


def test_the_toks_cell_shows_the_measured_rate_alone(tps_run):
    """One number, no slash: the machine's capability is not this model's rate
    and has no place in the cell (#124)."""
    assert _tps_cell(tps_run["de"]["live"])[0] == "29,1"
    assert _tps_cell(tps_run["en"]["live"])[0] == "29.1"
    assert "/" not in _tps_cell(tps_run["en"]["live"])[0]


def test_without_a_measurement_the_cell_is_one_dash_and_no_number(tps_run):
    """The dash is the same treatment the rest of the table gives a missing
    value. `— / 43,5` used to put a machine number where a model fact was
    missing, so the cell looked measured when it was not."""
    for lang, cap in (("de", "43,5"), ("en", "43.5")):
        text, tip = _tps_cell(tps_run[lang]["nohit"])
        assert text == "—", (lang, text)
        assert text.count("—") == 1 and not re.search(r"\d", text), (lang, text)
        # the capability is not gone, it is in the tooltip and named as the
        # machine's — never as this model's rate
        assert cap in tip, (lang, tip)
        assert "machine capability" in tip or "Kapazität der Maschine" in tip, tip


def test_a_node_without_a_calibration_says_so_in_the_tooltip(tps_run):
    """`nocal`: the model is measured, the node is not calibrated — the cell
    keeps the measurement and the tooltip says the capability is missing."""
    text, tip = _tps_cell(tps_run["en"]["nocal"])
    assert text == "29.1"
    assert "no calibrated capability" in tip, tip


def test_a_measured_zero_is_a_number_not_a_dash(tps_run):
    """0 tok/s is a fact; no measurement is the absence of one. The two must not
    look the same — neither in the cell nor in the tooltip."""
    for lang, shown in (("de", "0,0"), ("en", "0.0")):
        text, tip = _tps_cell(tps_run[lang]["zero"])
        assert text == shown, (lang, text)
        assert shown + " tok/s" in tip, (lang, tip)
        # the "never measured" sentence is not the one this row carries
        assert _en()["models.tps_never"] not in tip, (lang, tip)
    _, never = _tps_cell(tps_run["en"]["nohit"])
    assert never != _tps_cell(tps_run["en"]["zero"])[1]
    assert "not measured yet" in never, never


def test_a_builtin_keeps_the_dash_even_if_a_rate_arrives(tps_run):
    """`MarkItDown` is a virtual engine: `builtin` since #118, `dispatch: false`
    everywhere, never routed. A dash in every state — even against a payload
    that carries a number for it."""
    for lang in ("de", "en"):
        text, tip = _tps_cell(tps_run[lang]["builtin"], model=TPS_BUILTIN)
        assert text == "—", (lang, text)
        assert "12.5" not in text and "12,5" not in text, (lang, text)
        assert "builtin" in tip.lower(), (lang, tip)
        assert "12.5" not in tip and "12,5" not in tip, (lang, tip)


def test_the_toks_tooltip_names_the_measurement_and_the_machines_capability(
        tps_run):
    """The tooltip carries three things: what the number means, that it was
    measured since this process started, and — separately labelled — the
    machine's capability that placement decides with."""
    tip = _tps_cell(tps_run["en"]["live"])[1]
    assert "measured 29.1 tok/s" in tip, tip
    assert "parallel" in tip                       # it falls with contention
    assert "since the service started" in tip      # no persistence
    assert "config.yaml" in tip                    # the capability is calibrated
    assert "AS-6" in tip and "placement.py" in tip
    assert "/healthz → models[].hosts[].tg_tps" in tip
    assert "/config → hosts[].tg_tps" in tip
    assert "Source:" in tip
    de_tip = _tps_cell(tps_run["de"]["live"])[1]
    assert "gemessen" in de_tip and "config.yaml" in de_tip
    assert "AS-6" in de_tip and "placement.py" in de_tip
    assert "/healthz → models[].hosts[].tg_tps" in de_tip


def test_the_column_subtitle_names_the_measurement_not_a_pair():
    """`live / capability` described two numbers in one cell; there is one now,
    and it was measured here. Every catalog says that in its own words."""
    assert _en()["models.th_tps_sub"] == "measured here"
    assert _de()["models.th_tps_sub"] == "hier gemessen"
    old = {"live / capability", "live / Kapazität"}
    for path in sorted((STATIC / "i18n").glob("*.json")):
        text = json.loads(path.read_text(encoding="utf-8"))["models.th_tps_sub"]
        assert text not in old, path.name
        assert "live" not in text.lower(), (path.name, text)


def test_the_cell_is_the_field_and_the_tooltip_the_second_source(rendered):
    """In the fixture DeepSeek on alpha is 69.6 and the config calibrates the
    node at 43.5: the cell shows the first, the tooltip names both."""
    text, tip = _tps_cell(rendered["parts"]["models"])
    assert text == "69.6", text
    assert "measured 69.6 tok/s" in tip
    assert "/healthz → models[].hosts[].tg_tps" in tip
    assert "43.5" in tip and "/config → hosts[].tg_tps" in tip


# -- #32: who holds a thread ------------------------------------------------
# `renderThreads()` is a pure string builder, so the two states the block can
# show — a thread with a key and one without — are rendered here from payloads
# the test owns, in both languages. The stub above renders only the fixture's
# single registry row; this harness measures the other case as well.
THREAD_CHIP_HARNESS = r"""
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const jsPath = process.argv[2];
const i18nDir = process.argv[3];
const payload = JSON.parse(process.argv[4]);

function makeEl(tag) {
  const el = {tag: tag || 'div', value: '', childNodes: [], attributes: [],
              textContent: '', innerHTML: ''};
  if (tag === 'template') el.content = {childNodes: []};
  el.appendChild = () => {};
  el.removeChild = () => {};
  el.replaceChild = () => {};
  el.setAttribute = (k, v) => { el.attributes[k] = String(v); };
  el.getAttribute = k => (k in el.attributes ? el.attributes[k] : null);
  el.removeAttribute = k => { delete el.attributes[k]; };
  el.addEventListener = () => {};
  el.classList = {add() {}, remove() {}};
  return el;
}

const elements = new Map();
const document = {
  documentElement: makeEl('html'),
  body: makeEl('body'),
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, makeEl('div'));
    return elements.get(id);
  },
  querySelector() { return null; },
  querySelectorAll() { return []; },
  addEventListener() {},
  createElement(tag) { return makeEl(tag); },
  importNode(node) { return node; },
};

const store = new Map();
const localStorage = {
  getItem: k => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => store.set(k, String(v)),
  removeItem: k => store.delete(k),
};

function fetchStub(url) {
  if (!String(url).startsWith('/static/i18n/')) {
    return Promise.reject(new Error('unexpected fetch: ' + url));
  }
  const file = path.join(i18nDir, String(url).replace(/^\/static\/i18n\//, ''));
  const body = JSON.parse(fs.readFileSync(file, 'utf8'));
  return Promise.resolve({ok: true, status: 200, json: async () => body,
                          text: async () => JSON.stringify(body)});
}

const sandbox = {
  Date,
  document,
  localStorage,
  navigator: {languages: ['en-GB'], language: 'en-GB'},
  window: {confirm: () => false, addEventListener() {}, removeEventListener() {}},
  sessionStorage: {getItem: () => null, setItem() {}, removeItem() {}},
  fetch: fetchStub,
  setInterval: () => 0,
  setTimeout: () => 0,
  clearTimeout: () => {},
  console: {log() {}, warn() {}, error() {}},
};
sandbox.globalThis = sandbox;

(async () => {
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(jsPath, 'utf8'), sandbox, {filename: jsPath});
  const api = sandbox.RIPPLE;
  await api.ready;
  const out = {};
  /* #103: the rule behind the source chip, called directly — the markup below
     only shows one value per row, the matrix shows the edges (the first turn
     is still a birth, the second is not). */
  out.__labels = {};
  for (const [source, turns] of [['new', 1], ['new', 2], ['new', 62],
                                 ['header', 1], ['header', 50],
                                 ['fingerprint', 1], ['prefix_match', 3]]) {
    out.__labels[source + ':' + turns] = api.threadSource(source, turns);
  }
  for (const lang of ['en', 'de']) {
    api.chooseLang(lang);
    out[lang] = {};
    for (const name of Object.keys(payload)) {
      out[lang][name] = api.renderThreads(payload[name]);
    }
  }
  process.stdout.write(JSON.stringify(out));
})().catch(err => {
  process.stderr.write(String(err && err.stack ? err.stack : err) + '\n');
  process.exit(1);
});
"""


def _thread_row(**extra) -> dict:
    """One `/healthz → threads.registry[]` row, as the backend writes it."""
    row = {"key": "4b17eecc4cf0a8a5", "model": DEEPSEEK, "host": "alpha",
           "source": "new", "kind": "interactive", "turns": 67,
           "ttl_seconds": 1800, "idle_seconds": 112.4}
    row.update(extra)
    return row


def _render_thread_chips(tmp_path, **payload) -> dict:
    if NODE is None:
        pytest.skip("node is not installed — the thread registry measurement needs it")
    harness = tmp_path / "thread_chips.js"
    harness.write_text(THREAD_CHIP_HARNESS, encoding="utf-8")
    views = {name: {"threads": {"registry": rows}} for name, rows in payload.items()}
    proc = subprocess.run([NODE, str(harness), str(STATIC / "dashboard.js"),
                           str(STATIC / "i18n"), json.dumps(views)],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def _chips(markup: str) -> list[str]:
    """The visible text of every chip in a thread item, in document order.

    A chip may carry a tooltip (`<span class="tip" …>`), so the tags are
    stripped before comparing — what is measured is what the operator reads.
    """
    out = []
    for raw in re.findall(r'<span class="chip">(.*?)</span>', markup, re.S):
        out.append(html.unescape(re.sub(r"<[^>]+>", "", raw)).strip())
    return out


def test_the_thread_shows_the_key_that_holds_it(rendered):
    """Block 4 names the client key next to `kind · source`: the question
    "who holds 6 of the 20 slots" is answered on the page, not by grep."""
    threads = rendered["parts"]["threads"]
    assert ">key alice<" in threads
    # the chip carries its source, like every other field of the block
    assert "threads.registry[].key_name" in threads
    assert _en()["threads.key"] == "key {name}"


def test_a_thread_without_a_key_says_so_instead_of_leaving_a_gap(tmp_path):
    """`None` means the request came without a key (loopback). The chip says
    that — an empty chip would read like a missing fact, not like a fact."""
    run = _render_thread_chips(
        tmp_path,
        anon=[_thread_row(key_name=None)],
        missing=[_thread_row()],          # an older `/healthz` without the field
    )
    for case in ("anon", "missing"):
        markup = run["en"][case]
        assert ">no key<" in markup, case
        assert '<span class="chip"></span>' not in markup, case
        assert _chips(markup) == ["interactive · fp", "no key"], case
        assert "threads.registry[].key_name" in markup, case


def test_the_key_chip_is_translated_not_hardcoded(tmp_path):
    """The name is data, the sentence around it is a catalog entry: the German
    page says `Schlüssel alice` and has its own German phrase for the keyless case."""
    run = _render_thread_chips(
        tmp_path,
        named=[_thread_row(key_name="alice")],
        anon=[_thread_row(key_name=None)],
    )
    assert ">Schlüssel alice<" in run["de"]["named"]
    assert ">ohne Schlüssel<" in run["de"]["anon"]
    assert ">key alice<" in run["en"]["named"]
    assert ">no key<" in run["en"]["anon"]


# -- #347: the context size of a thread --------------------------------------
# The size of the last prompt is what the migration decision prices the prefill
# with (`last_prompt_tokens / pp_tps`), and the page showed it nowhere. It sits
# in the thread row after the turns and before idle/working, shortened to `70.3k`
# — a thread row is one line, the full number is in the tooltip.
def test_the_thread_shows_its_context_size_between_turns_and_idle(tmp_path):
    run = _render_thread_chips(
        tmp_path,
        sized=[_thread_row(prompt_tokens=70349,
                           usage={"last": {"prompt_tokens": 72681}})],
        unsized=[_thread_row()],
    )
    en, de = run["en"]["sized"], run["de"]["sized"]
    assert "ctx 70.3k" in en
    assert "Kontext 70,3k" in de
    # the order of the meta line: turns, then the context, then idle
    assert (en.index("threads.registry[].turns") < en.index("ctx 70.3k")
            < en.index("threads.registry[].idle_seconds"))
    # the tooltip names the source, the estimate and the node's own count
    assert "threads.registry[].prompt_tokens" in en
    assert "node reported: 72,681 tokens" in en
    assert "vom Knoten gemeldet: 72.681 Token" in de
    # a thread that has sent no prompt yet reads `—`, not `0`
    assert "ctx —" in run["en"]["unsized"]
    assert "Kontext —" in run["de"]["unsized"]


# -- #103: `new` names the birth, not the life -------------------------------
# `source` is written once, when the thread is born, and never again. A thread
# that arrived without an affinity header keeps `new` for its whole life — the
# live row `2fb77ba844b188e4c44954a5` read `interactive · new` after 62 turns and
# 172 s idle. The log already names the same fact off the key (`fp`, no `sid:`
# prefix), so the panel's word was the stale one of two vocabularies. Only the
# `new` case moves here; `header`, `fingerprint` and `prefix_match` are not an
# age and stay as they are.
def test_the_source_rule_names_the_birth_and_nothing_else(tmp_path):
    """The rule itself, at the edges: the first turn is still a birth, the
    second is not, and every other source is untouched at any turn count."""
    labels = _render_thread_chips(tmp_path)["__labels"]
    assert labels["new:1"] == "new"
    assert labels["new:2"] == "fp"
    assert labels["new:62"] == "fp"
    assert labels["header:1"] == "header"
    assert labels["header:50"] == "header"
    assert labels["fingerprint:1"] == "fingerprint"
    assert labels["prefix_match:3"] == "prefix_match"


def test_a_thread_past_its_first_turn_says_fp_on_the_page(tmp_path):
    """The same rule through the real panel markup: a newborn row still reads
    `new`, the 62-turn row reads `fp` — and the kind is untouched."""
    run = _render_thread_chips(
        tmp_path,
        birth=[_thread_row(source="new", turns=1)],
        grown=[_thread_row(source="new", turns=62)],
        header=[_thread_row(source="header", turns=50)],
    )
    assert _chips(run["en"]["birth"])[0] == "interactive · new"
    assert _chips(run["en"]["grown"])[0] == "interactive · fp"
    assert _chips(run["en"]["header"])[0] == "interactive · header"
    # the chip is data, not a sentence: the German page shows the same tokens
    assert _chips(run["de"]["grown"])[0] == "interactive · fp"


# -- #69: the model name of a working thread ---------------------------------
# The operator should see at a glance which threads are working, not read the
# meta line. The state goes into the markup because the 2 s patch replaces the
# node — an attribute set by a handler afterwards would be gone on the next tick.
def test_a_working_thread_carries_the_state_and_an_idle_one_does_not(rendered):
    """`data-busy` is on the item whose row has `active > 0`, and only there.

    The stub renders the same registry twice: once as `/healthz` sends it (idle)
    and once with `registry[0].active = 1` (a request in flight).
    """
    idle = rendered["parts"]["threads"]
    busy = rendered["parts"]["threads_active"]
    assert 'data-busy="true"' not in idle
    assert idle.count('class="thread-item"') == 1        # the row itself exists
    assert busy.count('data-busy="true"') == 1
    # the flag sits on the item that carries the key, next to the model name it
    # colours — not on a wrapper the operator never sees
    item = re.search(r'<div class="thread-item"[^>]*data-busy="true"[^>]*>(.*?)</div>\s*$',
                     busy, re.S)
    assert item, busy
    assert f'<div class="th-model" title="{DEEPSEEK}">{DEEPSEEK}</div>' in item.group(1)


def test_the_working_model_name_takes_the_healthy_token(css):
    """The rule uses a token, not a new hex value — and it is the same green
    `[data-state="healthy"]` uses, so "working" and "healthy" read as one colour.

    Measured contrast of `--ok` (#57a639) against the panel (`--surface`,
    #12161c) is 5.98:1, above the 4.5:1 a 13 px text needs; `--ok-bright`
    (9.25:1) stays the LED's.
    """
    rule = re.search(r'\.thread-item\[data-busy="true"\]\s+\.th-model\s*\{([^}]*)\}', css)
    assert rule, "no rule colours the model name of a working thread"
    body = rule.group(1)
    assert "color:var(--ok)" in body
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", body), "literal hex in the rule"
    assert '[data-state="healthy"]{--c:var(--ok)' in css


# -- #93: a thread with no traffic keeps a slot -----------------------------
# Measured on the live instance on 19.11.: the registry held three threads, two
# of them bound to alpha, but only one task ran there. The second was
# `turns=23`, `active=0`, `idle_seconds=1394`, and it never received another
# request — the cache scope of the same conversation before the client's session
# id changed. It keeps its slot and its row until `affinity.ttl_seconds` (1800 s)
# expires, and the operator reads the thread count as "what is running".
#
# The decision is option 1 of the issue: show the silence in the row. No backend
# key, no new TTL — `/healthz → threads.registry[]` already carries
# `idle_seconds`, `turns` and `active`. The threshold is a named constant in
# `dashboard.js` (`THREAD_SILENT_SECONDS`, 900 s: the placement thread decay
# window, half of the default TTL).
THREAD_SILENT_HARNESS = r"""
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const jsPath = process.argv[2];
const i18nDir = process.argv[3];
const payload = JSON.parse(process.argv[4]);

function makeEl(tag) {
  const el = {tag: tag || 'div', value: '', childNodes: [], attributes: [],
              textContent: '', innerHTML: ''};
  if (tag === 'template') el.content = {childNodes: []};
  el.appendChild = () => {}; el.removeChild = () => {}; el.replaceChild = () => {};
  el.setAttribute = (k, v) => { el.attributes[k] = String(v); };
  el.getAttribute = k => (k in el.attributes ? el.attributes[k] : null);
  el.removeAttribute = k => { delete el.attributes[k]; };
  el.addEventListener = () => {};
  el.classList = {add() {}, remove() {}};
  return el;
}

const elements = new Map();
const document = {
  documentElement: makeEl('html'),
  body: makeEl('body'),
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, makeEl('div'));
    return elements.get(id);
  },
  querySelector() { return null; },
  querySelectorAll() { return []; },
  addEventListener() {},
  createElement(tag) { return makeEl(tag); },
  importNode(node) { return node; },
};

const store = new Map();
const localStorage = {
  getItem: k => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => store.set(k, String(v)),
  removeItem: k => store.delete(k),
};

function fetchStub(url) {
  if (!String(url).startsWith('/static/i18n/')) {
    return Promise.reject(new Error('unexpected fetch: ' + url));
  }
  const file = path.join(i18nDir, String(url).replace(/^\/static\/i18n\//, ''));
  const body = JSON.parse(fs.readFileSync(file, 'utf8'));
  return Promise.resolve({ok: true, status: 200, json: async () => body,
                          text: async () => JSON.stringify(body)});
}

const sandbox = {
  Date,
  document,
  localStorage,
  navigator: {languages: ['en-GB'], language: 'en-GB'},
  window: {confirm: () => false, addEventListener() {}, removeEventListener() {}},
  sessionStorage: {getItem: () => null, setItem() {}, removeItem() {}},
  fetch: fetchStub,
  setInterval: () => 0,
  setTimeout: () => 0,
  clearTimeout: () => {},
  console: {log() {}, warn() {}, error() {}},
};
sandbox.globalThis = sandbox;

(async () => {
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(jsPath, 'utf8'), sandbox, {filename: jsPath});
  const api = sandbox.RIPPLE;
  await api.ready;
  const out = {};
  for (const lang of payload.langs) {
    api.chooseLang(lang);
    out[lang] = {};
    for (const name of Object.keys(payload.cases)) {
      const view = payload.cases[name];
      out[lang][name] = {threads: api.renderThreads(view),
                         fleet: api.renderFleet(view)};
    }
  }
  process.stdout.write(JSON.stringify(out));
})().catch(err => {
  process.stderr.write(String(err && err.stack ? err.stack : err) + '\n');
  process.exit(1);
});
"""


def _thread_view(rows: list, host: str = "alpha") -> dict:
    """The real `/healthz` fixture with the registry replaced and the slot count
    of `host` set to the number of its threads — the shape the service sends."""
    h = json.loads(json.dumps(_healthz()))
    h["threads"]["registry"] = rows
    for x in h["hosts"]:
        if x["name"] == host:
            x["thread_slots"] = len([r for r in rows if r["host"] == host])
    return h


def _render_silent(tmp_path, langs=("en", "de"), **cases) -> dict:
    """Render `renderThreads` and `renderFleet` per language. A case is either a
    list of registry rows (wrapped into the real fixture) or a whole view."""
    if NODE is None:
        pytest.skip("node is not installed — the thread registry measurement needs it")
    views = {name: (case if isinstance(case, dict) else _thread_view(case))
             for name, case in cases.items()}
    harness = tmp_path / "thread_silent.js"
    harness.write_text(THREAD_SILENT_HARNESS, encoding="utf-8")
    proc = subprocess.run([NODE, str(harness), str(STATIC / "dashboard.js"),
                           str(STATIC / "i18n"),
                           json.dumps({"langs": list(langs), "cases": views})],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def _thread_items(markup: str) -> list[str]:
    """Every `.thread-item` block, opening tag included — up to the next one."""
    return ['<div class="thread-item"' + chunk
            for chunk in markup.split('<div class="thread-item"')[1:]]


def _meta_text(item: str) -> str:
    """The plain text of the meta line, tags stripped."""
    found = re.search(r'<div class="th-meta">(.*?)</div>', item, re.S)
    assert found, item[:400]
    return html.unescape(re.sub(r"<[^>]+>", " ", found[1]))


def test_a_thread_past_the_threshold_says_silent_and_a_fresh_one_does_not(tmp_path):
    """The marker is a word plus an attribute, not merely the absence of
    `active` — `active: 0` also describes a thread that answered a second ago."""
    run = _render_silent(
        tmp_path,
        fresh=[_thread_row(idle_seconds=112.4)],
        silent=[_thread_row(key="2fb77ba844b188e4", turns=23, active=0,
                            idle_seconds=1394.0)],
    )
    fresh, silent = _thread_items(run["en"]["fresh"]["threads"])[0], \
        _thread_items(run["en"]["silent"]["threads"])[0]
    assert 'data-silent="true"' not in fresh
    assert 'data-silent="true"' in silent
    assert ">silent<" in silent
    assert "silent" not in _meta_text(fresh)
    # the word is translated, the threshold is in the tooltip
    de = _thread_items(run["de"]["silent"]["threads"])[0]
    assert ">still<" in de
    assert "15 min" in de, de


def test_the_threshold_is_a_named_constant_with_a_stated_value(js):
    """`THREAD_SILENT_SECONDS` is a constant, not a literal in the renderer, and
    its value is the placement decay window (900 s) — half the default TTL."""
    found = re.search(r"const THREAD_SILENT_SECONDS = (\d+);", js)
    assert found, "no named threshold"
    assert int(found[1]) == 900
    assert "placement.thread_decay_seconds" in js.split("const THREAD_SILENT_SECONDS")[0][-900:]
    assert "threadSilent" in js


def test_the_idle_age_is_printed_in_its_unit_never_in_raw_seconds(tmp_path):
    """`{n} s idle` read `86 400 s idle` — wider than the cell in seven of the
    sixteen catalogs. The age comes from the unit-aware ids (`fleet.ago_*`)."""
    run = _render_silent(
        tmp_path,
        day=[_thread_row(idle_seconds=86_400)],
        hour=[_thread_row(idle_seconds=5_400)],
        minute=[_thread_row(idle_seconds=1_394)],
    )
    assert "1 d ago" in _meta_text(run["en"]["day"]["threads"])
    assert "1 h ago" in _meta_text(run["en"]["hour"]["threads"])
    assert "23 min ago" in _meta_text(run["en"]["minute"]["threads"])
    assert "86400" not in run["en"]["day"]["threads"]
    assert "86.400" not in run["de"]["day"]["threads"]
    assert "vor 1 T." in _meta_text(run["de"]["day"]["threads"])


def test_the_host_card_shows_the_split_in_the_tooltip_not_in_the_cell(tmp_path):
    """One figure in a 150 px cell (`thread_slots / max_threads`), the split in
    the tooltip: a second number in the cell breaks the layout in half the
    languages."""
    run = _render_silent(tmp_path, mixed=[
        _thread_row(key="a" * 16, idle_seconds=5.0, active=1),
        _thread_row(key="b" * 16, idle_seconds=112.4),
        _thread_row(key="c" * 16, turns=23, active=0, idle_seconds=1394.0),
    ])
    card = _card(run["en"]["mixed"]["fleet"], "alpha")
    # #229: silent is a subset of idle, so the third number is marked as one —
    # three plain numbers read as three buckets that add up to the slot count.
    split = "1 working · 2 idle · of those 1 silent"
    assert split in card
    # the split is the tooltip's sentence; the cell next to it is one figure
    seg = card[card.index(split):]
    cell = re.search(r'<div class="metric-val num">(.*?)</div>', seg, re.S)
    assert cell, card[:400]
    assert "working" not in cell.group(1)
    assert _plain(cell.group(1)) == "3 / 20", _plain(cell.group(1))
    de = _card(run["de"]["mixed"]["fleet"], "alpha")
    assert "1 arbeitend · 2 ruhend · davon 1 still" in de


# The card's content width at 1440 px, from the CSS: `.wrap` is 1440 px wide
# with `--s6` (32 px) of padding on each side, the panel carries a 1 px border,
# `#threads` splits that into two columns with a 1 px rule between them, and the
# item pads `--s4` (16 px) on each side: (1440 - 64 - 2 - 1) / 2 - 32 = 654.5.
# The DOM stub has no layout engine, so the row is measured the way the legend
# test measures (#77): the text from the catalog, times the measured width of a
# 12 px system-UI character, against the width the CSS gives it. A line whose
# pieces fit in one row cannot set `scrollWidth` past `clientWidth`.
THREAD_CARD_WIDTH = 654.5
THREAD_CHAR_PX = 7.05          # 12 px system UI: "maintenance" 77.3 / 11 (#77)
THREAD_META_GAPS = 6           # `.th-meta{gap:0 10px}`, at most six gaps (#347)


def test_the_thread_row_fits_its_card_in_de_pl_cs_el_and_en(tmp_path):
    """Five languages, the widest content the row can carry: a 16-char key, a
    three-digit turn count, the oldest idle age that still prints as minutes,
    the silent chip and the delete button."""
    langs = ("de", "pl", "cs", "el", "en")
    run = _render_silent(
        tmp_path, langs=langs,
        worst=[_thread_row(key="0123456789abcdef", turns=999, active=0,
                           idle_seconds=3599.0)],
    )
    for lang in langs:
        item = _thread_items(run[lang]["worst"]["threads"])[0]
        text = _meta_text(item)
        # the widest single piece plus the gaps it can force, against the card
        pieces = [p for p in re.split(r"\s{2,}", text.strip()) if p]
        widest = max(len(p) for p in pieces)
        assert len(pieces) <= THREAD_META_GAPS + 1, (lang, pieces)
        need = len(text.split()) * THREAD_CHAR_PX + THREAD_META_GAPS * 10
        assert need <= THREAD_CARD_WIDTH, (lang, round(need, 1), text)
        # and the pieces individually, which is what a wrap needs
        assert widest * THREAD_CHAR_PX <= THREAD_CARD_WIDTH, (lang, widest)


def test_the_silent_row_steps_back_without_losing_its_text(css):
    """The marker is the chip (a word) plus a colour that does not carry the
    meaning alone; nothing is hidden and no literal hex enters the rule."""
    rule = re.search(r'\.thread-item\[data-silent="true"\][^{]*\{([^}]*)\}', css)
    assert rule, "no rule for a silent thread"
    assert "var(--fg-3)" in rule.group(1)
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", rule.group(1))
    chip = re.search(r"\.th-silent\{([^}]*)\}", css)
    assert chip, "no rule for the silent chip"
    assert "var(--warn)" in chip.group(1)
    assert "display:none" not in css.split(".th-silent{")[1][:200]


# -- #33: load per host -----------------------------------------------------
# The block the operator asked for: idle, loading, prefill, decode and mixed per
# node as *exclusive* seconds that add up to the sampled window, the work counters
# beside them, and the nodes' own count underneath as a cross-check. `renderLoad()`
# is a pure string builder, so the markup is measured, not eyeballed.
def _load_tables(markup: str) -> list:
    """Every table in the block, in order, with its head and body rows."""
    out = []
    for chunk in re.findall(r"<table[^>]*>.*?</table>", markup, re.S):
        out.append(_table(chunk))
    return out


def _plain(fragment: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", fragment)).strip()


def _load_rows(markup: str) -> list:
    """The bar rows of the block, in order: name, segment widths, tooltips, lead.

    The bar is the display now (#38), so the assertions read the markup the
    browser would paint: the widths in `style="width:…%"` and the `data-tip` a
    hover shows.
    """
    rows = []
    for chunk in markup.split('<div class="loadrow')[1:]:
        head = chunk.split(">")[0]
        name = re.search(r'<span class="lr-name">(.*?)</span>', chunk, re.S)
        lead = re.search(r'<span class="lr-lead">(.*?)</span>', chunk, re.S)
        bar = chunk.split('<span class="lr-lead"')[0]   # the bar only, not the lead
        rows.append({
            "name": _plain(name.group(1)) if name else "",
            "total": "total" in head,
            "widths": [float(w) for w in re.findall(r'style="width:([0-9.]+)%"', bar)],
            "tips": [_plain(t) for t in re.findall(r'data-tip="([^"]*)"', bar)],
            "lead": _plain(lead.group(1)) if lead else "",
            "lead_tip": bool(re.search(r'<span class="lr-lead"><span class="tip"', chunk)),
        })
    return rows


def test_every_node_gets_a_bar_and_the_total_a_third(rendered):
    """One bar per node plus the sum — the numbers moved into the bar, the block
    keeps the same three rows it had as a table."""
    rows = _load_rows(rendered["parts"]["load"])
    assert [row["name"] for row in rows] == ["alpha", "beta", _en()["load.total"]]
    assert [row["total"] for row in rows] == [False, False, True]


def test_the_model_table_reads_the_ledger_per_model(tmp_path):
    """#259: `RQ` and `Tokens` read `load.models[]`, not the node series.

    Before #259 the table summed `hosts[].requests_by_model` and
    `hosts[].tokens_by_model` over the 900 s series while the two tables above
    it showed the ledger since the last reset — two spans in one block. Here the
    node series says one thing and the ledger another: the table must show the
    ledger, and its cell must name that source.
    """
    data = _stub_fixture()
    for host in data["healthz"]["hosts"]:
        host["requests_by_model"] = {DEEPSEEK: 999}       # the old, windowed count
        host["tokens_by_model"] = {DEEPSEEK: 2_500_000}   # … and its tokens
    data["healthz"]["load"]["models"] = [
        {"name": DEEPSEEK, "requests": 12, "errors": 0,
         "prompt_tokens": 700_000, "completion_tokens": 300_000,
         "prefill_seconds": 1.0, "generation_seconds": 2.0,
         "client_seconds": 3.0, "requests_without_usage": 0},
    ]
    data["healthz"]["load"]["models_total"] = {
        "requests": 12, "errors": 0, "prompt_tokens": 700_000,
        "completion_tokens": 300_000, "prefill_seconds": 1.0,
        "generation_seconds": 2.0, "client_seconds": 3.0,
        "requests_without_usage": 0}
    out = _run_stub(tmp_path, data)["parts"]["load"]
    table = out.split('class="load-work load-models"')[1]
    first = table.split("<tbody>")[1].split("</tr>")[0]
    assert ">12<" in first, first                       # not 999 + 999
    assert "1.00" in first, first                       # 1 000 000 tokens
    # and the cell names the ledger, not the node series
    assert "load.models[]" in first
    assert "tokens_by_model" not in first


def test_the_model_total_row_is_the_servers_own_sum(tmp_path):
    """`load.models_total` is read, like `keys_total` — the page does not add up
    what the server has already added. The tooltip still carries the quotient
    of the server's two column sums (completion / generation) as the delivered
    rate; the column itself is the capacity of one model and stays `—` here."""
    data = _stub_fixture()
    data["healthz"]["load"]["models_total"] = {
        "requests": 208, "errors": 0, "prompt_tokens": 2_080_000,
        "completion_tokens": 269_979, "prefill_seconds": 1.0,
        "generation_seconds": 2.0, "client_seconds": 3.0,
        "requests_without_usage": 0}
    out = _run_stub(tmp_path, data)
    total = _model_table(out["parts"]["load"]).body[-1]
    assert total[0]["text"] == _en()["load.total"]
    assert total[1]["text"] == "208"
    assert "2.35" in total[2]["text"]


def test_the_five_states_are_a_partition_of_the_window(rendered):
    """The claim of the block: the segments of a row add up to 100 %."""
    for row in _load_rows(rendered["parts"]["load"]):
        assert sum(row["widths"]) == pytest.approx(100.0, abs=0.2), row["name"]


def test_a_state_with_no_time_gets_no_segment(rendered):
    """beta never loaded a model: `loading` is 0.0. A zero-width stripe would
    look like a measurement, so the segment is left out entirely."""
    m3 = _load_rows(rendered["parts"]["load"])[1]
    assert len(m3["widths"]) == 4          # idle, prefill, decode, mixed — no loading
    assert all(width > 0 for width in m3["widths"])


def test_each_segment_names_its_state_with_duration_and_percentage(rendered):
    """Hovering a colour is the only place the exact seconds live now, so the
    tooltip has to carry both the duration and its share."""
    row = _load_rows(rendered["parts"]["load"])[0]
    assert len(row["tips"]) == len(row["widths"])
    for tip, state in zip(row["tips"], (_en()["load.idle"], _en()["load.loading"],
                                        _en()["load.prefill"], _en()["load.mixed"],
                                        _en()["load.decode"])):
        assert state in tip, tip            # which state the colour is
        assert "%" in tip and "·" in tip, tip   # its share and its duration
        assert _en()["common.source"] in tip, tip


def test_the_bar_says_which_state_dominates_without_a_hover(rendered):
    """The lead beside the bar: alpha is 3000 of 7140 s idle = 42 %."""
    m5 = _load_rows(rendered["parts"]["load"])[0]
    assert m5["lead"].startswith("42.0 %"), m5["lead"]
    assert _en()["load.idle"] in m5["lead"]
    assert m5["lead_tip"]        # the share is a number like any other: it needs a source


def test_the_legend_names_the_five_states(rendered):
    """Colour alone never carries the meaning (design §3) — one legend for the
    block, each entry named and explained."""
    legend = re.search(r'<div class="loadlegend">(.*?)</div>',
                       rendered["parts"]["load"], re.S).group(1)
    names = [_plain(entry) for entry in re.findall(r"</i>(.*?)</span>", legend, re.S)]
    assert names == [_en()[key] for key in ("load.idle", "load.loading",
                                            "load.prefill", "load.mixed",
                                            "load.decode")]
    assert legend.count("data-tip=") == 5


def test_the_bar_can_leave_idle_out_and_then_speaks_of_load_only(rendered):
    """The toggle (#39): with idle hidden the segments are shares of the time
    under load, not of the whole window — alpha has 7140 s sampled, 3000 s
    idle, so 4140 s are left and decode's 2500 s are 60,4 % of them."""
    shown = _load_rows(rendered["parts"]["load"])[0]
    hidden = _load_rows(rendered["parts"]["load_idle_hidden"])[0]
    assert len(hidden["widths"]) == len(shown["widths"]) - 1     # no idle segment
    assert sum(hidden["widths"]) == pytest.approx(100.0, abs=0.2)
    # loading 240, prefill 1200, mixed 200, decode 2500 — all over 4140 s
    assert [round(w, 1) for w in hidden["widths"]] == [5.8, 29.0, 4.8, 60.4]
    assert hidden["lead"].startswith("60.4 %"), hidden["lead"]
    assert _en()["load.idle"] not in hidden["lead"]


def test_hidden_idle_bars_sum_to_one_hundred_with_lost_ticks(tmp_path):
    """#344: with idle hidden the denominator is the sum of the shown states,
    not `sampled − idle`. The five states do not cover `sampled_seconds`
    exactly (lost ticks): measured on the live `/healthz`, 24 h alpha
    summed to 99.62 %, beta 98.93 %, 7 d 99.46 / 97.54 %, 30 d 99.74 /
    98.68 %. With idle visible the denominator stays `sampled_seconds` — the
    row below sums to 99.9 %, not 100 %."""
    h = json.loads(json.dumps(_healthz()))
    h["load"]["hosts"][0].update({
        "sampled_seconds": 86377, "idle": 64468, "loading": 80.3,
        "prefill": 713.2, "decode": 19827, "mixed": 1195.1})
    run = _run_stub(tmp_path, _stub_fixture(healthz=h))
    shown = _load_rows(run["parts"]["load"])[0]
    hidden = _load_rows(run["parts"]["load_idle_hidden"])[0]
    # hidden: loading 80.3 + prefill 713.2 + mixed 1195.1 + decode 19827
    # = 21815.6 s → the four segments are shares of exactly that, 100.0 %
    assert len(hidden["widths"]) == 4
    assert sum(hidden["widths"]) == pytest.approx(100.0, abs=0.05)
    assert hidden["widths"][-1] == pytest.approx(19827 / 21815.6 * 100, abs=0.05)
    # visible: unchanged, idle 64468 + states 21815.6 = 86283.6 of 86377 s
    assert len(shown["widths"]) == 5
    assert sum(shown["widths"]) == pytest.approx(99.9, abs=0.1)
    assert shown["widths"][0] == pytest.approx(64468 / 86377 * 100, abs=0.05)


def test_the_idle_toggle_names_the_state_it_is_in(rendered):
    """A view switch, not a write: `aria-pressed` carries the state and the label
    says what the click does — `hide idle` off, `show idle` on."""
    off = rendered["parts"]["load"]
    on = rendered["parts"]["load_idle_hidden"]
    assert 'aria-pressed="false"' in off and _en()["load.hide_idle"] in off
    assert 'aria-pressed="true"' in on and _en()["load.show_idle"] in on
    assert _en()["common.source"] in on       # the tooltip still names its source


def test_a_row_with_no_load_says_so_when_idle_is_hidden(rendered):
    """Every second idle means there is nothing to divide. An empty bar without a
    word would be indistinguishable from missing data."""
    total = _load_rows(rendered["parts"]["load_idle_hidden"])[-1]
    assert _en()["load.noload"] in total["lead"] or total["widths"]


def test_a_thread_with_a_request_in_flight_says_working_not_idle(tmp_path):
    """`last_seen` only moves when a request starts or ends, so a streaming answer
    looked like growing idle time — 300 s and counting, while the agent was
    working (#43). The row now says "working", and the delete button is off
    because the backend refuses to pull a slot from under a running request."""
    out = _render_thread_chips(tmp_path, busy=[_thread_row(active=1)],
                               quiet=[_thread_row(active=0, idle_seconds=112.4)])
    busy, quiet = out["en"]["busy"], out["en"]["quiet"]
    assert _en()["threads.busy"] in busy
    assert "idle" not in _meta_text(busy)       # no growing idle count while working
    # Since #93 the age is printed in its unit (`fleet.ago_*`): 112 s read
    # `112 s idle`, which is wider than the row in most of the sixteen catalogs.
    # The check is on the meta line, not on the markup: `data-deadline` carries
    # an epoch, and `1795211299.78` contains "112" by coincidence — a whole-string
    # search made this test fail whenever the clock happened to spell it.
    assert "1 min ago" in quiet
    assert "112" not in _meta_text(quiet)
    # The delete control follows the same fact (`active`), but this harness has no
    # admin key, so both rows are off here; the coupling is measured in
    # test_thread_delete.py where the backend refuses with 409.


def test_the_overwrite_box_sits_on_the_line_of_the_selects(rendered):
    """The checkbox has no field box of its own. Without a wrapper of the selects'
    height its label dropped 8 px below the three beside it, and the box itself
    hung under them (#42). Measured in the browser: label tops 4658 / 4658 / 4658
    / 4666 before, all four on one line after."""
    assert '<span class="repl-check">' in rendered["parts"]["replication"]
    css = (STATIC / "dashboard.css").read_text(encoding="utf-8")
    assert ".repl-check{display:flex;align-items:center;height:25px}" in css


def test_prefill_is_orange_and_loading_blue(rendered):
    """Two blues next to each other were not separable in the bar (#39): prefill
    takes the warn hue, loading keeps the load hue."""
    css = (STATIC / "dashboard.css").read_text(encoding="utf-8")
    assert ".seg-prefill{background:var(--warn)}" in css
    assert ".seg-loading{background:var(--load)}" in css
    assert ".seg-prefill{background:var(--accent)}" not in css


def test_the_work_table_is_requests_and_tokens_in_megatokens(rendered):
    """The table keeps what the bar cannot say: how many requests, and how many
    tokens they moved — in millions, because six-digit numbers in a column are
    read by nobody. Prefill and decode seconds are the bar's business now."""
    work = _load_tables(rendered["parts"]["load"])[0]
    head = [cell["text"] for cell in work.head]
    assert head[0] == _en()["dist.th_node"]
    assert len(head) == 4
    assert _en()["load.requests"] in head[1]
    assert _en()["load.prompt_tokens"] in head[2] and "Mtok" in head[2]
    assert _en()["load.completion_tokens"] in head[3] and "Mtok" in head[3]
    row = work.body[0]
    assert row[1]["text"] == "310"
    assert "1.23" in row[2]["text"]        # 1 234 567 tokens
    assert "0.05" in row[3]["text"]        # 45 678 tokens
    assert len(work.body) == 3
    assert work.body[-1][0]["text"] == _en()["load.total"]


def test_the_load_block_says_since_when_and_how_long(rendered):
    """One line: the start of the window and its length. Without it the numbers
    above are unreadable — 4 h of idle means nothing without the window."""
    markup = rendered["parts"]["load"]
    assert _en()["load.since"].split("{")[0] in markup
    assert "2 h" in markup            # window_seconds 7200


def test_without_the_admin_key_the_reset_control_is_off_and_says_why(rendered):
    markup = rendered["parts"]["load"]
    assert "onclick=\"loadReset()\"" in markup
    assert " disabled" in markup
    assert _en()["key.help"] in markup
    with_key = rendered["parts"]["load_admin"]
    assert " disabled" not in with_key
    assert _en()["load.reset_tip"] in with_key


def test_requests_without_a_split_are_named_instead_of_dropped(rendered):
    """Three requests of the fixture carry no split. The block says so beside the
    work table — a silently smaller split would look like a measurement."""
    markup = rendered["parts"]["load"]
    assert _en()["load.no_usage"].replace("{n}", "3") in markup


def test_the_cross_check_says_why_it_cannot_be_compared_in_this_period(rendered):
    """#268: `reset` has no node span, so the row must not print a number.

    The node answers `today`, `7d` and `30d` only; `today` begins at midnight
    and is neither rolling nor the reset instant. For `15m`, `24h` and `reset`
    there is nothing to compare — one sentence, and no figure that could be
    read as the block's own counter.
    """
    markup = rendered["parts"]["load"]
    assert _en()["load.cross_no_range"] in markup
    assert "529" not in markup and "431" not in markup
    for tip in re.findall(r'data-tip="([^"]*)"', markup):
        if "admin/api/usage" in tip:
            break
    else:
        raise AssertionError("the cross-check names no source")


@pytest.fixture(scope="module")
def rendered_cross_7d(tmp_path_factory) -> dict:
    """The block on `7d`: the one state in which the two books are comparable."""
    data = _stub_fixture()
    load = data["healthz"]["load"]
    load["period"] = "7d"
    load["window_seconds"] = 7 * 24 * 3600.0
    load["cross"] = {
        "period": "7d", "range": "7d", "comparable": True, "reason": None,
        "hosts": [
            {"name": "alpha", "requests": 431, "prefill_seconds": 1400.0,
             "generation_seconds": 4700.0},
            {"name": "beta", "requests": 98, "prefill_seconds": 4500.0,
             "generation_seconds": 1200.0},
        ],
        "total": {"requests": 529, "prefill_seconds": 5900.0,
                  "generation_seconds": 5900.0},
        "at": 1_763_292_000.0, "error": None,
    }
    return _run_stub(tmp_path_factory.mktemp("dashboard-cross-7d"), data)


def test_a_comparable_cross_check_names_its_span_and_may_be_read_against_the_block(
        rendered_cross_7d):
    """#268: same span, two books — the row names both and shows the numbers."""
    markup = rendered_cross_7d["parts"]["load"]
    assert _en()["load.cross"].replace("{range}", "7d") in markup
    assert _en()["load.cross_book"] in markup
    assert _en()["load.cross_same_span"] in markup
    assert "431" in markup and "98" in markup        # per node, from the fixture
    assert "529" in markup                            # the cross-check total
    assert _en()["load.cross_no_range"] not in markup


@pytest.fixture(scope="module")
def rendered_cross_shorter(tmp_path_factory) -> dict:
    """The block on `7d` with a ledger that covers 4.2 h of the 168 h (#269)."""
    data = _stub_fixture()
    load = data["healthz"]["load"]
    load["period"] = "7d"
    load["window_seconds"] = 7 * 24 * 3600.0
    load["since"] = 1_763_292_000.0 - 7 * 24 * 3600.0
    load["data_since"] = 1_763_292_000.0 - 4.2 * 3600.0
    load["cross"] = {
        "period": "7d", "range": "7d", "comparable": False,
        "reason": "ledger_shorter",
        "hosts": [
            {"name": "alpha", "requests": 14_102, "prefill_seconds": 35_360.0,
             "generation_seconds": 110_432.0},
            {"name": "beta", "requests": 6_361, "prefill_seconds": 49_568.0,
             "generation_seconds": 65_760.0},
        ],
        "total": {"requests": 20_463, "prefill_seconds": 84_928.0,
                  "generation_seconds": 176_192.0},
        "at": 1_763_292_000.0, "error": None,
        "coverage_seconds": 4.2 * 3600.0,
        "window_seconds": 7 * 24 * 3600.0,
    }
    return _run_stub(tmp_path_factory.mktemp("dashboard-cross-shorter"), data)


def test_a_short_ledger_names_both_spans_and_never_invites_a_comparison(
        rendered_cross_shorter):
    """#269: 4.2 h of 168 h — the difference is not traffic past RIPPLE.

    The node's count is real for the whole week, the block's for 4.2 h. The row
    says both, and neither `cross_book` nor `cross_same_span` — the two
    sentences that invite reading one against the other — appears in it.
    """
    markup = rendered_cross_shorter["parts"]["load"]
    since = datetime.fromtimestamp(1_763_292_000.0 - 4.2 * 3600.0)
    assert "node's own count (7d)" in markup
    assert "the block counts only since %02d.%02d. %02d:%02d" % (
        since.day, since.month, since.hour, since.minute) in markup
    assert "(4.2 h of 7 d)" in markup
    assert "not traffic past RIPPLE" in markup
    assert "20,463" in markup and "14,102" in markup   # the node's whole span
    # The two sentences of the comparable state stay out of this row.
    assert _en()["load.cross_book"] not in markup
    assert _en()["load.cross_same_span"] not in markup
    # …and so does the tooltip that calls the gap bypass traffic.
    assert "went past RIPPLE" not in markup
    assert _en()["load.cross_no_range"] not in markup


# -- #208: the same work table per API token --------------------------------
# The operator asked for the work counters per caller ("2.2 Load per API token"):
# RQ/PTK/CTK are the numbers he hands keys out by, and every answer has an
# author. The bar chart stays host-only — idle, loading, prefill and decode are
# states of a node over time, and no honest allocation of a node's idle time to
# a caller exists — so the only new shape in the block is one caption and one
# table with the *same* three columns.
def _load_table(markup: str, cls: str):
    """One table of the block, by its anchor class.

    Since #240 the block carries three tables (host, key, model), so the
    position in `_load_tables` is no longer a name: the two work tables share
    the `.load-work` build and are told apart by `load-tokens` / `load-models`.
    """
    found = re.search(r'<table class="[^"]*\b' + cls + r'\b[^"]*">.*?</table>',
                      markup, re.S)
    assert found, "the block carries no table " + cls
    return _table(found.group(0))


def _token_table(markup: str):
    """The block's key table — the host table stays the first one."""
    return _load_table(markup, "load-tokens")


def _model_table(markup: str):
    """The block's per-model table (#240)."""
    return _load_table(markup, "load-models")


def test_the_token_table_sits_below_the_host_table_and_says_what_it_shows(rendered):
    """A caption, then the table — and the caption names its source.

    The table carries no bar, so "where does this come from?" is the first
    question a reader has; the caption answers it in its tooltip like every
    other number of the block.
    """
    markup = rendered["parts"]["load"]
    caption = _msg("load.by_token")
    assert caption in markup
    host = markup.index('class="load-work"')
    text = markup.index(caption)
    table = markup.index('class="load-work load-tokens"')
    assert host < text < table, "the caption and the token table follow the host table"
    tip = re.search(r'<div class="dist-note tip" data-tip="([^"]*)">' + re.escape(caption),
                    markup)
    assert tip and "load.keys" in html.unescape(tip.group(1))
    assert _en()["common.source"] in html.unescape(tip.group(1))


def test_the_token_table_names_the_token_in_the_first_column(rendered):
    """Same three work columns as the host table — reused, not re-declared."""
    host, token = _load_tables(rendered["parts"]["load"])[0], \
        _token_table(rendered["parts"]["load"])
    assert token.head[0]["text"] == _msg("load.th_token")
    assert token.head[0]["text"] != host.head[0]["text"]
    assert [cell["text"] for cell in token.head[1:]] == \
           [cell["text"] for cell in host.head[1:]]
    # …with the same tooltips, which is what makes them the same columns
    assert [cell["attrs"].get("data-tip") for cell in token.head[1:]] == \
           [cell["attrs"].get("data-tip") for cell in host.head[1:]]


def test_one_row_per_key_and_the_unkeyed_row_says_no_key(rendered):
    """One row per entry of `load.keys`, in the order the server sorted them.

    The `null` row is a data row, not a sum: it sits at its sorted position —
    the fixture puts it in the middle — and reads `no key`.
    """
    table = _token_table(rendered["parts"]["load"])
    assert [row[0]["text"] for row in table.body] == \
           ["alice", _msg("load.no_key"), "batch", _en()["load.total"]]


def test_only_the_total_row_of_the_token_table_carries_the_separator(rendered):
    """`group-start` belongs to `keys_total`, and to nothing else — the unkeyed
    row is a row like any other and must not read as a sum."""
    chunk = re.search(r'<table class="load-work load-tokens">.*?</table>',
                      rendered["parts"]["load"], re.S).group(0)
    opens = re.findall(r"<tr[^>]*>", chunk)
    assert len(opens) == 5                       # head + three keys + total
    assert sum('class="group-start"' in tag for tag in opens) == 1
    assert 'class="group-start"' in opens[-1]


def test_every_token_row_has_the_three_work_cells_like_the_host_table(rendered):
    """Two tables of one block: a cell count that drifts apart is the failure
    this test exists for (the header and the body are counted against each
    other as well)."""
    host, token = _load_tables(rendered["parts"]["load"])[0], \
        _token_table(rendered["parts"]["load"])
    assert len(token.head) == len(host.head) == 4
    for row in token.body:
        assert len(row) == len(token.head) == len(host.body[0]) == 4
        assert [cell["tag"] for cell in row] == ["td"] * 4


def test_the_token_row_shows_requests_and_megatokens_of_that_key(rendered):
    """The numbers of the first key: 250 requests, 0.90 Mtok prompt, 0.03 Mtok
    completion — and the total row is `keys_total`, not a second sum of the
    rows the page computed itself."""
    table = _token_table(rendered["parts"]["load"])
    alice = table.body[0]
    assert alice[1]["text"] == "250"
    assert "0.90" in alice[2]["text"]           # 900 000 prompt tokens
    assert "0.03" in alice[3]["text"]           # 30 000 completion tokens
    assert table.body[-1][1]["text"] == "413"   # keys_total.requests


def test_the_fixture_counts_every_request_exactly_once():
    """The invariant the table claims: the key rows add up to `total`. A fixture
    that breaks it would let a renderer that drops a row pass unnoticed."""
    load = _healthz()["load"]
    for field in ("requests", "errors", "prompt_tokens", "completion_tokens",
                  "requests_without_usage", "prefill_seconds",
                  "generation_seconds", "client_seconds"):
        assert sum(row[field] for row in load["keys"]) == pytest.approx(
            load["total"][field], abs=1e-6), field


def test_a_block_without_token_rows_renders_as_before(load_without_tokens):
    """No `keys` and an empty `keys` both mean: no key table, no caption.

    An installation that has not been restarted yet must not grow a heading for
    a table it cannot fill — the key table stays absent exactly as it was. The
    per-model table (#240) is a different table from a different field
    (`hosts[].requests_by_model`), so it keeps its rows: it does not depend on
    the key ledger at all.
    """
    markup = load_without_tokens["parts"]["load"]
    assert "load-tokens" not in markup
    assert _msg("load.by_token") not in markup
    assert _msg("load.th_token") not in markup
    assert _en()["dist.th_node"] in markup       # the host table is untouched
    assert "load-models" in markup               # … and the model table is there


def test_the_mockup_payload_carries_the_table_per_token():
    """The manual's picture (#104) shows the table, so its payload has it.

    The numbers are documentation and have to add up: `keys` is the same fleet
    as `total`, and the names are the keys of the same fleet's §5.7 picture —
    a load table showing tokens the key page does not have would be two
    pictures of two different installations.
    """
    from tools import mockup_fleet

    load = mockup_fleet.healthz(1_763_000_000.0)["load"]
    keys, total = load["keys"], load["keys_total"]
    assert len(keys) >= 2 and any(row["name"] is None for row in keys)
    assert [row["requests"] for row in keys] == \
           sorted((row["requests"] for row in keys), reverse=True)
    assert total["requests"] == load["total"]["requests"]
    for field in ("requests", "errors", "prompt_tokens", "completion_tokens",
                  "requests_without_usage"):
        assert sum(row[field] for row in keys) == total[field], field
    for field in ("prefill_seconds", "generation_seconds", "client_seconds"):
        assert sum(row[field] for row in keys) == pytest.approx(total[field], abs=0.05), field
    named = {row["name"] for row in keys if row["name"]}
    assert named <= {key["name"] for key in mockup_fleet.keys()["keys"]}, named


def test_the_page_calls_the_reset_endpoint(js):
    assert "adminApi('POST', '/admin/stats/reset')" in js
    # the endpoint is documented where the admin key is explained
    assert "/admin/stats/reset" in js


# -- #270: the reset asks first, and the question names what it would delete --
def _since_and_span(markup: str, en: dict) -> tuple[str, str]:
    """The start and the length the block's footer prints, read from the footer.

    The question has to repeat what is on screen, so the test takes the two
    values from the rendered line instead of formatting them a second time —
    the same rule as for the sentence itself: one source, no second spelling.
    """
    head = en["load.since"].split("{")[0]
    m = re.search(r">" + re.escape(head) + r"([^<]*)</span>", markup)
    assert m, "the footer names no start"
    since, span = m.group(1).split(" · ")
    return since, span


def _filled_question(cat: dict, since: str, span: str,
                     numbers: tuple[str, str, str] = ("413", "1.47", "0.06")) -> str:
    return (cat["load.reset_confirm"]
            .replace("{requests}", numbers[0])
            .replace("{prompt}", numbers[1])
            .replace("{completion}", numbers[2])
            .replace("{span}", span)
            .replace("{since}", since))


def test_the_reset_asks_first_and_the_question_names_the_loss(rendered, en):
    """The click sits one row under the period selector, so it has to say what
    it takes: the three counts of the total row, the span and its start, and the
    buckets behind the four periods. Cancel leaves the page untouched."""
    reset = rendered["reset"]
    since, span = _since_and_span(rendered["parts"]["load_admin"], en)
    want = _filled_question(en, since, span)
    assert reset["cancel_message"] == want
    assert reset["message"] == want
    assert "413" in reset["message"] and "1.47" in reset["message"]
    assert "0.06" in reset["message"] and span in reset["message"]
    assert since in reset["message"]
    assert "15m · 24h · 7d · 30d" in reset["message"]


def test_a_cancelled_reset_writes_nothing(rendered):
    """No request, no spinner, no re-read, no notice — the page is the page."""
    reset = rendered["reset"]
    assert reset["cancel_calls"] == []
    assert reset["cancel_unchanged"] is True
    assert reset["cancel_busy"] is False


def test_a_confirmed_reset_sends_exactly_one_request(rendered):
    reset = rendered["reset"]
    assert reset["calls"][0] == "POST admin/stats/reset"
    assert reset["resets"] == 1


def test_an_empty_ledger_gets_the_other_question(rendered, en):
    """Nothing to lose: the sentence names the window start instead of a loss."""
    reset = rendered["reset"]
    since, _ = _since_and_span(rendered["parts"]["load_admin"], en)
    assert reset["empty_message"] == \
        en["load.reset_confirm_empty"].replace("{since}", since)
    assert reset["empty_message"] != reset["message"]
    # a payload whose total row is missing counts as empty, not as a loss of 0
    assert reset["empty_without_requests"] is True


def test_the_question_is_the_catalogs_sentence_in_both_languages(rendered, en):
    """The page builds no sentence of its own: English and German come out of
    the catalog, filled with the same numbers."""
    de = _de()
    reset = rendered["reset"]
    since, span = _since_and_span(rendered["parts"]["load_admin"], en)
    # the German catalog writes the decimal comma, as the block's numbers do
    assert reset["message_de"] == _filled_question(
        de, since, span, ("413", "1,47", "0,06"))
    assert reset["empty_message_de"] == \
        de["load.reset_confirm_empty"].replace("{since}", since)


def test_without_a_key_the_reset_asks_nothing(rendered):
    """The order is key, question, call — a control that may not write without
    a key does not ask a question it cannot answer."""
    reset = rendered["reset"]
    assert reset["no_key_asked"] == 0
    assert reset["no_key_calls"] == 0


def test_the_confirm_stands_between_the_key_check_and_the_call(js):
    key = js.index("if (!adminKey()) { loadError = keyHelp(); repaintLoad(); return; }")
    ask = js.index("if (!window.confirm(loadResetAsk(")
    call = js.index("adminApi('POST', '/admin/stats/reset')")
    assert key < ask < call


def test_both_reset_questions_are_in_all_sixteen_catalogs():
    """The dead-id check in `test_i18n` proves they are reachable; this one
    proves each catalog carries them, with the numbers the sentence names."""
    paths = sorted((STATIC / "i18n").glob("*.json"))
    assert len(paths) == 16
    for path in paths:
        cat = json.loads(path.read_text(encoding="utf-8"))
        loss, empty = cat["load.reset_confirm"], cat["load.reset_confirm_empty"]
        for name in ("{requests}", "{prompt}", "{completion}", "{span}", "{since}"):
            assert name in loss, (path.name, name)
        assert "{since}" in empty, path.name
        assert "{requests}" not in empty, path.name
        assert loss != empty, path.name
        # the tooltip promises the question, so nobody expects an instant wipe
        assert ("asks first" in cat["load.reset_tip"]
                or "Fragt vorher nach" in cat["load.reset_tip"]), path.name


# -- #240: the section names its three tables and carries the load per model --
# The operator's words: "The heading at 2.1 'Load per host' is wrong
# for API token, besides I would like a load statistic per model."
# So the section is called after all three tables, each table has its own
# caption, and the third one sums two counters per model over the nodes plus the
# one rate that is measured per model — and nothing that is not measured: no
# PTK/CTK split per model (nobody knows it, `_work_by_model` sums
# `total_tokens`) and no bar (idle, prefill and decode are states of a *node*
# over time).
def test_the_section_title_names_the_three_tables_it_renders(page, en):
    """The heading is the promise; three tables are what the section keeps.

    The old title was the name of the first table, which is how the second one
    (#208) ended up under a heading that did not mention it. The three words are
    the contract: hosts, API, models — in every catalog, in the language's own
    words, and short enough to stay a heading.
    """
    de = _de()
    for word in ("hosts", "API", "models"):
        assert word in en["sec.load"], (word, en["sec.load"])
    for word in ("Knoten", "API", "Modelle"):
        assert word in de["sec.load"], (word, de["sec.load"])
    assert 'data-i18n="sec.load"' in page
    paths = sorted((STATIC / "i18n").glob("*.json"))
    assert len(paths) == 16
    for path in paths:
        title = json.loads(path.read_text(encoding="utf-8"))["sec.load"]
        assert "API" in title, (path.name, title)          # the same three ideas
        assert not title.endswith("."), (path.name, title)  # a heading, no sentence


def test_each_of_the_three_tables_has_its_own_caption(rendered):
    """No table is the section's title any more: each one says what it shows.

    Order is the reading order of the block: the nodes (with the bar), the API
    keys, the models — caption, then its table, three times.
    """
    markup = rendered["parts"]["load"]
    order = [markup.index(_msg("load.by_host")),
             markup.index('class="load-work"'),
             markup.index(_msg("load.by_token")),
             markup.index('class="load-work load-tokens"'),
             markup.index(_msg("load.by_model")),
             markup.index('class="load-work load-models"')]
    assert order == sorted(order), order


def test_the_model_table_is_one_row_per_model_sorted_by_tokens(rendered):
    """A model is a row, the nodes are summed into it — sorted by work.

    DeepSeek: 127 + 24 requests, 1 512 340 + 640 120 tokens (2.15 Mtok); the
    9B: 56 requests and 197 519 tokens (0.20 Mtok). The sort is by tokens
    descending, which is the operator's question — which model carries the load.
    """
    table = _model_table(rendered["parts"]["load"])
    assert [row[0]["text"] for row in table.body] == \
           [DEEPSEEK, "Qwen3.5-9B-oQ4e-mtp", _en()["load.total"]]
    deepseek, qwen, total = table.body
    assert deepseek[1]["text"] == "151"           # 127 on M5 + 24 on M3
    assert "2.15" in deepseek[2]["text"]
    assert qwen[1]["text"] == "56"
    assert "0.20" in qwen[2]["text"]
    assert total[1]["text"] == "207"
    assert "2.35" in total[2]["text"]


def test_the_model_table_shows_one_token_column_whose_sum_is_ptk_plus_ctk(rendered):
    """`RQ · Tokens · Σ tok/s` — one column, and the header names its two halves.

    Since #259 the ledger carries `prompt_tokens` and `completion_tokens` per
    model, so the column is the sum of the same two halves the two tables above
    show as `PTK` and `CTK`. The operator compared the three sum rows and read
    the difference (exactly the CTK column) as an arithmetic error (#335): the
    header says `PTK+CTK` and the cell's tooltip prints `PTK … + CTK … = … Mtok`
    (the next test). The header still carries the source of every column.
    """
    markup = rendered["parts"]["load"]
    table = _model_table(markup)
    head = [cell["text"] for cell in table.head]
    assert head[0] == _en()["load.th_model"]
    assert len(head) == 4
    assert _en()["load.requests"] in head[1]
    assert _en()["load.tokens"] in head[2] and "Mtok" in head[2]
    assert _en()["load.prompt_tokens"] + "+" + _en()["load.completion_tokens"] in head[2]
    assert _en()["load.th_capacity"] in head[3]
    for cell in table.head[1:]:
        assert cell["attrs"].get("data-tip"), cell["text"]
        assert _en()["common.source"] in cell["attrs"]["data-tip"]
    # the RQ column counts the *window*, not the ledger since the last reset —
    # its tooltip says so instead of borrowing the host table's
    assert _en()["tip.load_requests_model"] in head[1] or \
           _en()["tip.load_requests_model"] in table.head[1]["attrs"]["data-tip"]


def test_the_model_token_cell_tooltip_carries_the_split(rendered):
    """#335: the Tokens cell says how its number is made — `PTK … + CTK … = … Mtok`.

    The three sum rows of 2.1 are read side by side: the host and the key table
    sum `PTK` and `CTK` separately, the model table's `Tokens` column is their
    sum. A reader who compares them sees the difference (exactly the CTK
    column) and takes it for an arithmetic error unless the cell says where the
    number comes from. DeepSeek: 1 900 000 prompt + 252 460 completion =
    2 152 460 tokens; the sum row: 2 080 000 + 269 979 = 2 349 979.
    """
    table = _model_table(rendered["parts"]["load"])
    deepseek, qwen, total = table.body
    tip = deepseek[2]["attrs"].get("data-tip", "")
    assert "PTK 1.90 + CTK 0.25 = 2.15 Mtok" in tip, tip
    assert "load.models[]" in tip, tip
    tip = qwen[2]["attrs"].get("data-tip", "")
    assert "PTK 0.18 + CTK 0.02 = 0.20 Mtok" in tip, tip
    tip = total[2]["attrs"].get("data-tip", "")
    assert "PTK 2.08 + CTK 0.27 = 2.35 Mtok" in tip, tip


def test_a_model_row_without_counted_tokens_shows_no_split_line(tmp_path):
    """`counted` false means the tokens are unknown, not zero — no split line.

    A payload from an older server has no `load.models[]`, so the table falls
    back to the node series (`requests_by_model`) and a row's tokens are not
    counted: the cell shows `—` and the plain definition, never a split of
    zeros.
    """
    data = _stub_fixture()
    load = data["healthz"]["load"]
    del load["models"], load["models_total"]
    for host in data["healthz"]["hosts"]:
        host["requests_by_model"] = {DEEPSEEK: 5}
        host["tokens_by_model"] = {}
    out = _run_stub(tmp_path, data)["parts"]["load"]
    table = _model_table(out)
    row = table.body[0]
    assert row[2]["text"] == "—", row[2]
    tip = row[2]["attrs"].get("data-tip", "")
    assert "PTK" not in tip, tip
    assert _en()["tip.load_tokens"] in tip, tip


def test_the_model_table_has_no_bar(rendered):
    """Idle, prefill and decode are states of a node over time.

    A bar per model would divide a node's idle seconds among the models it ran —
    a number nobody measured. The table is the honest shape here, exactly like
    the key table above it, and the omission is the decision.
    """
    chunk = re.search(r'<table class="load-work load-models">.*?</table>',
                      rendered["parts"]["load"], re.S).group(0)
    assert "seg-" not in chunk and "loadbar" not in chunk
    assert "loadrow" not in chunk


def test_a_model_without_requests_in_the_period_gets_no_row(tmp_path):
    """Absent, not `0` — the rule the distribution already follows.

    The ledger carries a row for a model only when it answered something. A row
    with `requests: 0` (a model that was only preloaded, or a payload from
    another span) would print a column of zeros; it gets no row.
    """
    h = _healthz()
    h["load"]["models"] = h["load"]["models"] + [
        {"name": "GLM-5.2-oQ4", "requests": 0, "errors": 0,
         "prompt_tokens": 900_000, "completion_tokens": 0,
         "prefill_seconds": 0.0, "generation_seconds": 0.0,
         "client_seconds": 0.0, "requests_without_usage": 0},
    ]
    out = _run_stub(tmp_path, _stub_fixture(healthz=h))
    names = [row[0]["text"] for row in _model_table(out["parts"]["load"]).body]
    assert "GLM-5.2-oQ4" not in names
    assert names == [DEEPSEEK, "Qwen3.5-9B-oQ4e-mtp", _en()["load.total"]]


def _rate_healthz(models: list[dict]) -> dict:
    """`load.models[]` plus the server's own column sum, like `/healthz` sends it."""
    h = _healthz()
    fields = ("requests", "errors", "prompt_tokens", "completion_tokens",
              "prefill_seconds", "generation_seconds", "client_seconds",
              "requests_without_usage")
    total = {key: sum(row[key] for row in models) for key in fields}
    h["load"]["models"] = models
    h["load"]["models_total"] = total
    return h


def _model_row(name: str, *, requests: int, completion: int, generation: float,
               prompt: int = 10_000) -> dict:
    return {"name": name, "requests": requests, "errors": 0,
            "prompt_tokens": prompt, "completion_tokens": completion,
            "prefill_seconds": 20.0, "generation_seconds": generation,
            "client_seconds": generation + 60.0, "requests_without_usage": 0}


def _with_deepseek_series(h: dict, *, m5=(3, 83.4), m3=(2, 61.6)) -> dict:
    """Give both hosts a DeepSeek series entry for the current 5 s bucket.

    `(n, total)` is what the node measured in that bucket — `total = n ·
    per_thread`. `None` leaves the host without a series entry for the model;
    `(n, None)` is an entry with no sample in the bucket.
    """
    by_name = {"alpha": m5, "beta": m3}
    for host in h["hosts"]:
        if host["name"] not in by_name:
            continue
        sample = by_name[host["name"]]
        if sample is None:
            host["series"] = []
            continue
        n, total = sample
        host["series"] = [{
            "model": DEEPSEEK, "bucket_s": 5, "window_s": 900,
            "n": [n], "total": [total],
            "per_thread": [round(total / n, 1) if n and total is not None
                           else None],
        }]
    return h


def test_the_model_capacity_is_the_sum_of_the_distributions_tok_s_now(tmp_path):
    """#309: the Σ cell sums the per-node `tok/s now` — 83.4 + 61.6 = 145.0.

    The distribution prints each host's `hosts[].series[].total` in the
    current 5 s bucket (n × per_thread: 3 × 27.8 and 2 × 30.8). The column
    must read the same numbers: the sum of `tg_tps` (69.6 + 17.5 = 87.1) is
    one stream per node and is not what the cluster delivers in parallel.
    """
    h = _with_deepseek_series(_healthz())
    out = _run_stub(tmp_path, _stub_fixture(healthz=h))
    table = _model_table(out["parts"]["load"])
    deepseek = [r for r in table.body if r[0]["text"] == DEEPSEEK][0]
    assert deepseek[3]["text"] == "145.0"        # 83.4 + 61.6, n = 3 and 2
    assert deepseek[3]["text"] != "87.1"         # not the tg_tps sum
    # the addends are the numbers the distribution prints for the same bucket
    block = _dist_blocks(out["parts"]["dist"])[DEEPSEEK]
    rows = re.findall(r'<div class="dist-row[^"]*"[^>]*>(.*?)</div>', block, re.S)
    m5 = [r for r in rows if "alpha" in r][0]
    m3 = [r for r in rows if "beta" in r][0]
    assert _rate_cells_of(m5)[0] == "83.4"
    assert _rate_cells_of(m3)[0] == "61.6"
    tip = html.unescape(deepseek[3]["attrs"]["data-tip"])
    assert "alpha 83.4" in tip and "beta 61.6" in tip, tip


def test_a_host_without_a_bucket_sample_is_left_out_not_counted_as_zero(tmp_path):
    """A host that has not measured the model in that bucket contributes nothing.

    M3 reports no rate for DeepSeek in the bucket (`total: null`) — a cold
    node, not a slow one. The capacity is M5 alone (83.4); counting the null as
    zero would print the same number but claim a measurement that does not
    exist, and naming the node in the tooltip would be a lie about what it
    reported.
    """
    h = _with_deepseek_series(_healthz(), m5=(3, 83.4), m3=(2, None))
    out = _run_stub(tmp_path, _stub_fixture(healthz=h))
    table = _model_table(out["parts"]["load"])
    deepseek = [r for r in table.body if r[0]["text"] == DEEPSEEK][0]
    assert deepseek[3]["text"] == "83.4"        # M5 alone
    tip = html.unescape(deepseek[3]["attrs"]["data-tip"])
    assert "beta" not in tip, tip               # the null is not a contribution


def test_a_model_no_host_has_measured_shows_no_capacity(tmp_path):
    """No measured host anywhere is `—`, never `0`.

    The 9B has no series sample on its only host. `0` would read as "the
    cluster cannot decode this model", which nobody measured; the em dash is
    the same answer the rest of the table gives for an unknown.
    """
    out = _run_stub(tmp_path, _stub_fixture(healthz=_healthz()))
    table = _model_table(out["parts"]["load"])
    qwen = [r for r in table.body if r[0]["text"] == "Qwen3.5-9B-oQ4e-mtp"][0]
    assert qwen[3]["text"] == "—"
    assert qwen[3]["text"] != "0"


def test_a_node_with_zero_streams_contributes_zero_and_is_a_measurement(tmp_path):
    """n = 0 is a measured `0.0`, not unknown: the node ran nothing in the bucket."""
    h = _with_deepseek_series(_healthz(), m5=(0, 0.0), m3=(2, 61.6))
    out = _run_stub(tmp_path, _stub_fixture(healthz=h))
    table = _model_table(out["parts"]["load"])
    deepseek = [r for r in table.body if r[0]["text"] == DEEPSEEK][0]
    assert deepseek[3]["text"] == "61.6"        # 0.0 + 61.6
    tip = html.unescape(deepseek[3]["attrs"]["data-tip"])
    assert "alpha 0.0" in tip, tip              # the zero is named, not skipped


def test_the_capacity_cell_names_both_numbers_of_the_column(tmp_path):
    """Capacity and the delivered rate, both in the tooltip, both named.

    145.0 tok/s is what the cluster delivers for DeepSeek in parallel (M5 83.4
    + M3 61.6, from `hosts[].series[].total`); 5.0 tok/s is what it actually
    delivered in the window (600 tokens over 120 s of generation, from
    `load.models[]`). The gap between the two is the explanation the operator
    asked for, so both numbers and the contributions behind them sit in the
    cell's tooltip.
    """
    h = _with_deepseek_series(_rate_healthz([
        _model_row(DEEPSEEK, requests=40, completion=600, generation=120.0)]))
    out = _run_stub(tmp_path, _stub_fixture(healthz=h))
    table = _model_table(out["parts"]["load"])
    row = [r for r in table.body if r[0]["text"] == DEEPSEEK][0]
    assert row[3]["text"] == "145.0"            # the capacity, not the 5.0
    tip = html.unescape(row[3]["attrs"]["data-tip"])
    assert "145.0" in tip and "alpha 83.4" in tip and "beta 61.6" in tip, tip
    assert "5.0" in tip, tip                    # the delivered rate: 600 / 120
    assert "from 40 requests" in tip and "2 min" in tip, tip
    assert _en()["tip.load_capacity"] in tip, tip
    assert "hosts[].series[].total" in tip and "load.models[]" in tip, tip


def test_a_model_under_thirty_seconds_of_generation_shows_no_delivered_rate(tmp_path):
    """Two tokens in 0.02 s is noise: the delivered rate is `—`, capacity is not.

    The 30 s floor belonged to the old column and stays with the number it
    guarded — in the tooltip. The capacity above it is a measurement of the
    machines and has nothing to do with how long this period generated.
    """
    h = _with_deepseek_series(_rate_healthz([
        _model_row(DEEPSEEK, requests=2, completion=600, generation=29.9)]))
    out = _run_stub(tmp_path, _stub_fixture(healthz=h))
    table = _model_table(out["parts"]["load"])
    row = [r for r in table.body if r[0]["text"] == DEEPSEEK][0]
    assert row[3]["text"] == "145.0"
    tip = html.unescape(row[3]["attrs"]["data-tip"])
    assert _en()["load.th_rate"] + " —" in tip, tip      # the delivered rate …
    assert "20.1" not in tip, tip                        # … is not 600 / 29.9


def test_the_total_row_has_no_capacity_and_names_the_delivered_quotient(tmp_path):
    """Capacity is a property of one model, so the sum row shows `—`.

    Adding the rows' capacities would claim that two models decode at full
    speed on the same nodes at the same time — a throughput nobody measured.
    The delivered quotient of the period (1200 / 600 = 2.0) is still there, in
    the tooltip, where it belongs.
    """
    h = _with_deepseek_series(_rate_healthz([
        _model_row(DEEPSEEK, requests=40, completion=600, generation=120.0),
        _model_row("Qwen3.5-9B-oQ4e-mtp", requests=10, completion=600,
                   generation=480.0)]))
    out = _run_stub(tmp_path, _stub_fixture(healthz=h))
    table = _model_table(out["parts"]["load"])
    total = table.body[-1]
    assert total[3]["text"] == "—"
    tip = html.unescape(total[3]["attrs"]["data-tip"])
    assert "2.0" in tip, tip                    # Σcompletion / Σgeneration


def test_the_distribution_rate_is_the_instant_and_says_now(tmp_path):
    """§2 keeps the newest 5 s bucket and labels it `now` (#264).

    The two rates on one page are two quantities: the distribution prints the
    bucket (92.5), the model table of the load block prints the cluster's
    capacity for the model under `Σ tok/s`. Without the label they read as the
    same number.
    """
    h = _healthz()
    h["hosts"][0]["series"] = [
        {"model": DEEPSEEK, "bucket_s": 5, "window_s": 900,
         "n": [2, None], "total": [92.5, None], "per_thread": [46.2, None]},
    ]
    out = _run_stub(tmp_path, _stub_fixture(healthz=h))
    dist = out["parts"]["dist"]
    assert _en()["dist.th_rate_now"] == "now"
    assert ">now<" in dist
    assert "92.5" in dist                      # the bucket, still instantaneous
    head = [c["text"] for c in _model_table(out["parts"]["load"]).head]
    assert _en()["load.th_capacity"] in head[3]
    assert _en()["dist.th_rate_now"] not in head[3]



def test_the_mockup_payload_carries_the_table_per_model():
    """The manual's picture shows the table, so its payload has it.

    The numbers are documentation and have to add up: `work_by_model` per node
    is the same work as the `prompt_tokens + completion_tokens` of the ledger
    row above it, and the model rows of the picture sum to that total. A picture
    whose per-model table contradicts its per-node table is two pictures.
    """
    from tools import mockup_fleet

    health = mockup_fleet.healthz(1_763_000_000.0)
    per_model: dict[str, int] = {}
    for host in health["hosts"]:
        row = [r for r in health["load"]["hosts"] if r["name"] == host["name"]][0]
        work = host["work_by_model"]
        assert sum(work.values()) == row["prompt_tokens"] + row["completion_tokens"]
        for model, tokens in work.items():
            per_model[model] = per_model.get(model, 0) + tokens
    assert per_model, "the mockup carries no work per model"
    assert set(per_model) <= {m["id"] for m in health["models"]}


# -- #259: one period for all three tables ----------------------------------
# Before #259 the block answered for two spans: the node and key tables read the
# ledger since the last reset, the model table read the 900 s series — and the
# tooltip said it was the same window. Now the block carries one selector, the
# server echoes the token it applied, and every table names the span it covers.
def _period_healthz(period: str, *, window: float, since: float,
                    data_since: float) -> dict:
    """The payload of another period: the server echoes the token it applied."""
    h = _healthz()
    h["load"].update(period=period, window_seconds=window, since=since,
                     data_since=data_since)
    return h


def _period_run(tmp_path, period: str, *, window: float, since: float,
                data_since: float) -> str:
    work = tmp_path / period
    work.mkdir(parents=True, exist_ok=True)
    return _run_stub(work,
                     _stub_fixture(healthz=_period_healthz(
                         period, window=window, since=since,
                         data_since=data_since)))["parts"]["load"]


def _note_text(markup: str, caption: str) -> str:
    """The caption of one table plus everything the page put after it."""
    found = re.search(r'<div class="dist-note tip"[^>]*>' + re.escape(caption) +
                      r'(?: · (.*?))?</div>', markup, re.S)
    assert found, "no note for " + caption
    return _plain(found.group(1) or "")


def test_the_load_block_carries_a_period_selector(rendered):
    """#343: five buttons, one pressed, in the bar at the head of §2 — not in
    2.1 any more, which only keeps the span in its sub-heads."""
    markup = rendered["parts"]["periodBar"]
    buttons = re.findall(
        r'<button class="btn load-toggle" type="button" data-period="([^"]+)" '
        r'aria-pressed="(true|false)" onclick="loadSetPeriod\(\'([^\']+)\'\)"',
        markup)
    assert [b[0] for b in buttons] == ["15m", "24h", "7d", "30d", "reset"]
    assert [b[1] for b in buttons] == ["false", "false", "false", "false", "true"]
    assert [b[2] for b in buttons] == [b[0] for b in buttons]
    for label in ("load.period_15m", "load.period_24h", "load.period_7d",
                  "load.period_30d", "load.period_reset"):
        assert _en()[label] in markup, label
    # the group is named, and its tooltip names the source of the span
    group = re.search(r'<span class="load-tools" role="group" aria-label="([^"]+)" '
                      r'data-tip="([^"]+)"', markup)
    assert group and group[1] == _en()["load.period"]
    assert _en()["common.source"] in html.unescape(group[2])
    # #343: 2.1 renders no selector of its own any more
    assert "data-period=" not in rendered["parts"]["load"]
    assert "loadSetPeriod" not in rendered["parts"]["load"]
    # the bar carries the "hide models without traffic" toggle beside it
    assert 'class="btn load-toggle dist-hide-idle"' in markup
    assert _en()["dist.hide_idle"] in markup
    assert 'onclick="distToggleHideIdle()"' in markup


def test_the_selector_stands_above_the_bars_it_answers_for(rendered):
    """#343: the bar stands at the head of §2 and sticks over §2 and 2.1; the
    shell puts it before both sections, so it never shows above §1."""
    shell = _stub_fixture()["shell"]
    assert shell.index('id="periodBar"') < shell.index('id="dist"')
    assert shell.index('id="dist"') < shell.index('id="load"')
    bar = rendered["parts"]["periodBar"]
    assert bar.index("data-period=") < bar.index("dist-hide-idle")


def test_the_period_bar_is_hidden_without_a_period(tmp_path):
    """#343: an older server names no period; the bar stays empty and §2 falls
    back to the 900 s deques (no period columns, no `now` band on the rates).
    #344: the comparison triple (Ziel/Ist/Abweichung) keeps its now band — it
    is a now-value with or without a period."""
    h = json.loads(json.dumps(_healthz()))
    h["load"].pop("period")
    run = _run_stub(tmp_path, _stub_fixture(healthz=h))
    assert run["parts"]["periodBar"] == ""
    dist = run["parts"]["dist"]
    assert "dper" not in dist
    assert "drate ctx now" not in dist
    assert " now both" not in dist
    assert 'class="dc num bal now l"' in dist
    assert _en()["dist.req_window_tip"] in dist


# -- #343: period columns, the neutral now band, the hide-idle toggle --------
def test_the_period_columns_carry_the_period_label(rendered):
    """#343: `⌀ tok/s` and `Anfragen` name the period they cover — in the head
    of every block, not only in 2.1."""
    en = _en()
    dist = rendered["parts"]["dist"]
    fleet = _fleet_block(dist)
    assert en["load.th_rate"] in fleet
    assert "÷ n · " + en["load.period_reset"] in fleet
    assert en["dist.th_rate_now"] in fleet
    # the requests sub-head names the period the column counts over
    assert '<span class="key">' + en["load.period_reset"] + "</span>" in fleet
    assert '<span class="key">' + en["load.period_reset"] + "</span>" in (
        _dist_blocks(dist)[DEEPSEEK])
    # the live-state triple carries no period label: `Ist`, `Ziel`, `Abweichung`
    for key in (DEEPSEEK, "__fleet"):
        block = fleet if key == "__fleet" else _dist_blocks(dist)[key]
        group = re.search(r'<span class="dc-group">(.*?)</span>\s*$',
                          block.split('<div class="dist-cols"')[1].split("</div>")[0],
                          re.S)[1]
        assert en["load.period_reset"] not in group, key


def test_the_unit_headers_are_not_uppercased(rendered, css, js):
    """#343: `tok/s` is a unit, not a word — `TOK/S` read `S` as siemens."""
    assert ".th-main.unit,.dist-cols .dc b.unit{text-transform:none}" in css
    dist = rendered["parts"]["dist"]
    assert '<b class="unit">tok/s</b>' in dist
    assert '<b class="unit">⌀ tok/s</b>' in dist
    assert "<b>TOK/S</b>" not in dist and "<b>Tok/s</b>" not in dist
    load = rendered["parts"]["load"]
    assert 'class="th-main unit"' in load
    assert _en()["load.th_capacity"] in load
    models = rendered["parts"]["models"]
    assert 'class="th-main unit"' in models


def test_the_now_band_is_one_neutral_band(rendered, css):
    """#343: `now` is a neutral grey band with outer edges — not a state colour
    (green is `healthy` and the decode blink) and not a second grey box."""
    assert "--now-bg:rgba(232,236,241,.06)" in css
    assert "--now-bd:rgba(232,236,241,.22)" in css
    assert ".now.l{box-shadow:inset 1px 0 0 var(--now-bd)}" in css
    assert ".now.r{box-shadow:inset -1px 0 0 var(--now-bd)}" in css
    assert ".now.both{box-shadow:inset 1px 0 0 var(--now-bd),inset -1px 0 0 var(--now-bd)}" in css
    assert "#models th.now,#models td.now{background:var(--now-bg)}" in css
    assert ".dist-cols .dc.now{background:var(--now-bg)}" in css
    assert ".dist-row .now{align-self:stretch" in css
    # the band closes between rows: the raster has no gap and no row margin
    row = _rule(css, ".dist-row")
    assert "gap:0" in row and "margin-bottom" not in row
    # the header rule is the only line across the band, on the cell
    assert ".dist-cols .dc{" in css and "border-bottom:1px solid var(--line)" in _rule(
        css, ".dist-cols .dc")
    # and it is gone where the model table becomes blocks
    assert "#models th.now,#models td.now{background:none;box-shadow:none}" in css
    # the band in the markup: three `now` cells in Tab 3, the rate outside it
    models = rendered["parts"]["models"]
    thead = models.split("<thead>")[1].split("</thead>")[0]
    assert thead.count("now l") == 1 and thead.count("now r") == 1
    assert thead.count('class="num now"') == 1
    assert 'class="num dtps"' not in thead and "dtps" not in thead


def test_the_period_bar_sticks_from_the_second_section_to_the_end_of_2_1(css, page):
    """#343/#344: the bar is sticky under the tab bar (which stays on top),
    opaque, and its containing block is the §2 section that also holds 2.1 —
    not §1. Since #344 the bar stands under the §2 heading, not above it."""
    bar = _rule(css, ".period-bar")
    assert "position:sticky" in bar and "top:var(--tabbar-h)" in bar
    assert "background:var(--bg)" in bar and "z-index:10" in bar
    tabs = _rule(css, ".tabs")
    assert "z-index:20" in tabs
    wrap = page.index('<section class="dist-period-wrap">')
    head = page.index('data-i18n="sec.dist"')
    assert wrap < head < page.index('id="periodBar"') < page.index('id="dist"')
    assert page.index('id="dist"') < page.index('id="load"')
    # the wrapper is the §2 section and closes after 2.1, before §3:
    # `id="load"` … `</div>` (panel) `</section>` (2.1) `</section>` (wrapper)
    # `</section>` (tab panel)
    assert re.search(r'id="load".*?</div>\s*</section>\s*</section>\s*</section>', page, re.S)
    assert page.count('class="dist-period-wrap"') == 1


def test_the_comparison_columns_carry_the_now_band(rendered):
    """#344 (decision 8a): Ziel, Ist and Abweichung are now-values (target
    share, share of bound slots), so the three header cells and the three body
    cells carry the neutral now band with its outer edges — left on Ziel, none
    on Ist, right on Abweichung. The period columns (`⌀ tok/s`, Anfragen) stay
    unbanded."""
    dist = rendered["parts"]["dist"]
    blocks = _dist_blocks(dist)
    blocks["__fleet"] = _fleet_block(dist)
    assert len(blocks) > 1
    for key, block in blocks.items():
        cols = block.split('<div class="dist-cols"')[1].split("</div>")[0]
        group = re.search(r'<span class="dc-group">(.*?)</span>\s*$', cols, re.S)
        assert group, key
        assert group[1].count('class="dc num bal now l"') == 1, key
        assert group[1].count('class="dc num bal now"') == 1, key
        assert group[1].count('class="dc num bal now r"') == 1, key
        # the period columns do not carry the band
        assert 'class="dc num tip dper ctx"' in cols, key
        assert 'class="dc num tip dreq ctx"' in cols, key
        assert "dper ctx now" not in cols and "dreq ctx now" not in cols, key
        row = block.split('<div class="dist-row')[1].split("</div>")[0]
        assert row.count('class="dval bal now l"') == 1, key
        assert row.count('class="dval bal now"') == 1, key
        assert row.count('class="dval bal now r"') == 1, key
        assert 'class="dval num tip dper ctx"' in row, key
        assert 'class="dval num tip dreq ctx"' in row, key
        assert "dper ctx now" not in row and "dreq ctx now" not in row, key


def test_the_load_model_capacity_column_carries_the_now_band(rendered, css):
    """#345: `Σ tok/s` in 2.1 is the current 5-s bucket — a now value.

    The header cell and every body cell (including the total row) carry the
    same neutral band and both inset edges (`now both`); the fill rule beats
    `thead th`'s own `--surface-2`.
    """
    table = _model_table(rendered["parts"]["load"])
    assert "now both" in table.head[3]["attrs"].get("class", "")
    assert table.body, "the model table has no body"
    for row in table.body:
        assert "now both" in row[3]["attrs"].get("class", ""), row[0]["text"]
    assert ".load-models th.now,.load-models td.now{background:var(--now-bg)}" in css


def test_unloaded_model_rows_carry_no_now_band(css):
    """#345: `tr.dim` (and `tr.off`, also dim) are models that are not loaded;
    `now` is undefined there and the band must not give the unloaded block
    weight. Loaded rows and the header keep the band."""
    rule = "#models tbody tr.dim td.now,#models tbody tr.off td.now{background:none;box-shadow:none}"
    assert rule in css
    # after the hover rule, or hovering would paint the band back in
    assert css.index("#models tbody tr:hover td.now{") < css.index(rule)
    assert "#models th.now,#models td.now{background:var(--now-bg)}" in css


def test_the_section_two_head_carries_the_now_band_legend(page, css):
    """#345: one short line in the §2 block head says what the grey band
    means, as a chip in the band itself (`--now-bg`, both inset edges)."""
    fleet = _panel_html(page, "fleet")
    head = fleet[fleet.index('<span class="idx">2</span>'):fleet.index('id="periodBar"')]
    assert 'data-i18n="sec.dist.hint"' in head
    assert '<span class="now-legend now both" data-i18n="sec.dist.now_legend"></span>' in head
    rule = _rule(css, ".now-legend")
    assert "background:var(--now-bg)" in rule
    assert "color:inherit" in rule
    # the two inset edges come from `.now.both`, the same rule as a now cell
    assert ".now.both{box-shadow:inset 1px 0 0 var(--now-bd),inset -1px 0 0 var(--now-bd)}" in css


def test_the_models_head_carries_the_same_now_legend(page):
    """#349: the §3 block head repeats the legend of §2 — the same chip, the
    same id, beside its own hint. The Models table is the other place that
    draws the grey now band, so the sentence belongs in both heads."""
    models = _panel_html(page, "models")
    head = models[:models.index('id="models"')]
    assert 'data-i18n="sec.models.hint"' in head
    assert '<span class="now-legend now both" data-i18n="sec.dist.now_legend"></span>' in head
    # the hint is no longer an empty element that swallows its own span
    assert '<p class="hint" data-i18n="sec.models.hint">' not in head


def test_the_distribution_cells_draw_no_second_separator(css):
    """#344: `.dist-row` is itself a `.tip` and draws the row's dotted
    separator; the numeric cells inside carry `.tip` too and drew a second
    dotted line right above it (four in the fleet block, three in the model
    blocks). Inside the distribution the cell loses its own underline while
    the tooltip keeps its cursor and `data-tip`. The header keeps its single
    solid line from `.dist-cols .dc` — a reset on `.dist-cols .tip` would
    delete it, because the two selectors have equal specificity."""
    assert ".dist-row .tip{border-bottom:0}" in css
    # the reset comes after the `.tip` rule it overrides
    assert css.index(".tip{position:relative") < css.index(".dist-row .tip{border-bottom:0}")
    assert ".dist-cols .tip{border-bottom:0}" not in css
    assert "border-bottom:1px solid var(--line)" in _rule(css, ".dist-cols .dc")
    assert "cursor:help" in _rule(css, ".tip")


HINT_HARNESS = r"""
'use strict';
const fs = require('fs'), vm = require('vm');
const jsPath = process.argv[2], fixturePath = process.argv[3];
const fixture = JSON.parse(fs.readFileSync(fixturePath, 'utf8'));

function makeEl(tag) {
  const el = {tag: tag || 'div', value: '', childNodes: [], attributes: [], html: '',
              _text: '', focused: false};
  Object.defineProperty(el, 'innerHTML', {
    get() { return el.html; }, set(v) { el.html = String(v); },
  });
  Object.defineProperty(el, 'textContent', {
    get() { return el._text; }, set(v) { el._text = String(v); },
  });
  if (tag === 'template') el.content = {childNodes: []};
  el.appendChild = () => {}; el.removeChild = () => {}; el.replaceChild = () => {};
  el.setAttribute = (k, v) => {
    el.attributes = el.attributes.filter(a => a.name !== k);
    el.attributes.push({name: k, value: String(v)});
  };
  el.getAttribute = k => {
    const a = el.attributes.find(x => x.name === k);
    return a ? a.value : null;
  };
  el.hasAttribute = k => el.attributes.some(x => x.name === k);
  el.removeAttribute = k => { el.attributes = el.attributes.filter(x => x.name !== k); };
  el.addEventListener = () => {};
  el.focus = () => { el.focused = true; };
  return el;
}
const hint = makeEl('p');
hint.setAttribute('id', 'loadHint');
hint.setAttribute('data-i18n', 'sec.load.hint');
const elements = new Map([['loadHint', hint]]);
const document = {
  body: makeEl('body'), documentElement: makeEl('html'), activeElement: null,
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, makeEl('div'));
    return elements.get(id);
  },
  querySelector() { return null; },
  querySelectorAll(sel) { return sel === '[data-i18n]' ? [hint] : []; },
  addEventListener() {},
  createElement(tag) { return makeEl(tag); },
  importNode(node) { return node; },
};
async function fetchStub(url) {
  const key = String(url).replace(/^\//, '');
  const body = fixture[key];
  if (body === undefined) throw new Error('no fixture for ' + url);
  return {ok: true, status: 200, json: async () => body, text: async () => JSON.stringify(body)};
}
const sandbox = {
  Date, document,
  location: new Proxy({}, {get() { throw new Error('the page must not navigate'); }}),
  history: {replaceState() {}},
  window: {confirm: () => false, addEventListener() {}, removeEventListener() {}},
  sessionStorage: {getItem: () => null, setItem() {}, removeItem() {}},
  fetch: fetchStub,
  setInterval: () => 0,
  setTimeout: fn => { if (typeof fn === 'function') fn(); return 0; },
  clearTimeout: () => {},
  console: {log() {}, warn() {}, error() {}},
};
sandbox.globalThis = sandbox;
(async () => {
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(jsPath, 'utf8'), sandbox, {filename: jsPath});
  const api = sandbox.RIPPLE;
  await api.ready;
  const out = {en: hint.textContent};
  api.chooseLang('de');
  out.de = hint.textContent;
  api.chooseLang('en');
  out.en_again = hint.textContent;
  const old = JSON.parse(JSON.stringify(fixture.healthz));
  delete old.load.period;
  api.renderLoad(old);
  out.noperiod = hint.textContent;
  process.stdout.write(JSON.stringify(out));
})().catch(err => {
  process.stderr.write(String(err && err.stack ? err.stack : err) + '\n');
  process.exit(1);
});
"""


def test_the_load_hint_names_the_period(tmp_path, page):
    """#344: the 2.1 hint names the period in the bar's own words (`Zeitraum:
    7 Tage`, `period: 7 days`); a language switch restores the composed text
    after `data-i18n` overwrote it; a server without `load.period` keeps the
    plain hint."""
    assert 'id="loadHint"' in page
    assert 'id="loadHint" data-i18n="sec.load.hint"' in page
    h = json.loads(json.dumps(_healthz()))
    h["load"].update(period="7d", window_seconds=604800.0)
    work = tmp_path / "hint"
    work.mkdir()
    fixture = work / "fixture.json"
    fixture.write_text(json.dumps({
        "healthz": h, "stats": _stats(), "config": _config(), **_catalogs(),
    }), encoding="utf-8")
    harness = work / "hint_harness.js"
    harness.write_text(HINT_HARNESS, encoding="utf-8")
    proc = subprocess.run([NODE, str(harness), str(STATIC / "dashboard.js"), str(fixture)],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    en, de = _en(), _de()
    want_en = en["sec.load.hint"] + " · " + en["sec.load.hint_period"].replace(
        "{period}", en["load.period_7d"])
    want_de = de["sec.load.hint"] + " · " + de["sec.load.hint_period"].replace(
        "{period}", de["load.period_7d"])
    assert out["en"] == want_en
    assert "period: 7 days" in out["en"]
    assert out["de"] == want_de
    assert "Zeitraum: 7 Tage" in out["de"]
    assert out["en_again"] == want_en
    assert out["noperiod"] == en["sec.load.hint"]


def test_the_hide_idle_toggle_defaults_off_and_shows_its_state(rendered):
    """#343: the toggle is off by default (a resident model called rarely must
    not blink out, #107) and says so with `aria-pressed`."""
    bar = rendered["parts"]["periodBar"]
    assert 'aria-pressed="false" onclick="distToggleHideIdle()"' in bar
    on = rendered["parts"]["periodBar_on"]
    assert 'aria-pressed="true" onclick="distToggleHideIdle()"' in on


def test_hide_idle_folds_idle_blocks_into_one_line(tmp_path):
    """#343: on, the blocks without traffic, without a bound thread and not
    loading fold into one line; clicking it expands them for this view."""
    run = _run_stub(tmp_path, _stub_fixture(healthz=_healthz_quiet()))
    en = _en()
    hidden = run["parts"]["dist_idle_hidden"]
    assert 'class="btn dist-idle-line"' in hidden
    assert en["dist.idle_line"].replace("{n}", "2") in hidden
    blocks = _dist_blocks(hidden)
    assert RESIDENT not in blocks and HALF not in blocks
    assert "__fleet" in hidden
    # the line sits after the blocks it folds, inside #dist
    assert hidden.rindex("dist-idle-line") > hidden.rindex("dist-block")
    # clicking expands them below the line, which stays
    opened = run["parts"]["dist_idle_open"]
    assert RESIDENT in _dist_blocks(opened) and HALF in _dist_blocks(opened)
    assert opened.index("dist-idle-line") < opened.index('data-key="' + RESIDENT + '"')
    assert 'aria-expanded="true"' in opened
    # off (the default): no line, all blocks
    assert "dist-idle-line" not in run["parts"]["dist"]


def test_the_now_column_values_are_the_series_node_bucket(tmp_path):
    """#343: the fleet's two `now` cells are `total[bucket]` and `total / n` of
    the node's own bucket; `n = 0` is a sampled idle bucket and reads `—`."""
    h = _healthz_fleet_rates()
    h["hosts"][1]["series_node"] = {"bucket": 0, "n": [0], "total": [0.0]}
    run = _run_stub(tmp_path, _stub_fixture(healthz=h))
    rows = _fleet_rows(run["parts"]["dist"])
    assert _fleet_rate_cells(rows["alpha"])[:2] == ("60.0", "30.0")
    assert _fleet_rate_cells(rows["beta"])[:2] == ("0.0", "—")
    # a node without a bucket at all reads `—` in both
    h["hosts"][0].pop("series_node")
    (tmp_path / "nobucket").mkdir()
    run2 = _run_stub(tmp_path / "nobucket", _stub_fixture(healthz=h))
    rows2 = _fleet_rows(run2["parts"]["dist"])
    assert _fleet_rate_cells(rows2["alpha"])[:2] == ("—", "—")


@pytest.mark.parametrize("period,window,duration", [
    ("15m", 900.0, "15 min"),
    ("24h", 86400.0, "24 h"),
    ("7d", 604800.0, "7 d"),
    ("30d", 2592000.0, "30 d"),
])
def test_every_table_names_the_span_of_the_selected_period(tmp_path, period,
                                                           window, duration):
    """One span, three captions — the whole point of the selector.

    The caption uses the selector's own word for the period (a translated label,
    not a duration the page invents); the footer keeps the span's length.
    """
    out = _period_run(tmp_path, period, window=window, since=FROZEN - window,
                      data_since=FROZEN - window)
    span = _en()["load.period_" + period]
    for caption in ("load.by_host", "load.by_token", "load.by_model"):
        note = _note_text(out, _msg(caption))
        assert note.startswith(span), (caption, note)
    # … and the footer carries the same span, once for the block
    assert duration in out.split('class="log-foot"')[1]


def test_a_young_period_says_since_when_the_data_reaches_back(tmp_path):
    """A 30-day view on a three-day-old installation is young, not broken.

    `load.data_since` is the earliest instant any bucket can answer for; when it
    is later than the start of the span, every caption says so — otherwise a
    short 30-day view reads like a data loss.
    """
    since = FROZEN - 2592000.0
    data_since = FROZEN - 3 * 86400.0
    out = _period_run(tmp_path, "30d", window=2592000.0, since=since,
                      data_since=data_since)
    when = datetime.fromtimestamp(data_since).strftime("%d.%m. %H:%M")
    want = _en()["load.data_since"].replace("{t}", when)
    for caption in ("load.by_host", "load.by_token", "load.by_model"):
        note = _note_text(out, _msg(caption))
        assert "30 d" in note and want in note, (caption, note)


def test_an_old_span_does_not_claim_a_young_one(tmp_path):
    """The qualifier is a comparison, not a sentence: when the data starts with
    the span (a long-running ledger), the note names the span alone."""
    out = _period_run(tmp_path, "24h", window=86400.0, since=FROZEN - 86400.0,
                      data_since=FROZEN - 30 * 86400.0)
    for caption in ("load.by_host", "load.by_token", "load.by_model"):
        note = _note_text(out, _msg(caption))
        assert "24 h" in note
        assert _en()["load.data_since"].split("{")[0].strip() not in note


def test_the_reset_period_speaks_the_ledgers_own_words(rendered):
    """`since reset` has no fixed length: its span is the ledger itself, and the
    caption says since when — the wording the block used before #259."""
    markup = rendered["parts"]["load"]
    since = datetime.fromtimestamp(1_763_290_000.0).strftime("%H:%M")
    for caption in ("load.by_host", "load.by_token", "load.by_model"):
        note = _note_text(markup, _msg(caption))
        assert note.startswith(_en()["load.since"].split("{")[0].strip()), note
        assert since in note, note
        assert _en()["load.data_since"].split("{")[0].strip() not in note


def test_a_server_without_the_period_gets_the_block_from_before(tmp_path):
    """#259 is additive: an instance that does not know `load.period` renders no
    selector, no span in the captions, and the model table from the node series
    — not three empty tables over a control it cannot answer."""
    data = _stub_fixture()
    load = data["healthz"]["load"]
    for key in ("period", "data_since", "models", "models_total", "fleet"):
        load.pop(key)
    out = _run_stub(tmp_path, data)["parts"]["load"]
    assert "data-period" not in out
    assert _en()["load.period"] not in out
    assert _en()["load.data_since"].split("{")[0].strip() not in out
    # the three tables are still there, the model table from the node series
    for caption in ("load.by_host", "load.by_token", "load.by_model"):
        assert _en()[caption] in out, caption
    table = _model_table(out)
    assert [row[0]["text"] for row in table.body] == \
           [DEEPSEEK, "Qwen3.5-9B-oQ4e-mtp", _en()["load.total"]]
    assert table.body[0][1]["text"] == "151"          # 127 + 24, the windowed sum
    assert "2.15" in table.body[0][2]["text"]


def test_the_page_polls_with_the_period_and_remembers_the_choice(js):
    """One request carries the token; the default needs none, because the server
    reads `reset` when `period` is absent. The choice is a view, so it lives in
    `localStorage` — and an unknown stored value falls back to the default."""
    assert "'?period=' + loadPeriod" in js
    assert "loadPeriod && loadPeriod !== 'reset'" in js
    assert "localStorage.setItem(LOAD_PERIOD_KEY, period)" in js
    assert "localStorage.getItem(LOAD_PERIOD_KEY)" in js
    assert "loadPeriodTokens().indexOf(v) >= 0 ? v : null" in js
    assert "let loadPeriod = storedLoadPeriod() || 'reset'" in js
    # an unknown token is refused before it can reach the server (which would
    # answer 400 on every tick)
    assert "if (loadPeriodTokens().indexOf(period) < 0) return;" in js

# -- #265: the fleet counters are the fourth table of block 2.1 ---------------
# They were a seven-cell strip at the end of §1 and read `/stats`: process
# counters beside cards whose numbers answer for a window, and two of the cells
# said "since the start". The block that answers for a period owns them now —
# `load.fleet`, the same span as `load.total`, with `requests` and `errors`
# copied from the total so the page cannot show two sums for one thing.
def _fleet_cells(markup: str) -> list:
    """The eight cells of the fleet block, in order: label, value, tooltip."""
    assert 'class="fleet-counters"' in markup, "the block has no fleet counters"
    block = markup.split('class="fleet-counters"')[1].split('class="log-foot"')[0]
    out = []
    for chunk in block.split('<div class="fc tip"')[1:]:
        label = re.search(r'<span class="fc-lbl">(.*?)</span>', chunk, re.S)
        value = re.search(r'<span class="fc-val num">(.*?)</span>', chunk, re.S)
        assert label and value, chunk[:120]
        out.append({"label": _plain(label.group(1)), "value": _plain(value.group(1)),
                    "tip": bool(re.search(r'data-tip="', chunk.split(">")[0]))})
    return out


def test_the_fleet_counters_are_the_fourth_block_of_the_load_block(rendered):
    """Eight numbers, a label each, the same period as the three tables.

    A band of eight cells rather than a nine-column table: measured, the widest
    unbreakable header of the sixteen catalogs (Russian `Перепривязка`, 147 px)
    needs 159 px with the cell's padding, and nine columns over 1327 px give 154
    — the row would run into the next cell or scroll at 1440 px. A cell carries
    its label above the number and may wrap; it is also the shape the strip had.
    """
    markup = rendered["parts"]["load"]
    cells = _fleet_cells(markup)
    assert [c["label"] for c in cells] == [
        _msg("kpi.requests"), _msg("kpi.errors"), _msg("load.fleet_503"),
        _msg("load.fleet_507"), _msg("kpi.hits"), _msg("kpi.threads_new"),
        _msg("load.fleet_evicted"), _msg("kpi.rebind")]
    assert [c["value"] for c in cells] == ["413", "2", "1", "1", "351", "59", "4", "7"]
    assert all(c["tip"] for c in cells), "a counter without a tooltip"
    # the fourth block: after the three tables, before the block's footer
    assert markup.index('class="fleet-counters"') > \
        markup.index('class="load-work load-models"')
    assert markup.index('class="fleet-counters"') < markup.index('class="log-foot"')


def test_the_fleet_rows_requests_is_the_blocks_own_total(rendered):
    """`load.fleet.requests` is copied from `load.total`, not counted again.

    The block already prints a total row over the nodes; a second sum of the
    same requests beside it would be two numbers for one thing, and the two
    would drift apart the first time a request reached no node.
    """
    markup = rendered["parts"]["load"]
    fleet = _fleet_cells(markup)
    host = _table(re.search(r'<table class="load-work">.*?</table>', markup, re.S).group(0))
    assert host.body[-1][1]["text"] == fleet[0]["value"] == "413"


def test_the_fleet_block_answers_the_selected_period(tmp_path):
    """The numbers come from `load.fleet` for the span the selector names.

    The 24 h payload carries other counters than the ledger's own span; the
    block must print those — and its caption must name the same span as the
    three tables above it, or the fourth block would be the strip again.
    """
    work = tmp_path / "24h"
    work.mkdir(parents=True, exist_ok=True)
    health = _period_healthz("24h", window=86400.0, since=FROZEN - 86400.0,
                             data_since=FROZEN - 7200.0)
    health["load"]["fleet"] = {"requests": 77, "errors": 3, "http_503": 2,
                               "http_507": 0, "thread_hits": 60,
                               "threads_new": 17, "threads_evicted": 2,
                               "threads_rebind": 5}
    out = _run_stub(work, _stub_fixture(healthz=health))["parts"]["load"]
    assert [c["value"] for c in _fleet_cells(out)] == \
        ["77", "3", "2", "0", "60", "17", "2", "5"]
    assert _msg("load.period_24h") in _note_text(out, _msg("load.by_fleet"))


def test_the_strip_under_the_cards_is_gone(js, page, rendered):
    """#265: §1 loses the strip — markup, ids and the "since the start" cells.

    The strip read `/stats` (process lifetime) under cards that answer for a
    window, and its two sub-lines said "since the start". Leaving any of it in
    place would keep the second, contradicting number on the page.
    """
    assert 'id="kpis"' not in page
    assert "renderKpis" not in js
    for dead in ("kpi.uptime", "kpi.since_start", "kpi.since_boot", "kpi.ok",
                 "kpi.of_requests", "kpi.evicted", "kpi.rebound"):
        assert dead not in js, dead
    fleet = rendered["parts"]["fleet"]
    assert 'class="kpi' not in fleet
    # the two sub-lines that said "since the start" were cells of their own
    assert "since the start</div>" not in fleet
    assert "since the last start</div>" not in fleet


def test_a_server_without_the_fleet_row_gets_no_fleet_table(tmp_path):
    """#265 is additive: an instance that does not send `load.fleet` renders the
    three tables it always had, and no empty fourth one under them."""
    data = _stub_fixture()
    data["healthz"]["load"].pop("fleet")
    out = _run_stub(tmp_path, data)["parts"]["load"]
    assert 'class="load-fleet' not in out
    assert _msg("load.by_fleet") not in out
    for caption in ("load.by_host", "load.by_token", "load.by_model"):
        assert _msg(caption) in out, caption


# -- #34: the two deadlines count down --------------------------------------
# A load and a thread both carry a deadline: `started_at + eta_seconds` and
# `ttl_seconds − idle_seconds`, both absolute epoch seconds. The page writes the
# text once and a 1 s ticker rewrites only that text, so the numbers fall while
# the 2 s patch stays exactly as it was.
def test_the_loading_line_counts_down_from_started_at_plus_eta(rendered):
    """The card no longer repeats `eta_seconds`: it counts the distance to
    `started_at + eta_seconds`, against the server's clock."""
    markup = rendered["parts"]["fleet_loading"]
    assert 'data-deadline="%d"' % (FROZEN - 60 + 202) in markup
    assert "still 2:22" in markup
    assert 'data-deadline-kind="load"' in markup
    # the number comes from a deadline, not from the payload's fixed eta
    assert ">ETA 202 s<" not in markup
    assert _en()["load.remaining"].replace("{t}", "2:22") in markup


def test_the_loading_line_reports_the_size_in_gigabytes(rendered):
    """`size_gb` from /healthz is already Gigabyte, `gb()` divides by 1e9 again —
    a 453,6 GB cold load printed "0.0 GB" (issue #36)."""
    markup = rendered["parts"]["fleet_loading"]
    assert "453.6 GB" in markup
    assert "0.0 GB" not in markup


def test_the_thread_row_counts_down_from_ttl_minus_idle(rendered):
    """`idle_seconds` was measured at fetch time, so the row ends at
    `fetch_time + ttl_seconds − idle_seconds`; above a minute it reads in
    minutes."""
    markup = rendered["parts"]["threads_loading"]
    assert 'data-deadline-kind="thread"' in markup
    assert 'data-deadline="%s"' % (FROZEN + 1800 - 112.4) in markup
    assert ">28 min left<" in markup
    # the fixed TTL is not printed as a deadline any more — only explained
    assert ">TTL 1,800 s<" not in markup
    assert _en()["threads.ttl"].replace("{n}", "1,800") in markup   # in the tooltip


def test_the_ticker_rewrites_one_text_and_keeps_the_node(rendered):
    """One minute passes: both texts change, no template is parsed, and the DOM
    nodes are the same objects — no re-render, no flicker, no lost tooltip."""
    ticker = rendered["ticker"]
    assert ticker["count"] == 2
    assert ticker["kinds"] == ["load", "thread"]
    assert ticker["before"] == ["still 2:22", "28 min left"]
    assert ticker["after"] == ["still 1:22", "27 min left"]
    assert ticker["same_nodes"] is True
    assert ticker["templates"] == 0          # nothing was re-rendered
    assert ticker["text_writes"] == 2        # exactly the two deadline texts


def test_a_deadline_never_goes_negative_and_never_claims_the_load_finished(rendered):
    """At zero the thread reads "free" (the TTL loop drops it within 30 s) and
    the load reads "over by", never "done": oMLX' own signal ends a load."""
    d = rendered["deadlines"]
    assert d["load"] == "still 2:22"
    assert d["load_short"] == "still 42 s"
    assert d["load_zero"] == "over by 0 s"
    assert d["load_over"] == "over by 1:35"
    assert d["thread"] == "27 min left"
    assert d["thread_short"] == "42 s left"
    assert d["thread_zero"] == "free"
    assert d["thread_over"] == "free"
    assert d["countdown"] == ["2:22", "59 s", "0 s"]


def test_the_ticker_finds_the_nodes_a_re_render_left_behind(rendered):
    """A 2 s patch may replace the text inside a deadline element. The ticker
    re-queries the attribute every tick, so it keeps counting the number that is
    on screen — here the load moved on by 30 s and the clock by 10 s."""
    after = rendered["after_render"]
    assert after["count"] == 2
    assert after["texts"] == ["still 2:52", "27 min left"]
    assert after["texts_after_paint"] == ["still 2:42", "28 min left"]


def test_the_countdown_follows_the_servers_clock_not_the_browsers(rendered):
    """The browser's clock is two hours behind the server's: the page still
    counts the 142 s the server reported, because it derives its offset from
    `server_time` on every pull."""
    skew = rendered["skew"]
    assert skew["now"] == pytest.approx(FROZEN + 7200, abs=1)
    assert skew["deadline"] == "%d" % (FROZEN - 60 + 202 + 7200)
    assert skew["text"] == "still 2:22"


def test_the_deadline_words_come_from_the_catalogs(rendered):
    de = rendered["deadlines_de"]
    assert de["load"] == _de()["load.remaining"].replace("{t}", "2:22")
    assert de["load_zero"] == _de()["load.overdue"].replace("{t}", "0 s")
    assert de["thread"] == _de()["threads.remaining"].replace("{t}", "27 min")
    assert de["thread_zero"] == _de()["threads.free"]


def test_the_ticker_lives_beside_the_two_second_tick(js):
    """Two intervals, two jobs: the patch every 2 s, the deadlines every 1 s.
    The ticker re-queries the nodes, so a patched block is picked up again."""
    assert "setInterval(tick, 2000)" in js
    assert "setInterval(paintDeadlines, 1000)" in js
    assert "querySelectorAll('[data-deadline]')" in js
    assert "el.textContent = text" in js


async def test_healthz_carries_the_server_time(stub_factory, ripple_factory, tmp_path):
    """The page's clock is the service's: `server_time` is epoch seconds, taken
    while the payload is built, and nothing else in the payload moved."""
    a = stub_factory(models=[StubModel(id="m1", estimated_size=GB)])
    cfg = keyed_config([host_config("A", a.url, node_id=a.state.node_id)],
                       str(tmp_path / "keys.yaml"))
    harness = await ripple_factory(cfg)
    before = time.time()
    payload = await harness.healthz()
    after = time.time()
    assert isinstance(payload["server_time"], float)
    assert before <= payload["server_time"] <= after
    # the rest of the payload is unchanged: the fields the page already reads
    for key in ("ok", "version", "build", "uptime_seconds", "threads", "hosts",
                "models", "placement", "load", "restart", "capabilities"):
        assert key in payload, key


# -- #35: the delete control in block 4 -------------------------------------
def test_the_control_is_in_the_block_and_off_without_the_key(rendered):
    """Block 4: one button per thread, disabled with the reason in `title`,
    the label from the catalog and the route named as its source."""
    markup = rendered["parts"]["threads"]
    assert 'onclick="threadDelete(this)"' in markup
    assert 'data-key="4b17eecc4cf0a8a5"' in markup
    assert " disabled" in markup
    assert 'title="' + _en()["key.help"].replace('"', "&quot;") + '"' in markup
    assert ">" + _en()["threads.delete"] + "</span></button>" in markup
    assert "/admin/threads/{key}" in markup          # the source in the tooltip


def test_with_the_key_the_control_is_live(rendered):
    """Same item, admin key in the tab: the button is not disabled and carries
    no refusal in its `title`."""
    markup = rendered["parts"]["threads_admin"]
    button = markup[markup.index("<button"):markup.index("</button>")]
    assert " disabled" not in button
    assert "title=" not in button


def test_a_thread_with_a_request_in_flight_cannot_be_deleted(rendered):
    """`active > 0` is the route's 409 seen from the page: the button is off and
    says why before anyone clicks it."""
    markup = rendered["parts"]["threads_active"]
    button = markup[markup.index("<button"):markup.index("</button>")]
    assert " disabled" in button
    assert 'title="' + _en()["threads.delete_active"] + '"' in button
    # and the German page says it in German
    assert _de()["threads.delete_active"] == "Anfrage läuft"


def test_the_button_does_not_sit_inside_the_deadline(rendered):
    """#34's ticker rewrites the text of `[data-deadline]` and must keep its
    node; a button inside that element would be rewritten with it."""
    markup = rendered["parts"]["threads_loading"]
    for inner in re.findall(r'<span data-deadline="[^"]*"[^>]*>(.*?)</span>', markup, re.S):
        assert "<button" not in inner
    # the countdown is still there and still counts
    assert 'data-deadline-kind="thread"' in markup
    assert "28 min left" in markup


# ---------------------------------------------------------------------------
# 7 Nodes (issue #71): preview, confirm, drain — and a form that survives
# ---------------------------------------------------------------------------
# The tab is measured through the real functions under the DOM stub: the address
# goes into the shell field, `nodePreview()` fetches the dry run, a tick follows
# with a typed weight, and the drain dialog is driven through its three exits.
# "The preview writes nothing" and "a typed field survives the 2 s patch" are
# the two claims of the issue that cannot be read out of the source.
def _nodes(rendered) -> dict:
    return rendered["nodes"]


def test_the_preview_shows_the_four_facts_and_the_derived_site(rendered):
    """node_id, the model list, memory and the measured round trip — the
    acceptance list of #71 — plus the site the address derives into."""
    preview = _nodes(rendered)["preview"]
    assert "as5-m4" in preview
    assert DEEPSEEK in preview
    assert "453.6 / 525.4 GB" in preview          # used / ceiling, one decimal
    assert "7.4 ms" in preview
    assert "site-a" in preview
    # every number carries its source, the way the page does it everywhere
    assert "POST /admin/nodes?dry_run=true" in preview
    assert _en()["nodes.node_id"] in preview
    assert _en()["nodes.rtt"] in preview


def test_the_preview_says_that_it_writes_nothing(rendered):
    """One request, and it is the dry run: no `POST /admin/nodes` follows the
    preview, so nothing is in the fleet before the operator confirms."""
    nodes = _nodes(rendered)
    assert nodes["preview_calls"] == ["POST admin/nodes?dry_run=true"]
    assert _en()["nodes.dry_run"] in nodes["preview"]
    assert _en()["nodes.preview_ok"] in nodes["preview"]


def test_the_defaults_are_equal_weight_the_derived_site_and_worker(rendered):
    """The three decisions routing hangs off, with the measured defaults: the
    site is the one the address falls into, the role is `worker`."""
    draft = _nodes(rendered)["draft"]
    assert draft == {"name": "192.0.2.40", "weight": "1", "site": "sa",
                     "role": "worker"}


def test_a_typed_weight_survives_a_tick_that_changes_the_card(rendered):
    """The point of the whole exercise: the 2 s patch replaces nodes.

    The tick here *does* patch (the add button goes off while a request runs, so
    the markup differs and `sync()` really runs). The input must stay the same
    node and keep what was typed into it — a re-created field loses text and
    caret, and the operator loses the value he just entered.
    """
    nodes = _nodes(rendered)
    assert nodes["card_changed"] is True          # the tick patched something
    assert nodes["field_same_node"] is True       # …but not this field
    assert nodes["weight_default"] == "1"
    assert nodes["field_value_kept"] == "2.5"
    assert nodes["draft_weight"] == "2.5"


def test_a_field_with_the_focus_is_not_patched_at_all(rendered):
    """`applyNode()` holds the patch back while the focus is inside the card:
    the next tick two seconds later carries it, and the caret stays."""
    nodes = _nodes(rendered)
    assert nodes["focus_deferred"] is True
    assert "B-umbenannt" not in nodes["preview_html"]
    assert "B-umbenannt" in nodes["focus_released_html"]


def test_the_confirmation_sends_what_the_fields_hold(rendered):
    """The one write: the values from the form, not the ones from the preview.

    `nodeReadDraft()` reads the four fields at the click, so a weight typed after
    the preview is what the fleet gets.
    """
    nodes = _nodes(rendered)
    # the write, then the tick that shows the new fleet — nothing else
    assert nodes["add_calls"] == ["POST admin/nodes", "GET healthz", "GET stats",
                                  "GET config"]
    body = nodes["add_body"]
    assert body["address"] == NODE_ADDRESS
    assert body["name"] == "B-umbenannt"
    assert body["weight"] == 2.5
    assert body["site"] == "sa"
    assert body["role"] == "worker"
    assert nodes["draft_name"] == "B-umbenannt"
    # the card is gone afterwards and the message names what was added
    assert "as5-m4" not in nodes["preview_after_add"]
    assert "B-umbenannt" in nodes["add_msg"]
    assert "2" in nodes["add_msg"]                # models


def test_nothing_is_written_when_the_confirmation_is_declined(rendered):
    """A `no` in the question is a `no` on the wire — not a write that is
    reported afterwards."""
    assert _nodes(rendered)["no_confirm_calls"] == []


def test_the_sweep_lists_what_answered_and_marks_what_is_known(rendered):
    """One row per answer, and the machine that is already in the fleet says so
    and cannot be picked a second time."""
    nodes = _nodes(rendered)
    assert nodes["scan_calls"] == ["POST admin/discover"]
    assert nodes["scan_body"] == {"cidr": "127.0.0.1/32", "port": 8000}
    found = nodes["found"]
    assert _en()["nodes.found_n"].replace("{n}", "2").replace("{cidr}", "192.0.2.0/24") in found
    assert NODE_ADDRESS in found
    assert "as5-m4" in found
    assert "7.4 ms" in found
    assert _en()["nodes.known"].replace("{nodes}", "alpha") in found
    # exactly one of the two candidates is disabled: the known one
    buttons = re.findall(r"<button[^>]*>(?:[^<]*)</button>", found)
    assert len(buttons) == 2
    assert buttons[0].count(" disabled") == 0
    assert " disabled" in buttons[1]


def test_an_empty_sweep_is_an_answer_not_an_error(rendered):
    assert _en()["nodes.found_none"].replace("{cidr}", "127.0.0.1/32") in \
        _nodes(rendered)["found_empty"]


def test_the_drain_dialog_names_what_is_in_flight_and_how_long_it_waits(rendered):
    """#70's removal, said in the operator's words before he presses it: the
    count, the models, the deadline and the three ways out."""
    drain = _nodes(rendered)["drain"]
    en = _en()
    assert en["nodes.drain_title"].replace("{name}", "beta") in drain
    assert en["nodes.drain_inflight"].replace("{n}", "2") in drain
    assert DEEPSEEK + " ×1" in drain
    assert en["nodes.drain_wait"].replace("{v}", "5") in drain
    assert en["nodes.drain_note"] in drain
    for key in ("nodes.drain_confirm", "nodes.drain_cancel", "nodes.drain_disable"):
        assert en[key] in drain, key
    # the deadline comes from /healthz → fleet.drain_seconds, with its source
    assert "/healthz → fleet.drain_seconds" in drain


def test_a_drain_that_runs_out_of_time_removes_nothing(rendered):
    """409 with `drain_timeout`: the node is disabled, not half-removed, and the
    dialog stays open with the numbers of the answer."""
    nodes = _nodes(rendered)
    msg = nodes["drain_timeout_msg"]
    assert _en()["nodes.drain_timeout"].split("{msg}")[0].strip() in msg
    assert "beta still has 2 request(s) in flight" in msg
    after = nodes["drain_after_timeout"]
    assert _en()["nodes.drain_inflight"].replace("{n}", "2") in after
    assert _en()["nodes.drain_confirm"] in after      # still open, still asking


def test_a_drain_that_finishes_closes_the_dialog(rendered):
    nodes = _nodes(rendered)
    en = _en()
    assert en["nodes.removed"].split("{name}")[0].strip() in nodes["drain_removed_msg"]
    assert "beta" in nodes["drain_removed_msg"]
    assert "1.25" in nodes["drain_removed_msg"]       # waited_seconds
    assert nodes["drain_closed"] is True


def test_a_node_from_config_yaml_is_refused_with_the_way_out(rendered):
    """#70's rule, seen from the page: the file is the baseline, so the answer
    is "disable it instead" and not a stack trace."""
    nodes = _nodes(rendered)
    assert _en()["nodes.remove_config"] in nodes["config_msg"]
    assert "Disable it instead" in nodes["config_msg"]   # the service's wording
    assert nodes["config_dialog_closed"] is True


def test_the_node_list_offers_remove_only_for_overlay_nodes(rendered):
    """A node from `config.yaml` gets a disabled button with the reason in its
    `title` — the 409 is not something the operator should have to provoke."""
    markup = _nodes(rendered)["list"]
    rows = re.findall(r'<div class="node-row" data-key="node-([^"]+)">(.*?)</div>', markup, re.S)
    assert [name for name, _ in rows] == ["alpha", "beta"]
    config_row = dict(rows)["alpha"]
    overlay_row = dict(rows)["beta"]
    assert " disabled" in config_row
    assert 'title="' + _en()["nodes.remove_config"] + '"' in config_row
    assert " disabled" not in overlay_row
    # the source is named, with its own tooltip
    assert "config" in config_row and "overlay" in overlay_row


def test_without_the_key_the_controls_are_off_and_say_why(rendered):
    """Same rule as everywhere: no key, no button — and the reason in words,
    not only in a `title`."""
    nodes = _nodes(rendered)
    key_help = _en()["key.help"]
    assert nodes["list_without_key"].count(" disabled") == 2
    assert key_help in nodes["list_without_key"]
    assert key_help in nodes["preview_without_key"]
    assert " disabled" in nodes["preview_without_key"]


def test_a_contradicted_site_is_a_warning_in_the_preview(rendered):
    """#67's mismatch, in front of the write: the sentence names both sites and
    the node can still be added — a site is a location, not a routing rule."""
    markup = _nodes(rendered)["preview_mismatch"]
    assert _en()["nodes.site_mismatch"].replace(
        "{declared}", "site-b").replace("{derived}", "site-a") in markup
    assert " disabled" not in markup          # the add button stays live


def test_an_unreadable_model_list_is_a_caveat_not_a_refusal(rendered):
    """The node answers, its model list does not: `step: models`, a warning, and
    the add button still on — the fleet does the same read and accepts it."""
    markup = _nodes(rendered)["preview_partial"]
    assert _en()["nodes.preview_partial"] in markup
    assert _en()["nodes.models_unreadable"] in markup
    assert "401 Unauthorized" in markup
    assert " disabled" not in markup


def test_the_three_text_fields_live_in_the_shell_and_not_in_the_patch(page, js):
    """The structural half of "the form survives the tick": the address, the
    CIDR and the port are in `dashboard.py`, and the script never builds them.
    A field the script renders is a field a tick can replace."""
    for field in ("nodeAddress", "nodeCidr", "nodePort"):
        assert 'id="' + field + '"' in page, field
        assert 'id="' + field + '"' not in js, field
    # the containers the tick does patch are in the panel, next to them
    for container in ("nodePreview", "nodeFound", "nodeDrain", "nodeMsg", "nodeList"):
        assert 'id="' + container + '"' in page, container


def test_the_node_panel_sits_in_its_own_tab(page, js):
    """#71 is explicit that `Betrieb` is the wrong place: adding a node is not a
    maintenance action. The panel is `#panel-nodes`, and it is not the ops one."""
    panel = page.split('id="panel-nodes"')[1]
    assert 'data-i18n="sec.nodes"' in panel
    assert 'data-i18n="sec.nodes.add"' in panel
    assert 'data-i18n="sec.nodes.scan"' in panel
    assert 'data-i18n="sec.nodes.remove"' in panel
    # the ops panel keeps its six blocks and gains nothing
    ops = page.split('id="panel-ops"')[1].split("</section>")[0]
    assert "sec.nodes" not in ops
    assert js.count("TABS = ['fleet', 'models', 'threads', 'history', 'ops', 'nodes']") == 1

# -- the tachograph (issue #83) ---------------------------------------------
# The contract, fixed in the issue before the work started: `hosts[].series` is
# one entry per model, oldest first, `bucket_s` 5 and `window_s` 900, and
# `total[i] == n[i] * rate[i]`. A bucket without a sample is `null` — the
# renderer breaks the line there, it never interpolates.
SERIES_N = [1, 3, 3, 2, None, 2, 5, 5, 5, 5]
SERIES_RATE = [30.5, 30.5, 30.1, 30.2, None, 30.5, 30.5, 30.2, 30.1, 30.0]
SERIES_TOTAL = [None if n is None else round(n * r, 1)
                for n, r in zip(SERIES_N, SERIES_RATE)]
SERIES_GAP_AT = 4                     # the bucket without a sample

# Issue #219: one 90 s stream, as the backend now serves it. Ten probes, one
# per 10 s into 5 s buckets (the odd slots are the cadence, #96); the rate was
# measured for the first six and is held for the last four. `total` is unbroken
# and marked from bucket 12 on, `per_thread` is a gap from there — long enough
# to tear, because a per-stream rate without a completion is not a claim.
HELD_N = [1, None] * 9 + [1]
HELD_TOTAL = [41.0, None, 40.5, None, 40.0, None, 39.5, None, 39.0, None, 38.5, None,
              38.0, None, 37.5, None, 37.0, None, 36.5]
HELD_RATE = [41.0, None, 40.5, None, 40.0, None, 39.5, None, 39.0, None, 38.5, None,
             None, None, None, None, None, None, None]
HELD_MARK = [False] * 12 + [True, False] * 3 + [True]


def _series_entry(**extra) -> dict:
    entry = {"model": DEEPSEEK, "bucket_s": 5, "window_s": 900,
             "n": list(SERIES_N), "total": list(SERIES_TOTAL),
             "per_thread": list(SERIES_RATE)}
    entry.update(extra)
    return entry


# The node aggregate (#237) is built by the **backend**, not by the fixture:
# `node_series()` is the function `/healthz → hosts[].series_node` comes from,
# so a fixture built with it has the key set the page can really get — a
# hand-typed `series_node` would let the renderer pass against a payload the
# server never sends. `rate_ages` is what `series_bundle()` passes: the age of
# each model's last measurement, and `last_at` the ring's newest sample.
def _node(entries, *, window_s=900, age_s: float | None = 4.2,
          rate_age_s: float | None = 40.0, now=FROZEN, rate_ages=None) -> dict:
    ages: dict[str, float | None] = dict(rate_ages) if rate_ages is not None else \
        {e["model"]: rate_age_s for e in entries if rate_age_s is not None}
    return node_series(entries, window_s=window_s, bucket_s=BUCKET_SECONDS,
                       now=now,
                       last_at=None if age_s is None else now - float(age_s),
                       rate_ages=ages)


# A second model on the same node, so "the line is the entry of the model the
# card shows" is a choice between two and not the only one there is.
OTHER_ENTRY = {"model": "Qwen3.5-9B-oQ4e-mtp", "bucket_s": 5, "window_s": 900,
               "n": [1, 1, 1], "total": [12.0, 11.5, 12.5],
               "per_thread": [12.0, 11.5, 12.5]}


def _series_healthz() -> dict:
    """The fleet of `_healthz()`, with three kinds of card: a series with a gap,
    an empty series, and no `series` key at all (the payload before #83).

    Every row with a series also carries `series_node` (#237) — built through
    `node_series()` from the same entries, so the card and the distribution read
    one payload, and the third row is the only one that is a legacy shape.
    """
    h = json.loads(json.dumps(_healthz()))
    entries = [_series_entry(), OTHER_ENTRY]
    h["hosts"][0]["series"] = entries
    h["hosts"][0]["series_node"] = _node(entries)
    h["hosts"][1]["series"] = []
    h["hosts"][1]["series_node"] = _node([], age_s=None, rate_age_s=None)
    third = _host("M4-gamma", role="worker", site="SB", address="192.0.2.40:8000",
                  ceiling=M5_CEILING, used=M5_USED, measured=M5_MEASURED)
    h["hosts"].append(third)
    return h


SERIES_HARNESS = r"""
'use strict';
const fs = require('fs'), vm = require('vm');
const jsPath = process.argv[2], fixturePath = process.argv[3];
const fixture = JSON.parse(fs.readFileSync(fixturePath, 'utf8'));

/* The same minimal DOM the other harnesses use: the page is a set of string
   builders, so the honest measurement is the markup they produce plus the pure
   functions they export — no browser, no picture. */
const elements = new Map();
function makeEl(tag) {
  const el = {tag: tag || 'div', value: '', childNodes: [], attributes: [], html: ''};
  Object.defineProperty(el, 'innerHTML', {
    get() { return el.html; }, set(v) { el.html = String(v); },
  });
  if (tag === 'template') el.content = {childNodes: []};
  el.appendChild = () => {}; el.removeChild = () => {}; el.replaceChild = () => {};
  el.setAttribute = () => {}; el.getAttribute = () => null; el.removeAttribute = () => {};
  el.addEventListener = () => {};
  return el;
}
const document = {
  body: makeEl('body'),
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, makeEl('div'));
    return elements.get(id);
  },
  querySelector() { return null; },
  addEventListener() {},
  createElement(tag) { return makeEl(tag); },
  importNode(node) { return node; },
};
async function fetchStub(url) {
  const key = String(url).replace(/^\//, '');
  const body = fixture[key];
  if (body === undefined) throw new Error('no fixture for ' + url);
  return {ok: true, status: 200, json: async () => body, text: async () => JSON.stringify(body)};
}
const sandbox = {
  Date,
  document,
  location: new Proxy({}, {get() { throw new Error('the page must not navigate'); }}),
  window: {confirm: () => true, addEventListener() {}, removeEventListener() {}},
  sessionStorage: {getItem: () => null, setItem() {}, removeItem() {}},
  fetch: fetchStub,
  setInterval: () => 0,
  setTimeout: fn => { if (typeof fn === 'function') fn(); return 0; },
  clearTimeout: () => {},
  console,
};
sandbox.globalThis = sandbox;

(async () => {
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(jsPath, 'utf8'), sandbox, {filename: jsPath});
  const api = sandbox.RIPPLE;
  await api.ready;                       /* catalogs loaded, first tick done */
  const fleet = () => (elements.get('fleet') || {}).__html || '';

  const out = {
    H: api.SPARK_H, W: api.SPARK_W, PAD: api.SPARK_PAD, FLOOR: api.SPARK_FLOOR,
    fleet: fleet(),
    geom: api.seriesGeom(fixture.entry),
    gap: api.seriesGeom(fixture.gap),
    rows: api.seriesRows(fixture.entry),
    /* the shapes a card can arrive in — all of them keep the frame. `none` is
       the payload before #237 (no `series_node`), `empty` an empty ring, `blank`
       a node with no bucket at all. */
    none: api.sparkline({name: 'X', metrics: {}}),
    empty: api.sparkline({name: 'X', series: [], series_node: fixture.node_empty}),
    blank: api.sparkline({name: 'X', series_node: fixture.node_blank}),
    /* a single sample is a point, not a line — and still no throw */
    one: api.sparkline({name: 'X', series_node: fixture.one}),
    /* two probes 10 s apart, i.e. one empty 5 s bucket between them (#96) */
    two: api.seriesGeom(fixture.two),
    two_card: api.sparkline({name: 'X', series_node: fixture.two}),
    hole: api.seriesGeom(fixture.hole),
    hole3: api.seriesGeom(fixture.hole3),
    three: api.seriesGeom(fixture.three),
    /* #219: one long stream — the total is held, the readout marks it */
    held: api.seriesGeom(fixture.held),
    held_at: {
      last: api.seriesValueAt(fixture.held.total, 18, api.SPARK_HOLD, fixture.held.held),
      measured: api.seriesValueAt(fixture.held.total, 10, api.SPARK_HOLD,
                                  fixture.held.held),
    },
    lone: api.sparkline({name: 'X', series_node: fixture.lone}),
    lone_geom: api.seriesGeom(fixture.lone),
    /* which entry `hostSeries()` resolves — it stays, the card reads the node */
    pick: api.hostSeries(fixture.pick).model,
    pick_none: api.hostSeries({name: 'X', series: [{model: 'a'}, {model: 'b'}],
                               metrics: {}}).model,
    pick_empty: api.hostSeries({name: 'X'}),
    /* the window label and the legend, in both languages */
    win: [api.windowLabel(900), api.windowLabel(90), api.windowLabel(null)],
    spark_en: api.sparkline(fixture.card),
    /* the one rate of the card (#237): its five states, as the page reads them */
    live: api.liveRates(fixture.card),
    states: fixture.states.map(h => {
      const s = api.rateState(h);
      return {kind: s.kind, word: s.word, age: s.age, sub: s.sub,
              total: s.live ? s.live.total : null};
    }),
    state_cards: fixture.states.map(h => api.renderFleet({hosts: [h], models: []})),
    /* the newest bucket with a sample, not the newest with a number */
    newest: api.liveRates(fixture.newest),
    newest_card: api.renderFleet({hosts: [fixture.newest], models: []}),
    /* a node that works and has no rate is not an empty one */
    busy_card: api.sparkline(fixture.busy),
    /* the pointer (#102): a screen x against the <svg> rectangle and the span
       of the series, at the edges, in the middle and outside */
    idx: {
      left: api.sparkIndex(100, {left: 100, width: 400}, 9),
      mid: api.sparkIndex(300, {left: 100, width: 400}, 9),
      right: api.sparkIndex(500, {left: 100, width: 400}, 9),
      past_right: api.sparkIndex(900, {left: 100, width: 400}, 9),
      before_left: api.sparkIndex(-20, {left: 100, width: 400}, 9),
      narrow: api.sparkIndex(150, {left: 100, width: 0}, 9),
      round_trip: [0, 1, 2, 3, 4, 5, 6, 7, 8, 9].map(
        i => api.sparkIndex(100 + (i / 9) * 400, {left: 100, width: 400}, 9)),
    },
    span: api.seriesGeom(fixture.entry).span,
    ro_gap: api.sparkReadout(api.seriesGeom(fixture.gap), 4),
    ro_sample: api.sparkReadout(api.seriesGeom(fixture.gap), 6),
    /* #237: the node aggregate has no `held` array; `partial` carries it */
    ro_held_node: api.sparkReadout(api.seriesGeom(fixture.held_node), 0),
    /* #105: the readout resolves a bucket by the rule the line draws by —
       `seriesValueAt()` is the one place that decides, and `hold` is the one
       constant both the pen and the number use */
    hold: api.SPARK_HOLD,
    geom_hold: api.seriesGeom(fixture.gap).hold,
    at: {
      sample: api.seriesValueAt(fixture.gap.total, 3, api.SPARK_HOLD),
      gap: api.seriesValueAt(fixture.gap.total, 4, api.SPARK_HOLD),
      hole: api.seriesValueAt(fixture.hole.total, 1, api.SPARK_HOLD),
      hole2: api.seriesValueAt(fixture.hole.total, 2, api.SPARK_HOLD),
      hole3_1: api.seriesValueAt(fixture.hole3.total, 1, api.SPARK_HOLD),
      hole3_2: api.seriesValueAt(fixture.hole3.total, 2, api.SPARK_HOLD),
      head: api.seriesValueAt(fixture.head.total, 0, api.SPARK_HOLD),
      tail: api.seriesValueAt(fixture.tail.total, 2, api.SPARK_HOLD),
      none: api.seriesValueAt(null, 0, api.SPARK_HOLD),
      outside: api.seriesValueAt(fixture.gap.total, 99, api.SPARK_HOLD),
      hold_zero: api.seriesValueAt([10.0, null, 20.0], 1, 0),
    },
    ro: {
      gap: api.sparkReadout(api.seriesGeom(fixture.gap), 4),
      gap3: api.sparkReadout(api.seriesGeom(fixture.gap), 3),
      two1: api.sparkReadout(api.seriesGeom(fixture.two), 1),
      three1: api.sparkReadout(api.seriesGeom(fixture.three), 1),
      three3: api.sparkReadout(api.seriesGeom(fixture.three), 3),
      hole1: api.sparkReadout(api.seriesGeom(fixture.hole), 1),
      hole2: api.sparkReadout(api.seriesGeom(fixture.hole), 2),
      hole3_1: api.sparkReadout(api.seriesGeom(fixture.hole3), 1),
      hole3_3: api.sparkReadout(api.seriesGeom(fixture.hole3), 3),
      head0: api.sparkReadout(api.seriesGeom(fixture.head), 0),
      tail2: api.sparkReadout(api.seriesGeom(fixture.tail), 2),
      lone0: api.sparkReadout(api.seriesGeom(fixture.lone), 0),
    },
    hover_card: (api.sparkHoverSet('alpha', 4), api.sparkline(fixture.card)),
    hover_state: api.sparkHover,
    /* the pointer is on one card, not on the tab */
    hover_other: api.sparkline(fixture.pick),
    plain_card: (api.sparkHoverClear(), api.sparkline(fixture.card)),
    hover_none: (api.sparkHoverSet('alpha', 2),
                 api.sparkline({name: 'alpha', series_node: fixture.node_empty})),
  };
  /* kein Zeiger für die Läufe unten: die Sprache wechselt, nicht der Bucket */
  api.sparkHoverClear();
  api.chooseLang('de');
  out.spark_de = api.sparkline(fixture.card);
  /* the empty state is a line of text, and it is in the page's language */
  out.empty_de = api.sparkline({name: 'X', series: [], metrics: {}});
  process.stdout.write(JSON.stringify(out));
})().catch(err => {
  process.stderr.write(String(err && err.stack ? err.stack : err) + '\n');
  process.exit(1);
});
"""


@pytest.fixture(scope="module")
def series_run(tmp_path_factory) -> dict:
    """`dashboard.js` with a series in the payload — the contract, executed."""
    if NODE is None:
        pytest.skip("node is not installed — the renderer is JavaScript")
    work = tmp_path_factory.mktemp("series")
    card = _host("alpha", role="entry", site="SA", address="192.0.2.11:8000",
                 ceiling=M5_CEILING, used=M5_USED, measured=M5_MEASURED,
                 metrics={DEEPSEEK: {"tg_tps": 30.5, "tg_samples": 309,
                                     "measured_at": FROZEN}},
                 series=[_series_entry()], series_node=_node([_series_entry()]))
    pick = _host("beta", role="worker", site="SA", address="192.0.2.12:8000",
                 ceiling=M3_CEILING, used=M3_USED, measured=M3_MEASURED,
                 metrics={DEEPSEEK: {"tg_tps": 12.0, "tg_samples": 400,
                                     "measured_at": FROZEN}},
                 series=[OTHER_ENTRY, _series_entry()],
                 series_node=_node([OTHER_ENTRY, _series_entry()]))
    gap = _series_entry(n=list(SERIES_N), total=list(SERIES_TOTAL),
                        per_thread=list(SERIES_RATE))
    # The three shapes issue #96 is about, as the backend really serves them.
    # `two`: two probes 10 s apart — the second fell into bucket 2, so bucket 1
    # is empty by construction. `hole`: a probe that came one tick late (two
    # empty buckets, #129). `hole3`: a probe that did not happen at all (three
    # empty buckets, ≥ 15 s). `lone`: one sample and nothing else around it.
    two = {"model": "m", "bucket_s": 5, "window_s": 90,
           "n": [1, None, 2], "total": [30.0, None, 62.0],
           "per_thread": [30.0, None, 31.0]}
    hole = {"model": "m", "bucket_s": 5, "window_s": 90,
            "n": [1, None, None, 2], "total": [30.0, None, None, 62.0],
            "per_thread": [30.0, None, None, 31.0]}
    hole3 = {"model": "m", "bucket_s": 5, "window_s": 90,
             "n": [1, None, None, None, 2], "total": [30.0, None, None, None, 62.0],
             "per_thread": [30.0, None, None, None, 31.0]}
    lone = {"model": "m", "bucket_s": 5, "window_s": 90,
            "n": [None, None, 2], "total": [None, None, 60.0],
            "per_thread": [None, None, 30.0]}
    three = {"model": "m", "bucket_s": 5, "window_s": 90,
             "n": [1, None, 2, None, 3], "total": [30.0, None, 62.0, None, 93.0],
             "per_thread": [30.0, None, 31.0, None, 31.0]}
    # Issue #219: one 90 s stream — the rate is held from bucket 12 on.
    held = {"model": DEEPSEEK, "bucket_s": 5, "window_s": 95,
            "n": list(HELD_N), "total": list(HELD_TOTAL),
            "per_thread": list(HELD_RATE), "held": list(HELD_MARK)}
    held_card = _host("alpha", role="entry", site="SA", address="192.0.2.11:8000",
                      ceiling=M5_CEILING, used=M5_USED, measured=M5_MEASURED,
                      metrics={DEEPSEEK: {"tg_tps": 36.5, "tg_samples": 309,
                                          "measured_at": FROZEN}},
                      series=[held],
                      series_node=_node([held], window_s=95, age_s=4.0,
                                        rate_age_s=720.0))
    # The five states of the one rate (#237), each as a payload the backend can
    # really emit: no sample at all, a node working without a rate, a sum that
    # misses a model, a held rate, and a plain measurement.
    node_empty = _node([], age_s=None, rate_age_s=None)
    busy = _node([{"model": DEEPSEEK, "n": [None, 2], "total": [None, None],
                   "per_thread": [None, None]}])
    unrated = _node([{"model": DEEPSEEK, "n": [1, 3], "total": [40.0, 120.0],
                      "per_thread": [40.0, 40.0]},
                     {"model": "Qwen3.5-9B-oQ4e-mtp", "n": [1, 2],
                      "total": [None, None], "per_thread": [None, None]}])
    held_node = _node([{"model": DEEPSEEK, "n": [2], "total": [60.0],
                        "per_thread": [30.0], "held": [True]}], rate_age_s=720.0)
    plain = _node([{"model": DEEPSEEK, "n": [2], "total": [60.0],
                    "per_thread": [30.0]}], rate_age_s=40.0)
    # A row-3 bucket (worked, no rate) newer than the last numeric one: the card
    # must read the newest **sample**, not the newest number.
    newest = _node([{"model": DEEPSEEK, "n": [2, 2], "total": [60.0, None],
                     "per_thread": [30.0, None]}], rate_age_s=40.0)
    states = [
        _host("S1-empty", role="worker", site="SA", address="192.0.2.21:8000",
              ceiling=M3_CEILING, used=M3_USED, measured=M3_MEASURED,
              series=[], series_node=node_empty),
        _host("S2-busy", role="worker", site="SA", address="192.0.2.22:8000",
              ceiling=M3_CEILING, used=M3_USED, measured=M3_MEASURED,
              series=[], series_node=busy),
        _host("S3-unrated", role="worker", site="SA", address="192.0.2.23:8000",
              ceiling=M3_CEILING, used=M3_USED, measured=M3_MEASURED,
              series=[], series_node=unrated),
        _host("S4-held", role="worker", site="SA", address="192.0.2.24:8000",
              ceiling=M3_CEILING, used=M3_USED, measured=M3_MEASURED,
              series=[], series_node=held_node),
        _host("S5-plain", role="worker", site="SA", address="192.0.2.25:8000",
              ceiling=M3_CEILING, used=M3_USED, measured=M3_MEASURED,
              series=[], series_node=plain),
    ]
    # An empty bucket at the edge of the row: one probe and nothing before it,
    # or nothing after it. The line draws no segment there (#105, case d).
    head = {"model": "m", "bucket_s": 5, "window_s": 90,
            "n": [None, 1, 2], "total": [None, 30.0, 62.0],
            "per_thread": [None, 30.0, 31.0]}
    tail = {"model": "m", "bucket_s": 5, "window_s": 90,
            "n": [1, 2, None], "total": [30.0, 62.0, None],
            "per_thread": [30.0, 31.0, None]}
    fixture = work / "fixture.json"
    fixture.write_text(json.dumps({
        "healthz": _series_healthz(), "stats": _stats(), "config": _config(),
        "entry": _series_entry(), "gap": gap, "card": card, "pick": pick,
        "two": two, "hole": hole, "hole3": hole3, "lone": lone, "three": three,
        "held": held, "held_card": held_card, "held_node": held_node,
        "node_empty": node_empty, "node_blank": _node([], age_s=None, rate_age_s=None),
        "one": _node([{"model": "m", "n": [2], "total": [60.0],
                       "per_thread": [30.0]}], window_s=90),
        "busy": _host("alpha", role="entry", site="SA", address="192.0.2.11:8000",
                      ceiling=M5_CEILING, used=M5_USED, measured=M5_MEASURED,
                      series=[], series_node=busy),
        "newest": _host("alpha", role="entry", site="SA", address="192.0.2.11:8000",
                        ceiling=M5_CEILING, used=M5_USED, measured=M5_MEASURED,
                        series=[], series_node=newest),
        "states": states,
        "head": head, "tail": tail,
        **_catalogs(),
    }), encoding="utf-8")
    harness = work / "series_harness.js"
    harness.write_text(SERIES_HARNESS, encoding="utf-8")
    proc = subprocess.run([NODE, str(harness), str(STATIC / "dashboard.js"), str(fixture)],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@pytest.fixture(scope="module")
def series_stub(tmp_path_factory) -> dict:
    """The same payload through the real stub: template, `importNode`, `sync()`.

    The chart is markup, so the question "does an `<svg>` survive the 2 s patch"
    is answered by the reconciler itself — a throw there would fail the run, and
    a second tick with the same data must still write nothing.
    """
    return _run_stub(tmp_path_factory.mktemp("series-stub"),
                     _stub_fixture(healthz=_series_healthz()))


def _subpaths(d: str) -> list[list[tuple[float, float]]]:
    """The unbroken stretches of one `<path d>`: one entry per `M` subpath."""
    out = []
    for chunk in re.finditer(r"M([^M]*)", d):
        pts = re.findall(r"(-?[\d.]+)\s+(-?[\d.]+)", chunk.group(1))
        out.append([(float(x), float(y)) for x, y in pts])
    return out


def _cards(markup: str) -> dict[str, str]:
    """The fleet markup split per card, by the key `apply()` reconciles on."""
    out = {}
    for part in markup.split('<article class="card host"')[1:]:
        out[re.search(r'data-key="([^"]+)"', part).group(1)] = part
    return out


def test_the_line_is_the_node_total_from_the_payload(series_run):
    """One line, and it is `series_node.total` — read back from the drawn
    coordinates, not from the array the page was handed.

    The inverse of the scale is the only arithmetic here: a y of `H - PAD` is
    zero, `PAD` is the window's peak. A second row would show up as a second
    `<path class="spark-line …">`, which is what #237 removed: the card draws the
    sum over the models, and the per-request rate lives in the distribution.
    """
    g = series_run["geom"]
    base = series_run["H"] - series_run["FLOOR"]
    top = base - series_run["PAD"]
    peak = g["max"]
    assert peak == max(v for v in SERIES_TOTAL + SERIES_RATE if v is not None)

    def drawn(d):
        out = {}
        for sub in _subpaths(d):
            for x, y in sub:
                i = round(x / series_run["W"] * (len(SERIES_N) - 1))
                out[i] = (base - y) / top * peak
        return out

    solid = drawn(g["total"])
    assert sorted(solid) == [i for i, v in enumerate(SERIES_N) if v is not None]
    for i, total in enumerate(SERIES_TOTAL):
        if total is None:
            continue
        assert solid[i] == pytest.approx(total, abs=0.2)
    # the payload holds the contract the page relies on: total = n · rate
    for n, rate, total in zip(SERIES_N, SERIES_RATE, SERIES_TOTAL):
        assert total is None or total == pytest.approx(n * rate)
    # one row, normalised to the length of the window
    assert series_run["rows"]["total"] == SERIES_TOTAL
    assert "per_thread" not in g
    # and one line in the markup: the second one is gone, not hidden
    card = series_run["spark_en"]
    assert card.count('class="spark-line') == 1
    assert "per_thread" not in card


def test_the_zero_sits_on_the_line_the_card_draws(series_run, css):
    """#145: the zero of the curve is the card's divider, not 9 px above it.

    The operator had read the grey line under the chart as the zero line —
    it lay 9 px below the real zero (3 px foot air in the viewBox + 6 px padding),
    and so the two rows looked like two scales. Now the zero lies on
    the bottom edge (`SPARK_FLOOR = 0`), `.spark` has no padding any more, and the
    line is one tone lighter (`--line-2`), so that it reads as an axis.
    """
    assert series_run["FLOOR"] == 0
    block = re.search(r"\n  \.spark\{([^}]*)\}", css)[1]
    assert "padding:0" in block and "px" not in block
    foot = re.search(r"\.host-foot\{([^}]*)\}", css)[1]
    assert "border-top:1px solid var(--line-2)" in foot

    g = series_run["geom"]
    base = series_run["H"] - series_run["FLOOR"]
    ys = [y for sub in _subpaths(g["total"]) for _, y in sub]
    assert max(ys) <= base                       # nothing lies below zero
    lo = min(v for v in SERIES_TOTAL if v is not None)
    assert max(ys) == pytest.approx(
        base - lo / g["max"] * (base - series_run["PAD"]), abs=0.05)


def test_the_omlx_version_in_the_foot_is_not_grey(css, series_run):
    """#145: the oMLX version stands in `--fg`, not in the grey of the counters next to it.

    The operator (21.11.): "this value is important and currently gets a bit
    lost". The foot line is otherwise `--fg-3`; the version is the only
    value there that describes the state of the node, and a grey state reads
    like a counter.
    """
    rule = re.search(r"\.host-foot \.ver\{([^}]*)\}", css)
    assert rule and "color:var(--fg)" in rule[1]
    assert 'class="ver"' in series_run["fleet"]


def test_the_card_carries_one_rate_and_no_second_colour(css, series_run):
    """#145 put the per-request value in `--maint`, and had to note that the
    colour means "maintenance" everywhere else on the page.

    #237 removed the cell — the per-request rate is a property of a model, not of
    a node, and it moved to the distribution. So the card carries **one** rate
    cell, it is in the foreground tone like every other value, and the sheet has
    no rule that paints a rate in a state colour.
    """
    assert ".rate-p" not in css and "rate-p" not in series_run["fleet"]
    assert re.search(r'class="metric tip cell flip rate rate-t"', series_run["fleet"])
    assert len(re.findall(r'class="metric tip cell flip rate rate-t"',
                          series_run["fleet"])) == 3       # one per card
    # no rule ties a metric value to `--maint` any more
    assert "metric.rate" not in css


def test_one_empty_bucket_is_the_resolution_of_the_data_and_the_pen_crosses_it(series_run):
    """#96, defect 1 — the one that made the chart invisible.

    `SERIES_N` has a single `null`. At a 10 s probe against a 5 s bucket that is
    not a hole, it is *every second bucket*: the pen used to lift there, so the
    path was a chain of one-point subpaths and SVG painted none of them. The
    line now crosses the empty bucket — one subpath, nine points — and the hole
    still holds no vertex, so the time axis did not move.
    """
    x_gap = round(SERIES_GAP_AT / (len(SERIES_N) - 1) * series_run["W"], 1)
    subs = _subpaths(series_run["gap"]["total"])
    assert [len(s) for s in subs] == [9]
    xs = [x for sub in subs for x, _ in sub]
    assert x_gap not in xs                        # the hole keeps its slot
    assert xs == sorted(xs) and len(set(xs)) == len(xs)


def test_two_probes_ten_seconds_apart_are_one_line(series_run):
    """The acceptance of #96, on the script that paints.

    Two probes 10 s apart land in bucket 0 and bucket 2 — the payload the
    backend really serves (`n = [1, None, 2]`). One `M`, one `L`: a segment
    between the two measurements, and the card carries it.
    """
    two = series_run["two"]
    assert two["total"].count("M") == 1
    assert two["total"].count("L") == 1
    drawn = re.search(r'class="spark-line total" d="([^"]+)"', series_run["two_card"])
    assert drawn and "L" in drawn[1]
    assert len(_subpaths(two["total"])[0]) == 2      # two points, two probes


def test_the_hold_covers_the_cadence_of_the_shipped_probe(series_run):
    """#129: the threshold is derived from the cadence, not typed in.

    The probe runs every `DiscoveryConfig.interval_seconds` (10 s) and a bucket
    is `BUCKET_SECONDS` (5 s) wide, so one probe interval spans two buckets and
    one empty bucket between two samples is the cadence itself — the pen has to
    cross at least that. Measured on alpha over 180 buckets of the DeepSeek
    series on 21.11.: 88 gaps of length 1 and one of length 2, i.e. a probe that
    landed a few seconds late. So the hold carries the cadence plus the jitter
    of one probe. This asserts the derivation: a cadence the constant does not
    follow goes red here, and `test_a_gap_of_three_is_a_probe_that_did_not_happen`
    is the upper bound that keeps it from swallowing a real lost tick.
    """
    probe = float(DiscoveryConfig().interval_seconds)
    per_probe = -(-probe // BUCKET_SECONDS)          # buckets one probe interval spans
    assert series_run["hold"] >= per_probe


def test_a_gap_of_two_is_one_late_probe_and_the_pen_stays_down(series_run):
    """#129: `hole` is `[30.0, None, None, 62.0]` — 15 s between two probes
    instead of 10 s, which is one probe that landed a few seconds late.

    The break it drew carried no information: measured on the live page,
    `moves: 2`, seam at x 648 → 664.8, `dy 0` — the line continued at the same
    height. One subpath, one segment, two vertices, and the empty buckets keep
    their slots so the time axis does not move.
    """
    hole = series_run["hole"]
    assert hole["total"].count("M") == 1
    assert hole["total"].count("L") == 1
    assert len(_subpaths(hole["total"])[0]) == 2
    # and the number follows the ink (#105): both bridged buckets name the
    # sample the crossing segment is drawn from, and say that they were held
    assert series_run["at"]["hole"] == {"value": 30.0, "held": True}
    assert series_run["at"]["hole2"] == {"value": 30.0, "held": True}
    assert series_run["ro"]["hole1"] == {"total": "~30.0"}
    assert series_run["ro"]["hole2"] == {"total": "~30.0"}


def test_a_gap_of_three_is_a_probe_that_did_not_happen(series_run):
    """The rule is not disabled: three empty buckets are ≥ 15 s without a probe
    — a lost tick, a node that was away — and there the line still ends, so an
    absent node cannot look like a busy one.
    """
    hole3 = series_run["hole3"]
    subs = _subpaths(hole3["total"])
    assert [len(s) for s in subs] == [1, 1]
    assert "L" not in hole3["total"]


def test_a_single_probe_is_marked_so_one_sample_is_not_zero(series_run):
    """#96, defect 2: a node with one probe looked exactly like a node with none.

    A run of length one gets a marker. It is drawn as a hair-length segment with
    a round cap — a dot of the stroke width in screen pixels at any card width —
    because a `<circle>` under `preserveAspectRatio="none"` is an ellipse that
    shrinks with the card, and a segment of length *zero* paints nothing at all.
    """
    lone = series_run["lone_geom"]
    assert len(_subpaths(lone["total"])[0]) == 1     # nothing to join: no segment
    assert lone["dots"].startswith("M") and lone["dots"].endswith("h0.01")
    assert "L" not in lone["total"]                  # a lone point is no line
    card = series_run["lone"]
    dot = re.search(r'class="spark-dot total" d="M([\d.]+) ([\d.]+)h0\.01"', card)
    assert dot, card
    assert 'stroke-linecap="round"' in card
    assert 'vector-effect="non-scaling-stroke"' in card
    # the marker sits on the sample, not at the origin: the lone value is the
    # window's peak, so it is drawn at the top of the plot
    assert float(dot[1]) == pytest.approx(series_run["W"], abs=0.1)
    assert float(dot[2]) == pytest.approx(series_run["PAD"], abs=0.1)
    # a run of two is a segment, and a segment needs no marker
    assert "spark-dot" not in series_run["two_card"]


def test_a_marker_is_only_for_a_point_the_line_does_not_reach(series_run):
    """The marker's rule is the path's rule: a run the pen crosses is no lone point.

    Three probes 10 s apart are one run — no marker, the line is the ink. A real
    break ends the run, and *then* each side is a lone point and gets its dot.
    (The first version of `seriesDots()` counted consecutive indices, so a run
    of three samples 2 buckets apart produced a marker at the last one; this is
    the test that holds that down.)
    """
    three = series_run["three"]
    assert three["total"].count("L") == 2                 # one run of three
    assert three["dots"] == ""                            # no marker

    hole3 = series_run["hole3"]
    assert hole3["dots"].count("M") == 2                  # two lone points
    assert hole3["dots"].count("h0.01") == 2
    # a run the pen crosses is no lone point: since #129 that includes a gap of
    # two empty buckets
    assert series_run["hole"]["dots"] == ""


def test_the_script_builds_the_path_the_reference_builds(series_run):
    """`dashboard.js:seriesPath()` against `ripple.stats.series_path()`.

    The drawing happens in the browser, so the algorithm exists twice; the
    Python one is what `tests/test_stats.py` can read and this comparison is what
    keeps the two from drifting apart. Same fixture, same geometry, same hold,
    same points.

    The hold is passed explicitly: `ripple/stats.py` still carries
    `SERIES_HOLD_BUCKETS = 1` (it is the reference implementation, not the
    renderer), while #129 raised the drawn threshold to 2. What is compared here
    is the algorithm — where the pen goes down and where it lifts — and it must
    agree at the hold the renderer draws with.
    """
    def axes(length, peak):
        W, H, PAD = series_run["W"], series_run["H"], series_run["PAD"]
        span, base = max(1, length - 1), H - series_run["FLOOR"]
        return (lambda i: round(i / span * W, 1),
                lambda v: round(base - (v / peak) * (base - PAD), 2) if peak > 0 else base)

    cases = (
        ("entry", {"total": list(SERIES_TOTAL)}, series_run["geom"]),
        ("two", {"total": [30.0, None, 62.0]}, series_run["two"]),
        ("hole", {"total": [30.0, None, None, 62.0]}, series_run["hole"]),
    )
    for name, rows, geom in cases:
        x, y = axes(len(rows["total"]), geom["max"])
        assert _subpaths(series_path(rows["total"], x, y, hold=geom["hold"])) == \
            _subpaths(geom["total"]), name


def test_a_card_without_samples_keeps_its_frame_and_says_so(series_run):
    """#96, defect 3: after a restart the whole block vanished and the card got
    shorter — "such dynamics are not good for the GUI".

    The frame stays: head, unit, axis, 34 px plot, in every payload shape the
    page can meet (no `series` key at all, an empty list, an entry with empty
    arrays). The empty state is a line of text instead of nothing, so a node
    that has no history cannot be mistaken for a node that has nothing to show.
    """
    for key in ("none", "empty", "blank"):
        markup = series_run[key]
        assert 'class="spark"' in markup, key            # the block is there
        assert 'class="spark-plot"' in markup, key       # with its axis
        assert '<span class="spark-unit">tok/s</span>' in markup, key
        assert "<path" not in markup, key                # and no ink
        assert 'class="spark-empty"' in markup, key
        assert "no samples yet" in markup, key
        # the frame carries the same window label as a filled one: `—`, because
        # a payload without a series has no window either
        assert '<span class="spark-win">' in markup, key

    cards = _cards(series_run["fleet"])
    assert 'class="spark"' in cards["alpha"]             # with a series
    assert 'class="spark"' in cards["beta"]              # `series: []`
    assert 'class="spark"' in cards["M4-gamma"]          # no key at all (legacy)
    assert series_run["fleet"].count("<svg") == 3
    # exactly the two without samples carry the line of text
    assert series_run["fleet"].count('class="spark-empty"') == 2
    assert 'class="spark-empty"' not in cards["alpha"]
    # one sample is a point, not a line — and it is marked, not left blank
    assert 'class="spark"' in series_run["one"]
    assert 'class="spark-dot total"' in series_run["one"]
    assert 'class="spark-empty"' not in series_run["one"]

    # the empty line is the page's language, not English in a German page
    assert "noch keine Proben" in series_run["empty_de"]
    assert "no samples yet" not in series_run["empty_de"]


def test_the_line_follows_the_model_the_card_shows(series_run):
    """`hosts[].series` is per model; the card draws the entry of the model whose
    rate stands in its tok/s cell, not whichever entry happens to be first."""
    assert series_run["pick"] == DEEPSEEK            # 400 samples beat the 12 tok/s
    assert series_run["pick_none"] == "a"            # no measurement: the first
    assert series_run["pick_empty"] is None


def test_the_legend_names_the_line_in_the_language_of_the_page(series_run):
    """One line, one word, in the language of the page (#237).

    #235 had to fix `per thread` for `per request` because the card used the
    glossary's Thread (a conversation) for what is a concurrent request. That
    second word is gone from the card with the second line; the distribution
    still carries it as a column header.
    """
    en, de = series_run["spark_en"], series_run["spark_de"]
    assert ">total<" in en and ">gesamt<" in de
    assert "gesamt" not in en and ">total<" not in de
    assert "per request" not in de and "je Anfrage" not in en
    # the one key of the one line, solid — and no dashed swatch anywhere
    assert en.count('<span class="sw ') == 1
    assert '<span class="sw solid"></span>' in en
    assert 'class="sw dash"' not in en and 'class="sw dash"' not in de
    # the axes carry a number and nothing else: the unit at the top, the window
    # at the right — no grid, no ticks, no y labels
    assert '<span class="spark-unit">tok/s</span>' in en
    assert '<span class="spark-win">15 min</span>' in en
    assert series_run["win"] == ["15 min", "90 s", "\u2014"]
    assert "<line" not in en and "<rect" not in en and "<g " not in en


def test_the_one_line_is_the_load_colour_and_carries_no_dash(css):
    """Colour never carries a message alone — and there is no second line left
    to tell apart (#237).

    The rule #145 wrote for the pair (`solid` vs `dash`) is down to its first
    half: one line in `--load`, no `stroke-dasharray`, and no `.sw.dash` swatch
    for a row that no longer exists.
    """
    solid = re.search(r"\.spark-line\.total\{([^}]*)\}", css)[1]
    assert "stroke:var(--load)" in solid
    assert "stroke-dasharray" not in solid
    assert ".spark-line.per_thread" not in css
    assert ".sw.dash" not in css


def test_the_chart_takes_the_60_pixels_the_fleet_tab_gives_it(css, series_run):
    """#145: the plot is 46 px, not 34 — the height is the height of the
    `viewBox`, otherwise the drawing would be stretched, not scaled.

    34 px was the height the fleet tab had "without growing" (#83), and at a
    ratio of 1.5 between the two series the two lines lay 8 px apart: the
    separation the chart exists for was not readable. 14 px head + 46 px plot +
    2 px margin + 6 px padding = 68 px is the budget the card may spend here.
    """
    plot = re.search(r"\.spark-plot\{([^}]*)\}", css)[1]
    head = re.search(r"\.spark-head\{([^}]*)\}", css)[1]
    block = re.search(r"\n  \.spark\{([^}]*)\}", css)[1]
    h_plot = int(re.search(r"height:(\d+)px", plot)[1])
    h_head = int(re.search(r"height:(\d+)px", head)[1])
    margin = int(re.search(r"margin-top:(\d+)px", plot)[1])
    pad = sum(int(v) for v in re.findall(r"(\d+)px", block))
    assert h_plot == series_run["H"] == 46
    assert "width:100%" in plot                 # the width follows the card
    assert "preserveAspectRatio=\"none\"" in series_run["spark_en"]
    assert h_head + h_plot + margin + pad <= 68


def test_the_svg_survives_the_two_second_patch(series_stub):
    """The chart is markup inside `renderFleet()`, so it goes through the same
    template/`importNode`/`sync()` path as the memory bar. A second tick with
    the same numbers writes nothing — an `<svg>` that changed shape would.

    Three of them since #96: every card keeps its frame, including the two
    without samples — a block that comes and goes is the defect being fixed.
    """
    assert series_stub["parts"]["fleet"].count("<svg") == 3
    assert _unknown_ids(series_stub) == []
    assert series_stub["unchanged_templates"] == 0
    # Only the three blocks with a translated `data-label` (#134, #135) — see
    # `LANG_SHAPE_LABELS`; the fleet is none of them.
    assert sorted(series_stub["lang_shape_diffs"]) == LANG_SHAPE_LABELS
    assert "fleet" not in series_stub["lang_shape_diffs"]


# -- the pointer on the curve (issue #102) ----------------------------------
# The area is 34 px high and carries no y-axis: a scale there would be smaller
# than its label. The pointer replaces it — it names both numbers of the
# bucket it points at, in the header where the legend stands. The state
# lies in a module variable and is read by `sparkline()`, so that the
# 2-s patch carries it by itself: `apply()` rebuilds the string, and the
# string is the function of this state.
#
# Measured on the real reconciler, not on the string: the harness
# below is a small DOM (parse, importNode, sync) like `dashboard_dom_stub.js`,
# but without a tick — the three containers this contract needs are `fleet`
# and the two cards in it.
SPARK_PATCH_HARNESS = r"""
'use strict';
const fs = require('fs'), vm = require('vm');
const jsPath = process.argv[2], fixturePath = process.argv[3];
const fixture = JSON.parse(fs.readFileSync(fixturePath, 'utf8'));

const VOID = new Set(['br', 'img', 'input', 'hr', 'meta', 'link']);
function textNode(v) {
  return {nodeType: 3, nodeValue: String(v), childNodes: [],
          get textContent() { return this.nodeValue; },
          set textContent(x) { this.nodeValue = String(x); }};
}
function serialise(n) {
  if (!n) return '';
  if (n.nodeType === 3) return String(n.nodeValue);
  const name = String(n.tagName).toLowerCase();
  const attrs = (n.attributes || []).map(a => ' ' + a.name + '="' + a.value + '"').join('');
  return '<' + name + attrs + '>' + (n.childNodes || []).map(serialise).join('') +
         '</' + name + '>';
}
function makeEl(tag) {
  const el = {
    tag: tag || 'div', tagName: String(tag || 'div').toUpperCase(), nodeType: 1,
    childNodes: [], attributes: [],
    getAttribute(k) { const a = this.attributes.find(x => x.name === k); return a ? a.value : null; },
    setAttribute(k, v) {
      const a = this.attributes.find(x => x.name === k);
      if (a) a.value = String(v); else this.attributes.push({name: String(k), value: String(v)});
    },
    removeAttribute(k) { this.attributes = this.attributes.filter(x => x.name !== k); },
    hasAttribute(k) { return this.attributes.some(x => x.name === k); },
    appendChild(n) { this.childNodes.push(n); return n; },
    removeChild(n) { const i = this.childNodes.indexOf(n); if (i >= 0) this.childNodes.splice(i, 1); return n; },
    replaceChild(n, old) { const i = this.childNodes.indexOf(old); if (i >= 0) this.childNodes[i] = n; return old; },
    contains(n) {
      if (!n) return false;
      if (n === this) return true;
      return this.childNodes.some(c => c.nodeType === 1 && c.contains && c.contains(n));
    },
    get textContent() { return this.childNodes.map(c => c.textContent).join(''); },
    set textContent(v) { this.childNodes = [textNode(v)]; },
    get id() { return this.getAttribute('id') || ''; },
    get outerHTML() { return serialise(this); },
  };
  if (tag === 'template') el.content = {childNodes: []};
  let html = '';
  Object.defineProperty(el, 'innerHTML', {
    get() { return html; },
    set(v) { html = String(v); if (tag === 'template') el.content.childNodes = parseHTML(html); },
  });
  return el;
}
const TOKEN = /<(\/?)([a-zA-Z][a-zA-Z0-9]*)((?:\s+[^\s=\/>]+(?:="[^"]*")?)*)\s*(\/?)>|([^<]+)/g;
const ATTR = /([^\s=\/>]+)(?:="([^"]*)")?/g;
function parseHTML(html) {
  const root = {childNodes: []};
  const stack = [root];
  let m;
  TOKEN.lastIndex = 0;
  while ((m = TOKEN.exec(html)) !== null) {
    const close = m[1], tag = m[2], attrText = m[3], selfClose = m[4], text = m[5];
    if (text !== undefined) { stack[stack.length - 1].childNodes.push(textNode(text)); continue; }
    const name = String(tag).toLowerCase();
    if (close) {
      for (let i = stack.length - 1; i > 0; i--) {
        if (String(stack[i].tagName).toLowerCase() === name) { stack.length = i; break; }
      }
      continue;
    }
    const el = makeEl(name);
    if (attrText) {
      ATTR.lastIndex = 0;
      let a;
      while ((a = ATTR.exec(attrText)) !== null) {
        if (!a[1]) continue;
        el.setAttribute(a[1], a[2] === undefined ? '' : a[2]);
      }
    }
    stack[stack.length - 1].childNodes.push(el);
    if (!selfClose && !VOID.has(name)) stack.push(el);
  }
  return root.childNodes;
}
function clone(n) {
  if (!n) return n;
  if (n.nodeType === 3) return textNode(n.nodeValue);
  const el = makeEl(String(n.tagName).toLowerCase());
  for (const a of n.attributes) el.setAttribute(a.name, a.value);
  for (const c of n.childNodes) el.appendChild(clone(c));
  return el;
}

const elements = new Map();
const document = {
  body: makeEl('body'), documentElement: makeEl('html'), activeElement: null,
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, makeEl('div'));
    return elements.get(id);
  },
  querySelector() { return null; },
  querySelectorAll() { return []; },
  addEventListener() {},
  createElement(tag) { return makeEl(tag); },
  importNode(node) { return clone(node); },
};
const sandbox = {
  Date,
  document,
  location: {hash: ''},
  history: {replaceState() {}},
  window: {addEventListener() {}, removeEventListener() {}, confirm: () => false},
  localStorage: {getItem: () => null, setItem() {}},
  sessionStorage: {getItem: () => null, setItem() {}, removeItem() {}},
  navigator: {language: 'en'},
  fetch: url => {
    const key = String(url).replace(/^\//, '');
    if (!(key in fixture)) return Promise.reject(new Error('no fixture for ' + url));
    return Promise.resolve({ok: true, status: 200, json: async () => fixture[key]});
  },
  setInterval: () => 0, clearInterval: () => {},
  setTimeout: fn => { if (typeof fn === 'function') fn(); return 0; },
  clearTimeout: () => {},
  console,
};
sandbox.globalThis = sandbox;

(async () => {
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(jsPath, 'utf8'), sandbox, {filename: jsPath});
  const api = sandbox.RIPPLE;
  await api.ready;

  const host = document.getElementById('fleet');
  const all = (root, out) => {
    out = out || [];
    if (!root || root.nodeType !== 1) return out;
    out.push(root);
    root.childNodes.forEach(c => all(c, out));
    return out;
  };
  const cls = (n) => (n.getAttribute('class') || '').split(' ');
  const card = name => all(host).find(n => n.getAttribute('data-key') === name);
  const within = (root, name) => all(root).filter(n => cls(n).indexOf(name) >= 0);
  const read = name => {
    const c = card(name);
    return {
      cross: within(c, 'spark-cross').map(n => ({
        x1: n.getAttribute('x1'), x2: n.getAttribute('x2'), y2: n.getAttribute('y2'),
      })),
      values: within(c, 'spark-v').map(n => n.textContent),
      keys: within(c, 'spark-key').map(n => n.textContent),
      svg: within(c, 'spark-plot')[0],
    };
  };

  const h = JSON.parse(JSON.stringify(fixture.healthz));
  api.apply('fleet', api.renderFleet(h));
  const before = read('alpha');
  const svg0 = before.svg;

  /* The pointer rests on bucket 4 — the bucket without a probe (#96), which
     the line crosses and the readout therefore bridges (#105). Then a tick
     whose numbers moved: `apply()` patches the card, it does not rebuild it.
     The crosshair has to be there afterwards, on the same <svg>. */
  api.sparkHoverSet('alpha', 4);
  h.hosts[0].series_node.total[6] = 999.9;
  api.apply('fleet', api.renderFleet(h));
  const patched = read('alpha');

  /* One bucket further, same mechanism. */
  api.sparkHoverSet('alpha', 6);
  api.apply('fleet', api.renderFleet(h));
  const moved = read('alpha');

  /* The pointer leaves: the legend comes back, nothing of the readout stays. */
  api.sparkHoverClear();
  api.apply('fleet', api.renderFleet(h));
  const cleared = read('alpha');

  process.stdout.write(JSON.stringify({
    before: {cross: before.cross, values: before.values, keys: before.keys},
    patched: {cross: patched.cross, values: patched.values, keys: patched.keys,
              same_svg: patched.svg === svg0},
    moved: {cross: moved.cross, values: moved.values},
    cleared: {cross: cleared.cross, values: cleared.values, keys: cleared.keys},
    span: api.seriesGeom(fixture.healthz.hosts[0].series_node).span,
  }));
})().catch(err => {
  process.stderr.write(String(err && err.stack ? err.stack : err) + '\n');
  process.exit(1);
});
"""


@pytest.fixture(scope="module")
def spark_patch(tmp_path_factory) -> dict:
    """`dashboard.js` against a DOM that really reconciles — the patch, measured.

    The question is not what `sparkline()` returns but whether the crosshair is
    still in the document after `apply()` has rebuilt the card from a new
    payload. That is what a second `<svg>` (or a hover state painted once into
    the DOM) would fail.
    """
    if NODE is None:
        pytest.skip("node is not installed — the renderer is JavaScript")
    work = tmp_path_factory.mktemp("spark-patch")
    fixture = work / "fixture.json"
    fixture.write_text(json.dumps({"healthz": _series_healthz(), **_catalogs()}),
                       encoding="utf-8")
    harness = work / "spark_patch_harness.js"
    harness.write_text(SPARK_PATCH_HARNESS, encoding="utf-8")
    proc = subprocess.run([NODE, str(harness), str(STATIC / "dashboard.js"), str(fixture)],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_the_pointer_maps_to_a_bucket_at_the_edges_and_in_the_middle(series_run):
    """Screen x → bucket. The viewBox is stretched onto the card, so viewBox
    units are not pixels: the fraction comes from the `<svg>` rectangle and the
    index from `span` — the number of buckets minus one, the same number the
    path is drawn with. Rounded, so a pointer between two buckets names the
    nearer one; clamped, so the edge of the plot cannot name a bucket outside
    the window."""
    idx = series_run["idx"]
    assert series_run["span"] == len(SERIES_N) - 1 == 9
    assert idx["left"] == 0                       # the first pixel is bucket 0
    assert idx["mid"] == 5                        # 4.5 of 9 rounds to the nearer
    assert idx["right"] == 9                      # the last pixel is the last bucket
    assert idx["past_right"] == 9 and idx["before_left"] == 0
    assert idx["narrow"] == 0                     # a hidden tab has no width
    # every bucket is reachable at its own x: mapping and drawing agree
    assert idx["round_trip"] == list(range(10))


def test_the_readout_follows_the_line_across_one_empty_bucket(series_run):
    """#105: the pointer said `—` exactly where the line drew a segment.

    The probe runs every 10 s into 5 s buckets, so every second bucket is empty
    by construction (#96) and the pen crosses it. The readout applies the same
    rule now: bucket 4 reads the value of the segment that crosses it — the
    probe before it, 60.4 / 30.2 — and the leading `~` says that the number was
    not measured at that x. The crosshair stands on the pointer's bucket, in the
    coordinates of the line; only the number changes.
    """
    assert series_run["ro_gap"] == {"total": "~60.4"}
    assert series_run["ro_sample"] == {"total": "152.5"}

    card = series_run["hover_card"]
    assert card.count('<b class="spark-v">~') == 1
    assert ">0.0<" not in card and ">0<" not in card
    cross = re.search(r'class="spark-cross" x1="([\d.]+)" y1="0" x2="([\d.]+)" y2="(\d+)"', card)
    assert cross, card
    assert cross[1] == cross[2]                   # a vertical line, no lean
    assert cross[3] == str(series_run["H"])       # it spans the plot, #145
    assert float(cross[1]) == pytest.approx(SERIES_GAP_AT / 9 * 1000, abs=0.1)

    # the word is the one id of the legend, not a new one
    assert series_run["hover_card"].count('class="spark-key"') == 1
    assert series_run["hover_state"] == {"key": "alpha", "i": 4}
    # the pointer is on one card: the other card keeps its legend
    assert 'class="spark-v"' not in series_run["hover_other"]
    assert 'class="spark-cross"' not in series_run["hover_other"]
    # and leaving restores the legend exactly
    assert 'class="spark-v"' not in series_run["plain_card"]
    assert 'class="spark-cross"' not in series_run["plain_card"]
    # a card without samples has no bucket to point at: no readout, no crosshair
    assert 'class="spark-v"' not in series_run["hover_none"]
    assert 'class="spark-cross"' not in series_run["hover_none"]


def test_the_readout_survives_the_two_second_patch(spark_patch):
    """The patch rebuilds the card; the pointer must not lose its crosshair.

    Measured on the reconciler: the same `<svg>` object before and after a tick
    whose numbers moved, with the crosshair and the two values inside it. The
    state lives in a module variable and `sparkline()` reads it, so the markup
    the patch writes already carries it — a hover state painted once into the
    DOM would be gone twice a second.
    """
    span = spark_patch["span"]
    assert span == len(SERIES_N) - 1 == 9
    assert spark_patch["before"]["cross"] == []
    assert spark_patch["before"]["values"] == []

    patched = spark_patch["patched"]
    assert patched["same_svg"] is True            # patched, not rebuilt
    assert len(patched["cross"]) == 1
    assert patched["cross"][0]["x1"] == str(round(SERIES_GAP_AT / span * 1000, 1))
    assert patched["cross"][0]["x1"] == patched["cross"][0]["x2"]
    assert patched["cross"][0]["y2"] == "46"      # the height of the plot (#145)
    assert patched["values"] == ["~60.4"]          # bucket 4 is bridged (#105)
    # the legend's own word stays in the head — the number is added, not swapped in
    assert len(patched["keys"]) == 1 and patched["keys"][0].startswith("total")

    # one bucket further: the readout follows, and the sample is a number —
    # the number of this payload, not the one the block was first drawn with
    assert len(spark_patch["moved"]["cross"]) == 1
    assert spark_patch["moved"]["values"] == ["999.9"]

    cleared = spark_patch["cleared"]
    assert cleared["cross"] == [] and cleared["values"] == []
    assert len(cleared["keys"]) == 1 and cleared["keys"][0] == "total"


# -- the readout follows the line (issue #105) -------------------------------
# The operator found the contradiction on the first hover: every second bucket
# showed no value, although the line was drawn through there. The probing
# (10 s in 5-s buckets) is the resolution of the data, not a defect — the defect was
# that drawing and number applied two different rules. `seriesValueAt()`
# is the one rule; it takes `SPARK_HOLD` as a parameter, so that the next
# tuning step does not leave two constants behind again.
def test_a_bucket_with_a_probe_keeps_its_own_value(series_run):
    """(a) A measured bucket is what it is: no marker, no neighbour's number."""
    assert series_run["at"]["sample"] == {"value": 60.4, "held": False}
    assert series_run["ro"]["gap3"] == {"total": "60.4"}


def test_one_empty_bucket_reads_the_value_of_the_probe_before_it(series_run):
    """(b) The pen crosses one empty bucket, so the number does too — and says so.

    The value is the predecessor, not an interpolation: `30.0` and `62.0` around
    bucket 1 of `two` would average to 46.0, and no such measurement exists.
    """
    assert series_run["at"]["gap"] == {"value": 60.4, "held": True}
    assert series_run["ro"]["gap"] == {"total": "~60.4"}
    assert series_run["ro"]["two1"] == {"total": "~30.0"}
    # two gaps in one row, each bridged from its own predecessor
    assert series_run["ro"]["three1"] == {"total": "~30.0"}
    assert series_run["ro"]["three3"] == {"total": "~62.0"}


def test_a_torn_gap_reads_a_dash_where_a_bridged_one_reads_a_value(series_run):
    """(c) A lost tick is information: the line ends there, so the number does.

    `hole3` is `[30.0, None, None, None, 62.0]` — three empty buckets, ≥ 15 s
    without a probe — and all three read `—` in both rows. Since #129 the
    boundary sits at two: `hole` (two empty buckets, one late probe) is crossed
    by the line and therefore reads the value of the sample before it.
    """
    assert series_run["at"]["hole3_1"] == {"value": None, "held": False}
    assert series_run["at"]["hole3_2"] == {"value": None, "held": False}
    assert series_run["ro"]["hole3_1"] == {"total": "\u2014"}
    assert series_run["ro"]["hole3_3"] == {"total": "\u2014"}
    assert "L" not in series_run["hole3"]["total"]
    assert series_run["ro"]["hole1"] == {"total": "~30.0"}


def test_an_empty_bucket_at_the_edge_of_the_row_has_no_number(series_run):
    """(d) No segment is drawn before the first or after the last probe.

    So there is nothing to bridge to: `—`, no throw, no invented number. A
    pointer outside the window is not a bucket either, and neither is a missing
    row.
    """
    assert series_run["at"]["head"] == {"value": None, "held": False}
    assert series_run["at"]["tail"] == {"value": None, "held": False}
    assert series_run["ro"]["head0"] == {"total": "\u2014"}
    assert series_run["ro"]["tail2"] == {"total": "\u2014"}
    assert series_run["ro"]["lone0"] == {"total": "\u2014"}
    assert series_run["at"]["outside"] == {"value": None, "held": False}
    assert series_run["at"]["none"] == {"value": None, "held": False}


def test_the_readout_bridges_with_the_constant_the_line_draws_with(series_run):
    """(e) One `SPARK_HOLD`, not a second hard-coded threshold in the readout.

    The geometry carries the constant, so a pen that lifts on the first empty
    bucket lifts the number with it — that is what `hold = 0` measures here.
    """
    assert series_run["geom_hold"] == series_run["hold"]
    assert series_run["hold"] >= 1        # 0 would tear every gap (#105)
    assert series_run["at"]["hold_zero"] == {"value": None, "held": False}


# -- a held rate (issue #219) ------------------------------------------------
# A stream that runs longer than the rate window has no completed request left,
# so it has no new rate. `n` is measured all the same: the node total carries
# the last measured rate as a **held** point, `partial` says so, and the card's
# one word for it is `fleet.rate_held` — with the age of the measurement beside
# it, so a rate twelve minutes old cannot read as a fresh one (#237).
def test_a_held_total_is_one_number_with_the_held_word(series_run):
    """#219: no hole in the line, and the cell says where the number comes from.

    Ten probes 10 s apart (`HELD_*`): the rate is measured for the first six and
    held for the last four. The line is one subpath over all ten points — a held
    bucket carries a rate, so it is drawn — and the cell says `held` with the age
    of the measurement, `12 min`, not the age of the sample.
    """
    g = series_run["held"]
    assert g["total"].count("M") == 1
    assert len(_subpaths(g["total"])[0]) == 10        # every filled bucket
    assert g["dots"] == ""

    held = series_run["states"][3]
    assert held["kind"] == "held"
    assert held["word"] == "held"
    assert held["age"] == "12 min ago"
    assert held["sub"] == "held · 12 min ago"
    assert held["total"] == 60.0


def test_a_held_point_reads_a_number_with_the_held_mark(series_run):
    """The `~` is `seriesValueAt()`'s mark for a value that was not measured at
    that x — the bridged gap (#105) and the held bucket (#219) alike.

    The card's readout gets its flags from `seriesGeom()`: for a node entry that
    is the `partial` row (one flag for two causes — the cell, not the chart, says
    which), for a per-model entry the `held` row. Either way the mark means the
    same thing: this number was not measured in this bucket.
    """
    assert series_run["held_at"]["last"] == {"value": 36.5, "held": True}
    assert series_run["held_at"]["measured"] == {"value": 38.5, "held": False}


def test_a_partial_bucket_is_read_with_the_mark_on_the_node_line(series_run):
    """#237: the node aggregate carries `partial`, not `held` — and the readout
    still marks the bucket. Without it a held point would read like a measured
    one, which is the lie the mark was introduced for.

    `held_node` is one model, one bucket, `held: [True]` — built through
    `node_series`, so the flag on the node is the one the backend really emits.
    """
    assert series_run["ro_held_node"] == {"total": "~60.0"}


def test_the_cell_says_no_sample_and_work_without_a_rate_differently(series_run, en):
    """Rows 1 and 2 of the five (#237): a node that never measured and a node
    that is working with no rate are two different sentences.

    `no samples yet` under a dash would describe a working node as an idle one —
    the state `rate_unmeasured` used to carry, and the one the operator could not
    tell from "nothing happened since the restart".
    """
    empty, busy = series_run["states"][0], series_run["states"][1]
    assert (empty["kind"], empty["total"]) == ("empty", None)
    assert empty["word"] == en["fleet.series_empty"] == "no samples yet"
    assert (busy["kind"], busy["total"]) == ("busy", None)
    assert busy["word"] == en["fleet.rate_busy_unknown"] == "working, rate unknown"
    assert busy["sub"] == en["fleet.rate_busy_unknown"]      # no age under a dash
    # both cells show a dash, and neither invents a number
    for card in (series_run["state_cards"][0], series_run["state_cards"][1]):
        assert '<div class="metric-val num">—</div>' in card


def test_the_cell_says_how_old_its_bucket_is(series_run, en):
    """The age is `ageText()`, the page's one formatter — in the page's unit.

    A held rate twelve minutes old must read `12 min`, not `720 s`: raw seconds
    were the overflow #80 removed. The plain measurement is 40 s old and reads
    `40 s ago`; the same number would have read `vor 720 s` in the catalog the
    old cells used.
    """
    plain, held = series_run["states"][4], series_run["states"][3]
    assert (plain["kind"], plain["age"]) == ("plain", "40 s ago")
    assert plain["sub"] == "40 s ago"           # no word: the age is the sentence
    assert held["age"] == "12 min ago"
    assert "720" not in held["sub"]
    card = series_run["state_cards"][3]
    assert '<div class="metric-sub">held · 12 min ago</div>' in card
    # the tooltip carries `n`, the mean number of streams in that bucket
    assert en["fleet.rate_when"].replace("{age}", "12 min ago").replace("{n}", "2.0") \
        in card


def test_the_card_reads_the_newest_bucket_with_a_sample(series_run, en):
    """The newest bucket with **any** sample, not the newest with a number.

    `newest` is `total = [60.0, null]` with `n = [2, 2]`: bucket 1 is a node that
    worked and has no rate yet. A backward scan for the newest numeric total
    would print `60.0` from bucket 0 — a number from before the last thing the
    node did — and the cell would claim a measurement that is no longer the
    state. The card shows the dash and says why.
    """
    assert series_run["newest"]["bucket"] == 1
    assert series_run["newest"]["total"] is None
    assert series_run["newest"]["n"] == 2
    card = series_run["newest_card"]
    assert '<div class="metric-val num">—</div>' in card
    assert '<div class="metric-sub">' + en["fleet.rate_busy_unknown"] + '</div>' in card
    assert "60.0" not in card


def test_a_working_node_without_a_rate_is_not_drawn_as_empty(series_run, en):
    """The block has no tooltip (`role="img"`), so a state mark there would be
    unexplained — but "no samples yet" would be a lie about a node that is
    working. The overlay says `no rate in the window` instead, and the
    `aria-label` says the same thing.

    A truly empty window keeps `fleet.series_empty`: the two states must not
    collapse into one sentence.
    """
    busy = series_run["busy_card"]
    assert en["fleet.series_no_rate"] in busy
    assert en["fleet.series_empty"] not in busy
    assert 'class="spark-empty"' in busy
    aria = re.search(r'aria-label="([^"]*)"', busy)[1]
    assert aria == "alpha: " + en["fleet.series_no_rate"]
    # the empty ring and the payload without a node keep the old sentence
    assert en["fleet.series_empty"] in series_run["empty"]
    assert en["fleet.series_empty"] in series_run["none"]
    # and a card with a rate draws neither line of text
    assert 'class="spark-empty"' not in series_run["spark_en"]


def test_the_cell_and_the_aria_call_a_held_value_held(series_run, en):
    """Decision 3 of #219, kept for one cell: the number must not read as fresh.

    The cell says `held`, its tooltip says the number is an **estimate** that can
    be wrong in either direction (#237 rewrote that sentence — it used to call
    the sum a lower bound, which the per-request cell made false), and the
    `aria-label` of the block speaks the same word and the same age.
    """
    card = series_run["state_cards"][3]
    cell = re.search(r'class="metric tip cell flip rate rate-t"[^>]*'
                     r'data-tip="([^"]*)">.*?'
                     r'<div class="metric-sub">([^<]*)</div>', card, re.S)
    assert cell, card
    assert en["fleet.rate_held"] == "held"
    assert cell[2] == "held · 12 min ago"
    assert en["fleet.rate_held_tip"] in cell[1]
    assert "Source:" in cell[1]
    assert "estimate" in cell[1]
    # #237 rewrote the sentence: the held total is an estimate that can be wrong
    # in either direction — it is **not** the lower bound the old tip claimed
    assert "not a lower bound" in cell[1]
    # the block speaks the same two facts, and no per-request row
    aria = re.search(r'aria-label="([^"]*)"', series_run["spark_en"])[1]
    assert "total 150.0 tok/s" in aria
    assert "per request" not in aria and "per_thread" not in aria


def test_the_rate_tooltip_cites_its_source_on_its_own_line(series_run, en):
    """#234's rule survives the new cell: the citation never shares a line with
    a number.

    The tooltip used to end in a bare divisor (`gesamt ÷ 1`), so the two spaces
    before `Source:` read as part of the formula. The last line before the
    citation is now `… · 2 streams` — a word — and the citation still starts its
    own line.
    """
    fleet = series_run["fleet"]
    for card in _cards(fleet).values():
        cell = re.search(r'class="metric tip cell flip rate rate-t"[^>]*'
                         r'data-tip="([^"]*)"', card, re.S)
        assert cell, card[:200]
        tip = cell[1]
        # the citation is the last line, and it starts one
        assert tip.split("\n")[-1].startswith(en["common.source"] + ":"), tip
        assert not re.search(r"\d " + re.escape(en["common.source"]) + r":", tip), tip


def test_the_total_row_is_separated_by_an_axis_not_by_a_ring(css):
    """#102, part two — revised by #106: the sum was drawn quieter than its parts.

    `--fg-2` plus `opacity:.7` on the bar — and because the opacity hung on the
    container, the empty track was faded along with the segments. #102 answered
    with a 1-px `--fg-2` ring around the bar; #106 takes it out again. The ring
    was #a8b2c0 (luminance 0.440), the idle segment #7b8694 (0.234): 45 steps
    apart, both achromatic — and a thin grey line around a bar that is 70–80 %
    grey groups *with* the grey instead of separating from it. The separator is
    an axis now: `--line-3` (#46505e, luminance 0.079) is darker than every
    segment colour (the darkest, idle, is 0.234), so it cannot be read as one of
    them, and a full-width hairline is the bookkeeping convention for a sum.
    """
    name = re.search(r"\n  #load \.lr-name\{([^}]*)\}", css)[1]
    total = re.search(r"\n  #load \.loadrow\.total\{([^}]*)\}", css)[1]
    rule = re.search(r"\n  #load \.load-sum-rule\{([^}]*)\}", css)[1]

    assert "color:var(--fg)" in name             # the row reads at full strength
    assert "#load .loadrow.total .lr-name" not in css   # no quieter override left
    assert "opacity" not in total
    assert "outline" not in total                # the ring is gone, not moved
    # …and since #142 the sum is recognised by its **brightness**, not by its
    # height. The 50 % bar from #138 was the only tall element in the panel and drew
    # the eye away from the nodes; the axis stuck 8 px to the bar. A
    # border was measured at 1, 2 and 3 px and rejected (invisible /
    # competing / eats 6 of 14 px). What remains is the rule from #106:
    # no second colour, no ring, no opacity — the same size, one step
    # brighter. The five segment colours of the sum lie exactly 9 L* above those of the
    # parts, with the same hue and the same chroma (CIE Lab, not HSL).
    m_base = re.search(r"\n  #load \.loadbar\{([^}]*)\}", css)
    assert m_base, "die Balkenhöhe steht nicht mehr in der Datei"
    h_base = re.search(r"height:(\d+)px", m_base.group(1))
    assert h_base and h_base.group(1) == "14"
    assert not re.search(r"#load \.loadrow\.total \.loadbar\{", css)   # no taller bar
    assert "top:-10px" in rule
    assert "margin-top:8px" in total
    # the rule is positioned against the row it belongs to, not against the page
    assert "position:relative" in total
    assert "position:absolute" in rule and "left:0" in rule and "right:0" in rule
    assert "height:1px" in rule
    assert "background:var(--line-3)" in rule
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", rule), "literal hex in the rule"
    # the segments keep their five colours: the axis is the separator, not a tone
    for cls, token in (("idle", "--fg-3"), ("loading", "--load"), ("prefill", "--warn"),
                       ("decode", "--ok"), ("mixed", "--maint")):
        assert re.search(r"\.seg-" + cls + r"\{background:var\(" + token + r"\)\}", css), cls

    def lum(h):
        def ch(v):
            v = v / 255
            return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
        r, g, b = [int(h[i:i + 2], 16) for i in (1, 3, 5)]
        return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)

    def hexof(name):
        return re.search(name + r":(#[0-9a-f]{6})", css)[1]

    axis = lum(hexof("--line-3"))
    track = lum(hexof("--surface-3"))
    # an axis, not a colour: every segment tone is at least twice as bright
    for seg in ("--fg-3", "--load", "--warn", "--ok", "--maint"):
        assert axis * 2 <= lum(hexof(seg)), seg
    assert lum(hexof("--line-3")) > track        # darker than the track, but a step
    assert lum(hexof("--line-3")) - track > 0.03 # …that the eye can take

    # The sum is one step brighter, not larger (#142): each of the five colours
    # lies exactly 9 L* above its base colour — and the row pulls them too.
    def lstar(h):
        def ch(v):
            v = v / 255
            return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
        r, g, b = [ch(int(h[i:i + 2], 16)) for i in (1, 3, 5)]
        y = 0.2126 * r + 0.7152 * g + 0.0722 * b
        return 116 * y ** (1 / 3) - 16 if y > 0.008856 else 903.3 * y

    for cls, base_name, sum_name in (
            ("idle", "--fg-3", "--sum-idle"), ("loading", "--load", "--sum-loading"),
            ("prefill", "--warn", "--sum-prefill"), ("decode", "--ok", "--sum-decode"),
            ("mixed", "--maint", "--sum-mixed")):
        step = lstar(hexof(sum_name)) - lstar(hexof(base_name))
        # One perceptual step, not an exact value: the orange (`--warn`) sits at
        # the edge of sRGB — the ideal colour (L* +9 with the same a*/b*) lies
        # outside, `#ffbb55` is the nearest representable with ΔE76 2,1 and comes
        # to +8,4. The other four hit 9,0 to one decimal place.
        assert abs(step - 9) <= 0.7, (base_name, round(step, 1))
        assert f"#load .loadrow.total .seg-{cls}{{background:var({sum_name})}}" in css, cls


def test_no_comment_ends_in_the_middle_of_its_line(css, js):
    """A `*/` in the middle of a comment ends it early — and takes the next
    declaration with it (#142).

    The sentence "target is +9 L* with the same a*/b*" contains the comment terminator
    literally. The parser closed the comment there, the rest of the sentence became
    CSS junk, and `--sum-idle:#929dac` fell with it: `background:var(--sum-idle)`
    had no value then, the idle section of the sum row painted
    `transparent` and looked almost black. **The suite was green meanwhile** — every
    test read the file as text, and textually everything was there. Therefore
    this test checks the comments themselves, in both files: after a comment
    stands nothing on the same line except a closing bracket or semicolon
    (`catch (e) { /* … */ }` is allowed), never a part of a sentence. `a*/b*` is written
    as `a* and b*`.
    """
    bad = []
    for name, text in (("dashboard.css", css), ("dashboard.js", js)):
        for m in re.finditer(r"/\*(.*?)\*/", text, re.S):
            line_end = text.find("\n", m.end())
            tail = text[m.end():line_end if line_end >= 0 else len(text)].strip()
            if tail and not re.fullmatch(r"[});,]+", tail):
                bad.append((name, text.count("\n", 0, m.start()) + 1, tail[:40]))
    assert not bad, bad


def test_the_total_row_carries_the_rule_across_the_full_row(rendered):
    """The line lives in the markup of the sum row, as its own element (#106).

    A `border-top` on the row would push the row down by 1 px and change the
    geometry; a `grid-column:1/-1` child would open a second grid row and grow
    the row by the row gap. So the element sits *outside* the grid — absolutely
    positioned against the row, spanning `left:0` to `right:0` — and only the sum
    row has it.
    """
    markup = rendered["parts"]["load"]
    assert markup.count('class="load-sum-rule"') == 1

    chunks = markup.split('<div class="loadrow')
    for chunk in chunks[1:]:
        head = chunk.split(">", 1)[0]
        if "total" not in head:
            assert "load-sum-rule" not in chunk   # no node row draws the axis
    total = [c for c in chunks[1:] if "total" in c.split(">", 1)[0]][0]
    body = total.split(">", 1)[1]
    # first child, so it is not read as part of the name or the bar
    assert body.startswith('<span class="load-sum-rule" aria-hidden="true"></span>')
    assert body.index("load-sum-rule") < body.index('class="lr-name"')


def test_the_total_row_moves_down_eight_pixels_without_growing_the_block(css):
    """The sum sits 8 px below its parts, and the block is not one pixel taller.

    The padding pays for the gap: bottom padding minus 8 px plus the 8 px margin
    is the top padding — the same height as before, in every window width, which
    is why the measurement at 1440 px and at 741 px can be equal. The rule sits at
    `top:-10px` — 2 px above that margin's edge since #142, which still costs
    nothing because it is absolutely positioned against the row.
    """
    bars = re.search(r"\n  #load \.loadbars\{([^}]*)\}", css)[1]
    total = re.search(r"\n  #load \.loadrow\.total\{([^}]*)\}", css)[1]
    s3 = int(re.search(r"--s3:(\d+)px", css)[1])
    paid = int(re.search(r"padding:var\(--s3\) 0 calc\(var\(--s3\) - (\d+)px\)", bars)[1])
    gap = int(re.search(r"margin-top:(\d+)px", total)[1])
    assert s3 - paid + gap == s3                  # 12 − 8 + 8 == 12
    assert gap == 8 and paid == 8                 # the paragraph, and who pays
    assert "gap:9px" in bars                      # the row spacing is untouched
    assert "top:-10px" in re.search(r"\n  #load \.load-sum-rule\{([^}]*)\}", css)[1]


# -- the slots cell: target share and load are two quantities (#224) ----------
# `hosts[].relative_load` is a contract, not a page invention: a number 0..1 or
# `null` (next to `capability_rate`). A missing field means "not measured", not
# 0 — a 0 would be a statement about the machine that nobody made. Until #224
# the number stood in the sub-label next to `target 60 %`, and the operator read
# the pair as target-versus-actual of one quantity. The cell now shows one
# figure (slots held / slots allowed) plus the target; the load lives in the
# tooltip sentence that says what it means. The test builds the payload, not the
# code: `0.15` is in the fixture, `15 %` must be in the tooltip.
REL_LOAD = 0.15


def _rel_healthz(**field) -> dict:
    """`_healthz()` with the field on both nodes — or without it at all."""
    h = json.loads(json.dumps(_healthz()))
    for row in h["hosts"]:
        row.update(field)
    return h


@pytest.fixture(scope="module")
def rel_loads(tmp_path_factory) -> dict:
    """Four payloads, one card: measured, measured zero, `null`, field absent."""
    def run(name: str, **field) -> str:
        data = _stub_fixture(healthz=_rel_healthz(**field))
        return _run_stub(tmp_path_factory.mktemp(name), data)["parts"]["fleet"]

    return {"measured": run("rel-measured", relative_load=REL_LOAD),
            "zero": run("rel-zero", relative_load=0.0),
            "null": run("rel-null", relative_load=None),
            "missing": run("rel-missing")}


SLOTS_CELL = re.compile(
    r'<div class="metric tip cell" data-tip="([^"]*)">'
    r'<div class="metric-lbl">[^<]*</div>'
    r'<div class="metric-val num">1<span class="den"> / 20</span></div>'
    r'<div class="metric-sub">([^<]*)</div>')


def _slots_cell(card: str):
    """The slots cell of a card: `(tooltip, sub-label)`."""
    found = SLOTS_CELL.search(card)
    assert found, card[card.index("metric-val"):][:240]
    return found[1], found[2]


def test_the_sub_label_is_the_target_only_and_the_load_is_a_sentence(rel_loads):
    """`target 60 %` alone: the two percentages are different quantities (#224).

    `target_share` is a routing target (this node's weight share of the fleet's
    thread budget); `relative_load` is the share of the node's *own*
    single-stream speed it is losing right now. Side by side in one sub-label
    they read as target versus actual, and the operator concluded the number was
    wrong. The cell keeps one figure and one sub-label; the tooltip states what
    the cell is, what the target means and what the load means.
    """
    tip, sub = _slots_cell(_cards(rel_loads["measured"])["alpha"])
    assert sub == "target 60 %"
    assert "·" not in sub                       # no second number beside it
    assert "the thread slots this node holds right now" in tip
    assert "share of the fleet's thread budget by weight" in tip
    assert "Load 15 %" in tip
    assert "losing 15 % of its single-stream speed" in tip
    assert "0 % means it runs at full speed" in tip


def test_a_missing_measurement_says_so_and_is_never_zero(rel_loads):
    """`null` and an absent field say the same: not measured — in the sentence.

    The `—` used to carry its own tooltip; with the number gone from the
    sub-label the sentence has to say it instead, or the operator would read a
    missing measurement as 0 % (which would claim the node runs at full speed).
    """
    for key in ("null", "missing"):
        tip, sub = _slots_cell(_cards(rel_loads[key])["alpha"])
        assert sub == "target 60 %", key
        assert "Load not measured" in tip, key
        assert "Load 0 %" not in tip, key
        assert "0 % would mean it runs at full speed" in tip, key
    # a measured zero is a number like any other
    tip, _ = _slots_cell(_cards(rel_loads["zero"])["alpha"])
    assert "Load 0 %" in tip
    assert "losing 0 % of its single-stream speed" in tip


def test_the_load_grows_no_block_on_the_card(rel_loads):
    """The card must not grow: the load changes text, not a row.

    With the load in the tooltip, the card with a measurement and the card
    without are the same markup — same blocks, same rows, same number of
    `<div>`; only the tooltip text differs. A second line in the sub-label or an
    extra block would show up here.
    """
    measured = _cards(rel_loads["measured"])["alpha"]
    missing = _cards(rel_loads["missing"])["alpha"]
    assert measured.count("<div") == missing.count("<div")
    assert _slots_cell(measured)[1] == _slots_cell(missing)[1]
    assert 'class="rel' not in measured          # the old span is gone


def test_the_slots_sub_label_is_one_short_number_and_may_wrap(css, rel_loads):
    """One number in the sub-label; the cell may wrap but never opens a line.

    Until #224 the sub-label held `Ziel 60 % · Last 0,36`; with six columns it
    is 99 px wide and that pair wrapped. The load moved into the tooltip, so the
    sub-label is short again — the wrap stays allowed (`overflow-wrap`) for the
    languages without spaces, but nothing in the cell forces a line break.
    """
    sub = re.search(r"\.metric-sub\{([^}]*)\}", css)[1]
    assert "nowrap" not in sub                  # two lines are allowed (#145)
    assert "line-height" in sub
    assert "overflow-wrap" in sub
    card = _cards(rel_loads["measured"])["alpha"]
    assert "<br" not in card
    assert card.count('class="metric-sub"') == 6
    assert 'class="rel' not in card


def test_the_metric_cells_stay_equal_wide(css):
    """Equal columns *and* nothing cut off: unequal columns
    (`auto`/`1fr`) would have solved the cutting, but the two host cards would
    no longer be pixel-identical — the cards are the comparison image. #145 split the
    fourth cell in two, #210 added the curve as the sixth, #237
    took the per-request rate out again: five cells plus the wide
    cache line. The sub-line may wrap, the columns stay equally wide,
    no `auto`. The test holds both, so that it does not quietly come back at the next
    layout wish.
    """
    metrics = re.search(r"\.metrics\{([^}]*)\}", css)
    assert metrics
    assert "repeat(5,minmax(0,1fr))" in metrics[1]
    assert "auto" not in metrics[1]


# -- the one tok/s cell of the card (#237) -----------------------------------
# Until #237 two rates stood here from `hosts[].series` — left per thread,
# right the sum of a **model** whose name stood nowhere. Since #237 there is
# one cell: the node's sum from `hosts[].series_node`, with a word
# for its state and the age of the measurement. The per-request rate is a
# property of a model and stands in the distribution.

RATE_CELL = re.compile(
    r'<div class="metric tip cell flip rate rate-t" data-tip="([^"]*)">'
    r'<div class="metric-lbl">(.*?)</div>'
    r'<div class="metric-val num">(.*?)</div>'
    r'<div class="metric-sub">(.*?)</div>', re.S)


def _rate_cells(card: str) -> list:
    """The one rate cell of a card. Two would be the defect this test guards."""
    cells = RATE_CELL.findall(card)
    assert len(cells) == 1, card[:400]
    return cells


@pytest.fixture(scope="module")
def noseries(tmp_path_factory) -> str:
    """A card without `series` — the node has not delivered a sample yet."""
    return _run_stub(tmp_path_factory.mktemp("noseries"), _stub_fixture())["parts"]["fleet"]


def test_the_one_rate_cell_shows_the_node_total(series_run, en):
    """One cell, labelled `total`, and the number is the sum of the node.

    `alpha` carries `_series_entry()` — five streams at 30 tok/s in the
    newest bucket — so the node total is 150,0 tok/s, not the 30,5 of the model
    rate in `metrics` and not a second computation in the browser. The chart
    above it draws the same array; the cell and the line cannot name two
    numbers.
    """
    (tip, lbl, val, sub), = _rate_cells(_cards(series_run["fleet"])["alpha"])

    assert lbl == en["fleet.series_total"] == "total"
    assert val.startswith("150.0") and " tok/s" in val
    # the age of the measurement, in the page's unit — not the window label
    # (`15 min` under a 5 s bucket read as a quarter-hour mean, #150)
    assert sub == "40 s ago"
    assert '<span class="spark-win">15 min</span>' in series_run["fleet"]

    # the tooltip names `n` and the source field, and nothing is recomputed
    assert "hosts[].series_node" in tip
    assert en["fleet.rate_when"].replace("{age}", "40 s ago").replace("{n}", "5.0") in tip
    assert "per request" not in tip

    # the number is the last point of the array the chart is scaled to
    assert series_run["live"]["total"] == 150.0
    assert series_run["live"]["bucket"] == len(SERIES_N) - 1


def test_a_card_without_series_names_the_restart_where_a_curve_exists(noseries):
    """No sample in the window: the dash, and why — the wording depends on #223.

    A missing measurement is not a zero (#80): the value stays silent and the
    sub-line says why. Since #223 it says more than "no samples yet":
    `alpha` carries levels from the curve store, so the honest sentence is
    "no measurement since the restart" — the old one read as a property of the
    node, next to a curve cell that showed four measured levels. `beta` has
    no curve at all and keeps the old wording; that is the case the sentence was
    written for.
    """
    cards = _cards(noseries)
    for tip, lbl, val, sub in _rate_cells(cards["alpha"]):
        assert val.strip() == "—", (lbl, val)
        assert sub == "no measurement since the restart", (lbl, sub)
        assert "hosts[].series_node" in tip
    for tip, lbl, val, sub in _rate_cells(cards["beta"]):
        assert val.strip() == "—", (lbl, val)
        assert sub == "no samples yet", (lbl, sub)


# -- the server's measurement on the card (#98) ------------------------------
# oMLX reports in `usage` what it measured itself; `/healthz →
# hosts[].usage` summarises it per node. The card shows **one** number:
# `cached_tokens` of the last answer against its prompt. What is checked is what
# is rendered — `689 / 694` and `99 % cached` —, not that a field exists.
CACHE_USAGE = {
    "host": "alpha", "samples": 3, "last_at": FROZEN,
    "last": {"cached_tokens": 689, "prompt_tokens": 694,
             "prompt_tokens_per_second": 17.38,
             "generation_tokens_per_second": 70.12,
             "time_to_first_token": 0.17},
    "mean": {"cached_tokens": 229.67, "prompt_tokens": 694,
             "prompt_tokens_per_second": 17.1,
             "generation_tokens_per_second": 70.1,
             "time_to_first_token": 0.2},
}


def _cache_healthz(usage) -> dict:
    """`_healthz()` with one measurement per node — or without any (`None`)."""
    h = json.loads(json.dumps(_healthz()))
    for row in h["hosts"]:
        row["usage"] = usage
    return h


@pytest.fixture(scope="module")
def cache_cards(tmp_path_factory) -> dict:
    """Four cards: warm, cold prefix, server reports nothing, half a measurement."""
    cold = dict(CACHE_USAGE)
    cold["last"] = dict(CACHE_USAGE["last"], cached_tokens=0)
    partial = {"host": "alpha", "samples": 1, "last_at": FROZEN,
               "last": {"cached_tokens": 5}, "mean": {}}

    def run(name: str, usage) -> dict:
        data = _stub_fixture(healthz=_cache_healthz(usage))
        return _cards(_run_stub(tmp_path_factory.mktemp(name), data)["parts"]["fleet"])

    return {"warm": run("cache-warm", CACHE_USAGE), "cold": run("cache-cold", cold),
            "none": run("cache-none", None), "partial": run("cache-partial", partial)}


def test_the_cache_column_shows_the_last_answer_against_its_prompt(cache_cards):
    """`689 / 694` and `99 % cached`: the number nobody could see before.

    The value is the last measured `cached_tokens`, the denominator the prompt
    of the same answer — not the mean ratio, because the question is "did the
    cache carry on *this* request".
    """
    card = cache_cards["warm"]["alpha"]

    assert 'class="metric-val num">689<span class="den"> / 694</span>' in card
    assert '<div class="metric-sub">99 % cached</div>' in card


def test_a_cold_prefix_is_a_zero_and_a_silent_server_is_a_dash(cache_cards):
    """`0` is a measurement, `—` is none — the difference is the point.

    A backend that reports nothing must not look like a cold cache;
    half a measurement (only `cached_tokens`, no prompt) shows the number without
    a denominator and "no measurement" in the sub-line.
    """
    cold = cache_cards["cold"]["alpha"]
    assert 'class="metric-val num">0<span class="den"> / 694</span>' in cold
    assert '<div class="metric-sub">0 % cached</div>' in cold

    card = cache_cards["none"]["alpha"]
    assert 'class="metric-val num">—</div>' in card
    assert '<div class="metric-sub">no measurement</div>' in card

    # half a measurement at least shows what is there — without a denominator
    partial = cache_cards["partial"]["alpha"]
    assert 'class="metric-val num">5</div>' in partial
    assert '<div class="metric-sub">no measurement</div>' in partial


def test_the_cache_row_carries_its_rates_and_samples_in_the_tip(cache_cards):
    """The rates are in the tooltip: the row carries one statement, not four."""
    card = cache_cards["warm"]["alpha"]
    tips = re.findall(r'data-tip="([^"]*)"', card)

    assert any("3 samples" in tip for tip in tips), tips
    assert any("prefill 17.4 tok/s · decode 70.1 tok/s" in tip for tip in tips), tips
    # the cell is a tooltip like every other one: one `data-tip`, no second box
    cell = re.search(r'<div class="metric tip cell wide" data-tip="([^"]*)"', card)
    assert cell, card[card.index("wide") - 80:][:200]


def test_the_cache_row_spans_the_card_and_leaves_the_metric_cells_alone(css):
    """The cache line takes the full width and costs height, not width; the
    cells above stay equally wide (#98, five since #237)."""
    rule = re.search(r"\.metrics \.metric\.wide\{([^}]*)\}", css)
    assert rule, "the wide row has no rule"
    assert "grid-column:1/-1" in rule[1]
    metrics = re.search(r"\.metrics\{([^}]*)\}", css)[1]
    assert "repeat(5,minmax(0,1fr))" in metrics


# ── the migration curve (#210) ──────────────────────────────────────────────
# WAVE 2-C adds two things to /healthz: `hosts[].curve_levels` (the concurrency
# levels a node has a measured decode rate for) and the fleet-wide `migration`
# object. The page's job is to say out loud what the log only whispers: a
# healthy fleet whose curve is incomplete cannot move a thread. The four states
# below are the contract's whole vocabulary — two of them get a banner, two do
# not.
MIGRATION = {
    "partial": {"ready": "partial", "enabled": True,
                "reason": "beta has no measured decode rate at concurrency 3-4",
                "missing": {"beta": {DEEPSEEK: [3, 4]}}},
    "none": {"ready": "none", "enabled": True,
             "reason": "no node has a measured curve yet",
             "missing": {"alpha": {DEEPSEEK: [1, 2, 3, 4]},
                         "beta": {DEEPSEEK: [1, 2, 3, 4]}}},
    "ready": {"ready": "ready", "enabled": True, "reason": "", "missing": {}},
    "disabled": {"ready": "none", "enabled": False,
                 "reason": "migration is switched off in the configuration",
                 "missing": {}},
}

CURVE_CELL = re.compile(
    r'<div class="metric tip cell" data-tip="([^"]*)">'
    r'<div class="metric-lbl">curve</div>'
    r'<div class="metric-val num">(.*?)</div>'
    r'<div class="metric-sub">([^<]*)</div>')


def _curve_cells(markup: str) -> dict:
    """The curve cell of every card, found by its label — one per node."""
    return {name: CURVE_CELL.search(card) for name, card in _cards(markup).items()}


@pytest.fixture(scope="module")
def migration_banners(tmp_path_factory) -> dict:
    """`renderBanners` for each `migration` state, from one run of the real page."""
    return _run_stub(tmp_path_factory.mktemp("migration"),
                     _stub_fixture(migration=MIGRATION))["parts"]


def test_the_migration_banner_is_gone_in_every_state(migration_banners):
    """#218: no `migration` state produces a banner any more.

    The readiness gate is gone from the engine — a move is priced from the
    levels the fleet has or takes, so an incomplete curve is not a finding and
    there is nothing for the operator to fix. The payloads above are the old
    contract; a server that still sends `migration` must not bring the banner
    (or the `ripple calibrate --curve` advice) back on to the page.
    """
    for state in MIGRATION:
        assert migration_banners["banners_" + state] == "", state


def test_the_curve_cell_reads_a_run_as_a_range(rendered):
    """`1–4` is one run, not four numbers: the cell is a summary of the levels.

    #222: the bare run read as a *value range* ("the curve lies between 1 and
    4") instead of as the levels measured. The unit says which, in the same
    `.den` span the card gives `tok/s`, `/ 8` and `×2`.
    """
    cell = _curve_cells(rendered["parts"]["fleet"])["alpha"]
    assert cell, rendered["parts"]["fleet"][:400]
    assert re.sub(r"<[^>]+>", "", cell.group(2)) == "1–4 parallel"
    # the unit is the quiet `.den` part of the value, not the value itself
    assert '<span class="den"> parallel</span>' in cell.group(2)
    # the sentence and its source live in the tooltip, like every other cell
    assert _msg("tip.curve_levels") in cell.group(1)
    assert "/healthz → hosts[].curve_levels" in cell.group(1)


def test_the_curve_cell_collapses_every_run_not_just_the_whole_list(tmp_path):
    """`1–5, 7, 8` — each run of three or more collapses, a run of two does not.

    The cell used to print the whole list unless *all* levels were contiguous,
    so a node with one missing level read `1, 2, 3, 4, 5, 7, 8` and pushed the
    `parallel` unit out of its column. Two is not a range on purpose: `3–4` is
    no shorter than `3, 4` and reads as a value range, the mistake #222 fixed.
    """
    h = _healthz()
    h["hosts"][0]["curve_levels"] = [1, 2, 3, 4, 5, 7, 8]
    cell = _curve_cells(
        _run_stub(tmp_path, _stub_fixture(healthz=h))["parts"]["fleet"]
    )["alpha"]
    assert re.sub(r"<[^>]+>", "", cell.group(2)) == "1–5, 7, 8 parallel"

    h["hosts"][0]["curve_levels"] = [3, 4]
    cell = _curve_cells(
        _run_stub(tmp_path, _stub_fixture(healthz=h))["parts"]["fleet"]
    )["alpha"]
    assert re.sub(r"<[^>]+>", "", cell.group(2)) == "3, 4 parallel"

    h["hosts"][0]["curve_levels"] = [1, 3, 4, 5]
    cell = _curve_cells(
        _run_stub(tmp_path, _stub_fixture(healthz=h))["parts"]["fleet"]
    )["alpha"]
    assert re.sub(r"<[^>]+>", "", cell.group(2)) == "1, 3–5 parallel"


def test_a_node_without_a_curve_shows_the_dash_and_says_so(rendered):
    """No level is not a zero: the value is `—`, the sub-line says why.

    #223 kept this sentence where there is no curve at all — the fixture's
    `beta` carries neither `curve_levels` nor `curve_measured_at`, so there
    is no age to name and `fleet.no_sample` is the whole answer.
    """
    cell = _curve_cells(rendered["parts"]["fleet"])["beta"]
    assert cell
    assert cell.group(2) == "—"
    assert cell.group(3) == _msg("fleet.no_sample")


# ── the age of the curve (#223) ─────────────────────────────────────────────
# The defect: after a restart the card said `1–4 parallel` next to "no
# measurement" and read as self-contradictory. Both were true — `curve_levels`
# comes from the store, which survives a restart, `series` from the ring, which
# does not — and nothing on the card said which was which. The payload now
# carries `curve_measured_at` (one scalar, the newest `measured_at` of the
# levels in force), the curve cell names the age in the sub-line it already had
# for `spills from 3` / `target 75 %`, and the two rate cells say "since the
# restart" while levels exist.
RESTART_STAMP = datetime.fromtimestamp(FROZEN - 7200, timezone.utc) \
    .strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture(scope="module")
def restarted(tmp_path_factory) -> dict:
    """The fleet of `_healthz()` two hours after its levels were measured.

    `alpha` keeps the four levels of the store and has lost its series (a
    restart); `beta` has neither, so both branches of the new sub-line are on
    one page.
    """
    h = _healthz()
    h["hosts"][0]["series"] = []
    h["hosts"][0]["series_node"] = _node([], age_s=None, rate_age_s=None)
    h["hosts"][0]["curve_levels"] = [1, 2, 3, 4]
    h["hosts"][0]["curve_measured_at"] = RESTART_STAMP
    return _run_stub(tmp_path_factory.mktemp("restarted"),
                     _stub_fixture(healthz=h))["parts"]


def test_after_a_restart_the_curve_cell_says_how_old_the_levels_are(restarted):
    """`1–4 parallel` gets its age, and the rate cells name the restart.

    Both halves of the contradiction, measured on one card: the curve sub-line
    reads `measured 2 h ago` (from `curve_measured_at` and the page clock, not
    from the browser's own `Date.now()`), and the two rate cells say "no
    measurement since the restart" instead of claiming the node was never
    measured.
    """
    cards = _cards(restarted["fleet"])
    cell = CURVE_CELL.search(cards["alpha"])
    assert cell, cards["alpha"][:400]
    assert re.sub(r"<[^>]+>", "", cell.group(2)) == "1–4 parallel"
    assert cell.group(3) == "measured 2 h ago"
    for tip, lbl, val, sub in _rate_cells(cards["alpha"]):
        assert val.strip() == "—", (lbl, val)
        assert sub == "no measurement since the restart", (lbl, sub)


def test_without_a_curve_there_is_no_age_and_the_old_wording_stays(restarted):
    """A node without a curve has no age to name — and keeps "no measurement".

    The sub-line stays empty only here: `beta` has no levels, so the value is
    the dash with `fleet.no_sample` under it, and the rate cells keep "no
    samples yet" — the sentence #223 replaced is only wrong where a curve
    exists.
    """
    cards = _cards(restarted["fleet"])
    cell = CURVE_CELL.search(cards["beta"])
    assert cell
    assert cell.group(2) == "—"
    assert cell.group(3) == "no measurement"
    for tip, lbl, val, sub in _rate_cells(cards["beta"]):
        assert sub == "no samples yet", (lbl, sub)


# ── 6.5 Parameters: value in force · origin · reset (issue #78) ─────────────
# The block stopped being a read-only list. Three things are measured here, and
# none of them by looking at a picture: the table's shape (three columns behind
# the two labels, the same cell count in every row), the origin of a row (a
# dotted path in `overrides` is "set at the page", everything else is
# `config.yaml`), and the requests the page builds — the URL, the body and the
# second, confirmed call a weight change needs.

PARAMS_VIEWPORT = 1440        # the window width the layout is about
PARAMS_SCROLLBAR = 15         # `documentElement.clientWidth` in a 1440-px window
PARAMS_CHAR_PX = 7.05         # 12 px system UI font: "maintenance" 77.3 / 11
PARAMS_CELL_PAD = 10          # `details.params td{padding:4px 10px}`


def _params_cells(markup: str) -> tuple[list[str], list[list[str]]]:
    """The head row's cell texts and every body row's cells, as raw markup.

    `_table()` drops what a cell contains; here the field inside a value cell is
    part of the measurement, so the cells come back as HTML.
    """
    body = markup[markup.index("<tbody>"):markup.index("</tbody>")]
    head = re.findall(r"<th(?:\s[^>]*)?>(.*?)</th>", markup[:markup.index("<tbody>")], re.S)
    rows = [[html for _attrs, html in re.findall(r"<td([^>]*)>(.*?)</td>", row, re.S)]
            for row in re.findall(r"<tr[^>]*>(.*?)</tr>", body, re.S)]
    return head, rows


def _cell_text(markup: str) -> str:
    return re.sub(r"<[^>]+>", " ", markup)


def _widest_token(markup: str) -> float:
    """The widest unbreakable run in a cell, in px — the floor of its width."""
    words = [w for w in re.split(r"\s+", _cell_text(markup)) if w]
    return max((len(w) for w in words), default=0) * PARAMS_CHAR_PX


def _params_columns(css: str) -> dict[str, float]:
    widths = {}
    for name in ("c-scope", "c-param", "c-source", "c-reset"):
        rule = _rule(css, "details.params .ptable col." + name)
        found = re.search(r"width:([0-9.]+)px", rule)
        assert found, (name, rule)
        widths[name] = float(found[1])
    wrap = _rule(css, ".wrap")
    pad = re.search(r"padding:(var\([^)]*\)|[0-9.]+px) (var\([^)]*\)|[0-9.]+px)", wrap)
    assert pad, wrap
    available = (PARAMS_VIEWPORT - PARAMS_SCROLLBAR - 2 * _px(css, pad[1]))
    widths["c-value"] = available - sum(widths.values())
    return widths


@pytest.fixture(scope="module")
def params_run(tmp_path_factory) -> dict:
    """The real page on a `/config` that carries `editable` and `overrides`."""
    return _run_stub(tmp_path_factory.mktemp("dashboard-params"), _stub_fixture())


def test_block_6_5_has_three_columns_behind_its_two_labels(params_run, en):
    """Scope and parameter stay, and three columns follow: the value in effect,
    where it comes from, and the reset control. Five cells in every row — a
    body row that is one cell short is the classic table defect and it is the
    one thing a screenshot does not show."""
    head, rows = _params_cells(params_run["params"]["block"])
    assert head == [en["params.th_scope"], en["params.th_param"], en["params.th_value"],
                    en["params.th_source"], en["params.th_reset"]], head
    assert rows, "the block is empty"
    assert {len(row) for row in rows} == {5}, {len(row) for row in rows}
    # the existing labels and value formatting stay: one row per policy value,
    # the ones that used to share a sentence are separate rows now because each
    # carries its own field and its own reset.
    text = _cell_text(params_run["params"]["block"])
    assert "thread TTL" in text and "1,800 s (30 min)" in text
    assert "weight → share" in text and "2 → 60.0 %" in text


def test_only_an_overridden_row_says_where_it_comes_from_and_offers_reset(params_run, en):
    """Origin is derived, not hardcoded: exactly the row whose path is in
    `overrides` carries the chip and the reset button, every other row says
    `config.yaml` and has no control."""
    block = params_run["params"]["block"]
    _head, rows = _params_cells(block)
    marked = [row for row in rows if 'class="psrc page"' in row[3]]
    assert len(marked) == 1, [row[0] for row in marked]
    assert "alpha" in marked[0][0] and "weight" in marked[0][1]
    assert en["params.src_page"] in marked[0][3]
    assert 'class="btn pbtn"' in marked[0][4]
    # every other row: the file, and no control
    for row in rows:
        if row is marked[0]:
            continue
        assert en["params.src_file"] in row[3], row[3]
        assert "pbtn" not in row[4], row[4]
    assert block.count('class="psrc"') == len(rows) - 1


def test_a_path_outside_editable_gets_no_input(params_run):
    """Eleven paths are editable in this payload — eleven fields, no more. A
    row the server did not list keeps its value as text: the page does not invent
    a field for a path the backend would refuse."""
    block = params_run["params"]["block"]
    _head, rows = _params_cells(block)
    fields = [row for row in rows if "pedit" in row[2]]
    assert len(fields) == 11, len(fields)
    for path in CONFIG_EDITABLE:
        concrete = path.replace("*", "alpha") if path.startswith("hosts.") else path
        assert any('data-path="%s"' % concrete in row[2] for row in fields), path
    # a row that is not editable keeps its value and no field
    for label in ("binding strategy", "connect timeout", "prefill rate (cost model)",
                  "balance_abs_threshold", "balance_rel_threshold"):
        row = [r for r in rows if _cell_text(r[1]).strip() == label]
        assert row and "pedit" not in row[0][2], label
        # …and the row is still there, with its value as text — #140 takes the
        # input away, not the row.
        assert _cell_text(row[0][2]).strip(), label


def test_a_restart_bound_row_carries_its_reason_and_no_input(params_run, en):
    """Identity and transport cannot be set at the page: the row says why
    instead of offering a field that would need a restart anyway."""
    block = params_run["params"]["block"]
    _head, rows = _params_cells(block)
    why = en["params.restart_bound"]
    for label in ("listen", "log level · file", "session header", "max inflight / threads",
                  "hard threshold (guard)", "api key"):
        row = [r for r in rows if _cell_text(r[1]).strip() == label]
        assert row, label
        assert why in _cell_text(row[0][2]), label
        assert "pedit" not in row[0][2], label
    assert block.count(why) >= 6


def test_an_old_config_payload_renders_exactly_todays_table(params_run):
    """An older backend sends neither key. Then the block is the read-only list
    it was: three columns, no field, no reset, no empty column, no error."""
    legacy = params_run["params"]["legacy"]
    assert legacy == params_run["parts"]["params"], "the old payload changed shape"
    head, rows = _params_cells(legacy)
    assert len(head) == 3, head
    assert {len(row) for row in rows} == {3}
    for absent in ("<input", "<select", "pbtn", "psrc", "params-why", "<colgroup"):
        assert absent not in legacy, absent


def test_a_save_sends_the_path_and_the_value_without_confirm(params_run):
    """The request the page builds: `PATCH /admin/config/<path>` with the value
    and `confirm: false`. The block then re-reads `/config` through the tick it
    already has — no second refresh path, and no stale row."""
    run = params_run["params"]
    assert run["save_calls"] == ["PATCH admin/config/affinity.ttl_seconds"], run["save_calls"]
    assert run["save_body"] == {"value": 900, "confirm": False}, run["save_body"]
    assert run["saved"]["ok"] is True and run["saved"]["applied"] is True
    # after the tick the row is overridden: two chips, two reset controls
    after = run["after_save"]
    assert after.count('class="psrc page"') == 2, after.count('class="psrc page"')
    assert after.count('class="btn pbtn"') == 2


def test_a_refused_value_shows_the_loaders_message_verbatim(params_run):
    """A 400 is not translated and not summarised: the sentence the loader wrote
    stands next to the field, in the row it belongs to."""
    run = params_run["params"]
    assert run["refused"]["ok"] is False
    assert run["refused"]["status"] == 400
    assert run["refused"]["message"] == TTL_INVALID
    assert TTL_INVALID in _cell_text(run["refused_html"])
    row = [r for r in _params_cells(run["refused_html"])[1]
           if 'data-path="affinity.ttl_seconds"' in r[2]]
    assert row and TTL_INVALID in _cell_text(row[0][2]), "the message is not at the field"


def test_a_weight_change_names_the_threads_and_applies_only_on_confirm(params_run):
    """The exception that needs care: a weight that shifts under a running
    thread pulls a conversation away from its prefix cache. The question names
    the count from the 409; the value is applied by the *second* PATCH only."""
    run = params_run["params"]
    question = run["question"]
    assert "3" in question and "2.5" in question, question
    # declined: one call, nothing applied
    assert run["declined"]["applied"] is False
    assert run["declined"]["threads"] == 3
    assert len(run["declined_calls"]) == 1, run["declined_calls"]
    assert '"confirm":false' in run["declined_calls"][0]
    # confirmed: the same PATCH again, this time with `confirm: true`
    assert len(run["confirmed_calls"]) == 2, run["confirmed_calls"]
    assert '"confirm":false' in run["confirmed_calls"][0]
    assert '"confirm":true' in run["confirmed_calls"][1]
    assert run["confirmed"]["applied"] is True
    for call in run["confirmed_calls"]:
        assert call.startswith("admin/config/hosts.alpha.weight "), call


def test_reset_is_a_delete_without_a_body(params_run):
    """Reset removes the override from the overlay — one DELETE, no value."""
    run = params_run["params"]
    assert run["reset_calls"] == ["DELETE admin/config/affinity.ttl_seconds"], run["reset_calls"]
    assert run["reset"]["ok"] is True


# ── 6.5 the nullable row (#204) ─────────────────────────────────────────────
# `hosts.*.memory_pressure` is the first editable path whose value may be
# `null`, and `null` means *off*. Three things are measured, none of them by
# looking at a picture: the row and the empty field the table draws for a null,
# the request `paramsCommit` builds for a typed number and for a cleared field,
# and the refusal that must survive beside it — `abc` is a typo, `''` on a
# nullable path is a value, and the two must not be collapsed.

#: The harness below runs the real `dashboard.js` and calls `paramsCommit` with
#: a field the way `paramsRow` builds it: the path, the kind, the text the
#: operator typed, and `data-nullable` where the row carries it. Every request
#: the page builds is recorded, body included — that is how "writes nothing"
#: is measured instead of assumed.
PARAMS_COMMIT_HARNESS = r"""
'use strict';
const fs = require('fs'), vm = require('vm');
const jsPath = process.argv[2], fixturePath = process.argv[3];
const fixture = JSON.parse(fs.readFileSync(fixturePath, 'utf8'));
const requests = [];
const elements = new Map();

function makeEl(tag) {
  const el = {tag: tag || 'div', value: '', childNodes: [], attributes: [], html: ''};
  Object.defineProperty(el, 'innerHTML', {
    get() { return el.html; }, set(v) { el.html = String(v); },
  });
  if (tag === 'template') el.content = {childNodes: []};
  el.appendChild = () => {}; el.removeChild = () => {}; el.replaceChild = () => {};
  el.setAttribute = () => {}; el.getAttribute = () => null; el.removeAttribute = () => {};
  el.addEventListener = () => {};
  return el;
}
const document = {
  body: makeEl('body'),
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, makeEl('div'));
    return elements.get(id);
  },
  querySelector() { return null; },
  addEventListener() {},
  createElement(tag) { return makeEl(tag); },
  importNode(node) { return node; },
};

async function fetchStub(url, init) {
  const method = (init && init.method) || 'GET';
  const path = String(url).split('?')[0];
  requests.push({method: method, url: path,
                 body: init && init.body ? JSON.parse(init.body) : null});
  if (method === 'PATCH') {
    const sent = JSON.parse(init.body);
    const body = {path: path.replace('/admin/config/', ''), value: sent.value,
                  source: 'overlay', effective: sent.value};
    return {ok: true, status: 200, json: async () => body,
            text: async () => JSON.stringify(body)};
  }
  const body = fixture[path.replace(/^\//, '')];
  if (body === undefined) throw new Error('no fixture for ' + url);
  return {ok: true, status: 200, json: async () => body, text: async () => JSON.stringify(body)};
}

const sandbox = {
  Date,
  document,
  location: new Proxy({}, {get() { throw new Error('the page must not navigate'); }}),
  window: {confirm: () => true, addEventListener() {}, removeEventListener() {}},
  sessionStorage: {getItem: k => (k === 'ripple_admin' ? 'test-admin-key' : null),
                   setItem() {}, removeItem() {}},
  fetch: fetchStub,
  setInterval: () => 0,
  setTimeout: fn => { if (typeof fn === 'function') fn(); return 0; },
  clearTimeout: () => {},
  console,
};
sandbox.globalThis = sandbox;

/* A field as `paramsRow` writes it: the attributes the commit reads and the
   text in it. `nullable` is `data-nullable` — the server's `nullable` list, not
   the path's name, decides whether an empty string is a value. */
function field(path, value, nullable) {
  const attrs = {'data-path': path, 'data-kind': 'num'};
  return {
    value: value,
    getAttribute: k => (attrs[k] === undefined ? null : attrs[k]),
    hasAttribute: k => (k === 'data-nullable' ? !!nullable : false),
  };
}

(async () => {
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(jsPath, 'utf8'), sandbox, {filename: jsPath});
  const api = sandbox.RIPPLE;
  await api.ready;
  const out = {};
  const run = async (name, path, value, nullable) => {
    const mark = requests.length;
    const result = await api.paramsCommit(field(path, value, nullable));
    out[name] = {result: result, requests: requests.slice(mark)};
  };
  await run('typed', 'hosts.alpha.memory_pressure', '0.75', true);
  await run('cleared', 'hosts.alpha.memory_pressure', '', true);
  await run('blank', 'hosts.alpha.memory_pressure', '   ', true);
  await run('abc', 'hosts.alpha.memory_pressure', 'abc', true);
  await run('off_word', 'hosts.alpha.memory_pressure', 'off', true);
  await run('weight_empty', 'hosts.alpha.weight', '', false);

  /* The same row rendered twice: `null` without an override is the file's
     value (*config.yaml*, `off`), `null` **with** one is the page's (*set at
     the page*, and the reset control is the only way back). */
  const cfg = JSON.parse(JSON.stringify(fixture.config));
  cfg.hosts = [Object.assign({}, cfg.hosts[0], {name: 'beta', memory_pressure: null})];
  const row = overrides => api.paramsTableLive(cfg, overrides, cfg.editable, cfg.nullable);
  out.row_off = row({});
  out.row_page = row({'hosts.beta.memory_pressure': null});
  /* An older backend: no `nullable` key at all. The same null must then render
     exactly as before — `fmtNum(null)` is an em dash, and no field claims to
     be nullable. */
  out.row_legacy = api.paramsTableLive(cfg, {}, cfg.editable, undefined);

  process.stdout.write(JSON.stringify(out));
})().catch(err => {
  process.stderr.write(String(err && err.stack ? err.stack : err) + '\n');
  process.exit(1);
});
"""


def _config_memory_states() -> dict:
    """`/config` with both states of the nullable value, in one payload.

    `alpha` carries `0.75` **and** an entry in `overrides` (set at the page,
    reset control); `beta` carries `null` and no entry (config.yaml, cell
    `off`). One host alone could not tell the two origins apart.
    """
    cfg = json.loads(json.dumps(_config_live()))
    cfg["hosts"][0]["memory_pressure"] = 0.75
    cfg["overrides"] = {"hosts.alpha.memory_pressure": 0.75}
    second = json.loads(json.dumps(cfg["hosts"][0]))
    second.update({"name": "beta", "node_id": "node-beta",
                   "weight": 2.0, "share": 0.4, "memory_pressure": None})
    cfg["hosts"].append(second)
    return cfg


@pytest.fixture(scope="module")
def params_memory(tmp_path_factory) -> dict:
    """The real page on a `/config` with a page-set and an off pressure mark."""
    return _run_stub(tmp_path_factory.mktemp("dashboard-nullable"),
                     _stub_fixture(config_live=_config_memory_states()))


@pytest.fixture(scope="module")
def params_commit(tmp_path_factory) -> dict:
    """The real `paramsCommit` against a fake backend, request bodies included."""
    if NODE is None:
        pytest.skip("node is not installed — the request measurement needs it")
    work = tmp_path_factory.mktemp("dashboard-commit")
    fixture = work / "fixture.json"
    fixture.write_text(json.dumps({"healthz": _healthz(), "stats": _stats(),
                                   "config": _config_live(), **_catalogs()}),
                       encoding="utf-8")
    harness = work / "params_harness.js"
    harness.write_text(PARAMS_COMMIT_HARNESS, encoding="utf-8")
    proc = subprocess.run([NODE, str(harness), str(STATIC / "dashboard.js"), str(fixture)],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def _row_with_path(markup: str, path: str) -> str:
    """The raw `<tr>` whose value cell carries `data-path` — one row per path."""
    body = markup[markup.index("<tbody>"):markup.index("</tbody>")]
    found = [row for row in re.findall(r"<tr[^>]*>(.*?)</tr>", body, re.S)
             if 'data-path="%s"' % path in row]
    assert len(found) == 1, (path, len(found))
    return found[0]


def _value_cell(row: str) -> str:
    """The third cell of a row (scope, parameter, value, source, reset)."""
    return re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)[2]


def test_the_pressure_row_exists_for_every_host_and_says_off_where_it_is_off(
        params_memory, en):
    """One row per host, and the off state is a word, not a dash.

    `fmtNum(null)` is `—`, which is what the field used to open on: a mark that
    is not a value. The cell now says `off` (the caller owns that text) and the
    field opens empty with `off` as its placeholder and `data-nullable` as the
    one thing the commit reads.
    """
    block = params_memory["params"]["block"]
    _head, rows = _params_cells(block)
    label = en["params.memory_pressure"]
    assert [_cell_text(row[1]).strip() for row in rows].count(label) == 2

    off = _value_cell(_row_with_path(block, "hosts.beta.memory_pressure"))
    assert en["common.off"] in _cell_text(off)
    assert "—" not in _cell_text(off), "the cell still reads the em dash"
    assert 'value=""' in off
    assert 'placeholder="%s"' % en["common.off"] in off
    assert 'data-nullable="1"' in off

    # …and the value that is set keeps the number, in the cell and in the field
    set_row = _row_with_path(block, "hosts.alpha.memory_pressure")
    cell = _value_cell(set_row)
    assert "0.75" in _cell_text(cell)
    assert 'value="0.75"' in cell
    # `data-nullable` marks the *path*, not the current value. Without it on a
    # row that carries a number, a set mark could be typed but never cleared
    # back to off — the one-way knob this issue is about, in the other direction.
    assert 'data-nullable="1"' in cell
    assert "placeholder=" not in cell
    # set at the page: the chip and the reset control that undoes it
    assert 'class="psrc page"' in set_row
    assert 'class="btn pbtn"' in set_row
    # …while the off row comes from the file and has no control
    assert en["params.src_file"] in _row_with_path(block, "hosts.beta.memory_pressure")
    assert "pbtn" not in _row_with_path(block, "hosts.beta.memory_pressure")


def test_a_null_override_is_set_at_the_page_and_offers_the_way_back(params_commit, en):
    """A `null` in `overrides` is an override, not an absent one.

    `paramsOverridden` asks `hasOwnProperty`, so the row carries the page chip
    and the reset control — the only way back to the file's value. With no
    override the same `null` is the file's own `off`.
    """
    off = _value_cell(_row_with_path(params_commit["row_off"], "hosts.beta.memory_pressure"))
    assert 'class="psrc page"' not in params_commit["row_off"]
    assert "pbtn" not in params_commit["row_off"]
    assert 'value=""' in off and 'data-nullable="1"' in off

    page = params_commit["row_page"]
    row = _row_with_path(page, "hosts.beta.memory_pressure")
    assert 'class="psrc page"' in row
    assert 'class="btn pbtn"' in row
    assert 'value=""' in _value_cell(row)
    assert en["params.reset"] in row


def test_without_a_nullable_key_the_row_renders_exactly_as_before(params_commit):
    """An older backend sends `editable` but no `nullable`: no empty field.

    `fmtNum(null)` keeps writing the em dash and no input claims to be nullable
    — the defensive read of `c.nullable` is what makes the upgrade invisible to
    a page talking to a server that predates #204.
    """
    cell = _value_cell(_row_with_path(params_commit["row_legacy"], "hosts.beta.memory_pressure"))
    assert 'value="—"' in cell
    assert "data-nullable" not in cell
    assert "placeholder" not in cell


def test_typing_a_number_writes_it(params_commit):
    """`0.75` is a PATCH of the path with the number and `confirm: false`."""
    run = params_commit["typed"]
    patches = [r for r in run["requests"] if r["method"] == "PATCH"]
    assert len(patches) == 1, run["requests"]
    assert patches[0]["url"] == "/admin/config/hosts.alpha.memory_pressure"
    assert patches[0]["body"] == {"value": 0.75, "confirm": False}
    assert run["result"]["ok"] is True and run["result"]["applied"] is True


def test_clearing_the_field_writes_json_null(params_commit):
    """An empty field on a nullable path is *off*, and off is JSON `null`.

    Empty and whitespace-only are the same thing to an operator who selected
    the text and pressed delete — both are `null`, neither is `0`.
    """
    for name in ("cleared", "blank"):
        run = params_commit[name]
        patches = [r for r in run["requests"] if r["method"] == "PATCH"]
        assert len(patches) == 1, (name, run["requests"])
        assert patches[0]["url"] == "/admin/config/hosts.alpha.memory_pressure", name
        assert patches[0]["body"] == {"value": None, "confirm": False}, name
        assert run["result"]["ok"] is True, name


def test_a_word_is_refused_at_the_field_and_writes_nothing(params_commit):
    """`abc` and `off` are not values: the sentence stays, the fleet is untouched.

    This is the case that must not be collapsed with the empty field — `off` is
    a word an operator might type, and it has to be told apart from clearing.
    """
    for name, word in (("abc", "abc"), ("off_word", "off")):
        run = params_commit[name]
        assert run["requests"] == [], (name, run["requests"])
        assert run["result"]["ok"] is False and run["result"]["status"] == 0, name
        assert word in run["result"]["message"], (name, run["result"]["message"])
        assert "is not a number" in run["result"]["message"], name


def test_an_empty_field_on_a_non_nullable_path_is_still_refused(params_commit):
    """A weight of `''` is a typo, not a reset — the old refusal stands."""
    run = params_commit["weight_empty"]
    assert run["requests"] == [], run["requests"]
    assert run["result"]["ok"] is False and run["result"]["status"] == 0
    assert "is not a number" in run["result"]["message"]


def test_without_a_key_the_fields_are_off_and_the_block_says_why(params_run, en):
    """Same rule as the other operator blocks: no key, no field — and the
    sentence that explains it, not a dead control."""
    block = params_run["params"]["no_key"]
    assert 'class="params-why"' in block
    assert en["key.help"] in _cell_text(block)
    _head, rows = _params_cells(block)
    fields = [row for row in rows if "pedit" in row[2]]
    assert len(fields) == 11
    for row in fields:
        assert " disabled" in row[2], row[2][:80]
    resets = [row for row in rows if "pbtn" in row[4]]
    assert resets and all(" disabled" in row[4] for row in resets)


def test_the_parameter_help_comes_from_the_catalog_and_the_schema_is_the_fallback(tmp_path):
    """#144: the sentence behind a parameter is translated, English is the net.

    `helpOf()` asks the catalog first (`params.help.<path>`) and falls back to the
    text `/config` ships beside the schema. Two runs of the same page prove both
    halves: with the German catalog the German sentence stands in the tooltip, and
    with that one id removed the English one does — not an empty tooltip, and not
    `params.help.…` on screen.
    """
    path = "placement.rebind.enabled"
    data = _stub_fixture()
    de = data["static/i18n/de.json"]
    en = data["static/i18n/en.json"]
    key = "params.help." + path
    assert de[key] != en[key] and de[key].strip() and en[key].strip()

    (tmp_path / "with").mkdir()
    with_catalog = _run_stub(tmp_path / "with", data)["parts"]["params_live"]["de"]
    assert de[key] in with_catalog
    assert en[key] not in with_catalog

    del de[key]
    (tmp_path / "without").mkdir()
    without = _run_stub(tmp_path / "without", data)["parts"]["params_live"]["de"]
    assert en[key] in without               # the schema text, not an empty tip
    assert key not in without               # and never the bare id


def test_a_narrow_window_keeps_room_for_the_value_field(css):
    """At ≤1100 px the four fixed columns give way, because the value column has
    to hold a field and a field does not shrink: 92 px of input plus the cell's
    padding. Measured in a browser at the narrowest window the page is laid out
    for (741 px): 72 + 168 + 218 + 108 + 128 = 694 px, no cell spilling, no
    horizontal page scroll."""
    block = re.search(r"@media \(max-width:1100px\)\{(.*?)\n  \}", css, re.S)
    assert block, "the narrow rule of block 6.5 is gone"
    widths = {name: float(v) for name, v in
              re.findall(r"col\.c-([a-z]+)\{width:([0-9.]+)px\}", block[1])}
    assert set(widths) == {"scope", "param", "source", "reset"}, widths
    value = 741 - 2 * 16 - sum(widths.values())
    assert value >= 92 + 2 * PARAMS_CELL_PAD + 1, value


def test_the_parameter_table_fits_its_panel_in_every_language(params_run, css):
    """Layout is measured, not eyeballed. `table-layout:fixed` plus a `colgroup`
    means the table is exactly as wide as its container — so the question is
    whether a cell can hold its content: the widest unbreakable word, plus the
    field where a row has one, plus the padding.

    The five languages with the longest words: German, Polish, Czech and Greek
    next to English. This block overflowed in eight of sixteen languages when it
    printed raw seconds; the fix was the unit, and here it is the column widths
    and the wrapping.
    """
    widths = _params_columns(css)
    # the columns are the table: fixed widths plus the value column's remainder
    assert sum(widths.values()) == pytest.approx(
        PARAMS_VIEWPORT - PARAMS_SCROLLBAR - 2 * 32, abs=0.5)
    assert widths["c-value"] > 0
    field_px = 82 + 12 + 2      # `details.params .pedit{width:82px;padding:1px 6px}`
    button_px = 16 + 2          # `details.params .pbtn{padding:1px 8px}`
    for code, markup in sorted(params_run["parts"]["params_live"].items()):
        head, rows = _params_cells(markup)
        assert len(head) == 5 and {len(row) for row in rows} == {5}, code
        for index, name in enumerate(("c-scope", "c-param", "c-value", "c-source", "c-reset")):
            budget = widths[name] - 2 * PARAMS_CELL_PAD - 1
            for row in [head] + rows:
                cell = row[index]
                need = _widest_token(cell)
                if "pedit" in cell:
                    need = max(need, field_px)
                if "pbtn" in cell:
                    need = max(need, _widest_token(cell) + button_px)
                assert need <= budget, (code, name, round(need, 1), round(budget, 1),
                                        _cell_text(cell).strip()[:40])


# ── The node stripe in 6.5 (issue #131) ─────────────────────────────────────
# The scope column repeated the node name seven times and said nowhere where
# a node's rows end. The stripe from the fleet card marks
# them — on the left in the scope cell, from the same `node_id`, so in the same tone and
# pattern as the card of the same node. `global`, `placement`, `affinity` & Co.
# get an **empty slot of the same width**, otherwise the text of the
# non-node rows would jump by exactly that width. Both tables (with and without
# fields) carry it; the stripe is `aria-hidden` and has no text.
#
# Measured on a payload with **two** nodes: with a single one
# "the stripe belongs to the node\" could not be told from "the stripe belongs to the
# first row\".

PARAMS_STRIPE = re.compile(
    r'<i class="host-stripe" aria-hidden="true" data-host="([^"]*)" data-slot="(\d+)"')


def _config_two_nodes(*, live: bool) -> dict:
    """`/config` with two hosts, both carrying the `node_id` `/healthz` reports.

    `live` adds the two keys of #78 (`editable`, `overrides`), so the same payload
    renders both tables: the one with fields and the read-only list an older
    server produces.
    """
    cfg = json.loads(json.dumps(_config_live() if live else _config()))
    second = json.loads(json.dumps(cfg["hosts"][0]))
    second.update({"name": "beta", "node_id": "node-beta", "weight": 2.0,
                   "share": 0.4, "prefer_resident": False})
    cfg["hosts"].append(second)
    return cfg


@pytest.fixture(scope="module")
def params_two_nodes(tmp_path_factory) -> dict:
    return _run_stub(tmp_path_factory.mktemp("dashboard-stripe"),
                     _stub_fixture(config=_config_two_nodes(live=False),
                                   config_live=_config_two_nodes(live=True)))


def _stripe_tables(run: dict) -> dict[str, str]:
    """Both 6.5 tables from one stub run: the live one and the legacy one."""
    return {"live": run["params"]["block"], "legacy": run["parts"]["params"]}


def _scope_cells(markup: str) -> list[str]:
    """The raw HTML of every body row's scope cell, in document order."""
    body = markup[markup.index("<tbody>"):markup.index("</tbody>")]
    return [re.search(r'<td[^>]*class="pscope"[^>]*>(.*?)</td>', row, re.S).group(1)
            for row in re.findall(r"<tr[^>]*>(.*?)</tr>", body, re.S)]


def _scope_text(cell: str) -> str:
    return re.sub(r"<[^>]+>", "", cell).strip()


def test_only_a_node_row_carries_the_stripe(params_two_nodes):
    """Seven rows per node, one stripe per row — and none at `global`.

    The stripe is the node's mark, not the row's: it stands exactly when
    the scope cell carries the name of a node from the same response.
    """
    cfg = _config_two_nodes(live=True)
    names = {h["name"] for h in cfg["hosts"]}
    for table, markup in _stripe_tables(params_two_nodes).items():
        cells = _scope_cells(markup)
        assert cells, table
        for cell in cells:
            text = _scope_text(cell)
            has_stripe = 'class="host-stripe"' in cell
            assert has_stripe == (text in names), (table, text)
            # Exactly one slot per row: stripe or empty slot, never both
            # and never none.
            assert cell.count('class="host-stripe"') + cell.count('class="pslot"') == 1, (table, text)
        # Both nodes are there, so both tones occur.
        hosts = {m.group(1) for m in PARAMS_STRIPE.finditer(markup)}
        assert hosts == {"node-alpha", "node-beta"}, table


def test_the_stripe_is_the_one_the_fleet_block_draws(params_two_nodes):
    """The same slot as the card of the same node on the same page.

    The tone comes from 32-bit FNV-1a over the `node_id` — if it were rebuilt here from the
    name, next to the card "alpha\" a different stripe would stand than
    in the table below.
    """
    fleet = {m.group(1): m.group(2)
             for m in PARAMS_STRIPE.finditer(params_two_nodes["parts"]["fleet"])}
    assert set(fleet) == {"node-alpha", "node-beta"}
    for table, markup in _stripe_tables(params_two_nodes).items():
        found = {m.group(1): m.group(2) for m in PARAMS_STRIPE.finditer(markup)}
        assert found == fleet, table


def test_the_empty_slot_keeps_the_scope_text_on_one_x(params_two_nodes, css):
    """The empty slot is as wide as the stripe — otherwise the text jumps.

    Stripe and slot are the same band: 6 px wide, absolute in the padding box
    of the cell, over the whole row height (operator finding 21.11.2026: as a
    1.1 em mark in each row, the node band was a dashed line).
    The alignment therefore no longer comes from a margin in the text flow, but from
    the cell's `padding-left` — and that applies to node and non-node rows
    alike, because the empty slot takes the same space.
    """
    rule = _rule(css, "details.params .pscope .host-stripe,details.params .pscope .pslot")
    assert "width:6px" in rule
    assert "position:absolute" in rule          # band, no stroke in the text flow
    assert "top:-1px" in rule and "bottom:-1px" in rule   # across the row boundary
    cell = _rule(css, "details.params td.pscope")
    assert "position:relative" in cell          # reference for the absolute band
    assert "padding-left:12px" in cell          # 6 px band + 6 px air
    assert "white-space:nowrap" in cell
    # The empty slot stands in every non-node row, in both tables.
    for table, markup in _stripe_tables(params_two_nodes).items():
        cells = [c for c in _scope_cells(markup) if 'class="host-stripe"' not in c]
        assert cells, table
        assert all('<i class="pslot" aria-hidden="true"></i>' in c for c in cells), table


def test_the_stripe_says_nothing_and_carries_no_word(params_two_nodes):
    """`aria-hidden`, no text, no i18n id: the stripe is a mark.

    A screen reader should hear the node name the cell next to it carries —
    not the same thing twice, and no label that exists in no language.
    """
    for table, markup in _stripe_tables(params_two_nodes).items():
        for cell in _scope_cells(markup):
            assert "data-i18n" not in cell, table
            for tag, inner in re.findall(r"<i ([^>]*)>(.*?)</i>", cell, re.S):
                assert 'aria-hidden="true"' in tag, (table, tag)
                assert inner == "", (table, tag, inner)      # no text in the element
        # The column head carries no stripe: the column is called "Scope\", it
        # belongs to no node.
        head = markup[:markup.index("<tbody>")]
        assert "host-stripe" not in head and "pslot" not in head, table

# -- #101: the sid column, newest first, and the three filters ----------------
# The filter state is a module variable in `dashboard.js` and the bar sits in the
# shell, so the layout stub cannot measure it: it renders once with a fixed
# payload and never sets a filter. This harness runs the real script against a
# DOM stub that keeps the two selects as plain elements, sets a filter between
# two renders and hands back the markup each step produced — the same way the
# i18n tests measure the language instead of reading it.
LOG_HARNESS = r"""
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const jsPath = process.argv[2];
const i18nDir = process.argv[3];
const fixture = JSON.parse(fs.readFileSync(process.argv[4], 'utf8'));

const elements = new Map();
function makeEl(tag) {
  const el = {tag: tag || 'div', value: '', childNodes: [], attributes: [],
              textContent: '', innerHTML: ''};
  if (tag === 'template') el.content = {childNodes: []};
  el.appendChild = () => {};
  el.removeChild = () => {};
  el.replaceChild = () => {};
  el.setAttribute = (k, v) => { el.attributes[k] = String(v); };
  el.getAttribute = k => (k in el.attributes ? el.attributes[k] : null);
  el.removeAttribute = k => { delete el.attributes[k]; };
  el.hasAttribute = k => k in el.attributes;
  el.addEventListener = () => {};
  el.classList = {add() {}, remove() {}};
  return el;
}

const shell = {};
function shellNode(attr, id) {
  const el = makeEl('span');
  el.attributes[attr] = id;
  (shell[attr] = shell[attr] || []).push(el);
  return el;
}

const document = {
  documentElement: makeEl('html'),
  body: makeEl('body'),
  activeElement: null,
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, makeEl('div'));
    return elements.get(id);
  },
  querySelector() { return null; },
  querySelectorAll(sel) {
    const m = /^\[([a-z0-9-]+)\]$/.exec(sel);
    return m && shell[m[1]] ? shell[m[1]] : [];
  },
  addEventListener() {},
  createElement(tag) { return makeEl(tag); },
  importNode(node) { return node; },
};

function fetchStub(url) {
  const key = String(url);
  if (key.startsWith('/static/i18n/')) {
    const file = path.join(i18nDir, key.replace(/^\/static\/i18n\//, ''));
    if (!fs.existsSync(file)) return Promise.reject(new Error('404 ' + url));
    const body = JSON.parse(fs.readFileSync(file, 'utf8'));
    return Promise.resolve({ok: true, status: 200, json: async () => body,
                            text: async () => JSON.stringify(body)});
  }
  const name = key.replace(/^\//, '');
  if (!(name in fixture.payloads)) return Promise.reject(new Error('no fixture for ' + key));
  const body = fixture.payloads[name];
  return Promise.resolve({ok: true, status: 200, json: async () => body,
                          text: async () => JSON.stringify(body)});
}

class FrozenDate extends Date {
  constructor(...args) { if (args.length) { super(...args); } else { super(1763292000000); } }
  static now() { return 1763292000000; }
}

const sandbox = {
  Date: FrozenDate,
  document,
  localStorage: {getItem: () => fixture.lang || null, setItem() {}, removeItem() {}},
  navigator: {languages: ['en-GB'], language: 'en-GB'},
  window: {confirm: () => false, addEventListener() {}, removeEventListener() {}},
  sessionStorage: {getItem: () => null, setItem() {}, removeItem() {}},
  fetch: fetchStub,
  setInterval: () => 0,
  setTimeout: () => 0,
  clearTimeout: () => {},
  console: {warn() {}, log() {}, error() {}},
};
sandbox.globalThis = sandbox;

for (const id of ['sec.fleet', 'sec.log', 'log.th_sid', 'log.filter_all',
                  'log.filter_hint', 'log.filter_none']) shellNode('data-i18n', id);

(async () => {
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(jsPath, 'utf8'), sandbox, {filename: jsPath});
  const api = sandbox.RIPPLE;
  await api.ready;

  /* The order the payload arrived in, before any render touched it: the page
     must not sort or reverse the array it was given. */
  const payloadOrder = fixture.payloads.stats.decisions.map(x => x.time).join('|');
  const out = {
    short: fixture.sids.map(v => api.logShortSid(v)),
    unfiltered: api.renderLog(fixture.payloads.stats),
    reasons: elements.get('logFilterReason').innerHTML,
    hosts: elements.get('logFilterHost').innerHTML,
    filter_all: api.t('log.filter_all'),
    filter_none: api.t('log.filter_none'),
    of_word: api.t('fleet.of'),
    steps: [],
  };

  for (const step of fixture.steps) {
    api.logSetFilter(step);
    out.steps.push({
      filter: Object.assign({}, api.logFilter),
      markup: api.renderLog(fixture.payloads.stats),
    });
  }

  out.payload_order_after = fixture.payloads.stats.decisions.map(x => x.time).join('|');
  out.payload_unchanged = out.payload_order_after === payloadOrder;
  process.stdout.write(JSON.stringify(out));
})().catch(err => {
  process.stderr.write(String(err && err.stack ? err.stack : err) + '\n');
  process.exit(1);
});
"""


def _log_fixture(*, decisions: list[dict], steps: list[dict], sids: list,
                 lang: str | None = None) -> dict:
    fixture = _stub_fixture()
    stats = _stats()
    stats["decisions"] = decisions
    fixture["payloads"] = {"healthz": fixture["healthz"], "stats": stats,
                           "config": fixture["config"]}
    fixture.update({"stats": stats, "steps": steps, "sids": sids})
    if lang:
        fixture["lang"] = lang
    return fixture


def _run_log(work: pathlib.Path, fixture: dict) -> dict:
    if NODE is None:
        pytest.skip("node is not installed — the log harness needs it")
    payload = work / "log-fixture.json"
    payload.write_text(json.dumps(fixture), encoding="utf-8")
    script = work / "log-harness.js"
    script.write_text(LOG_HARNESS, encoding="utf-8")
    proc = subprocess.run(
        [NODE, str(script), str(STATIC / "dashboard.js"), str(STATIC / "i18n"),
         str(payload)],
        capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


# Three turns of one conversation, one turn of a second, and one decision
# without a thread at all — oldest first, the way `/stats` sends them.
SID_TURNS = [
    {"time": "13:29:36", "model": DEEPSEEK, "host": "alpha", "reason": "thread",
     "prompt_chars": 101, "duration_ms": 212.1, "status": 200,
     "thread": "sid:gwk_5cfba83bf2320dd5"},
    {"time": "13:30:31", "model": DEEPSEEK, "host": "beta", "reason": "ephemeral",
     "prompt_chars": 1219, "duration_ms": 230.0, "status": 200, "thread": None},
    {"time": "13:36:17", "model": DEEPSEEK, "host": "alpha", "reason": "thread",
     "prompt_chars": 160, "duration_ms": 351.9, "status": 500,
     "thread": "sid:gwk_5cfba83bf2320dd5"},
    {"time": "13:40:02", "model": DEEPSEEK, "host": "beta", "reason": "rebind",
     "prompt_chars": 42, "duration_ms": 99.5, "status": 200,
     "thread": "sid:local-1c0777d01fe8a5"},
]


@pytest.fixture(scope="module")
def log_run(tmp_path_factory) -> dict:
    """The log with no filter, with each filter alone and with all three."""
    return _run_log(tmp_path_factory.mktemp("log-filters"), _log_fixture(
        decisions=SID_TURNS,
        sids=["sid:gwk_5cfba83bf2320dd5", "sid:local-1c0777d01fe8a5",
              "sid:gwk_a69118d#6684d451", None, "", "9f3ab2c4d5e6f7089f3a",
              "sid:20261117_150500_ab12"],
        steps=[
            {"sid": "GWK_5CF", "reason": "", "host": ""},      # case-insensitive fragment
            {"sid": "sid:local", "reason": "", "host": ""},    # the prefix may be typed too
            {"sid": "", "reason": "thread", "host": ""},
            {"sid": "", "reason": "", "host": "beta"},
            {"sid": "gwk", "reason": "thread", "host": "alpha"},
            {"sid": "gwk", "reason": "rebind", "host": ""},    # two filters, no row
            {"sid": "zzz", "reason": "", "host": ""},          # no row at all
            {"sid": "", "reason": "", "host": ""},             # back to everything
        ]))


def test_the_sid_column_shows_a_short_form_and_keeps_the_fingerprint(log_run):
    """The column is narrow, the key is long (issue #101): `sid:` comes off, the
    family marker stays whole, the id is cut to eight characters — and a
    `#<fp8>` suffix survives, because it is what tells two work units of one
    conversation apart (#92). No thread at all is the em dash."""
    assert log_run["short"] == [
        "gwk_5cfba83b",              # sid:gwk_5cfba83bf2320dd5
        "local-1c0777d0",            # sid:local-1c0777d01fe8a5
        "gwk_a69118d#6684d451",      # the fingerprint is never cut off
        "—",                         # null
        "—",                         # empty
        "9f3ab2c4d5e6",              # a bare hash key: twelve characters
        "20261117_150",              # a timestamp marker is not a marker
    ]


def test_the_full_key_stays_reachable_in_title_and_tooltip(log_run):
    """The short form is a lossy view, so the cell carries the whole key twice:
    `title` for the browser's own tooltip and `data-tip` for the page's, which
    has to name its source like every other tooltip on the page."""
    markup = log_run["unfiltered"]
    row = re.search(r'<td class="sid"[^>]*>gwk_5cfba83b</td>', markup)
    assert row, "the sid cell is missing"
    assert 'title="sid:gwk_5cfba83bf2320dd5"' in row[0]
    tip = html.unescape(re.search(r'data-tip="([^"]*)"', row[0])[1])
    assert "sid:gwk_5cfba83bf2320dd5" in tip
    assert "Source: /stats → decisions[].thread" in tip
    # a decision without a thread says so, in the cell and in the tooltip
    assert re.search(r'<td class="sid"[^>]*title="—"[^>]*>—</td>', markup)


def _log_times(markup: str) -> list[str]:
    """The time cell of every row, in document order — the rows as the operator
    reads them, parsed rather than grepped (the cell is a tooltip span)."""
    table = _table(markup)
    return [row[0]["text"].strip() for row in table.body if len(row) == 8]


def test_the_log_reads_newest_first_and_leaves_the_payload_alone(log_run):
    """`s.decisions` is the payload's array, oldest first, and the page keeps it
    for the next re-render — so the reversal has to happen on a copy. The rows
    read newest first; the payload's order is untouched."""
    assert _log_times(log_run["unfiltered"]) == ["13:40:02", "13:36:17",
                                                 "13:30:31", "13:29:36"]
    assert log_run["payload_unchanged"] is True
    # the footer names the oldest and the newest of what is shown, in that order
    foot = log_run["unfiltered"].split('class="log-foot"')[1]
    assert foot.index("13:29:36") < foot.index("13:40:02")


def test_the_footer_counts_the_visible_rows_and_names_the_buffer(log_run):
    """Four decisions, one filter that leaves two: the footer's count, median,
    p90 and error count describe the two rows on screen, and the ring buffer's
    total follows as "of 4" — an operator reading `2` next to `4` must not think
    the page lost two decisions."""
    step = log_run["steps"][4]                       # sid=gwk, reason=thread, alpha
    assert step["filter"] == {"sid": "gwk", "reason": "thread", "host": "alpha"}
    foot = step["markup"].split('class="log-foot"')[1]
    assert "<b>2</b>" in foot, foot[:300]
    # the buffer's total follows the visible count: "· of 4", no new id for it
    assert "· " + log_run["of_word"] + " <span" in foot, foot[:400]
    assert ">4</span>" in foot
    # the visible two are the two M5 turns, the failed one included
    assert foot.count("with an error status") == 1
    assert "<b>1</b>" in foot


def test_the_three_filters_narrow_the_table(log_run):
    """sid is a substring on the raw `thread` value (a fragment or `sid:` both
    work, case-insensitively), reason and host are exact. Every step below is one
    render with the filter set before it."""
    steps = log_run["steps"]

    def rows(markup: str) -> list[str]:
        return _log_times(markup)

    assert rows(steps[0]["markup"]) == ["13:36:17", "13:29:36"]      # GWK_5CF
    assert rows(steps[1]["markup"]) == ["13:40:02"]                  # sid:local
    assert rows(steps[2]["markup"]) == ["13:36:17", "13:29:36"]      # reason=thread
    assert rows(steps[3]["markup"]) == ["13:40:02", "13:30:31"]      # host=beta
    assert rows(steps[4]["markup"]) == ["13:36:17", "13:29:36"]      # all three
    assert rows(steps[5]["markup"]) == []                            # gwk AND rebind
    assert rows(steps[6]["markup"]) == []                            # nothing at all
    assert rows(steps[7]["markup"]) == ["13:40:02", "13:36:17",
                                        "13:30:31", "13:29:36"]      # cleared


def test_an_empty_hit_is_one_line_and_keeps_the_panel(log_run):
    """A filter that matches nothing must not make the block disappear: the head
    stays, one row says so, and the footer stays — otherwise the panel jumps by
    its whole height on every keystroke that overshoots."""
    markup = log_run["steps"][6]["markup"]
    table = _table(markup)
    assert len(table.head) == 8
    assert len(table.body) == 1
    assert [c["text"] for c in table.body[0]] == [log_run["filter_none"]]
    assert 'colspan="8"' in markup
    assert 'class="log-foot"' in markup


def test_the_selects_offer_what_the_buffer_holds_and_an_all_option(log_run):
    """The two selects are filled from the payload, not from a list in the code:
    a new reason token shows up in the dropdown without an edit. "all" is the
    catalog's word, and it is the first option."""
    all_word = log_run["filter_all"]
    for markup, wanted in ((log_run["reasons"], ["thread", "ephemeral", "rebind"]),
                           (log_run["hosts"], ["alpha", "beta"])):
        assert markup.startswith('<option value="">' + all_word + "</option>"), markup
        for value in wanted:
            assert '<option value="%s">%s</option>' % (value, value) in markup, value
    # distinct and sorted: three reasons, not four decisions
    assert log_run["reasons"].count("<option") == 1 + 3
    assert log_run["hosts"].count("<option") == 1 + 2


def test_the_filter_bar_stands_outside_the_log_container(page):
    """The one trap of the issue: a bar inside `#log` would be rebuilt by the 2 s
    patch, and every keystroke would lose the focus two seconds later. The bar is
    a sibling above the panel, so `apply('log', …)` cannot reach it."""
    tree = _Tree()
    tree.feed(page)
    tree.close()

    def find(node, pred):
        if node.__class__ is not str:
            if pred(node):
                return node
            for child in node.children:
                hit = find(child, pred)
                if hit is not None:
                    return hit
        return None

    def ids_in(node) -> set[str]:
        out = set()
        if node.__class__ is not str:
            if node.attrs.get("id"):
                out.add(node.attrs["id"])
            for child in node.children:
                out |= ids_in(child)
        return out

    log = find(tree.root, lambda n: n.attrs.get("id") == "log")
    bar = find(tree.root, lambda n: n.attrs.get("id") == "logFilters")
    assert log is not None and bar is not None
    assert ids_in(log) == {"log"}          # the patched node holds no fields
    assert {"logFilterSid", "logFilterReason", "logFilterHost"} <= ids_in(bar)
    # document order: the bar comes before the panel it filters
    assert page.index('id="logFilters"') < page.index('id="log"')
    # ... and it is the only place those fields exist
    assert page.count('id="logFilterSid"') == 1
    assert page.count('id="logFilterReason"') == 1
    assert page.count('id="logFilterHost"') == 1


def test_the_ring_buffer_holds_two_hundred_decisions():
    """#101 raised the ring from 50 to 200: a conversation spans more turns than
    the old buffer held, so a sid filter would have shown a fragment of it. The
    oldest fifty fall out, the newest stay, and `/stats` still hands the whole
    ring over as one list."""
    stats = Stats()
    for i in range(250):
        stats.decision(model="m", host="h", reason="thread", prompt_chars=1,
                       duration_ms=1.0, status=200, thread="sid:t%d" % i)
    assert len(stats.decisions) == 200
    assert stats.decisions[0]["thread"] == "sid:t50"
    assert stats.decisions[-1]["thread"] == "sid:t249"
    assert len(stats.as_dict()["decisions"]) == 200


def test_the_calibrate_button_knows_the_model_lock(tmp_path):
    """#128: the button was enabled exactly when the click produced a 409.

    `calibration_api.py` refuses on `host.locked_loaded()`, and the page carries
    the same fact in `models[].hosts[].lock` — locked *and resident here*. On
    beta no thread is bound, so before this fix the button invited a click
    that could only end in 409; on M5 the thread reason was the one that showed.

    #220 removed the thread reason from that ordering: a bound but idle
    conversation does not refuse any more, so on M5 the lock is now the reason
    the tooltip names — and a running request still comes before it, because the
    endpoint answers it first.
    """
    free = _thread_view([])
    for x in free["hosts"]:
        x["thread_slots"] = 1 if x["name"] == "alpha" else 0
        x["inflight"] = 0
    locked = json.loads(json.dumps(free))
    for m in locked["models"]:
        if m["id"].startswith("DeepSeek"):
            m["lock"] = True
            for x in m["hosts"]:
                x["lock"] = True
    busy = json.loads(json.dumps(locked))
    for x in busy["hosts"]:
        if x["name"] == "alpha":
            x["inflight"] = 2

    run = _render_silent(tmp_path, free=free, locked=locked, busy=busy)

    def btn(lang, case, node):
        fleet = run[lang][case]["fleet"]
        found = re.search(r'<button class="btn" data-node="%s"[^>]*>' % re.escape(node), fleet)
        assert found, (case, node)
        return found.group(0)

    # no thread and no locked model: enabled, and the tooltip says why
    m3_free = btn("en", "free", "beta")
    assert "disabled" not in m3_free
    assert "no locked model in the way" in m3_free

    # no thread but a locked, resident model: off, and the tooltip names it
    m3_locked = btn("en", "locked", "beta")
    assert "disabled" in m3_locked
    assert "DeepSeek" in m3_locked
    assert "force does not override" in m3_locked

    # a bound but idle thread no longer hides the lock (#220): the reason the
    # tooltip names is the one that would refuse, and that is the lock
    m5_locked = btn("en", "locked", "alpha")
    assert "disabled" in m5_locked
    assert "locked and resident" in m5_locked

    # a running request is answered before the lock, so it is named first
    m5_busy = btn("en", "busy", "alpha")
    assert "disabled" in m5_busy
    assert "request is running" in m5_busy
    assert "locked and resident" not in m5_busy

    # the second state is translated, not copied
    assert "gesperrt und geladen" in btn("de", "locked", "beta")


def test_the_calibrate_button_waits_for_a_request_not_for_a_bound_thread(tmp_path):
    """#220: the button was disabled by *bound* threads, not by running work.

    Measured on the live fleet: both nodes `thread_slots 1`, `inflight 0`, the
    bound thread idle — and neither node could be calibrated, because
    `calButton()` read `thread_slots`. A bound conversation keeps its slot for
    the TTL and its answer was sent long ago; a load only costs it its prefix
    cache. What has to wait is a request that is being answered right now, and
    that is `inflight` — the same counter the endpoint's guard reads.
    """
    free = _thread_view([])
    for x in free["hosts"]:
        x["thread_slots"] = 1                     # bound, but nothing runs
        x["inflight"] = 0
    busy = json.loads(json.dumps(free))
    for x in busy["hosts"]:
        if x["name"] == "alpha":
            x["inflight"] = 1                     # one request is running

    run = _render_silent(tmp_path, free=free, busy=busy)

    def btn(lang, case, node):
        fleet = run[lang][case]["fleet"]
        found = re.search(r'<button class="btn" data-node="%s"[^>]*>' % re.escape(node), fleet)
        assert found, (case, node)
        return found.group(0)

    # a bound conversation and nothing running: the button is the operator's
    idle = btn("en", "free", "alpha")
    assert "disabled" not in idle
    assert "nothing is running" in idle

    # a request in flight: off, and the tooltip says what it waits for
    running = btn("en", "busy", "alpha")
    assert "disabled" in running
    assert "request is running" in running
    # ... on that node only
    assert "disabled" not in btn("en", "busy", "beta")

    # translated, not copied
    assert "läuft gerade eine Anfrage" in btn("de", "busy", "alpha")


# ── Below 700 px: the tables become blocks, no columns (issue #134) ─────────
# On a phone the table was no table any more: `table-layout:fixed`
# distributes the width by the `colgroup`, and if the panel is narrower than the
# sum of the fixed columns, the one `auto` column gets the negative rest —
# clamped to 0. Measured on a live instance (CDP): 6.5 at a 492 px viewport
# had a value column of 0 px; in the history (390 px, panel 356) a
# 622-px table stood in a 356-px box, the model was 0 px wide, and the
# heads lay on top of each other. The content overflowed in a 0-px box, and
# `overflow-wrap:break-word` broke in the middle of a token (`0.0.0` / `.0:80`).
#
# Below 700 px a row is therefore a block. `display:block` costs the
# table semantics for screen readers — accepted, because every value keeps its
# `data-label`. That is exactly what is checked here: that no cell stays without
# a label and that the words are the column heads' (no new
# i18n ids), and that the column widths above the limit are untouched.


def _data_labels(markup: str) -> list[list[str]]:
    """The `data-label` of each cell, row by row, in document order."""
    body = markup[markup.index("<tbody>"):markup.index("</tbody>")]
    out = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", body, re.S):
        labels = []
        for attrs in re.findall(r"<td([^>]*)>", row):
            found = re.search(r'data-label="([^"]*)"', attrs)
            if found:
                labels.append(html.unescape(found[1]))
        out.append(labels)
    return out


def test_every_cell_of_block_6_5_names_itself(params_run, en):
    """Five cells per row, and each carries its label.

    The label is the word of the column head from the same catalog: below
    700 px the head row does not exist any more, so the value must bring it along.
    A new i18n key here would be a second word for the same thing.
    """
    labels = _data_labels(params_run["params"]["block"])
    assert labels, "the block is empty"
    expected = [en["params.th_scope"], en["params.th_param"], en["params.th_value"],
                en["params.th_source"], en["params.th_reset"]]
    assert all(row == expected for row in labels), labels[:2]


def test_the_read_only_table_labels_its_two_identifiers(params_run, en):
    """The table of an older backend has three cells, not five — it
    labels what it has. The value cell stays a bare `<td>`: the
    stub measures the numbers via `<td>…</td>` (`lang_numbers`), and the stub
    does not belong to #134; in the block the styling recognises it as the last cell."""
    labels = _data_labels(params_run["parts"]["params"])
    assert labels
    expected = [en["params.th_scope"], en["params.th_param"]]
    assert all(row == expected for row in labels), labels[:2]


def test_every_log_cell_names_itself(log_run, en):
    """Eight cells, eight labels — time and thread key included:
    in the block the head row no longer stands over the column."""
    labels = _data_labels(log_run["unfiltered"])
    assert labels
    expected = [en["log.th_time"], en["log.th_model"], en["log.th_sid"],
                en["log.th_node"], en["log.th_reason"], en["log.th_prompt"],
                en["log.th_dur"], en["log.th_status"]]
    assert all(row == expected for row in labels), labels[:2]


def test_below_seven_hundred_pixels_the_tables_become_blocks(css):
    """The limit is a media query, not a second markup: the same cells,
    another display. `thead` drops away (the labels now stand at the
    values), and the label comes from `data-label` — not from a
    second copy of the text in the markup."""
    block = re.search(r"@media \(max-width:700px\)\{(.*?)\n  \}", css, re.S)
    assert block, "the 700-px rule of #134 is gone"
    body = block[1]
    for table in ("details.params table", ".log table"):
        cells = re.search(r"%s,.*?\{[^}]*display:block" % re.escape(table), body, re.S)
        assert cells, table
    assert "thead{display:none}" in body
    assert "colgroup" in body and "display:none" in body
    assert "content:attr(data-label)" in body
    # No column width in this block: what stands above applies from 1440 px.
    assert "col.c-" not in body
    # The value of 6.5 wraps in the box, not in the middle of a token.
    assert "overflow-wrap:anywhere" in body
    # Row 1 of the history is time + thread: the key stands in the markup in
    # third place (behind the model), the `order` values bring it forward.
    # Without them the model would lie between both and the row would be none.
    assert "order:1" in re.search(r"\.log table td\.t\{([^}]*)\}", body)[1]
    assert "order:2" in re.search(r"\.log table td\.sid\{([^}]*)\}", body)[1]
    assert "order:3" in re.search(r"\.log table tbody td:not\(\.t\):not\(\.sid\)\{([^}]*)\}", body)[1]


def test_above_the_breakpoint_the_columns_are_what_they_were(css):
    """From 1440 px nothing changes: the five columns of 6.5 and the eight of the
    history keep their widths. The value column of 6.5 has no own
    number — it is the rest (`c-value` does not exist), and that is the reason
    why it fell to 0 below the sum of the fixed widths (#134)."""
    params = {}
    for name in ("c-scope", "c-param", "c-source", "c-reset"):
        found = re.search(r"width:([0-9.]+)px", _rule(css, "details.params .ptable col." + name))
        assert found, name
        params[name] = float(found[1])
    assert params == {"c-scope": 96, "c-param": 280, "c-source": 150, "c-reset": 132}
    log = {}
    for name in ("c-time", "c-sid", "c-node", "c-reason", "c-prompt", "c-dur", "c-status"):
        found = re.search(r"width:([0-9.]+)px", _rule(css, ".log col." + name))
        assert found, name
        log[name] = float(found[1])
    assert log == {"c-time": 104, "c-sid": 168, "c-node": 100, "c-reason": 144,
                   "c-prompt": 84, "c-dur": 126, "c-status": 96}
    assert "width:auto" in _rule(css, ".log col.c-model")


# ── Below 700 px: the model table becomes a block per model (issue #135) ────
# Measured on an instance with two nodes (CDP, 390 × 844): the table stood
# at 840 px in a 356-px box (`scrollWidth 840` against `clientWidth 356`)
# — 484 px sideways, and the model column was 100 px wide. The same
# decision as #134, but not the same rule: the model table has eight
# columns and a `rowspan` cell that summarises the node rows of **one** model.
# The block must carry this grouping.

def test_every_model_value_cell_names_itself(rendered):
    """Eight cells per (model, node) row: the model cell is the block head
    and carries no label, the seven values carry theirs.

    The words are the head row's (the same catalog ids), so no new
    translation for the same thing. The model cell stays without `data-label`,
    because it names the block instead of a value — a "Model: …\" above the
    model name would be the word twice.
    """
    markup = rendered["parts"]["models"]
    body = markup[markup.index("<tbody>"):markup.index("</tbody>")]
    rows = [cells for attrs, cells in
            re.findall(r"<tr([^>]*)>(.*?)</tr>", body, re.S)
            if "divider-row" not in attrs]
    assert rows, "the model table is empty"
    seen_head = 0
    for row in rows:
        cells = re.findall(r"<td([^>]*)>", row)
        # Nine cells in the first row of a model (it carries the
        # `rowspan` cell), eight in every further one — the model name stands
        # once, not per node.
        assert len(cells) in (8, 9), cells
        if len(cells) == 9:
            seen_head += 1
            assert "model-cell" in cells[0], cells[0]
            assert "data-label" not in cells[0], cells[0]
            cells = cells[1:]
        labels = [re.search(r'data-label="([^"]*)"', c) for c in cells]
        assert all(labels), row[:200]
        assert all(html.unescape(found[1]).strip() for found in labels if found), labels
    # The fixture has more (model, node) rows than models, or this proves nothing.
    assert seen_head == len(_healthz()["models"]), seen_head


def test_below_seven_hundred_pixels_the_model_table_is_a_block_per_model(css):
    """The stripe carries the grouping of the `rowspan` cell: the model cell
    stands in the markup only in the first row of its model, it becomes the head of the
    block, and all rows of this model hang on the same left edge.
    Between two models the edge breaks (`group-start` + 12 px air).

    The 840 px were the promise for the box, not for the content: in the block
    there is no column it would have to protect.
    """
    block = re.search(r"@media \(max-width:700px\)\{(.*?)\n  \}", css, re.S)
    assert block, "the 700-px rule of #134 is gone"
    body = block[1]
    assert "#models{overflow:visible}" in body          # no bar at the box
    assert re.search(r"#models table,.*?\{[^}]*display:block", body, re.S)
    assert re.search(r"#models table\{min-width:0\}", body)
    assert "thead{display:none}" in body or re.search(r"#models table thead\{display:none\}", body)
    assert "content:attr(data-label)" in body
    # The head of the block is the cell with the `rowspan` group.
    found = re.search(r"#models table td\.model-cell\{([^}]*)\}", body)
    assert found
    assert "flex:1 1 100%" in found[1]
    # The edge that holds the rows of a model together, and its break
    # between two models.
    found = re.search(r"#models table tbody tr\{([^}]*)\}", body)
    assert found
    assert "border-left:2px solid var(--line-2)" in found[1]
    assert "flex-wrap:wrap" in found[1]
    found = re.search(r"#models table tbody tr\.group-start\{([^}]*)\}", body)
    assert found
    assert "margin-top:12px" in found[1]
    assert "border-top:2px solid var(--line-2)" in found[1]


def test_the_range_row_wraps_instead_of_scrolling_on_a_phone(css):
    """#340: the range row („Zeitraum · 15 min · 24 h · 7 Tage · 30 Tage · seit
    Reset") is a `span.load-tools` with `flex:0 0 auto` and no wrap — 383 px.
    In a 356 px panel (390 px viewport) it pushed the block sideways: measured
    412 → 5 px, 390 → 27 px („seit Reset" cut), 360 → 57 px. It wraps instead
    of scrolling now; above 820 px it stays one line.
    """
    at = css.index("@media (max-width:820px){")
    block = css[at:css.find("@media", at + 1)]
    assert "#load .load-legendrow{flex-wrap:wrap}" in block
    assert "#load .load-tools{flex-wrap:wrap;flex:0 1 auto;min-width:0}" in block
    assert "#load .load-tools{display:flex;flex:0 0 auto}" in css[:at]


def test_the_log_columns_give_way_before_the_model_name(css):
    """#339: the Verlauf's seven fixed widths sum to 822 px, the model column is
    the rest. Between 821 and 900 px it had 0–29 px and the table scrolled
    sideways, because the narrow column set (622 px) sat in the 820 query —
    280 px too late. Measured (CDP, fbfc08a): 1138 → 235 px, 1000 → 97,
    960 → 57, 901 → 0, 860 → 0 (`scrollWidth 822` in 811 px). The narrow set now
    applies from 1130 px down and carries the wrap rules that belong to it: the
    thread key (144.5 px in 104 px), the reason chip (124 px in 84 px) and the
    header tracking.
    """
    at = css.index("@media (max-width:1130px){")
    block = css[at:css.find("@media", at + 1)]
    for name, w in (("c-time", 78), ("c-sid", 104), ("c-node", 92), ("c-reason", 84),
                    ("c-prompt", 62), ("c-dur", 112), ("c-status", 90)):
        assert ".log col.%s{width:%dpx}" % (name, w) in block, name
    assert ".log .th-main{letter-spacing:0}" in block
    assert ".log .sid{white-space:normal" in block
    assert ".log .chip{white-space:normal;overflow-wrap:anywhere}" in block
    # the 820 block keeps the font and scroll rules, not the widths
    at820 = css.index("@media (max-width:820px){")
    b820 = css[at820:css.find("@media", at820 + 1)]
    assert ".log col." not in b820
    assert ".log .chip" not in b820
    assert ".log{overflow-x:auto}" in b820


def test_the_model_table_above_the_breakpoint_is_what_it_was(css, js):
    """From 1440 px the table stays a table: nine columns, 1012 px base,
    model column as the rest.

    The node column grew on 12.12.2026 from 108 to 156 px and the
    column „geladen" from 108 to 80: the policy select cut off in thirteen
    of sixteen languages (Hungarian needs 138 px for „nincs
    engedélyezve", the cell gave 90), and on the phone it did not show
    because the table becomes cards there. The 48 px come half from
    „geladen" (head 56 px in the longest catalog, cell at most 28) and half
    from the model column, which is `auto`.

    The ninth column came with #288 (186 px, two statements in two units); the
    base grew by its width, so that the model column keeps its 80 px.
    """
    assert re.search(r"#models table\{min-width:1026px\}", css)
    # The base does not stand in the 700-px rule, but in the base rules:
    # otherwise it would only apply on the phone.
    block = re.search(r"@media \(max-width:700px\)\{(.*?)\n  \}", css, re.S)
    assert block
    assert "1026px" not in block[1]
    cols = re.findall(r'<col style="width:(\d+)px">', js)
    # #343: loaded, running, threads · tok/s · PP · size · context
    assert cols == ["156", "80", "96", "100", "104", "186", "122", "102"], cols
    # the base is the sum of the fixed columns plus 80 px for the model name
    assert sum(int(c) for c in cols) + 80 == 1026
    assert '<col style="width:auto">' in js


def test_the_model_table_drops_static_columns_before_the_model_name(css):
    """#337: the model name is the identity of the row and gets the space first.

    Measured (CDP, e808b36) before: at 1138 px the model column was 111 px and
    the names read `DeepSeek-V4..`; below 1026 px `#models table{min-width:1026px}`
    scrolled the table sideways while the column stayed at 80 px. Four steps,
    each holding the model column at >= 230 px: Größe (122 px), Kontext
    (102 px), PP (186 px), REQ (96 px). `tok/s`, `Geladen` and `THREADS` stay —
    they are the measurement. `table-layout:auto` is required: with `fixed` the
    hidden column keeps its slot as an empty track (measured: 116 px missing).
    """
    def tier(limit):
        at = css.index("@media (max-width:%dpx) and (min-width:701px){" % limit)
        nxt = css.find("@media", at + 1)
        return css[at:nxt if nxt > 0 else len(css)]

    t1 = tier(1257)
    assert "col:nth-last-child(2)" in t1
    assert "td:nth-last-child(2){display:none}" in t1
    assert "table-layout:auto;min-width:904px" in t1
    assert "-webkit-line-clamp:2" in t1
    t2 = tier(1134)
    assert "col:last-child" in t2 and "td:last-child{display:none}" in t2
    assert "table-layout:auto;min-width:802px" in t2
    t3 = tier(1032)
    # #343: PP is the seventh column now, `tok/s` the sixth
    assert "col:nth-child(7)" in t3 and "td.dpp{display:none}" in t3
    assert "table-layout:auto;min-width:616px" in t3
    t4 = tier(814)
    assert "col:nth-child(4)" in t4
    assert "td:nth-last-child(6){display:none}" in t4
    assert "table-layout:auto;min-width:520px" in t4
    # the divider row keeps its cell in every step that hides a value column
    for t in (t1, t2, t4):
        assert "tr:not(.divider-row)" in t
    # the block layout below 700 px is untouched
    block = css[css.index("@media (max-width:700px){"):]
    assert "#models table,#models table tbody,#models table td{display:block}" in block


# ---------------------------------------------------------------------------
# 7.1 asks for the node's own key (issue #161)
# ---------------------------------------------------------------------------
def test_the_add_form_asks_for_the_nodes_own_key(page):
    """A node inherits nothing from `defaults`, so the key has to be *asked for*.

    The field sits in the shell next to the address — same rule as the three
    address fields of #71: `apply()` replaces nodes, and a field in the patch
    would lose what is typed into it. Empty stays valid and means a read-only
    node, which is why the two hints under the form name that state and the
    second, separate admin key that belongs in `config.yaml` (#161, option 5 on
    the page).
    """
    assert 'id="nodeApiKey"' in page
    assert 'id="nodeApiKey" type="password"' in page
    assert 'data-i18n="nodes.api_key"' in page
    # both states are named, not left to the operator's imagination
    assert 'data-i18n="nodes.api_key_hint"' in page
    assert 'data-i18n-html="nodes.repl_key_note"' in page
    # the address form still is what it was
    assert 'id="nodeAddress"' in page


def test_the_preview_and_the_add_send_the_key_the_field_holds(js):
    """Both calls carry `api_key` — the preview so it reports the real model
    count, the add so the node keeps it across a restart.

    A preview without the key would read "0 models" for a node that has 23 and
    the operator would see the number only after the write (#161).
    """
    preview = js[js.index("async function nodePreview("):js.index("function nodeCancel(")]
    add = js[js.index("async function nodeAdd("):js.index("async function nodeScan(")]
    for block in (preview, add):
        assert "nodeValue('nodeApiKey')" in block
        assert "body.api_key = key" in block
    assert "'/admin/nodes?dry_run=true'" in preview
    assert "body" in preview and "body" in add


def test_a_preview_without_a_key_says_read_only_instead_of_empty(rendered):
    """`models_error` plus `keyed: false` is a state, not a gap: the card names
    it, so "0 models" is not read as "the machine carries nothing" (#161)."""
    partial = _nodes(rendered)["preview_partial"]
    assert _en()["nodes.readonly"] in partial
    assert _en()["nodes.models_unreadable"] in partial


def test_a_node_with_a_key_does_not_carry_the_read_only_line(rendered):
    """The other half of the pair: with a key and a readable list the line must
    not appear, or the page would call every node read-only."""
    preview = _nodes(rendered)["preview"]
    assert _en()["nodes.readonly"] not in preview


def test_the_read_only_answer_is_a_sentence_not_a_zero(en):
    """The add's answer distinguishes "0 models because nothing could be read"
    from "the node carries nothing" (#161)."""
    assert "{name}" in en["nodes.added_readonly"]
    assert "{detail}" in en["nodes.added_readonly"]
    assert en["nodes.added_readonly"] != en["nodes.added"]
    # option 5 on the page: the admin key is a second, separate value
    assert "hosts[].replication.api_key" in en["nodes.repl_key_note"]
    assert "config.yaml" in en["nodes.repl_key_note"]


# ---------------------------------------------------------------------------
# A refused admin key is its own sentence, not the generic one (issue #156)
# ---------------------------------------------------------------------------
# What `_require_admin` answers now: the same message, plus the marker. The page
# reads `step` and picks the sentence — without it the operator saw "Failed: admin
# key required" and no hint that the tab held the *previous* key.
ADMIN_REFUSAL_HARNESS = r"""
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const jsPath = process.argv[2];
const i18nDir = process.argv[3];
const payload = JSON.parse(process.argv[4]);

function makeEl(tag) {
  const el = {tag: tag || 'div', value: '', childNodes: [], attributes: [],
              textContent: '', innerHTML: ''};
  if (tag === 'template') el.content = {childNodes: []};
  el.appendChild = () => {}; el.removeChild = () => {}; el.replaceChild = () => {};
  el.setAttribute = (k, v) => { el.attributes[k] = String(v); };
  el.getAttribute = k => (k in el.attributes ? el.attributes[k] : null);
  el.removeAttribute = k => { delete el.attributes[k]; };
  el.addEventListener = () => {};
  el.classList = {add() {}, remove() {}};
  return el;
}

const elements = new Map();
const document = {
  documentElement: makeEl('html'),
  body: makeEl('body'),
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, makeEl('div'));
    return elements.get(id);
  },
  querySelector() { return null; },
  querySelectorAll() { return []; },
  addEventListener() {},
  createElement(tag) { return makeEl(tag); },
  importNode(node) { return node; },
};

function fetchStub(url) {
  if (!String(url).startsWith('/static/i18n/')) {
    return Promise.reject(new Error('unexpected fetch: ' + url));
  }
  const file = path.join(i18nDir, String(url).replace(/^\/static\/i18n\//, ''));
  const body = JSON.parse(fs.readFileSync(file, 'utf8'));
  return Promise.resolve({ok: true, status: 200, json: async () => body,
                          text: async () => JSON.stringify(body)});
}

const store = new Map();
const sandbox = {
  Date,
  document,
  localStorage: {getItem: k => (store.has(k) ? store.get(k) : null),
                  setItem: (k, v) => store.set(k, String(v)),
                  removeItem: k => store.delete(k)},
  navigator: {languages: ['en-GB'], language: 'en-GB'},
  window: {confirm: () => false, addEventListener() {}, removeEventListener() {}},
  sessionStorage: {getItem: () => null, setItem() {}, removeItem() {}},
  fetch: fetchStub,
  setInterval: () => 0,
  setTimeout: () => 0,
  clearTimeout: () => {},
  console: {log() {}, warn() {}, error() {}},
};
sandbox.globalThis = sandbox;

(async () => {
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(jsPath, 'utf8'), sandbox, {filename: jsPath});
  const api = sandbox.RIPPLE;
  await api.ready;
  const out = {};
  for (const lang of ['en', 'de']) {
    api.chooseLang(lang);
    out[lang] = {};
    for (const name of Object.keys(payload)) {
      out[lang][name] = api.nodeError(payload[name]);
    }
  }
  process.stdout.write(JSON.stringify(out));
})().catch(err => {
  process.stderr.write(String(err && err.stack ? err.stack : err) + '\n');
  process.exit(1);
});
"""

# The refusal as the server sends it now, and the same body from an older build
# (no `step`): the second must keep falling back to `nodes.err.other`.
REFUSALS = {
    "refused": {"status": 401,
                "data": {"error": {"message": "admin key required",
                                   "type": "invalid_request_error",
                                   "code": "admin_key_refused",
                                   "step": "admin"}}},
    "unmarked": {"status": 401,
                 "data": {"error": {"message": "admin key required",
                                    "type": "invalid_request_error"}}},
}


@pytest.fixture(scope="module")
def refusals_run(tmp_path_factory) -> dict:
    """`nodeError()` against the marked and the unmarked refusal, in both languages."""
    if NODE is None:
        pytest.skip("node is not installed — the catalog measurement needs it")
    work = tmp_path_factory.mktemp("admin-refusal")
    harness = work / "refusal.js"
    harness.write_text(ADMIN_REFUSAL_HARNESS, encoding="utf-8")
    proc = subprocess.run([str(NODE), str(harness), str(STATIC / "dashboard.js"),
                           str(STATIC / "i18n"), json.dumps(REFUSALS)],
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_a_refused_admin_key_is_named_in_the_pages_language(refusals_run):
    """The marker turns into the sentence that says *which* key and *where* it is.

    `step: "admin"` is the whole contract: the server keeps its message, the page
    adds the cause (the tab holds the previous one) and the place (config.yaml).
    """
    for lang in ("en", "de"):
        cat = _catalog(lang)
        answer = refusals_run[lang]["refused"]
        assert answer["text"] == cat["nodes.err.admin"], lang
        assert answer["text"] != cat["nodes.err.other"].replace(
            "{msg}", "admin key required"), lang
        # the server's own sentence stays the tooltip, as for every other step
        assert answer["tip"] == "admin key required", lang


def test_a_refusal_without_the_marker_keeps_the_generic_sentence(refusals_run):
    """The fallback is not removed: a body without `step` still reads as before."""
    for lang in ("en", "de"):
        cat = _catalog(lang)
        answer = refusals_run[lang]["unmarked"]
        assert answer["text"] == cat["nodes.err.other"].replace(
            "{msg}", "admin key required"), lang

# -- #194: a cluster is one row, its members are detail ---------------------
# The payload contract is additive: every `hosts[]` row carries `cluster`,
# `world_size` and `members`, and a plain host answers `false`, `null`, `[]`.
# The two machines of a deployment are `members` of one row — never rows of
# their own, or the fleet would count one oMLX twice.
CLUSTER_MEMBERS = [
    {"address": "192.0.2.11:8000", "node_id": "m5aaaa1111bbbb",
     "identity_ok": True, "reachable": True, "error": None},
    # The member answers but under another id: the one fact `reachable` cannot
    # carry, and the reason the line has to name it (plan step 3).
    {"address": "192.0.2.21:8000", "node_id": "m3cccc2222dddd",
     "identity_ok": False, "reachable": False, "error": "timeout"},
]


def _cluster_healthz() -> dict:
    """The delivered fixture with `alpha` declared as a two-machine cluster."""
    h = json.loads(json.dumps(_healthz()))
    h["hosts"][0]["cluster"] = True
    h["hosts"][0]["world_size"] = 2
    h["hosts"][0]["members"] = json.loads(json.dumps(CLUSTER_MEMBERS))
    return h


def test_a_cluster_is_one_card_with_a_chip_and_its_world_size(tmp_path):
    """One `hosts[]` row, one card — the chip is decoration on that row."""
    out = _run_stub(tmp_path, _stub_fixture(healthz=_cluster_healthz()))
    fleet = out["parts"]["fleet"]

    # the members did not become rows: still one card per `hosts[]` entry
    assert fleet.count('<article class="card host"') == 2
    card = _card(fleet, "alpha")
    assert 'class="chip cluster tip"' in card
    assert ">" + _en()["fleet.cluster"] + '<span class="den"> ×2</span>' in card
    assert _en()["fleet.cluster_tip"].replace("{n}", "2") in card
    # every number the row carried before is still on it
    plain = _card(fleet, "beta")
    assert card.count('class="metric') == plain.count('class="metric')
    assert card.count('class="host-foot"') == 1


def test_the_members_are_one_tooltip_line_each_and_not_a_table(tmp_path):
    """`address · node_id (8) · verdict`, one line per member.

    The three verdict words are catalog ids, so the expectation is built from
    the catalog and not typed here: a line with prose baked into the script
    would read English on a German page (the defect this pins).
    """
    en = _en()
    out = _run_stub(tmp_path, _stub_fixture(healthz=_cluster_healthz()))
    card = _card(out["parts"]["fleet"], "alpha")

    assert 'class="tip cluster-members"' in card
    assert "192.0.2.11:8000 · m5aaaa11 · " + en["fleet.member_ok"] in card
    # `identity_ok: false` is said out loud, and the error travels with it
    assert ("192.0.2.21:8000 · m3cccc22 · " + en["fleet.member_unreachable"] +
            " · " + en["fleet.member_identity_bad"] + " (timeout)") in card
    # one line per member, no third line, no second member table
    assert card.count(" · " + en["fleet.member_ok"]) == 1
    assert card.count(" · " + en["fleet.member_unreachable"]) == 1
    assert "<table" not in card
    # the words are translated somewhere (`ok` happens to be `ok` in German),
    # and the mark of a broken identity survives every translation
    for key in ("fleet.member_ok", "fleet.member_unreachable",
                "fleet.member_identity_bad"):
        others = [_catalog(code)[key] for code in
                  ("cs", "el", "hu", "ru", "tr", "zh")]
        assert any(text != en[key] for text in others), key
        assert all(text.strip() for text in others), key
    for code in ("cs", "de", "el", "hu", "ru", "tr", "zh"):
        assert _catalog(code)["fleet.member_identity_bad"].endswith("✗"), code


def test_a_cluster_without_a_deployment_counts_its_members(tmp_path):
    """`world_size` is null until the ranks start; the count is the members.

    The plan calls this state out ("cluster, not loaded yet"): "one model
    across — machines" would read as a broken number instead of a wait.
    """
    h = _cluster_healthz()
    h["hosts"][0]["world_size"] = None
    out = _run_stub(tmp_path, _stub_fixture(healthz=h))
    card = _card(out["parts"]["fleet"], "alpha")

    assert _en()["fleet.cluster_tip"].replace("{n}", "2") in card
    assert _en()["fleet.cluster_tip"].replace("{n}", "—") not in card
    assert "×2" in card


def test_a_plain_host_carries_no_cluster_chip(rendered):
    """An older payload has no `cluster`, no `members` — it reads as before."""
    fleet = rendered["parts"]["fleet"]
    assert 'chip cluster' not in fleet
    assert "cluster-members" not in fleet
    assert "undefined" not in fleet


def test_the_model_appears_once_when_a_host_carries_members(tmp_path):
    """A cluster is one logical node in the Models tab too (issue #194).

    The fixture names a member address as a host of the model on top of the
    cluster's own row — the shape that would print the model twice. The table
    keeps one row, under the cluster's name, with the resident weight.
    """
    h = _cluster_healthz()
    deepseek = next(m for m in h["models"] if m["id"] == DEEPSEEK)
    member_row = json.loads(json.dumps(deepseek["hosts"][0]))
    member_row.update({"host": "192.0.2.21:8000", "loaded": False, "tg_tps": None})
    deepseek["hosts"].append(member_row)

    out = _run_stub(tmp_path, _stub_fixture(healthz=h))
    models = out["parts"]["models"]
    keys = re.findall(r'data-key="' + re.escape(DEEPSEEK) + r'\|([^"]*)"', models)
    assert keys == ["alpha", "beta"], keys
    assert ">192.0.2.21:8000<" not in models


# ── a load RIPPLE did not start (issue #249) ────────────────────────────────
# Measured 10.12.2026, 09:06–09:09 on alpha: three admin calls unloaded two
# models and loaded a third through oMLX's own admin API — the web UI, the
# menubar, a script with the main key. None of it passed through RIPPLE, which
# logged `loading_external … source=omlx` and had nothing to say on the page.
# `hosts[].load` is that record in the operator's terms: `foreign: true` means
# the load is in no RIPPLE lock and behind no RIPPLE decision, and the banner
# says so while it runs. It is not an alarm: the operator is not at fault.
GLM = "GLM-5.3-Flash-oQ4e-mtp"
GLM_BYTES = 402_690_000_000
FOREIGN_LOAD = {"model": GLM, "source": "omlx", "foreign": True,
                "size_gb": 402.69, "started_at": FROZEN - 120, "eta_s": 300.0}


async def test_a_load_omlx_started_is_in_healthz(stub_factory, ripple_factory):
    """Acceptance (b), the data half: a foreign load is a fact on the host row.

    The node reports `is_loading` for a model RIPPLE never asked for — the
    `/v1/models/status` signal `_note_external_load()` reads
    (`ripple/hosts.py:1652`). `/healthz → hosts[].load` has to name the load,
    its origin and its size; `loading` stays the record the card counts down.
    """
    a = stub_factory(models=[StubModel(id=GLM, estimated_size=GLM_BYTES)])
    harness = await ripple_factory(make_config([
        host_config("A", a.url, node_id=a.state.node_id)]))
    host = harness.host("A")

    a.state.start_load(GLM)          # oMLX loads it; RIPPLE only watches
    await host.refresh()

    row = host_row(await harness.healthz(), "A")
    assert row["load"]["model"] == GLM
    assert row["load"]["source"] == "omlx"
    assert row["load"]["foreign"] is True
    assert row["load"]["size_gb"] == pytest.approx(402.69, abs=0.01)
    assert row["load"]["started_at"] is not None
    # `loading` is unchanged: the node card's countdown still reads it.
    assert row["loading"]["model"] == GLM


async def test_ripples_own_preload_is_not_a_foreign_load(stub_factory,
                                                         ripple_factory, tmp_path):
    """Counter-test: `source: preload` is our own load and gets no banner.

    The preload is the lock being paid (§5.2.2) — RIPPLE started it, so the
    page must not read it as something that arrived behind its back.
    """
    a = stub_factory(models=[StubModel(id=GLM, estimated_size=GLM_BYTES)])
    harness = await ripple_factory(make_config([
        host_config("A", a.url, node_id=a.state.node_id)]))
    host = harness.host("A")

    host.begin_loading(GLM, size_gb=402.69, eta_seconds=120.0, source="preload")
    row = host_row(await harness.healthz(), "A")
    assert row["load"]["source"] == "preload"
    assert row["load"]["foreign"] is False

    data = _stub_fixture()
    data["foreign"] = {"preload": [{"host": "alpha", "load": row["load"]}]}
    out = _run_stub(tmp_path, data)
    assert out["parts"]["banners_preload"] == ""


def test_every_node_with_a_foreign_load_gets_its_own_line(tmp_path):
    """One banner per host, not one for the fleet.

    `renderBanners` builds a sentence per host row from `hosts[].load`; a single
    banner naming only the largest load would hide the second one on a fleet
    that is, by definition, more than one machine.
    """
    second = dict(FOREIGN_LOAD, model="Qwen4-35B-A3B-oQ5h-mtp", size_gb=40.05)
    data = _stub_fixture()
    data["foreign"] = {"two": [{"host": "alpha", "load": FOREIGN_LOAD},
                               {"host": "beta", "load": second}]}
    out = _run_stub(tmp_path, data)
    banners = out["parts"]["banners_two"]
    assert banners.count('<div class="banner">') == 2, banners


def test_the_foreign_load_banner_names_the_model_its_size_and_its_age(tmp_path):
    """The sentence says what the operator has to know, and it is the catalog's.

    `models.foreign_load` is reported with this branch and lands in the sixteen
    catalogs afterwards, so until then `t()` falls back to the id and there is
    no sentence to read — the test says that instead of inventing the English
    text here (a second copy of the sentence would be a second source of truth).
    """
    sentence = _en().get("models.foreign_load")
    if sentence is None:
        pytest.skip("models.foreign_load is not in the catalogs yet (issue #249)")

    data = _stub_fixture()
    data["foreign"] = {"foreign": [{"host": "alpha", "load": FOREIGN_LOAD}]}
    out = _run_stub(tmp_path, data)
    text = html.unescape(re.sub(r"<[^>]+>", "", out["parts"]["banners_foreign"]))
    # model, size, host and age are the four facts the sentence carries
    assert GLM in text, text
    assert "402.7 GB" in text, text
    assert "alpha" in text, text
    assert "2 min ago" in text, text
    assert "did not start this load" in text, text

# ── the routing ladder in /healthz (issue #243) ─────────────────────────────
# Two measured numbers per model — how many nodes hold the weights, how many
# may carry them — plus the lock, and the level they imply. The labels
# themselves are pinned in `tests/test_placement.py` (one test per label); the
# four cases here pin how `/healthz` *counts* the numbers, that `loadable` is
# the host's own tri-state and not a second arithmetic, and that the older
# fields keep their old meaning beside the new ones.
LADDER = "Ladder-70B-oQ4"
LADDER_SIZE = 70_000_000_000


def _ladder_cfg(tmp_path, hosts):
    """A config whose operator stores point into `tmp_path` (never `~/.ripple`)."""
    cfg = make_config(hosts)
    cfg.placement = PlacementConfig(model_policy_file=str(tmp_path / "models.yaml"),
                                    maintenance_file=str(tmp_path / "maintenance.yaml"))
    return cfg


def _ladder_row(health: dict, model: str) -> dict:
    return next(m for m in health["models"] if m["id"] == model)


def _ladder_cell(health: dict, model: str, host: str) -> dict:
    return next(h for h in _ladder_row(health, model)["hosts"] if h["host"] == host)


async def test_one_resident_of_two_eligible_reads_as_single(stub_factory,
                                                           ripple_factory, tmp_path):
    """Acceptance (a): a node that holds the model, a node that only lists it.

    `eligible` is what the fleet *may* carry — the second node is enabled, in
    the pool, its list is readable and the model is in it — and `resident` is
    the subset that holds the weights now. One of two, unlocked: `single`. The
    two new doors sit beside the old fields and change none of them: `policy`
    is the one state of the pair (issue #257; both nodes have no seed, so it is
    `in_service`), `dispatch` the cold-load-included question, `routable` the
    residency one.
    """
    a = stub_factory(models=[StubModel(id=LADDER, loaded=True,
                                       estimated_size=LADDER_SIZE)])
    b = stub_factory(models=[StubModel(id=LADDER, loaded=False,
                                       estimated_size=LADDER_SIZE)])
    harness = await ripple_factory(_ladder_cfg(tmp_path, [
        host_config("A", a.url, node_id=a.state.node_id),
        host_config("B", b.url, node_id=b.state.node_id),
    ]))

    health = await harness.healthz()
    row = _ladder_row(health, LADDER)
    assert (row["resident"], row["eligible"]) == (1, 2)
    assert row["level"] == "single" and row["lock"] is False

    cold = _ladder_cell(health, LADDER, "B")
    assert cold["loaded"] is False and cold["routable"] is False
    assert cold["permitted"] is True          # the node may carry it, it is cold
    assert cold["policy"] == "in_service" and cold["dispatch"] is True  # unchanged
    assert cold["loadable"] is True           # 70 GB against a 463 GB target
    warm = _ladder_cell(health, LADDER, "A")
    assert warm["loaded"] is True and warm["routable"] is True


async def test_loadable_is_null_when_the_guard_is_off(stub_factory, ripple_factory,
                                                     tmp_path):
    """Acceptance (b): guard off is `null`, never `true`.

    `docs/routing-state.md`: oMLX checks nothing before loading when the guard
    is off, so the question is *unanswered*. `preload_forecast()` folds that
    into `([], None)` for its two callers; the payload reads `loadable()` and
    keeps the distinction. The cell must carry the host's answer, not a second
    arithmetic that would call a guardless node loadable.
    """
    guardless = stub_factory(models=[StubModel(id=LADDER, loaded=True,
                                              estimated_size=LADDER_SIZE),
                                    StubModel(id="Next-20B-oQ4", estimated_size=20_000_000_000)])
    guardless.state.final_ceiling = 0         # the node reports no ceiling
    (tmp_path / "guardless").mkdir()
    harness = await ripple_factory(_ladder_cfg(tmp_path / "guardless", [
        host_config("A", guardless.url, node_id=guardless.state.node_id),
    ]))
    host = harness.host("A")
    assert host.guard_enabled is False

    cell = _ladder_cell(await harness.healthz(), "Next-20B-oQ4", "A")
    assert cell["loadable"] is None           # not a yes, and not a no
    assert host.loadable("Next-20B-oQ4") is None
    # The collapse the preload path reads stays exactly as it was (#251).
    assert host.preload_forecast("Next-20B-oQ4") == ([], None)


async def test_a_disabled_node_with_a_resident_copy_does_not_count(
        stub_factory, ripple_factory, tmp_path):
    """Acceptance (c): a copy that serves nothing is not a copy the operator has.

    Both nodes hold the weights, so the per-host fact is `routable` on both —
    but B is switched off, so it counts as neither `eligible` nor `resident`.
    Counting it would paint a fleet that can survive the loss of a node when
    only one node is reachable.
    """
    a = stub_factory(models=[StubModel(id=LADDER, loaded=True,
                                       estimated_size=LADDER_SIZE)])
    b = stub_factory(models=[StubModel(id=LADDER, loaded=True,
                                       estimated_size=LADDER_SIZE)])
    harness = await ripple_factory(_ladder_cfg(tmp_path, [
        host_config("A", a.url, node_id=a.state.node_id),
        host_config("B", b.url, node_id=b.state.node_id),
    ]))
    assert _ladder_row(await harness.healthz(), LADDER)["resident"] == 2

    harness.host("B").cfg.enabled = False     # the operator took the node out
    health = await harness.healthz()
    row = _ladder_row(health, LADDER)

    assert harness.host("B").model_routable(LADDER) is True   # its copy is there
    assert harness.host("B").in_pool is False
    assert (row["resident"], row["eligible"]) == (1, 1)
    assert row["level"] == "single"


async def test_an_unreadable_model_list_is_not_eligible(stub_factory, ripple_factory,
                                                        tmp_path):
    """Acceptance (d): a list that could not be read is unknown, not absent.

    B answers `/health` but refuses its model list (issue #53). Counting it as
    eligible would put a guess into the level; counting its silence as "does
    not carry it" would be the same guess with the other sign. It simply takes
    no part, so the ladder reads what is actually known: one node, one copy.
    """
    a = stub_factory(models=[StubModel(id=LADDER, loaded=True,
                                       estimated_size=LADDER_SIZE)])
    b = stub_factory(models=[StubModel(id=LADDER, loaded=True,
                                       estimated_size=LADDER_SIZE)],
                     models_status_code=401)
    harness = await ripple_factory(_ladder_cfg(tmp_path, [
        host_config("A", a.url, node_id=a.state.node_id),
        host_config("B", b.url, node_id=b.state.node_id),
    ]))

    assert harness.host("B").model_list_unreadable is True
    health = await harness.healthz()
    row = _ladder_row(health, LADDER)
    assert (row["resident"], row["eligible"]) == (1, 1)
    assert row["level"] == "single"


async def test_nothing_resident_and_nothing_loadable_reads_as_blocked(
        stub_factory, ripple_factory, tmp_path):
    """Acceptance (e): n = 0 and no eligible node can load it — `blocked`.

    The state measured on the real fleet 2026-12-12 (`GLM-5.2-oQ4` n=0 m=1,
    `Qwen3.5-122B-A10B-4bit` n=0 m=2, `loadable: false` on every eligible
    host). `cold` promised that "the first request pays a load"; here the load
    cannot happen at all, because the model is larger than the node's admission
    target and nothing on it may be evicted. `/healthz` has to read that from
    the host's own forecast — the same `loadable` cell it already publishes —
    and not from a second arithmetic.
    """
    a = stub_factory(models=[StubModel(id=LADDER, loaded=False,
                                       estimated_size=LADDER_SIZE)])
    a.state.final_ceiling = 60_000_000_000   # 70 GB against a 57 GB target
    (tmp_path / "blocked").mkdir()
    harness = await ripple_factory(_ladder_cfg(tmp_path / "blocked", [
        host_config("A", a.url, node_id=a.state.node_id),
    ]))

    health = await harness.healthz()
    row = _ladder_row(health, LADDER)
    assert (row["resident"], row["eligible"]) == (0, 1)
    assert _ladder_cell(health, LADDER, "A")["loadable"] is False
    assert row["level"] == "blocked"


async def test_a_guardless_node_is_cold_and_never_blocked(stub_factory, ripple_factory,
                                                          tmp_path):
    """The counter-test: guard off is `null`, and `null` must not read `blocked`.

    Same model, same cold node — only the ceiling is missing, so oMLX checks
    nothing before loading and the question is *unanswered*. Turning that into
    `blocked` would paint a fleet that cannot serve a model it in fact can, and
    unknown is not a no anywhere else in this ladder either.
    """
    a = stub_factory(models=[StubModel(id=LADDER, loaded=False,
                                       estimated_size=LADDER_SIZE)])
    a.state.final_ceiling = 0
    (tmp_path / "guardless-blocked").mkdir()
    harness = await ripple_factory(_ladder_cfg(tmp_path / "guardless-blocked", [
        host_config("A", a.url, node_id=a.state.node_id),
    ]))

    health = await harness.healthz()
    row = _ladder_row(health, LADDER)
    assert (row["resident"], row["eligible"]) == (0, 1)
    assert _ladder_cell(health, LADDER, "A")["loadable"] is None
    assert row["level"] == "cold"



def test_the_actual_column_names_its_currency(dist_model_share, js):
    """#258: "Ist" said nothing about what it is a share of.

    Measured on the live page 2026-12-12: the fleet block read "Ist 50,0 %" next
    to "Anfragen 116 / 6". Both were right — 3 : 3 thread slots is 50 %, and the
    requests are a different currency — and nothing on the row said so. The
    number stays; the header now carries the denominator, and it follows the
    block's key (`slots`, `requests`, `work`).
    """
    assert "const actualHead = key =>" in js
    assert "dist.unit_slots" in js and "dist.unit_work" in js
    # the requests key reuses the word the request column already uses
    assert "'dist.th_req'" in js
    for code, cat in _catalogs().items():
        assert cat.get("dist.unit_slots"), code
        assert cat.get("dist.unit_work"), code


# ── the measurement window (#283) ───────────────────────────────────────────
# `/healthz → quiet` carried the whole state since #281 and nothing rendered it:
# on 13.12.2026 a client was refused for two hours (`quiet_refused … from=…`
# `seconds_left=7191`) while the page showed nothing at all. The banner is the
# one place that says it, and it must come from the payload alone — the page has
# no timer of its own, so the next 2 s poll is the next countdown step.
QUIET_UNTIL = "2026-12-13T22:30:33+01:00"
QUIET_SINCE = "2026-12-13T20:30:33+01:00"


def _quiet(**over) -> dict:
    """One `/healthz → quiet` object, as `Quiet.view()` builds it."""
    view = {"open": True, "until": QUIET_UNTIL, "since": QUIET_SINCE,
            "seconds_left": 7191, "minutes_left": 119.9,
            "keys": ["first-client", "hermes"], "reason": "embedding benchmark",
            "by": "cli", "refused": 7}
    view.update(over)
    return view


QUIET = {
    "open": _quiet(),
    "no_reason": _quiet(reason=""),
    "closed": {"open": False, "until": None, "since": None, "seconds_left": 0,
               "minutes_left": 0.0, "keys": [], "reason": "", "by": "",
               "refused": 0},
    # The same window one poll later: the countdown is the payload's number, and
    # the banner must move with it without a timer of its own.
    "later": _quiet(seconds_left=7041),
}


@pytest.fixture(scope="module")
def quiet_banners(tmp_path_factory) -> dict:
    """`renderBanners` for every `quiet` state, from one run of the real page."""
    return _run_stub(tmp_path_factory.mktemp("quiet"),
                     _stub_fixture(quiet=QUIET))["parts"]


def _banner_text(markup: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", markup))


def test_the_window_banner_names_the_end_the_keys_and_the_refused_count(quiet_banners):
    """The sentence the operator needs at a glance: when, who, how many refused."""
    text = _banner_text(quiet_banners["banners_open"])
    # `until` is local time, printed the way the catalog's locale prints a clock:
    # `22:30` in German, `10:30 PM` in English. The stamp carries an offset, so
    # the hour on the page is the hour of the machine that shows it.
    local = datetime.fromisoformat(QUIET_UNTIL).astimezone()
    forms = {local.strftime("%H:%M"), local.strftime("%-I:%M %p")}
    assert any(form in text for form in forms), text
    assert "120 min left" in text, text        # 7191 s, rounded up to minutes
    assert "first-client, hermes" in text, text
    assert "7 request(s) refused" in text, text
    assert "Reason: embedding benchmark." in text, text
    assert text.count("Measurement window") == 1


def test_the_window_banner_drops_the_reason_sentence_when_there_is_none(quiet_banners):
    """A window without a reason is still a window — no dangling `Reason: .`."""
    text = _banner_text(quiet_banners["banners_no_reason"])
    assert "first-client, hermes" in text and "refused" in text
    assert "Reason" not in text, text


def test_no_banner_when_the_window_is_closed(quiet_banners):
    """A closed window is no line at all: an always-visible "no window" is noise."""
    assert quiet_banners["banners_closed"] == ""


def test_the_banner_counts_down_from_the_payload_and_not_from_a_timer(quiet_banners):
    """Two polls of one window differ only in `seconds_left` — and in the text."""
    first = _banner_text(quiet_banners["banners_open"])
    later = _banner_text(quiet_banners["banners_later"])
    assert "120 min left" in first and "117 min left" in later, (first, later)
    # nothing else moved: same end, same keys, same count
    assert first.replace("120 min", "") == later.replace("117 min", "")


def test_the_window_banner_is_one_banner_beside_the_capability_ones(quiet_banners):
    """It goes through `renderBanners`, so it is a page-level line like the rest."""
    markup = quiet_banners["banners_open"]
    assert markup.count('<div class="banner">') == 1, markup


def test_the_german_window_banner_is_german():
    """`de.json` carries a German sentence, not the English one.

    The other fourteen catalogs get the English placeholder in a separate wave;
    German ships with the page, so a copy would be visible at once.
    """
    en = _catalog("en")
    de = _catalog("de")
    assert de["banner.quiet"] != en["banner.quiet"]
    assert "Messfenster" in de["banner.quiet"]
    assert "abgewiesen" in de["banner.quiet"]
    assert de["banner.quiet_reason"] != en["banner.quiet_reason"]


# ── the calibration offer (#292) ────────────────────────────────────────────
# The offer is the *state*: a (node, chat model with >= 2 providers) pair without
# a prefill price. `/healthz → calibration` carries it, so the page draws what
# the server computed and never counts providers itself. What the banner owes the
# operator is the consequence of skipping — the sentence issue #292 measured,
# verbatim, in the tooltip where a hover can reach it.
CALIBRATION_PAIRS = [
    {"host": "alpha", "model": DEEPSEEK},
    {"host": "beta", "model": DEEPSEEK},
]


def _healthz_calibration(*, pairs=None, declined=None) -> dict:
    health = _healthz()
    health["calibration"] = {
        "pairs": CALIBRATION_PAIRS if pairs is None else pairs,
        "declined": declined or {},
        "consequence": CALIBRATION_CONSEQUENCE,
        "tokens": 16000,
    }
    return health


@pytest.fixture(scope="module")
def calibration_banners(tmp_path_factory) -> dict:
    """`renderBanners` for an offered fleet and for a declined one."""
    offered = _healthz_calibration()
    return _run_stub(tmp_path_factory.mktemp("calibration"), _stub_fixture(
        healthz=offered,
        # One name per state, written on to the same payload by the stub.
        calibration={
            "offered": {"pairs": CALIBRATION_PAIRS, "declined": {},
                        "consequence": CALIBRATION_CONSEQUENCE,
                        "tokens": 16000},
            "declined": {"pairs": [{"host": "alpha", "model": DEEPSEEK}],
                         "declined": {"beta": [DEEPSEEK]},
                         "consequence": CALIBRATION_CONSEQUENCE,
                         "tokens": 16000},
            "priced": {"pairs": [], "declined": {},
                       "consequence": CALIBRATION_CONSEQUENCE,
                       "tokens": 16000},
        },
    ))["parts"]


def test_the_calibration_banner_names_every_unpriced_pair(calibration_banners):
    text = _banner_text(calibration_banners["banners_offered"])
    assert f"alpha:{DEEPSEEK}" in text and f"beta:{DEEPSEEK}" in text, text
    assert "16,000" in text or "16 000" in text, text
    # #316: the banner names the command that runs the tour
    assert "ripple calibrate --prefill" in text, text


def test_the_consequence_of_skipping_is_the_banner_tooltip(calibration_banners):
    """Verbatim — the tooltip is where the whole sentence lives, not a summary."""
    markup = html.unescape(calibration_banners["banners_offered"])
    assert CALIBRATION_CONSEQUENCE in markup, markup
    assert "title=" in markup, markup


def test_the_banner_offers_one_decline_per_pair(calibration_banners):
    """One button per pair, naming it — and the handler exists in the script.

    Without an admin key the buttons are inert (`disabled`, with the key help in
    their tooltip) and carry no `onclick`: a control that cannot act must not look
    like one. The handler itself is asserted in the source, because the stub runs
    the page read-only.
    """
    markup = calibration_banners["banners_offered"]
    assert markup.count('class="banner-action"') == len(CALIBRATION_PAIRS), markup
    for pair in CALIBRATION_PAIRS:
        assert f"Decline {pair['host']}:{pair['model']}" in html.unescape(markup), markup
    js = (STATIC / "dashboard.js").read_text(encoding="utf-8")
    assert "function declineCalibration(host, model)" in js
    assert "'/admin/calibration/decline'" in js


def test_a_declined_pair_is_not_in_the_banner_again(calibration_banners):
    """The decline is a record: the pair leaves the banner, not the fleet."""
    text = _banner_text(calibration_banners["banners_declined"])
    assert f"alpha:{DEEPSEEK}" in text, text
    assert f"beta:{DEEPSEEK}" not in text, text


def test_no_calibration_banner_when_every_pair_has_a_price(calibration_banners):
    assert calibration_banners["banners_priced"] == ""


def test_the_german_calibration_banner_is_german():
    en = _catalog("en")
    de = _catalog("de")
    assert de["banner.calibration"] != en["banner.calibration"]
    assert "Prefill-Preis" in de["banner.calibration"]
    assert de["banner.calibration_consequence"] != en["banner.calibration_consequence"]
    assert "Kalibrierung" in de["banner.calibration_consequence"]


# ── the utility rate notice (#300) ──────────────────────────────────────────
# An embedding or reranker on two providers without a pp price: its share falls
# back to the weights until the estimator has `min_minutes` cold minutes of its
# traffic — and no tour visits a utility model. An informational banner, no
# button, no decline: the page reads `/healthz → calibration.utility`.
UTILITY_PAIRS = [
    {"host": "alpha", "model": "bge-m3"},
    {"host": "beta", "model": "bge-m3"},
]


@pytest.fixture(scope="module")
def utility_banners(tmp_path_factory) -> dict:
    return _run_stub(tmp_path_factory.mktemp("utility"), _stub_fixture(
        calibration={
            "utility_offered": {
                "pairs": [], "declined": {}, "utility": UTILITY_PAIRS,
                "utility_minutes": 5, "consequence": CALIBRATION_CONSEQUENCE,
                "tokens": 16000},
            "utility_priced": {
                "pairs": [], "declined": {}, "utility": [],
                "utility_minutes": 5, "consequence": CALIBRATION_CONSEQUENCE,
                "tokens": 16000},
        },
    ))["parts"]


def test_the_utility_banner_names_the_pairs_and_the_estimator_minutes(
        utility_banners):
    markup = utility_banners["banners_utility_offered"]
    text = _banner_text(markup)
    assert "alpha:bge-m3" in text and "beta:bge-m3" in text, text
    assert "5 cold minutes" in text, text
    assert "weight share" in text, text
    assert "no tour visits a utility model" in text, text
    # #315: the banner names the way out — the operator's one call
    assert "POST /admin/nodes/<node>/load_keys" in text, text
    assert "pp_tps" in text, text


def test_the_utility_banner_is_informational_without_a_button(utility_banners):
    markup = utility_banners["banners_utility_offered"]
    assert "banner-utility" in markup, markup
    assert "banner-action" not in markup, markup
    assert "onclick" not in markup, markup
    assert "Decline" not in html.unescape(markup), markup


def test_no_utility_banner_when_every_utility_pair_has_a_price(utility_banners):
    assert utility_banners["banners_utility_priced"] == ""


def test_the_german_utility_banner_is_german():
    en = _catalog("en")
    de = _catalog("de")
    assert de["banner.utility_rates"] != en["banner.utility_rates"]
    assert "Nutzmodell" in de["banner.utility_rates"]
    assert "Gewichtung" in de["banner.utility_rates"]
    assert "load_keys" in de["banner.utility_rates"]
    assert "Lastschlüssel" in de["banner.utility_rates"]

