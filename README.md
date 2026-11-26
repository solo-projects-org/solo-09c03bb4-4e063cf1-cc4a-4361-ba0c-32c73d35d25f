# 环线计时成绩核对 API

FastAPI 服务，用于成绩入库前核对单名跑者的计时毯读数。输入起跑时刻、总圈数、单圈耗时闭区间、芯片读数以及可选的裁判实测时刻，输出：

- 所有可行完整过线序列的末圈时刻一致：给出唯一净用时；
- 末圈时刻有多个：给出最早、最晚末圈时刻及各自对应的一条完整过线序列；
- 不存在完整可行序列：返回 `pending_review` / `待核`。

## 口径说明

设起跑时刻为 \(t_0\)，第 \(i\) 圈过线时刻为 \(t_i\)。序列必须满足：

1. \(t_1 < t_2 < \cdots < t_N\)，且与 \(t_0\) 也严格递增；
2. `min_lap_ms <= t_i - t_{i-1} <= max_lap_ms`，区间为闭区间；
3. 若裁判给了第 \(i\) 圈实测时刻，则 \(t_i\) 固定为该值，可补上电子毯漏读的圈；
4. 其他圈从 `readings_ms` 中选择一个读数作为候选过线时刻。

同一次过线可能产生多条芯片读数，因此未被选中的读数不会被当作额外圈数；完全相同的毫秒时间戳会去重。当前把读数视为“候选过线时刻”，不把若干邻近读数强制聚合为一次过线——如果业务要求按时间窗或首/末读数聚合，还需要额外的聚合规则（见文末“待补事项”）。

## 启动

```bash
docker compose up --build
```

服务默认监听：

- API：<http://localhost:8000>
- 交互式文档：<http://localhost:8000/docs>
- 健康检查：<http://localhost:8000/health>

如本机 `8000` 端口被占用：

```bash
HOST_PORT=18080 docker compose up --build
```

非 Docker 的本地开发方式：

```bash
python -m pip install -r requirements-dev.txt
uvicorn app.main:app --reload --port 8000
```

## 可直接试的请求

仓库在 `examples/` 下提供了 JSON 请求和 [`requests.http`](examples/requests.http)。服务启动后可直接执行：

```bash
curl -sS -X POST http://localhost:8000/verify \
  -H 'Content-Type: application/json' \
  --data @examples/01_unique_finish.json | python3 -m json.tool --no-ensure-ascii
```

或一次试完四个关键情形：

```bash
./examples/try_examples.sh
```

### 1. 末圈时刻唯一

```bash
curl -sS -X POST http://localhost:8000/verify \
  -H 'Content-Type: application/json' \
  -d '{
    "runner_id": "runner-001",
    "start_time_ms": 0,
    "total_laps": 2,
    "min_lap_ms": 10000,
    "max_lap_ms": 20000,
    "readings_ms": [10000, 10000, 15000, 25000]
  }'
```

虽然第一圈可取 `10000` 或 `15000`，末圈都只能是 `25000`，因此返回：

```json
{
  "status": "finish_time_unique",
  "finish_time_unique": true,
  "finish_time_ms": 25000,
  "net_time_ms": 25000,
  "crossing_times_ms": [10000, 25000]
}
```

### 2. 末圈时刻有多个

```bash
curl -sS -X POST http://localhost:8000/verify \
  -H 'Content-Type: application/json' \
  -d '{
    "start_time_ms": 0,
    "total_laps": 2,
    "min_lap_ms": 10000,
    "max_lap_ms": 20000,
    "readings_ms": [10000, 15000, 25000, 30000]
  }'
```

关键响应字段：

```json
{
  "status": "multiple_finish_times",
  "feasible_finish_time_count": 2,
  "earliest_finish_time_ms": 25000,
  "latest_finish_time_ms": 30000,
  "earliest_sequence": [10000, 25000],
  "latest_sequence": [15000, 30000],
  "earliest_sequences": [[10000, 25000]],
  "latest_sequences": [[15000, 30000]]
}
```

`earliest` / `latest` 对象还包含净用时、每圈耗时、来源和校验结果。最早端点返回该端点下字典序最小的路径，最晚端点返回字典序最大的路径；`sequence_count_at_this_finish` 给出同一末圈时刻下的序列数，但不展开可能指数级增长的全部路径。

### 3. 裁判时刻补漏读

```bash
curl -sS -X POST http://localhost:8000/verify \
  -H 'Content-Type: application/json' \
  -d @examples/03_manual_fill.json
```

也支持单条写法：

```json
{
  "start_time_ms": 0,
  "total_laps": 2,
  "lap_duration_interval_ms": [10000, 20000],
  "readings_ms": [20000],
  "judge_lap": 1,
  "judge_time_ms": 10000
}
```

### 4. 无解，报待核

```bash
curl -i -sS -X POST http://localhost:8000/verify \
  -H 'Content-Type: application/json' \
  --data @examples/04_no_solution.json
```

业务无解仍返回 HTTP `200`，响应中：

