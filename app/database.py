"""SQLite 持久化层。

表结构
------
maps     ：基准图/待校图的版本流水，每次换报新增一行（version 递增），
           旧版本保留可查，当前版本取同 kind 下最大 version。
trials   ：每次试算的输入版本、候选/剩余/排除偏移与补齐结果。
archives ：确认入仓（或脚本预置）的成图，按入仓时间追加，永不覆盖；
           因此“上一份入仓图”在任何拒绝确认的情况下照常可取。
shoreline_sets    ：按入仓图号发布的岸线汇总，archive_id 唯一约束保证
                    “同一档只发布一份”；与格边/线表同事务写入，查询只读
                    已提交结果，因此只会看到完整发布的岸线。
shoreline_lines   ：每条岸线的段数与闭合标记，(archive_id, line_id) 主键。
shoreline_segments：岸线格边，按 (archive_id, wy, wx) 建索引——小窗查询
                    只按水格行列做索引范围扫描，无需读取整幅底图或全部岸线。
"""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

DEFAULT_DB_PATH = os.path.join("data", "marine.db")


def _db_path(db_path: Optional[str]) -> str:
    # 连接时再读环境变量，避免 import 时机早于环境变量设置而取到旧默认值。
    return db_path or os.environ.get("MARINE_DB_PATH", DEFAULT_DB_PATH)


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def _connect(db_path: Optional[str] = None) -> sqlite3.Connection:
    path = _db_path(db_path)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    # check_same_thread=False：FastAPI 同步依赖的“进入/端点/卸载”可能落在
    # anyio 线程池的不同线程上，但同一请求内这些阶段严格串行、不会并发
    # 使用同一连接，因此跨线程使用是安全的（默认 True 会直接抛
    # ProgrammingError，并在卸载阶段泄漏连接、进而引发 database is locked）。
    conn = sqlite3.connect(path, check_same_thread=False, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


@contextmanager
def get_conn(db_path: Optional[str] = None) -> Iterator[sqlite3.Connection]:
    conn = _connect(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@contextmanager
def connection_scope(db_path: Optional[str] = None) -> Iterator[sqlite3.Connection]:
    """FastAPI 依赖专用的请求级连接。

    关键：事务必须在端点内、响应返回之前显式 commit（见 commit_request），
    不能依赖本上下文的退出提交——同步生成器依赖的退出发生在响应发送之后的
    卸载阶段，紧接着到达的请求会在提交完成前读到旧数据（真实竞态）。
    退出时的 commit 只是幂等兜底。
    """
    conn = _connect(db_path)
    try:
        yield conn
    except Exception:
        conn.rollback()
        raise
    else:
        conn.commit()  # 幂等兜底：已显式提交过则为空操作
    finally:
        conn.close()


def commit_request(conn: sqlite3.Connection) -> None:
    """在端点返回响应前显式提交，保证后续请求立即可见。"""
    conn.commit()


SCHEMA = """
CREATE TABLE IF NOT EXISTS maps (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    kind       TEXT NOT NULL CHECK (kind IN ('base', 'target')),
    version    INTEGER NOT NULL,
    width      INTEGER NOT NULL,
    height     INTEGER NOT NULL,
    cells      TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (kind, version)
);

CREATE TABLE IF NOT EXISTS trials (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    base_version      INTEGER NOT NULL,
    target_version    INTEGER NOT NULL,
    offsets_requested TEXT NOT NULL,
    remaining         TEXT NOT NULL,
    excluded          TEXT NOT NULL,
    width             INTEGER NOT NULL,
    height            INTEGER NOT NULL,
    filled_cells      TEXT NOT NULL,
    filled_count      INTEGER NOT NULL,
    created_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS archives (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    trial_id       INTEGER REFERENCES trials(id),
    base_version   INTEGER NOT NULL,
    target_version INTEGER,
    width          INTEGER NOT NULL,
    height         INTEGER NOT NULL,
    cells          TEXT NOT NULL,
    source         TEXT NOT NULL CHECK (source IN ('confirmation', 'seed')),
    archived_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS shoreline_sets (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    archive_id    INTEGER NOT NULL UNIQUE REFERENCES archives(id),
    width         INTEGER NOT NULL,
    height        INTEGER NOT NULL,
    line_count    INTEGER NOT NULL,
    segment_count INTEGER NOT NULL,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS shoreline_lines (
    archive_id    INTEGER NOT NULL REFERENCES shoreline_sets(archive_id),
    line_id       INTEGER NOT NULL,
    segment_count INTEGER NOT NULL,
    closed        INTEGER NOT NULL CHECK (closed IN (0, 1)),
    PRIMARY KEY (archive_id, line_id)
);

CREATE TABLE IF NOT EXISTS shoreline_segments (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    archive_id INTEGER NOT NULL REFERENCES shoreline_sets(archive_id),
    line_id    INTEGER NOT NULL,
    seq        INTEGER NOT NULL,
    wx         INTEGER NOT NULL,
    wy         INTEGER NOT NULL,
    x0         INTEGER NOT NULL,
    y0         INTEGER NOT NULL,
    x1         INTEGER NOT NULL,
    y1         INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_shore_segments_window
    ON shoreline_segments(archive_id, wy, wx);
CREATE INDEX IF NOT EXISTS idx_shore_segments_line
    ON shoreline_segments(archive_id, line_id, seq);
"""


def init_db(db_path: Optional[str] = None) -> None:
    with get_conn(db_path) as conn:
        conn.executescript(SCHEMA)


# ---------------- maps ----------------

def insert_map(
    conn: sqlite3.Connection,
    kind: str,
    width: int,
    height: int,
    cells: List[str],
) -> Dict[str, Any]:
    row = conn.execute(
        "SELECT COALESCE(MAX(version), 0) AS v FROM maps WHERE kind = ?", (kind,)
    ).fetchone()
    version = row["v"] + 1
    created_at = _utcnow()
    cur = conn.execute(
        "INSERT INTO maps(kind, version, width, height, cells, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (kind, version, width, height, json.dumps(cells), created_at),
    )
    return {
        "id": cur.lastrowid,
        "kind": kind,
        "version": version,
        "width": width,
        "height": height,
        "cells": cells,
        "created_at": created_at,
    }


def _row_to_map(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "kind": row["kind"],
        "version": row["version"],
        "width": row["width"],
        "height": row["height"],
        "cells": json.loads(row["cells"]),
        "created_at": row["created_at"],
    }


def get_current_map(conn: sqlite3.Connection, kind: str) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        "SELECT * FROM maps WHERE kind = ? ORDER BY version DESC LIMIT 1", (kind,)
    ).fetchone()
    return _row_to_map(row) if row else None


def get_map_by_version(
    conn: sqlite3.Connection, kind: str, version: int
) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        "SELECT * FROM maps WHERE kind = ? AND version = ?", (kind, version)
    ).fetchone()
    return _row_to_map(row) if row else None


