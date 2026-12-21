"""The frozen surface of docs/loading-state-contract.md (wave W0).

These tests do not exercise the loading state machine — that is W1. They pin the
seams the later waves build on: the config keys, oMLX's loading signals through
the stub and the backend, and the mounted (still unimplemented) admin endpoints.
A later wave that breaks one of these breaks the contract, not just a test.
"""

from __future__ import annotations

import httpx
import pytest

from ripple.backends import OmlxBackend
from ripple.config import ConfigError, load_config

from tests.support import (bearer, host_config, keyed_config, make_config,
                           StubModel, StubUpstream)


MINIMAL = """
hosts:
  - name: alpha
    addresses: ["http://127.0.0.1:8000"]
    node_id: 22222222-2222-4222-8222-222222222222
"""


def _write(tmp_path, text: str):
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    return path


# -- config surface ---------------------------------------------------------
def test_loading_config_defaults_are_the_documented_ones(tmp_path):
    cfg = load_config(_write(tmp_path, MINIMAL))
    ld = cfg.placement.loading
    assert ld.enabled is True
    assert ld.safety_factor == pytest.approx(1.3)
    assert ld.max_seconds == pytest.approx(900.0)
    assert ld.calibration_file == "~/.ripple/calibration.yaml"
    assert ld.samples == 3
    # 3 = 30 s at discovery.interval_seconds 10 (docs/loading-state.md §7)
    assert cfg.placement.flap_guard_failures == 3


def test_loading_config_is_read_from_the_file(tmp_path):
    cfg = load_config(_write(tmp_path, MINIMAL + """
placement:
  flap_guard_failures: 2
  loading:
    enabled: false
    safety_factor: 2.0
    max_seconds: 120
    calibration_file: /tmp/cal.yaml
    samples: 2
"""))
    ld = cfg.placement.loading
    assert ld.enabled is False
    assert ld.safety_factor == pytest.approx(2.0)
    assert ld.max_seconds == pytest.approx(120.0)
    assert ld.calibration_file == "/tmp/cal.yaml"
    assert ld.samples == 2
    assert cfg.placement.flap_guard_failures == 2


def test_flap_guard_failures_below_one_is_rejected(tmp_path):
    # 0 would mean "never down" — a host that is gone would stay in the pool for
    # ever. 1 is the documented way back to the old behaviour.
    with pytest.raises(ConfigError):
        load_config(_write(tmp_path, MINIMAL + """
placement:
  flap_guard_failures: 0
"""))


def test_loading_block_appears_in_the_effective_config(tmp_path):
    # /config and the dashboard's parameter table read Config.summary().
    cfg = load_config(_write(tmp_path, MINIMAL))
    summary = cfg.summary()
    assert summary["placement"]["flap_guard_failures"] == 3
    assert summary["placement"]["loading"]["max_seconds"] == pytest.approx(900.0)


# -- oMLX loading signals ---------------------------------------------------
async def test_backend_parses_the_loading_signals(stub_factory):
    stub = stub_factory(models=[StubModel(id="big", estimated_size=10**11)])
    state = stub.state
    state.start_load("big", started_at=1_700_000_000.0)

    async with httpx.AsyncClient() as client:
        backend = OmlxBackend(stub.url, client=client)
        residency = await backend.residency()

    assert residency is not None
    info = residency["big"]
    assert info.is_loading is True
    assert info.loading_started_at == pytest.approx(1_700_000_000.0)

    state.finish_load("big")
    async with httpx.AsyncClient() as client:
        residency = await (OmlxBackend(stub.url, client=client)).residency()
    assert residency is not None
    assert residency["big"].is_loading is False
    assert residency["big"].loaded is True
    assert residency["big"].loading_started_at is None


async def test_absent_loading_signals_stay_unknown_not_false(stub_factory):
    # A backend that does not report the field must not be read as "not
    # loading": that would end a running loading state on the first poll.
    stub = stub_factory(models=[StubModel(id="big", loaded=True)])
    async with httpx.AsyncClient() as client:
        residency = await (OmlxBackend(stub.url, client=client)).residency()
    assert residency is not None
    assert residency["big"].is_loading is None
    assert residency["big"].loading_started_at is None


