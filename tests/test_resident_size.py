"""`derive_resident_size`: the full precedence matrix (issue #318).

Pure function, no I/O. The cases are the contract with oMLX's two payloads:

- `/v1/models/status` carries `resident_estimated_size` (authoritative for a
  loaded model; for an unloaded model only once it differs from
  `estimated_size`, the jundot/omlx#6669 future);
- `/admin/api/models` carries the table bytes, which are the planned resident
  size when the model's family is supported and offload is forced/requested
  (mmap) or off (resident), and already include expert savings;
- otherwise the full `estimated_size`, marked `uncertain` only when offload is
  known active without a byte figure (MoE expert offload without a table, hy4
  Engram requested on a supported model);
- no size at all is `unknown`, never 0.
"""

from __future__ import annotations

import pytest

from ripple.backends import ModelInfo
from ripple.sizes import OffloadInfo, SizeEstimate, derive_resident_size

GB = 10**9


def _model(*, loaded: bool = False, estimated: int | None = 100 * GB,
           resident: int | None = None, source_model_id: str = "") -> ModelInfo:
    return ModelInfo(id="m", loaded=loaded, estimated_size=estimated,
                     resident_estimated_size=resident,
                     source_model_id=source_model_id)


def _table(*, family: str | None = "deepseek_v41_engram",
           forced: bool = False, requested: bool = False,
           resident: int | None = 60 * GB, mmap: int | None = 30 * GB,
           **overrides) -> OffloadInfo:
    fields = dict(present=True, table_family=family, table_forced=forced,
                  table_requested=requested, table_resident_bytes=resident,
                  table_mmap_bytes=mmap)
    fields.update(overrides)
    return OffloadInfo(**fields)


# -- 1. the runtime plan from /v1/models/status -----------------------------
def test_a_loaded_model_uses_its_runtime_resident_plan() -> None:
    """A loaded model's `resident_estimated_size` is oMLX's own runtime plan.

    It wins over the admin table even when that table says offload is forced:
    the status row is what the engine actually holds resident right now.
    """
    estimate = derive_resident_size(
        _model(loaded=True, estimated=187 * GB, resident=79 * GB),
        _table(forced=True, resident=100 * GB, mmap=50 * GB))
    assert estimate == SizeEstimate(bytes=79 * GB, source="runtime",
                                    uncertain=False)


def test_a_loaded_model_with_resident_equal_to_estimated_is_still_runtime() -> None:
    """The loaded flag makes `resident_estimated_size` authoritative, even equal."""
    estimate = derive_resident_size(
        _model(loaded=True, estimated=100 * GB, resident=100 * GB),
        _table(forced=True, resident=60 * GB, mmap=30 * GB))
    assert estimate == SizeEstimate(bytes=100 * GB, source="runtime",
                                    uncertain=False)


def test_a_loaded_model_without_the_field_falls_back_to_the_admin_table() -> None:
    estimate = derive_resident_size(
        _model(loaded=True, estimated=100 * GB, resident=None),
        _table(forced=True, resident=60 * GB, mmap=30 * GB))
    assert estimate == SizeEstimate(bytes=30 * GB, source="offload",
                                    uncertain=False)


def test_an_unloaded_model_uses_the_runtime_plan_only_when_it_differs() -> None:
    """The #6669 future: an unloaded row's plan differs from the full estimate."""
    estimate = derive_resident_size(
        _model(loaded=False, estimated=100 * GB, resident=45 * GB),
        _table(forced=True, resident=60 * GB, mmap=30 * GB))
    assert estimate == SizeEstimate(bytes=45 * GB, source="runtime",
                                    uncertain=False)


def test_an_unloaded_model_repeating_estimated_is_not_a_runtime_plan() -> None:
    """Before jundot/omlx#6669 the status row repeats the full checkpoint size.

    Treating that as `runtime` would claim the node has a plan it does not
    have; the admin table (or the estimate) is the real answer.
    """
    equal = derive_resident_size(
        _model(loaded=False, estimated=100 * GB, resident=100 * GB),
        _table(forced=True, resident=60 * GB, mmap=30 * GB))
    assert equal == SizeEstimate(bytes=30 * GB, source="offload",
                                 uncertain=False)

    no_table = derive_resident_size(
        _model(loaded=False, estimated=100 * GB, resident=100 * GB), None)
    assert no_table == SizeEstimate(bytes=100 * GB, source="estimate",
                                    uncertain=False)


def test_an_unloaded_model_without_the_field_uses_the_admin_table() -> None:
    estimate = derive_resident_size(
        _model(loaded=False, estimated=100 * GB, resident=None),
        _table(forced=False, requested=False, resident=60 * GB, mmap=30 * GB))
    assert estimate == SizeEstimate(bytes=60 * GB, source="offload",
                                    uncertain=False)


