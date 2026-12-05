"""FastAPI 接口集成测试（每用例独立临时 SQLite 库）。"""
W, L, U = "water", "land", "unknown"

BASE_V1 = [
    W, L, U, L,
    W, L, U, L,
    U, U, L, L,
    U, U, U, L,
]
TARGET_V1 = [
    U, U, U, U,
    W, U, U, U,
    W, U, L, U,
    W, W, U, U,
]


def _post_map(client, kind, cells, width=4, height=4):
    return client.post("/maps", json={
        "kind": kind, "width": width, "height": height, "cells": cells,
    })


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_report_map_versions_and_history(client):
    r1 = _post_map(client, "base", BASE_V1)
    assert r1.status_code == 201
    assert r1.json()["version"] == 1
    r2 = _post_map(client, "base", [W] * 16)
    assert r2.json()["version"] == 2

    cur = client.get("/maps/base/current").json()
    assert cur["version"] == 2
    assert cur["cells"] == [W] * 16

    old = client.get("/maps/base/versions/1").json()
    assert old["version"] == 1
    assert old["cells"] == BASE_V1  # 旧版本仍可取

    assert client.get("/maps/base/versions/99").status_code == 404
    assert client.get("/maps/target/current").status_code == 404
    assert client.get("/maps/unknown/current").status_code == 422


def test_validation_bad_cell_count_and_oversize(client):
    r = client.post("/maps", json={
        "kind": "base", "width": 4, "height": 4, "cells": [W, L],
    })
    assert r.status_code == 422

    r = client.post("/maps", json={
        "kind": "base", "width": 129, "height": 4, "cells": [W] * (129 * 4),
    })
    assert r.status_code == 422

    r = client.post("/maps", json={
        "kind": "base", "width": 2, "height": 2,
        "cells": [W, "lava", U, L],
    })
    assert r.status_code == 422


def test_trial_requires_both_maps(client):
    _post_map(client, "base", BASE_V1)
    r = client.post("/trials", json={"offsets": [{"dx": 0, "dy": 0}]})
    assert r.status_code == 409
    assert "target" in r.json()["detail"]


def test_full_trial_confirm_flow(client):
    _post_map(client, "base", BASE_V1)
    _post_map(client, "target", TARGET_V1)

    r = client.post("/trials", json={"offsets": [
        {"dx": 0, "dy": 0},
        {"dx": 0, "dy": 1},
        {"dx": 1, "dy": 0},
    ]})
    assert r.status_code == 201
    body = r.json()
    trial_id = body["trial_id"]
    assert {(o["dx"], o["dy"]) for o in body["remaining_offsets"]} == {(0, 0), (0, 1)}
    assert body["excluded_offsets"] == [
        {"dx": 1, "dy": 0, "conflict_count": 1}
    ]
    expected = [
        W, L, U, L,
        W, L, U, L,
        W, U, L, L,
        W, U, U, L,
    ]
    assert body["filled_cells"] == expected
    assert body["filled_count"] == 2

    # 试算记录可查
    got = client.get(f"/trials/{trial_id}")
    assert got.status_code == 200
    assert got.json()["trial_id"] == trial_id

    # 确认入仓
    ok = client.post(f"/trials/{trial_id}/confirm")
    assert ok.status_code == 200
    assert ok.json()["cells"] == expected
    archive_id = ok.json()["archive_id"]

    # 入仓图可按编号/最新/流水查询
    assert client.get(f"/archives/{archive_id}").json()["cells"] == expected
    assert client.get("/archives/latest").json()["archive_id"] == archive_id
    assert any(a["archive_id"] == archive_id for a in client.get("/archives").json())

    # 重复确认 -> 409
    again = client.post(f"/trials/{trial_id}/confirm")
    assert again.status_code == 409


def test_confirm_rejected_after_base_replaced_but_previous_archive_kept(client):
    _post_map(client, "base", BASE_V1)
    _post_map(client, "target", TARGET_V1)
    first_trial = client.post("/trials", json={"offsets": [
        {"dx": 0, "dy": 0}, {"dx": 0, "dy": 1}]
    }).json()["trial_id"]
    archived = client.post(f"/trials/{first_trial}/confirm")
    assert archived.status_code == 200
    kept_id = archived.json()["archive_id"]

    # 换报前再留一个尚未确认的试算（基于 v1/v1）
    pending = client.post("/trials", json={"offsets": [
        {"dx": 0, "dy": 0}]
    }).json()["trial_id"]

    # 换报基准图
    _post_map(client, "base", [W] * 16)
    r = client.post(f"/trials/{pending}/confirm")
    assert r.status_code == 409
    assert "基准图已换报" in r.json()["detail"]

    # 上一份入仓图照常可取
    latest = client.get("/archives/latest")
    assert latest.status_code == 200
    assert latest.json()["archive_id"] == kept_id


