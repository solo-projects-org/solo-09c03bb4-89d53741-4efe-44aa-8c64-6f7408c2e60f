"""港区岸线提取（纯函数，不依赖 Web/DB，便于单测）。

坐标约定
========
与 service.py 一致：格 (x, y)，x 为列号（0..width-1），y 为行号（0..height-1），
cells 按行优先存储。岸线顶点为格点，坐标范围 x∈0..width、y∈0..height。

提取规则
========
1. 只提取水格与陆格的共边：相邻两格一水一陆时，其公共边为一段岸线格边；
   未判格（unknown）与图幅边界都不产生岸线。
2. 顶点接线：同一顶点周围至多 4 格，水格按“沿顶点周围共边相连”分组
   （仅斜角相遇不算相连）；同组水格的岸线在该顶点相接成一条线，
   只斜角相遇的水格各自接线、互不相连。
3. 每段格边归属其相邻水格所在的行列窗口；全图岸线编号（line_id）与线上
   序号（seq）由整幅统一编排，窗口之间互不重叠，按 (line_id, seq) 合并后
   与整幅读取完全一致。

编号约定
========
- 开放线从“较小”端点起笔，闭合环从最小顶点起笔并取确定绕行方向
  （顶点大小按行优先 (y, x) 比较，与 cells 行优先存储一致）；
- 全部线按顶点序列排序后顺次编号 line_id（0 起），线内格边顺次编 seq（0 起）。
同一输入永远得到同一编号，窗口并行导入后可按 (line_id, seq) 原序接回。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from .models import LAND, WATER

Vertex = Tuple[int, int]  # 格点 (x, y)
Cell = Tuple[int, int]    # 格 (x, y)


def _vkey(v: Vertex) -> Tuple[int, int]:
    """顶点比较键：行优先 (y, x)，与 cells 存储顺序一致。"""
    return (v[1], v[0])


@dataclass(frozen=True)
class Segment:
    """提取阶段的无向岸线格边；water 为该格边相邻的水格。"""

    a: Vertex
    b: Vertex
    water: Cell


@dataclass(frozen=True)
class DirectedSegment:
    """接线定向后的一段岸线：start -> end；water 为相邻水格（窗口归属依据）。"""

    start: Vertex
    end: Vertex
    water: Cell


@dataclass(frozen=True)
class Line:
    """一条岸线：segments 沿线方向依次排列；closed 表示闭合环（首尾相接）。"""

    segments: Tuple[DirectedSegment, ...]
    closed: bool


@dataclass(frozen=True)
class ShorelineResult:
    """整幅提取结果：lines 已按确定顺序编号（下标即 line_id）。"""

    lines: Tuple[Line, ...]

    @property
    def segment_count(self) -> int:
        return sum(len(line.segments) for line in self.lines)


# ---------------- 1. 提取水陆共边 ----------------

def _extract_segments(
    width: int, height: int, cells: Sequence[str]
) -> List[Segment]:
    def val(x: int, y: int) -> str:
        return cells[y * width + x]

    segs: List[Segment] = []
    # 竖直共边：左格 (x-1, y) 与右格 (x, y)
    for y in range(height):
        for x in range(1, width):
            left, right = val(x - 1, y), val(x, y)
            if {left, right} == {WATER, LAND}:
                water = (x - 1, y) if left == WATER else (x, y)
                segs.append(Segment((x, y), (x, y + 1), water))
    # 水平共边：上格 (x, y-1) 与下格 (x, y)
    for y in range(1, height):
        for x in range(width):
            up, down = val(x, y - 1), val(x, y)
            if {up, down} == {WATER, LAND}:
                water = (x, y - 1) if up == WATER else (x, y)
                segs.append(Segment((x, y), (x + 1, y), water))
    return segs


# ---------------- 2. 顶点接线（配对） ----------------

def _water_groups_at_vertex(
    vx: int, vy: int, width: int, height: int, cells: Sequence[str]
) -> Dict[Cell, Cell]:
    """顶点周围水格的分组：组内水格沿顶点周围共边相连。

    返回 {水格: 组代表}，组代表为组内行优先最小的水格（保证确定性）。
    仅斜角相遇的水格不在同一组。
    """
    def val(x: int, y: int) -> Optional[str]:
        if 0 <= x < width and 0 <= y < height:
            return cells[y * width + x]
        return None

    # 顶点周围 4 格：左上、右上、右下、左下
    tl, tr, br, bl = (vx - 1, vy - 1), (vx, vy - 1), (vx, vy), (vx - 1, vy)
    waters = [c for c in (tl, tr, br, bl) if val(*c) == WATER]
    # 沿顶点周围放射边的相邻关系（4 对）
    adjacency = ((tl, tr), (tr, br), (br, bl), (bl, tl))

    parent = {c: c for c in waters}

    def find(c: Cell) -> Cell:
        while parent[c] != c:
            parent[c] = parent[parent[c]]
            c = parent[c]
        return c

    for a, b in adjacency:
        if a in parent and b in parent:
            ra, rb = find(a), find(b)
            if ra != rb:
                # 以行优先较小者为组代表
                if _vkey(rb) < _vkey(ra):
                    ra, rb = rb, ra
                parent[rb] = ra
    return {c: find(c) for c in waters}


def _build_pairing(
    segs: List[Segment], width: int, height: int, cells: Sequence[str]
) -> Dict[Tuple[Vertex, int], Optional[int]]:
    """计算每个顶点处各格边的接续关系：(顶点, 格边序号) -> 相接的下一条格边序号。

    None 表示线头（开放线端点，只可能出现在图幅边界或知识边界处）。
    """
    vertex_map: Dict[Vertex, List[int]] = {}
    for i, s in enumerate(segs):
        vertex_map.setdefault(s.a, []).append(i)
        vertex_map.setdefault(s.b, []).append(i)

    pair: Dict[Tuple[Vertex, int], Optional[int]] = {}
    for v, idxs in vertex_map.items():
        if len(idxs) == 1:
            pair[(v, idxs[0])] = None
            continue
        groups = _water_groups_at_vertex(v[0], v[1], width, height, cells)
        by_group: Dict[Cell, List[int]] = {}
        for i in idxs:
            by_group.setdefault(groups[segs[i].water], []).append(i)
        for members in by_group.values():
            if len(members) == 2:
                # 同组水格的两条岸线在此顶点相接
                pair[(v, members[0])] = members[1]
                pair[(v, members[1])] = members[0]
            else:
                # 边界顶点：该组在此只有一条岸线（线头）
                for m in members:
                    pair[(v, m)] = None
    return pair


# ---------------- 3. 沿线追踪 ----------------

def _trace_lines(
    segs: List[Segment], pair: Dict[Tuple[Vertex, int], Optional[int]]
) -> List[List[DirectedSegment]]:
    endpoints = [(s.a, s.b) for s in segs]
    visited = [False] * len(segs)
    lines: List[List[DirectedSegment]] = []

    def walk(start_idx: int, start_v: Vertex) -> List[DirectedSegment]:
        chain: List[DirectedSegment] = []
        idx, v = start_idx, start_v
        while True:
            visited[idx] = True
            a, b = endpoints[idx]
            w = b if v == a else a
            chain.append(DirectedSegment(v, w, segs[idx].water))
            nxt = pair.get((w, idx))
            if nxt is None or visited[nxt]:
                break
            idx, v = nxt, w
        return chain

    # 先走开放线：从线头（无接续的顶点端）出发
    heads: List[Tuple[Vertex, int]] = [
        (v, idx) for (v, idx), nxt in pair.items() if nxt is None
    ]
    for v, idx in sorted(heads, key=lambda h: (_vkey(h[0]), h[1])):
        if not visited[idx]:
            lines.append(walk(idx, v))
    # 剩余未访问的都是闭合环
    for i in range(len(segs)):
        if not visited[i]:
            lines.append(walk(i, endpoints[i][0]))
    return lines


# ---------------- 4. 规范化（确定起笔与方向） ----------------

def _reverse(chain: List[DirectedSegment]) -> List[DirectedSegment]:
    return [DirectedSegment(s.end, s.start, s.water) for s in reversed(chain)]


def _canonicalize(
    chain: List[DirectedSegment],
) -> Tuple[List[DirectedSegment], bool]:
    """统一每条线的起笔顶点与方向，返回 (定向格边序列, 是否闭合)。"""
    closed = chain[-1].end == chain[0].start
    if closed:
        # 闭合环：从行优先最小顶点起笔
        starts = [s.start for s in chain]
        i = min(range(len(starts)), key=lambda k: _vkey(starts[k]))
        chain = chain[i:] + chain[:i]
        # 方向：第二个顶点取行优先较小者
        if _vkey(chain[0].end) > _vkey(chain[-1].start):
            chain = _reverse(chain)
    else:
        # 开放线：从行优先较小的端点起笔
        if _vkey(chain[0].start) > _vkey(chain[-1].end):
            chain = _reverse(chain)
    return chain, closed


def _line_key(chain: List[DirectedSegment]) -> List[Tuple[int, int]]:
    verts = [chain[0].start] + [s.end for s in chain]
    return [_vkey(v) for v in verts]


# ---------------- 入口 ----------------

def extract_shorelines(
    width: int, height: int, cells: Sequence[str]
) -> ShorelineResult:
    """从整幅水陆图提取岸线，返回已统一编号的岸线集合。"""
    segs = _extract_segments(width, height, cells)
    if not segs:
        return ShorelineResult(lines=())
    pair = _build_pairing(segs, width, height, cells)
    raw_lines = _trace_lines(segs, pair)
    canon = [_canonicalize(chain) for chain in raw_lines]
    canon.sort(key=lambda c: _line_key(c[0]))
    return ShorelineResult(
        lines=tuple(Line(tuple(chain), closed) for chain, closed in canon)
    )


__all__ = [
    "Segment",
    "DirectedSegment",
    "Line",
    "ShorelineResult",
    "extract_shorelines",
]
