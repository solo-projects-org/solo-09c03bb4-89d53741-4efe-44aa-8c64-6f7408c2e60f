"""岸线 API 集成测试（每用例独立临时 SQLite 库）。"""
import sqlite3

import pytest

from app import database as db

W, L, U = "water", "land", "unknown"

# 8x6 演示图：两个斜角相遇的水格 + 一条横贯河流
DEMO_MAP = [
    L, L, L, L, L, L, L, L,
    L, W, L, L, L, L, L, L,
    L, L, W, L, L, L, L, L,
    L, L, L, L, L, L, L, L,
    W, W, W, W, W, W, W, W,
    L, L, L, L, L, L, L, L,
]
DEMO_W, DEMO_H = 8, 6


def _make_archive(client, cells, width, height):
    """走完整上报-试算-确认流程，返回 archive_id。"""
    assert client.post("/maps", json={
        "kind": "base", "width": width, "height": height, "cells": cells,
    }).status_code == 201
    assert client.post("/maps", json={
        "kind": "target", "width": width, "height": height, "cells": cells,
    }).status_code == 201
    trial = client.post("/trials", json={"offsets": [{"dx": 0, "dy": 0}]})
    assert trial.status_code == 201
    ok = client.post(f"/trials/{trial.json()['trial_id']}/confirm")
    assert ok.status_code == 200
    return ok.json()["archive_id"]


def _make_demo_archive(client):
    return _make_archive(client, DEMO_MAP, DEMO_W, DEMO_H)


def test_generate_then_full_read(client):
    archive_id = _make_demo_archive(client)

    r = client.post(f"/archives/{archive_id}/shorelines")
    assert r.status_code == 201
    body = r.json()
    assert body["archive_id"] == archive_id
    assert body["width"] == DEMO_W and body["height"] == DEMO_H
    assert body["line_count"] == 4
    assert body["segment_count"] == 24

    full = client.get(f"/archives/{archive_id}/shorelines")
    assert full.status_code == 200
    data = full.json()
    assert data["line_count"] == 4
    assert data["segment_count"] == 24
    assert data["lines"] == [
        {"line_id": 0, "segment_count": 4, "closed": True},
        {"line_id": 1, "segment_count": 4, "closed": True},
        {"line_id": 2, "segment_count": 8, "closed": False},
        {"line_id": 3, "segment_count": 8, "closed": False},
    ]
    segs = data["segments"]
    assert [(s["line_id"], s["seq"]) for s in segs] == [
        (lid, seq) for lid, n in [(0, 4), (1, 4), (2, 8), (3, 8)]
        for seq in range(n)
    ]
    # 每段都带两个端点、全图岸线编号、线上序号、所属水格
    for s in segs:
        assert set(s) == {"line_id", "seq", "start", "end", "water_cell"}
    # 斜角相遇：线 0 与线 1 都经过顶点 (2,2)，但各自成线
    line0_pts = {tuple(p) for s in segs if s["line_id"] == 0
                 for p in (s["start"], s["end"])}
    line1_pts = {tuple(p) for s in segs if s["line_id"] == 1
                 for p in (s["start"], s["end"])}
    assert (2, 2) in line0_pts and (2, 2) in line1_pts


def test_generate_is_idempotent_and_publishes_once(client):
    archive_id = _make_demo_archive(client)
    first = client.post(f"/archives/{archive_id}/shorelines")
    assert first.status_code == 201
    again = client.post(f"/archives/{archive_id}/shorelines")
    assert again.status_code == 200
    assert again.json() == first.json()  # 同一份发布结果
    # 仍只有一份：整幅读取计数不变
    full = client.get(f"/archives/{archive_id}/shorelines").json()
    assert full["segment_count"] == 24


def test_get_shorelines_before_generate_404(client):
    archive_id = _make_demo_archive(client)
    r = client.get(f"/archives/{archive_id}/shorelines")
    assert r.status_code == 404
    r = client.get(f"/archives/{archive_id}/shorelines/window",
                   params={"row0": 0, "col0": 0, "rows": 3, "cols": 4})
    assert r.status_code == 404


def test_generate_for_missing_archive_404(client):
    assert client.post("/archives/999/shorelines").status_code == 404
    assert client.get("/archives/999/shorelines").status_code == 404


def test_window_tiling_merges_back_to_full(client):
    archive_id = _make_demo_archive(client)
    client.post(f"/archives/{archive_id}/shorelines")
    full = client.get(f"/archives/{archive_id}/shorelines").json()["segments"]

    # 把 8x6 切成 2x2 个 4x3 互不重叠窗口，并行取回
    merged = []
    for row0 in (0, 3):
        for col0 in (0, 4):
            r = client.get(
                f"/archives/{archive_id}/shorelines/window",
                params={"row0": row0, "col0": col0, "rows": 3, "cols": 4},
            )
            assert r.status_code == 200
            body = r.json()
            assert body["window"] == {
                "row0": row0, "col0": col0, "rows": 3, "cols": 4,
            }
            assert body["segment_count"] == len(body["segments"])
            # 窗口内每段的水格都落在窗口内（按水格归窗）
            for s in body["segments"]:
                wx, wy = s["water_cell"]
                assert col0 <= wx < col0 + 4
                assert row0 <= wy < row0 + 3
            merged.extend(body["segments"])

    # 合并后按 (line_id, seq) 排序，与整幅读取完全一致
    merged.sort(key=lambda s: (s["line_id"], s["seq"]))
    assert merged == full

    # 跨窗：线 2（河流上岸线）被左右两个窗口切开，序号连续
    line2 = [s for s in full if s["line_id"] == 2]
    assert [s["seq"] for s in line2 if s["water_cell"][0] < 4] == [0, 1, 2, 3]
    assert [s["seq"] for s in line2 if s["water_cell"][0] >= 4] == [4, 5, 6, 7]


