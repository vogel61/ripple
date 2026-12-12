"""One state per (node, model): four values, default-deny (issue #257).

#256 made two mechanisms editable that produced the same answer — the
allow-list **and** the rule. The operator's verdict was that the coexistence of
"in service" and "take it off the list" feels wrong, and the second opinion named
the reason: a whitelist needs no second data structure, only default-deny as its
initial state.

So there is one state per (host, model) — `in_service`, `disabled`, `hidden`,
`unlisted` — with ``permitted == (state == in_service)``, and exactly one place
that answers it, `HostRuntime.model_policy_state()`: a rule in the store wins,
otherwise `config.yaml → hosts.<n>.models` (the seed) decides, otherwise the
model is `unlisted`.

What these tests pin, and why:

* the four states through the store and the API, including `in_service` as a
  real rule — that is how a model the seed does not name gets approved;
* default-deny: a model that is neither seeded nor stored is `unlisted`, not
  routable and not listed (the 2026-12-10 eviction incident);
* the seed approving a listed model, and a stored `unlisted` overriding it;
* a node **without** a seed still permits what it offers (the issue's
  backwards-compatibility clause) — and `ripple doctor` warns about it;
* the one-time migration of the `allow:` section, in the operator's real shape;
* `/healthz` carrying `policy` + `policy_source` and no `allowed_source`;
* the behaviour-equivalence the issue asks for: for every pair of a small fleet,
  the old rule (on the allow list and not disabled/hidden) and the new one agree.
"""

from __future__ import annotations

import stat

import yaml

from ripple.config import PlacementConfig
from ripple.model_policy import (LEVELS, AllowList, ModelPolicy, load,
                                 migrate_allow_section, save)

from tests.support import (StubModel, bearer, chat_body, host_config,
                           keyed_config)

ADMIN = bearer("test-admin-key")
MODEL = "m1"
OTHER = "m2"


def _cfg(tmp_path, hosts):
    cfg = keyed_config(hosts, str(tmp_path / "keys.yaml"))
    cfg.placement = PlacementConfig(maintenance_file=str(tmp_path / "maintenance.yaml"),
                                    model_policy_file=str(tmp_path / "models.yaml"))
    return cfg


def _models(*ids: str) -> list[StubModel]:
    return [StubModel(id=mid, estimated_size=100_000_000_000) for mid in ids]


async def _set(harness, model: str, level: str, node: str = "A",
               **params) -> dict:
    resp = await harness.client.post(f"/admin/nodes/{node}/models/{model}",
                                     headers=ADMIN,
                                     params={"level": level, **params})
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _clear(harness, model: str, node: str = "A") -> dict:
    resp = await harness.client.delete(f"/admin/nodes/{node}/models/{model}",
                                       headers=ADMIN)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _listed(harness, headers: dict[str, str] | None = None) -> list[str]:
    resp = await harness.client.get("/v1/models", headers=headers or {})
    assert resp.status_code == 200, resp.text
    return [row["id"] for row in resp.json()["data"]]


def _row(view: dict, model: str) -> dict:
    return next(row for row in view["models"] if row["id"] == model)


def _host_row_of_model(health: dict, model: str, node: str) -> dict:
    row = next(r for r in health["models"] if r["id"] == model)
    return next(r for r in row["hosts"] if r["host"] == node)


def _legacy_store(path, *, allow: dict, rules: dict | None = None) -> None:
    """A store exactly as #256 wrote it: an `allow:` section and some rules."""
    path.write_text(yaml.safe_dump({
        "version": 1,
        "models": rules or {},
        "allow": allow,
    }, sort_keys=False), encoding="utf-8")


def _old_permitted(store: ModelPolicy, host: str, model: str,
                   seed: list[str]) -> bool:
    """The pre-#257 rule: on the effective allow list **and** not blocked.

    The effective list was the runtime one when the host had an entry, otherwise
    `config.yaml → hosts.<n>.models` (empty = everything). Blocked meant a rule
    `disabled` or `hidden` — `unlisted` did not exist as a rule.
    """
    runtime = store.allow_list(host)
    if runtime is None:
        on_list = not seed or model in seed
    else:
        on_list = model in runtime
    rule = store.rule(host, model)
    blocked = rule is not None and rule.level in ("disabled", "hidden")
    return on_list and not blocked


