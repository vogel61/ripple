"""The planned resident size of a model on a node (issue #318).

oMLX 0.8.x can keep parts of a model on SSD (DeepSeek V4.1 Engram tables, Qwen4
PLE tables, hy4 Engram, MoE expert offload). Its own admission compares the
**planned resident** bytes against the machine's ceiling, while RIPPLE's
`estimated_size` is the full checkpoint. This module holds that value in one
place so `/healthz` (issue #318) and the forecast (issue #319) read the same
answer.

The precedence is a contract with oMLX's payloads, not a heuristic:

1. a loaded model's `resident_estimated_size` from `/v1/models/status` is the
   runtime plan;
2. an unloaded model's `resident_estimated_size` only when it differs from
   `estimated_size` (before jundot/omlx#6669 it repeats the full estimate);
3. the admin table bytes from `/admin/api/models`, which already include the
   expert savings when `moe_expert_offload_enabled` is true — never discount
   them a second time;
4. the full `estimated_size`.

`uncertain` is true only when offload is known active but oMLX publishes no
byte figure for it: `moe_expert_offload_enabled` on a model without a table
family, or `hy4_engram_ssd_offload` requested on a supported model.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - import cycle guard for typing only
    from .backends import ModelInfo


#: The `source` values `SizeEstimate` carries.
SIZE_SOURCES = ("runtime", "offload", "estimate", "unknown")


@dataclass(frozen=True)
class OffloadInfo:
    """One model's SSD-offload facts from `GET /admin/api/models` (issue #318).

    The admin list publishes `*_supported` flags on every model with false/0 for
    unrelated families, so the byte table is chosen by the supported flag at
    parse time and never by `config_model_type`. `present` is False for a row
    with none of the offload keys — an older oMLX — which is how the host tells
    `absent` from `available`.

    The table bytes are oMLX's own numbers: when `moe_expert_offload_enabled`
    is true, `admin/routes.py` has already folded the expert savings into them,
    so they are used as they arrive.
    """

    present: bool = False
    #: `deepseek_v41_engram` or `qwen4_ple` when that family is supported.
    table_family: str | None = None
    table_forced: bool = False
    table_requested: bool = False
    table_resident_bytes: int | None = None
    table_mmap_bytes: int | None = None
    #: hy4 publishes only a support flag, no byte figure.
    hy4_engram_supported: bool = False
    hy4_engram_requested: bool = False
    #: MoE families without a table publish only the flag and the settings.
    moe_expert_offload_supported: bool = False
    moe_expert_offload_enabled: bool = False
    moe_offload_allows_mtp: bool = False
    moe_expert_offload_resident_fraction: float | None = None
    mtp_enabled: bool | None = None


@dataclass(frozen=True)
class SizeEstimate:
    """A planned resident size and where it came from (issue #318).

    `bytes` is None only when the node published no size at all (`unknown`);
    a zero counts as no size, because oMLX never reports 0 bytes for a real
    model and the older callers read `not estimated_size` as "no size".
    `source` is one of `runtime` | `offload` | `estimate` | `unknown`.
    `uncertain` marks a known-active offload with no byte figure: the value is
    the full `estimated_size` and the forecast must keep using it (#319).
    """

    bytes: int | None
    source: str
    uncertain: bool


def _offload_active_without_bytes(offload: OffloadInfo | None) -> bool:
    """Is offload known active on a model that published no byte figure?

    Only the two gaps oMLX leaves today: MoE expert offload on a family without
    a table, and hy4 Engram (support flag only). An unavailable admin read is
    not this — that is the host-level `offload_state` (issue #318).
    """
    if offload is None:
        return False
    if offload.moe_expert_offload_enabled:
        return True
    if offload.hy4_engram_supported and offload.hy4_engram_requested:
        return True
    return False


def derive_resident_size(info: ModelInfo | None,
                         offload: OffloadInfo | None) -> SizeEstimate:
    """The planned resident size for one (host, model), and its source.

    Pure: no I/O, no clock, no state. `info` is the `/v1/models/status` row (or
    None when the node does not carry the model); `offload` is the matching
    `OffloadInfo` from `/admin/api/models` (or None when the admin list is
    unreadable or absent).
    """
    if info is None:
        return SizeEstimate(bytes=None, source="unknown", uncertain=False)

    resident = info.resident_estimated_size
    if resident is not None and resident > 0:
        # A loaded model's runtime plan is authoritative even when it equals
        # `estimated_size`; an unloaded row only differs once oMLX implements
        # jundot/omlx#6669, so an equal value is the old repeated estimate.
        if info.loaded or resident != info.estimated_size:
            return SizeEstimate(bytes=resident, source="runtime", uncertain=False)

    if offload is not None and offload.table_family is not None:
        table_resident = offload.table_resident_bytes
        table_mmap = offload.table_mmap_bytes
        if (table_resident is not None and table_resident > 0
                and table_mmap is not None and table_mmap > 0):
            if offload.table_forced or offload.table_requested:
                return SizeEstimate(bytes=table_mmap, source="offload",
                                    uncertain=False)
            return SizeEstimate(bytes=table_resident, source="offload",
                                uncertain=False)

    uncertain = _offload_active_without_bytes(offload)
    if info.estimated_size is not None and info.estimated_size > 0:
        return SizeEstimate(bytes=info.estimated_size, source="estimate",
                            uncertain=uncertain)
    return SizeEstimate(bytes=None, source="unknown", uncertain=uncertain)