def test_window_empty_and_bounds(client):
    archive_id = _make_demo_archive(client)
    client.post(f"/archives/{archive_id}/shorelines")
    # 右上窗口没有任何岸线（该窗口内没有水陆共边）
    r = client.get(f"/archives/{archive_id}/shorelines/window",
                   params={"row0": 0, "col0": 4, "rows": 3, "cols": 4})
    assert r.status_code == 200
    assert r.json()["segments"] == []
    # 越界窗口 -> 422
    assert client.get(
        f"/archives/{archive_id}/shorelines/window",
        params={"row0": 0, "col0": 0, "rows": 7, "cols": 4},
    ).status_code == 422
    assert client.get(
        f"/archives/{archive_id}/shorelines/window",
        params={"row0": 0, "col0": 6, "rows": 3, "cols": 3},
    ).status_code == 422
    # 非法参数 -> 422
    assert client.get(
        f"/archives/{archive_id}/shorelines/window",
        params={"row0": -1, "col0": 0, "rows": 3, "cols": 4},
    ).status_code == 422
    assert client.get(
        f"/archives/{archive_id}/shorelines/window",
        params={"row0": 0, "col0": 0, "rows": 0, "cols": 4},
    ).status_code == 422


def test_diagonal_meeting_via_api(client):
    # 2x2 斜角相遇：两条线都经过顶点 (1,1)，各自接线
    archive_id = _make_archive(client, [W, L, L, W], 2, 2)
    assert client.post(f"/archives/{archive_id}/shorelines").status_code == 201
    full = client.get(f"/archives/{archive_id}/shorelines").json()
    assert full["line_count"] == 2
    assert all(not l["closed"] for l in full["lines"])
    paths = {}
    for s in full["segments"]:
        paths.setdefault(s["line_id"], []).append((tuple(s["start"]), tuple(s["end"])))
    assert len(paths) == 2
    for segs in paths.values():
        verts = [segs[0][0]] + [e for _, e in segs]
        assert (1, 1) in verts  # 两条线都过斜角顶点


def test_retry_after_failure_leaves_nothing_behind(client, monkeypatch):
    archive_id = _make_demo_archive(client)

    def _boom(width, height, cells):
        raise RuntimeError("模拟生成失败")

    monkeypatch.setattr("app.shoreline.extract_shorelines", _boom)
    with pytest.raises(RuntimeError):
        client.post(f"/archives/{archive_id}/shorelines")
    # 失败不留半成品：查询仍 404（只取已完整发布的结果）
    assert client.get(f"/archives/{archive_id}/shorelines").status_code == 404
    monkeypatch.undo()
    # 可重试，且重试后正常发布
    assert client.post(f"/archives/{archive_id}/shorelines").status_code == 201
    assert client.get(
        f"/archives/{archive_id}/shorelines"
    ).json()["segment_count"] == 24


def test_generation_does_not_disturb_map_reports(client):
    # 生成岸线后原图照常换报，已发布岸线不受影响
    archive_id = _make_demo_archive(client)
    client.post(f"/archives/{archive_id}/shorelines")
    r = client.post("/maps", json={
        "kind": "base", "width": 2, "height": 2, "cells": [W, W, W, W],
    })
    assert r.status_code == 201
    full = client.get(f"/archives/{archive_id}/shorelines")
    assert full.status_code == 200
    assert full.json()["segment_count"] == 24


def test_window_query_uses_index_not_full_scan(db_path_factory):
    # 小窗查询走 (archive_id, wy, wx) 索引范围扫描，而非全表扫描
    path = db_path_factory()
    with db.get_conn(path) as conn:
        archived = db.insert_archive(
            conn, cells=[W, L], width=2, height=1,
            base_version=1, target_version=1, source="seed",
        )
        from app.shoreline import extract_shorelines

        res = extract_shorelines(2, 1, [W, L])
        db.insert_shoreline_set(conn, archived["archive_id"], 2, 1, res.lines)
        plan = conn.execute(
            "EXPLAIN QUERY PLAN "
            "SELECT line_id, seq, wx, wy, x0, y0, x1, y1 FROM shoreline_segments "
            "WHERE archive_id = ? AND wy >= ? AND wy < ? AND wx >= ? AND wx < ? "
            "ORDER BY line_id, seq",
            (archived["archive_id"], 0, 1, 0, 1),
        ).fetchall()
    detail = " ".join(row[3] for row in plan)
    assert "SEARCH" in detail and "idx_shore_segments_window" in detail
    assert "SCAN" not in detail


def test_duplicate_set_insert_raises_integrity_error(db_path_factory):
    # 库级唯一约束：同一档插入第二份必失败（“只发布一份”的兜底）
    path = db_path_factory()
    with db.get_conn(path) as conn:
        archived = db.insert_archive(
            conn, cells=[W, L], width=2, height=1,
            base_version=1, target_version=1, source="seed",
        )
        from app.shoreline import extract_shorelines

        res = extract_shorelines(2, 1, [W, L])
        db.insert_shoreline_set(conn, archived["archive_id"], 2, 1, res.lines)
        with pytest.raises(sqlite3.IntegrityError):
            db.insert_shoreline_set(conn, archived["archive_id"], 2, 1, res.lines)