# ---------------------------------------------------------------------------
# The store: four values, one of them a real rule
# ---------------------------------------------------------------------------
def test_the_four_states_round_trip_through_the_file(tmp_path):
    """#257: every state is writable, `in_service` included, and none is `allow:`.

    `in_service` as a rule is the whole point of the merge: it is how a model the
    seed does not name is approved without editing `config.yaml` and restarting.
    The old `allow:` section is never written again.
    """
    path = tmp_path / "models.yaml"
    store = ModelPolicy(path=path)
    store.set("A", "m1", "in_service", by="dashboard")
    store.set("B", "m2", "disabled", by="dashboard")
    store.set("C", "m3", "hidden", by="dashboard")
    store.set("D", "m4", "unlisted", by="dashboard")
    save(store)

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    text = path.read_text(encoding="utf-8")
    assert "allow:" not in text
    assert "level: in_service" in text

    again = load(path)
    assert again.level("A", "m1") == "in_service"
    assert again.level("B", "m2") == "disabled"
    assert again.level("C", "m3") == "hidden"
    assert again.level("D", "m4") == "unlisted"
    assert again.allow == {}


def test_an_unknown_state_is_refused_by_the_store():
    """#257: a typo must not become a fifth state nobody resolves."""
    try:
        ModelPolicy().set("A", "m1", "paused")
    except ValueError as exc:
        assert "in_service" in str(exc) and "unlisted" in str(exc)
    else:                                   # pragma: no cover - the assertion below
        raise AssertionError("an unknown level was accepted")


def test_hides_is_true_for_hidden_and_unlisted(tmp_path):
    """#257: `hidden` and `unlisted` are both kept out of `/v1/models`."""
    store = ModelPolicy(path=tmp_path / "models.yaml")
    for level in LEVELS:
        store.set("A", level, level)
    assert not store.rule("A", "in_service").hides
    assert not store.rule("A", "disabled").hides
    assert store.rule("A", "hidden").hides
    assert store.rule("A", "unlisted").hides
    assert store.rule("A", "unlisted").blocks_dispatch
    assert not store.rule("A", "in_service").blocks_dispatch


# ---------------------------------------------------------------------------
# One decision point: rule -> seed -> unlisted
# ---------------------------------------------------------------------------
async def test_the_seed_approves_a_listed_model(stub_factory, ripple_factory,
                                                tmp_path):
    """#257: `config.yaml → hosts.<n>.models` is the seed, and it says yes."""
    a = stub_factory(models=_models(MODEL))
    harness = await ripple_factory(
        _cfg(tmp_path, [host_config("A", a.url, models=[MODEL])]))
    client = bearer(harness.ripple.keys.create("client", "interactive").key)

    host = harness.host("A")
    assert host.model_policy_state(MODEL) == "in_service"
    assert host.policy_source(MODEL) == "seed"
    assert host.model_permitted(MODEL) is True
    assert await _listed(harness, client) == [MODEL]
    answer = await harness.ok(chat_body(MODEL, "hello there " * 20, turns=2),
                              headers=client)
    assert answer.headers["x-ripple-host"] == "A"


async def test_default_deny_for_a_model_neither_seeded_nor_stored(
        stub_factory, ripple_factory, tmp_path):
    """#257: a new model on a seeded node is `unlisted` — the incident's guard.

    The node lists `m2`; the seed names only `m1` and the store has no rule. The
    answer is `unlisted`: not routed, not listed, and the same 404 an allow-list
    exclusion always gave. This is the 453.6 GB model of 2026-12-10, stopped
    without a second data structure.
    """
    a = stub_factory(models=_models(MODEL, OTHER))
    harness = await ripple_factory(
        _cfg(tmp_path, [host_config("A", a.url, models=[MODEL])]))
    client = bearer(harness.ripple.keys.create("client", "interactive").key)

    host = harness.host("A")
    assert host.model_policy_state(OTHER) == "unlisted"
    assert host.policy_source(OTHER) == "seed"
    assert host.model_permitted(OTHER) is False
    assert host.model_hidden(OTHER) is True
    assert await _listed(harness, client) == [MODEL]

    resp = await harness.chat(chat_body(OTHER, "hello", turns=2), headers=client)
    assert resp.status_code == 404
    assert a.state.chat_calls == 0


