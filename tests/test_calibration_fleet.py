"""The fleet a calibration really meets, not the two stubs it was tested on.

Issue #216: three defects (#213, #214, #215) shipped through 1927 green tests
because every curve test ran against two to four models that were all usable and
all resident. On the live fleet there are 35 catalogue entries and 5 residents,
`_pick_models` prefers the models that are *not* loaded, and the only resident
reasoning model streams `reasoning_content` and never writes `content`.

So this file does not test the mechanism. It builds the fleet *shape*:
`real_fleet()` is the 35 rows a node of this fleet reports -- a 325x span from
1.4 GB to 455 GB, five of them resident, some pinned or locked by policy, one of
them a reasoning model -- and asserts the properties a plan must have on every
residency of it, sampled deterministically:

* the plan names two models at least `MIN_SIZE_RATIO` apart, or it refuses with
  a sentence that names the missing condition (never silently, never with one);
* a fleet that locks all of its models still gets a sweep (#213);
* a plan that names only unloaded models does not empty the sweep (#214);
* the sweep reads the rate out of whichever delta field carries the text (#215).

`tests/test_calibration_curve.py` stays the mechanism test: levels, samples,
cancel, partial levels, one model gone. This file is the shape -- the one that
would have failed with #213 in the code, because "a sweep on a fleet whose
models are all locked measures at least one model" says nothing about *how*.
"""

from __future__ import annotations

import random
from typing import Iterable, Sequence

import pytest

from ripple.backends import ModelInfo
from ripple.calibration_api import MIN_SIZE_RATIO, _pick_models
from ripple.curve import CurveStore

from tests.support import CEILING, StubModel, host_config
from tests.test_calibration_curve import (ADMIN, FakeStreams, _cfg, _get, _post,
                                          _wait_job)

GB = 1_000_000_000


# ---------------------------------------------------------------------------
# The fleet: 35 catalogue entries, as `/v1/models/status` reports them
# ---------------------------------------------------------------------------
#: Every model the node has on disk, with the size oMLX reports for it. The
#: sizes are the live ones where the model is real (DeepSeek 422.48 GB,
#: Qwen3.8-Flash-Next 111.6 GB, Qwen3.5-122B 73.07 GB, Qwen3.5-9B 6.09 GB); the
#: rest are staffed in the same size classes, because what a plan has to survive
#: is the *shape* of the catalogue, not its names.
CATALOGUE: tuple[tuple[str, float], ...] = (
    ("MarkItDown", 0.4),
    ("Qwen3.5-0.6B-oQ4e-mtp", 1.4),
    ("Qwen3.5-1.7B-oQ4e-mtp", 2.6),
    ("Qwen3.5-4B-oQ4e-mtp", 4.1),
    ("Qwen3.8-Flash-Next-8B-oQ4e-mtp", 5.1),
    ("Qwen3.8-Flash-Next-DFlash2", 5.4),
    ("Gemma-4-9B-oQ4e-mtp", 5.8),
    ("Qwen3.5-9B-oQ4e-mtp", 6.09),
    ("Phi-5-14B-oQ4e-mtp", 8.7),
    ("Qwen3.5-14B-oQ4e-mtp", 9.8),
    ("Codestral-2-22B-oQ4e-mtp", 12.9),
    ("Mistral-Small-4-oQ4e-mtp", 15.3),
    ("Gemma-4-27B-oQ4e-mtp", 16.4),
    ("Qwen3.8-Embedding-8B-oQ4e-mtp", 16.1),
    ("GLM-4.7-Flash-oQ4e-mtp", 18.2),
    ("Aya-Expanse-32B-oQ4e-mtp", 18.6),
    ("Yi-1.5-34B-oQ4e-mtp", 19.8),
    ("DeepSeek-R1-Distill-32B-oQ4e-mtp", 20.9),
    ("Qwen3.5-32B-oQ4e-mtp", 21.4),
    ("GLM-4.7-Air-oQ4e-mtp", 24.6),
    ("Jamba-2-52B-oQ4e-mtp", 30.2),
    ("Qwen3.5-72B-oQ4e-mtp", 47.9),
    ("Command-A-111B-oQ4e-mtp", 62.5),
    ("Llama-4-Scout-oQ4e-mtp", 68.9),
    ("Grok-2-121B-oQ4e-mtp", 70.1),
    ("Qwen3.5-122B-A10B-4bit", 73.07),
    ("Mistral-Large-3-oQ4e-mtp", 96.4),
    ("Qwen3.8-Flash-Next-oQ4e-mtp", 111.6),
    ("MiniMax-M2.5-oQ4e-mtp", 158.7),
    ("Nemotron-4-340B-oQ4e-mtp", 198.3),
    ("Llama-4-Maverick-oQ4e-mtp", 219.5),
    ("Kimi-K2-Thinking-oQ4e-mtp", 340.2),
    ("DeepSeek-V3.2-Speciale-oQ4e-mtp", 388.4),
    ("DeepSeek-V4.1-Flash-1017-oQ4e-mtp", 422.48),
    ("GLM-5.3-oQ4e-mtp", 455.0),
)

