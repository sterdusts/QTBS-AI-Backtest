# Agent 从数据到报告

正常启动命令为 `python -m server`。本机默认地址 `http://127.0.0.1:7861/`。按需查询模式用 `python -m server --no-auto-update`。生产行情及研究路径沿用工作区配置。Agent 可从 `GET /api/agent` 获取入口，从 `GET /api/openapi.json` 获取机器可读的参数说明。写请求沿用 `X-QTBS: 1`。响应中的 `job_url`、`report_url`、`run_api_url` 是相对本地服务地址的路径。

## 使用 QTBS 引擎

1. 调 `POST /api/data/resolve` 查找覆盖。完整时使用 `parts` 里的数据编号。缺口可用内置补拉或自有采集器解决。见 [共享数据目录](data-library.md)。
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

绑定数据的时间窗按 UTC `[start,end)`，需要对齐策略周期。引擎使用明确的成交 OHLCV 网格，允许同口径细粒度聚合，遇到缺行、版本变化或不合理 OHLC 会返回可定位的失败原因。永续价格回放显式提供 `data.funding: "none"`，这条入口仅计算价格与执行成本。需要精确资金费、订单簿或自定义结算时可使用其他引擎并登记结果。省略 `data` 时走原有 QTBS 行情流程。

## 使用自有引擎

依照 [外部报告格式](strategy-library.md) 产出文件，使用 `POST /api/agent/reports` 提交 `{"path":"本机绝对路径"}`。该方法登记文件引用并返回报告链接，同一份文件重复登记会复用链接。`data_sources` 可带实验使用的数据编号和校验值。

工作台显示该来源。「回测记录」可查询和并排查看本机回测及已登记的外部回测。外部报告可通过 `params.benchmark_id` 标识基准方法。缺少或不一致的标的、基准、期间和成本会关闭评优。权益曲线按可确认的初始资金归一，缺明细时仍展示实际保存的字段。
