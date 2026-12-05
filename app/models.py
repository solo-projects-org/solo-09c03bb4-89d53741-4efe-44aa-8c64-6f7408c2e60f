"""Pydantic 请求/响应模型。"""
from __future__ import annotations

from typing import List, Literal, Optional

from pydantic import BaseModel, Field, model_validator

#: 格值：水 / 陆 / 未判
Cell = Literal["water", "land", "unknown"]
WATER = "water"
LAND = "land"
UNKNOWN = "unknown"
KNOWN = (WATER, LAND)
MAX_SIDE = 128


class Offset(BaseModel):
    """整格偏移：待校图 (x, y) 叠加 (dx, dy) 后与基准图同坐标对齐。"""

    dx: int
    dy: int


class MapIn(BaseModel):
    """上报一张图（基准图或待校图）。

    cells 为按行优先（row-major）展开的一维数组，长度必须等于 width*height，
    每边长度均在 1..128 格之间。
    """

    kind: Literal["base", "target"]
    width: int = Field(ge=1, le=MAX_SIDE)
    height: int = Field(ge=1, le=MAX_SIDE)
    cells: List[Cell]

    @model_validator(mode="after")
    def _check_cells_length(self) -> "MapIn":
        if len(self.cells) != self.width * self.height:
            raise ValueError(
                f"cells 长度 {len(self.cells)} 与 width*height="
                f"{self.width * self.height} 不一致"
            )
        return self


class MapOut(BaseModel):
    id: int
    kind: Literal["base", "target"]
    version: int
    width: int
    height: int
    cells: List[Cell]
    created_at: str


class TrialIn(BaseModel):
    """一次试算请求：基准图与待校图使用各自当前版本。"""

    offsets: List[Offset]

    @model_validator(mode="after")
    def _dedupe_offsets(self) -> "TrialIn":
        # 同一偏移重复列出没有意义，按首次出现顺序去重。
        seen: set[tuple[int, int]] = set()
        unique: List[Offset] = []
        for off in self.offsets:
            key = (off.dx, off.dy)
            if key not in seen:
                seen.add(key)
                unique.append(off)
        # offsets 允许为空（结果必然是无剩余偏移），不在此处拒绝。
        self.offsets = unique
        return self


class ExcludedOffset(BaseModel):
    dx: int
    dy: int
    conflict_count: int


class TrialOut(BaseModel):
    trial_id: int
    base_version: int
    target_version: int
    remaining_offsets: List[Offset]
    excluded_offsets: List[ExcludedOffset]
    width: int
    height: int
    filled_cells: List[Cell]
    filled_count: int


class ConfirmOut(BaseModel):
    archive_id: int
    trial_id: int
    base_version: int
    target_version: int
    width: int
    height: int
    cells: List[Cell]
    archived_at: str


class ArchiveOut(BaseModel):
    archive_id: int
    trial_id: Optional[int]
    base_version: int
    target_version: Optional[int]
    width: int
    height: int
    cells: List[Cell]
    source: Literal["confirmation", "seed"]
    archived_at: str


class ErrorOut(BaseModel):
    detail: str