#: The reasoning model. Measured live (#215): 128 completion tokens, all of them
#: `reasoning_content`, zero `content` -- a sweep that reads `content` alone
#: counts nothing and calls every level "no sample".
REASONING = "DeepSeek-V4.1-Flash-1017-oQ4e-mtp"

#: Resident on the node the sweep runs against -- 457.8 GB of a 487.7 GB
#: ceiling, i.e. what the operator really keeps loaded: the session model, the
#: small ones the fleet serves, and the 111.6 GB one that fits next to nothing.
RESIDENT: tuple[str, ...] = (
    REASONING,
    "Qwen3.5-4B-oQ4e-mtp",
    "Qwen3.5-9B-oQ4e-mtp",
    "Qwen3.5-14B-oQ4e-mtp",
    "Mistral-Small-4-oQ4e-mtp",
)

#: Pinned on the node (oMLX's own flag) -- residency the operator asked for.
PINNED: frozenset[str] = frozenset({REASONING, "Mistral-Small-4-oQ4e-mtp"})

#: Locked through the model policy (issue #21) -- the same statement, made by
#: RIPPLE instead of oMLX, and the one #213 was about.
LOCKED: tuple[str, ...] = (REASONING, "Qwen3.5-9B-oQ4e-mtp")

#: Utility models: no decode curve to measure.
UTILITY: frozenset[str] = frozenset({"Qwen3.8-Embedding-8B-oQ4e-mtp"})


def real_fleet() -> list[StubModel]:
    """The 35 rows one node of this fleet reports, five of them resident."""
    return [
        StubModel(
            id=model,
            estimated_size=int(round(size_gb * GB)),
            loaded=model in RESIDENT,
            pinned=model in PINNED,
            engine_type="markitdown" if model == "MarkItDown" else "llm",
            model_type="embedding" if model in UTILITY else "llm",
        )
        for model, size_gb in CATALOGUE
    ]


def _residency(models: Iterable[StubModel], *,
               loaded: Iterable[str] | None = None) -> dict[str, ModelInfo]:
    """The `{id: ModelInfo}` the plan is computed against.

    `loaded` overrides the fixture's own residency: the property tests sample
    every residency the fleet can be in, and the plan's whole input is that set.
    """
    resident = None if loaded is None else set(loaded)
    return {
        m.id: ModelInfo(id=m.id,
                        loaded=m.loaded if resident is None else m.id in resident,
                        pinned=m.pinned,
                        estimated_size=m.estimated_size,
                        actual_size=m.actual_size,
                        engine_type=m.engine_type,
                        model_type=m.model_type)
        for m in models
    }


class _Node:
    """The two attributes `_pick_models` reads from a host.

    A `HostRuntime` needs a whole fleet and a probe; the plan is a pure function
    of the node's config (name, allow-list, `hard_threshold`) and the ceiling it
    forecasts evictions against. Building a real host for it would test the
    fixture, not the plan.
    """

    def __init__(self, cfg, *, ceiling_bytes: int = CEILING) -> None:
        self.cfg = cfg
        self.ceiling_bytes = ceiling_bytes


# ---------------------------------------------------------------------------
# The oracle: what the plan's own contract says a candidate is
# ---------------------------------------------------------------------------
def _candidates(models: Sequence[StubModel], allow: Sequence[str]) -> list[ModelInfo]:
    """The candidate set as `_pick_models` documents it.

    The node's allow-list (everything it reports when the list is empty) minus
    models without a size, because the curve is seconds per GB. Only the id and
    the size matter here: the residency is the other input of the plan, and the
    tests sample that separately.
    """
    return [ModelInfo(id=m.id, estimated_size=m.estimated_size)
            for m in models
            if (not allow or m.id in allow) and (m.estimated_size or 0) > 0]


def _span(models: Sequence[ModelInfo]) -> float:
    """Largest / smallest size in a set; 0.0 when fewer than two (or no size)."""
    sizes = [float(m.estimated_size or 0) for m in models]
    if len(sizes) < 2:
        return 0.0
    smallest = min(sizes)
    return max(sizes) / smallest if smallest > 0 else 0.0