```json
{
  "status": "pending_review",
  "status_zh": "待核",
  "can_store_net_time": false,
  "feasible_finish_time_count": 0,
  "diagnostics": {
    "first_unreachable_lap": 3
  }
}
```

请求格式错误或超过 `3000` 条读数、`50` 圈时返回 HTTP `422`。

### 5. 裁判更正一条实测：只重算受影响区段

连续核对同一名 `runner_id` 时，只要以下五项一致，就复用进程内缓存的分段 DP 结果：

- 起跑时刻 `start_time_ms`
- 总圈数 `total_laps`
- 单圈耗时闭区间 `[min_lap_ms, max_lap_ms]`
- **去重并排序后**的芯片读数（请求里的顺序、重复条数不影响命中）
- 跑者编号 `runner_id`

区段边界为：起跑（第 `0` 圈）、每个裁判实测圈、末圈（第 `total_laps` 圈，若该圈也有实测则只算一个边界）。相邻边界 `(a, b]` 构成一个区段，起点固定为起跑时刻或 `manual[a]`，终点固定为 `manual[b]` 或末圈的自由读数层。每个区段独立跑同一份滑动窗口 DP，因此：

- **改动**一条实测 `p`：只重算两端端点变化的 `(prev, p]` 与 `(p, next]`；
- **新增**一条实测 `p`：原 `(a, b]` 被拆成 `(a, p]`、`(p, b]`，只重算这两个新区段；
- **删除**一条实测 `p`：`(a, p]`、`(p, b]` 合并为 `(a, b]`，只重算合并后的区段；
- 其他端点未变的区段直接共享同一份不可变结果。

即使上一次因前段无解返回 `pending_review` / `待核`，所有后段在当次仍会被独立算出并缓存；更正前段后，端点未受影响的更远后段照样复用。回执（状态、完整序列总数 `feasible_sequence_count`、最早/最晚末圈 witness、`diagnostics.first_unreachable_lap` 等所有字段）由分段结果重新汇总，与用本次输入从头核对**逐字段一致**。

进程只保留**最近一次完整核对**（包括一次完整的待核结论）的一组分段结果，新的成功核对会整体替换旧槽位。缓存实现见 `app/cache.py`：单槽 + `RLock`，分段对象发布后不再修改；请求在锁外按各自输入计算，发布是一次引用替换，所以并发请求不会互相串结果；只有在整份回执构建成功后才发布，计算/校验报错时旧分段结果原样保留。

每个核对响应附带可观察复用情况的响应头（不改变 JSON 回执本体）：

| 响应头 | 含义 |
| --- | --- |
| `X-Reconcile-Cache-Status` | `cold-full-recompute`（跑者/指纹不匹配的全量重算）或 `incremental` |
| `X-Segments-Total` / `X-Segments-Reused` / `X-Segments-Recomputed` | 区段计数 |
| `X-Reused-Segments` / `X-Recomputed-Segments` | 形如 `0-2,2-4` 的区段（`起边界圈-终边界圈`），无则为 `-` |
| `X-Cache-Sequence` | 进程内第几次发布的分段结果 |

另有：

- `GET /cache/status`：查看当前唯一槽位的跑者、指纹、各区段边界/最早不可达圈与累计计数；
- `POST /cache/reset`（及 `DELETE /cache`）：清空槽位，便于确定性演示。

可直接试跑的“更正请求”成对放在：

- `examples/06_correction_before.json`、`examples/07_correction_after.json`：把第 4 圈实测 `40 → 42`，响应头显示只重算 `2-4`、`4-6`，复用 `0-2`；
- `examples/08_pending_before.json`、`examples/09_pending_after.json`：起先第 2 圈不可达报 `待核`，更正 `25 → 20` 后恢复可行，未改动的远段 `4-6`、`6-7` 被复用。

一键演示（会先 reset，依次跑这四组并打印响应头与结论）：

```bash
./examples/try_correction.sh
# 端口被占用时：BASE_URL=http://localhost:18080 ./examples/try_correction.sh
```

注意：分段缓存是**单进程内**状态。镜像的 Dockerfile/Compose 默认只启动一个 Uvicorn worker；若自行加 `--workers N`，每个 worker 各持一个槽位，同一跑者的连续请求需保持会话粘滞才能跨请求命中。

## 请求字段

规范字段：

| 字段 | 说明 |
| --- | --- |
| `runner_id` | 可选跑者编号，原样回显 |
| `start_time_ms` | 起跑时刻，整数毫秒 |
| `total_laps` | 总圈数，`1..50` |
| `min_lap_ms` / `max_lap_ms` | 单圈耗时闭区间上下界 |
| `lap_duration_interval_ms` | 可替代两个字段，写成 `[min, max]` |
| `readings_ms` | 读数时刻数组，最多 `3000` 条；也支持 `{ "time_ms": ... }` 对象 |
| `manual_times` | 可选裁判时刻；支持 `{"2": 123}`、`[{"lap": 2, "time_ms": 123}]`、`[[2, 123]]` |
| `judge_lap` + `judge_time_ms` | 只填一个裁判时刻时的简写 |

