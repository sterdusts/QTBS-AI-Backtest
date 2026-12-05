# QTBS Agent 对接说明

核对日期为 2026-12-04。适用于当前仓库的本机 FastAPI 服务、共享数据目录和浏览器工作台。

## 快速选择入口

| Agent 要完成的事 | 从这里开始 |
| --- | --- |
| 用自己的数据和引擎计算，交付人可读结果 | 保存报告 JSON，调用 `POST /api/agent/reports`，把返回的 `report_url` 交给读者。 |
| 复用其他 Agent 的数据 | 用 `POST /api/data/plan` 查询覆盖。按返回的文件路径或分段 CSV 读取。 |
| 补齐历史行情 | 在数据计划中显式传 `acquire_missing: true`，或向 `POST /api/data/acquire` 提交单个区间。 |
| 使用内置引擎 | 用 `POST /api/agent/backtests` 提交策略代码和参数。已有共享数据时可指定版本。 |
| 浏览已有研究目录 | 登记文件夹，读取项目索引或已有研究布局。 |

数据目录、区间预约和内置引擎可按需使用。结果可以直接发布。QTBS 负责展示交付的权益、成交、策略口径和证据。

### 连接与版本

- 默认地址 `http://127.0.0.1:7861`。启动命令 `python -m server`。启动时需要更新行情可加 `--auto-update`。
- 用 `GET /api/agent` 检查实际服务暴露的能力，再用 `GET /api/openapi.json` 读取当前接口和请求模型。静态文档用于解释口径，运行中的 OpenAPI 用于确认路径和方法。
- `POST`、`PUT`、`PATCH` 和 `DELETE` 带 `X-QTBS: 1`，包括只查询覆盖的 `POST /api/data/plan`。JSON 请求带 `Content-Type: application/json`，可加 `X-QTBS-Lang: zh`。路径参数里的 ID 按 URL 编码。
- 服务以本机使用为默认。文件路径是 **QTBS 服务所在机器** 能读取的绝对路径。响应中的 `job_url`、`run_api_url`、`report_api_url`、`report_url` 及附件链接通常是站内路径，使用当前服务地址拼接。含 `#/` 的链接供浏览器打开。

| 版本标识 | 用途 |
| --- | --- |
| `qtbs-agent-v1` | Agent 能力发现 |
| `qtbs-data-v1` | 可复用输入数据登记 |
| `qtbs-report-v1` | 外部回测与研究结果清单 |
| `qtbs-portfolio-v1` | 报告内可选的组合与因子数据 |
| `qtbs-project-v1` | 文件夹下的 `qtbs-report-index.json` |
| `run_v1`、`run_v2`、`run_v3` | 现有 QTBS 历史留档。外部引擎新交付优先用 `qtbs-report-v1`。 |

### 时间、单位与未知值

| 场景 | 约定 |
| --- | --- |
| 数据目录请求和绑定回测的 `data.start/end` | UTC ISO 8601 或 Unix **毫秒**，窗口为 `[start, end)`。数据目录返回的 `start_ms/end_ms`、`ranges`、`missing`、`parts[].reads` 使用毫秒。 |
| 标准 CSV 数据导出 | `timestamp` 为 UTC Unix **毫秒**。由源数据的 `timestamp.column/unit` 转换。 |
| 报告、组合和问询的时间定位 | `equity_series`、`drawdown_series`、组合点和问询 `range` 使用 UTC Unix **秒**。`actual_start/end` 推荐 ISO 8601。报告中的实绩窗口按记录实际开始和最后观测时点显示。 |
| 费用、收益、回撤、敞口 | `fee_rate_percent: 0.05` 表示 0.05%。`total_return_pct: 3.2` 表示 +3.2%。`max_drawdown_pct: -2` 表示 −2%。`exposure_pct: -35` 表示 −35% 空头敞口。 |
| 研究门槛和回撤上界 | 旧研究窗口的 `net_return`、`research_metrics.required_net_return`、`research_metrics.max_drawdown_bound` 用比例值。`max_drawdown_bound: 0.3564` 显示为 35.64%。 |
| 缺失 | 标量字段可省略或传 `null`。缺少观测的组合点可省略。仅在账本确有空仓、零成本或零交易时填 0。交付 JSON 使用有限数值。 |