async def test_a_host_without_a_seed_permits_what_it_offers(stub_factory,
                                                            ripple_factory,
                                                            tmp_path):
    """#257: the issue's backwards-compatibility clause, pinned.

    An empty `hosts.<n>.models` has always meant "everything this node offers",
    and a fleet that never wrote the list must not lose its models on upgrade.
    `ripple doctor` warns about exactly this node (see `tests/test_doctor.py`).
    """
    a = stub_factory(models=_models(MODEL, OTHER))
    harness = await ripple_factory(_cfg(tmp_path, [host_config("A", a.url)]))
    client = bearer(harness.ripple.keys.create("client", "interactive").key)

    host = harness.host("A")
    for model in (MODEL, OTHER):
        assert host.model_policy_state(model) == "in_service"
        assert host.policy_source(model) == "seed"
    assert await _listed(harness, client) == sorted([MODEL, OTHER])


async def test_a_stored_unlisted_overrides_a_seeded_model(stub_factory,
                                                          ripple_factory,
                                                          tmp_path):
    """#257: the store wins per pair — and `DELETE` hands it back to the seed."""
    a = stub_factory(models=_models(MODEL))
    harness = await ripple_factory(
        _cfg(tmp_path, [host_config("A", a.url, models=[MODEL])]))
    client = bearer(harness.ripple.keys.create("client", "interactive").key)
    assert await _listed(harness, client) == [MODEL]

    view = await _set(harness, MODEL, "unlisted")
    row = _row(view, MODEL)
    assert row["state"] == "unlisted" and row["policy_source"] == "store"
    assert row["level"] == "unlisted" and row["dispatch"] is False
    assert await _listed(harness, client) == []

    view = await _clear(harness, MODEL)
    row = _row(view, MODEL)
    assert row["state"] == "in_service" and row["policy_source"] == "seed"
    assert row["level"] is None
    assert await _listed(harness, client) == [MODEL]


async def test_an_in_service_rule_approves_a_model_the_seed_does_not_name(
        stub_factory, ripple_factory, tmp_path):
    """#257: the one write that widens a node without touching `config.yaml`.

    The seed names `m1` only; the operator approves `m2` at the page. A rule
    `in_service` is a real rule, not a deletion, so `m2` becomes routable and
    `policy_source` says `store` — and clearing the rule takes it away again.
    """
    a = stub_factory(models=_models(MODEL, OTHER))
    harness = await ripple_factory(
        _cfg(tmp_path, [host_config("A", a.url, models=[MODEL])]))
    client = bearer(harness.ripple.keys.create("client", "interactive").key)
    assert harness.host("A").model_permitted(OTHER) is False

    view = await _set(harness, OTHER, "in_service")
    row = _row(view, OTHER)
    assert row["state"] == "in_service" and row["policy_source"] == "store"
    assert await _listed(harness, client) == sorted([MODEL, OTHER])
    answer = await harness.ok(chat_body(OTHER, "hello there " * 20, turns=2),
                              headers=client)
    assert answer.headers["x-ripple-host"] == "A"

    await _clear(harness, OTHER)
    assert harness.host("A").model_policy_state(OTHER) == "unlisted"


async def test_the_four_states_through_the_api(stub_factory, ripple_factory,
                                               tmp_path):
    """#257: one control, four target states — the API accepts all of them.

    The view reports the effective state and its source for each, so the page
    never has to derive the precedence from two fields.
    """
    a = stub_factory(models=_models(MODEL))
    harness = await ripple_factory(
        _cfg(tmp_path, [host_config("A", a.url, models=[MODEL])]))

    for level in LEVELS:
        view = await _set(harness, MODEL, level)
        row = _row(view, MODEL)
        assert row["state"] == level, level
        assert row["policy_source"] == "store"
        assert row["level"] == level
        assert row["dispatch"] is (level == "in_service")

    resp = await harness.client.post(f"/admin/nodes/A/models/{MODEL}",
                                     headers=ADMIN, params={"level": "off"})
    assert resp.status_code == 400
    assert "unlisted" in resp.json()["error"]["message"]


