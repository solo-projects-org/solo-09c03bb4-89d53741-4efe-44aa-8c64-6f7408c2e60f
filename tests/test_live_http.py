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