## 1. 共享输入数据

### 1.1 登记格式

数据键由 `venue`、`market`、`symbol`、`kind`、`interval`、`variant` 组成。同一数据键约定相同的时间、单位和数据处理口径。复权、清洗或价格口径不同的序列使用不同的 `variant`。未传 `variant` 时采用 `exchange`。

将以下请求体发送到 `POST /api/data/datasets`，把示例路径替换为实际文件。

```json
{
  "version": "qtbs-data-v1",
  "venue": "binance",
  "market": "spot",
  "symbol": "BTCUSDT",
  "kind": "kline",
  "interval": "1m",
  "variant": "exchange",
  "path": "F:/data/btcusdt_1m.csv",
  "storage": "managed",
  "format": "csv",
  "source": "Binance public archive",
  "timestamp": {"column": "open_time", "unit": "ms"},
  "columns": {"open": "open", "high": "high", "low": "low", "close": "close", "volume": "volume"},
  "regular": true,
  "provenance": {"time_semantics": "UTC bar open"}
}
```

- `columns` 从 QTBS 标准列映射到原列，时间单位支持 `s/ms/us/ns/iso`。内置 K 线引擎需要完整的 `open/high/low/close/volume`，以及稳定、可证明规则覆盖的时间网格。
- `reference` 保留原位引用。`managed` 按 SHA-256 托管并复用相同字节的文件。登记返回 `id`、`sha256`、`path`、`state` 与 `file_url`。原生行情通常用 `revision` 标识当前文件版本。`ready` 表示文件可用，`changed` 或 `missing` 表示需要重新确认。
- 规则 CSV、CSV.GZ 和可读取的 Parquet 可以按窗口导出。JSON、JSONL、压缩 JSONL、ZIP 和二进制也可登记作来源引用。事件数据以实际观测范围展示，常用 `interval: "event"`、`regular: false`。
- 共享索引默认在 `Past_data/data_library/catalog.sqlite3`，托管文件位于同级 `objects/`。可通过 `QTBS_DATA_ROOT` 指定共享目录。不同 Agent 使用同一服务和目录时可以共享版本、覆盖与预约状态。

### 1.2 查覆盖、补缺口与预约

```json
{
  "requests": [
    {"venue":"binance","market":"spot","symbol":"BTCUSDT","kind":"kline","interval":"1h","start":"2024-01-01T00:00:00Z","end":"2024-01-08T00:00:00Z"}
  ],
  "acquire_missing": false
}
```

把这段请求体发送到 `POST /api/data/plan`。多标的组合在 `requests` 中按数据键各加一项。逐项查看 `requests[].resolution`。

| 字段 | 如何使用 |
| --- | --- |
| `status` | `complete` 为所查询窗口已覆盖，`partial` 为有覆盖也有缺口，`unverified` 为有文件但连续覆盖待核，`missing` 为无可用覆盖。批量外层用 `complete/incomplete`。 |
| `inputs` | 本次覆盖使用的 `dataset_id` 与 `sha256/revision`。确认所有所需腿和窗口覆盖后，可把去重后的所选引用传给内置引擎。 |
| `parts[].ranges`、`parts[].reads` | 实际可读区间及分段 CSV 链接。`aggregate_to` 指出需要聚合的目标粒度，CSV 本身按源粒度导出。 |
| `datasets` | 对应本机路径、列映射和原文件下载地址。 |
| `missing`、`waiting_on_claims` | 未覆盖与已预约的区间。预约和已尝试拉取只反映任务状态。 |
| `job_ids` | 显式补拉产生的任务。轮询结束后重新查询窗口并取得当前的版本引用。 |

