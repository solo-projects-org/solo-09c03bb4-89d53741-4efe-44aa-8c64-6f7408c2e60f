"""岸线提取纯逻辑单测（不依赖 Web/DB）。

坐标：格 (x, y)，x 列 y 行；顶点为格点。顶点大小按行优先 (y, x) 比较。
"""
from app.shoreline import extract_shorelines

W, L, U = "water", "land", "unknown"


def line_verts(line):
    """一条线的顶点序列（含终点）。"""
    return [line.segments[0].start] + [s.end for s in line.segments]


def test_single_water_cell_makes_closed_square_loop():
    # 3x3 中心水格 -> 一条 4 段闭合方环，从最小顶点起笔、方向确定
    res = extract_shorelines(3, 3, [L, L, L, L, W, L, L, L, L])
    assert len(res.lines) == 1
    line = res.lines[0]
    assert line.closed is True
    assert line_verts(line) == [(1, 1), (2, 1), (2, 2), (1, 2), (1, 1)]
    assert all(s.water == (1, 1) for s in line.segments)


def test_single_segment_open_path_and_water_cell():
    # 2x1 [W, L] -> 唯一格边，开放线，归属水格 (0,0) 的窗口
    res = extract_shorelines(2, 1, [W, L])
    assert len(res.lines) == 1
    line = res.lines[0]
    assert line.closed is False
    assert line_verts(line) == [(1, 0), (1, 1)]
    assert line.segments[0].water == (0, 0)


def test_diagonal_only_water_cells_make_separate_lines():
    # 2x2 斜角相遇（checkerboard）：两个水格只在顶点 (1,1) 斜角相遇，
    # 各自接线 -> 两条线，都经过顶点 (1,1) 但互不相连
    res = extract_shorelines(2, 2, [W, L, L, W])
    assert len(res.lines) == 2
    assert all(not line.closed for line in res.lines)
    assert line_verts(res.lines[0]) == [(1, 0), (1, 1), (0, 1)]
    assert line_verts(res.lines[1]) == [(2, 1), (1, 1), (1, 2)]
    assert [s.water for s in res.lines[0].segments] == [(0, 0)] * 2
    assert [s.water for s in res.lines[1].segments] == [(1, 1)] * 2


def test_edge_connected_water_cells_join_one_line():
    # 2x2 上排两水格（沿顶点周围共边相连）-> 一条直线
    res = extract_shorelines(2, 2, [W, W, L, L])
    assert len(res.lines) == 1
    assert line_verts(res.lines[0]) == [(0, 1), (1, 1), (2, 1)]


def test_three_water_cells_join_turning_line():
    # 2x2 三个水格（L 形）-> 一条在顶点处转弯的线
    res = extract_shorelines(2, 2, [W, W, W, L])
    assert len(res.lines) == 1
    assert line_verts(res.lines[0]) == [(2, 1), (1, 1), (1, 2)]


def test_diagonal_with_unknown_still_separate_lines():
    # 斜角 + 未判：两条各 1 段的线在同一顶点收尾，互不相接
    res = extract_shorelines(2, 2, [W, L, U, W])
    assert len(res.lines) == 2
    assert line_verts(res.lines[0]) == [(1, 0), (1, 1)]
    assert line_verts(res.lines[1]) == [(1, 1), (2, 1)]


def test_no_segments_without_water_land_shared_edge():
    # 全水 / 全陆 / 全未判 / 水-未判相邻 / 1x1：都没有水陆共边
    assert extract_shorelines(2, 2, [W] * 4).lines == ()
    assert extract_shorelines(2, 2, [L] * 4).lines == ()
    assert extract_shorelines(2, 2, [U] * 4).lines == ()
    assert extract_shorelines(2, 1, [W, U]).lines == ()
    assert extract_shorelines(1, 1, [W]).lines == ()


def test_map_boundary_produces_no_segment():
    # 水格贴着图幅边界：边界不是格与格的共边，不产生岸线
    # 3x3 plus 形 -> 4 条互不相连的 2 段开放线（端点都在图幅边界上）
    res = extract_shorelines(3, 3, [L, W, L, W, W, W, L, W, L])
    assert len(res.lines) == 4
    assert res.segment_count == 8
    assert all(not line.closed for line in res.lines)


def test_interior_plus_makes_one_closed_loop():
    # 5x5 内部 plus 形 -> 一条 12 段闭合环
    cells = [
        L, L, L, L, L,
        L, L, W, L, L,
        L, W, W, W, L,
        L, L, W, L, L,
        L, L, L, L, L,
    ]
    res = extract_shorelines(5, 5, cells)
    assert len(res.lines) == 1
    line = res.lines[0]
    assert line.closed is True
    assert len(line.segments) == 12
    # 起笔顶点为行优先最小顶点 (2,1)
    assert line.segments[0].start == (2, 1)
    assert line.segments[-1].end == (2, 1)


def test_land_island_in_water_makes_inner_loop():
    # 5x5 全水、中心一陆格 -> 内湖闭合环（图幅边界不出线）
    cells = [W] * 25
    cells[2 * 5 + 2] = L
    res = extract_shorelines(5, 5, cells)
    assert len(res.lines) == 1
    assert res.lines[0].closed is True
    assert len(res.lines[0].segments) == 4


def test_segments_of_line_are_connected_in_order():
    # 任意线的相邻段都共享端点（接回语义的直接体现）
    cells = [
        L, L, L, L, L, L, L, L,
        L, W, L, L, L, L, L, L,
        L, L, W, L, L, L, L, L,
        L, L, L, L, L, L, L, L,
        W, W, W, W, W, W, W, W,
        L, L, L, L, L, L, L, L,
    ]
    res = extract_shorelines(8, 6, cells)
    assert len(res.lines) == 4
    assert res.segment_count == 24
    for line in res.lines:
        for prev, nxt in zip(line.segments, line.segments[1:]):
            assert prev.end == nxt.start


def test_window_ownership_and_merge_consistency():
    # 格边按相邻水格归窗；互不重叠的窗口合并后与整幅一致
    cells = [
        L, L, L, L, L, L, L, L,
        L, W, L, L, L, L, L, L,
        L, L, W, L, L, L, L, L,
        L, L, L, L, L, L, L, L,
        W, W, W, W, W, W, W, W,
        L, L, L, L, L, L, L, L,
    ]
    res = extract_shorelines(8, 6, cells)
    full = [
        (lid, seq, s.start, s.end, s.water)
        for lid, line in enumerate(res.lines)
        for seq, s in enumerate(line.segments)
    ]
    # 2x2 个 4x3 窗口，互不重叠、覆盖整幅
    merged = []
    for row0 in (0, 3):
        for col0 in (0, 4):
            for rec in full:
                wx, wy = rec[4]
                if col0 <= wx < col0 + 4 and row0 <= wy < row0 + 3:
                    merged.append(rec)
    merged.sort(key=lambda r: (r[0], r[1]))
    assert merged == sorted(full, key=lambda r: (r[0], r[1]))
    # 跨窗：横贯河流的岸线被左右窗口切开，seq 连续
    river = [r for r in full if r[0] == 2]
    left = [r for r in river if r[4][0] < 4]
    right = [r for r in river if r[4][0] >= 4]
    assert [r[1] for r in left] == [0, 1, 2, 3]
    assert [r[1] for r in right] == [4, 5, 6, 7]


def test_extraction_is_deterministic():
    cells = [W if (x + y) % 3 == 0 else (L if (x * y) % 5 else U)
             for y in range(7) for x in range(9)]
    assert extract_shorelines(9, 7, cells) == extract_shorelines(9, 7, cells)
