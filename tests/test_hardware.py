"""What machine a node is (issue hw-card): chip, cores, memory and the load rate.

oMLX answers it on `GET /admin/api/device-info` (`chip_name`, `chip_variant`,
`memory_gb`, `gpu_cores`, `owner_hash`) and on `GET /v1/models/status`
(`load_seconds_per_gb_estimate`, the slope its own measurements produced). Both
are **new** probes, and that is the whole risk of the step: they ride on the
probe path, so a node that does not know them — an older oMLX without the admin
route, a foreign backend, a slow one — must lose a field and nothing else.

The properties measured here:

- a valid answer lands on the host and in `/healthz`, with the rate as GB/s
  (1 ÷ seconds per GB, one decimal);
- a 404, a 401 and a timeout leave the fields `None` and the host `healthy` —
  a missing figure about a machine is never a health verdict;
- the two extra requests do **not** run on every tick: once at start, then on
  their own slow interval;
- `owner_hash` travels in the payload (a hardware swap under an unchanged name
  is otherwise invisible) and is never on the page;
- two nodes with the same name keep their own hardware: the name is not an
  identity, the `node_id` is.
"""

from __future__ import annotations

import time

import pytest

from ripple.backends import Hardware
from ripple.config import PlacementConfig
from ripple.hosts import HARDWARE_REFRESH_SECONDS

from tests.support import (host_config, host_row, make_config, stub_model_loaded)

M5 = {"chip_name": "M5", "chip_variant": "Ultra", "memory_gb": 512,
      "gpu_cores": 80,
      "owner_hash": "f63b5ad7a571566bf73946f9f192a66925af4d4331d725a152aa8abfada30e30"}
M3 = {"chip_name": "M3", "chip_variant": "Ultra", "memory_gb": 512,
      "gpu_cores": 80,
      "owner_hash": "231f45882491b06776d01d82c1b9f0ae06232bb1b53d8551523fbec1d433c8ab"}


def _one(stub, **placement):
    return make_config(
        [host_config("A", stub.url, node_id=stub.state.node_id)],
        placement=PlacementConfig(**placement) if placement else None)


# ---------------------------------------------------------------------------
# 1. The valid answer
# ---------------------------------------------------------------------------
async def test_a_valid_device_info_lands_on_the_host_and_in_healthz(
        stub_factory, ripple_factory):
    """Chip, variant, cores, memory and the rate — read once, shown twice."""
    a = stub_factory(models=[stub_model_loaded("m1")])
    a.state.device_info = dict(M5)
    a.state.load_seconds_per_gb = 0.203          # the M5's measured slope
    harness = await ripple_factory(_one(a))
    host = harness.host("A")

    assert host.hardware is not None
    assert host.hardware.chip_name == "M5 Ultra"
    assert host.hardware.gpu_cores == 80
    assert host.hardware.memory_gb == 512
    # 1 / 0.203 = 4.926… → 4.9, one decimal as the card shows it.
    assert host.hardware.load_rate_gbs == 4.9

    row = host_row(await harness.healthz(), "A")["hardware"]
    assert row["chip"] == "M5"
    assert row["variant"] == "Ultra"
    assert row["chip_name"] == "M5 Ultra"
    assert row["gpu_cores"] == 80
    assert row["memory_gb"] == 512
    assert row["load_seconds_per_gb"] == pytest.approx(0.203)
    assert row["load_rate_gbs"] == 4.9
    assert row["owner_hash"] == M5["owner_hash"]


async def test_the_slower_node_reports_its_own_rate(stub_factory, ripple_factory):
    """The M3 measures 0.548 s/GB = 1.8 GB/s — a different machine, a different
    number, from the same two endpoints."""
    a = stub_factory(models=[stub_model_loaded("m1")])
    a.state.device_info = dict(M3)
    a.state.load_seconds_per_gb = 0.548
    harness = await ripple_factory(_one(a))

    assert harness.host("A").hardware.load_rate_gbs == 1.8
    assert host_row(await harness.healthz(), "A")["hardware"]["chip_name"] == "M3 Ultra"


async def test_the_hardware_probe_uses_the_nodes_own_admin_key(
        stub_factory, ripple_factory):
    """`/admin/api/device-info` takes the same Bearer key as `/v1/models`.

    A node that needs its key for the model list needs it here too; the probe
    must not fall back to an unauthenticated call that would read as 401.
    """
    a = stub_factory(models=[stub_model_loaded("m1")])
    cfg = make_config([host_config("A", a.url, node_id=a.state.node_id,
                                   api_key="omlx-admin-key")])
    harness = await ripple_factory(cfg)

    assert harness.host("A").hardware.chip_name == "M5 Ultra"
    assert set(a.state.device_info_auth) == {"Bearer omlx-admin-key"}


