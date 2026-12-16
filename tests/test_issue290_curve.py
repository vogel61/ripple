"""The prefill price's size curve (issue #290, part 2).

A rebind is priced `prompt_tokens / pp_tps`, and the rate used to be one scalar
measured at a different prompt size. The measured size curve per (host, model)
— 2k / 8k / 24k / 64k cold prompts — is interpolated at the thread's own
`prompt_tokens`; the scalar and the 8k probe stay as the fallback for a pair
without a curve. These tests pin the curve's arithmetic, the one price chain,
both price sites (sweep and arriving turn), the overlay/admin round trip, the
dashboard tooltip and `tools/prefill_bench.py --push`.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from ripple.config import (ConfigError, FleetOverlay, HostConfig, MigrateConfig,
                           OptimizerConfig, PlacementConfig, RebindConfig,
                           apply_overlay, load_config, load_overlay, save_overlay)
from ripple.placement import (_pp_rate_at, decide_migration, plan_rebind,
                              ThreadState)
from ripple.proxy import _migration_note

from tests.support import (bearer, host_config, keyed_config, make_config,
                           stub_model_loaded)
from tests.test_config import write_config
from tests.test_placement import (M3_CURVE, M5_CURVE, MODEL as DECODE_MODEL,
                                  _FakeFleet, cfg as placement_cfg, host as decode_host,
                                  idle_thread, registry_with, seed_curve)

MODEL = "DeepSeek-V4.1-Flash-1214-oQ4e-mtp"
ADMIN = bearer("test-admin-key")

# Measured 2026-12-15 11:58–12:01, fleet idle, random cold prompts, overhead
# subtracted, one repetition per size (tools/as6/results/prefill-20261215-120138.json).
M5_PP = {2059: 3041.9, 7992: 3688.6, 23947: 4053.8, 64025: 4110.5}
M3_PP = {2018: 1002.9, 8002: 1108.1, 23929: 1143.2, 63976: 1119.7}
M5_135K_MEASURED_S = 34.26          # 135117 tokens → 3944.2 tok/s in the same run


# ---------------------------------------------------------------------------
# 1. Interpolation: exact, between, below, above, repair, empty
# ---------------------------------------------------------------------------
def test_the_curve_interpolates_the_rate_and_names_its_provenance():
    curve = {1000: 100.0, 4000: 200.0}

    assert _pp_rate_at(curve, 1000) == (100.0, "measured")
    assert _pp_rate_at(curve, 4000) == (200.0, "measured")
    # Between two sizes the *rate* is linear: 100 + (200−100)·(2500−1000)/3000.
    rate, provenance = _pp_rate_at(curve, 2500)
    assert provenance == "interpolated" and rate == pytest.approx(150.0)
    # Below the smallest measured size the curve cannot support a smaller
    # number; above the largest the rate is held constant (cost linear in tokens).
    assert _pp_rate_at(curve, 500) == (100.0, "clamped")
    assert _pp_rate_at(curve, 9000) == (200.0, "saturated")


def test_a_dip_in_the_measured_rate_is_repaired_by_the_running_maximum():
    """A larger prompt is never prefilled slower per token than a smaller one."""
    curve = {1000: 100.0, 4000: 80.0, 8000: 120.0}

    assert _pp_rate_at(curve, 4000) == (100.0, "measured")
    assert _pp_rate_at(curve, 2000) == (100.0, "interpolated")
    assert _pp_rate_at(curve, 8000) == (120.0, "measured")
    assert _pp_rate_at(curve, 12000) == (120.0, "saturated")

    # The measured M3 curve has exactly this dip at 64k: 1143.2 → 1119.7.
    assert _pp_rate_at(M3_PP, 63976) == (1143.2, "measured")
    assert _pp_rate_at(M3_PP, 135000) == (1143.2, "saturated")


def test_an_empty_or_invalid_curve_has_no_rate():
    for bad in ({}, {"abc": 100.0}, {0: 100.0}, {1000: 0.0},
                {1000: -1.0}, {1000: float("inf")}, {1000: float("nan")}):
        assert _pp_rate_at(bad, 1000) == (None, "empty"), bad


def test_the_135k_move_is_within_ten_percent_of_the_cold_measurement():
    """M5: 135000 / 4110.5 = 32.84 s against 34.26 s measured — −4.1 %."""
    rate, provenance = _pp_rate_at(M5_PP, 135000)
    assert provenance == "saturated"
    assert rate == 4110.5
    cost = 135000 / rate
    assert cost == pytest.approx(32.84, abs=0.01)
    assert abs(cost - M5_135K_MEASURED_S) / M5_135K_MEASURED_S < 0.10

    # M3: repaired to 1143.2 → 118.1 s against 126.0 s measured — −6.3 %.
    m3_rate, _ = _pp_rate_at(M3_PP, 135000)
    m3_cost = 135000 / m3_rate
    assert abs(m3_cost - 126.0) / 126.0 < 0.10


# ---------------------------------------------------------------------------
# 2. The overlay: storage, validation, round trip
# ---------------------------------------------------------------------------
def test_the_curve_round_trips_through_the_overlay(tmp_path):
    path = write_config(tmp_path, hosts=[
        {"name": "alpha", "addresses": ["http://127.0.0.1:8000"], "weight": 3},
    ])
    cfg = load_config(path)
    overlay = FleetOverlay(path=tmp_path / "runtime.yaml")
    apply_overlay(cfg, overlay)
    overlay.set_load_keys("alpha", model=MODEL, pp_tps=4543.0,
                          pp_curve=M5_PP, source="calibration")
    save_overlay(overlay)

    raw = yaml.safe_load((tmp_path / "runtime.yaml").read_text(encoding="utf-8"))
    block = raw["load_keys"]["alpha"]["models"][MODEL]
    # String keys in YAML, beside the scalar rate and its source mark.
    assert block["pp_curve"] == {str(k): v for k, v in M5_PP.items()}
    assert block["pp_tps"] == 4543.0
    assert block["source"]["pp_curve"] == "calibration"
    assert block["source"]["pp_tps"] == "calibration"

    reloaded = load_overlay(tmp_path / "runtime.yaml")
    # Integer keys in memory after the read.
    assert reloaded.load_keys["alpha"]["models"][MODEL]["pp_curve"] == M5_PP

    fresh = load_config(path)
    assert apply_overlay(fresh, reloaded) == []
    host = fresh.host("alpha")
    assert host is not None
    assert fresh.load_key_curve(host, MODEL) == M5_PP
    assert fresh.load_key_curve_source(host, MODEL) == "calibration"
    assert fresh.load_key_rate(host, "pp", MODEL) == 4543.0
    # Node-level only is not a curve: the accessor is model-level.
    assert fresh.load_key_curve(host, None) is None


@pytest.mark.parametrize("bad", [
    {}, {"0": 100.0}, {"1000": 0.0}, {"1000": -5.0},
    {"1000": float("inf")}, {"abc": 100.0}, "not-a-map", {1000: "fast"},
])
def test_an_invalid_curve_raises_config_error(tmp_path, bad):
    overlay = FleetOverlay(path=tmp_path / "runtime.yaml")
    with pytest.raises(ConfigError):
        overlay.set_load_keys("alpha", model=MODEL, pp_curve=bad)
    assert overlay.load_keys == {}, "an invalid curve leaves no half-written entry"


def test_a_curve_requires_a_model(tmp_path):
    overlay = FleetOverlay(path=tmp_path / "runtime.yaml")
    with pytest.raises(ConfigError):
        overlay.set_load_keys("alpha", pp_curve=M5_PP)


def test_a_bad_curve_in_a_hand_edited_overlay_is_warned_not_silent(tmp_path):
    path = write_config(tmp_path, hosts=[
        {"name": "alpha", "addresses": ["http://127.0.0.1:8000"], "weight": 3},
    ])
    cfg = load_config(path)
    overlay = FleetOverlay(path=tmp_path / "runtime.yaml")
    overlay.load_keys = {"alpha": {"models": {
        MODEL: {"pp_curve": {"0": 100.0}}}}}
    warnings = apply_overlay(cfg, overlay)
    assert any("pp_curve" in line for line in warnings), warnings
    assert cfg.host("alpha").pp_curves == {}


# ---------------------------------------------------------------------------
# 3. The one price chain in the proxy
# ---------------------------------------------------------------------------
def _placement(**rebind) -> PlacementConfig:
    return PlacementConfig(
        rebind=RebindConfig(**rebind),
        optimizer=OptimizerConfig(),
        migrate=MigrateConfig(),
    )


async def _two_hosts(stub_factory, ripple_factory, **placement):
    a = stub_factory(models=[stub_model_loaded("m1")])
    b = stub_factory(models=[stub_model_loaded("m1")])
    harness = await ripple_factory(make_config([
        host_config("A", a.url, node_id=a.state.node_id, weight=3),
        host_config("B", b.url, node_id=b.state.node_id, weight=2),
    ], placement=PlacementConfig(**placement) if placement else PlacementConfig()))
    return harness, a, b


async def test_the_price_chain_curve_scalar_default_ledger_then_probe(
        stub_factory, ripple_factory):
    """Curve → persisted scalar → default → ledger → probe, with source names."""
    harness, _a, _b = await _two_hosts(stub_factory, ripple_factory)
    ripple = harness.ripple
    host_a = ripple.fleet.get("A")

    # 5) nothing: the pair is unpriced and, with a curve present, a probe runs.
    seed_curve(host_a, M5_CURVE)
    assert ripple._pp_price(host_a, "m1", 1000) == (None, None)
    assert ("A", "m1") in ripple._pp_probes

    # 4) the ledger's cold measurement.
    ripple.usage.record(host="A", usage={
        "prompt_tokens": 8000, "cached_tokens": 0,
        "prompt_tokens_per_second": 1254.0})
    assert ripple._pp_price(host_a, "m1", 1000) == (1254.0, "ledger")

    # 2) the persisted scalar, with its author.
    ripple.set_load_keys("A", model="m1", pp_tps=2000.0,
                         source="calibration", persist=False)
    assert ripple._pp_price(host_a, "m1", 1000) == (2000.0, "calibration")
    ripple.set_load_keys("A", model="m1", pp_tps=2000.0,
                         source="estimated", persist=False)
    assert ripple._pp_price(host_a, "m1", 1000) == (2000.0, "estimated")
    ripple.set_load_keys("A", model="m1", pp_tps=2000.0, persist=False)
    assert ripple._pp_price(host_a, "m1", 1000) == (2000.0, "operator")

    # 1) the size curve wins over the scalar and is read at the prompt size.
    ripple.set_load_keys("A", model="m1", pp_curve=M5_PP,
                         source="calibration", persist=False)
    assert ripple._pp_price(host_a, "m1", 135000) == (4110.5, "curve")
    assert ripple._pp_price(host_a, "m1", 1000) == (3041.9, "curve")


async def test_the_default_is_a_price_and_no_probe_runs_when_the_curve_prices(
        stub_factory, ripple_factory):
    harness, _a, _b = await _two_hosts(
        stub_factory, ripple_factory, rebind=RebindConfig(default_pp_tps=777.0))
    ripple = harness.ripple
    host_b = ripple.fleet.get("B")
    assert ripple._pp_price(host_b, "m1", 1000) == (777.0, "default")

    seed_curve(host_b, M5_CURVE)
    ripple.set_load_keys("B", model="m1", pp_curve=M5_PP,
                         source="calibration", persist=False)
    ripple._pp_probes.clear()
    assert ripple._pp_price(host_b, "m1", 135000) == (4110.5, "curve")
    assert ripple._pp_probes == {}, "a curve prices the pair, so no probe is spent"


async def test_the_calibration_offer_counts_a_curve_as_priced(
        stub_factory, ripple_factory):
    harness, _a, _b = await _two_hosts(stub_factory, ripple_factory)
    ripple = harness.ripple
    assert ripple.calibration_offer()["pairs"], "two nodes without a price are offered"
    ripple.set_load_keys("A", model="m1", pp_curve=M5_PP,
                         source="calibration", persist=False)
    ripple.set_load_keys("B", model="m1", pp_curve=M3_PP,
                         source="calibration", persist=False)
    assert ripple.calibration_offer()["pairs"] == []


# ---------------------------------------------------------------------------
# 4. Both price sites price at the real size
# ---------------------------------------------------------------------------
def _sweep_cfg(**rebind) -> PlacementConfig:
    values = dict(per_thread_cooldown_seconds=600.0, max_per_hour=10,
                  safety_factor=0.1, min_gain_seconds=0.0,
                  assumed_completion_tokens=20_000)
    values.update(rebind)
    return PlacementConfig(rebind=RebindConfig(**values),
                           optimizer=OptimizerConfig(), migrate=MigrateConfig())


async def _curve_harness(stub_factory, ripple_factory):
    a = stub_factory(models=[stub_model_loaded("m1")])
    b = stub_factory(models=[stub_model_loaded("m1")])
    harness = await ripple_factory(make_config([
        host_config("A", a.url, node_id=a.state.node_id, weight=3, pp_tps=970.0),
        host_config("B", b.url, node_id=b.state.node_id, weight=2, pp_tps=3680.0),
    ], placement=_sweep_cfg()))
    seed_curve(harness.host("A"), M3_CURVE)
    seed_curve(harness.host("B"), M5_CURVE)
    harness.host("A").metrics["m1"] = {"tg_tps": 18.3, "tg_samples": 9}
    harness.host("B").metrics["m1"] = {"tg_tps": 18.3, "tg_samples": 9}
    harness.ripple.set_load_keys("B", model="m1", pp_curve=M5_PP,
                                 source="calibration", persist=False)
    harness.ripple.set_load_keys("A", model="m1", pp_curve=M3_PP,
                                 source="calibration", persist=False)
    return harness


async def test_the_sweep_prices_a_135k_thread_from_the_curve_and_logs_the_source(
        stub_factory, ripple_factory, caplog):
    harness = await _curve_harness(stub_factory, ripple_factory)
    harness.ripple.registry.register(
        key="sid:big", model="m1", host="A", text="a big prompt",
        holds_slot=True, source="fingerprint", prompt_tokens=135_000)

    with caplog.at_level(logging.WARNING, logger="ripple.proxy"):
        plan = await harness.ripple.optimize_once()

    assert plan.moves, plan.reason
    assert plan.dst == "B"
    assert plan.pp_source == "curve"
    assert plan.pp_rate == 4110.5
    assert plan.cost_seconds == pytest.approx(32.8, abs=0.05)
    assert abs(plan.cost_seconds - M5_135K_MEASURED_S) / M5_135K_MEASURED_S < 0.10
    line = next(r.getMessage() for r in caplog.records if "rebind" in r.getMessage())
    assert "pp_source=curve" in line, line


async def test_the_arriving_turn_prices_at_the_prompt_size_and_names_the_curve(
        stub_factory, ripple_factory):
    harness = await _curve_harness(stub_factory, ripple_factory)
    ripple = harness.ripple

    # The view is read at the arriving prompt's size: clamped below the curve,
    # exact on a measured point, saturated above the largest point.
    assert ripple.migration_view("m1", 1000).hosts["B"].pp_tps == 3041.9
    assert ripple.migration_view("m1", 7992).hosts["B"].pp_tps == 3688.6
    assert ripple.migration_view("m1", 135_000).hosts["B"].pp_tps == 4110.5
    assert ripple.migration_view("m1", 135_000).hosts["B"].pp_source == "curve"

    now = 1_000_000.0
    state = ThreadState(host="A", turns=3, created=now - 3600,
                        last_turn_at=now - 60, ttl_remaining_s=5000.0)
    decision = decide_migration(
        cfg=ripple.cfg, thread_state=state,
        fleet=ripple.migration_view("m1", 135_000),
        prompt_tokens=135_000, now_s=now)

    assert decision.moves, decision.reason
    assert decision.priced["pp_source"] == "curve"
    assert decision.priced["pp_rate"] == 4110.5
    assert decision.priced["cost_s"] == pytest.approx(32.84, abs=0.01)
    assert abs(decision.priced["cost_s"] - M5_135K_MEASURED_S) / M5_135K_MEASURED_S < 0.10
    assert "pp=curve" in _migration_note(decision)


def test_plan_rebind_prices_from_a_configured_curve_without_the_proxy():
    """The pure planner reads the same curve at the thread's prompt size."""
    m3 = decode_host("M3", curve=M3_CURVE, tg=43.5, pp=970.0)
    m5 = decode_host("M5", curve=M5_CURVE, tg=18.3, pp=3680.0)
    m5.cfg.pp_curves = {DECODE_MODEL: dict(M5_PP)}
    reg = registry_with(idle_thread("big", "M3", tokens=135_000))
    cfg = placement_cfg(safety_factor=0.1, min_gain_seconds=0.0,
                        assumed_completion_tokens=20_000)
    plan = plan_rebind(_FakeFleet([m3, m5]), cfg, reg)

    assert plan.moves, plan.reason
    assert plan.dst == "M5"
    assert plan.pp_source == "curve"
    assert plan.pp_rate == 4110.5
    assert plan.cost_seconds == pytest.approx(32.8, abs=0.05)


