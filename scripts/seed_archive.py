"""预置一份“上一份入仓图”（source=seed）。

用途：演示即使后续确认被拒绝，制图员仍可取到上一份入仓图。
仅在 archives 表为空时写入，可重复执行。
"""
from __future__ import annotations

import os
import sys

# 直接以脚本方式运行时，把仓库根目录加入 import 路径（容器内 WORKDIR 之外同理）
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.database import get_conn, init_db, insert_archive, list_archives

W = "water"
L = "land"
U = "unknown"

# 4x4 的历史入仓图（行优先）
SEED_CELLS = [
    W, W, L, L,
    W, W, L, L,
    U, U, L, L,
    U, U, U, L,
]
WIDTH, HEIGHT = 4, 4


def main() -> int:
    init_db()
    with get_conn() as conn:
        existing = list_archives(conn)
        if existing:
            print(f"archives 已有 {len(existing)} 条记录，跳过预置。")
            return 0
        rec = insert_archive(
            conn,
            cells=SEED_CELLS,
            width=WIDTH,
            height=HEIGHT,
            base_version=0,
            target_version=None,
            source="seed",
        )
        print(f"已预置种子入仓图：archive_id={rec['archive_id']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
