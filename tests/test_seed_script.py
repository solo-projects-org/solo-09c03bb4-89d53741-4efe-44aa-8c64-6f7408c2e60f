"""种子脚本 scripts/seed_archive.py 的测试（独立临时库 + 子进程）。"""
import os
import subprocess
import sys
import tempfile

from app.database import get_conn, list_archives


def test_seed_script_idempotent():
    tmp = tempfile.mkdtemp(prefix="marine-seed-")
    db_path = os.path.join(tmp, "seed.db")
    env = dict(os.environ, MARINE_DB_PATH=db_path, PYTHONPATH="/workspace")

    first = subprocess.run(
        [sys.executable, "scripts/seed_archive.py"],
        cwd="/workspace", env=env, capture_output=True, text=True,
    )
    assert first.returncode == 0, first.stderr
    with get_conn(db_path) as conn:
        rows = list_archives(conn)
        assert len(rows) == 1
        assert rows[0]["source"] == "seed"
        assert rows[0]["width"] == 4 and rows[0]["height"] == 4

    # 再次执行不应重复写入
    second = subprocess.run(
        [sys.executable, "scripts/seed_archive.py"],
        cwd="/workspace", env=env, capture_output=True, text=True,
    )
    assert second.returncode == 0, second.stderr
    with get_conn(db_path) as conn:
        assert len(list_archives(conn)) == 1
