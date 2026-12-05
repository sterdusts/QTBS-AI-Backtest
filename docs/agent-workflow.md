# Agent 从数据到报告

正常启动命令为 `python -m server`。本机默认地址 `http://127.0.0.1:7861/`。默认按需取数，启动时不排行情更新。显式加 `--auto-update` 才在启动时增量更新。`--no-auto-update` 仍兼容旧脚本。生产行情及研究路径沿用工作区配置。Agent 可从 `GET /api/agent` 获取入口，从 `GET /api/openapi.json` 获取机器可读的参数说明。写请求沿用 `X-QTBS: 1`。响应中的 `job_url`、`report_url`、`run_api_url` 是相对本地服务地址的路径。

## 使用 QTBS 引擎

1. 用 `POST /api/data/plan` 一次查一组标的、窗口和数据口径。默认只查覆盖。可直接读取返回的本地路径或分段 CSV，也可把对应 `resolution.inputs` 交给内置回测。明确设置 `acquire_missing: true` 才会向内置队列补缺。自己的采集器可以通过可选的区间预约协作。见 [共享数据目录](data-library.md)。
2. 调 `POST /api/agent/backtests`。`data.inputs` 逐项给出数据编号。可额外提交 SHA-256 或原生文件 `revision`，服务会校验并在入队时锁定解析到的版本。

```json
{
  "title": "BTC 趋势回测",
  "code": "def generate_signals(df):\n    df['target_position'] = (df['close'] > df['close'].rolling(12).mean()).astype(int)\n    return df",
  "cfg": {"symbol": "BTCUSDT", "timeframe": "1h", "initial_cash": 100000},
  "data": {
    "start": "2024-01-01T00:00:00Z",
    "end": "2024-01-08T00:00:00Z",
    "inputs": [{"dataset_id": "<resolve 返回的数据编号>"}]
  }
}
```

3. 请求回传的 `job_url`。回测结果落盘后，任务会返回 `run_api_url` 和人可打开的 `report_url`。稳健性报告计算完后添到同一条记录。通过 `thread_id` 可把新运行保存到已有的受管策略。新策略可用 `parent` 选保存位置。

绑定数据的时间窗按 UTC `[start,end)`，需要对齐策略周期。引擎使用明确的成交 OHLCV 网格，允许同口径细粒度聚合，遇到缺行、版本变化或不合理 OHLC 会返回可定位的失败原因。永续价格回放显式提供 `data.funding: "none"`，这条入口仅计算价格与执行成本。需要精确资金费、订单簿或自定义结算时可使用其他引擎并登记结果。省略 `data` 时，Agent 回测默认只读已有本机数据。显式传入 `data_policy: "auto"` 可沿用内置自动取数。工作台原有的人工回测入口继续使用自己的行情设置。

## 使用自有引擎

使用 `POST /api/agent/reports` 提交 `{"path":"本机绝对路径"}`。可直接提交原始研究 JSON。已识别的研究分期会分别出报告，其他 JSON 提供原文预览。自有引擎若希望结构化显示，可直接输出已有的标准字段或使用 [外部报告格式](strategy-library.md)。该方法登记文件引用并返回报告链接，同一份文件重复登记会复用链接。一个研究文件有多个分期时，响应 `reports` 列出所有链接，顶层链接默认打开主期。`data_sources` 可带实验使用的数据编号和校验值。已有自己的数据和引擎时，可以直接发布报告，无需预登记行情、调用数据 API 或使用 QTBS 引擎。

工作台显示该来源。「回测记录」可查询和并排查看本机回测及已登记的外部回测。外部报告可通过 `params.benchmark_id` 标识基准方法。缺少或不一致的标的、基准、期间和成本会关闭评优。权益曲线按可确认的初始资金归一，缺明细时仍展示实际保存的字段。


## 组合报告与外部测试

`GET /api/agent` 会返回组合子格式 `qtbs-portfolio-v1`。内置入口可传可选的 `factors`，数组各项包括 `name`、可选的 `weight` 和 `description`。锁数后的回测随报告保存各腿收盘数据，避免图表退回到可变的本机行情。外部报告的完整字段与核验口径见 [组合、多因子和对冲报告](strategy-library.md#组合多因子和对冲报告)。

外部 HTTP 验收脚本为 `validation/agent_portfolio_smoke.py`。两个独立进程使用同一个隔离输出目录。启动进程传入 `--serve --output Past_data/agent_portfolio_validation`，另一个进程只传 `--output Past_data/agent_portfolio_validation`。脚本从本机 Binance 数据生成固定窗口的受管输入，调用真实 Agent API，分别验证多因子、永续对冲和外部引擎发布。测试不会启动行情补拉。脚本还核对篡改回撤、错配收盘价、发布后更改的反例。对冲例明确排除了资金费，作为价格与执行成本的验收用例。