#: The allow-lists the operator really runs. Each is one node of the fleet, and
#: each puts the plan in a different corner: the whole catalogue, the M5's
#: three, the M5's documented pair of one size class (docs/loading-state-live
#: section 10 -- the case that answered 409 until #4), and a node with one model.
ALLOW_LISTS: dict[str, tuple[str, ...]] = {
    "fleet": (),
    "narrow": ("Qwen3.5-9B-oQ4e-mtp", "Qwen3.8-Flash-Next-oQ4e-mtp",
               "Qwen3.5-122B-A10B-4bit"),
    "pair": ("Qwen3.8-Flash-Next-oQ4e-mtp", "Qwen3.5-122B-A10B-4bit"),
    "single": ("GLM-5.3-oQ4e-mtp",),
}

#: What the entry host (the M5) has resident while the worker is calibrated:
#: the operator's session model, the 9B and the converter. The plan treats these
#: as the models it would rather not load -- the cheapest way to evict a session.
ENTRY_LOADED: frozenset[str] = frozenset({
    REASONING, "Qwen3.5-9B-oQ4e-mtp", "MarkItDown",
})


def _sampled_residency(models: Sequence[StubModel], seed: int) -> set[str]:
    """A deterministic residency: none, a handful, or all of the catalogue.

    The extremes carry the defects: nothing resident is the node at boot (and
    the plan has only fresh models to choose from), everything resident is the
    fleet that locks its models to keep them there (#213). The sizes in between
    are the operator's usual mix.
    """
    rng = random.Random(seed)
    ids = [m.id for m in models]
    count = rng.choice([0, 1, 2, 3, 5, 8, len(ids)])
    return set(rng.sample(ids, count))


# ---------------------------------------------------------------------------
# Property 1: two sizes three apart, or a sentence that says why not
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("shape", sorted(ALLOW_LISTS))
@pytest.mark.parametrize("seed", range(8))
def test_a_plan_is_two_sizes_three_apart_or_a_reason(shape: str, seed: int) -> None:
    """Every residency of the fleet: a usable plan, or a refusal that names it.

    This is the property #213 broke. The old tests asserted the *mechanism* --
    "the locked model is in the plan", "the resident one is unloaded first" --
    and a mechanism assertion is satisfied by the wrong behaviour as long as it
    is written from the code. The property here says nothing about how the plan
    picks: it demands either two models `MIN_SIZE_RATIO` apart, or an error whose
    sentence names the missing condition. With the lock filter of #213 in place
    (every locked model removed from the candidates) the fleet's all-resident
    case produced a one-model plan and the sentence said the node "offers 1
    usable model(s)" -- a *true* sentence about a *wrong* candidate set, which is
    why the property also checks the plan against the catalogue it was given.
    """
    models = real_fleet()
    allow = ALLOW_LISTS[shape]
    node = _Node(host_config("A", "http://stub.invalid", models=list(allow)))
    loaded = _sampled_residency(models, seed)
    residency = _residency(models, loaded=loaded)

    plan = _pick_models(node, residency, set(ENTRY_LOADED), wanted=2)

    if plan.error is not None:
        # A refusal is allowed, but it has to be readable: the operator reads
        # this sentence in the dashboard's confirmation dialog, and it has to
        # name the node it is about.
        assert (plan.error.startswith("A offers")
                or " on A " in plan.error), plan.error
        assert ("usable model(s)" in plan.error
                or "differ by only" in plan.error), plan.error
        if shape == "single":
            assert "usable model(s)" in plan.error, plan.error
        if shape == "pair":
            assert "differ by only" in plan.error, plan.error
        # The reason has to be true of the catalogue: a plan that refuses
        # although two candidates span the range is the #213 defect, whatever
        # its sentence says.
        candidates = _candidates(models, allow)
        assert len(candidates) < 2 or _span(candidates) < MIN_SIZE_RATIO, plan.error
        return

    chosen = plan.models
    assert len(chosen) >= 2, chosen
    assert len({m.id for m in chosen}) == len(chosen), chosen
    assert _span(chosen) >= MIN_SIZE_RATIO, (
        f"{shape}/{seed}: {[m.id for m in chosen]} spans "
        f"{_span(chosen):.2f}x, a calibration needs {MIN_SIZE_RATIO:.0f}x")

    # Everything it names is a candidate of this node: in the allow-list, sized,
    # and a model the node actually reports. A plan built from a filtered list
    # that no longer describes the node is how #214 happened.
    candidates = _candidates(models, allow)
    by_id = {m.id: m for m in candidates}
    for model in chosen:
        assert model.id in by_id, f"{model.id} is not a candidate on this node"
        assert model.estimated_size == by_id[model.id].estimated_size

    # The entry host's models carry the operator's session. Taking both of them
    # is the one outcome the docstring calls a preference against -- allowed
    # only where the rest of the catalogue has no pair three apart to offer.
    if all(m.id in ENTRY_LOADED for m in chosen):
        rest = [m for m in candidates if m.id not in ENTRY_LOADED]
        assert not (len(rest) >= 2 and _span(rest) >= MIN_SIZE_RATIO), (
            f"{shape}/{seed}: the plan took two of the entry host's models "
            f"({[m.id for m in chosen]}) although {len(rest)} others span "
            f"{_span(rest):.1f}x")