| HTTP 接口 | 请求与结果 |
| --- | --- |
| `GET /api/data/catalog` | 返回 `{root, datasets}`。 |
| `POST /api/data/resolve` | 单项数据键和 `start/end`，返回覆盖、缺口、版本引用。 |
| `POST /api/data/acquire` | 单项数据键和窗口。返回 `reused`、`queued`、`joined` 或 `manual`，若进入队列带 `job.id`。 |
| `GET /api/data/acquisitions/{job_id}` | 状态、尝试区间、错误和实际覆盖。结束状态包括 `complete/partial/failed`。 |
| `POST /api/data/claims` | 可选自采协作。传 `{window, owner, ttl_seconds}`。`window` 同单项覆盖请求，只采集返回的 `claim.ranges`。 |
| `PUT /api/data/claims/{claim_id}`、`DELETE /api/data/claims/{claim_id}` | 前者续期并传 `{ttl_seconds}`，后者释放。采集后先登记数据，再释放。 |
| `GET /api/data/datasets/{dataset_id}/file`、`GET /api/data/datasets/{dataset_id}/series?start=…&end=…` | 读原文件或标准 CSV。按 `file_url` 或 `series_url` 读取时保留查询参数里的版本。 |
| `POST /api/data/import-research` | 传 `{path}`，登记研究目录里适配器识别的输入数据。研究报告目录另见策略库。 |

内置补拉按缺失窗口工作，支持 Binance 现货和 USDT 永续原生分钟行情。其他行情用自采工具后登记，或直接提供结果。暂时无数据的区间仍是缺口。`retry_empty: true` 可显式重试近期成功请求但无新增数据的区间。

## 2. 内置回测

`POST /api/agent/backtests` 请求示例。先用第 1 节的计划查出可用引用，把示例里的 `dataset_id` 替换为实际 `resolution.inputs`，并保留返回的版本。

```json
{
  "title": "BTC 趋势回测",
  "code": "CONTRACT_VERSION = 1\ndef generate_signals(df):\n    df = df.copy()\n    df['target_position'] = (df['close'] > df['close'].rolling(12).mean()).astype(int)\n    return df",
  "cfg": {"symbol": "BTCUSDT", "timeframe": "1h", "initial_cash": 100000, "fee_rate_percent": 0.05, "slippage_percent": 0.02},
  "data": {"start": "2024-01-01T00:00:00Z", "end": "2024-01-08T00:00:00Z", "inputs": [{"dataset_id": "<数据计划返回的编号>"}]}
}
```

- `title`、`code` 必填。可传已有 `thread_id` 追加版本，或用 `parent` 指定新策略目录的父目录。可选 `description` 和 `factors` 给报告补充说明。`factors` 各项含 `name`、可选的 `weight/description`。
- `cfg.timeframe` 支持 `1m/5m/15m/1h/4h/1d`。直接 HTTP 传入的 `cfg.leverage` 使用整数，`position_size_percent` 为 0 至 100。省略 `data` 时可用 `cfg.start/end` 传日期，默认 `data_policy: "local_only"`。用 `data_policy: "auto"` 显式允许按原有流程取数。
- 绑定窗口应对齐策略周期。绑定数据必须覆盖全部策略标的且市场类型一致。绑定永续行情现需明确给 `data.funding: "none"`，该次价格回放排除资金费。自有执行模型通过外部报告交付。
- 单标的 `CONTRACT_VERSION = 1` 返回 `target_position`，组合 `CONTRACT_VERSION = 2` 声明 `SYMBOLS` 后返回按时间、标的排列的目标权重表。信号在收盘后下一个可执行开盘生效。止损、仓位和稳健性参数看 [策略契约](STRATEGY_CONTRACT.md)。
- 提交返回 HTTP `202` 和 `job_url`。轮询 `queued → running → done`，异常终态为 `error/cancelled`。一旦出现 `run_api_url` 与 `report_url`，已可读主报告，稳健性仍可在后台写回。批量轮询时优先使用返回链接。
- 判断复现窗口时以报告的 `params.actual_start/actual_end`、`input_end`、`terminated_early` 和 `data_sources` 为准。请求窗口、读入窗口与实际权益区间可以不同。

