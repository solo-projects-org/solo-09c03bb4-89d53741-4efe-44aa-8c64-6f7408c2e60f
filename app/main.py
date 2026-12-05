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
POST   /archives/{archive_id}/shorelines          按入仓图号生成并发布岸线（幂等；并发只发布一份）
GET    /archives/{archive_id}/shorelines          整幅读取岸线（线汇总 + 全部格边）
GET    /archives/{archive_id}/shorelines/window   按行列窗口读取岸线格边
GET    /health                        健康检查
"""
from __future__ import annotations

import sqlite3
from contextlib import asynccontextmanager
from typing import List

from fastapi import Depends, FastAPI, HTTPException, Query, Response

from . import database as db
from . import shoreline
from .models import (
    ArchiveOut,
    ConfirmOut,
    ExcludedOffset,
    MapIn,
    MapOut,
    Offset,
    ShorelineFullOut,
    ShorelineLineOut,
    ShorelineSegmentOut,
    ShorelineSetOut,
    ShorelineWindowOut,
    TrialIn,
    TrialOut,
    WindowSpec,
)
from .service import Grid, run_trial


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    yield


app = FastAPI(
    title="港区水陆图补档服务",
    version="1.1.0",
    description="基于整格偏移试算的基准图补齐与入仓服务，含按入仓图号生成/分窗读取岸线（SQLite 持久化）。",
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


# ---------------- 岸线生成与查询 ----------------

@app.post("/archives/{archive_id}/shorelines", response_model=ShorelineSetOut, status_code=201)
def post_shorelines(
    archive_id: int,
    response: Response,
    conn: sqlite3.Connection = Depends(conn_dep),
) -> ShorelineSetOut:
    """按入仓图号生成岸线并发布（保存于原 SQLite 库）。

    - 已发布：幂等返回既有结果（200），不重复生成；
    - 并发生成同一档：archive_id 唯一约束保证只发布一份，后到请求
      回滚后改读先完成者的结果（200）；
    - 生成失败：不留下任何半成品，可原样重试；
    - 生成只读入仓图快照、只写岸线表，期间原图照常换报。
    """
    archive = db.get_archive(conn, archive_id)
    if archive is None:
        raise HTTPException(status_code=404, detail=f"入仓图 {archive_id} 不存在")

    existing = db.get_shoreline_set(conn, archive_id)
    if existing is not None:
        response.status_code = 200
        return ShorelineSetOut(**existing)

    result = shoreline.extract_shorelines(
        archive["width"], archive["height"], archive["cells"]
    )
    try:
        summary = db.insert_shoreline_set(
            conn,
            archive_id=archive_id,
            width=archive["width"],
            height=archive["height"],
            lines=result.lines,
        )
        db.commit_request(conn)  # 汇总+线表+格边同一事务提交，查询只见完整发布
    except sqlite3.IntegrityError:
        # 并发竞争：另一请求已抢先发布同一档，回滚后读取其结果
        conn.rollback()
        winner = db.get_shoreline_set(conn, archive_id)
        if winner is None:  # 防御：唯一约束冲突却只能来自同一档已发布
            raise HTTPException(status_code=500, detail="岸线发布状态异常，请重试")
        response.status_code = 200
        return ShorelineSetOut(**winner)
    return ShorelineSetOut(**summary)


@app.get("/archives/{archive_id}/shorelines", response_model=ShorelineFullOut)
def get_shorelines(
    archive_id: int, conn: sqlite3.Connection = Depends(conn_dep)
) -> ShorelineFullOut:
    """整幅读取：线汇总 + 全部格边（按 line_id、seq 升序）。"""
    sset = db.get_shoreline_set(conn, archive_id)
    if sset is None:
        raise HTTPException(
            status_code=404,
            detail=f"入仓图 {archive_id} 尚未发布岸线，请先 POST 生成",
        )
    lines = db.list_shoreline_lines(conn, archive_id)
    segments = db.list_shoreline_segments(conn, archive_id)
    return ShorelineFullOut(
        **sset,
        lines=[ShorelineLineOut(**l) for l in lines],
        segments=[ShorelineSegmentOut(**s) for s in segments],
    )


@app.get("/archives/{archive_id}/shorelines/window", response_model=ShorelineWindowOut)
def get_shoreline_window(
    archive_id: int,
    row0: int = Query(ge=0, description="窗口起始行（格坐标，含）"),
    col0: int = Query(ge=0, description="窗口起始列（格坐标，含）"),
    rows: int = Query(ge=1, description="窗口行数"),
    cols: int = Query(ge=1, description="窗口列数"),
    conn: sqlite3.Connection = Depends(conn_dep),
) -> ShorelineWindowOut:
    """按行列窗口读取岸线格边。

    格边按相邻水格归属窗口；只按水格行列做索引范围扫描，
    无需读取整幅底图或全部岸线。
    """
    sset = db.get_shoreline_set(conn, archive_id)
    if sset is None:
        raise HTTPException(
            status_code=404,
            detail=f"入仓图 {archive_id} 尚未发布岸线，请先 POST 生成",
        )
    if row0 + rows > sset["height"] or col0 + cols > sset["width"]:
        raise HTTPException(
            status_code=422,
            detail=(
                f"窗口越界：图幅 {sset['width']}x{sset['height']}，"
                f"窗口 row0={row0} col0={col0} rows={rows} cols={cols}"
            ),
        )
    segments = db.list_shoreline_segments_window(
        conn, archive_id, row0, col0, rows, cols
    )
    return ShorelineWindowOut(
        archive_id=archive_id,
        window=WindowSpec(row0=row0, col0=col0, rows=rows, cols=cols),
        segment_count=len(segments),
        segments=[ShorelineSegmentOut(**s) for s in segments],
    )


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}