# ---------------- trials ----------------

def insert_trial(
    conn: sqlite3.Connection,
    base_version: int,
    target_version: int,
    offsets_requested: List[Tuple[int, int]],
    remaining: List[Tuple[int, int]],
    excluded: List[Tuple[int, int, int]],
    width: int,
    height: int,
    filled_cells: List[str],
    filled_count: int,
) -> int:
    cur = conn.execute(
        "INSERT INTO trials(base_version, target_version, offsets_requested, "
        "remaining, excluded, width, height, filled_cells, filled_count, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            base_version,
            target_version,
            json.dumps([list(o) for o in offsets_requested]),
            json.dumps([list(o) for o in remaining]),
            json.dumps([list(e) for e in excluded]),
            width,
            height,
            json.dumps(filled_cells),
            filled_count,
            _utcnow(),
        ),
    )
    return int(cur.lastrowid)


def get_trial(conn: sqlite3.Connection, trial_id: int) -> Optional[Dict[str, Any]]:
    row = conn.execute("SELECT * FROM trials WHERE id = ?", (trial_id,)).fetchone()
    if not row:
        return None
    return {
        "trial_id": row["id"],
        "base_version": row["base_version"],
        "target_version": row["target_version"],
        "offsets_requested": json.loads(row["offsets_requested"]),
        "remaining": [tuple(o) for o in json.loads(row["remaining"])],
        "excluded": [tuple(e) for e in json.loads(row["excluded"])],
        "width": row["width"],
        "height": row["height"],
        "filled_cells": json.loads(row["filled_cells"]),
        "filled_count": row["filled_count"],
        "created_at": row["created_at"],
    }


# ---------------- archives ----------------

def insert_archive(
    conn: sqlite3.Connection,
    cells: List[str],
    width: int,
    height: int,
    base_version: int,
    target_version: Optional[int],
    source: str,
    trial_id: Optional[int] = None,
) -> Dict[str, Any]:
    archived_at = _utcnow()
    cur = conn.execute(
        "INSERT INTO archives(trial_id, base_version, target_version, width, height, "
        "cells, source, archived_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            trial_id,
            base_version,
            target_version,
            width,
            height,
            json.dumps(cells),
            source,
            archived_at,
        ),
    )
    return {
        "archive_id": cur.lastrowid,
        "trial_id": trial_id,
        "base_version": base_version,
        "target_version": target_version,
        "width": width,
        "height": height,
        "cells": cells,
        "source": source,
        "archived_at": archived_at,
    }


def get_archive(conn: sqlite3.Connection, archive_id: int) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        "SELECT * FROM archives WHERE id = ?", (archive_id,)
    ).fetchone()
    return _row_to_archive(row) if row else None


def get_latest_archive(conn: sqlite3.Connection) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        "SELECT * FROM archives ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return _row_to_archive(row) if row else None