def test_confirm_rejected_after_target_replaced(client):
    _post_map(client, "base", BASE_V1)
    _post_map(client, "target", TARGET_V1)
    trial_id = client.post("/trials", json={"offsets": [
        {"dx": 0, "dy": 0}]
    }).json()["trial_id"]

    _post_map(client, "target", TARGET_V1)  # 内容相同，版本递增
    r = client.post(f"/trials/{trial_id}/confirm")
    assert r.status_code == 409
    assert "待校图已换报" in r.json()["detail"]


def test_confirm_rejected_when_no_remaining_offsets(client):
    _post_map(client, "base", BASE_V1)
    _post_map(client, "target", TARGET_V1)
    # (1,0) 在该场景必冲突
    body = client.post("/trials", json={"offsets": [{"dx": 1, "dy": 0}]}).json()
    assert body["remaining_offsets"] == []
    assert body["filled_cells"] == BASE_V1  # 无剩余偏移：原样返回基准图

    r = client.post(f"/trials/{body['trial_id']}/confirm")
    assert r.status_code == 409
    assert "无剩余偏移" in r.json()["detail"]

    # 没有任何入仓图 -> 404
    assert client.get("/archives/latest").status_code == 404


def test_empty_offset_list_trial(client):
    _post_map(client, "base", BASE_V1)
    _post_map(client, "target", TARGET_V1)
    r = client.post("/trials", json={"offsets": []})
    assert r.status_code == 201
    body = r.json()
    assert body["remaining_offsets"] == []
    assert body["filled_cells"] == BASE_V1
    assert client.post(f"/trials/{body['trial_id']}/confirm").status_code == 409


def test_duplicate_offsets_deduped_at_api(client):
    _post_map(client, "base", BASE_V1)
    _post_map(client, "target", TARGET_V1)
    body = client.post("/trials", json={"offsets": [
        {"dx": 0, "dy": 0}, {"dx": 0, "dy": 0}, {"dx": 0, "dy": 1}]
    }).json()
    assert len(body["remaining_offsets"]) == 2


def test_128x128_limit_boundary(client):
    n = 128 * 128
    r = _post_map(client, "base", [U] * n, width=128, height=128)
    assert r.status_code == 201
    r = _post_map(client, "target", [W] * n, width=128, height=128)
    assert r.status_code == 201
    body = client.post("/trials", json={"offsets": [{"dx": 0, "dy": 0}]}).json()
    # 基准全未判、待校全水、唯一偏移 -> 全部补齐为水
    assert body["filled_count"] == n
    assert set(body["filled_cells"]) == {W}


def test_non_square_maps_supported(client):
    # 非正方形：基准 3x2、待校 2x3，尺寸不同是允许的（对齐按坐标映射）
    base = [W, U, L,
            U, W, L]  # 3 列 x 2 行
    target = [U, W,
              W, U,
              L, L]   # 2 列 x 3 行
    r = _post_map(client, "base", base, width=3, height=2)
    assert r.status_code == 201
    r = _post_map(client, "target", target, width=2, height=3)
    assert r.status_code == 201
    # (0,0)：基准 (2,0)=L 对应待校 (2,0) 越界=未判；(0,1) 未判对应待校(0,1)=W
    # 已判双方重叠处：(0,0) W vs U、(1,0) U vs W、(1,1) W vs U、(2,1) L vs L 均不冲突
    body = client.post("/trials", json={"offsets": [{"dx": 0, "dy": 0}]}).json()
    assert body["width"] == 3 and body["height"] == 2
    assert body["remaining_offsets"] == [{"dx": 0, "dy": 0}]
    # 唯一存活偏移下：(1,0) 取待校 (1,0)=W；(0,1) 取待校 (0,1)=W -> 两格补 W
    assert body["filled_cells"] == [W, W, L, W, W, L]


def test_side_over_128_rejected(client):
    r = client.post("/maps", json={
        "kind": "base", "width": 1, "height": 129, "cells": [U] * 129,
    })
    assert r.status_code == 422


def test_archive_remains_latest_after_rejections(client):
    # 一次成功入仓后再制造拒绝，验证最新入仓图不被拒绝动作影响
    _post_map(client, "base", BASE_V1)
    _post_map(client, "target", TARGET_V1)
    tid = client.post("/trials", json={"offsets": [{"dx": 0, "dy": 0}]}).json()["trial_id"]
    client.post(f"/trials/{tid}/confirm")
    # 制造拒绝
    bad = client.post("/trials", json={"offsets": [{"dx": 1, "dy": 0}]}).json()["trial_id"]
    assert client.post(f"/trials/{bad}/confirm").status_code == 409
    latest = client.get("/archives/latest").json()
    assert latest["source"] == "confirmation"
    assert latest["trial_id"] == tid
