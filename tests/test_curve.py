"""The persisted curve: what a restart is allowed to remember (issue #210).

`HostRuntime.curve()` reads the SeriesRing — an hour of 5 s buckets in memory —
and a level only becomes a point after `CURVE_MIN_BUCKETS` clean buckets. Both
facts are right for a chart and wrong for a decision: every restart started the
optimizer from "no curve", so `placement.decide_migration` answered `no_curve`
for hours and nothing ever moved.

These tests pin the store's contract, not its implementation: a missing file is
an empty store, a corrupt one is an empty store *plus a sentence* and is left
on disk, a live point outranks the file at the same level, and a repeated live
measurement is a mean rather than the last sample. The merge with the ring lives
in `tests/test_hosts.py`, where the host is the subject.
"""

from __future__ import annotations

import json
import re
import stat

from ripple.curve import CurveStore

STAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


# ---------------------------------------------------------------------------
# Reading a file that may not be there, or may be damaged
# ---------------------------------------------------------------------------
def test_a_missing_file_is_an_empty_store_not_an_error(tmp_path):
    """A fresh installation has no curve, and that is a state, not a fault."""
    path = tmp_path / "curve.json"
    store = CurveStore.load(path)

    assert store.points("m5", "qwen") == {}
    assert store.models("m5") == []
    assert store.error is None
    assert store.merge("m5", "qwen", {2.0: 60.0}) == {2.0: 60.0}
    assert not path.exists()


def test_a_corrupt_file_is_refused_with_a_sentence_and_left_on_disk(tmp_path):
    """RIPPLE must start; the operator must be able to look at the damage.

    The ring still answers, so the fallback is the hour of live buckets — the
    same as before #210. Rewriting the file on load would destroy the only copy
    of what was measured, and nothing here is allowed to do that.
    """
    path = tmp_path / "curve.json"
    path.write_text('{"version": 1, "nodes": {"m5": ', encoding="utf-8")

    store = CurveStore.load(path)

    assert store.points("m5", "qwen") == {}
    assert store.error and "curve.json" in store.error
    assert "unreadable" in store.error
    # Untouched, byte for byte.
    assert path.read_text(encoding="utf-8") == '{"version": 1, "nodes": {"m5": '


def test_a_json_document_that_is_not_a_curve_is_refused_the_same_way(tmp_path):
    """Parsing is not the same as being a curve file; both fail the same way."""
    path = tmp_path / "curve.json"
    path.write_text("[1, 2, 3]", encoding="utf-8")

    store = CurveStore.load(path)

    assert store.error and "no 'nodes' mapping" in store.error
    assert store.points("m5", "qwen") == {}


def test_a_broken_row_does_not_cost_the_node_its_other_levels(tmp_path):
    """A hand-edited file is the likely damage; one bad entry is not the file."""
    path = tmp_path / "curve.json"
    path.write_text(json.dumps({"version": 1, "nodes": {"m5": {"qwen": {
        "1": {"rate": 71.2, "samples": 4,
              "measured_at": "2026-12-05T10:00:00Z", "source": "live"},
        "2": {"rate": "fast", "samples": 2},
        "3": {"samples": 2},
        "four": {"rate": 50.0, "samples": 1},
    }}}}), encoding="utf-8")

    store = CurveStore.load(path)

    assert store.error is None
    assert list(store.points("m5", "qwen")) == [1.0]
    assert store.points("m5", "qwen")[1.0].rate == 71.2


# ---------------------------------------------------------------------------
# The merge the host asks for
# ---------------------------------------------------------------------------
def test_a_live_point_beats_the_persisted_one_at_the_same_level():
    """The file is what the node measured *before*; the ring is what it does now.

    A restarted node whose ring already measured a level must not be priced with
    the number from the previous process — that is the whole point of "live wins
    per level".
    """
    store = CurveStore()
    store.record("m5", "qwen", 1, 71.2, 4)
    store.record("m5", "qwen", 2, 60.0, 4)

    merged = store.merge("m5", "qwen", {1.0: 77.4})

    assert merged == {1.0: 77.4, 2.0: 60.0}


