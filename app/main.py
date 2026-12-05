"""FastAPI 补档接口。

接口一览
========
POST   /maps                          上报/换报基准图(base)或待校图(target)，自动递增版本
GET    /maps/{kind}/current           取某类图的当前版本
GET    /maps/{kind}/versions/{ver}    取某类图的指定历史版本
POST   /trials                        用当前两图 + 偏移清单试算
GET    /trials/{trial_id}             查试算记录
POST   /trials/{trial_id}/confirm     确认试算结果入仓（带状态校验）
GET    /archives/latest               取最新一份入仓图（拒绝确认时仍可取上一份）
GET    /archives/{archive_id}         按编号取入仓图
GET    /archives                      列入仓图流水
GET    /health                        健康检查
"""
from __future__ import annotations

import sqlite3
from contextlib import asynccontextmanager
from typing import List

from fastapi import Depends, FastAPI, HTTPException

from . import database as db
from .models import (
    ArchiveOut,
    ConfirmOut,
    ExcludedOffset,
    MapIn,
    MapOut,
    Offset,
    TrialIn,
    TrialOut,
)
from .service import Grid, run_trial


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    yield


app = FastAPI(
    title="港区水陆图补档服务",
    version="1.0.0",
    description="基于整格偏移试算的基准图补齐与入仓服务（SQLite 持久化）。",
    lifespan=lifespan,
)


def conn_dep() -> sqlite3.Connection:
    # 请求级连接；connection_scope 在依赖内（响应返回前）完成提交。
    with db.connection_scope() as conn:
        yield conn


# ---------------- 图件上报 ----------------

@app.post("/maps", response_model=MapOut, status_code=201)
def post_map(payload: MapIn, conn: sqlite3.Connection = Depends(conn_dep)) -> MapOut:
    saved = db.insert_map(
        conn, payload.kind, payload.width, payload.height, payload.cells
    )
    db.commit_request(conn)  # 响应返回前落库，避免与后续请求产生竞态
    return MapOut(**saved)


@app.get("/maps/{kind}/current", response_model=MapOut)
def get_current(kind: str, conn: sqlite3.Connection = Depends(conn_dep)) -> MapOut:
    if kind not in ("base", "target"):
        raise HTTPException(status_code=422, detail="kind 只能是 base 或 target")
    saved = db.get_current_map(conn, kind)
    if saved is None:
        raise HTTPException(status_code=404, detail=f"尚未上报 {kind} 图")
    return MapOut(**saved)


@app.get("/maps/{kind}/versions/{version}", response_model=MapOut)
def get_version(
    kind: str, version: int, conn: sqlite3.Connection = Depends(conn_dep)
) -> MapOut:
    if kind not in ("base", "target"):
        raise HTTPException(status_code=422, detail="kind 只能是 base 或 target")
    saved = db.get_map_by_version(conn, kind, version)
    if saved is None:
        raise HTTPException(status_code=404, detail=f"{kind} 图版本 {version} 不存在")
    return MapOut(**saved)


# ---------------- 试算 ----------------

@app.post("/trials", response_model=TrialOut, status_code=201)
def post_trial(
    payload: TrialIn, conn: sqlite3.Connection = Depends(conn_dep)
) -> TrialOut:
    base = db.get_current_map(conn, "base")
    target = db.get_current_map(conn, "target")
    if base is None or target is None:
        missing = "base" if base is None else "target"
        raise HTTPException(
            status_code=409, detail=f"缺少图件，无法试算：尚未上报 {missing} 图"
        )

    base_grid = Grid(base["width"], base["height"], tuple(base["cells"]))
    target_grid = Grid(target["width"], target["height"], tuple(target["cells"]))
    offsets = [(o.dx, o.dy) for o in payload.offsets]

    result = run_trial(base_grid, target_grid, offsets)

    trial_id = db.insert_trial(
        conn,
        base_version=base["version"],
        target_version=target["version"],
        offsets_requested=offsets,
        remaining=list(result.remaining),
        excluded=list(result.excluded),
        width=base["width"],
        height=base["height"],
        filled_cells=list(result.filled_cells),
        filled_count=result.filled_count,
    )
    db.commit_request(conn)

    return TrialOut(
        trial_id=trial_id,
        base_version=base["version"],
        target_version=target["version"],
        remaining_offsets=[Offset(dx=dx, dy=dy) for dx, dy in result.remaining],
        excluded_offsets=[
            ExcludedOffset(dx=dx, dy=dy, conflict_count=cnt)
            for dx, dy, cnt in result.excluded
        ],
        width=base["width"],
        height=base["height"],
        filled_cells=list(result.filled_cells),
        filled_count=result.filled_count,
    )


