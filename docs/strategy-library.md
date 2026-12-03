# 策略库与外部回测

在工作台左侧选择来源。QTBS 历史回测自动读取 `Past_data/runs`，沿用原有会话和回测链接。添加文件夹会索引其中的报告。添加文件可以选择任意本机位置的单份报告。移除引用只更新索引。来源移动后可以重新定位。

内置的「第一次研究」目录适配器识别包含 `registry.json` 和 `alphas/` 的研究目录。读取可识别的牛熊、主期结果和同目录权益账，并把原始调仓账和研究说明作为来源文件。证据记录可以单独打开。

新策略可以选择保存位置，默认在 `Past_data/strategies` 下为每个策略建立独立目录。通过该策略发起的回测写入此目录，报告索引在 `Past_data/strategy_library.json`。权益和成交的完整明细另存为压缩 JSON，历史接口继续返回原格式的图表预览。

## Agent 交付

内置回测先用 `POST /api/library/strategies` 创建策略，字段为 `title` 和可选的 `parent`。把回复的 `id` 作为 `thread_id` 传给已有的 `POST /api/jobs`。写接口继续使用 `X-QTBS: 1`。

外部引擎可以交付任意文件名的 UTF-8 JSON。现有 `run_v1`、`run_v2`、`run_v3` 记录可直接添加。新的外部报告使用 `qtbs-report-v1`。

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

## 项目索引

根目录的 `qtbs-report-index.json` 可以声明 `version: qtbs-project-v1` 和 `reports`。每项包含稳定的 `id` 与项目内相对 `path`，指向 `qtbs-report-v1` JSON。已登记目录优先读取索引。原版研究目录在首次整理前仍可使用旧适配器。

独立附件继续用 `artifacts` 相对报告目录引用。索引中的报告还可以用 `project_artifacts` 相对项目根目录引用，用于让权益、原始账本和笔记留在原位置。`report_type: evidence` 从策略库阅读，回测类结果进入回测记录与对比。