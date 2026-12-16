"""`placement.optimizer` (issue #80) and the routing policy the page may set (#78).

The optimizer scans the fleet on a timer, so it needs a schedule and a budget
of its own — separate from `placement.rebind`, which guards every single move a
request happens to trigger. A missing block is not an error: the defaults are
the documented behaviour, and an existing config file keeps loading unchanged.

The one value that is rejected rather than clamped is `interval_seconds: 0`:
"scan continuously" is a busy loop that prices every thread on every pass and
spends the hourly budget on churn, and a config file that asks for it has a
typo, not an intention.

Since #78 the same file's routing policy may also be set at the page, through
one dotted-path grammar and one overlay. The tests at the bottom of this file
are the contract of that: the allow-list, the path grammar, and — the point of
the issue — that a value the page refuses is refused with the loader's own
sentence, because it *is* the loader's own parser.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest
import yaml

from ripple.config import (EDITABLE_PATHS, FIELD_HELP, AuthConfig, ConfigError,
                           FleetOverlay, ProxyConfig, apply_overlay,
                           empty_env_warning, load_config, load_overlay,
                           policy_assign, policy_read, policy_refusal,
                           policy_target, policy_value, save_overlay)

from tests.support import (chat_body, closed_port, host_config, make_config, prompt_for,
                           stub_model_loaded)


def write_config(tmp_path: Path, *, placement: dict[str, Any] | None = None,
                 hosts: list[dict[str, Any]] | None = None,
                 affinity: dict[str, Any] | None = None,
                 defaults: dict[str, Any] | None = None,
                 dashboard: dict[str, Any] | None = None) -> Path:
    """A minimal, loadable configuration with machine state inside `tmp_path`."""
    plc: dict[str, Any] = {
        "loading": {"calibration_file": str(tmp_path / "calibration.yaml")},
        "maintenance_file": str(tmp_path / "maintenance.yaml"),
        "model_policy_file": str(tmp_path / "models.yaml"),
        # The measurement window (issue #281) — a test never reads the
        # operator's `~/.ripple/quiet.yaml`.
        "quiet_file": str(tmp_path / "quiet.yaml"),
    }
    plc.update(placement or {})
    data: dict[str, Any] = {
        "listen_host": "127.0.0.1",
        "listen_port": closed_port(),
        "log_level": "warning",
        "hosts": hosts or [{"name": "alpha", "addresses": ["http://127.0.0.1:8000"],
                            "weight": 1}],
        "discovery": {"interval_seconds": 3600.0, "timeout_seconds": 2.0},
        "placement": plc,
        "stats": {"file": str(tmp_path / "host_stats.json"), "persist": False},
        "auth": {"enabled": False, "keys_file": str(tmp_path / "keys.yaml")},
        # The overlay lives beside the config in the test's own directory
        # (issue #78): no test may read or write ~/.ripple/runtime.yaml.
        "fleet": {"file": str(tmp_path / "runtime.yaml")},
    }
    if affinity is not None:
        data["affinity"] = affinity
    if defaults is not None:
        data["defaults"] = defaults
    if dashboard is not None:
        data["dashboard"] = dashboard
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def config_with(tmp_path: Path, path: str, value: Any) -> Path:
    """A configuration file that carries `value` at the dotted `path`.

    The counterpart of `policy_value` for the "same message as start-up" test:
    the same value is put where `load_config` reads it and where the endpoint
    would receive it, and the two refusals must be the same sentence.
    """
    parts = path.split(".")
    if parts[0] == "hosts":
        host: dict[str, Any] = {"name": "alpha",
                                "addresses": ["http://127.0.0.1:8000"], "weight": 1}
        host[parts[-1]] = value
        return write_config(tmp_path, hosts=[host])
    if parts[0] == "affinity":
        return write_config(tmp_path, affinity={parts[-1]: value})
    if len(parts) == 3:
        return write_config(tmp_path, placement={parts[1]: {parts[2]: value}})
    return write_config(tmp_path, placement={parts[1]: value})


# ---------------------------------------------------------------------------
# 1. Defaults without the block
# ---------------------------------------------------------------------------
def test_the_block_is_optional_and_has_working_defaults(tmp_path):
    cfg = load_config(write_config(tmp_path))
    opt = cfg.placement.optimizer
    assert opt.enabled is True
    assert opt.interval_seconds == 30.0
    assert opt.max_moves_per_hour == 4


def test_an_empty_block_is_the_same_as_no_block(tmp_path):
    cfg = load_config(write_config(tmp_path, placement={"optimizer": {}}))
    opt = cfg.placement.optimizer
    assert (opt.enabled, opt.interval_seconds, opt.max_moves_per_hour) == (True, 30.0, 4)


def test_rebind_keeps_its_own_block_untouched(tmp_path):
    """The optimizer is a second block, not a rewrite of rebind."""
    cfg = load_config(write_config(tmp_path, placement={
        "rebind": {"enabled": False, "max_per_hour": 2},
        "optimizer": {"max_moves_per_hour": 9},
    }))
    assert cfg.placement.rebind.enabled is False
    assert cfg.placement.rebind.max_per_hour == 2
    assert cfg.placement.optimizer.max_moves_per_hour == 9


# ---------------------------------------------------------------------------
# `placement.max_tokens_default` (issue #212)
#
# A body that names no `max_tokens` used to leave the ceiling to the node, and
# oMLX reads a missing value as the model's whole context window — 262 144 on
# every request measured on 05.12.2026. The key is the proxy's own ceiling for
# such a request; 0 is the off switch.
# ---------------------------------------------------------------------------
def test_the_max_tokens_default_is_off_when_the_file_says_nothing(tmp_path):
    cfg = load_config(write_config(tmp_path))
    assert cfg.placement.max_tokens_default == 0


def test_a_configured_max_tokens_default_is_read_as_written(tmp_path):
    cfg = load_config(write_config(tmp_path, placement={"max_tokens_default": 4096}))
    assert cfg.placement.max_tokens_default == 4096


def test_a_max_tokens_default_of_zero_is_the_off_switch(tmp_path):
    cfg = load_config(write_config(tmp_path, placement={"max_tokens_default": 0}))
    assert cfg.placement.max_tokens_default == 0


def test_a_negative_max_tokens_default_is_refused(tmp_path):
    """0 is "no default"; a negative one is a typo, not a ceiling."""
    with pytest.raises(ConfigError, match="placement.max_tokens_default"):
        load_config(write_config(tmp_path, placement={"max_tokens_default": -1}))


# ---------------------------------------------------------------------------
# 2. Set values are read
# ---------------------------------------------------------------------------
def test_set_values_are_read(tmp_path):
    cfg = load_config(write_config(tmp_path, placement={
        "optimizer": {"enabled": False, "interval_seconds": 5.5,
                      "max_moves_per_hour": 0},
    }))
    opt = cfg.placement.optimizer
    assert opt.enabled is False
    assert opt.interval_seconds == 5.5
    # 0 is a legitimate budget: the optimizer is on, but may not move anything
    # (the state an operator wants while watching the reason log).
    assert opt.max_moves_per_hour == 0


def test_an_integer_interval_is_accepted_as_a_number(tmp_path):
    cfg = load_config(write_config(tmp_path, placement={
        "optimizer": {"interval_seconds": 60},
    }))
    assert cfg.placement.optimizer.interval_seconds == 60.0
    assert isinstance(cfg.placement.optimizer.interval_seconds, float)


# ---------------------------------------------------------------------------
# 3. Nonsense is rejected, with a message that names the field
# ---------------------------------------------------------------------------
def test_a_zero_interval_is_an_error(tmp_path):
    with pytest.raises(ConfigError) as err:
        load_config(write_config(tmp_path, placement={
            "optimizer": {"interval_seconds": 0},
        }))
    assert "placement.optimizer.interval_seconds" in str(err.value)
    assert "must be > 0" in str(err.value)


def test_a_negative_interval_is_an_error(tmp_path):
    with pytest.raises(ConfigError) as err:
        load_config(write_config(tmp_path, placement={
            "optimizer": {"interval_seconds": -5},
        }))
    assert "placement.optimizer.interval_seconds" in str(err.value)


def test_a_negative_budget_is_an_error(tmp_path):
    with pytest.raises(ConfigError) as err:
        load_config(write_config(tmp_path, placement={
            "optimizer": {"max_moves_per_hour": -1},
        }))
    assert "placement.optimizer.max_moves_per_hour" in str(err.value)


def test_a_non_numeric_interval_is_an_error(tmp_path):
    with pytest.raises(ConfigError) as err:
        load_config(write_config(tmp_path, placement={
            "optimizer": {"interval_seconds": "soon"},
        }))
    assert "placement.optimizer.interval_seconds" in str(err.value)
    assert "must be a number" in str(err.value)


def test_a_non_mapping_block_is_an_error(tmp_path):
    with pytest.raises(ConfigError) as err:
        load_config(write_config(tmp_path, placement={"optimizer": "on"}))
    assert "placement.optimizer must be a mapping" in str(err.value)


# ---------------------------------------------------------------------------
# 4. The routing policy the page may set (issue #78)
# ---------------------------------------------------------------------------
#: One valid value per editable path. The keys are the allow-list itself, so a
#: path added to `POLICY_EDITABLE` without a value here fails the test below.
VALID_VALUES: dict[str, Any] = {
    "hosts.*.weight": 2.5,
    "hosts.*.spill_threshold": 2,
    "hosts.*.prefer_resident": False,
    "hosts.*.memory_pressure": 0.7,
    "affinity.ttl_seconds": 900,
    "affinity.match_threshold": 0.8,
    "affinity.ephemeral_window_seconds": 30,
    "placement.rebind.enabled": False,
    "placement.rebind.max_per_hour": 6,
    "placement.rebind.safety_factor": 2.0,
    "placement.rebind.per_thread_cooldown_seconds": 120.0,
}


def test_the_allow_list_is_exactly_the_eleven_policy_paths():
    """The list is the contract: policy, never identity or transport.

    Eleven since #140: the two balance thresholds left it. The keys still
    parse, `placement.imbalance()` still measures with them and the table
    still shows the rows — but no placement is gated on the measure yet, so
    an input would promise a change no request can show.
    """
    assert len(EDITABLE_PATHS) == 11
    assert "placement.balance_abs_threshold" not in EDITABLE_PATHS
    assert "placement.balance_rel_threshold" not in EDITABLE_PATHS
    assert set(EDITABLE_PATHS) == set(VALID_VALUES)
    for path in EDITABLE_PATHS:
        assert path not in ("listen_port", "log_file", "log_level", "auth.admin_key")
        assert "api_key" not in path and "addresses" not in path


@pytest.mark.parametrize("pattern", EDITABLE_PATHS)
def test_every_editable_field_accepts_a_value_and_lands_in_the_right_place(
        tmp_path, pattern):
    cfg = load_config(write_config(tmp_path))
    path = pattern.replace("*", "alpha")
    value = VALID_VALUES[pattern]

    effective = policy_value(cfg, path, value)
    policy_assign(cfg, path, effective)

    assert policy_read(cfg, path) == value
    # …and it is the live object that changed, not a copy: the registry holds
    # `cfg.affinity` and every HostRuntime holds its HostConfig.
    if pattern.startswith("hosts."):
        assert getattr(cfg.host("alpha"), pattern.split(".")[-1]) == value
    elif pattern.startswith("affinity."):
        assert getattr(cfg.affinity, pattern.split(".")[-1]) == value


# A value the loader refuses, per field family. The point of the issue is that
# the page and the start-up log say the same thing, so the assertion is string
# equality with what `load_config` raises for the same value in the file.
REFUSED: list[tuple[str, Any]] = [
    ("hosts.alpha.weight", -1),
    # `spill_threshold` above `max_inflight` is no longer refused *here*: this
    # fixture declares no cap, and since issue omlx-limits the node's own
    # `scheduler.max_concurrent_requests` answers instead. The rule survives for a
    # declared cap and at the page, which holds the live cap — both halves are in
    # `tests/test_omlx_limits.py`.
    ("hosts.alpha.memory_pressure", 0.99),      # above the default hard_threshold
    ("hosts.alpha.memory_pressure", 0),         # off is null, never zero
    ("hosts.alpha.memory_pressure", -0.1),
    ("affinity.ttl_seconds", 0),
    ("affinity.match_threshold", 1.5),
    ("affinity.ephemeral_window_seconds", -1),
    ("placement.rebind.max_per_hour", -1),
    ("placement.rebind.safety_factor", -1),
    ("placement.rebind.per_thread_cooldown_seconds", -1),
    # The balance thresholds are not here any more (#140): the page has no
    # `policy_value` path to them, so there is no page sentence to compare.
]


@pytest.mark.parametrize("path,value", REFUSED)
def test_a_value_refused_at_startup_is_refused_with_the_same_message(
        tmp_path, path, value):
    cfg = load_config(write_config(tmp_path))
    with pytest.raises(ConfigError) as startup:
        load_config(config_with(tmp_path, path, value))
    with pytest.raises(ConfigError) as page:
        policy_value(cfg, path, value)
    assert str(page.value) == str(startup.value)


def test_a_boolean_field_wants_a_real_boolean(tmp_path):
    """`bool("false")` is true; the loader reads it that way and the page must not.

    A JSON body has `true`/`false` and nothing else, so a string is a mistake
    the page can see — accepting it would flip the value silently.
    """
    cfg = load_config(write_config(tmp_path))
    with pytest.raises(ConfigError) as err:
        policy_value(cfg, "hosts.alpha.prefer_resident", "false")
    assert "must be true or false" in str(err.value)
    assert policy_value(cfg, "hosts.alpha.prefer_resident", True) is True


@pytest.mark.parametrize("path", [
    "listen_port", "listen_host", "log_file", "log_level",
    "auth.admin_key", "auth.enabled",
    "hosts.alpha.api_key", "hosts.alpha.addresses", "hosts.alpha.node_id",
    "hosts.alpha.max_threads", "hosts.alpha.models",
    "affinity.header", "placement.binding_strategy", "placement.loader",
    # #140: the balance hysteresis left the page. `PATCH` on either path is
    # now the same 403 as on `listen_port`, with the loader's own sentence.
    "placement.balance_abs_threshold", "placement.balance_rel_threshold",
    "nonsense.path",
])
def test_a_path_outside_the_allow_list_is_refused_with_a_reason(path):
    """403, not 404: the field exists, it is simply not settable."""
    assert policy_target(path) is None
    reason = policy_refusal(path)
    assert path in reason
    assert "config.yaml" in reason or "restart" in reason or "admin/nodes" in reason


def test_a_balance_threshold_keeps_its_key_and_its_sentence_but_not_its_input(tmp_path):
    """#140: off the page, still in the file — and still explained.

    The measure is what #146 needs, so neither the key nor the sentence goes
    anywhere: only the input does. A refusal has to name the path, because
    the row is still in the table and the operator has to be told why it has
    no field.
    """
    cfg = load_config(write_config(tmp_path))
    for path in ("placement.balance_abs_threshold", "placement.balance_rel_threshold"):
        assert path not in EDITABLE_PATHS
        assert policy_target(path) is None
        assert policy_refusal(path) == (f"{path}: not a routing-policy value — "
                                        f"edit config.yaml and restart")
        assert path in FIELD_HELP
        # The sentence is the operator's, unchanged: both halves still say the
        # check is computed and gates no placement.
        assert ("gates no placement" in FIELD_HELP[path]
                or "moves nothing" in FIELD_HELP[path]), FIELD_HELP[path]
        with pytest.raises(ConfigError, match="not an editable configuration path"):
            policy_read(cfg, path)
    # …and the values themselves are still the loader's, unchanged.
    assert cfg.placement.balance_abs_threshold == 1.0
    assert cfg.placement.balance_rel_threshold == 1.5


def test_the_refusal_names_identity_and_transport_as_such():
    assert "credential" in policy_refusal("hosts.alpha.api_key")
    assert "identity" in policy_refusal("hosts.alpha.node_id")
    assert "start-up" in policy_refusal("listen_port")
    assert "orphan" in policy_refusal("affinity.header")


def test_a_policy_override_round_trips_through_the_file(tmp_path):
    """The acceptance case: set, written, read back, in force — file untouched."""
    path = write_config(tmp_path)
    before = path.read_bytes()
    cfg = load_config(path)
    overlay = FleetOverlay(path=tmp_path / "runtime.yaml")
    assert apply_overlay(cfg, overlay) == []
    assert cfg.overrides == {}
    assert cfg.baseline["affinity.ttl_seconds"] == 1800

    for dotted, value in (("affinity.ttl_seconds", 900),
                          ("placement.rebind.max_per_hour", 6),
                          ("hosts.alpha.weight", 2.0)):
        overlay.set_path(dotted, policy_value(cfg, dotted, value))
    save_overlay(overlay)

    raw = yaml.safe_load((tmp_path / "runtime.yaml").read_text(encoding="utf-8"))
    assert raw["policy"] == {"affinity": {"ttl_seconds": 900},
                             "placement": {"rebind": {"max_per_hour": 6}}}
    assert raw["hosts"]["overrides"] == {"alpha": {"weight": 2.0}}

    # A restart: the same file, a fresh Config, the overlay merged over it.
    fresh = load_config(path)
    assert apply_overlay(fresh, load_overlay(tmp_path / "runtime.yaml")) == []
    assert fresh.affinity.ttl_seconds == 900
    assert fresh.placement.rebind.max_per_hour == 6
    assert fresh.host("alpha").weight == 2.0
    assert fresh.overrides == {"affinity.ttl_seconds": 900,
                               "placement.rebind.max_per_hour": 6,
                               "hosts.alpha.weight": 2.0}
    assert path.read_bytes() == before


def test_a_dropped_override_falls_back_to_the_file(tmp_path):
    path = write_config(tmp_path)
    cfg = load_config(path)
    overlay = FleetOverlay(path=tmp_path / "runtime.yaml")
    apply_overlay(cfg, overlay)
    overlay.set_path("affinity.ttl_seconds", 900)
    overlay.set_path("placement.rebind.max_per_hour", 6)
    save_overlay(overlay)
    assert overlay.drop_path("affinity.ttl_seconds") is True
    save_overlay(overlay)

    raw = yaml.safe_load((tmp_path / "runtime.yaml").read_text(encoding="utf-8"))
    assert raw["policy"] == {"placement": {"rebind": {"max_per_hour": 6}}}

    fresh = load_config(path)
    apply_overlay(fresh, load_overlay(tmp_path / "runtime.yaml"))
    assert fresh.affinity.ttl_seconds == 1800          # the file's value
    assert fresh.placement.rebind.max_per_hour == 6
    assert "affinity.ttl_seconds" not in fresh.overrides


def test_an_overlay_value_the_loader_would_refuse_is_a_warning(tmp_path):
    """A hand-edited overlay must not half-apply a block the loader refuses."""
    cfg = load_config(write_config(tmp_path))
    overlay = FleetOverlay()
    overlay.policy = {"affinity": {"ttl_seconds": "soon"}}
    warnings = apply_overlay(cfg, overlay)
    assert any("affinity.ttl_seconds must be an integer" in w for w in warnings)
    assert cfg.affinity.ttl_seconds == 1800
    # The page must not claim a value that never landed.
    assert "affinity.ttl_seconds" not in cfg.overrides


def test_an_unknown_key_in_the_policy_block_is_a_warning(tmp_path, caplog):
    path = tmp_path / "runtime.yaml"
    path.write_text(yaml.safe_dump({"policy": {"affinity": {"ttl_seconds": 900,
                                                            "nonsense": 1}}}),
                    encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="ripple.config"):
        overlay = load_overlay(path)
    assert overlay.policy == {"affinity": {"ttl_seconds": 900}}
    assert any("overlay_unknown_key" in r.getMessage() for r in caplog.records)


def test_a_fleet_file_from_70_is_read_once_and_the_next_save_uses_runtime(
        tmp_path, caplog):
    """The rename is not a migration: one warning, the old file stays, the new
    name is written on the first save."""
    path = write_config(tmp_path)
    cfg = load_config(path)
    legacy = tmp_path / "fleet.yaml"
    legacy.write_text(yaml.safe_dump({
        "hosts": {"M5-beta": {"addresses": ["http://127.0.0.1:8001"]}},
        "overrides": {"alpha": {"weight": 3.0}},
    }), encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="ripple.config"):
        overlay = load_overlay(cfg.fleet.file)
    assert list(overlay.hosts) == ["M5-beta"]
    assert overlay.overrides == {"alpha": {"weight": 3.0}}
    assert sum("overlay_legacy_file" in r.getMessage() for r in caplog.records) == 1
    assert not (tmp_path / "runtime.yaml").exists()

    save_overlay(overlay)
    assert (tmp_path / "runtime.yaml").is_file()
    assert legacy.is_file()                     # read, never rewritten
    assert load_overlay(cfg.fleet.file).overrides == {"alpha": {"weight": 3.0}}


def test_the_config_view_says_what_is_editable_and_what_is_overridden(tmp_path):
    cfg = load_config(write_config(tmp_path))
    overlay = FleetOverlay()
    overlay.set_path("affinity.ttl_seconds", 900)
    apply_overlay(cfg, overlay)

    view = cfg.summary()
    assert view["overrides"] == {"affinity.ttl_seconds": 900}
    assert view["editable"] == list(EDITABLE_PATHS)
    assert "hosts.*.weight" in view["editable"]
    assert "listen_port" not in view["editable"]
    assert view["affinity"]["ttl_seconds"] == 900


def test_the_config_view_says_which_paths_may_be_null(tmp_path):
    """#204: `nullable` is the subset of `editable` whose type ends in `?`.

    Derived from the one allow-list, in the same `hosts.*.x` spelling, so the
    page has one pattern grammar and there is no second place to forget a path.
    """
    cfg = load_config(write_config(tmp_path))
    view = cfg.summary()
    assert view["nullable"] == ["hosts.*.memory_pressure"]
    assert set(view["nullable"]) <= set(view["editable"])
    assert view["editable"] == list(EDITABLE_PATHS)


def test_an_explicit_null_is_a_value_only_where_the_path_is_nullable(tmp_path):
    """`memory_pressure=None` is *off*; `weight=None` is the loader's refusal.

    #204 changes no write path: `policy_value` runs the loader's own parser over
    the block, and that parser already tells the two apart. Pinned here so a
    later "accept `null` everywhere" cannot slip in unnoticed.
    """
    cfg = load_config(write_config(tmp_path))
    assert policy_value(cfg, "hosts.alpha.memory_pressure", None) is None
    with pytest.raises(ConfigError) as err:
        policy_value(cfg, "hosts.alpha.weight", None)
    assert str(err.value) == "host alpha: weight must be a number, got None"


def test_an_explicit_off_survives_a_restart_and_is_not_no_override(tmp_path):
    """The overlay keeps `memory_pressure: null` as a value (#204).

    `null` written at the page is *off* and has to come back as off; "no
    override" is the absence of the path. The two must stay distinguishable,
    because only the path in `overrides` draws the reset control that undoes it.
    """
    path = write_config(tmp_path)
    cfg = load_config(path)
    overlay = FleetOverlay(path=tmp_path / "runtime.yaml")
    apply_overlay(cfg, overlay)
    assert overlay.paths() == {}

    dotted = "hosts.alpha.memory_pressure"
    overlay.set_path(dotted, policy_value(cfg, dotted, None))
    assert overlay.paths() == {dotted: None}
    save_overlay(overlay)

    raw = yaml.safe_load((tmp_path / "runtime.yaml").read_text(encoding="utf-8"))
    assert raw["hosts"]["overrides"] == {"alpha": {"memory_pressure": None}}

    fresh = load_config(path)
    assert apply_overlay(fresh, load_overlay(tmp_path / "runtime.yaml")) == []
    host = fresh.host("alpha")
    assert host is not None and host.memory_pressure is None
    assert dotted in fresh.overrides and fresh.overrides[dotted] is None
    # …and `/config` says so: the page reads the origin from this map.
    assert fresh.summary()["overrides"] == {dotted: None}


def test_a_disabled_host_has_no_share_of_new_threads(tmp_path):
    """`total_weight` counts the enabled hosts — the quotient must not pretend.

    A disabled node is skipped by the dispatcher (`placement` takes candidates
    from `enabled` hosts only), so `weight / total_weight` would print a share it
    can never receive: `3 → 60 %`, `2 → 40 %` and `1 → 20 %` add up to 120 %.
    The weight stays (it is the wish for the day the node comes back), the share
    is 0 — in the parameter table and in `/healthz` alike, both fed from here.
    """
    cfg = load_config(write_config(tmp_path, hosts=[
        {"name": "A", "addresses": ["http://127.0.0.1:8000"], "weight": 3},
        {"name": "B", "addresses": ["http://127.0.0.1:8001"], "weight": 2},
        {"name": "C", "addresses": ["http://127.0.0.1:8002"], "weight": 1,
         "enabled": False},
    ]))
    a, b, c = (cfg.host(name) for name in ("A", "B", "C"))
    assert a is not None and b is not None and c is not None
    assert cfg.target_share(a) == pytest.approx(0.6)
    assert cfg.target_share(b) == pytest.approx(0.4)
    assert cfg.target_share(c) == 0.0
    assert cfg.target_share(a) + cfg.target_share(b) == pytest.approx(1.0)
    # The table prints `hosts[].share` from the same expression.
    shares = {row["name"]: row["share"] for row in cfg.summary()["hosts"]}
    assert shares == {"A": 0.6, "B": 0.4, "C": 0.0}


# -- two load keys, derived from the measured rates --------------------------
#
# Measured 13.12.2026 directly at the backends, one after the other, without
# RIPPLE in between (raw data in the bench's `kalibrierung.json`):
#
#   embedding prefill, batch 16   M5 10 668 tok/s   M3 2 721 tok/s   3.92 : 1
#   embedding prefill, batch 64   M5  8 851         M3 2 836          3.12 : 1
#   chat prefill (7 786 tokens)   M5  7 240         M3 2 097          3.45 : 1
#   chat decode (128 tokens)      M5     51.2       M3    38.7        1.32 : 1
#
# The weights are 3 : 2 (60 / 40). Prefill-bound work belongs at 79.7 / 20.3
# and decode-bound work at 56.9 / 43.1 — one weight cannot be both, and the
# prefill rate moves with the batch size, which is why it is a measurement the
# router reads on every placement and not a constant of the start-up.

PP_M5, PP_M3 = 10_668.0, 2_721.0
TG_M5, TG_M3 = 51.2, 38.7
MODEL = "BGE-M3-embedding"


def _keyed_fleet(tmp_path: Path, *, pp=(PP_M5, PP_M3), tg=(TG_M5, TG_M3)):
    """Two hosts, 3 : 2, with the measured rates on `model_rates[MODEL]`."""
    cfg = load_config(write_config(tmp_path, hosts=[
        {"name": "alpha", "addresses": ["http://127.0.0.1:8000"], "weight": 3},
        {"name": "beta", "addresses": ["http://127.0.0.1:8001"], "weight": 2},
    ]))
    a, b = cfg.host("alpha"), cfg.host("beta")
    assert a is not None and b is not None
    for host, pp_rate, tg_rate in ((a, pp[0], tg[0]), (b, pp[1], tg[1])):
        rates = {}
        if pp_rate:
            rates["pp_tps"] = pp_rate
        if tg_rate:
            rates["tg_tps"] = tg_rate
        if rates:
            host.model_rates[MODEL] = rates
    return cfg, a, b


def test_the_prefill_key_is_the_measured_prefill_ratio(tmp_path):
    """`target_share(host, "pp", model)` = `pp_tps_i / Σ pp_tps`.

    10 668 / 13 389 = 0.7968 and 2 721 / 13 389 = 0.2032. The slot key is
    untouched: the weight still says 60 / 40, and it still decides where a
    thread goes.
    """
    cfg, a, b = _keyed_fleet(tmp_path)

    assert cfg.target_share(a, "pp", MODEL) == pytest.approx(0.797, abs=1e-3)
    assert cfg.target_share(b, "pp", MODEL) == pytest.approx(0.203, abs=1e-3)
    assert cfg.target_share(a, "pp", MODEL) + cfg.target_share(b, "pp", MODEL) == \
        pytest.approx(1.0)
    assert cfg.target_share(a) == pytest.approx(0.6)
    assert cfg.target_share(b) == pytest.approx(0.4)


def test_the_decode_key_is_the_measured_decode_ratio(tmp_path):
    """51.2 / 89.9 = 0.5695, 38.7 / 89.9 = 0.4305 — 1.32 : 1, not 1.5 : 1."""
    cfg, a, b = _keyed_fleet(tmp_path)

    assert cfg.target_share(a, "tg", MODEL) == pytest.approx(0.569, abs=1e-3)
    assert cfg.target_share(b, "tg", MODEL) == pytest.approx(0.431, abs=1e-3)
    assert cfg.target_share(a, "tg", MODEL) + cfg.target_share(b, "tg", MODEL) == \
        pytest.approx(1.0)


def test_without_a_calibration_every_currency_is_the_weight(tmp_path):
    """The regression guard: a file from before the keys behaves as it did.

    No rate anywhere means no key — and then `slots`, `pp` and `tg` must all
    answer the weight quotient, for every model, because that is the share the
    placement used before and the one it has to keep using.
    """
    cfg = load_config(write_config(tmp_path, hosts=[
        {"name": "A", "addresses": ["http://127.0.0.1:8000"], "weight": 3},
        {"name": "B", "addresses": ["http://127.0.0.1:8001"], "weight": 2},
    ]))
    a, b = cfg.host("A"), cfg.host("B")
    assert a is not None and b is not None

    for currency in ("slots", "pp", "tg"):
        assert cfg.target_share(a, currency, MODEL) == pytest.approx(0.6), currency
        assert cfg.target_share(b, currency, MODEL) == pytest.approx(0.4), currency
    # A share of *this model's* work needs the model: without one, `pp`/`tg`
    # must not pretend to have a number the fleet never measured.
    assert cfg.target_share(a, "pp") == pytest.approx(0.6)
    assert cfg.load_key_rates("pp", MODEL) is None


def test_one_unmeasured_node_keeps_its_weight_share(tmp_path):
    """No 100 % node, no division by zero — and the fresh node still gets work.

    With one node of two measured the calibrated one would take everything in
    an all-or-nothing rule; here it keeps 60 % (its weight) and the unmeasured
    node 40 %, i.e. exactly the weights. That is also the Henne-Ei answer: a
    node that gets no work is never measured, so it must not be starved.
    """
    cfg, a, b = _keyed_fleet(tmp_path, pp=(PP_M5, None))

    assert cfg.load_key_rates("pp", MODEL) == {"alpha": PP_M5}
    assert cfg.target_share(a, "pp", MODEL) == pytest.approx(0.6)
    assert cfg.target_share(b, "pp", MODEL) == pytest.approx(0.4)
    assert max(cfg.target_share(h, "pp", MODEL) for h in (a, b)) < 1.0
    # The other currency is untouched by that.
    assert cfg.target_share(a, "tg", MODEL) == pytest.approx(0.569, abs=1e-3)


def test_the_unmeasured_node_keeps_its_weight_share_of_three(tmp_path):
    """Three nodes, two measured: the third keeps `w/Σw`, the two share the rest.

    Weights 3 : 1 : 1 and rates 10 668 / 15 000 on the first two. The unmeasured
    node keeps 1/5; the measured ones divide the remaining 4/5 in their ratio
    (0.3479 : 0.4891 of the whole). Sum: 1.0 — the two rules are complements.
    """
    cfg = load_config(write_config(tmp_path, hosts=[
        {"name": "A", "addresses": ["http://127.0.0.1:8000"], "weight": 3},
        {"name": "B", "addresses": ["http://127.0.0.1:8001"], "weight": 1},
        {"name": "C", "addresses": ["http://127.0.0.1:8002"], "weight": 1},
    ]))
    a, b, c = (cfg.host(n) for n in "ABC")
    assert a is not None and b is not None and c is not None
    a.model_rates[MODEL] = {"pp_tps": PP_M5}
    b.model_rates[MODEL] = {"pp_tps": 15_000.0}

    shares = {h.name: cfg.target_share(h, "pp", MODEL) for h in (a, b, c)}
    assert shares["C"] == pytest.approx(0.2)                    # its weight
    assert shares["A"] == pytest.approx(0.8 * PP_M5 / (PP_M5 + 15_000))
    assert shares["B"] == pytest.approx(0.8 * 15_000 / (PP_M5 + 15_000))
    assert sum(shares.values()) == pytest.approx(1.0)


def test_a_model_rate_wins_over_its_nodes_rate(tmp_path):
    """The rates are per (node, model): another model's number must not leak.

    The node-level rate is what a file can declare by hand and what the rebind
    cost model prices with; the model's own entry is the more specific
    measurement. A model *without* an entry keeps the node's, which is what
    makes a single `pp_tps` per host still useful.
    """
    cfg, a, b = _keyed_fleet(tmp_path)
    a.pp_tps, b.pp_tps = 4_000.0, 4_000.0        # the node-level number: even
    a.model_rates["chat-model"] = {"pp_tps": 9_000.0}

    assert cfg.target_share(a, "pp", "chat-model") == pytest.approx(0.6923, abs=1e-3)
    # …and a model without its own entry falls back to the node's rate.
    assert cfg.target_share(a, "pp", "other-model") == pytest.approx(0.5)
    assert cfg.target_share(b, "pp", "other-model") == pytest.approx(0.5)


def test_the_rates_reach_the_placement_without_a_restart(tmp_path):
    """The share is computed on every call — nothing is frozen at start-up.

    An estimator replaces the numbers while RIPPLE runs; the next question must
    already answer with the new ratio. Here the first answer is the weight (no
    rate yet), the second the measured one.
    """
    cfg, a, b = _keyed_fleet(tmp_path, pp=(None, None))
    assert cfg.target_share(a, "pp", MODEL) == pytest.approx(0.6)

    a.model_rates[MODEL] = {"pp_tps": PP_M5}
    b.model_rates[MODEL] = {"pp_tps": PP_M3}
    assert cfg.target_share(a, "pp", MODEL) == pytest.approx(0.797, abs=1e-3)
    assert cfg.target_share(b, "pp", MODEL) == pytest.approx(0.203, abs=1e-3)


def test_a_host_out_of_the_split_stays_out_of_a_measured_key(tmp_path):
    """`weight: 0` is the operator's decision and a rate must not undo it."""
    cfg, a, b = _keyed_fleet(tmp_path)
    b.weight = 0.0
    b.model_rates[MODEL] = {"pp_tps": 99_999.0}

    assert cfg.target_share(b, "pp", MODEL) == 0.0
    assert cfg.target_share(a, "pp", MODEL) == pytest.approx(1.0)


def test_the_calibration_survives_the_overlay_and_a_page_click(tmp_path):
    """Written into `runtime.yaml` under `load_keys:`, read back on restart.

    The values are runtime measurements, so the overlay is where they live: a
    page click rewrites that whole file, and the calibration must still be in
    it afterwards (the block is part of `as_dict`). The per-model entry is one
    level deeper and round-trips the same way.
    """
    path = write_config(tmp_path, hosts=[
        {"name": "alpha", "addresses": ["http://127.0.0.1:8000"], "weight": 3},
        {"name": "beta", "addresses": ["http://127.0.0.1:8001"], "weight": 2},
    ])
    cfg = load_config(path)
    overlay = FleetOverlay(path=tmp_path / "runtime.yaml")
    apply_overlay(cfg, overlay)
    overlay.set_load_keys("alpha", pp_tps=79_152.0, tg_tps=50.9)
    overlay.set_load_keys("beta", pp_tps=35_220.0, tg_tps=41.2)
    overlay.set_load_keys("alpha", model=MODEL, pp_tps=PP_M5)
    overlay.set_load_keys("beta", model=MODEL, pp_tps=PP_M3)
    overlay.override("alpha", weight=2.5)           # a page click, same file
    save_overlay(overlay)

    raw = yaml.safe_load((tmp_path / "runtime.yaml").read_text(encoding="utf-8"))
    assert raw["load_keys"]["alpha"] == {"pp_tps": 79_152.0, "tg_tps": 50.9,
                                            "models": {MODEL: {"pp_tps": PP_M5}}}
    assert raw["load_keys"]["beta"]["pp_tps"] == 35_220.0

    fresh = load_config(path)
    assert apply_overlay(fresh, load_overlay(tmp_path / "runtime.yaml")) == []
    m5, m3 = fresh.host("alpha"), fresh.host("beta")
    assert m5 is not None and m3 is not None
    assert (m5.pp_tps, m5.tg_tps) == (79_152.0, 50.9)
    assert m5.model_rates[MODEL] == {"pp_tps": PP_M5}
    # The node-level keys give the fleet's 2.25 : 1 (the 24 h estimator numbers
    # of the operator), the model's own entry the bench's 3.92 : 1 — the two
    # levels stay distinguishable after a restart, and the model's wins.
    assert fresh.node_target_share(m5, "pp") == pytest.approx(0.692, abs=1e-3)
    assert fresh.target_share(m5, "pp", MODEL) == pytest.approx(0.797, abs=1e-3)


def test_a_load_key_for_an_unknown_host_is_a_warning_not_a_host(tmp_path):
    """A typo in `load_keys:` must not add a machine to the fleet."""
    path = write_config(tmp_path)
    cfg = load_config(path)
    overlay = FleetOverlay(path=tmp_path / "runtime.yaml")
    overlay.set_load_keys("typo-node", pp_tps=1234.0)

    warnings = apply_overlay(cfg, overlay)

    assert any("typo-node" in line for line in warnings), warnings
    assert cfg.host("typo-node") is None


def test_a_bad_rate_in_the_overlay_is_refused_not_clamped(tmp_path):
    """`pp_tps: 0` is not a slow node, it is not a rate — and says so."""
    path = write_config(tmp_path)
    cfg = load_config(path)
    overlay = load_overlay(tmp_path / "runtime.yaml")
    overlay.load_keys = {"alpha": {"pp_tps": 0.0}}

    warnings = apply_overlay(cfg, overlay)

    assert any("pp_tps" in line for line in warnings), warnings
    only = cfg.host("alpha")
    assert only is not None and only.pp_tps is None


def test_a_disabled_host_has_no_share_in_either_key(tmp_path):
    """A disabled node is skipped by the dispatcher; no key may promise it work."""
    cfg, a, b = _keyed_fleet(tmp_path)
    b.enabled = False

    assert cfg.target_share(b, "pp", MODEL) == 0.0
    assert cfg.target_share(b, "tg", MODEL) == 0.0
    assert cfg.target_share(a, "pp", MODEL) == pytest.approx(1.0)


# -- the sentence that travels with every field (issue #139) ----------------
#
# The parameter table shows a row per field and a reader who does not know the
# name; the sentence that explains it is part of the schema, not of the page,
# so a rename has to carry it along. These three tests are what makes that
# true: a value that is missing, empty or a restatement of its own path fails
# here, and a new entry in the allow-list without a sentence fails with it.

def _squash(text: str) -> str:
    """`hosts.*.spill_threshold` and `HOSTS * SPILL THRESHOLD` compare equal."""
    return text.lower().replace(".", "").replace("_", "")


def test_every_help_sentence_is_a_sentence(tmp_path):
    """Non-empty, at least 20 characters, and it ends in a full stop."""
    cfg = load_config(write_config(tmp_path))
    help_text = cfg.summary()["help"]

    assert help_text, "the parameter table has no help at all"
    assert help_text == FIELD_HELP, "summary() must ship the table, not a copy"
    for path, sentence in help_text.items():
        assert isinstance(sentence, str) and sentence.strip(), path
        assert sentence.endswith("."), f"{path}: no full stop"
        assert len(sentence) >= 20, f"{path}: too short to explain anything"


def test_every_editable_path_has_its_own_sentence():
    """The allow-list is the list; a new path without a sentence fails here."""
    for path in EDITABLE_PATHS:
        assert path in FIELD_HELP, f"{path} may be set at the page but is unexplained"
        assert FIELD_HELP[path].strip(), f"{path} has an empty sentence"


def test_no_sentence_just_repeats_its_path():
    """`spill_threshold.` is a name twice, not an explanation."""
    for path, sentence in FIELD_HELP.items():
        assert _squash(sentence) != _squash(path), f"{path}: the sentence is the path"
        assert len(_squash(sentence)) > len(_squash(path)), \
            f"{path}: the sentence says nothing beyond the name"


# -- a `${VAR}` that expands to nothing names itself (issue #153) ------------
#
# `api_key: ${OMLX_API_KEY}` started from a shell that does not export the
# variable used to load as the empty string, and the only trace was
# `401 Unauthorized` from every node — which reads as "RIPPLE lost my key".
# The loader now names the variable and the field it stood in, and the proxy
# still starts: a node without a key is a documented state, not a refusal.

def _with_api_key(tmp_path: Path, value: str) -> Path:
    """The minimal config, with `hosts[0].api_key` set to `value` verbatim."""
    path = write_config(tmp_path)
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["hosts"][0]["api_key"] = value
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_unset_variable_warns_once_naming_field_and_variable(tmp_path, monkeypatch):
    monkeypatch.delenv("UNSET_VAR_FOR_TEST", raising=False)
    cfg = load_config(_with_api_key(tmp_path, "${UNSET_VAR_FOR_TEST}"))

    hits = [w for w in cfg.warnings if "UNSET_VAR_FOR_TEST" in w]
    assert len(hits) == 1, cfg.warnings
    assert hits[0] == empty_env_warning("hosts[0].api_key", "UNSET_VAR_FOR_TEST")
    assert "hosts[0].api_key" in hits[0]
    assert cfg.empty_env == [("hosts[0].api_key", "UNSET_VAR_FOR_TEST")]
    # Still a warning: the config loaded and the host is there, key empty.
    assert cfg.hosts[0].api_key == ""


def test_set_variable_warns_about_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("SET_VAR_FOR_TEST", "sk-live-value")
    cfg = load_config(_with_api_key(tmp_path, "${SET_VAR_FOR_TEST}"))

    assert cfg.empty_env == []
    assert not [w for w in cfg.warnings if "SET_VAR_FOR_TEST" in w]
    assert cfg.hosts[0].api_key == "sk-live-value"
    # The sentence names the variable, never the value it holds.
    assert not any("sk-live-value" in w for w in cfg.warnings)


def test_variable_exported_empty_warns_too(tmp_path, monkeypatch):
    """`export OMLX_API_KEY=` is the same empty field as not exporting it."""
    monkeypatch.setenv("EMPTY_VAR_FOR_TEST", "")
    cfg = load_config(_with_api_key(tmp_path, "${EMPTY_VAR_FOR_TEST}"))

    assert cfg.empty_env == [("hosts[0].api_key", "EMPTY_VAR_FOR_TEST")]
    assert len([w for w in cfg.warnings if "EMPTY_VAR_FOR_TEST" in w]) == 1

# -- a credential may be a reference into a 0600 file (issue #179) ----------
def test_an_api_key_file_is_resolved_into_the_host(tmp_path):
    """`api_key_file: path#omlx.fleet` — the config names the place, not the key."""
    secrets = tmp_path / "secrets.yaml"
    secrets.write_text("omlx:\n  fleet: k-fleet\n  nodes:\n    alpha: k-own\n",
                       encoding="utf-8")
    hosts = [{"name": "alpha", "addresses": ["http://127.0.0.1:8000"],
              "weight": 1, "api_key_file": f"{secrets}#omlx.fleet"},
             {"name": "M3", "addresses": ["http://192.0.2.9:8000"],
              "weight": 1, "api_key_file": f"{secrets}#omlx.nodes.M3"}]
    cfg = load_config(write_config(tmp_path, hosts=hosts))

    assert cfg.hosts[0].api_key == "k-fleet"
    # a name that is not in the file: warning, empty key, no crash
    assert cfg.hosts[1].api_key == ""
    assert any("has no 'omlx.nodes.M3'" in w for w in cfg.warnings), cfg.warnings


def test_a_literal_key_wins_over_the_reference(tmp_path):
    """Older files keep loading exactly as before."""
    secrets = tmp_path / "secrets.yaml"
    secrets.write_text("omlx:\n  fleet: k-from-file\n", encoding="utf-8")
    hosts = [{"name": "alpha", "addresses": ["http://127.0.0.1:8000"],
              "weight": 1, "api_key": "k-literal",
              "api_key_file": f"{secrets}#omlx.fleet"}]
    cfg = load_config(write_config(tmp_path, hosts=hosts))

    assert cfg.hosts[0].api_key == "k-literal"


def test_a_reference_to_a_missing_file_is_a_warning_not_a_crash(tmp_path):
    hosts = [{"name": "alpha", "addresses": ["http://127.0.0.1:8000"],
              "weight": 1,
              "api_key_file": f"{tmp_path / 'nowhere.yaml'}#omlx.fleet"}]
    cfg = load_config(write_config(tmp_path, hosts=hosts))

    assert cfg.hosts[0].api_key == ""
    assert any("cannot read" in w and "nowhere.yaml" in w
               for w in cfg.warnings), cfg.warnings


def test_a_reference_without_a_key_name_says_how_it_is_written(tmp_path):
    secrets = tmp_path / "secrets.yaml"
    secrets.write_text("omlx:\n  fleet: k-fleet\n", encoding="utf-8")
    hosts = [{"name": "alpha", "addresses": ["http://127.0.0.1:8000"],
              "weight": 1, "api_key_file": str(secrets)}]
    cfg = load_config(write_config(tmp_path, hosts=hosts))

    assert cfg.hosts[0].api_key == ""
    assert any("file#section.key" in w for w in cfg.warnings), cfg.warnings

# -- a node added at the page is a host like any other (issue #182) ---------
def test_a_node_added_at_the_page_uses_the_fleet_key(tmp_path):
    """The overlay has no field for a key, and it must not have one: it is
    written by the API, not by `init`. A node added there answered 401 until
    someone put the key into a file that is not meant to carry credentials."""
    path = write_config(tmp_path, defaults={"api_key": "k-fleet"})
    cfg = load_config(path)
    overlay = FleetOverlay(path=tmp_path / "runtime.yaml")
    overlay.hosts["M3"] = {"name": "M3", "addresses": ["http://192.0.2.9:8000"],
                           "weight": 1}

    assert apply_overlay(cfg, overlay) == []
    assert cfg.host("M3").api_key == "k-fleet"
    assert cfg.host("alpha").api_key == "k-fleet"


def test_the_fleet_key_may_be_a_reference_into_the_secret_file(tmp_path):
    """The pair #179 + #182: `defaults.api_key_file` is what `init` writes, so
    the fleet key an overlay node inherits has to come through the reference."""
    secrets = tmp_path / "secrets.yaml"
    secrets.write_text("omlx:\n  fleet: k-from-file\n", encoding="utf-8")
    path = write_config(tmp_path, defaults={"api_key_file": f"{secrets}#omlx.fleet"})
    cfg = load_config(path)
    overlay = FleetOverlay(path=tmp_path / "runtime.yaml")
    overlay.hosts["M3"] = {"name": "M3", "addresses": ["http://192.0.2.9:8000"],
                           "weight": 1}

    assert apply_overlay(cfg, overlay) == []
    assert cfg.host("M3").api_key == "k-from-file"


def test_a_node_added_at_the_page_without_a_fleet_key_says_what_will_happen(tmp_path):
    """No fleet key at all is a read-limited fleet — documented, but the node
    that was just added must not fail silently."""
    cfg = load_config(write_config(tmp_path))
    overlay = FleetOverlay(path=tmp_path / "runtime.yaml")
    overlay.hosts["M3"] = {"name": "M3", "addresses": ["http://192.0.2.9:8000"],
                           "weight": 1}

    warnings = apply_overlay(cfg, overlay)
    assert any("401" in w and "M3" in w for w in warnings), warnings


def test_a_bare_ripple_reads_the_config_in_the_ripple_home(tmp_path, monkeypatch):
    """Issue #183: `ripple` without `--config` has to find what `init` wrote."""
    from ripple.config import default_config_path

    monkeypatch.setenv("HOME", str(tmp_path))
    assert default_config_path() == "config.yaml"      # nothing installed yet

    (tmp_path / ".ripple").mkdir()
    written = tmp_path / ".ripple" / "config.yaml"
    written.write_text("listen_port: 8010\n", encoding="utf-8")
    assert default_config_path() == str(written)


# -- the utility budget (issue #193, step 10) --------------------------------
#
# Utility traffic gets a second admission cap so a bulk ingest cannot hold every
# slot a conversation needs. The declaration is optional — absent means "follow
# max_inflight", which is what every existing file says by saying nothing — and
# a value above `max_inflight` is refused, because a budget larger than the
# machine's whole admission limit is a typo, not an intention.

def test_a_utility_budget_above_max_inflight_is_refused(tmp_path):
    """The cross-field rule, in the loader's own words, at both entry points.

    `host_from_block` is the page's parser and `load_config` the file's; they
    are the same function, so a node added at the page cannot be accepted with
    a budget the file would refuse.
    """
    over = [{"name": "alpha", "addresses": ["http://127.0.0.1:8000"],
             "max_inflight": 4, "max_inflight_utility": 5}]
    with pytest.raises(ConfigError,
                       match=r"max_inflight_utility \(5\) must not exceed max_inflight \(4\)"):
        load_config(write_config(tmp_path, hosts=over))

    from ripple.config import host_from_block
    with pytest.raises(ConfigError, match="must not exceed max_inflight"):
        host_from_block(dict(over[0]))

    # The boundary itself is legal: the utility class may use the whole cap.
    ok = write_config(tmp_path, hosts=[
        {"name": "alpha", "addresses": ["http://127.0.0.1:8000"],
         "max_inflight": 4, "max_inflight_utility": 4}])
    cfg = load_config(ok)
    assert cfg.hosts[0].max_inflight_utility == 4
    assert cfg.hosts[0].utility_budget == 4


def test_the_config_view_reports_the_utility_budget_in_effect(tmp_path):
    """`/config → hosts[].max_inflight_utility` is a number, never null.

    `null` in the file means "follow max_inflight"; the operator reads what is
    enforced, so the view resolves the fallback instead of shipping the
    declaration. A configured value is reported as itself.
    """
    declared = load_config(write_config(tmp_path, hosts=[
        {"name": "alpha", "addresses": ["http://127.0.0.1:8000"],
         "max_inflight": 6, "max_inflight_utility": 2}]))
    assert declared.summary()["hosts"][0]["max_inflight_utility"] == 2

    following = load_config(write_config(tmp_path, hosts=[
        {"name": "alpha", "addresses": ["http://127.0.0.1:8000"],
         "max_inflight": 6}]))
    assert following.hosts[0].max_inflight_utility is None
    assert following.summary()["hosts"][0]["max_inflight_utility"] == 6

    # Restart-bound like the cap it belongs to: the page may not PATCH it.
    from ripple.config import policy_refusal
    refusal = policy_refusal("hosts.alpha.max_inflight_utility")
    assert refusal and "restart" in refusal


# -- a cluster host, and a key the parser does not know (issue #194, step 2) --
#
# One model sharded over two Macs is one logical node, so a host may declare
# `cluster: true` and name the node_id each of its members answers with. That
# declaration only works if the parser can tell a key it understood from a key
# it dropped: before this step `_parse_host` merged `defaults:` over the block
# and read what it knew, so `cluster:` (and any typo) was accepted and ignored —
# the file said one thing and the process did another.

def test_an_unknown_key_on_a_host_names_host_and_key(tmp_path):
    """A declaration that is not understood must not be a quiet no-op."""
    typo = [{"name": "alpha", "addresses": ["http://127.0.0.1:8000"],
             "wieght": 2}]
    with pytest.raises(ConfigError, match=r"host alpha: unknown key 'wieght'") as exc:
        load_config(write_config(tmp_path, hosts=typo))
    # The allowed keys are listed, sorted, so the operator can find the right
    # spelling without reading the source.
    message = str(exc.value)
    assert "allowed keys:" in message
    assert "addresses, api_key, api_key_file, backend, cluster" in message


def test_the_same_typo_in_defaults_is_refused(tmp_path):
    """`defaults:` is merged into every host, so it is a host key too."""
    with pytest.raises(ConfigError,
                       match=r"host alpha: unknown key 'prefer_resident_'"):
        load_config(write_config(tmp_path, defaults={"prefer_resident_": True}))


def test_a_cluster_with_one_address_is_refused(tmp_path):
    one = [{"name": "willendorf", "cluster": True, "node_id": "coord",
            "addresses": ["http://127.0.0.1:8000"]}]
    with pytest.raises(ConfigError, match=r"host willendorf: cluster: true needs "
                                         r"at least two addresses"):
        load_config(write_config(tmp_path, hosts=one))


def test_a_cluster_without_a_named_coordinator_is_refused(tmp_path):
    """The member that serves the model has to be identifiable."""
    unnamed = [{"name": "willendorf", "cluster": True,
                "addresses": ["http://127.0.0.1:8000", "http://192.0.2.9:8000"]}]
    with pytest.raises(ConfigError, match=r"host willendorf: cluster: true needs a node_id"):
        load_config(write_config(tmp_path, hosts=unnamed))


def test_the_mapping_form_normalizes_into_addresses_and_member_ids(tmp_path):
    """`{address, node_id}` per entry is the declared membership."""
    declared = [{
        "name": "willendorf", "cluster": True,
        "addresses": [
            {"address": "http://127.0.0.1:8000/", "node_id": "coord"},
            {"address": "http://192.0.2.9:8000", "node_id": "worker"},
        ],
    }]
    host = load_config(write_config(tmp_path, hosts=declared)).hosts[0]
    # Order kept, trailing slash stripped, ids keyed by the normalized address.
    assert host.addresses == ["http://127.0.0.1:8000", "http://192.0.2.9:8000"]
    assert host.member_ids == {"http://127.0.0.1:8000": "coord",
                               "http://192.0.2.9:8000": "worker"}
    assert host.cluster is True
    # The coordinator is the first member, so it is also the host's identity.
    assert host.node_id == "coord"


def test_a_per_address_id_without_cluster_is_refused(tmp_path):
    """On one machine a second node_id is a claim nothing reads."""
    single = [{"name": "alpha", "node_id": "a",
               "addresses": [{"address": "http://127.0.0.1:8000", "node_id": "a"}]}]
    with pytest.raises(ConfigError, match=r"host alpha: a per-address node_id "
                                         r"needs cluster: true"):
        load_config(write_config(tmp_path, hosts=single))

    ids_only = [{"name": "alpha", "node_id": "a",
                 "addresses": ["http://127.0.0.1:8000"],
                 "member_ids": {"http://127.0.0.1:8000": "a"}}]
    with pytest.raises(ConfigError, match="needs cluster: true"):
        load_config(write_config(tmp_path, hosts=ids_only))


def test_a_duplicate_address_is_refused(tmp_path):
    """Two spellings of one machine would count as two cluster members."""
    twice = [{"name": "willendorf", "cluster": True, "node_id": "coord",
              "addresses": ["http://127.0.0.1:8000", "http://127.0.0.1:8000/"]}]
    with pytest.raises(ConfigError, match=r"host willendorf: duplicate address "
                                         r"'http://127.0.0.1:8000'"):
        load_config(write_config(tmp_path, hosts=twice))


def test_an_existing_config_parses_unchanged(tmp_path):
    """Every file written before this step still describes a plain host."""
    cfg = load_config(write_config(tmp_path))
    host = cfg.hosts[0]
    assert host.cluster is False
    assert host.member_ids == {}
    assert host.addresses == ["http://127.0.0.1:8000"]


def test_host_from_block_enforces_the_same_rules(tmp_path):
    """The page's parser is the file's parser, so the refusals are the same."""
    from ripple.config import host_from_block

    with pytest.raises(ConfigError, match=r"host willendorf: unknown key 'members'"):
        host_from_block({"name": "willendorf", "cluster": True,
                         "addresses": ["http://127.0.0.1:8000",
                                       "http://192.0.2.9:8000"],
                         "members": []})
    with pytest.raises(ConfigError, match="needs at least two addresses"):
        host_from_block({"name": "willendorf", "cluster": True, "node_id": "coord",
                         "addresses": ["http://127.0.0.1:8000"]})
    with pytest.raises(ConfigError, match="needs a node_id"):
        host_from_block({"name": "willendorf", "cluster": True,
                         "addresses": ["http://127.0.0.1:8000",
                                       "http://192.0.2.9:8000"]})
    with pytest.raises(ConfigError, match="needs cluster: true"):
        host_from_block({"name": "alpha", "node_id": "a",
                         "addresses": [{"address": "http://127.0.0.1:8000",
                                        "node_id": "b"}]})
    # And the valid block lands where the loader would put it.
    ok = host_from_block({"name": "willendorf", "cluster": True,
                          "addresses": [{"address": "http://127.0.0.1:8000",
                                         "node_id": "coord"},
                                        {"address": "http://192.0.2.9:8000",
                                         "node_id": "worker"}]})
    assert ok.cluster is True
    assert ok.member_ids["http://192.0.2.9:8000"] == "worker"
    assert ok.node_id == "coord"


# -- the dashboard's own switch (issue #202) --------------------------------
# `dashboard.utility_share` decides the currency of a utility model's
# distribution block. It is not a routing value: absent means `requests` — the
# block every existing file shows — and anything else is refused at load the
# way an unknown `cluster:` is. A switch silently ignored would leave the
# operator reading a number in a currency he did not choose.

def test_utility_share_defaults_to_requests(tmp_path):
    """No block, no change: the file written before #202 keeps its block."""
    cfg = load_config(write_config(tmp_path))
    assert cfg.dashboard.utility_share == "requests"
    assert cfg.summary()["dashboard"] == {"utility_share": "requests"}


def test_utility_share_work_is_accepted_and_reaches_the_page(tmp_path):
    """`work` loads, and `/config` — which is `Config.summary()` — carries it."""
    cfg = load_config(write_config(tmp_path, dashboard={"utility_share": "work"}))
    assert cfg.dashboard.utility_share == "work"
    assert cfg.summary()["dashboard"] == {"utility_share": "work"}


def test_an_unknown_utility_share_is_refused_naming_the_file(tmp_path):
    """A value outside the two is a typo, not a third currency.

    The message names the file: with more than one config on a machine,
    "which file?" is the first question the operator has.
    """
    path = write_config(tmp_path, dashboard={"utility_share": "tokens"})
    with pytest.raises(ConfigError) as exc:
        load_config(path)
    message = str(exc.value)
    assert "dashboard.utility_share must be 'requests' or 'work'" in message
    assert "got 'tokens'" in message
    assert str(path) in message


@pytest.mark.parametrize("value", [None, 1, True, ["work"], {"k": "work"}])
def test_a_non_string_utility_share_is_refused(tmp_path, value):
    """`bool("false")`-style traps do not apply: only the two words are values."""
    path = write_config(tmp_path, dashboard={"utility_share": value})
    with pytest.raises(ConfigError, match=r"dashboard\.utility_share must be"):
        load_config(path)


def test_a_dashboard_block_that_is_not_a_mapping_is_refused(tmp_path):
    path = write_config(tmp_path)
    path.write_text(path.read_text(encoding="utf-8") + "dashboard:\n  - work\n",
                    encoding="utf-8")
    with pytest.raises(ConfigError, match=r"'dashboard' must be a mapping"):
        load_config(path)


# -- memory pressure is a preference (GitHub #55, internal #203) -------------
# The eviction guard is a veto: it refuses a cold load that would cross
# `hard_threshold × ceiling`, and between "fits" and "nearly full" the preferred
# node keeps accepting new bytes. `hosts[].memory_pressure` is the optional
# share from which a host stops *attracting* new bytes — off by default, so
# every file written before it behaves exactly as before.
#
# Two things are easy to get wrong and are pinned here: `null` means off (not
# zero), and a value above `hard_threshold` is refused instead of being read by
# nothing (the #140 class of knob).

def _pressure_host(**extra: Any) -> dict[str, Any]:
    block: dict[str, Any] = {"name": "alpha",
                             "addresses": ["http://127.0.0.1:8000"], "weight": 1}
    block.update(extra)
    return block


def test_memory_pressure_is_off_by_default(tmp_path):
    """Absent, and an explicit `null`, both load as None — never as 0."""
    cfg = load_config(write_config(tmp_path))
    assert cfg.host("alpha").memory_pressure is None

    declared_null = load_config(write_config(
        tmp_path, hosts=[_pressure_host(memory_pressure=None)]))
    assert declared_null.host("alpha").memory_pressure is None
    # …and the page shows the null it means, not a zero.
    assert declared_null.summary()["hosts"][0]["memory_pressure"] is None


def test_memory_pressure_is_accepted_in_a_host_block_and_in_defaults(tmp_path):
    """`defaults:` is merged into every host, so the key works there too."""
    per_host = load_config(write_config(
        tmp_path, hosts=[_pressure_host(memory_pressure=0.8)]))
    assert per_host.host("alpha").memory_pressure == pytest.approx(0.8)
    assert per_host.summary()["hosts"][0]["memory_pressure"] == pytest.approx(0.8)

    from_defaults = load_config(write_config(tmp_path,
                                             defaults={"memory_pressure": 0.6}))
    assert from_defaults.host("alpha").memory_pressure == pytest.approx(0.6)

    # A host block overrides the default, as every other merged key does.
    overridden = load_config(write_config(
        tmp_path, defaults={"memory_pressure": 0.6},
        hosts=[_pressure_host(memory_pressure=0.9)]))
    assert overridden.host("alpha").memory_pressure == pytest.approx(0.9)


def test_memory_pressure_above_hard_threshold_is_refused(tmp_path):
    """Above the guard's target the knob could never fire — refuse, don't clamp.

    With `hard_threshold: 0.9` the forecast vetoes at 90 %, so a preference at
    0.95 would be read by nothing: the guard decides first, exactly the dead
    knob of #140. The boundary itself is legal, because there the preference
    and the veto agree.
    """
    with pytest.raises(ConfigError, match=r"memory_pressure \(0.95\) must not exceed "
                                         r"hard_threshold \(0.9\)"):
        load_config(write_config(tmp_path, hosts=[
            _pressure_host(memory_pressure=0.95, hard_threshold=0.9)]))

    at_the_boundary = load_config(write_config(tmp_path, hosts=[
        _pressure_host(memory_pressure=0.9, hard_threshold=0.9)]))
    assert at_the_boundary.host("alpha").memory_pressure == pytest.approx(0.9)


@pytest.mark.parametrize("value", [0, 0.0, -0.5, 1.5, "high"])
def test_a_memory_pressure_outside_the_range_is_refused(tmp_path, value):
    """`(0, 1]` — zero is not "off" (null is), and 1.5 is not a share."""
    with pytest.raises(ConfigError, match="memory_pressure must be"):
        load_config(write_config(tmp_path, hosts=[_pressure_host(memory_pressure=value)]))


def test_a_typo_beside_memory_pressure_is_still_refused(tmp_path):
    """The field joins `_HOST_KEYS`; the unknown-key guard keeps working."""
    with pytest.raises(ConfigError, match=r"host alpha: unknown key "
                                         r"'memory_pressure_percent'"):
        load_config(write_config(tmp_path, hosts=[
            _pressure_host(memory_pressure=0.8, memory_pressure_percent=80)]))


def test_memory_pressure_is_a_page_value_that_round_trips(tmp_path):
    """Set at the page, survives `runtime.yaml`, and resets to the file's value.

    The overlay is the only place a page edit lives: if `memory_pressure` were
    in `POLICY_EDITABLE` but not in `OVERLAY_KEYS`, the edit would be accepted
    and silently dropped on the next start — the #140 bug again.
    """
    path = write_config(tmp_path, hosts=[_pressure_host(memory_pressure=0.8)])
    cfg = load_config(path)
    overlay = FleetOverlay(path=tmp_path / "runtime.yaml")
    assert apply_overlay(cfg, overlay) == []
    assert cfg.baseline["hosts.alpha.memory_pressure"] == pytest.approx(0.8)

    # The page: JSON 0.6, validated by the loader's own parser.
    overlay.set_path("hosts.alpha.memory_pressure",
                     policy_value(cfg, "hosts.alpha.memory_pressure", 0.6))
    save_overlay(overlay)

    raw = yaml.safe_load((tmp_path / "runtime.yaml").read_text(encoding="utf-8"))
    assert raw["hosts"]["overrides"] == {"alpha": {"memory_pressure": 0.6}}

    # A restart: the same file, a fresh Config.
    fresh = load_config(path)
    assert apply_overlay(fresh, load_overlay(tmp_path / "runtime.yaml")) == []
    assert fresh.host("alpha").memory_pressure == pytest.approx(0.6)
    assert fresh.overrides == {"hosts.alpha.memory_pressure": 0.6}

    # Reset: the override goes, the file's value comes back.
    assert overlay.drop_path("hosts.alpha.memory_pressure") is True
    save_overlay(overlay)
    again = load_config(path)
    apply_overlay(again, load_overlay(tmp_path / "runtime.yaml"))
    assert again.host("alpha").memory_pressure == pytest.approx(0.8)
    assert "hosts.alpha.memory_pressure" not in again.overrides


def test_the_page_may_turn_memory_pressure_off_with_a_json_null(tmp_path):
    """A JSON `null` is `None`, not `0` — the difference between off and absurd."""
    cfg = load_config(write_config(tmp_path, hosts=[_pressure_host(memory_pressure=0.8)]))

    assert policy_value(cfg, "hosts.alpha.memory_pressure", None) is None
    policy_assign(cfg, "hosts.alpha.memory_pressure",
                  policy_value(cfg, "hosts.alpha.memory_pressure", None))
    assert cfg.host("alpha").memory_pressure is None


def test_memory_pressure_is_not_a_startup_only_field(tmp_path):
    """It is a preference like `weight`, so the page may set it (no 403)."""
    assert policy_target("hosts.alpha.memory_pressure") == \
        ("hosts", "alpha", "memory_pressure")
    assert "hosts.*.memory_pressure" in FIELD_HELP
    # The refusal sentence exists for the restart-bound fields only; this path
    # resolves to a page input, which is what `policy_target` answering means.
    assert "hosts.*.memory_pressure" in EDITABLE_PATHS


# -- a root key the loader does not read (issue #200) ------------------------
#
# #194 closed this one level down: `_parse_host` read the keys it knew out of
# the merged block and dropped the rest, so a misspelled key was a declaration
# the file made and the process silently ignored. `load_config` did the same
# with the root mapping — a profile that named `calibration_file` or
# `maintenance_file` at the top level started happily and wrote the productive
# stores instead of the ones the file pointed at.

def _example_config() -> Path:
    return Path(__file__).resolve().parent.parent / "config.example.yaml"


def test_an_unknown_top_level_key_names_the_key_and_the_allowed_keys(tmp_path):
    """A root key no parser reads must not be a quiet no-op."""
    path = write_config(tmp_path)
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["foo"] = 1
    path.write_text(yaml.safe_dump(data), encoding="utf-8")

    with pytest.raises(ConfigError, match=r"unknown top-level key 'foo'") as exc:
        load_config(path)

    message = str(exc.value)
    assert "allowed keys:" in message
    listed = message.split("allowed keys: ", 1)[1].split(", ")
    # Sorted, so the operator can find the right spelling without the source.
    assert listed == sorted(listed)
    assert "foo" not in listed
    # The set is the loader's own: every key the shipped example names is in
    # the sentence, and the block `defaults` is one of them.
    assert set(yaml.safe_load(_example_config().read_text(encoding="utf-8"))) <= set(listed)
    assert "defaults" in listed


def test_a_config_that_names_only_keys_the_loader_reads_still_loads(tmp_path):
    """The refusal may not cost a file a section it may legitimately carry."""
    data: dict[str, Any] = {
        "listen_host": "127.0.0.1",
        "listen_port": closed_port(),
        "log_level": "warning",
        "log_file": str(tmp_path / "ripple.log"),
        "defaults": {"max_inflight": 4},
        "sites": [{"id": "local", "name": "local", "networks": ["127.0.0.0/8"]}],
        "hosts": [{"name": "alpha", "addresses": ["http://127.0.0.1:8000"],
                   "site": "local"}],
        "affinity": {"ttl_seconds": 900},
        "placement": {"loading": {
            "calibration_file": str(tmp_path / "calibration.yaml")}},
        "discovery": {"interval_seconds": 3600.0},
        "proxy": {"request_log": False},
        "auth": {"enabled": False, "keys_file": str(tmp_path / "keys.yaml")},
        "stats": {"file": str(tmp_path / "host_stats.json"), "persist": False},
        "update": {"check": False},
        "dashboard": {"utility_share": "work"},
        "fleet": {"file": str(tmp_path / "runtime.yaml")},
        "replication": {"enabled": False},
    }
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")

    cfg = load_config(path)

    assert cfg.listen_port == data["listen_port"]
    assert cfg.log_file == data["log_file"]
    assert cfg.hosts[0].max_inflight == 4
    assert cfg.hosts[0].site == "local"
    assert cfg.affinity.ttl_seconds == 900
    assert cfg.proxy.request_log is False
    assert cfg.dashboard.utility_share == "work"
    assert cfg.replication.enabled is False
    assert cfg.update.check is False
    assert cfg.source == path


def test_the_shipped_example_config_loads():
    """The documented shape is the proof the allowed set is complete."""
    cfg = load_config(_example_config())
    assert cfg.hosts


def test_auth_has_no_hide_foreign_models_key(tmp_path):
    """#245: the key was parsed, written by `ripple init`, and read by nothing.

    The behaviour it promised never depended on it — `GET /v1/models` filters
    through `ClientKey.model_allowed` and a request for a foreign model is a
    404 (`tests/test_auth.py` pins both). A `false` would have advertised ids
    the key cannot call, which is the one thing `docs/model-policy.md` forbids,
    so the switch went instead of gaining a second code path.

    A file that still carries the key loads: 0.4.0 wrote it, and a dead key in
    a working `config.yaml` must not turn a restart into a traceback.
    """
    assert not hasattr(AuthConfig(), "hide_foreign_models")
    assert "hide_foreign_models" not in _example_config().read_text(encoding="utf-8")

    path = write_config(tmp_path)
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["auth"]["hide_foreign_models"] = False
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    assert load_config(path).auth.enabled is False


def test_a_key_that_defaults_legitimately_carries_is_not_a_root_key(tmp_path):
    """`defaults:` is merged into every host; #194 judges its keys, not #200."""
    (tmp_path / "secrets.yaml").write_text("omlx:\n  fleet: sk-test\n", encoding="utf-8")
    cfg = load_config(write_config(tmp_path, defaults={
        "api_key_file": f"{tmp_path / 'secrets.yaml'}#omlx.fleet",
        "max_inflight": 4,
    }))
    assert cfg.hosts[0].max_inflight == 4
    assert cfg.hosts[0].api_key == "sk-test"


# -- `proxy.request_log` gates the request lines (issue #140) ----------------
#
# The switch was parsed, shown in `/config` and promised "one log line per
# request" by `config.example.yaml`, and every request wrote the line anyway.
# The gate is a parameter on `log_request`, not a logger level: `ripple.request`
# is a name other code may log through, and a level change would silence those
# too. Both directions are pinned here, and the counters are pinned with them —
# the point of the switch is that `/stats` does not move.

def _request_lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "ripple.request"]


