"""端到端试跑脚本（仅用标准库 urllib，容器内可直接运行）。

手工核对过的 4x4 场景（W=water 水, L=land 陆, ?=unknown 未判）：

基准图 base v1：
    W L ? L
    W L ? L
    ? ? L L
    ? ? ? L

待校图 target v1：
    ? ? ? ?
    W ? ? ?
    W ? L ?
    W W ? ?

偏移语义：基准格 (x,y) 取待校格 (x-dx, y-dy)，越界按未判。
  * (0,0)：待校已判格与基准同位置要么同为已判相等、要么基准未判 -> 保留；
  * (0,1)：逐格核对无冲突 -> 保留；
  * (1,0)：待校 (0,1)=W 对上基准 (1,1)=L -> 水陆冲突，排除。
  * 补齐：基准未判格 (0,2) 在 (0,0)/(0,1) 下都取到 W、(0,3) 同样都取到 W，
    两格补 W；其余未判格取值不一致或含未判/越界，保持未判。补齐后：
        W L ? L
        W L ? L
        W ? L L
        W ? ? L

用法：python scripts/demo_requests.py [BASE_URL]
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

BASE_URL = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"

W, L, U = "water", "land", "unknown"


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


def main() -> int:
    # ---- 1. 上报基准图 v1 / 待校图 v1 ----
    status, base = call("POST", "/maps", {
        "kind": "base", "width": 4, "height": 4, "cells": BASE_V1,
    })
    show("上报基准图 v1", status, base)
    status, target = call("POST", "/maps", {
        "kind": "target", "width": 4, "height": 4, "cells": TARGET_V1,
    })
    show("上报待校图 v1", status, target)

    # ---- 2. 试算：(1,0) 应被排除，(0,0)/(0,1) 保留，(0,2)/(0,3) 补 W ----
    status, trial = call("POST", "/trials", {
        "offsets": [
            {"dx": 0, "dy": 0},
            {"dx": 0, "dy": 1},
            {"dx": 1, "dy": 0},
        ],
    })
    show("试算（一个偏移冲突被排除 + 两格补齐）", status, trial)
    trial_id = trial["trial_id"]

    # ---- 3a. 确认入仓成功；3b. 重复确认 409 ----
    status, archived = call("POST", f"/trials/{trial_id}/confirm")
    show("确认入仓（应 200）", status, archived)
    status, err = call("POST", f"/trials/{trial_id}/confirm")
    show("重复确认（应 409）", status, err)

    # ---- 4. 换报基准图后确认“未确认的旧试算” -> 409 ----
    # 先留一个基于 v1/v1、尚未确认的试算
    pending = call("POST", "/trials", {
        "offsets": [{"dx": 0, "dy": 0}],
    })[1]["trial_id"]
    status, base2 = call("POST", "/maps", {
        "kind": "base", "width": 4, "height": 4, "cells": [W] * 16,
    })
    show("换报基准图 v2（全水）", status, base2)
    status, err = call("POST", f"/trials/{pending}/confirm")
    show("基准图换报后确认旧试算（应 409，基准图已换报）", status, err)

    # ---- 5. 无剩余偏移试算 -> 确认 409 ----
    # 基准 v2 全 W；待校 v1 含 L(2,2)，(0,0) 必冲突 -> 无剩余偏移
    status, noff = call("POST", "/trials", {
        "offsets": [{"dx": 0, "dy": 0}],
    })
    show("无剩余偏移试算（remaining 应为空，filled 与基准一致）", status, noff)
    status, err = call("POST", f"/trials/{noff['trial_id']}/confirm")
    show("确认无剩余偏移试算（应 409，无剩余偏移）", status, err)

    # ---- 6. 待校图换报后确认旧试算 -> 409 ----
    # 偏移 (-3,-3) 下待校所有已判格都落在基准图外（按未判），故可存活
    status, alive = call("POST", "/trials", {
        "offsets": [{"dx": -3, "dy": -3}],
    })
    show("换报前再建一个可存活的待确认试算", status, alive)
    status, target2 = call("POST", "/maps", {
        "kind": "target", "width": 4, "height": 4, "cells": TARGET_V1,
    })
    show("换报待校图 v2（内容相同，版本递增）", status, target2)
    status, err = call("POST", f"/trials/{alive['trial_id']}/confirm")
    show("待校图换报后确认旧试算（应 409，待校图已换报）", status, err)

    # ---- 7. 上一份入仓图照常可取 ----
    status, latest = call("GET", "/archives/latest")
    show("最新入仓图（多次拒绝确认后仍取到第 3 步入仓的那份）", status, latest)
    status, listing = call("GET", "/archives")
    show("入仓流水", status, listing)

    # ---- 8. 非法输入校验：格数与尺寸不符 -> 422 ----
    status, err = call("POST", "/maps", {
        "kind": "base", "width": 4, "height": 4, "cells": [W, L],
    })
    show("非法格数（应 422）", status, err)
    return 0


if __name__ == "__main__":
    sys.exit(main())