# -- 2. the admin table bytes ------------------------------------------------
@pytest.mark.parametrize("family", ["deepseek_v41_engram", "qwen4_ple"])
def test_a_forced_table_uses_mmap_bytes(family: str) -> None:
    estimate = derive_resident_size(
        _model(), _table(family=family, forced=True, requested=False))
    assert estimate == SizeEstimate(bytes=30 * GB, source="offload",
                                    uncertain=False)


@pytest.mark.parametrize("family", ["deepseek_v41_engram", "qwen4_ple"])
def test_a_requested_table_uses_mmap_bytes(family: str) -> None:
    """The setting alone requests the SSD offload, without `forced`."""
    estimate = derive_resident_size(
        _model(), _table(family=family, forced=False, requested=True))
    assert estimate == SizeEstimate(bytes=30 * GB, source="offload",
                                    uncertain=False)


@pytest.mark.parametrize("family", ["deepseek_v41_engram", "qwen4_ple"])
def test_a_supported_table_with_offload_off_uses_resident_bytes(family: str) -> None:
    estimate = derive_resident_size(
        _model(), _table(family=family, forced=False, requested=False))
    assert estimate == SizeEstimate(bytes=60 * GB, source="offload",
                                    uncertain=False)


def test_an_unsupported_table_falls_back_to_the_estimate() -> None:
    """A model with neither family supported has no table bytes to use."""
    estimate = derive_resident_size(
        _model(estimated=100 * GB),
        _table(family=None, resident=60 * GB, mmap=30 * GB))
    assert estimate == SizeEstimate(bytes=100 * GB, source="estimate",
                                    uncertain=False)


@pytest.mark.parametrize("resident,mmap", [(0, 30 * GB), (60 * GB, 0),
                                           (None, 30 * GB), (60 * GB, None)])
def test_a_table_needs_both_byte_figures_above_zero(resident, mmap) -> None:
    """Zero/absent is "no figure", not a zero-byte plan."""
    estimate = derive_resident_size(
        _model(estimated=100 * GB),
        _table(forced=True, resident=resident, mmap=mmap))
    assert estimate == SizeEstimate(bytes=100 * GB, source="estimate",
                                    uncertain=False)


def test_a_forced_table_without_bytes_is_not_uncertain() -> None:
    """`uncertain` is only the MoE/hy4 gap, not a malformed forced table."""
    estimate = derive_resident_size(
        _model(estimated=100 * GB),
        _table(forced=True, resident=0, mmap=0))
    assert estimate == SizeEstimate(bytes=100 * GB, source="estimate",
                                    uncertain=False)


# -- 3. admin absent / unavailable ------------------------------------------
def test_an_absent_admin_read_falls_back_to_the_estimate() -> None:
    estimate = derive_resident_size(_model(estimated=100 * GB), None)
    assert estimate == SizeEstimate(bytes=100 * GB, source="estimate",
                                    uncertain=False)


def test_an_all_default_offload_row_is_the_same_as_absent() -> None:
    """An older oMLX row has no offload keys (`present=False`)."""
    estimate = derive_resident_size(_model(estimated=100 * GB), OffloadInfo())
    assert estimate == SizeEstimate(bytes=100 * GB, source="estimate",
                                    uncertain=False)


def test_an_unavailable_admin_read_is_not_uncertain() -> None:
    """The host-level `unavailable` state is not a per-model uncertainty.

    The caller passes None (or keeps the last map); the pure function only
    sees the rows it was given and must not invent an uncertainty flag.
    """
    for offload in (None, OffloadInfo(present=False)):
        estimate = derive_resident_size(_model(estimated=100 * GB), offload)
        assert estimate.uncertain is False
        assert estimate.source == "estimate"


# -- 4. the uncertainty gap --------------------------------------------------
def test_expert_only_offload_is_uncertain() -> None:
    """MoE expert offload on a family without a table has no byte figure."""
    offload = OffloadInfo(present=True, moe_expert_offload_supported=True,
                          moe_expert_offload_enabled=True)
    estimate = derive_resident_size(_model(estimated=100 * GB), offload)
    assert estimate == SizeEstimate(bytes=100 * GB, source="estimate",
                                    uncertain=True)


def test_expert_offload_with_a_table_uses_the_table_and_is_not_uncertain() -> None:
    """The v41/qwen4 bytes already include the expert savings (no discount)."""
    offload = _table(forced=True, resident=60 * GB, mmap=30 * GB,
                     moe_expert_offload_supported=True,
                     moe_expert_offload_enabled=True)
    estimate = derive_resident_size(_model(estimated=100 * GB), offload)
    assert estimate == SizeEstimate(bytes=30 * GB, source="offload",
                                    uncertain=False)