def _one_host_config(stub_factory, *, request_log: bool):
    a = stub_factory(models=[stub_model_loaded("m1")])
    hosts = [host_config("M5", a.url, node_id=a.state.node_id)]
    return make_config(hosts, proxy=ProxyConfig(request_log=request_log))


async def test_request_log_off_silences_the_lines_and_the_counters_keep_counting(
        stub_factory, ripple_factory, caplog):
    """Off: not one `ripple.request` line, and `/stats` counts as before.

    Every call site of `log_request` is exercised, because each one passes the
    flag itself: the streaming answer, the buffered one, and the refusal that
    never reached a host.
    """
    caplog.set_level(logging.INFO)
    harness = await ripple_factory(_one_host_config(stub_factory, request_log=False))

    await harness.ok(chat_body("m1", prompt_for(0), turns=2))
    assert (await harness.chat(chat_body("m1", prompt_for(1), turns=2,
                                         stream=True))).status_code == 200
    refused = await harness.chat(chat_body("no-such-model", prompt_for(2), turns=2))
    assert refused.status_code >= 400, refused.text

    assert _request_lines(caplog) == []
    stats = await harness.stats()
    assert stats["requests_ok"] == 2, stats
    assert stats["errors_total"] == 1, stats


async def test_request_log_on_writes_exactly_one_line_per_request(
        stub_factory, ripple_factory, caplog):
    """On (the default): one line per request, never two and never none."""
    caplog.set_level(logging.INFO)
    harness = await ripple_factory(_one_host_config(stub_factory, request_log=True))

    await harness.ok(chat_body("m1", prompt_for(0), turns=2))
    assert len(_request_lines(caplog)) == 1, _request_lines(caplog)
    await harness.ok(chat_body("m1", prompt_for(1), turns=2))

    lines = _request_lines(caplog)
    assert len(lines) == 2, lines
    for line in lines:
        assert "model=m1" in line and "status=200" in line, line
    assert (await harness.stats())["requests_ok"] == 2


def test_a_host_key_keeps_194s_own_sentence(tmp_path):
    """The root check runs first; a typo inside `hosts` is still #194's to name."""
    typo = [{"name": "alpha", "addresses": ["http://127.0.0.1:8000"],
             "wieght": 2}]
    with pytest.raises(ConfigError, match=r"host alpha: unknown key 'wieght'") as exc:
        load_config(write_config(tmp_path, hosts=typo))
    # One report, in the host's words — not the root check's.
    assert "top-level" not in str(exc.value)