# ---------------------------------------------------------------------------
# 5. Admin API: POST / GET / DELETE with pp_curve
# ---------------------------------------------------------------------------
def _fleet(stub_factory):
    a = stub_factory(models=[stub_model_loaded("m1")])
    b = stub_factory(models=[stub_model_loaded("m1")])
    return [
        host_config("alpha", a.url, node_id=a.state.node_id, weight=3),
        host_config("beta", b.url, node_id=b.state.node_id, weight=2),
    ]


def _cfg(tmp_path, hosts):
    cfg = keyed_config(hosts, str(tmp_path / "keys.yaml"))
    from ripple.config import FleetConfig
    cfg.fleet = FleetConfig(file=str(tmp_path / "runtime.yaml"), persist=True)
    return cfg


async def test_admin_api_accepts_reports_and_clears_a_curve(
        stub_factory, ripple_factory, tmp_path):
    harness = await ripple_factory(_cfg(tmp_path, _fleet(stub_factory)))
    curve_json = {str(k): v for k, v in M5_PP.items()}

    resp = await harness.client.post(
        "/admin/nodes/alpha/load_keys", headers=ADMIN,
        json={"model": "m1", "pp_tps": 4543.0, "pp_curve": curve_json,
              "source": "calibration"})
    assert resp.status_code == 200, resp.text
    keys = resp.json()["calibrated"]
    assert keys["models"]["m1"]["pp_curve"]["alpha"] == curve_json
    assert keys["models"]["m1"]["pp"]["alpha"] == 4543.0
    assert keys["source"]["m1"]["pp_curve"]["alpha"] == "calibration"
    assert keys["source"]["m1"]["pp"]["alpha"] == "calibration"

    got = await harness.client.get("/admin/load_keys", headers=ADMIN)
    assert got.status_code == 200, got.text
    assert got.json()["keys"]["models"]["m1"]["pp_curve"]["alpha"] == curve_json
    assert got.json()["keys"]["source"]["m1"]["pp_curve"]["alpha"] == "calibration"

    health = await harness.healthz()
    assert health["threads"]["load_keys"]["models"]["m1"]["pp_curve"]["alpha"] == curve_json
    assert health["threads"]["load_keys"]["source"]["m1"]["pp_curve"]["alpha"] == "calibration"

    raw = yaml.safe_load((tmp_path / "runtime.yaml").read_text(encoding="utf-8"))
    block = raw["load_keys"]["alpha"]["models"]["m1"]
    assert block["pp_curve"] == curve_json
    assert block["source"]["pp_curve"] == "calibration"

    # Refusals: a curve requires a model, an unknown author and an empty curve
    # are 400 — never silently dropped.
    for body in ({"pp_curve": curve_json},
                 {"model": "m1", "pp_curve": curve_json, "source": "guess"},
                 {"model": "m1", "pp_curve": {}},
                 {"model": "m1", "pp_curve": {"0": 100.0}}):
        bad = await harness.client.post("/admin/nodes/alpha/load_keys",
                                        headers=ADMIN, json=body)
        assert bad.status_code == 400, (body, bad.text)

    # DELETE with model clears the curve beside the scalar rates.
    deleted = await harness.client.delete(
        "/admin/nodes/alpha/load_keys?model=m1", headers=ADMIN)
    assert deleted.status_code == 200, deleted.text
    assert "m1" not in deleted.json()["calibrated"]["models"]
    host = harness.ripple.cfg.host("alpha")
    assert harness.ripple.cfg.load_key_curve(host, "m1") is None
    assert harness.ripple.cfg.load_key_rate(host, "pp", "m1") is None
    raw = yaml.safe_load((tmp_path / "runtime.yaml").read_text(encoding="utf-8"))
    assert "m1" not in raw.get("load_keys", {}).get("alpha", {}).get("models", {})


