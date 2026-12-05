"""真实 uvicorn 子进程回归测试。

背景：FastAPI 同步生成器依赖的进入/端点/卸载可能落在 anyio 线程池的不同
线程，且依赖卸载（含上下文退出时的 commit）发生在响应发送之后。仅靠
TestClient（全程单线程、同步卸载）无法暴露两类活服务问题：
  1. sqlite3 连接跨线程使用报错、连接泄漏进而 database is locked；
  2. 写请求的提交晚于响应，紧接的请求读不到上一次写入（竞态）。
因此这里拉起真实 uvicorn 进程，用连续 HTTP 请求做回归。
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

import pytest

W, L, U = "water", "land", "unknown"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_ready(port: int, proc: subprocess.Popen) -> None:
    deadline = time.time() + 20
    while time.time() < deadline:
        if proc.poll() is not None:
            raise AssertionError(
                f"uvicorn 提前退出: {proc.stdout.read()[-2000:]}"
            )
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/health", timeout=1
            ) as r:
                if r.status == 200:
                    return
        except (urllib.error.URLError, ConnectionError):
            time.sleep(0.2)
    raise AssertionError("uvicorn 健康检查超时")


def _call(port: int, method: str, path: str, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data, method=method
    )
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


def test_live_server_persistence_and_confirm_guards():
    tmp = tempfile.mkdtemp(prefix="marine-live-")
    db_path = os.path.join(tmp, "live.db")
    port = _free_port()
    env = dict(os.environ)
    env["MARINE_DB_PATH"] = db_path
    # 继承当前解释器的第三方库路径（容器内则无需额外路径）
    extra = os.environ.get("PYTHONPATH", "")
    env["PYTHONPATH"] = "/workspace" + (os.pathsep + extra if extra else "")
    # 用本机已安装依赖的解释器路径（CI/容器中 python3 即自带依赖）
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app",
         "--host", "127.0.0.1", "--port", str(port)],
        cwd="/workspace", env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    try:
        _wait_ready(port, proc)

        base = [
            W, L, U, L,
            W, L, U, L,
            U, U, L, L,
            U, U, U, L,
        ]
        target = [
            U, U, U, U,
            W, U, U, U,
            W, U, L, U,
            W, W, U, U,
        ]
        # 连续两个写请求：若卸载阶段跨线程提交失败，第二个请求会读不到第一个
        s, b1 = _call(port, "POST", "/maps",
                      {"kind": "base", "width": 4, "height": 4, "cells": base})
        assert s == 201 and b1["version"] == 1
        s, t1 = _call(port, "POST", "/maps",
                      {"kind": "target", "width": 4, "height": 4, "cells": target})
        assert s == 201 and t1["version"] == 1

        # 跨请求读已提交数据
        s, cur = _call(port, "GET", "/maps/base/current")
        assert s == 200 and cur["cells"] == base

        # 试算 + 确认
        s, trial = _call(port, "POST", "/trials", {"offsets": [
            {"dx": 0, "dy": 0}, {"dx": 0, "dy": 1}, {"dx": 1, "dy": 0}]})
        assert s == 201, trial
        trial_id = trial["trial_id"]
        assert trial["filled_count"] == 2
        s, archived = _call(port, "POST", f"/trials/{trial_id}/confirm")
        if s != 200:
            proc.terminate()
            try:
                out, _ = proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                out, _ = proc.communicate()
            pytest.fail(f"confirm 返回 {s}: {archived}\n服务端日志:\n{out}")
        kept = archived["archive_id"]

        # 重复确认必须 409（若之前提交回滚，这里会错误地再次 200）
        s, err = _call(port, "POST", f"/trials/{trial_id}/confirm")
        assert s == 409 and "重复确认" in err["detail"]

        # 再做若干写请求，验证没有连接泄漏导致的 database is locked
        for i in range(3):
            s, _ = _call(port, "POST", "/maps",
                         {"kind": "target", "width": 4, "height": 4,
                          "cells": target})
            assert s == 201, f"第 {i} 次写请求失败，疑似连接泄漏/锁库"

        # 换报后确认旧试算 -> 409
        s, pending = _call(port, "POST", "/trials",
                           {"offsets": [{"dx": 0, "dy": 0}]})
        assert s == 201
        s, _ = _call(port, "POST", "/maps",
                     {"kind": "base", "width": 4, "height": 4,
                      "cells": [W] * 16})
        assert s == 201
        s, err = _call(port, "POST", f"/trials/{pending['trial_id']}/confirm")
        assert s == 409 and "基准图已换报" in err["detail"]

        # 上一份入仓图照常可取
        s, latest = _call(port, "GET", "/archives/latest")
        assert s == 200 and latest["archive_id"] == kept
    finally:
        proc.terminate()
        try:
            out, _ = proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, _ = proc.communicate()
        if os.environ.get("MARINE_LIVE_DEBUG"):
            print(out)


def _start_server(port: int, db_path: str) -> subprocess.Popen:
    env = dict(os.environ)
    env["MARINE_DB_PATH"] = db_path
    extra = os.environ.get("PYTHONPATH", "")
    env["PYTHONPATH"] = "/workspace" + (os.pathsep + extra if extra else "")
    return subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app",
         "--host", "127.0.0.1", "--port", str(port)],
        cwd="/workspace", env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )


def _stop_server(proc: subprocess.Popen) -> str:
    proc.terminate()
    try:
        out, _ = proc.communicate(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, _ = proc.communicate()
    if os.environ.get("MARINE_LIVE_DEBUG"):
        print(out)
    return out


def test_live_concurrent_shoreline_generation_publishes_once():
    """并发生成同一档岸线：只发布一份；生成期间原图照常换报。"""
    import threading

    tmp = tempfile.mkdtemp(prefix="marine-live-shore-")
    db_path = os.path.join(tmp, "live.db")
    port = _free_port()
    proc = _start_server(port, db_path)
    try:
        _wait_ready(port, proc)

        # 8x6 演示图：斜角相遇 + 横贯河流（4 条线、24 段）
        demo = [
            L, L, L, L, L, L, L, L,
            L, W, L, L, L, L, L, L,
            L, L, W, L, L, L, L, L,
            L, L, L, L, L, L, L, L,
            W, W, W, W, W, W, W, W,
            L, L, L, L, L, L, L, L,
        ]
        for kind in ("base", "target"):
            s, _ = _call(port, "POST", "/maps",
                         {"kind": kind, "width": 8, "height": 6, "cells": demo})
            assert s == 201
        s, trial = _call(port, "POST", "/trials", {"offsets": [{"dx": 0, "dy": 0}]})
        assert s == 201
        s, archived = _call(port, "POST", f"/trials/{trial['trial_id']}/confirm")
        assert s == 200
        archive_id = archived["archive_id"]

        # 8 个线程同时请求生成同一档岸线
        barrier = threading.Barrier(8)
        results: list = []
        lock = threading.Lock()

        def worker():
            barrier.wait(timeout=10)
            status, body = _call(port, "POST", f"/archives/{archive_id}/shorelines")
            with lock:
                results.append((status, body))

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        # 并发生成期间，原图照常换报
        s, _ = _call(port, "POST", "/maps",
                     {"kind": "base", "width": 2, "height": 2,
                      "cells": [W, W, W, W]})
        assert s == 201, "生成期间换报原图失败"
        for t in threads:
            t.join(timeout=60)
        assert len(results) == 8

        # 恰好一个 201（本次创建），其余 200（已发布），且返回同一份结果
        statuses = sorted(st for st, _ in results)
        assert statuses == [200] * 7 + [201], statuses
        bodies = {json.dumps(b, sort_keys=True) for _, b in results}
        assert len(bodies) == 1
        summary = results[0][1]
        assert summary["line_count"] == 4 and summary["segment_count"] == 24

        # 发布后整幅读取：24 段，(line_id, seq) 无重复
        s, full = _call(port, "GET", f"/archives/{archive_id}/shorelines")
        assert s == 200
        keys = [(sg["line_id"], sg["seq"]) for sg in full["segments"]]
        assert len(keys) == 24 and len(set(keys)) == 24

        # 分 4 窗取回，合并后与整幅一致
        merged = []
        for row0 in (0, 3):
            for col0 in (0, 4):
                s, win = _call(
                    port, "GET", f"/archives/{archive_id}/shorelines/window"
                    f"?row0={row0}&col0={col0}&rows=3&cols=4")
                assert s == 200
                merged.extend(win["segments"])
        merged.sort(key=lambda sg: (sg["line_id"], sg["seq"]))
        assert merged == full["segments"]

        # 换报后再查，岸线仍是已发布的那份（不受换报影响）
        s, full2 = _call(port, "GET", f"/archives/{archive_id}/shorelines")
        assert s == 200 and full2["segment_count"] == 24
    finally:
        _stop_server(proc)
