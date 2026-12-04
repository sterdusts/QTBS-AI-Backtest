# 策略库与外部回测

在工作台左侧选择来源。QTBS 历史回测自动读取 `Past_data/runs`，沿用原有会话和回测链接。添加文件夹会索引其中的报告。添加文件可以选择任意本机位置的单份报告。移除引用只更新索引。来源移动后可以重新定位。

内置的「第一次研究」目录适配器识别包含 `registry.json` 和 `alphas/` 的研究目录。读取可识别的牛熊、主期结果和同目录权益账，并把原始调仓账和研究说明作为来源文件。证据记录可以单独打开。

新策略可以选择保存位置，默认在 `Past_data/strategies` 下为每个策略建立独立目录。通过该策略发起的回测写入此目录，报告索引在 `Past_data/strategy_library.json`。权益和成交的完整明细另存为压缩 JSON，历史接口继续返回原格式的图表预览。

## Agent 交付

内置回测先用 `POST /api/library/strategies` 创建策略，字段为 `title` 和可选的 `parent`。把回复的 `id` 作为 `thread_id` 传给已有的 `POST /api/jobs`。写接口继续使用 `X-QTBS: 1`。

外部引擎可以交付任意文件名的 UTF-8 JSON。现有 `run_v1`、`run_v2`、`run_v3` 记录可直接添加。完整描述指标口径、明细和数据来源时，可用 `qtbs-report-v1`。

直接选择单份原始 JSON 或通过 Agent 发布时，QTBS 按文件提供的证据展示。

- 已有 `params`、`metrics` 和标准权益字段的外部结果，即使没写版本，也按标准字段校验。
- 已识别的研究目录布局支持从单个 `results.json` 打开完整牛熊和主期，沿用同窗口对应的原始账本。返回多个报告链接时优先打开主期。
- 其余合法 JSON 对象和数组作为研究证据，提供原文预览和来源文件下载。诊断数字留在原文。
- 发布时记录原文件和数据附件的指纹。清单、研究选中分期或账本改变后，旧链接会显示冲突。直接挂载文件的方式仍可随源文件读取。

```json
{
  "record_version": "qtbs-report-v1",
  "title": "多资产组合",
  "params": {"initial_cash": 100000, "currency": "USDT"},
  "metrics": {"total_return_pct": 3.2, "max_drawdown_pct": -6.1},
  "artifacts": {"equity": "equity.csv", "trades": "trades.json", "notes": "review.md"}
}
```

- `metrics` 的收益和回撤使用百分数。缺失字段可省略。
- 权益可用顶层 `equity_series` 内联 `[[Unix 秒, 权益], ...]`，或用 `artifacts.equity` 提供 `timestamp,equity` CSV、压缩 CSV 或二维 JSON。
- 成交可用顶层 `trades` 数组或 `artifacts.trades` 的 JSON 数组。使用现有报告字段，例如 `entry_time`、`exit_time`、`entry_price`、`exit_price`、`net_pnl_pct`。研究调仓账可以作为单独附件。
- 附件路径相对于清单所在目录。`notes` 支持 Markdown 或纯文本。
- 将报告绝对路径传给 `POST /api/library/sources`，字段为 `kind: file` 和 `path`。返回的来源 `id` 可构造 `/#/studio?source=<id>&report=file` 报告链接。目录来源使用 `kind: folder`，随后调用 `GET /api/library/sources/<id>` 列出报告 ID。

## 研究结论和数据覆盖

研究报告可用 `research.result_kind` 标注 `conditional_replay`、`historical_model`、`cash_only` 或 `evidence`。明确给出的 `research.qualified` 代表这份研究的门槛判定，可与文件对账结果同时显示。`research.rejection_reasons` 可交付研究总评。`research_metrics` 可声明本分期的 `return_gate_pass`、`risk_bound_gate_pass`、`required_net_return`（比例）、`unknown_held_days`、`unknown_held_hours` 和 `unfilled_targets_missing_data`。

权益 CSV 可用 `held_unknown` 标记具体时点的持仓风险未知状态。只在标记与该窗口权益时间点及声明计数对得上时，前端在主图标注并可从「研究依据」定位。只提供汇总的文件显示计数。已归档研究要补读源结果时，研究编号、分期、总收益和期末权益须一致。