# ---------------------------------------------------------------------------
# 6. Dashboard tooltip and i18n parity
# ---------------------------------------------------------------------------
def test_the_dashboard_tooltip_shows_the_curve_when_present(tmp_path):
    from tests.test_dashboard import (DEEPSEEK, _en, _pp_lines, _run_stub,
                                      _stub_fixture)

    data = _stub_fixture()
    keys = data["healthz"]["threads"]["load_keys"]
    keys["models"].setdefault(DEEPSEEK, {}).setdefault("pp_curve", {})[
        "alpha"] = {str(k): v for k, v in M5_PP.items()}
    run = _run_stub(tmp_path, data)

    lines = _pp_lines(run["parts"]["models"], DEEPSEEK, "alpha")
    assert _en()["models.pp_tip_curve"] in lines[0][0], lines[0][0]
    # A pair without a curve keeps its previous tooltip.
    other = _pp_lines(run["parts"]["models"], "GLM-5.2-oQ4", "alpha")
    assert _en()["models.pp_tip_curve"] not in other[0][0]


def test_the_curve_tooltip_id_is_in_every_catalog_with_en_de_translated():
    root = Path(__file__).resolve().parent.parent / "ripple" / "static" / "i18n"
    paths = sorted(root.glob("*.json"))
    assert len(paths) == 16
    en = json.loads((root / "en.json").read_text(encoding="utf-8"))
    de = json.loads((root / "de.json").read_text(encoding="utf-8"))
    assert "models.pp_tip_curve" in en and "models.pp_tip_curve" in de
    assert en["models.pp_tip_curve"] != de["models.pp_tip_curve"]
    assert "interpolat" in en["models.pp_tip_curve"]
    assert "interpoliert" in de["models.pp_tip_curve"]
    for path in paths:
        cat = json.loads(path.read_text(encoding="utf-8"))
        assert "models.pp_tip_curve" in cat, path.name
        if path.stem not in ("en", "de"):
            assert cat["models.pp_tip_curve"] != en["models.pp_tip_curve"], path.name
            assert cat["models.pp_tip_curve"].strip(), path.name