# ---------------------------------------------------------------------------
# 2. The failures: a field, never a verdict
# ---------------------------------------------------------------------------
async def test_an_older_omlx_without_the_route_leaves_every_field_empty(
        stub_factory, ripple_factory):
    """404 on `/admin/api/device-info` is an older oMLX, not a broken node.

    The fields stay `None` — the page prints `—` — and the host is as healthy as
    it was before the probe existed.
    """
    a = stub_factory(models=[stub_model_loaded("m1")])
    a.state.device_info = None                   # the route does not exist
    harness = await ripple_factory(_one(a))
    host = harness.host("A")

    assert host.status == "healthy"
    assert host.healthy is True
    assert host.hardware is None

    row = host_row(await harness.healthz(), "A")
    assert row["healthy"] is True
    assert row["hardware"] == {"chip": None, "variant": None, "chip_name": None,
                               "gpu_cores": None, "memory_gb": None,
                               "load_seconds_per_gb": None,
                               "load_rate_gbs": None, "owner_hash": None,
                               "cache": None}


async def test_a_timeout_leaves_the_fields_empty_and_the_host_healthy(
        stub_factory, ripple_factory, monkeypatch):
    """A node that does not answer the hardware question in time loses a field.

    The read budget is short on purpose (`HARDWARE_TIMEOUT_SECONDS`); the point
    measured here is that exceeding it costs the *field* and not the node.
    """
    from ripple import backends
    monkeypatch.setattr(backends, "HARDWARE_TIMEOUT_SECONDS", 0.05)
    a = stub_factory(models=[stub_model_loaded("m1")])
    a.state.device_info_delay = 0.5
    harness = await ripple_factory(_one(a))
    host = harness.host("A")

    assert host.hardware is None
    assert host.status == "healthy" and host.healthy is True
    assert host_row(await harness.healthz(), "A")["hardware"]["chip_name"] is None


async def test_a_refused_admin_key_is_a_missing_field_too(stub_factory, ripple_factory):
    """401 is what a node without the right admin key says — still no verdict."""
    a = stub_factory(models=[stub_model_loaded("m1")])
    a.state.device_info_status = 401
    harness = await ripple_factory(_one(a))
    host = harness.host("A")

    assert host.hardware is None
    assert host.status == "healthy"


async def test_a_node_without_a_slope_keeps_the_chip_and_loses_the_rate(
        stub_factory, ripple_factory):
    """`/v1/models/status` without `load_seconds_per_gb_estimate` is a version
    that does not measure it: the machine is known, the rate is not."""
    a = stub_factory(models=[stub_model_loaded("m1")])
    a.state.device_info = dict(M5)
    a.state.load_seconds_per_gb = None
    harness = await ripple_factory(_one(a))

    hardware = harness.host("A").hardware
    assert hardware.chip_name == "M5 Ultra"
    assert hardware.load_seconds_per_gb is None
    assert hardware.load_rate_gbs is None
    row = host_row(await harness.healthz(), "A")["hardware"]
    assert row["load_rate_gbs"] is None and row["chip_name"] == "M5 Ultra"


# ---------------------------------------------------------------------------
# 3. Not on every tick
# ---------------------------------------------------------------------------
async def test_the_hardware_is_read_once_and_then_on_its_interval(
        stub_factory, ripple_factory):
    """Two extra requests per node, not two per probe.

    The start reads it (`_relearn`), a steady tick does not, and after
    `HARDWARE_REFRESH_SECONDS` it is read again — the interval exists for a node
    that was unreachable at start and for a machine swapped under a name that
    stayed the same.
    """
    a = stub_factory(models=[stub_model_loaded("m1")])
    harness = await ripple_factory(_one(a))
    host = harness.host("A")
    assert a.state.count("device_info") == 1

    await host.refresh()
    await host.refresh()
    assert a.state.count("device_info") == 1     # a steady node is not re-asked

    host.hardware_at = time.time() - HARDWARE_REFRESH_SECONDS - 1
    await host.refresh()
    assert a.state.count("device_info") == 2

    # A failed read counts as an ask: a node without the route must not be
    # re-asked on every tick either.
    a.state.device_info = None
    host.hardware_at = time.time() - HARDWARE_REFRESH_SECONDS - 1
    await host.refresh()
    assert a.state.count("device_info") == 3
    await host.refresh()
    assert a.state.count("device_info") == 3


