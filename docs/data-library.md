# QTBS 共享数据目录

工作台的「数据」页和 Agent 调用同一套 API。工作流是先查覆盖，再决定复用或补拉。已有行情、研究档案和外部采集文件都可以通过数据编号引用。规则约定数据的身份、列含义、来源和覆盖证据，采集脚本和回测引擎由使用者选择。

## 保存和复用

| 数据 | 保存位置和格式 |
| --- | --- |
| Binance 现货原生分钟 K 线 | `cryptocurrency_data/kline_data/<SYMBOL>_1MIN_data.csv` |
| Binance USDT 永续原生分钟 K 线 | `cryptocurrency_data/futures_kline_data/<SYMBOL>_1MIN_data.csv` |
| 已有原生永续资金费 | `cryptocurrency_data/funding_data/<SYMBOL>_FUNDING.csv`，按事件保存 |
| 外部文件引用 | 原路径及文件版本写入共享目录索引，数据留在各自位置 |
| 外部文件托管 | 默认 `Past_data/data_library/objects/`，以 SHA-256 为文件名，相同字节只存一份 |

共享索引默认在 `Past_data/data_library/catalog.sqlite3`。设置 `QTBS_DATA_ROOT` 可指定索引和托管目录。原生 K 线沿用现有引擎和路径。需要可复现的独立版本时，可以把原始文件按 SHA-256 登记托管，回测结果引用该版本。

## Agent 接口

本地 HTTP 服务的写请求带 `X-QTBS: 1`。时间区间统一为 UTC 的 `[start, end)`。JSON 参数可以使用 ISO 8601 或 Unix 毫秒。

- `GET /api/data/catalog` 查看已登记的文件、路径、市场、粒度、时间范围、存放方式、列映射和版本。
- `POST /api/data/resolve` 查询覆盖，纯读。完整时返回可复用的 `parts`，含数据编号和所需区间。部分覆盖时返回 `missing`。较细 K 线可以用于聚合成较粗粒度，`aggregate_to` 标明需要做的步骤。行情文件中的缺行仍为缺口。
- `POST /api/data/acquire` 使用同一个查询参数。如果已有覆盖，返回 `reused`。否则合并同市场、标的的活动请求，返回 `job.id`。内置拉取按缺失区间请求 Binance 现货或 USDT 永续分钟 K 线，保存到原生存放位置。其他数据可用自有工具采集并登记。
- `GET /api/data/acquisitions/<id>` 查询合并后的任务、尝试过的区间、错误和复核结果。成功请求但无新增行的区间暂缓重复拉取 24 小时，仍显示缺口。确需重查可在请求中提供 `retry_empty: true`。网络或上游失败不会按空数据处理。
- `GET /api/data/datasets/<id>/file` 返回原始字节。同机 Agent 也可以直接读取 `path`。
- `GET /api/data/datasets/<id>/series?start=...&end=...` 按已有列映射导出标准 CSV。主时间列统一为 UTC Unix 毫秒 `timestamp`。其他字段按声明映射并保留源数值。导出按文件的原粒度，按需聚合由调用端完成。支持带时间列的 CSV、CSV.GZ 和运行环境可读取的 Parquet。

查询示例

```json
{ "venue": "binance", "market": "perpetual", "symbol": "BTCUSDT", "kind": "kline",
  "interval": "1h", "variant": "exchange", "start": "2024-01-01", "end": "2024-01-02" }
```

## 自采数据登记

`POST /api/data/datasets` 接受清单。`venue`、`market`、`symbol`、`kind`、`interval` 和 `variant` 共同标识可复用的数据口径。不同复权方式、时间含义或清洗方法用不同的 `variant`。

```json
{
  "version": "qtbs-data-v1",
  "venue": "binance",
  "market": "spot",
  "symbol": "BTCUSDT",
  "kind": "kline",
  "interval": "1m",
  "variant": "exchange",
  "path": "F:/data/btc-minute.csv.gz",
  "storage": "reference",
  "format": "csv.gz",
  "source": "Binance public archive",
  "timestamp": {"column": "open_time", "unit": "ms"},
  "columns": {"close": "close", "quote_volume": "qav", "taker_buy_quote_volume": "tqv"},
  "regular": true,
  "provenance": {"time_semantics": "exchange bar open", "note": "Optional original source, checksums and collection details"}
}
```

- `storage` 可为 `reference` 或 `managed`。引用文件发生改动时会标记版本变化，重新登记可产生新的数据版本。
- `regular` 用于预期在 UTC 固定网格上出现的序列。扫描验证是否有该时间点的行。它体现时间覆盖证据，价格、成交量语义及实际可用时间仍依赖来源说明和独立核验。
- 资金费、公告、链上记录等可以按原生格式登记。CSV、CSV.GZ、Parquet、JSON、JSONL、压缩 JSONL、ZIP 和其他二进制文件都可以建索引。事件型数据的首尾观察日期与完整连续性分别表示。
- 通过「接入现有研究数据」或 `POST /api/data/import-research` 可以引用研究目录的 `normalized/` 文件。当前适配器识别 Binance 成交 K 线、标记价、资金费、Yahoo 股票日线和 Coin Metrics 链上快照。
- 在外部 `qtbs-report-v1` 报告写入 `data_sources`，每项可包含 `dataset_id`、`symbol`、`kind`、`interval` 和 `sha256`，报告的「来源文件」会链接到数据目录。原生回测记录使用的可变数据身份。