# ---------------------------------------------------------------------------
# The migration of the `allow:` section
# ---------------------------------------------------------------------------
def test_the_migration_maps_the_operators_store_to_the_old_answers(tmp_path):
    """#257: the operator's real shape — one model added, one removed per node.

    `alpha` carried a runtime list of three models against a config list of
    three: one model was added at the page and one removed. `beta` had one
    removed. After the migration the rules say exactly that, and the file no
    longer carries `allow:`.
    """
    path = tmp_path / "models.yaml"
    _legacy_store(path, allow={
        "alpha": {"models": ["m1", "m2", "m4"], "by": "dashboard",
                     "since": "2026-12-12T18:26:21+01:00"},
        "beta": {"models": ["m1"], "by": "dashboard",
                    "since": "2026-12-12T18:26:25+01:00"},
    })
    hosts = [host_config("alpha", "http://m5", models=["m1", "m2", "m3"]),
             host_config("beta", "http://m3", models=["m1", "m2"])]

    policy = load(path)
    written = migrate_allow_section(policy, hosts)

    # Every model the old list permitted becomes a rule — including the ones the
    # seed happens to name too, because the list was the decision in force.
    assert written == 6
    assert policy.rule("alpha", "m4").level == "in_service"
    assert policy.rule("alpha", "m1").level == "in_service"
    assert policy.rule("alpha", "m3").level == "unlisted"
    assert policy.rule("beta", "m2").level == "unlisted"
    assert policy.allow == {}

    text = path.read_text(encoding="utf-8")
    assert "allow:" not in text and "level: unlisted" in text

    # Idempotent: a second start finds no section and writes nothing.
    again = load(path)
    assert migrate_allow_section(again, hosts) == 0
    assert again.level("alpha", "m4") == "in_service"
    assert again.level("beta", "m2") == "unlisted"


def test_the_migration_never_overwrites_a_rule_that_already_exists(tmp_path):
    """#257: a rule written after #257 is newer than the old list."""
    path = tmp_path / "models.yaml"
    _legacy_store(path,
                  allow={"A": {"models": ["m1", "m2"], "by": "dashboard"}},
                  rules={"A": {"m1": {"level": "disabled", "by": "dashboard"}}})
    policy = load(path)

    migrate_allow_section(policy, [host_config("A", "http://a",
                                               models=["m1", "m2"])])

    assert policy.level("A", "m1") == "disabled"     # the newer decision
    assert policy.level("A", "m2") == "in_service"


def test_the_migration_without_a_path_writes_nothing(tmp_path):
    """#257: the store is written only where the caller pointed it.

    A `ModelPolicy()` with no path must never fall back to `~/.ripple` — the one
    file a test must not touch. The in-memory migration still happens.
    """
    store = ModelPolicy()
    store.allow["A"] = AllowList(host="A", models=["m1"])
    assert migrate_allow_section(store, [host_config("A", "http://a",
                                                     models=["m2"])]) == 2
    assert store.level("A", "m1") == "in_service"
    assert store.level("A", "m2") == "unlisted"


async def test_a_legacy_store_is_migrated_at_startup_and_the_app_agrees(
        stub_factory, ripple_factory, tmp_path):
    """#257: the migration runs where the fleet is built, before the first read.

    The old rule and the new state are compared for **every** pair of a small
    fleet — the equivalence the issue asks for, computed from the file as it was
    before the start.
    """
    a = stub_factory(models=_models("m1", "m2", "m3"))
    b = stub_factory(models=_models("m1", "m2", "m3"))
    cfg = _cfg(tmp_path, [host_config("A", a.url, models=["m1", "m2"]),
                          host_config("B", b.url, models=["m1"])])
    path = tmp_path / "models.yaml"
    _legacy_store(path, allow={
        "A": {"models": ["m1", "m3"], "by": "dashboard"},
        "B": {"models": ["m1", "m2"], "by": "dashboard"},
    }, rules={
        "A": {"m1": {"level": "disabled", "by": "dashboard"}},
        "B": {"m2": {"level": "hidden", "by": "dashboard"}},
    })
    legacy = load(path)
    seeds = {"A": ["m1", "m2"], "B": ["m1"]}
    old = {(host, model): _old_permitted(legacy, host, model, seed)
           for host, seed in seeds.items()
           for model in ("m1", "m2", "m3")}

    harness = await ripple_factory(cfg)

    for (host, model), permitted in old.items():
        state = harness.host(host).model_policy_state(model)
        assert (state == "in_service") is permitted, (host, model, state)
    assert harness.ripple.policy.allow == {}
    assert "allow:" not in path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# /healthz and the removed routes