async def test_a_hardware_swap_under_the_same_name_is_logged(
        stub_factory, ripple_factory, caplog):
    """`owner_hash` is the only trace a swapped machine leaves.

    Both machines are called `MacStudio-von-the operator.local` at the OS level, so
    the chip and the owner hash are what says "this is not the same Mac any
    more". One warning line, both hashes shortened.
    """
    import logging

    a = stub_factory(models=[stub_model_loaded("m1")])
    a.state.device_info = dict(M5)
    harness = await ripple_factory(_one(a))
    host = harness.host("A")

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="ripple.hosts"):
        a.state.device_info = dict(M3)
        host.hardware_at = time.time() - HARDWARE_REFRESH_SECONDS - 1
        await host.refresh()

    assert any("hardware_swapped" in record.getMessage() for record in caplog.records)
    assert host.hardware.owner_hash == M3["owner_hash"]


# ---------------------------------------------------------------------------
# 4. The name is not an identity
# ---------------------------------------------------------------------------
async def test_two_nodes_with_one_name_keep_their_own_hardware(
        stub_factory, ripple_factory):
    """`/healthz → hosts[]` is a list, not a map keyed by name.

    RIPPLE's own `config.yaml` refuses two hosts with one name, but the payload
    must not be able to merge them if it ever carries two: each row keeps its own
    `node_id` and its own `hardware`.
    """
    a = stub_factory(models=[stub_model_loaded("m1")])
    b = stub_factory(models=[stub_model_loaded("m1")])
    a.state.device_info = dict(M5)
    a.state.load_seconds_per_gb = 0.203
    b.state.device_info = dict(M3)
    b.state.load_seconds_per_gb = 0.548
    cfg = make_config([
        host_config("MacStudio", a.url, node_id=a.state.node_id),
        host_config("MacStudio", b.url, node_id=b.state.node_id),
    ])
    harness = await ripple_factory(cfg)

    rows = [row for row in (await harness.healthz())["hosts"] if row["name"] == "MacStudio"]
    assert len(rows) == 2
    assert {row["node_id"] for row in rows} == {a.state.node_id, b.state.node_id}
    by_id = {row["node_id"]: row["hardware"] for row in rows}
    assert by_id[a.state.node_id]["chip_name"] == "M5 Ultra"
    assert by_id[a.state.node_id]["load_rate_gbs"] == 4.9
    assert by_id[b.state.node_id]["chip_name"] == "M3 Ultra"
    assert by_id[b.state.node_id]["load_rate_gbs"] == 1.8
    # and neither inherited the other's owner
    assert by_id[a.state.node_id]["owner_hash"] == M5["owner_hash"]
    assert by_id[b.state.node_id]["owner_hash"] == M3["owner_hash"]


# ---------------------------------------------------------------------------
# 5. The arithmetic, on its own
# ---------------------------------------------------------------------------
def test_the_rate_is_one_over_the_slope_and_a_zero_slope_is_no_measurement():
    """`1 / 0` is not "infinitely fast", it is "the node did not measure"."""
    assert Hardware(load_seconds_per_gb=0.203).load_rate_gbs == 4.9
    assert Hardware(load_seconds_per_gb=0.548).load_rate_gbs == 1.8
    assert Hardware(load_seconds_per_gb=0.0).load_rate_gbs is None
    assert Hardware(load_seconds_per_gb=-1.0).load_rate_gbs is None
    assert Hardware().load_rate_gbs is None


def test_the_label_is_chip_and_variant_joined():
    """`M5` + `Ultra` reads as `M5 Ultra`; one of the two alone is what it is."""
    assert Hardware(chip="M5", variant="Ultra").chip_name == "M5 Ultra"
    assert Hardware(chip="M5").chip_name == "M5"
    assert Hardware(variant="Ultra").chip_name == "Ultra"
    assert Hardware().chip_name is None


def test_the_payload_shape_is_the_same_whether_the_node_answered_or_not():
    """A page is coded against the shape: same keys, `None` where unknown."""
    answered = Hardware(chip="M5", variant="Ultra", gpu_cores=80, memory_gb=512,
                        load_seconds_per_gb=0.203, owner_hash="ab").as_dict()
    silent = Hardware().as_dict()
    assert sorted(answered) == sorted(silent)
    assert all(value is None for value in silent.values())