def test_the_persisted_curve_fills_a_level_the_ring_has_none_for():
    """The migration case: a move is priced at `n = 5`, the ring never saw it."""
    store = CurveStore()
    store.record("m5", "qwen", 1, 77.4, 6)
    store.record("m5", "qwen", 5, 30.0, 3)

    merged = store.merge("m5", "qwen", {1.0: 80.0})

    assert merged == {1.0: 80.0, 5.0: 30.0}


def test_a_live_level_is_a_bounded_rolling_window():
    """Issue #330: the store must not average over all samples ever.

    One old level at 10 tok/s with a full window, then a full window at
    20 tok/s: the point is 20, not the lifetime mean of 15. And the sample
    count stays capped instead of growing without bound.
    """
    from ripple.curve import SAMPLE_CAP

    store = CurveStore()
    store.record("m5", "qwen", 1, 10.0, SAMPLE_CAP)
    point = store.record("m5", "qwen", 1, 20.0, SAMPLE_CAP)

    assert point.rate == 20.0
    assert point.samples == SAMPLE_CAP

    for _ in range(SAMPLE_CAP):
        point = store.record("m5", "qwen", 1, 20.0, 1)
    assert point.samples == SAMPLE_CAP
    assert point.rate == 20.0


def test_the_sample_window_is_stored_apart_from_the_write_stamp(tmp_path):
    """`measured_at` is the write, `last_sample_at` the newest sample window."""
    path = tmp_path / "curve.json"
    store = CurveStore(path)
    point = store.record("m5", "qwen", 1, 71.2, 4,
                         measured_at="2026-12-05T10:00:00Z",
                         last_sample_at="2026-12-05T09:59:55Z")

    assert point.measured_at == "2026-12-05T10:00:00Z"
    assert point.last_sample_at == "2026-12-05T09:59:55Z"
    assert store.save() is True
    again = CurveStore.load(path).points("m5", "qwen")[1.0]
    assert again.last_sample_at == "2026-12-05T09:59:55Z"


def test_the_merge_is_keyed_by_float_levels_and_sorted():
    """`curve()` has always answered float keys in level order; keep it."""
    store = CurveStore()
    store.record("m5", "qwen", 2, 60.0, 3)
    store.record("m5", "qwen", 1, 70.0, 3)

    assert list(store.merge("m5", "qwen", {})) == [1.0, 2.0]


# ---------------------------------------------------------------------------
# Recording
# ---------------------------------------------------------------------------
def test_a_repeated_live_record_is_a_weighted_mean_over_its_samples():
    """The ring files the same level every minute; the file keeps the mean.

    Last-writer-wins would make one slow minute the node's price. Weighting by
    the bucket count is what lets a long measurement outrank a short one.
    """
    store = CurveStore()
    store.record("m5", "qwen", 1, 70.0, 3)
    point = store.record("m5", "qwen", 1, 80.0, 1)

    assert point.rate == 72.5          # (70·3 + 80·1) / 4
    assert point.samples == 4
    assert store.points("m5", "qwen")[1.0].rate == 72.5


def test_a_calibration_point_replaces_and_is_replaced_by_live():
    """A calibration run is one measurement, not another sample in the stream.

    Averaging a controlled run into the live mean would invent a rate neither
    measured; the later live point is the fresher truth and simply takes over.
    """
    store = CurveStore()
    store.record("m5", "qwen", 2, 50.0, 2, source="calibration")
    store.record("m5", "qwen", 2, 55.0, 2, source="calibration")
    assert store.points("m5", "qwen")[2.0].rate == 55.0
    assert store.points("m5", "qwen")[2.0].samples == 2

    store.record("m5", "qwen", 2, 61.0, 3, source="live")
    point = store.points("m5", "qwen")[2.0]
    assert (point.rate, point.samples, point.source) == (61.0, 3, "live")