## 3. 外部回测报告

### 3.1 最小结构化示例

把下例保存为本机 UTF-8 JSON。把绝对路径作为 `{"path":"F:/research/example.json"}` 发送到 `POST /api/agent/reports`。这组数字用于验证格式。

```json
{
  "record_version": "qtbs-report-v1",
  "title": "示例组合",
  "params": {
    "route_symbols": ["BTCUSDT", "ETHUSDT"],
    "timeframe": "4h",
    "currency": "USDT",
    "initial_cash": 100000,
    "return_basis": "simple_no_flows",
    "drawdown_basis": "close"
  },
  "metrics": {"final_equity": 103200, "total_return_pct": 3.2, "max_drawdown_pct": -2},
  "equity_series": [[1704067200,100000],[1704081600,104000],[1704096000,101920],[1704110400,103200]]
}
```

- 发布成功返回 HTTP `201`，含 `source_id`、`report_id`、`report_url`、`report_api_url`、`validation` 和 `reports`。识别出的多个分期分别有链接，顶层优先主期。直传熟悉的未版本化结构或原始研究 JSON 也可打开。未知结构作为研究证据提供原文。
- `params.return_basis: "simple_no_flows"` 供期初、期末和总收益对账。`drawdown_basis: "close"` 供收盘回撤核算。策略带外部申赎时如实声明其计算口径。风险上界另放 `research_metrics.max_drawdown_bound`。
- 用 `artifacts` 提供清单附近的相对路径。可声明 `equity`、`trades`、`fills`、`portfolio`、`ledger`、`notes` 等。权益可提供 `timestamp,equity` CSV、CSV.GZ 或 `[[时间,权益],...]` JSON。内联与权益附件一并给出时，首尾和重合点须一致。按需提供 `artifact_sha256`。
- `trades` / `artifacts.trades` 提供按入场、离场和盈亏成对记录的交易或组合持仓片段，可包含 `symbol`、`side: "long"/"short"`、`entry_time/exit_time`、`entry_price/exit_price`、`net_pnl/net_pnl_pct`。有完整记录时 `metrics.trade_count` 与口径相符。
- `artifacts.fills` 指向逐笔成交 JSON 或 JSON.GZ。每笔至少 `time,symbol,side,qty,price,raw_price,fee`，方向为 `buy/sell`。其中 `time` 可用 Unix 秒或 UTC ISO 字符串。写入完整 `metrics.fill_count`。只有逐笔成交时前端默认打开成交页。
- 用 `data_sources` 可附输入引用及 `dataset_id`、`sha256` 或 `revision`。报告可以在已有外部账本上独立发布。
- 发布会绑定清单和数值附件的内容版本。同内容重复登记复用链接，发布更新使用新的文件路径。普通文件夹挂载可以随源文件更新。

### 3.2 组合、基准和研究证据

`portfolio` 可内联，或用 `artifacts.portfolio` 指向同样结构的 JSON/JSON.GZ，两种选一种。下面这一段可以作为第 3.1 节报告的 `portfolio` 字段值。

```json
{
  "version": "qtbs-portfolio-v1",
  "interval_seconds": 14400,
  "assets": {
    "BTCUSDT": {"close": [[1704067200,42000],[1704081600,42300],[1704096000,41800],[1704110400,42400]], "exposure_pct": [[1704110400,45]]},
    "ETHUSDT": {"close": [[1704067200,2200],[1704081600,2230],[1704096000,2220],[1704110400,2190]], "exposure_pct": [[1704110400,-35]]}
  },
  "net_pnl": {"BTCUSDT": 2000, "ETHUSDT": 1200},
  "factors": [{"name": "相对动量", "weight": 0.6, "description": "按过去已收盘 K 线做横截面排名"}]
}
```