def test_expert_offload_off_is_not_uncertain() -> None:
    offload = OffloadInfo(present=True, moe_expert_offload_supported=True,
                          moe_expert_offload_enabled=False)
    estimate = derive_resident_size(_model(estimated=100 * GB), offload)
    assert estimate == SizeEstimate(bytes=100 * GB, source="estimate",
                                    uncertain=False)


def test_hy4_requested_on_a_supported_model_is_uncertain() -> None:
    """hy4 publishes only a support flag — requested means active, no bytes."""
    offload = OffloadInfo(present=True, hy4_engram_supported=True,
                          hy4_engram_requested=True)
    estimate = derive_resident_size(_model(estimated=100 * GB), offload)
    assert estimate == SizeEstimate(bytes=100 * GB, source="estimate",
                                    uncertain=True)


def test_hy4_supported_but_not_requested_is_not_uncertain() -> None:
    offload = OffloadInfo(present=True, hy4_engram_supported=True,
                          hy4_engram_requested=False)
    estimate = derive_resident_size(_model(estimated=100 * GB), offload)
    assert estimate == SizeEstimate(bytes=100 * GB, source="estimate",
                                    uncertain=False)


def test_hy4_requested_on_an_unsupported_model_is_not_uncertain() -> None:
    offload = OffloadInfo(present=True, hy4_engram_supported=False,
                          hy4_engram_requested=True)
    estimate = derive_resident_size(_model(estimated=100 * GB), offload)
    assert estimate == SizeEstimate(bytes=100 * GB, source="estimate",
                                    uncertain=False)


def test_a_runtime_plan_beats_the_uncertainty_gap() -> None:
    """A loaded model with a runtime plan has a byte figure — not uncertain."""
    offload = OffloadInfo(present=True, moe_expert_offload_supported=True,
                          moe_expert_offload_enabled=True)
    estimate = derive_resident_size(
        _model(loaded=True, estimated=100 * GB, resident=70 * GB), offload)
    assert estimate == SizeEstimate(bytes=70 * GB, source="runtime",
                                    uncertain=False)


# -- 5. no size at all -------------------------------------------------------
def test_no_size_anywhere_is_unknown_not_zero() -> None:
    estimate = derive_resident_size(_model(estimated=None), None)
    assert estimate == SizeEstimate(bytes=None, source="unknown",
                                    uncertain=False)


def test_a_missing_model_info_is_unknown() -> None:
    estimate = derive_resident_size(None, _table(forced=True))
    assert estimate == SizeEstimate(bytes=None, source="unknown",
                                    uncertain=False)


def test_a_table_can_supply_a_size_when_the_estimate_is_missing() -> None:
    estimate = derive_resident_size(
        _model(estimated=None), _table(forced=True, resident=60 * GB, mmap=30 * GB))
    assert estimate == SizeEstimate(bytes=30 * GB, source="offload",
                                    uncertain=False)


def test_a_zero_estimate_counts_as_no_size() -> None:
    """0 is the stub default and never a measurement: unknown, not 0 bytes.

    `hosts._forecast` read `not info.estimated_size` before #319; a 0 from an
    older node or a stub must not turn into "fits" (#319 follow-up).
    """
    estimate = derive_resident_size(_model(estimated=0), None)
    assert estimate == SizeEstimate(bytes=None, source="unknown",
                                    uncertain=False)


def test_a_zero_resident_plan_falls_back_to_the_table() -> None:
    estimate = derive_resident_size(
        _model(loaded=True, resident=0),
        _table(forced=True, resident=60 * GB, mmap=30 * GB))
    assert estimate == SizeEstimate(bytes=30 * GB, source="offload",
                                    uncertain=False)


# -- 6. profile rows ---------------------------------------------------------
def test_a_profile_row_derives_from_the_row_and_the_metadata_given() -> None:
    """The pure function does not look up `source_model_id`; the host does.

    A profile row repeats the base model's size fields, so with the base
    model's OffloadInfo passed in it gets the base model's plan and never
    doubles it.
    """
    profile = _model(loaded=False, estimated=100 * GB, resident=None,
                     source_model_id="X")
    base_offload = _table(forced=True, resident=60 * GB, mmap=30 * GB)
    estimate = derive_resident_size(profile, base_offload)
    assert estimate == SizeEstimate(bytes=30 * GB, source="offload",
                                    uncertain=False)


def test_an_uncertain_row_still_reports_the_full_estimate() -> None:
    """Issue B relies on this: uncertain means the value is `estimated_size`."""
    offload = OffloadInfo(present=True, moe_expert_offload_supported=True,
                          moe_expert_offload_enabled=True)
    estimate = derive_resident_size(_model(estimated=100 * GB), offload)
    assert estimate.bytes == 100 * GB
    assert estimate.source == "estimate"
    assert estimate.uncertain is True