接口同时接受常见别名和中文键，例如 `start_time`、`laps`、`readings`、`起跑时刻`、`总圈数`、`单圈耗时闭区间`、`读数时刻`、`裁判实测`。

路径别名：

- `POST /`
- `POST /verify`
- `POST /reconcile`
- `POST /api/reconcile`
- `POST /api/v1/reconcile`

## 实现与复杂度

核心是 `app/reconcile.py` 中的分层动态规划：

1. 第 `0` 层只有起跑时刻；
2. 第 \(i\) 层：裁判圈只有固定时刻，否则使用排序去重后的全部读数；
3. 对候选时刻 \(x\)，合法前驱 \(p\) 位于  
   \([x-\text{max\_lap}, \min(x-\text{min\_lap}, x-1)]\)；
4. 由于候选时刻已排序，使用滑动窗口和双端队列维护可达前驱，同时计算路径数和最小/最大前驱；
5. 在末层找到所有可达末圈时刻，并沿前驱指针重建最早、最晚 witness。

时间复杂度为 \(O(NM)\)，空间复杂度为 \(O(NM)\)，其中 \(N \le 50\)、\(M \le 3000\)。没有枚举全部序列；随机小样本测试会与 `itertools.product` 暴力结果对照。

## 自测结果

已执行（在具备 Python 3.11 + 依赖的环境中）：

```bash
python3 -m pytest -q
# 或：
python3 -m unittest tests.test_reconcile tests.test_api tests.test_incremental
```

结果：

- 原有核心算法 13 个测试、FastAPI 接口 8 个测试全部通过；
- 新增 `tests/test_incremental.py` 19 个测试全部通过；
- 合计 **40 个测试全部通过**（未安装 FastAPI 依赖时，接口相关测试自动跳过，核心与缓存纯逻辑测试仍可运行）；
- 覆盖：唯一末圈、多个末圈、裁判补录、全部裁判时刻、无解待核、严格递增、闭区间边界、乱序/重复读数、非法输入、中文别名、五个路由别名；
- 增量专项覆盖：改动/新增/删除实测对应的精确重算区段、复用对象身份不变、末圈实测端点变化、读数乱序与重复仍按去重指纹命中、五项指纹变化与跑者变化触发全量、前段无解待核后更正并复用更远后段、单槽只留最近一次、语义校验错误与计算异常均保留旧分段、40 条随机编辑链上缓存回执与全新 `reconcile()` **逐字典相等**、两组多线程并发用例各按本次输入返回；
- 另做离线对照：新分段引擎与重构前的单体 DP 在 **5000 组小随机 + 60 组最大形状随机**输入上回执逐字段一致；原有 300 组随机小样本继续与 `itertools.product` 暴力枚举一致；
- `3000` 读数 × `50` 圈最大形状：冷算约数十毫秒；9 个实测圈均布时改动一条只重算两个 5 圈区段，实测约有数倍提升；实测圈很密（每圈一个）时，改动一条只重算两个端点固定的小区段，耗时为亚毫秒至数毫秒量级；
- 已用运行时依赖（仅 `requirements.txt`）搭建干净环境，按 Dockerfile 的 `COPY app` + `uvicorn app.main:app` 方式实际启动并通过 `/health`、`/verify`；
- 已实际启动本地 Uvicorn，跑通 `examples/try_examples.sh` 与 `examples/try_correction.sh`，并对运行中的服务发起 92 个真实 HTTP 并发/别名/报错保留校验，全部与全新计算一致。

当前交付沙箱没有安装 Docker / Compose CLI 也没有可用 daemon（`docker` 不存在、无 `/var/run/docker.sock`、无免密 sudo），因此 `docker compose up --build` 未在该沙箱内实际构建；已用 PyYAML 解析校验 Compose 文件语法，并用与镜像相同的运行时依赖和 Uvicorn 启动命令完成等价 HTTP 试跑。代码与 `app/cache.py` 均在 `COPY app ./app` 范围内，无需改动 Dockerfile。

## 待补事项

1. 在有 Docker 和 Docker Compose 的环境执行 `docker compose up --build`，确认镜像构建、健康检查和端口映射；随后运行 `./examples/try_correction.sh`（或 `BASE_URL=http://localhost:18080`）查看区段复用响应头。
2. 若部署改为多 Uvicorn worker / 多副本，需要将会话粘滞或把分段槽位放到共享存储（如 Redis），否则进程内单槽只能在同一 worker 内复用。
3. 与计时裁判确认“多条读数”的业务口径：当前作为候选时刻；若需要先按毫秒间隔聚类、取首条/末条/均值作为过线时刻，需要补充聚类阈值和规则。
4. 若入库系统需要鉴权、跑者存在性校验、幂等键或审计字段，应在本接口外或中间件中补充。
5. 若业务要求返回同一极端末圈时刻下的全部路径，需要再约定数量上限或改以前驱 DAG/分页方式返回，避免指数级 JSON。
6. 可按部署平台要求补充 HTTPS、限流、请求体大小限制和集中日志。