- `assets` 的标的顺序与 `params.route_symbols` 一致。价格与敞口点按相同的时间网格严格递增。对 K 线使用 UTC 开盘时戳标记对应收盘观测。相关性由同步相邻收盘收益计算，缺口保留并显示有效配对数。
- `net_pnl` 可选，使用账户计价币，覆盖所有资产，并在 `simple_no_flows` 口径下对平期初与期末权益差。组合实际敞口和因子评分权重分别交付。
- 如供基准曲线，提供 `portfolio.benchmark_equity`、`portfolio.benchmark_return_pct`、顶层 `bh_return_pct`、`params.benchmark_id`，币种和时间窗须与账户可核对。内置报告也可能用 `benchmark_series` 提供对齐后的基准权益，缺值保留为 `null`。
- 如果使用可锁定的目录收盘行情，可声明 `params.price_basis: "catalog_close"`，同时给出对应目录版本与粒度。发布会逐点比对交付价格。
- 研究标签用 `research.result_kind`（`conditional_replay/historical_model/cash_only/evidence`）、`research.qualified` 与 `research.rejection_reasons`。当期的门槛和缺口放到 `research_metrics`，例如 `return_gate_pass`、`risk_bound_gate_pass`、`unknown_held_days`、`unfilled_targets_missing_data`。权益 CSV 中经核对的 `held_unknown` 标记会出现在图上，仅有统计的缺口显示数量。
- 证据类标准清单可用顶层 `report_type: "evidence"`。项目根目录可写 `qtbs-report-index.json`，采用 `{"version":"qtbs-project-v1","reports":[{"id":"example","path":"reports/example.json"}]}`。项目内的附件可用 `project_artifacts` 指向项目根目录下的相对路径。

## 4. 前后端对接

### 页面与接口

| 页面或动作 | 接口 | 对接要点 |
| --- | --- | --- |
| 设置与默认参数 | `GET/PUT /api/config` | 前端读取默认配置，保存后使用返回的新设置。 |
| 工作台原生策略树 | `GET /api/threads`、`GET /api/threads/{thread_id}` | 会话绑定策略版本和 `run_id`。 |
| 工作台自然语言或手工回测 | `POST /api/interpret`、`POST /api/jobs` | 页面解析意图，再按 `kind=full/rerun` 提交。Agent 自备代码优先走 `/api/agent/backtests`。 |
| 任务进度与控制 | `GET /api/jobs`、`GET /api/jobs/{job_id}`、`POST /api/jobs/{job_id}/cancel`、`POST /api/runs/{run_id}/robustness/stop` | 进度读 `steps`，报告可用性读 `run_api_url`，报错读 `error`。停止稳健性后仍保留已落盘结果。 |
| 工作台来源及文件选择 | `GET /api/library/browse`、`GET/POST /api/library/sources`、`GET/PUT/DELETE /api/library/sources/{source_id}` | 挂载用 `{kind:"file" 或 "folder", path}`，重新定位用 `{path}`。`GET` 返回该来源的报告列表。`POST /api/library/strategies` 创建受管策略。 |
| 回测记录和对比 | `GET /api/runs`、`GET /api/library/reports` | 内置记录以 `run_id` 定位，外部对比条目标识为 `ext:<source_id>:<report_id>`。通过基准、期间、成本、回撤及行情版本等检查后才高亮较优结果。 |
| 内置与外部报告详情 | `GET /api/runs/{run_id}`、`GET /api/library/sources/{source_id}/reports/{report_id}` | 布局用 `params`、`metrics`、`equity_series`、`drawdown_series`、`portfolio`、`trades/fills`、`research` 及 `research_coverage`。原生结果可通过 `POST /api/runs/{run_id}/audit` 补核。 |
| 附件和来源 | `GET /api/runs/{run_id}/files/{key}`、`GET /api/library/sources/{source_id}/reports/{report_id}/files/{key}` | 用详情的 `artifacts` 查附件，外部报告条目有 `url`。逐笔计算优先用完整附件。原生运行的详情可能是降采样权益和截断后的成交预览。 |
| K 线叠加 | `GET /api/kline?symbol=…&timeframe=…&start=…&end=…&market_type=spot` | 永续的此处参数值为 `futures`。读取本地展示 K 线，返回 `bars`（`[t,o,h,l,c,v]`，`t` 为秒）、`sampled_every`、`price_fingerprint`。行情与报告指纹不符时前端停用叠加。 |
| 数据页 | 第 1 节数据目录接口，另有 `GET /api/data/status`、`POST /api/data/update`、`POST /api/data/integrity` | 覆盖通过目录查询。后两个按钮分别显式启动批量更新或带完整性检查的更新。 |