async def test_a_profile_row_carries_its_source_model_id(stub_factory):
    """`source_model_id` arrives on a profile row and stays empty on an engine.

    oMLX emits the field only on a profile (`X:agent`), so the parsing must not
    infer it from the id's colon — a model legitimately named with one is still
    a real engine (issue #195).
    """
    stub = stub_factory(models=[
        StubModel(id="X", loaded=True, estimated_size=112 * 10**9),
        StubModel(id="X:agent", loaded=True, estimated_size=112 * 10**9,
                  source_model_id="X"),
    ])
    async with httpx.AsyncClient() as client:
        residency = await (OmlxBackend(stub.url, client=client)).residency()
    assert residency is not None
    assert residency["X:agent"].source_model_id == "X"
    assert residency["X"].source_model_id == ""


# -- cluster facts (issue #194) ---------------------------------------------
DEPLOYMENT = {
    "deployment_id": "dep-194",
    "world_size": 2,
    "tensor_parallel_size": 2,
    "pipeline_stages": 1,
    "strategy": "tensor_parallel",
    "backend": "mlx",
    "target_context_tokens": 131072,
    "profile": "cluster",
}


async def test_a_coordinator_carries_the_cluster_facts(stub_factory):
    """`distributed: true` means *this node is the coordinator*.

    The deployment record lives only on rank 0, so the flag is the only thing
    that tells a coordinator from a worker. The `cluster` dict is oMLX's own
    vocabulary and must arrive untouched — a renamed key would no longer be
    what the node said (issue #194).
    """
    stub = stub_factory(models=[
        StubModel(id="big", loaded=True, distributed=True, cluster=DEPLOYMENT),
    ])
    async with httpx.AsyncClient() as client:
        residency = await (OmlxBackend(stub.url, client=client)).residency()

    assert residency is not None
    info = residency["big"]
    assert info.distributed is True
    assert info.cluster is not None
    assert info.cluster["deployment_id"] == "dep-194"
    assert info.cluster == DEPLOYMENT


async def test_a_row_without_cluster_facts_reads_as_false_and_none(stub_factory):
    """A node outside a deployment omits both keys — that is false, not unknown.

    Measured 25.11.2026 on oMLX 0.8.3: a plain node answers neither field. The
    parse must not invent a cluster or read a missing flag as true.
    """
    stub = stub_factory(models=[StubModel(id="plain", loaded=True)])
    async with httpx.AsyncClient() as client:
        residency = await (OmlxBackend(stub.url, client=client)).residency()

    assert residency is not None
    info = residency["plain"]
    assert info.distributed is False
    assert info.cluster is None


# -- resident size and offload metadata (issue #318) ------------------------
async def test_the_status_parses_resident_estimated_size(stub_factory):
    """`/v1/models/status` carries the runtime plan beside `estimated_size`.

    A loaded model reports its planned resident bytes; an older oMLX omits the
    field, and the parse must leave it None rather than defaulting to 0.
    """
    stub = stub_factory(models=[
        StubModel(id="whale", loaded=True, estimated_size=187 * 10**9,
                  resident_estimated_size=79 * 10**9),
        StubModel(id="cold", loaded=False, estimated_size=100 * 10**9),
    ])
    async with httpx.AsyncClient() as client:
        residency = await (OmlxBackend(stub.url, client=client)).residency()

    assert residency is not None
    assert residency["whale"].resident_estimated_size == 79 * 10**9
    assert residency["cold"].resident_estimated_size is None


async def test_the_admin_list_parses_the_offload_fields_and_settings(stub_factory):
    """`/admin/api/models` → `OffloadInfo`: table bytes, flags and settings.

    The payload shape is the one measured on the live M5 (oMLX 0.8.6rc2,
    2026-12-21): the v41 table publishes resident/mmap bytes and forced;
    unrelated families carry false/0 flags on the same row.
    """
    stub = stub_factory(models=[StubModel(
        id="DeepSeek-V4.1-Flash", estimated_size=453_635_136_603, loaded=False,
        offload={
            "deepseek_v41_engram_ssd_offload_supported": True,
            "deepseek_v41_engram_ssd_offload_forced": True,
            "deepseek_v41_engram_resident_bytes": 453_635_136_603,
            "deepseek_v41_engram_mmap_bytes": 324_640_852_235,
            "qwen4_ple_ssd_offload_supported": False,
            "qwen4_ple_ssd_offload_forced": False,
            "qwen4_ple_resident_bytes": 0,
            "qwen4_ple_mmap_bytes": 0,
            "hy4_engram_ssd_offload_supported": False,
            "moe_expert_offload_supported": True,
            "moe_offload_allows_mtp": True,
            "settings": {
                "deepseek_v41_engram_ssd_offload": False,
                "qwen4_ple_ssd_offload": False,
                "hy4_engram_ssd_offload": False,
                "moe_expert_offload_enabled": True,
                "moe_expert_offload_resident_fraction": 0.25,
                "mtp_enabled": True,
            },
        })])
    async with httpx.AsyncClient() as client:
        metadata = await (OmlxBackend(stub.url, client=client)).offload_metadata()

    assert metadata is not None
    info = metadata["DeepSeek-V4.1-Flash"]
    assert info.present is True
    assert info.table_family == "deepseek_v41_engram"
    assert info.table_forced is True
    assert info.table_requested is False
    assert info.table_resident_bytes == 453_635_136_603
    assert info.table_mmap_bytes == 324_640_852_235
    assert info.hy4_engram_supported is False
    assert info.moe_expert_offload_supported is True
    assert info.moe_expert_offload_enabled is True
    assert info.moe_offload_allows_mtp is True
    assert info.moe_expert_offload_resident_fraction == pytest.approx(0.25)
    assert info.mtp_enabled is True


