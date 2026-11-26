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

已执行：

```bash
python3 -m unittest tests.test_reconcile
PYTHONPATH=/tmp/pydeps python3 -m unittest tests.test_api
```

结果：

- 核心算法：13 个测试全部通过；
- FastAPI 接口：8 个测试全部通过；
- 合计 21 个测试通过（未安装 FastAPI 依赖时，8 个接口测试自动跳过，13 个核心测试仍可运行）；
- 覆盖：唯一末圈、多个末圈、裁判补录、全部裁判时刻、无解待核、严格递增、闭区间边界、乱序/重复读数、非法输入、中文别名、三个路由别名；
- 300 组随机小样本与暴力枚举的末圈集合、路径数和 witness 合法性一致；
- `3000` 读数 × `50` 圈最大形状性能用例通过，核心 DP 在本机远低于测试中的 2 秒宽松阈值；
- 已实际启动本地 Uvicorn，并用 `examples/try_examples.sh` 试跑四个关键 curl 情形，响应符合预期。

当前交付环境没有安装 Docker / Compose CLI（`docker` 不存在），因此 `docker compose up --build` 未在该沙箱内实际构建；已用 PyYAML 解析校验 Compose 文件语法，并在等价的 Python/Uvicorn 环境完成 HTTP 试跑。

## 待补事项

1. 在有 Docker 和 Docker Compose 的环境执行 `docker compose up --build`，确认镜像构建、健康检查和端口映射。
2. 与计时裁判确认“多条读数”的业务口径：当前作为候选时刻；若需要先按毫秒间隔聚类、取首条/末条/均值作为过线时刻，需要补充聚类阈值和规则。
3. 若入库系统需要鉴权、跑者存在性校验、幂等键或审计字段，应在本接口外或中间件中补充。
4. 若业务要求返回同一极端末圈时刻下的全部路径，需要再约定数量上限或改以前驱 DAG/分页方式返回，避免指数级 JSON。
5. 可按部署平台要求补充 HTTPS、限流、请求体大小限制和集中日志。