浏览器通常直接使用服务返回的报告链接。内置链接形如 `/#/studio/{thread_id}?run={run_id}`，外部链接形如 `/#/studio?source={source_id}&report={report_id}`。对比入口为 `/#/runs/compare?ids=…`。

### 报告字段的展示口径

- `equity_series` 有日期时可单独画权益图。持仓片段与实际逐笔成交通用不同页签。只有汇总或文档的来源显示该部分已交付材料。
- `audit.status` 表示内置结果复核，常见为 `passed/warning/failed/skipped`。外部来源另读 `external_validation.status` 与 `checks`。外部对账覆盖交付文件及声明口径，研究达标结论来自 `research.qualified`。
- `series_original_count`、`metrics.trade_count`、`metrics.fill_count` 用于判断预览是否完整。完整曲线、成本和逐笔复核应按附件及对应窗口进行。
- `import_issues` 显示来源冲突或附件问题。研究图标读取 `research_coverage.held_unknown_times` 的确切时间；只有汇总的缺口只显示计数。

### 问询助手

- `GET /api/inquiries/materials?q=…` 搜索可用材料。`GET /api/inquiries?ref=…` 查询历史。`POST /api/inquiries` 传 `{refs, scope}` 创建会话。范围可选 `attached`、`versions`、`library`。
- 材料引用为 `{"kind":"run","run_id":"…"}` 或 `{"kind":"library","source_id":"…","report_id":"…"}`，可附 `range: {from, to}`，单位为秒。
- `GET/PATCH/DELETE /api/inquiries/{session_id}` 查看、更新或删除会话，更新可传 `title/scope`。`POST /api/inquiries/{session_id}/refs` 添加 `{ref}`，`DELETE /api/inquiries/{session_id}/refs/{key}` 移除材料。
- `POST /api/inquiries/{session_id}/messages` 传 `{text, focus, trade, deep, language}`，其中 `text` 必填。实验草稿可经 `POST /api/inquiries/{session_id}/messages/{message_id}/run` 转入回测。

### 常见故障与维护入口

| 现象 | 核对 |
| --- | --- |
| 写请求 `403` | 查服务地址、Host 和 `X-QTBS: 1`。 |
| 数据读取 `409` | 数据文件变化或版本不符，重新查覆盖，必要时按新版本登记。 |
| 提交 `400/422` | 查看 JSON `detail`，核对必填字段、时间边界、附件路径和指标一致性。 |
| 任务 `404` | 检查是否启动了不同实例。已落盘的报告用记录接口查找。 |
| 浏览器只显示研究证据 | 检查清单是否给了可识别的权益及明确指标口径。原始 JSON 和附件仍可在来源中读取。 |

维护时核对 [Agent 路由](server/agent_routes.py)、[数据路由](server/data_routes.py)、[主服务路由](server/app.py)、[报告导入](server/record_import.py)和[前端 API 封装](frontend/js/api.js)。完整流程见 [Agent 工作流](docs/agent-workflow.md)，字段细节见 [共享数据目录](docs/data-library.md)、[策略库及组合格式](docs/strategy-library.md)和[策略契约](STRATEGY_CONTRACT.md)。可用 [隔离验收脚本](validation/agent_portfolio_smoke.py)复验内置与外部组合报告。
