"""The prefill tour (issue #291): selection, one visit per pair, persistence.

The tour's three injections (`send`, `record`, `persist`) are what make it
testable without a proxy: `send` is a coroutine that answers with a `usage`
block, `record` is the real `UsageLedger` (so `cold_pp_tps` is asked, not a
mock), and `persist` is the real overlay on a tmp path (so the restart is a
reload of a file, not an assertion about a dict).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from ripple import prefill_tour as tour_mod
from ripple.backends import ModelInfo
from ripple.config import (HostConfig, apply_overlay, load_overlay, save_overlay)
from ripple.prefill_tour import Pair, PrefillTour, select_pairs
from ripple.stats import UsageLedger


# ---------------------------------------------------------------------------
# A host, as the tour sees it
# ---------------------------------------------------------------------------
class FakeHost:
    """Only what the tour reads: name, enabled, address, models, model type."""

    def __init__(self, name: str, models: dict[str, str], *, loaded=(),
                 enabled: bool = True, resolved: bool = True) -> None:
        self.cfg = HostConfig(name=name, addresses=[f"127.0.0.1:{8000 + len(name)}"])
        self.cfg.enabled = enabled
        self.resolved_address = f"http://127.0.0.1:{8000 + len(name)}" if resolved else None
        self.models = {model: ModelInfo(id=model, available=True,
                                        loaded=model in loaded, model_type=kind)
                       for model, kind in models.items()}

    def model_type(self, model: str) -> str:
        info = self.models.get(model)
        return info.model_type if info is not None else ""


def two_nodes() -> list[FakeHost]:
    """Both nodes offer `big` (llm); only one offers `solo`; one offers an embed."""
    return [
        FakeHost("M5", {"big": "llm", "solo": "llm", "embed": "embedding"},
                 loaded=("big", "solo", "embed")),
        FakeHost("M3", {"big": "llm", "embed": "embedding"}, loaded=("big", "embed")),
    ]


def usage(prompt_tokens: int, rate: float, cached: int = 0) -> dict:
    return {"prompt_tokens": prompt_tokens, "completion_tokens": 1,
            "prompt_tokens_per_second": rate,
            "prompt_tokens_details": {"cached_tokens": cached}}


# ---------------------------------------------------------------------------
# Selection — the operator's definition, one line per model
# ---------------------------------------------------------------------------
def test_only_models_with_two_provider_nodes_are_visited():
    pairs, skipped, notes = select_pairs(two_nodes())
    assert pairs == [Pair("M3", "big"), Pair("M5", "big")]      # host name, then model
    assert not skipped
    assert any("model=solo" in line and "1 enabled host" in line for line in notes)


def test_an_embedding_is_skipped_with_one_line_naming_why():
    _pairs, _skipped, notes = select_pairs(two_nodes())
    embed = [line for line in notes if "model=embed" in line]
    assert len(embed) == 1
    assert "utility model" in embed[0] and "embedding" in embed[0]


def test_a_model_that_is_not_resident_is_skipped_by_default():
    hosts = two_nodes()
    hosts[1].models["big"].loaded = False
    pairs, skipped, _notes = select_pairs(hosts)
    assert pairs == [Pair("M5", "big")]
    assert len(skipped) == 1
    assert "host=M3" in skipped[0] and "not resident" in skipped[0]


def test_allow_load_visits_a_node_whose_model_is_not_resident():
    hosts = two_nodes()
    hosts[1].models["big"].loaded = False
    pairs, skipped, _notes = select_pairs(hosts, allow_load=True)
    assert pairs == [Pair("M3", "big"), Pair("M5", "big")]
    assert not skipped


def test_a_disabled_or_unresolved_host_is_not_a_provider():
    hosts = two_nodes()
    hosts[1].cfg.enabled = False
    pairs, _skipped, notes = select_pairs(hosts)
    # `big` now has one provider, so it is not visited either — and the reason
    # is the model's, not the node's.
    assert pairs == []
    assert any("model=big" in line and "1 enabled host" in line for line in notes)


def test_nodes_narrows_the_visit():
    pairs, _skipped, _notes = select_pairs(two_nodes(), nodes=["M3"])
    assert pairs == [Pair("M3", "big")]


# ---------------------------------------------------------------------------
# The pass: one visit per pair, a failure is not retried, the deadline ends it
# ---------------------------------------------------------------------------
def _tour(hosts, *, answers=None, ledger=None, persisted=None, clock=None):
    ledger = ledger if ledger is not None else UsageLedger()
    persisted = persisted if persisted is not None else []
    answers = answers or {}

    async def send(host, model, text):
        answer = answers.get((host.cfg.name, model), (None, "not asked"))
        if callable(answer):
            return answer(host, model, text)
        return answer

    def record(host, model, usage_block, words):
        return ledger.record(host=host, usage=usage_block, now=1.0)

    def persist(host, model, rate):
        persisted.append((host, model, rate))

    kwargs = {"clock": clock} if clock is not None else {}
    tour = PrefillTour(hosts=hosts, send=send, record=record, persist=persist,
                       prompt=lambda tokens, ratio: "w " * (tokens - 1) + "w",
                       **kwargs)
    return tour, ledger, persisted


def test_one_visit_per_pair_and_the_rate_is_recorded_and_persisted():
    ledger = UsageLedger()
    tour, ledger, persisted = _tour(
        two_nodes(),
        answers={("M5", "big"): (usage(15980, 3974.0), ""),
                 ("M3", "big"): (usage(15990, 1070.0), "")},
        ledger=ledger)
    report = asyncio.run(tour.run())
    assert report["state"] == "done"
    assert [e["host"] for e in report["visited"]] == ["M3", "M5"]
    assert report["progress"] == "2/2"
    # Filed where `cold_pp_tps` reads it: the ledger, immediately.
    assert ledger.hosts["M5"].history[-1]["prompt_tokens_per_second"] == 3974.0
    assert persisted == [("M3", "big", 1070.0), ("M5", "big", 3974.0)]


def test_a_failing_host_is_reported_and_never_retried():
    calls = []

    def failing(host, model, text):
        calls.append((host.cfg.name, model))
        return None, "HTTP 500"

    tour, _ledger, persisted = _tour(
        two_nodes(),
        answers={("M5", "big"): (usage(15980, 3974.0), ""),
                 ("M3", "big"): failing})
    report = asyncio.run(tour.run())
    assert [c for c in calls] == [("M3", "big")]          # exactly one attempt
    assert report["state"] == "done"                      # the tour continued
    assert report["failed"][0]["host"] == "M3"
    assert report["failed"][0]["reason"] == "HTTP 500"
    assert persisted == [("M5", "big", 3974.0)]


def test_a_warm_reading_is_not_persisted_as_a_cold_rate():
    tour, _ledger, persisted = _tour(
        two_nodes(),
        answers={("M5", "big"): (usage(15980, 18.08, cached=15900), ""),
                 ("M3", "big"): (usage(15990, 1070.0), "")})
    report = asyncio.run(tour.run())
    assert persisted == [("M3", "big", 1070.0)]
    warm = [e for e in report["failed"] if e["host"] == "M5"]
    assert warm and "warm prompt" in warm[0]["reason"]


def test_the_deadline_ends_the_tour_and_names_what_was_not_visited():
    ticks = {"now": 0.0}

    def clock() -> float:
        ticks["now"] += 100.0            # every reading is 100 s later
        return ticks["now"]

    tour, _ledger, persisted = _tour(
        two_nodes(),
        answers={("M5", "big"): (usage(15980, 3974.0), ""),
                 ("M3", "big"): (usage(15990, 1070.0), "")},
        clock=clock)
    report = asyncio.run(tour.run(deadline=50.0))
    assert report["state"] == "deadline"
    assert report["visited"] == [] and persisted == []
    assert [e["host"] for e in report["failed"]] == ["M3", "M5"]
    assert all("deadline" in e["reason"] for e in report["failed"])


def test_a_tour_with_nothing_to_visit_says_so_and_does_nothing():
    hosts = two_nodes()
    hosts[1].cfg.enabled = False
    tour, _ledger, persisted = _tour(hosts)
    report = asyncio.run(tour.run())
    assert report["state"] == "done" and report["total"] == 0
    assert persisted == []


# ---------------------------------------------------------------------------
# Persistence with provenance: the file, the reload, and the two other authors
# ---------------------------------------------------------------------------
def test_the_tour_rate_survives_a_restart_with_source_calibration(tmp_path):
    path = tmp_path / "runtime.yaml"
    overlay = load_overlay(path)
    overlay.set_load_keys("M5", model="big", source="calibration", pp_tps=3974.0)
    save_overlay(overlay, path)

    written = yaml.safe_load(path.read_text())
    assert written["load_keys"]["M5"]["models"]["big"] == {
        "pp_tps": 3974.0, "source": {"pp_tps": "calibration"}}
    # The node level stays empty: it is one number for every model, and writing
    # a pair's measurement there is how the second pair overwrote the first.
    assert "pp_tps" not in written["load_keys"]["M5"]

    from ripple.config import Config
    cfg = Config(hosts=[HostConfig(name="M5", addresses=["127.0.0.1:8000"])])
    reloaded = load_overlay(path)
    apply_overlay(cfg, reloaded)
    host = cfg.hosts[0]
    assert host.model_rates["big"]["pp_tps"] == 3974.0
    assert cfg.load_key_rate(host, "pp", "big") == 3974.0
    assert cfg.load_key_source(host, "pp", "big") == "calibration"


def test_two_models_on_one_node_keep_their_own_rate(tmp_path):
    """The overwrite that a live tour produced: 4 470 became 5 950.

    Measured on M5 on 2026-12-14 — DeepSeek at 15 955 tokens gave 4 470 tok/s,
    Qwen3.5-9B at 15 999 gave 5 950. Written to the node level, the second pair
    replaced the first, and the fleet priced every DeepSeek move at the Qwen
    rate. Per model, both survive.
    """
    path = tmp_path / "runtime.yaml"
    overlay = load_overlay(path)
    overlay.set_load_keys("M5", model="deepseek", source="calibration",
                          pp_tps=4470.7)
    overlay.set_load_keys("M5", model="qwen", source="calibration",
                          pp_tps=5949.7)
    save_overlay(overlay, path)

    from ripple.config import Config
    cfg = Config(hosts=[HostConfig(name="M5", addresses=["127.0.0.1:8000"])])
    apply_overlay(cfg, load_overlay(path))
    host = cfg.hosts[0]
    assert cfg.load_key_rate(host, "pp", "deepseek") == 4470.7
    assert cfg.load_key_rate(host, "pp", "qwen") == 5949.7
    assert cfg.load_key_source(host, "pp", "deepseek") == "calibration"


def test_the_estimator_must_not_overwrite_a_calibration():
    from ripple.config import Config
    from ripple.estimator import Estimate, LoadKeyEstimator

    cfg = Config(hosts=[HostConfig(name="M5", addresses=["127.0.0.1:8000"])])
    host = cfg.hosts[0]
    host.model_rates["big"] = {"pp_tps": 3974.0}
    host.rate_source["big:pp"] = "calibration"

    written = []
    estimator = LoadKeyEstimator(host_stats=SimpleNamespace(hosts={}), cfg=cfg)
    opt = SimpleNamespace(write_seconds=3600.0, write_share=0.1)
    report = {"written": 0, "persisted": 0, "limited": 0,
              "skipped": {"operator": 0, "no_sample": 0, "unchanged": 0},
              "entries": {}}
    estimator._apply_one(Estimate(host="M5", model="big", pp_tps=900.0,
                                  pp_minutes=9),
                         apply=lambda *a, **k: written.append(k), at=0.0,
                         opt=opt, report=report)
    assert written == []
    assert report["skipped"]["calibration"] == 1
    assert host.model_rates["big"]["pp_tps"] == 3974.0


def test_an_operator_rate_is_still_replaced_by_the_next_tour():
    """The tour owns its own number: a second run overwrites the first."""
    path = Path("/dev/null")            # not written; `persist=False` below
    overlay = load_overlay(path, persist=False)
    overlay.set_load_keys("M5", source="calibration", pp_tps=3974.0)
    overlay.set_load_keys("M5", source="calibration", pp_tps=4102.0)
    assert overlay.load_keys["M5"]["pp_tps"] == 4102.0
    assert overlay.load_keys["M5"]["source"] == {"pp_tps": "calibration"}


def test_an_unknown_source_is_refused_before_it_reaches_the_file():
    from ripple.config import ConfigError

    overlay = load_overlay("/dev/null", persist=False)
    with pytest.raises(ConfigError):
        overlay.set_load_keys("M5", source="estimate", pp_tps=3974.0)


# ---------------------------------------------------------------------------
# The offer (issue #292): the state is the trigger, the decline is a record
# ---------------------------------------------------------------------------
def test_the_offer_is_every_unpriced_pair_and_nothing_else():
    """A (node, chat model with >= 2 providers) pair without a price *is* the offer.

    No event, no flag: the same fleet answers it one poll after a model was
    approved, a node was added or a provider left — which are the three cases the
    operator named, and all three are this state.
    """
    pairs = tour_mod.unpriced_pairs(two_nodes())
    assert pairs == [Pair("M3", "big"), Pair("M5", "big")]
    # `solo` (one provider) and `embed` (a utility engine) are not offers
    assert not any(p.model in ("solo", "embed") for p in pairs)


def test_a_pair_with_a_price_is_not_offered():
    hosts = two_nodes()
    priced = {("M5", "big")}
    pairs = tour_mod.unpriced_pairs(
        hosts, priced=lambda host, model: (host.cfg.name, model) in priced)
    assert pairs == [Pair("M3", "big")]


def test_a_cold_model_is_not_offered_because_the_offer_could_not_be_kept():
    """An offer is a thing the operator can act on.

    The tour never loads a model it was not asked to load, so a pair whose model
    is not resident cannot be measured by the offer that names it. Measured on
    the two-node fleet 2026-12-14: fourteen pairs in the banner, eight of them
    needing a 400 GB load first — an operator declines all fourteen. `doctor`
    still reports every pair without a price, from the file.
    """
    hosts = two_nodes()
    for host in hosts:
        host.models["big"].loaded = False
    assert tour_mod.unpriced_pairs(hosts) == []


def test_a_converter_is_neither_offered_nor_visited():
    """`markitdown` answers without a prefill rate — it has nothing to price.

    Measured 2026-12-14: the tour visited `MarkItDown` on both nodes and both
    pairs came back `the node reported no prefill rate`, so a healthy fleet
    ended every tour with `result: FAILED`. The engine type says it in advance.
    """
    hosts = [
        FakeHost("M5", {"big": "llm", "markitdown": "markitdown"},
                 loaded=("big", "markitdown")),
        FakeHost("M3", {"big": "llm", "markitdown": "markitdown"},
                 loaded=("big", "markitdown")),
    ]

    offered = tour_mod.unpriced_pairs(hosts)
    assert not any(p.model == "markitdown" for p in offered)

    pairs, skipped, notes = tour_mod.select_pairs(hosts)
    assert not any(p.model == "markitdown" for p in pairs)
    assert any("markitdown" in line and "prefill rate" in line for line in notes)


def test_an_untyped_model_is_not_excluded():
    """An empty type is a missing answer, not a verdict — same rule as utility."""
    hosts = [FakeHost("M5", {"big": ""}, loaded=("big",)),
             FakeHost("M3", {"big": ""}, loaded=("big",))]
    assert tour_mod.unpriced_pairs(hosts) == [Pair("M3", "big"), Pair("M5", "big")]


def test_the_decline_is_recorded_in_the_overlay_and_silences_only_the_offer(tmp_path):
    """Declining round-trips through the file, and clears into the offer again.

    The flag lives in `runtime.yaml` beside the rates it is about, so a restart
    (and the proxy's own reader) sees it; clearing it brings the pair back. What
    it must *not* do is make the pair look priced — `load_key_rate` stays `None`,
    which is what `ripple doctor` keeps reporting.
    """
    from ripple.config import Config, apply_overlay

    path = tmp_path / "runtime.yaml"
    overlay = load_overlay(path)
    overlay.decline_calibration("M5", "big")
    save_overlay(overlay, path)

    written = yaml.safe_load(path.read_text())
    assert written["calibration_declined"] == {"M5": ["big"]}

    reloaded = load_overlay(path)
    assert reloaded.calibration_declined == {"M5": ["big"]}
    assert reloaded.calibration_declined_for("M5") == ["big"]

    hosts = two_nodes()
    offered = tour_mod.unpriced_pairs(hosts, declined=reloaded.calibration_declined)
    assert offered == [Pair("M3", "big")]          # M5 stopped nagging

    # the price is still missing — the decline is not a measurement
    cfg = Config(hosts=[HostConfig(name="M5", addresses=["127.0.0.1:8000"])])
    apply_overlay(cfg, reloaded)
    assert cfg.load_key_rate(cfg.hosts[0], "pp", "big") is None

    # clearing the flag = the offer returns
    assert reloaded.allow_calibration("M5", "big") is True
    save_overlay(reloaded, path)
    assert "calibration_declined" not in yaml.safe_load(path.read_text())
    assert tour_mod.unpriced_pairs(
        hosts, declined=load_overlay(path).calibration_declined
    ) == [Pair("M3", "big"), Pair("M5", "big")]


def test_a_declined_pair_that_is_measured_leaves_the_file_as_it_is(tmp_path):
    """A rate and a decline are different records and both survive one save."""
    path = tmp_path / "runtime.yaml"
    overlay = load_overlay(path)
    overlay.decline_calibration("M5", "qwen")
    overlay.set_load_keys("M5", model="deepseek", source="calibration",
                          pp_tps=4543.23)
    save_overlay(overlay, path)

    written = yaml.safe_load(path.read_text())
    assert written["calibration_declined"] == {"M5": ["qwen"]}
    assert written["load_keys"]["M5"]["models"]["deepseek"]["pp_tps"] == 4543.23


def test_the_consequence_sentence_is_the_one_the_issue_quotes():
    """One string, quoted by the doctor line and the banner tooltip.

    Verbatim from issue #292: the measured reason a missing calibration matters,
    not a paraphrase. `en.json` carries the same sentence for the page, and
    `tests/test_i18n.py` compares the two.
    """
    text = tour_mod.CALIBRATION_CONSEQUENCE
    assert text.startswith("without this calibration the model has no prefill "
                           "price on this node")
    assert "the decision keeps answering `measuring`" in text
    assert text.endswith("which on this fleet may never happen.")


# ---------------------------------------------------------------------------
# The prompt: the tour's size, from the probe's own builder
# ---------------------------------------------------------------------------
def test_the_tour_prompt_is_the_probe_prompt_at_the_tour_size():
    text = tour_mod._default_prompt(16000, 2.54)
    assert text.count(" ") + 1 == round(16000 / 2.54)
    assert len(set(text.split()[:50])) > 40        # random words, no cache hit


# ---------------------------------------------------------------------------
# The offer, end to end: `/healthz → calibration` from a real Ripple (#292)
# ---------------------------------------------------------------------------
async def test_healthz_carries_the_unpriced_pairs_and_a_decline_removes_one(
        ripple_factory, stub_factory, tmp_path):
    """The state, read from the process the operator runs.

    Two stub nodes offer the same chat model and no `pp_tps` exists anywhere, so
    the pair is on offer the moment the fleet is up — no event, no flag, no click
    that has to be remembered. Declining it writes the overlay, and the next
    `/healthz` stops offering that pair while the model keeps no price.
    """
    from dataclasses import replace

    from ripple.config import FleetConfig
    from tests.support import StubModel, bearer, host_config, make_config

    one = stub_factory(models=[StubModel(id="qwen", loaded=True)])
    two = stub_factory(models=[StubModel(id="qwen", loaded=True)])
    cfg = make_config([host_config("M5", one.url), host_config("M3", two.url)])
    cfg.fleet = replace(FleetConfig(), file=str(tmp_path / "runtime.yaml"),
                        persist=True)
    # An admin key, because declining is an operator decision: `_require_admin`
    # refuses the POST without one, and that refusal is the point.
    admin = "0123456789abcdef0123456789abcdef"
    cfg.auth = replace(cfg.auth, enabled=True, admin_key=admin)
    harness = await ripple_factory(cfg)

    health = (await harness.client.get("/healthz")).json()
    calibration = health["calibration"]
    assert calibration["pairs"] == [{"host": "M3", "model": "qwen"},
                                    {"host": "M5", "model": "qwen"}]
    assert calibration["consequence"] == tour_mod.CALIBRATION_CONSEQUENCE
    assert calibration["tokens"] == 16000
    assert calibration["declined"] == {}

    answer = await harness.client.post("/admin/calibration/decline",
                                       json={"host": "M5", "model": "qwen"},
                                       headers=bearer(admin))
    assert answer.status_code == 200, answer.text
    after = (await harness.client.get("/healthz")).json()["calibration"]
    assert after["pairs"] == [{"host": "M3", "model": "qwen"}]
    assert after["declined"] == {"M5": ["qwen"]}

    # the decline is a record in the file the next start reads, and the price is
    # still missing — which is what `ripple doctor` keeps reporting
    assert yaml.safe_load((tmp_path / "runtime.yaml").read_text())["calibration_declined"] \
        == {"M5": ["qwen"]}
    assert harness.ripple.cfg.load_key_rate(
        harness.ripple.fleet.get("M5").cfg, "pp", "qwen") is None

    cleared = await harness.client.delete("/admin/calibration/decline",
                                          params={"host": "M5", "model": "qwen"},
                                          headers=bearer(admin))
    assert cleared.status_code == 200, cleared.text
    assert len((await harness.client.get("/healthz")).json()["calibration"]["pairs"]) == 2