@app.get("/trials/{trial_id}", response_model=TrialOut)
def get_trial(trial_id: int, conn: sqlite3.Connection = Depends(conn_dep)) -> TrialOut:
    rec = db.get_trial(conn, trial_id)
    if rec is None:
        raise HTTPException(status_code=404, detail=f"试算记录 {trial_id} 不存在")
    return TrialOut(
        trial_id=rec["trial_id"],
        base_version=rec["base_version"],
        target_version=rec["target_version"],
        remaining_offsets=[Offset(dx=dx, dy=dy) for dx, dy in rec["remaining"]],
        excluded_offsets=[
            ExcludedOffset(dx=dx, dy=dy, conflict_count=cnt)
            for dx, dy, cnt in rec["excluded"]
        ],
        width=rec["width"],
        height=rec["height"],
        filled_cells=rec["filled_cells"],
        filled_count=rec["filled_count"],
    )


# ---------------- 确认入仓 ----------------

@app.post("/trials/{trial_id}/confirm", response_model=ConfirmOut)
def confirm_trial(
    trial_id: int, conn: sqlite3.Connection = Depends(conn_dep)
) -> ConfirmOut:
    rec = db.get_trial(conn, trial_id)
    if rec is None:
        raise HTTPException(status_code=404, detail=f"试算记录 {trial_id} 不存在")

    if db.archive_exists_for_trial(conn, trial_id):
        raise HTTPException(
            status_code=409, detail=f"试算 {trial_id} 已确认入仓，不能重复确认"
        )

    if not rec["remaining"]:
        raise HTTPException(
            status_code=409,
            detail="该试算已无剩余偏移，拒绝确认入仓",
        )

    base = db.get_current_map(conn, "base")
    target = db.get_current_map(conn, "target")
    if base is None or target is None:  # 理论上不会发生，防御性处理
        raise HTTPException(status_code=409, detail="当前缺少基准图或待校图，拒绝确认")
    if base["version"] != rec["base_version"]:
        raise HTTPException(
            status_code=409,
            detail=(
                f"基准图已换报（试算基于版本 {rec['base_version']}，"
                f"当前版本 {base['version']}），拒绝确认入仓"
            ),
        )
    if target["version"] != rec["target_version"]:
        raise HTTPException(
            status_code=409,
            detail=(
                f"待校图已换报（试算基于版本 {rec['target_version']}，"
                f"当前版本 {target['version']}），拒绝确认入仓"
            ),
        )

    archived = db.insert_archive(
        conn,
        cells=rec["filled_cells"],
        width=rec["width"],
        height=rec["height"],
        base_version=rec["base_version"],
        target_version=rec["target_version"],
        source="confirmation",
        trial_id=trial_id,
    )
    db.commit_request(conn)
    return ConfirmOut(
        archive_id=archived["archive_id"],
        trial_id=trial_id,
        base_version=archived["base_version"],
        target_version=archived["target_version"],
        width=archived["width"],
        height=archived["height"],
        cells=archived["cells"],
        archived_at=archived["archived_at"],
    )


# ---------------- 入仓图查询 ----------------

@app.get("/archives/latest", response_model=ArchiveOut)
def latest_archive(conn: sqlite3.Connection = Depends(conn_dep)) -> ArchiveOut:
    rec = db.get_latest_archive(conn)
    if rec is None:
        raise HTTPException(status_code=404, detail="尚无入仓图")
    return ArchiveOut(**rec)


@app.get("/archives", response_model=List[ArchiveOut])
def list_archive(conn: sqlite3.Connection = Depends(conn_dep)) -> List[ArchiveOut]:
    return [ArchiveOut(**r) for r in db.list_archives(conn)]


@app.get("/archives/{archive_id}", response_model=ArchiveOut)
def get_archive(
    archive_id: int, conn: sqlite3.Connection = Depends(conn_dep)
) -> ArchiveOut:
    rec = db.get_archive(conn, archive_id)
    if rec is None:
        raise HTTPException(status_code=404, detail=f"入仓图 {archive_id} 不存在")
    return ArchiveOut(**rec)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}