# ---------------------------------------------------------------------------
# Writing the file
# ---------------------------------------------------------------------------
def test_the_file_shape_is_the_one_the_next_process_reads(tmp_path):
    """The document is a contract between two runs, so its shape is pinned.

    Levels are strings because JSON object keys are, and `measured_at` is a
    second-resolution UTC stamp — readable in an editor and sortable in a shell.
    """
    path = tmp_path / "curve.json"
    store = CurveStore(path)
    store.record("m5", "qwen", 1, 71.2, 4)
    store.record("m5", "qwen", 2, 60.0, 3, source="calibration")
    assert store.save() is True

    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["version"] == 1
    assert list(raw["nodes"]["m5"]["qwen"]) == ["1", "2"]
    first = raw["nodes"]["m5"]["qwen"]["1"]
    assert first["rate"] == 71.2
    assert first["samples"] == 4
    assert first["source"] == "live"
    assert STAMP.match(first["measured_at"])
    assert raw["nodes"]["m5"]["qwen"]["2"]["source"] == "calibration"
    # Operator state next to a running proxy: nobody else may read it.
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_a_save_leaves_no_partial_file_behind(tmp_path):
    """Atomic means the sibling temp file is gone and the JSON is complete.

    A reader (or the next start) must never find half a document, which is what
    writing the target in place would leave after a kill.
    """
    path = tmp_path / "curve.json"
    store = CurveStore(path)
    store.record("m5", "qwen", 1, 71.2, 4)

    assert store.save() is True

    assert not path.with_name("curve.json.tmp").exists()
    assert json.loads(path.read_text(encoding="utf-8"))["nodes"]["m5"]["qwen"]
    # A round trip is the real proof the shape is loadable.
    again = CurveStore.load(path)
    assert again.error is None
    assert again.points("m5", "qwen")[1.0].rate == 71.2


def test_a_failed_write_keeps_the_previous_document(tmp_path):
    """The old file is the last good measurement; a failed save must not cost it."""
    path = tmp_path / "curve.json"
    store = CurveStore(path)
    store.record("m5", "qwen", 1, 71.2, 4)
    store.save()
    before = path.read_text(encoding="utf-8")

    # The temp path is occupied by a directory, so the write itself fails.
    path.with_name("curve.json.tmp").mkdir()
    store.record("m5", "qwen", 1, 90.0, 1)
    assert store.save(now=1_000_000_000.0) is False

    assert path.read_text(encoding="utf-8") == before
    # And the point is not lost: it stays in memory for the next attempt.
    assert store.dirty is True


def test_the_store_writes_at_most_once_per_window(tmp_path):
    """One store serves the fleet; every host flushing must not mean every host writes."""
    path = tmp_path / "curve.json"
    store = CurveStore(path)
    store.record("m5", "qwen", 1, 71.2, 4)

    assert store.save(now=100.0) is True
    store.record("m5", "qwen", 2, 60.0, 3)
    assert store.save(now=101.0) is False           # inside the 5 s window
    assert "2" not in json.loads(path.read_text(encoding="utf-8"))["nodes"]["m5"]["qwen"]
    # The skip did not lose the point — the next window carries it.
    assert store.save(now=106.0) is True
    assert "2" in json.loads(path.read_text(encoding="utf-8"))["nodes"]["m5"]["qwen"]


def test_an_untouched_store_does_not_rewrite_the_file(tmp_path):
    """Nothing changed means nothing to write, whatever the clock says."""
    path = tmp_path / "curve.json"
    store = CurveStore(path)
    store.record("m5", "qwen", 1, 71.2, 4)
    assert store.save(now=100.0) is True

    assert store.save(now=200.0) is False


def test_a_calibration_point_lands_despite_the_write_window(tmp_path):
    """A finished run is not a host tick: its point must reach the disk now.

    The live flush writes every minute from every host; a run that finished one
    second after one of those writes must not wait for the next window — it is
    expensive work and the operator is waiting for the answer.
    """
    path = tmp_path / "curve.json"
    store = CurveStore(path)
    store.record("m5", "qwen", 1, 71.2, 4)
    assert store.save(now=100.0) is True

    store.record("m5", "qwen", 2, 60.0, 2, source="calibration")
    assert store.save(now=101.0) is True
    assert "2" in json.loads(path.read_text(encoding="utf-8"))["nodes"]["m5"]["qwen"]
