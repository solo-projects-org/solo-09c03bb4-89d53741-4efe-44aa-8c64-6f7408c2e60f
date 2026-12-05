# 港区水陆图补档服务

基于整格偏移试算的基准图补齐服务：FastAPI + SQLite，Docker Compose 一键启动。

## 业务规则

- 每张图最多 128×128 格，格值为 `water`（水）、`land`（陆）、`unknown`（未判），
  `cells` 按行优先（row-major）一维数组存储。
- 偏移 `(dx, dy)` 语义：待校图整体平移 `(dx, dy)` 后与基准图对齐，即
  **基准格 `(x, y)` 对应待校格 `(x-dx, y-dy)`**；待校图越界位置按未判处理。
- 试算规则：
  1. 某偏移下只要存在一个双方均已判且水陆不同的格，该偏移即被排除；
  2. 基准图已判格原样保留、绝不改写；基准图未判格仅在**剩余的每个偏移**下
     都得到**同一个已判值**时才补齐，否则保持未判；
  3. 无剩余偏移时不补齐，补齐图即基准图原样。
- 确认入仓的拒绝条件（均返回 409）：
  - 试算已无剩余偏移；
  - 基准图或待校图在试算之后被换报（版本不一致，内容相同也算换报）；
  - 同一试算重复确认。
- 入仓图只追加、不覆盖；拒绝确认不影响既有入仓图，`GET /archives/latest`
  永远取到最近一次成功入仓的成图。

## 目录结构

```
.
├── app/
│   ├── main.py        # FastAPI 路由与确认守卫
│   ├── service.py     # 纯函数试算逻辑（偏移筛选 + 一致补齐）
│   ├── database.py    # SQLite 连接/建表/CRUD
│   └── models.py      # Pydantic 请求响应模型与输入校验
├── scripts/
│   ├── demo_requests.py   # 端到端试跑脚本（仅标准库）
│   └── seed_archive.py    # 预置一份历史入仓图（可重复执行）
├── tests/             # pytest：纯逻辑单测 + TestClient 集成 + 真实 uvicorn 回归
├── Dockerfile
├── docker-compose.yml
└── requirements.txt
```

## 用 Docker Compose 启动

```bash
docker compose up --build -d
curl http://127.0.0.1:8000/health          # {"status":"ok"}
# 交互式文档：http://127.0.0.1:8000/docs
```

SQLite 数据文件位于容器内 `/data/marine.db`，由命名卷 `marine-data` 持久化，
可用 `MARINE_DB_PATH` 环境变量覆盖路径。

（可选）预置一份“上一份入仓图”：

```bash
docker compose exec marine-api python scripts/seed_archive.py
```

## 试跑请求

容器/服务起来后直接跑端到端脚本（覆盖正常试算、补齐、重复确认、
两种换报拒绝、无剩余偏移拒绝、历史入仓图可取、非法输入 422）：

```bash
python scripts/demo_requests.py            # 默认 http://127.0.0.1:8000
python scripts/demo_requests.py http://host:port
```

手工 curl 示例：

```bash
# 上报基准图 2x2
curl -s -X POST http://127.0.0.1:8000/maps -H 'Content-Type: application/json' -d '{
  "kind": "base", "width": 2, "height": 2,
  "cells": ["water", "unknown", "land", "land"]
}'
# 上报待校图 2x2
curl -s -X POST http://127.0.0.1:8000/maps -H 'Content-Type: application/json' -d '{
  "kind": "target", "width": 2, "height": 2,
  "cells": ["water", "water", "land", "unknown"]
}'
# 试算：返回剩余偏移、被排除偏移（含冲突格数）与补齐后的基准图
curl -s -X POST http://127.0.0.1:8000/trials -H 'Content-Type: application/json' -d '{
  "offsets": [{"dx": 0, "dy": 0}, {"dx": 1, "dy": 0}]
}'
# 确认入仓（trial_id 用上一步返回值）
curl -s -X POST http://127.0.0.1:8000/trials/1/confirm
# 取最新入仓图
curl -s http://127.0.0.1:8000/archives/latest
```

## API 一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/maps` | 上报/换报基准图(`base`)或待校图(`target`)，版本自动递增 |
| GET | `/maps/{kind}/current` | 取某类图当前版本 |
| GET | `/maps/{kind}/versions/{version}` | 取某类图历史版本 |
| POST | `/trials` | 用当前两图 + 偏移清单试算，结果持久化并返回 |
| GET | `/trials/{trial_id}` | 查试算记录 |
| POST | `/trials/{trial_id}/confirm` | 确认入仓（带状态守卫，失败 409） |
| GET | `/archives/latest` | 最新入仓图 |
| GET | `/archives/{archive_id}` | 按编号取入仓图 |
| GET | `/archives` | 入仓流水 |
| GET | `/health` | 健康检查 |

## 本地非容器运行

```bash
pip install -r requirements.txt
export MARINE_DB_PATH=$(pwd)/data/marine.db
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

## 测试

```bash
pip install -r requirements.txt pytest httpx
pytest -q
```

- `tests/test_service.py`：试算纯逻辑（冲突排除、一致补齐、越界按未判、
  基准已判格不改写、偏移去重等）；
- `tests/test_api.py`：基于 TestClient 的接口与确认守卫；
- `tests/test_live_http.py`：拉起真实 uvicorn 子进程，回归提交时序/线程问题；
- `tests/test_seed_script.py`：种子脚本幂等性。

## 设计要点

- 写端点在**返回响应前显式 `commit`**：FastAPI 同步依赖的卸载发生在响应发送
  之后，若把提交放在依赖退出阶段，紧接到达的请求可能读不到本次写入（真实
  竞态，已由 `test_live_http.py` 回归覆盖）。
- SQLite 连接 `check_same_thread=False`：同一请求的依赖阶段由线程池调度到
  不同线程但严格串行，不会并发使用同一连接；配合 WAL 与 `busy_timeout`。
- 换报判定基于版本号而非内容：即使新图与旧图完全相同，版本递增即视为换报，
  旧试算一律拒绝确认，避免语义歧义。