def list_archives(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    rows = conn.execute("SELECT * FROM archives ORDER BY id DESC").fetchall()
    return [_row_to_archive(r) for r in rows]


def _row_to_archive(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "archive_id": row["id"],
        "trial_id": row["trial_id"],
        "base_version": row["base_version"],
        "target_version": row["target_version"],
        "width": row["width"],
        "height": row["height"],
        "cells": json.loads(row["cells"]),
        "source": row["source"],
        "archived_at": row["archived_at"],
    }


def archive_exists_for_trial(conn: sqlite3.Connection, trial_id: int) -> bool:
    row = conn.execute(
        "SELECT 1 FROM archives WHERE trial_id = ? LIMIT 1", (trial_id,)
    ).fetchone()
    return row is not None


# ---------------- shorelines ----------------

def insert_shoreline_set(
    conn: sqlite3.Connection,
    archive_id: int,
    width: int,
    height: int,
    lines: Sequence[Any],
) -> Dict[str, Any]:
    """把一档入仓图的岸线（汇总 + 线表 + 全部格边）写入当前事务。

    lines 为 app.shoreline.Line 序列（下标即 line_id）。调用方负责提交。
    若该档已发布（archive_id 唯一约束），抛 sqlite3.IntegrityError，
    由调用方回滚后改读已发布结果——保证“同一档只发布一份”。
    """
    line_list = list(lines)
    segment_count = sum(len(line.segments) for line in line_list)
    created_at = _utcnow()
    conn.execute(
        "INSERT INTO shoreline_sets(archive_id, width, height, line_count, "
        "segment_count, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (archive_id, width, height, len(line_list), segment_count, created_at),
    )
    conn.executemany(
        "INSERT INTO shoreline_lines(archive_id, line_id, segment_count, closed) "
        "VALUES (?, ?, ?, ?)",
        [
            (archive_id, line_id, len(line.segments), 1 if line.closed else 0)
            for line_id, line in enumerate(line_list)
        ],
    )
    conn.executemany(
        "INSERT INTO shoreline_segments(archive_id, line_id, seq, wx, wy, "
        "x0, y0, x1, y1) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                archive_id,
                line_id,
                seq,
                seg.water[0],
                seg.water[1],
                seg.start[0],
                seg.start[1],
                seg.end[0],
                seg.end[1],
            )
            for line_id, line in enumerate(line_list)
            for seq, seg in enumerate(line.segments)
        ],
    )
    return {
        "archive_id": archive_id,
        "width": width,
        "height": height,
        "line_count": len(line_list),
        "segment_count": segment_count,
        "created_at": created_at,
    }


def get_shoreline_set(
    conn: sqlite3.Connection, archive_id: int
) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        "SELECT * FROM shoreline_sets WHERE archive_id = ?", (archive_id,)
    ).fetchone()
    if not row:
        return None
    return {
        "archive_id": row["archive_id"],
        "width": row["width"],
        "height": row["height"],
        "line_count": row["line_count"],
        "segment_count": row["segment_count"],
        "created_at": row["created_at"],
    }


def list_shoreline_lines(
    conn: sqlite3.Connection, archive_id: int
) -> List[Dict[str, Any]]:
    rows = conn.execute(
        "SELECT line_id, segment_count, closed FROM shoreline_lines "
        "WHERE archive_id = ? ORDER BY line_id",
        (archive_id,),
    ).fetchall()
    return [
        {
            "line_id": r["line_id"],
            "segment_count": r["segment_count"],
            "closed": bool(r["closed"]),
        }
        for r in rows
    ]


def _row_to_segment(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "line_id": row["line_id"],
        "seq": row["seq"],
        "start": (row["x0"], row["y0"]),
        "end": (row["x1"], row["y1"]),
        "water_cell": (row["wx"], row["wy"]),
    }


def list_shoreline_segments(
    conn: sqlite3.Connection, archive_id: int
) -> List[Dict[str, Any]]:
    """整幅读取：全部格边按 (line_id, seq) 升序。"""
    rows = conn.execute(
        "SELECT line_id, seq, wx, wy, x0, y0, x1, y1 FROM shoreline_segments "
        "WHERE archive_id = ? ORDER BY line_id, seq",
        (archive_id,),
    ).fetchall()
    return [_row_to_segment(r) for r in rows]


def list_shoreline_segments_window(
    conn: sqlite3.Connection,
    archive_id: int,
    row0: int,
    col0: int,
    rows: int,
    cols: int,
) -> List[Dict[str, Any]]:
    """行列窗口读取：只按水格行列做索引范围扫描，不读整幅底图或全部岸线。"""
    found = conn.execute(
        "SELECT line_id, seq, wx, wy, x0, y0, x1, y1 FROM shoreline_segments "
        "WHERE archive_id = ? AND wy >= ? AND wy < ? AND wx >= ? AND wx < ? "
        "ORDER BY line_id, seq",
        (archive_id, row0, row0 + rows, col0, col0 + cols),
    ).fetchall()
    return [_row_to_segment(r) for r in found]
