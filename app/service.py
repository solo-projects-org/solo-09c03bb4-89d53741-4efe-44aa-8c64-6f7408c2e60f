"""核心业务逻辑（纯函数，不依赖 Web/DB，便于单测）。

坐标约定
========
格点坐标 (x, y)，x 为列号（0..width-1），y 为行号（0..height-1），
cells 按行优先存储：cells[y * width + x]。

偏移 (dx, dy) 的含义：待校图整体平移 (dx, dy) 格后与基准图对齐，即
    基准图 (x, y)  对应  待校图 (x - dx, y - dy)
待校图越界位置按“未判”处理。

试算规则
========
1. 某偏移下，只要存在一个同位置双方均已判且取值不同（水陆冲突）的格，
   该偏移即被排除。
2. 保留基准图全部已判格；基准图未判格仅在“剩下的每一个偏移”下都得到
   同一个已判值时才补齐，否则保持未判。
3. 没有剩余偏移时，没有任何偏移可用于补齐，补齐图即基准图原样。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

from .models import KNOWN, UNKNOWN, WATER, LAND


@dataclass(frozen=True)
class Grid:
    width: int
    height: int
    cells: Tuple[str, ...]

    def get(self, x: int, y: int) -> Optional[str]:
        """返回格值；越界返回 None（按未判处理）。"""
        if 0 <= x < self.width and 0 <= y < self.height:
            return self.cells[y * self.width + x]
        return None


def target_value_at(base: Grid, target: Grid, x: int, y: int, dx: int, dy: int) -> Optional[str]:
    """取偏移 (dx, dy) 下，基准格 (x, y) 对应的待校格值。越界 -> None。"""
    return target.get(x - dx, y - dy)


def offset_conflicts(base: Grid, target: Grid, dx: int, dy: int) -> int:
    """统计一个偏移下水陆冲突的已判格对数。"""
    count = 0
    for y in range(base.height):
        for x in range(base.width):
            b = base.get(x, y)
            if b not in KNOWN:
                continue
            t = target_value_at(base, target, x, y, dx, dy)
            if t in KNOWN and t != b:
                count += 1
    return count


@dataclass(frozen=True)
class TrialResult:
    remaining: Tuple[Tuple[int, int], ...]
    excluded: Tuple[Tuple[int, int, int], ...]  # (dx, dy, conflict_count)
    filled_cells: Tuple[str, ...]
    filled_count: int


def run_trial(base: Grid, target: Grid, offsets: Sequence[Tuple[int, int]]) -> TrialResult:
    """对一组候选偏移执行试算。

    offsets 中的重复项按首次出现去重；保持输入顺序。
    """
    # 去重保序
    seen: set = set()
    unique_offsets: List[Tuple[int, int]] = []
    for off in offsets:
        if off not in seen:
            seen.add(off)
            unique_offsets.append(off)

    remaining: List[Tuple[int, int]] = []
    excluded: List[Tuple[int, int, int]] = []
    for dx, dy in unique_offsets:
        conflicts = offset_conflicts(base, target, dx, dy)
        if conflicts == 0:
            remaining.append((dx, dy))
        else:
            excluded.append((dx, dy, conflicts))

    filled = list(base.cells)
    filled_count = 0
    for y in range(base.height):
        for x in range(base.width):
            idx = y * base.width + x
            if filled[idx] in KNOWN:
                continue  # 规则 2：保留基准图已判格，绝不改写
            if not remaining:
                continue  # 无剩余偏移：无从补齐，保持未判
            agreed: Optional[str] = None
            unanimous = True
            for dx, dy in remaining:
                t = target_value_at(base, target, x, y, dx, dy)
                if t not in KNOWN:
                    unanimous = False  # 未判（含越界）不参与一致表决
                    break
                if agreed is None:
                    agreed = t
                elif t != agreed:
                    unanimous = False
                    break
            if unanimous and agreed in KNOWN:
                filled[idx] = agreed
                filled_count += 1

    return TrialResult(
        remaining=tuple(remaining),
        excluded=tuple(excluded),
        filled_cells=tuple(filled),
        filled_count=filled_count,
    )


__all__ = [
    "Grid",
    "TrialResult",
    "run_trial",
    "target_value_at",
    "offset_conflicts",
    "WATER",
    "LAND",
    "UNKNOWN",
]
