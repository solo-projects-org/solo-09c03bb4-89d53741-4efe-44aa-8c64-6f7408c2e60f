"""岸线 API 端到端演示（仅用标准库 urllib，容器内可直接运行）。

演示场景（8x6 图，W=water 水, L=land 陆）：

    L L L L L L L L
    L W L L L L L L      <- 水格 (1,1)
    L L W L L L L L      <- 水格 (2,2)：与 (1,1) 只在顶点 (2,2) 斜角相遇
    L L L L L L L L
    W W W W W W W W      <- 横贯河流：岸线跨多个窗口
    L L L L L L L L

覆盖：
  1. 上报-试算-确认得到入仓图，POST 生成岸线（201），重复 POST 幂等（200，只发布一份）；
  2. 整幅读取：4 条线（两个斜角相遇的闭合小环 + 河流上下两条岸线）；
  3. 斜角相遇：线 0 与线 1 都经过顶点 (2,2)，但各自接线、编号不同；
  4. 跨窗：把整幅切成 2x2 个 4x3 互不重叠窗口分别取回，河流岸线被切开、
     线上序号连续，合并后与整幅读取完全一致；
  5. 生成后原图照常换报，已发布岸线不受影响。

用法：python scripts/demo_shorelines.py [BASE_URL]
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

BASE_URL = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"

W, L = "water", "land"

DEMO_MAP = [
    L, L, L, L, L, L, L, L,
    L, W, L, L, L, L, L, L,
    L, L, W, L, L, L, L, L,
    L, L, L, L, L, L, L, L,
    W, W, W, W, W, W, W, W,
    L, L, L, L, L, L, L, L,
]
WIDTH, HEIGHT = 8, 6
# 互不重叠、覆盖整幅的 4 个行列窗口 (row0, col0, rows, cols)
WINDOWS = [(0, 0, 3, 4), (0, 4, 3, 4), (3, 0, 3, 4), (3, 4, 3, 4)]


def call(method: str, path: str, body=None):
    url = BASE_URL + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try:
            return e.code, json.loads(raw)
        except json.JSONDecodeError:
            return e.code, {"raw_body": raw}


def show(title: str, status, payload) -> None:
    print(f"\n=== {title} -> HTTP {status} ===")
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def fail(msg: str) -> int:
    print(f"\n!! 演示校验失败：{msg}")
    return 1


def main() -> int:
    # ---- 1. 上报-试算-确认，得到一份入仓图 ----
    for kind in ("base", "target"):
        status, _ = call("POST", "/maps", {
            "kind": kind, "width": WIDTH, "height": HEIGHT, "cells": DEMO_MAP,
        })
        assert status == 201, f"上报 {kind} 图失败"
    status, trial = call("POST", "/trials", {"offsets": [{"dx": 0, "dy": 0}]})
    assert status == 201
    status, archived = call("POST", f"/trials/{trial['trial_id']}/confirm")
    assert status == 200
    archive_id = archived["archive_id"]
    print(f"入仓图 archive_id={archive_id}（8x6，含斜角相遇与横贯河流）")

    # ---- 2. 生成岸线：201；重复生成：200（同一档只发布一份） ----
    status, summary = call("POST", f"/archives/{archive_id}/shorelines")
    show("生成岸线（首次应 201）", status, summary)
    if status != 201:
        return fail(f"首次生成应 201，实际 {status}")
    status, again = call("POST", f"/archives/{archive_id}/shorelines")
    show("重复生成（应 200，幂等返回同一份）", status, again)
    if status != 200 or again != summary:
        return fail("重复生成应 200 且返回同一份发布结果")

    # ---- 3. 整幅读取 ----
    status, full = call("GET", f"/archives/{archive_id}/shorelines")
    show("整幅读取岸线（4 条线、24 段）", status, full)
    if full["line_count"] != 4 or full["segment_count"] != 24:
        return fail("整幅线数/段数不符")

    # ---- 4. 斜角相遇：线 0 与线 1 都经过顶点 (2,2)，但各自接线 ----
    verts_by_line = {}
    for s in full["segments"]:
        verts_by_line.setdefault(s["line_id"], set()).update(
            [tuple(s["start"]), tuple(s["end"])]
        )
    shared = verts_by_line[0] & verts_by_line[1]
    print(f"\n斜角相遇：线 0 与线 1 的共同顶点 = {sorted(shared)}（各自成线）")
    if shared != {(2, 2)}:
        return fail("斜角相遇顶点应为 (2,2)")

    # ---- 5. 跨窗：4 个窗口并行取回，合并后与整幅一致 ----
    merged = []
    for row0, col0, rows, cols in WINDOWS:
        status, win = call(
            "GET",
            f"/archives/{archive_id}/shorelines/window"
            f"?row0={row0}&col0={col0}&rows={rows}&cols={cols}",
        )
        show(f"窗口 row0={row0} col0={col0} {cols}x{rows}", status, win)
        if status != 200:
            return fail("窗口查询失败")
        merged.extend(win["segments"])
    merged.sort(key=lambda s: (s["line_id"], s["seq"]))
    if merged != full["segments"]:
        return fail("窗口合并后与整幅读取不一致")
    print("\n跨窗合并校验：4 个窗口合并 == 整幅读取 ✓")

    river = [s for s in full["segments"] if s["line_id"] == 2]
    left = [s["seq"] for s in river if s["water_cell"][0] < 4]
    right = [s["seq"] for s in river if s["water_cell"][0] >= 4]
    print(f"跨窗示例：线 2（河流上岸线）左窗 seq={left}，右窗 seq={right}")
    if left != [0, 1, 2, 3] or right != [4, 5, 6, 7]:
        return fail("跨窗序号不连续")

    # ---- 6. 生成后原图照常换报，已发布岸线不受影响 ----
    status, _ = call("POST", "/maps", {
        "kind": "base", "width": 2, "height": 2, "cells": [W, W, W, W],
    })
    print(f"\n生成后换报基准图 -> HTTP {status}（应 201）")
    status, full2 = call("GET", f"/archives/{archive_id}/shorelines")
    if status != 200 or full2["segment_count"] != 24:
        return fail("换报后岸线读取异常")
    print("换报后岸线仍完整可读 ✓")

    print("\n全部演示校验通过。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