# ---------------------------------------------------------------------------
async def test_healthz_carries_policy_and_policy_source_not_allowed_source(
        stub_factory, ripple_factory, tmp_path):
    """#257: one field for the state, one for its origin, and `permitted` derived.

    The two-door fields (`allowed`, `allowed_source`) are gone: a reader that
    wants the verdict reads `permitted`, and one that wants to explain it reads
    `policy` and `policy_source`.
    """
    a = stub_factory(models=_models(MODEL, OTHER))
    harness = await ripple_factory(
        _cfg(tmp_path, [host_config("A", a.url, models=[MODEL])]))

    health = await harness.healthz()
    row = _host_row_of_model(health, MODEL, "A")
    assert row["policy"] == "in_service" and row["policy_source"] == "seed"
    assert row["permitted"] is True
    assert "allowed" not in row and "allowed_source" not in row

    row = _host_row_of_model(health, OTHER, "A")
    assert row["policy"] == "unlisted" and row["policy_source"] == "seed"
    assert row["permitted"] is False and row["dispatch"] is False

    await _set(harness, OTHER, "in_service")
    await _set(harness, MODEL, "hidden")
    health = await harness.healthz()
    row = _host_row_of_model(health, OTHER, "A")
    assert row["policy"] == "in_service" and row["policy_source"] == "store"
    row = _host_row_of_model(health, MODEL, "A")
    assert row["policy"] == "hidden" and row["policy_source"] == "store"
    assert row["permitted"] is False


async def test_the_allow_routes_are_gone(stub_factory, ripple_factory, tmp_path):
    """#257: the five allow routes and `_allow_view` were the second door.

    A 404 is the honest answer: there is no list to read or write any more, and
    a caller that still posts to it must not silently set a model rule.
    """
    a = stub_factory(models=_models(MODEL))
    harness = await ripple_factory(
        _cfg(tmp_path, [host_config("A", a.url, models=[MODEL])]))

    for verb, path in (("get", "/admin/nodes/A/allow"),
                       ("post", "/admin/nodes/A/allow"),
                       ("delete", "/admin/nodes/A/allow"),
                       ("post", "/admin/nodes/A/allow/m2"),
                       ("delete", "/admin/nodes/A/allow/m2")):
        resp = await getattr(harness.client, verb)(path, headers=ADMIN)
        assert resp.status_code == 404, (verb, path, resp.status_code)
    assert harness.ripple.policy.allow == {}


# ---------------------------------------------------------------------------
# The page's half, read from the API
# ---------------------------------------------------------------------------
async def test_the_policy_view_lists_the_four_levels(stub_factory, ripple_factory,
                                                     tmp_path):
    """#257: one select with four target states needs exactly this list."""
    a = stub_factory(models=_models(MODEL))
    harness = await ripple_factory(
        _cfg(tmp_path, [host_config("A", a.url, models=[MODEL])]))

    resp = await harness.client.get("/admin/nodes/A/models", headers=ADMIN)
    assert resp.status_code == 200, resp.text
    assert resp.json()["levels"] == ["in_service", "disabled", "hidden", "unlisted"]


LEGACY = """\
version: 1
models: {}
locks: {}
allow:
  alpha:
    models:
    - kept-a
    - kept-b
    since: '2026-12-12T18:26:21+01:00'
    by: dashboard
"""


def test_the_allow_section_survives_a_run_that_cannot_read_it(tmp_path):
    """A migration that cannot translate must not consume the evidence (#257).

    Measured 2026-12-12: a start-up against the live store with a fleet that had
    no seeds wrote 36 `in_service` rules, dropped the `allow:` section, and lost
    the two models the operator had taken off the list — the store looked
    migrated and was wrong. A host with a list but no seed cannot be read (a
    list of rules cannot express "everything else is out"), so nothing is
    written and the section stays where `doctor` can point at it.
    """
    from types import SimpleNamespace
    from ripple import model_policy as mp

    path = tmp_path / "models.yaml"
    path.write_text(LEGACY, encoding="utf-8")

    hosts = [SimpleNamespace(name="alpha", models=[])]
    assert mp.migrate_allow_section(mp.load(path), hosts) == 0

    after = mp.load(path)
    assert after.allow_list("alpha") == ["kept-a", "kept-b"]
    assert after.rules == {}
    assert "allow:" in path.read_text(encoding="utf-8")


def test_the_allow_section_is_translated_when_every_host_has_a_seed(tmp_path):
    """The other side of the same guard: a readable section still migrates."""
    from types import SimpleNamespace
    from ripple import model_policy as mp

    path = tmp_path / "models.yaml"
    path.write_text(LEGACY, encoding="utf-8")

    hosts = [SimpleNamespace(name="alpha", models=["kept-a", "kept-b", "withdrawn"])]
    assert mp.migrate_allow_section(mp.load(path), hosts) == 3

    after = mp.load(path)
    assert after.level("alpha", "kept-a") == "in_service"
    assert after.level("alpha", "withdrawn") == "unlisted"
    assert after.allow_list("alpha") is None