# ---------------------------------------------------------------------------
# 7. tools/prefill_bench.py --push against a local stub server
# ---------------------------------------------------------------------------
class _PushServer:
    def __init__(self, status: int = 200, body: bytes = b'{"ok": true}') -> None:
        self.status = status
        self.body = body
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("content-length") or 0)
                raw = self.rfile.read(length)
                outer.requests.append({
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": json.loads(raw.decode("utf-8") or "{}"),
                })
                self.send_response(outer.status)
                self.send_header("content-type", "application/json")
                self.end_headers()
                self.wfile.write(outer.body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def test_prefill_bench_push_posts_each_curve_and_fails_on_non_2xx(
        tmp_path, monkeypatch, capsys):
    import tools.prefill_bench as bench

    host = SimpleNamespace(name="alpha", backend="omlx",
                           addresses=["http://127.0.0.1:9"], api_key="")
    cfg = SimpleNamespace(enabled_hosts=lambda: [host],
                          auth=SimpleNamespace(admin_key="secret"))
    monkeypatch.setattr(bench, "load_config", lambda path: cfg)
    monkeypatch.setattr(bench, "RESULTS", tmp_path)

    async def fake_run_host(h, model, sizes, reps, dry):
        return {
            "host": h.name, "address": h.addresses[0], "model": model,
            "overhead_s": 0.1, "dry_run": dry,
            "sizes": [
                {"target_tokens": 2000, "prompt_tokens_median": 2059,
                 "pp_tps_median": 3041.9, "pp_tps_min": 3000.0,
                 "pp_tps_max": 3100.0, "valid_runs": 1},
                {"target_tokens": 8000, "prompt_tokens_median": 7992,
                 "pp_tps_median": 3688.6, "pp_tps_min": 3600.0,
                 "pp_tps_max": 3700.0, "valid_runs": 1},
            ],
        }

    monkeypatch.setattr(bench, "run_host", fake_run_host)
    args = argparse.Namespace(config="config.yaml", model=MODEL,
                              sizes=[2000, 8000], reps=1, host=None,
                              dry_run=False, push=None)

    with _PushServer() as server:
        args.push = server.url
        assert asyncio.run(bench.main_async(args)) == 0
        assert len(server.requests) == 1
        request = server.requests[0]
    assert request["path"] == "/admin/nodes/alpha/load_keys"
    assert request["headers"]["authorization"] == "Bearer secret"
    assert request["body"] == {
        "model": MODEL,
        "pp_curve": {"2059": 3041.9, "7992": 3688.6},
        "source": "calibration",
    }

    with _PushServer(status=500, body=b'{"error":{"message":"boom"}}') as bad:
        args.push = bad.url
        assert asyncio.run(bench.main_async(args)) != 0
    captured = capsys.readouterr()
    assert "HTTP 500" in captured.err and "boom" in captured.err