# ---------------------------------------------------------------------------
# Property 2: a fleet that locks everything still gets measured (#213)
# ---------------------------------------------------------------------------
async def test_a_fleet_that_locks_every_model_is_still_measured(
        stub_factory, ripple_factory, tmp_path):
    """All five residents locked: the sweep measures them, it does not refuse.

    The lock guard exists so a *load* calibration cannot evict a pinned model.
    Applied to a decode sweep it refused the one job that loads nothing, so on a
    fleet that locks its models to keep them resident the curve stayed empty for
    good (#213). The property: with every model locked, a sweep still measures
    every resident model -- and the load half still refuses, because the lock
    keeps its meaning.
    """
    a = stub_factory(models=real_fleet())
    harness = await ripple_factory(_cfg(tmp_path, [
        host_config("A", a.url, node_id=a.state.node_id)], levels=2, samples=1))
    harness.ripple.proxy_client = FleetStreams(reasoning={REASONING},
                                               tokens=4, delay=0.01)
    for model in RESIDENT:
        harness.ripple.policy.set_lock(model)
    assert set(harness.host("A").locked_loaded()) == set(RESIDENT)

    started = await _post(harness, what="curve")
    assert started.status_code == 202, started.text
    assert sorted(started.json()["models"]) == sorted(RESIDENT), started.json()

    job = await _wait_job(harness)
    assert job["state"] == "done", job
    stored = CurveStore.load(tmp_path / "curve.json")
    for model in RESIDENT:
        points = stored.points(a.state.node_id, model)
        assert sorted(points) == [1.0, 2.0], f"{model} was not measured: {points}"
        assert points[1.0].rate > 0

    # Nothing was loaded or unloaded for it: a sweep takes nothing away.
    assert a.state.load_calls == [] and a.state.unload_calls == []
    # The lock still stops the job it was written for.
    refused = await harness.client.post("/admin/nodes/A/calibrate?what=load",
                                        headers=ADMIN)
    assert refused.status_code == 409, refused.text
    assert REASONING in refused.json()["error"]["message"]


# ---------------------------------------------------------------------------
# Property 3: a plan of unloaded models does not empty the sweep (#214)
# ---------------------------------------------------------------------------
async def test_a_plan_of_unloaded_models_leaves_the_sweep_its_residents(
        stub_factory, ripple_factory, tmp_path):
    """The plan names two models that are *not* resident, and the sweep still runs.

    `_pick_models` prefers models that are not loaded -- that is the point of a
    *load* measurement. Intersecting `plan.models` with the resident set (#214)
    therefore left nothing on exactly the fleet that keeps its models resident:
    35 catalogue entries, 5 resident, an empty intersection, a 409. The sweep's
    candidates come from residency; this asserts the two lists really do
    disagree on the fleet, so the test cannot pass by accident on a fixture
    where they happen to overlap.
    """
    a = stub_factory(models=real_fleet())
    harness = await ripple_factory(_cfg(tmp_path, [
        host_config("A", a.url, node_id=a.state.node_id)], levels=2, samples=1))
    harness.ripple.proxy_client = FleetStreams(reasoning={REASONING},
                                               tokens=4, delay=0.01)

    plan = (await _get(harness))["plan"]
    assert plan["error"] is None, plan
    assert len(plan["models"]) >= 2, plan
    # The live condition, reproduced: the plan prefers the models that are not
    # resident, so its list and the resident set do not overlap at all.
    assert not (set(plan["models"]) & set(RESIDENT)), plan

    started = await _post(harness, what="curve")
    assert started.status_code == 202, started.text
    assert sorted(started.json()["models"]) == sorted(RESIDENT), started.json()

    job = await _wait_job(harness)
    assert job["state"] == "done", job
    stored = CurveStore.load(tmp_path / "curve.json")
    assert sorted(stored.points(a.state.node_id, RESIDENT[0])) == [1.0, 2.0]


