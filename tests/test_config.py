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

from ripple.config import (EDITABLE_PATHS, FIELD_HELP, ConfigError, FleetOverlay,
                           apply_overlay, empty_env_warning, load_config, load_overlay,
                           policy_assign, policy_read, policy_refusal, policy_target,
                           policy_value, save_overlay)

from tests.support import closed_port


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
    "affinity.ttl_seconds": 900,
    "affinity.match_threshold": 0.8,
    "affinity.ephemeral_window_seconds": 30,
    "placement.rebind.enabled": False,
    "placement.rebind.max_per_hour": 6,
    "placement.rebind.safety_factor": 2.0,
    "placement.rebind.per_thread_cooldown_seconds": 120.0,
    "placement.balance_abs_threshold": 2.0,
    "placement.balance_rel_threshold": 1.2,
}


def test_the_allow_list_is_exactly_the_twelve_policy_paths():
    """The list is the contract: policy, never identity or transport."""
    assert len(EDITABLE_PATHS) == 12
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
    ("hosts.alpha.spill_threshold", 99),
    ("affinity.ttl_seconds", 0),
    ("affinity.match_threshold", 1.5),
    ("affinity.ephemeral_window_seconds", -1),
    ("placement.rebind.max_per_hour", -1),
    ("placement.rebind.safety_factor", -1),
    ("placement.rebind.per_thread_cooldown_seconds", -1),
    ("placement.balance_abs_threshold", "soon"),
    ("placement.balance_rel_threshold", -1),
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
    "nonsense.path",
])
def test_a_path_outside_the_allow_list_is_refused_with_a_reason(path):
    """403, not 404: the field exists, it is simply not settable."""
    assert policy_target(path) is None
    reason = policy_refusal(path)
    assert path in reason
    assert "config.yaml" in reason or "restart" in reason or "admin/nodes" in reason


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
