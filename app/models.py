"""Pydantic 请求/响应模型。"""
from __future__ import annotations

from typing import List, Literal, Optional, Tuple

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


# ---------------- 岸线 ----------------

#: 格点坐标 [x, y]，x∈0..width、y∈0..height
Point = Tuple[int, int]
#: 格坐标 [x, y]，x∈0..width-1、y∈0..height-1
CellPoint = Tuple[int, int]


class ShorelineSetOut(BaseModel):
    """一档入仓图的岸线发布汇总（POST 生成/查询响应头信息）。"""

    archive_id: int
    width: int
    height: int
    line_count: int
    segment_count: int
    created_at: str


class ShorelineSegmentOut(BaseModel):
    """一段岸线格边：两个端点、全图岸线编号、线上序号、所属水格。"""

    line_id: int = Field(description="全图岸线编号（0 起，整幅统一编排）")
    seq: int = Field(description="该格边在线上的序号（0 起，沿线方向递增）")
    start: Point = Field(description="起点格点 [x, y]")
    end: Point = Field(description="终点格点 [x, y]；下一段的 start 即本段的 end")
    water_cell: CellPoint = Field(description="相邻水格 [x, y]，决定该格边归哪个行列窗口")


class ShorelineLineOut(BaseModel):
    """一条岸线的汇总（整幅读取时随附）。"""

    line_id: int
    segment_count: int
    closed: bool = Field(description="是否闭合环（首尾相接）")


class ShorelineFullOut(BaseModel):
    """整幅岸线：线汇总 + 全部格边（按 line_id、seq 升序）。"""

    archive_id: int
    width: int
    height: int
    line_count: int
    segment_count: int
    created_at: str
    lines: List[ShorelineLineOut]
    segments: List[ShorelineSegmentOut]


class WindowSpec(BaseModel):
    """行列窗口（格坐标，前闭后开）：行 [row0, row0+rows)、列 [col0, col0+cols)。"""

    row0: int
    col0: int
    rows: int
    cols: int


class ShorelineWindowOut(BaseModel):
    """一个行列窗口内的岸线格边（按 line_id、seq 升序）。

    格边按相邻水格归属窗口，窗口互不重叠；把整幅切成互不重叠的窗口分别
    取回后，按 (line_id, seq) 排序合并即与整幅读取完全一致。
    """

    archive_id: int
    window: WindowSpec
    segment_count: int
    segments: List[ShorelineSegmentOut]