async def test_residents_outside_the_allow_list_are_refused_by_name(
        stub_factory, ripple_factory, tmp_path):
    """The other half of #214: nothing resident is servable, so say exactly that.

    The node's allow-list holds two models that are not resident. The plan is
    fine (they span 9.5x), so the refusal cannot be the plan's -- it has to be
    the sweep's own sentence, naming the reason, and it has to start nothing.
    """
    a = stub_factory(models=real_fleet())
    harness = await ripple_factory(_cfg(tmp_path, [
        host_config("A", a.url, node_id=a.state.node_id,
                    models=["GLM-5.3-oQ4e-mtp", "Qwen3.5-72B-oQ4e-mtp"])],
        levels=2, samples=1))

    refused = await _post(harness, what="curve")
    assert refused.status_code == 409, refused.text
    message = refused.json()["error"]["message"]
    assert "no resident model on A" in message, message
    assert "already loaded" in message, message
    assert (await _get(harness))["job"] is None


# ---------------------------------------------------------------------------
# The end-to-end run: the real fleet shape, through the real endpoint
# ---------------------------------------------------------------------------
class FleetStreams(FakeStreams):
    """`FakeStreams` that answers in the field each model really decodes into.

    The live fleet's DeepSeek writes `reasoning_content` and no `content` inside
    the budget (#215); every other model writes `content`. A fake that serves
    one field for all of them cannot tell a sweep that reads both from one that
    reads `content` only -- which is exactly why #215 was invisible: the string
    `reasoning_content` did not occur once in the test tree.

    A model's streams are all open at once and one model at a time, so setting
    the field per request is safe.
    """

    def __init__(self, *, reasoning: Iterable[str], **kwargs) -> None:
        super().__init__(**kwargs)
        self.reasoning = set(reasoning)
        self.fields: dict[str, set[str]] = {}

    async def send(self, req, *, stream: bool = False):
        model = req["body"]["model"]
        self.field = "reasoning_content" if model in self.reasoning else "content"
        self.fields.setdefault(model, set()).add(self.field)
        return await super().send(req, stream=stream)


async def test_a_sweep_over_the_real_fleet_stores_points_for_every_model(
        stub_factory, ripple_factory, tmp_path):
    """One run through `POST ...?what=curve`: no 409, points, reasoning deltas.

    The shape the two-stub fixture could not produce: five resident models out
    of 35, one of them reasoning-only, some pinned, some locked. The sweep must
    accept the node, measure every resident model, and take DeepSeek's tokens
    out of `reasoning_content` -- if it read `content` alone, DeepSeek's levels
    would be skipped and the curve would be missing exactly the model the
    operator uses.
    """
    a = stub_factory(models=real_fleet())
    fake = FleetStreams(reasoning={REASONING}, tokens=5, delay=0.01)
    harness = await ripple_factory(_cfg(tmp_path, [
        host_config("A", a.url, node_id=a.state.node_id)], levels=2, samples=1))
    harness.ripple.proxy_client = fake
    for model in LOCKED:
        harness.ripple.policy.set_lock(model)

    started = await _post(harness, what="curve")
    assert started.status_code == 202, started.text
    assert sorted(started.json()["models"]) == sorted(RESIDENT), started.json()
    # A sweep loads and unloads nothing, whatever the plan would have done.
    assert started.json()["unloads"] == [] and started.json()["evicts"] == []

    job = await _wait_job(harness)
    assert job["state"] == "done", job
    assert all(row["state"] == "done" for row in job["curve"]["levels"]), job["curve"]
    # Every resident model has a row in the job, the reasoning one included.
    assert sorted(job["curve"]["results"]) == sorted(RESIDENT), job["curve"]["results"]

    stored = CurveStore.load(tmp_path / "curve.json")
    assert stored.error is None
    for model in RESIDENT:
        points = stored.points(a.state.node_id, model)
        assert sorted(points) == [1.0, 2.0], f"{model}: {points}"
        assert all(point.rate > 0 for point in points.values()), points

    # The reasoning model answered out of `reasoning_content` only -- and that
    # is the whole of #215: the rate came from a field the old test tree never
    # wrote, and it still arrived.
    assert fake.fields[REASONING] == {"reasoning_content"}
    assert "content" in fake.fields["Qwen3.5-9B-oQ4e-mtp"]
    # Nothing was moved: a locked, resident model is measured, not unloaded.
    assert a.state.load_calls == [] and a.state.unload_calls == []
    # The node is back in service: the maintenance window was the job's own.
    assert harness.host("A").maintenance is None