## 项目索引

根目录的 `qtbs-report-index.json` 可以声明 `version: qtbs-project-v1` 和 `reports`。每项包含稳定的 `id` 与项目内相对 `path`，指向 `qtbs-report-v1` JSON。已登记目录优先读取索引。原版研究目录在首次整理前仍可使用旧适配器。

独立附件继续用 `artifacts` 相对报告目录引用。索引中的报告还可以用 `project_artifacts` 相对项目根目录引用，用于让权益、原始账本和笔记留在原位置。`report_type: evidence` 从策略库阅读，回测类结果进入回测记录与对比。

## 组合、多因子和对冲报告

清单仍采用 `qtbs-report-v1`。添加内联的 `portfolio`，或声明 `artifacts.portfolio` 指向 JSON / JSON.GZ 文件，二选一。旧报告可以继续只交付权益或附件。

```json
{
  "version": "qtbs-portfolio-v1",
  "interval_seconds": 14400,
  "assets": {
    "BTCUSDT": {"close": [[1704067200, 42000]], "exposure_pct": [[1704067200, 45.0]]},
    "ETHUSDT": {"close": [[1704067200, 2200]], "exposure_pct": [[1704067200, -37.0]]}
  },
  "factors": [
    {"name": "相对动量", "weight": 0.6, "description": "对过去 12 根已收盘 K 线收益排名"}
  ]
}
```

- `close` 和 `exposure_pct` 都是按时间严格递增的 `[Unix 秒, 数值]`。用 K 线 UTC 开始时戳标记对应那根 K 线收盘时刻的观测。两类序列用同一个时间网格。缺失观测省略，显式的 0% 表示当时空仓。声明 `params.route_symbols` 时，顺序与 `assets` 一致。
- `exposure_pct` 是带方向的持仓名义金额除以账户权益再乘 100。组合页在同一时点汇总总敞口和净敞口。价格图以各标的首个收盘价为 1，相关系数从未采样的相邻收盘收益计算，带有效配对数。点击矩阵单元格可看两腿同一时点的价格比。
- `net_pnl` 可选，按标的提供全窗净盈亏，使用账户计价币，包含该标的费用。提交这个字段时设置 `params.return_basis: "simple_no_flows"`，QTBS 核对各腿盈亏合计与账户权益变化。提供完整 `trades` 并声明 `params.trade_basis: "position_episodes"` 时，还能逐标的核对持仓片段归因。因子说明和评分权重由来源提供，评分权重使用标量值。
- `artifacts.fills` 可独立提供真实的逐笔成交 JSON / JSON.GZ。每行给出 `time, symbol, side, qty, price, raw_price, fee`，方向为 `buy` 或 `sell`，`metrics.fill_count` 与完整文件笔数一致。报告分别提供逐笔成交和持仓片段。附带的期末虚拟结算不计为实际成交。
- 可选的 `benchmark_equity` 为与权益使用相同计价币的 `[Unix 秒, 金额]` 数组，并提交同口径的 `portfolio.benchmark_return_pct`、顶层 `bh_return_pct` 和 `params.benchmark_id`。缺少可核对的基准时，报告图保留实际存在的价格与权益线。
- `params.return_basis: "simple_no_flows"` 启用总收益复算，`params.drawdown_basis: "close"` 启用收盘序列最大回撤复算，起点采用初始资金。提供风险模型自己的盘中回撤时应明确口径。
- 使用 QTBS 目录中的完整原始行情时，可声明 `params.price_basis: "catalog_close"`。此时每个输入在 `data_sources` 中给出 `dataset_id` 及 `sha256` 或 `revision`，并给出 `params.timeframe`。发布接口会重读精确版本，逐点验证交付的各腿收盘价。其他引擎和行情来源也可按普通外部报告发布，界面呈现实际已完成的文件核对范围。
- 发布接口对明显冲突返回错误，不登记为新报告。成功发布后报告清单和数值附件的内容指纹绑定到版本。更新结果时请换用新的报告路径。项目挂载仍支持只读引用和研究证据浏览。