async def test_the_table_is_picked_by_the_supported_flag_not_the_model_id(stub_factory):
    """The name says v41, the supported flag says qwen4: the flag wins.

    oMLX publishes all `*_supported` keys on every row with false/0 for the
    unrelated families; choosing by `config_model_type` or the id's shape
    would attach the wrong table to a renamed model.
    """
    stub = stub_factory(models=[StubModel(
        id="DeepSeek-V4.1-Flash", estimated_size=119_329_058_679, loaded=False,
        offload={
            "deepseek_v41_engram_ssd_offload_supported": False,
            "qwen4_ple_ssd_offload_supported": True,
            "qwen4_ple_ssd_offload_forced": False,
            "qwen4_ple_resident_bytes": 119_329_058_679,
            "qwen4_ple_mmap_bytes": 76_320_095_300,
            "settings": {"qwen4_ple_ssd_offload": True},
        })])
    async with httpx.AsyncClient() as client:
        metadata = await (OmlxBackend(stub.url, client=client)).offload_metadata()

    assert metadata is not None
    info = metadata["DeepSeek-V4.1-Flash"]
    assert info.table_family == "qwen4_ple"
    assert info.table_requested is True
    assert info.table_resident_bytes == 119_329_058_679
    assert info.table_mmap_bytes == 76_320_095_300


async def test_missing_offload_fields_are_absent_not_unreadable(stub_factory):
    """A readable list without any offload key is an older oMLX (`absent`).

    `present=False` is the distinction the host needs: the list answered, it
    just carries no offload metadata. An unreadable list is `None` instead.
    """
    stub = stub_factory(models=[StubModel(id="old", loaded=True,
                                          estimated_size=10**9)])
    async with httpx.AsyncClient() as client:
        metadata = await (OmlxBackend(stub.url, client=client)).offload_metadata()

    assert metadata is not None
    assert metadata["old"].present is False
    assert metadata["old"].table_family is None


async def test_an_unreadable_admin_list_returns_none(stub_factory):
    """A 401 or 404 on `/admin/api/models` is no metadata, never an exception."""
    for status in (401, 404):
        stub = stub_factory(models=[StubModel(id="m", loaded=True)],
                            admin_models_status=status)
        async with httpx.AsyncClient() as client:
            metadata = await (OmlxBackend(stub.url, client=client)).offload_metadata()
        assert metadata is None


# -- admin surface ----------------------------------------------------------
async def test_calibration_endpoints_are_mounted_and_need_the_admin_key(
        ripple_factory, stub_factory, tmp_path):
    stub = stub_factory(models=[StubModel(id="m1", loaded=True, estimated_size=10**10)])
    cfg = keyed_config([host_config("alpha", stub.url, node_id="nid-1")],
                       str(tmp_path / "keys.yaml"))
    harness = await ripple_factory(cfg)

    for method, path in (("get", "/admin/nodes/alpha/calibration"),
                         ("post", "/admin/nodes/alpha/calibrate")):
        anonymous = await getattr(harness.client, method)(path)
        assert anonymous.status_code == 401, anonymous.text

        allowed = await getattr(harness.client, method)(
            path, headers=bearer("test-admin-key"))
        # The stub reports a different node_id than the config, so the host is
        # unresolvable: the GET still reports the curve in force (200), the POST
        # refuses (409) — never 404, the node exists in the config.
        expected = 200 if method == "get" else 409
        assert allowed.status_code == expected, allowed.text

    unknown = await harness.client.get("/admin/nodes/nope/calibration",
                                       headers=bearer("test-admin-key"))
    assert unknown.status_code == 404, unknown.text
