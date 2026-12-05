"""核心试算逻辑的纯函数单测。"""
from app.models import LAND, UNKNOWN, WATER
from app.service import Grid, run_trial

W, L, U = WATER, LAND, UNKNOWN


def grid(width, height, cells):
    assert len(cells) == width * height
    return Grid(width, height, tuple(cells))


def test_no_offsets_returns_empty_and_base_unchanged():
    base = grid(2, 2, [W, L, U, W])
    target = grid(2, 2, [L, L, W, W])
    res = run_trial(base, target, [])
    assert res.remaining == ()
    assert res.excluded == ()
    assert res.filled_cells == tuple(base.cells)
    assert res.filled_count == 0


def test_water_land_conflict_excludes_offset():
    # (0,0): (0,0) 基准 W vs 待校 L -> 冲突
    base = grid(2, 2, [W, U, U, U])
    target = grid(2, 2, [L, U, U, U])
    res = run_trial(base, target, [(0, 0)])
    assert res.remaining == ()
    assert res.excluded == ((0, 0, 1),)
    # 无剩余偏移 -> 不补齐
    assert res.filled_cells == tuple(base.cells)


def test_unknown_never_counts_as_conflict():
    # 基准 W、待校 U：未判不冲突；基准 U、待校 L：也不冲突
    base = grid(2, 1, [W, U])
    target = grid(2, 1, [U, L])
    res = run_trial(base, target, [(0, 0)])
    assert res.remaining == ((0, 0),)
    # (1,0) 基准未判且唯一存活偏移给出 L -> 补 L
    assert res.filled_cells == (W, L)
    assert res.filled_count == 1


def test_base_known_cell_is_never_overwritten():
    base = grid(2, 1, [W, U])
    target = grid(2, 1, [L, L])  # (0,0) 与基准 W 冲突
    res = run_trial(base, target, [(0, 0)])
    # 该偏移被排除，基准 W 原样保留
    assert res.remaining == ()
    assert res.filled_cells[0] == W


def test_unanimous_fill_across_surviving_offsets():
    # 1x3 基准，仅 (0,1) 未判；两个存活偏移下待校都给出 W
    base = grid(3, 1, [L, U, L])
    # 待校 3x1：(0,0)=W，(0,2)=W
    target = grid(3, 1, [W, U, W])
    # 偏移 (0,0): 基准(0,1) 取待校(0,1)=U -> 无法补齐
    # 偏移 (0,? ) 用 dx：dx=-1 -> 取待校 x+1；dx=1 -> 取待校 x-1
    # 基准 x=1: dx=-1 看待校 x=2=W；dx=1 看待校 x=0=W；两偏移都无冲突
    res = run_trial(base, target, [(-1, 0), (1, 0)])
    assert set(res.remaining) == {(-1, 0), (1, 0)}
    assert res.filled_cells == (L, W, L)
    assert res.filled_count == 1


def test_disagreement_keeps_unknown():
    base = grid(3, 1, [L, U, L])
    target = grid(3, 1, [W, U, L])
    # dx=-1: 基准 x=1 取待校 x=2 = L；dx=1: 取待校 x=0 = W -> 不一致
    res = run_trial(base, target, [(-1, 0), (1, 0)])
    assert res.filled_cells[1] == U
    assert res.filled_count == 0


def test_out_of_bounds_counts_as_unknown_and_blocks_fill():
    # 越界取不到已判值 -> 不能参与一致补齐
    base = grid(2, 1, [L, U])
    target = grid(2, 1, [U, W])  # 基准 x=1 在 dx=0 取到 W；dx=1 取待校 x=0=U
    res = run_trial(base, target, [(0, 0), (1, 0)])
    # 两个偏移均无冲突（dx=1 时基准 x=0 看待校 x=-1 越界=未判）
    assert set(res.remaining) == {(0, 0), (1, 0)}
    # dx=1 下 x=1 取待校 x=0=U -> 非一致已判 -> 不补齐
    assert res.filled_cells == (L, U)


def test_out_of_bounds_never_conflicts():
    # 小待校图，大基准图：越界位置一律未判，不产生冲突
    base = grid(3, 1, [W, L, W])
    target = grid(1, 1, [W])
    res = run_trial(base, target, [(5, 5)])  # 全部对应位置都越界
    assert res.remaining == ((5, 5),)
    assert res.filled_cells == tuple(base.cells)


def test_duplicate_offsets_deduped_preserving_order():
    base = grid(1, 1, [U])
    target = grid(1, 1, [W])
    res = run_trial(base, target, [(0, 0), (0, 0), (1, 0), (0, 0)])
    assert res.remaining == ((0, 0), (1, 0))


def test_conflict_count_reports_all_clashing_cells():
    base = grid(2, 2, [W, W, L, L])
    target = grid(2, 2, [L, W, W, L])  # (0,0) 与 (0,1) 两处冲突
    res = run_trial(base, target, [(0, 0)])
    assert res.excluded == ((0, 0, 2),)


def test_full_demo_scenario_matches_manual_calculation():
    # 与 scripts/demo_requests.py 相同的 4x4 场景
    base = grid(4, 4, [
        W, L, U, L,
        W, L, U, L,
        U, U, L, L,
        U, U, U, L,
    ])
    target = grid(4, 4, [
        U, U, U, U,
        W, U, U, U,
        W, U, L, U,
        W, W, U, U,
    ])
    res = run_trial(base, target, [(0, 0), (0, 1), (1, 0)])
    assert set(res.remaining) == {(0, 0), (0, 1)}
    assert res.excluded == ((1, 0, 1),)
    expected = [
        W, L, U, L,
        W, L, U, L,
        W, U, L, L,
        W, U, U, L,
    ]
    assert list(res.filled_cells) == expected
    assert res.filled_count == 2
