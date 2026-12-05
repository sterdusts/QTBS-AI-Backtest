from concurrent.futures import ThreadPoolExecutor
import gzip
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from module.modules import fetch_queue
from server import data_catalog
from server.app import create_app
from server.data_acquisition import DataAcquisition
from server.data_catalog import DataCatalog, DatasetKey, MINUTE

START = 1704067200000
KEY = DatasetKey("binance", "spot", "BTCUSDT", "kline", "1m")


def write_data(path, times, value=1):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("open_time,close,qav\n" + "".join(f"{row},{value},5\n" for row in times), encoding="utf-8")


def manifest(path, **values):
    return {
        **KEY.__dict__, "path": str(path), "timestamp": {"column": "open_time", "unit": "ms"},
        "columns": {"close": "close", "quote_volume": "qav"}, "regular": True, **values,
    }


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    spot = tmp_path / "kline_data"
    futures = tmp_path / "futures_kline_data"
    monkeypatch.setattr(data_catalog, "DEFAULT_DATA_DIR", str(spot))
    monkeypatch.setattr(data_catalog.market, "DEFAULT_DATA_DIR", str(spot))
    monkeypatch.setattr(data_catalog.market, "FUTURES_DATA_DIR", str(futures))
    monkeypatch.setattr(data_catalog, "DEFAULT_FUNDING_DIR", str(tmp_path / "funding_data"))
    fetch_queue.reset()
    yield spot, futures
    deadline = time.monotonic() + 4
    while fetch_queue.is_running() and time.monotonic() < deadline:
        time.sleep(.01)
    fetch_queue.reset()


def test_reference_manifest_reports_real_missing_ranges_and_normalized_csv(tmp_path, isolated):
    app = create_app(start_background=False, data_root=tmp_path / "library")
    client = TestClient(app, headers={"host": "127.0.0.1", "x-qtbs": "1"})
    data = tmp_path / "agent-a" / "bars.csv"
    write_data(data, [START, START + MINUTE, START + 3 * MINUTE])
    result = client.post("/api/data/datasets", json=manifest(data)).json()
    request = {**KEY.__dict__, "start": START, "end": START + 4 * MINUTE}
    resolved = client.post("/api/data/resolve", json=request).json()
    assert resolved["status"] == "partial" and resolved["missing"] == [[START + 2 * MINUTE, START + 3 * MINUTE]]
    assert resolved["datasets"][0]["path"] == str(data.resolve())
    assert client.get(result["file_url"]).content == data.read_bytes()
    export = client.get(f"/api/data/datasets/{result['id']}/series", params={"start": START, "end": START + 2 * MINUTE})
    assert export.status_code == 200 and export.text.splitlines()[0] == "timestamp,close,quote_volume"
    assert len(export.text.splitlines()) == 3
    assert not (tmp_path / "library" / "objects").exists()
    write_data(data, [START, START + MINUTE, START + 2 * MINUTE, START + 3 * MINUTE], value=2)
    assert client.get(result["file_url"]).status_code == 409
    assert client.post("/api/data/resolve", json=request).json()["status"] == "missing"


def test_identical_content_uses_one_managed_copy_across_agents(tmp_path, isolated):
    catalog = DataCatalog(tmp_path / "shared")
    a, b = tmp_path / "agent-a" / "btc.csv", tmp_path / "agent-b" / "btc.csv"
    for path in (a, b):
        write_data(path, [START, START + MINUTE])
    first = catalog.register(manifest(a, storage="managed"))
    second = DataCatalog(catalog.root).register(manifest(b, storage="managed"))
    alt = catalog.register(manifest(b, storage="managed", variant="same-bits-other-label"))
    assert second["reused"] and first["id"] == second["id"]
    assert Path(first["path"]) == Path(alt["path"])
    assert len(list(catalog.objects.iterdir())) == 1
    assert a.is_file() and b.is_file()


def test_research_event_series_does_not_claim_unproven_continuity(tmp_path, isolated):
    folder = tmp_path / "normalized"
    folder.mkdir()
    with gzip.open(folder / "fundingRate_BTCUSDT.csv.gz", "wt", encoding="utf-8") as stream:
        stream.write(f"timestamp,interval_hours,rate\n{START},8,.0001\n{START + 8*3600000},8,.0002\n")
    catalog = DataCatalog(tmp_path / "shared")
    manifest_result = catalog.import_research(tmp_path)
    assert len(manifest_result["datasets"]) == 1
    key = DatasetKey("binance", "perpetual", "BTCUSDT", "funding", "event")
    result = catalog.resolve(key, START, START + 3600000)
    assert result["status"] == "unverified" and not result["parts"]
    assert result["datasets"][0]["first_ms"] == START


def wait_job(acquisition, job_id):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        job = acquisition.get(job_id)
        if job["status"] not in {"queued", "running"}:
            return job
        time.sleep(.015)
    raise AssertionError(job)


def test_shared_acquire_joins_overlaps_fetches_only_missing_and_reuses(tmp_path, isolated):
    spot, futures = isolated
    path = spot / "BTCUSDT_1MIN_data.csv"
    write_data(path, [START])
    entered = threading.Event()
    release = threading.Event()
    calls = []
    ticks = {START}

    def fake(symbol, start, end, folder):
        calls.append((start, end, folder))
        entered.set()
        assert release.wait(3)
        for stamp in range(start, end, MINUTE):
            ticks.add(stamp)
        write_data(path, sorted(ticks))
        return (end - start) // MINUTE

    catalog = DataCatalog(tmp_path / "shared")
    acquisition = DataAcquisition(catalog, downloader=fake)
    first = acquisition.request(KEY, START, START + 3*MINUTE)
    assert first["status"] == "queued" and entered.wait(3)
    added = acquisition.request(KEY, START + MINUTE, START + 5*MINUTE)
    assert added["status"] == "joined" and added["job"]["id"] == first["job"]["id"]
    release.set()
    final = wait_job(acquisition, first["job"]["id"])
    assert final["status"] == "complete" and not final["errors"]
    assert [(a, b) for a, b, _ in calls] == [(START + MINUTE, START + 3*MINUTE), (START + 3*MINUTE, START + 5*MINUTE)]
    assert acquisition.request(KEY, START, START + 5*MINUTE)["status"] == "reused"
    assert len(calls) == 2 and not futures.exists()


def test_successful_empty_window_is_reused_without_claiming_coverage(tmp_path, isolated):
    catalog = DataCatalog(tmp_path / "shared")
    calls = []

    def empty(symbol, start, end, folder):
        calls.append((start, end))
        return 0

    acquisition = DataAcquisition(catalog, downloader=empty)
    for retry in (False, False, True):
        response = acquisition.request(KEY, START, START + MINUTE, retry_empty=retry)
        final = wait_job(acquisition, response["job"]["id"])
        assert final["status"] == "partial"
        if not retry and len(calls) == 1 and not final["attempted"]:
            assert final["recently_empty"]
    assert calls == [(START, START + MINUTE)] * 2
    assert catalog.resolve(KEY, START, START + MINUTE)["status"] == "missing"


def test_one_minute_source_can_feed_higher_interval_without_copy(tmp_path, isolated):
    spot, _ = isolated
    write_data(spot / "BTCUSDT_1MIN_data.csv", [START + i * MINUTE for i in range(120)])
    catalog = DataCatalog(tmp_path / "shared")
    hourly = DatasetKey("binance", "spot", "BTCUSDT", "kline", "1h")
    result = catalog.resolve(hourly, START, START + 2 * 3600000)
    assert result["status"] == "complete" and result["parts"][0]["aggregate_to"] == "1h"
    assert not catalog.objects.exists()


def test_same_symbol_different_market_is_two_distinct_writer_targets(tmp_path, isolated, monkeypatch):
    spot, futures = isolated
    entered = threading.Event()
    release = threading.Event()
    calls = []

    def update(symbol, save_dir):
        folder = Path(save_dir)
        calls.append(folder)
        if folder == spot:
            entered.set()
            assert release.wait(3)
        write_data(folder / f"{symbol}_1MIN_data.csv", [START])

    monkeypatch.setattr(fetch_queue, "Obtain_K", update)
    fetch_queue.enqueue(["BTCUSDT"], str(spot))
    assert entered.wait(3)
    try:
        assert fetch_queue.enqueue(["BTCUSDT"], str(futures)) == ["BTCUSDT"]
    finally:
        release.set()
    deadline = time.monotonic() + 4
    while fetch_queue.is_running() and time.monotonic() < deadline:
        time.sleep(.01)
    assert calls == [spot, futures]
    assert fetch_queue.snapshot()["done"] == 2


def test_agent_run_binds_catalog_then_reports_exact_input(tmp_path, isolated, monkeypatch):
    import json
    from pathlib import Path

    from module.modules import run_history
    from server import jobs as jobs_module

    monkeypatch.setattr(run_history, "RUN_HISTORY_DIR", str(tmp_path / "old-runs"))
    monkeypatch.setattr(jobs_module, "save_strategy_code_audit", lambda *_: None)

    def should_not_load_native(*args, **kwargs):
        raise AssertionError("pinned job attempted to use the ordinary downloader path")

    monkeypatch.setattr(jobs_module, "load_for_backtest", should_not_load_native)
    app = create_app(start_background=False, data_root=tmp_path / "datasets")
    client = TestClient(app, headers={"host": "127.0.0.1", "x-qtbs": "1"})
    assert client.get("/api/agent").json()["version"] == "qtbs-agent-v1"
    schema = client.get("/api/openapi.json").json()
    assert schema["components"]["schemas"]["BacktestRequest"]["properties"]["data"]

    market_file = tmp_path / "bars.csv"
    market_file.write_text("timestamp,open,high,low,close,volume\n" + "".join(
        f"{START + i * MINUTE},{100+i/100:.2f},{101+i/100:.2f},{99+i/100:.2f},{100+i/100:.2f},3\n"
        for i in range(600)
    ), encoding="utf-8")
    dataset = client.post("/api/data/datasets", json={
        **KEY.__dict__, "path": str(market_file), "timestamp": {"column":"timestamp","unit":"ms"},
        "columns": {name:name for name in ("open","high","low","close","volume")}, "regular": True,
    }).json()
    payload = {
        "title": "Pinned agent run", "code": "def generate_signals(df):\n    df['target_position'] = 1\n    return df",
        "cfg": {"symbol": "BTCUSDT", "timeframe": "5m"},
        "data": {"start": START, "end": START+600*MINUTE,
                 "inputs": [{"dataset_id": dataset["id"], "sha256": dataset["sha256"]}]},
    }
    rejected = json.loads(json.dumps(payload))
    rejected["data"]["inputs"][0]["sha256"] = "wrong"
    assert client.post("/api/agent/backtests", json=rejected).status_code == 400
    response = client.post("/api/agent/backtests", json=payload)
    assert response.status_code == 202, response.text
    status_path = response.json()["job_url"]
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        job = client.get(status_path).json()
        if job["status"] in {"done", "error"}:
            break
        time.sleep(.08)
    assert job["status"] == "done", job
    assert job["report_url"].startswith("/#/studio/")
    result = client.get(job["run_api_url"]).json()
    assert result["params"]["kline_count"] == 120
    assert result["params"]["data_binding_version"] == "qtbs-data-v1"
    assert result["data_sources"][0]["sha256"] == dataset["sha256"]
    assert result["data_sources"][0]["engine_interval"] == "5m"
    assert Path(result["source_path"]).parent == Path(response.json()["folder"])


def test_agent_can_publish_external_report_and_receive_stable_link(tmp_path):
    import json

    app = create_app(start_background=False, data_root=tmp_path / "catalog",
                     library_path=tmp_path / "library.json")
    client = TestClient(app, headers={"host": "127.0.0.1", "x-qtbs": "1"})
    external = tmp_path / "external.json"
    external.write_text(json.dumps({
        "record_version": "qtbs-report-v1", "title": "External engine",
        "equity_series": [[1704067200, 10], [1704153600, 11]],
    }), encoding="utf-8")
    first = client.post("/api/agent/reports", json={"path": str(external)})
    second = client.post("/api/agent/reports", json={"path": str(external)})
    assert first.status_code == 201
    assert first.json()["report_url"] == second.json()["report_url"]
    result = client.get(first.json()["report_api_url"]).json()
    assert result["title"] == "External engine" and len(result["equity_series"]) == 2


def test_pinned_source_changed_after_queuing_is_rejected(tmp_path, isolated):
    from server.catalog_backtest import pin_inputs, prepare_catalog_run

    path = tmp_path / "prices.csv"
    write_data(path, [START, START+MINUTE])
    catalog = DataCatalog(tmp_path / "shared")
    item = catalog.register(manifest(path))
    pins = pin_inputs(catalog, [{"dataset_id": item["id"]}])
    write_data(path, [START, START+MINUTE, START+2*MINUTE])
    with pytest.raises(ValueError, match="数据在启动前已改变"):
        prepare_catalog_run(catalog, "def generate_signals(df):\n    return df",
                            {"symbol": "BTCUSDT", "timeframe": "1m"},
                            {"pins": pins, "start_ms": START, "end_ms": START+2*MINUTE})


def test_batch_data_plan_reuses_versions_and_only_fetches_when_asked(tmp_path, isolated, monkeypatch):
    spot, _ = isolated
    write_data(spot / "BTCUSDT_1MIN_data.csv", [START + i * MINUTE for i in range(4)])
    app = create_app(start_background=False, data_root=tmp_path / "library",
                     library_path=tmp_path / "library.json")
    client = TestClient(app, headers={"host": "127.0.0.1", "x-qtbs": "1"})
    immutable = tmp_path / "managed.csv"
    write_data(immutable, [START + i * MINUTE for i in range(4)])
    registered = client.post("/api/data/datasets", json=manifest(immutable, storage="managed")).json()
    query = {**KEY.__dict__, "start": START, "end": START + 4 * MINUTE}

    calls = []
    def missing(symbol, start, end, folder):
        calls.append((symbol, start, end))
        write_data(folder / f"{symbol}_1MIN_data.csv", range(start, end, MINUTE))
        return (end - start) // MINUTE
    monkeypatch.setattr("server.data_acquisition._download", missing)
    # The second app intentionally starts after installing the provider double.
    app = create_app(start_background=False, data_root=tmp_path / "library",
                     library_path=tmp_path / "library.json")
    client = TestClient(app, headers={"host": "127.0.0.1", "x-qtbs": "1"})
    other = {**query, "symbol": "ETHUSDT"}
    batch = {"requests": [query, other]}
    plan = client.post("/api/data/plan", json=batch).json()
    assert not plan["job_ids"] and not calls
    assert [r["resolution"]["status"] for r in plan["requests"]] == ["complete", "missing"]
    chosen = plan["requests"][0]["resolution"]
    assert chosen["inputs"] == [{"dataset_id": registered["id"], "sha256": registered["sha256"]}]
    chunk = chosen["parts"][0]["reads"][0]
    assert client.get(chunk["series_url"]).text.splitlines()[0] == "timestamp,close,quote_volume"
    assert client.get(chunk["series_url"].split("&sha256=", 1)[0] + "&sha256=wrong").status_code == 409
    incompatible_map = client.post("/api/data/datasets", json=manifest(
        immutable, storage="managed", columns={"close": "qav"}))
    assert incompatible_map.status_code == 400 and "variant" in incompatible_map.json()["detail"]
    queued = client.post("/api/data/plan", json={**batch, "acquire_missing": True}).json()
    assert len(queued["job_ids"]) == 1 and "acquisition" not in queued["requests"][0]
    status_url = "/api/data/acquisitions/" + queued["job_ids"][0]
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        job = client.get(status_url).json()
        if job["status"] not in {"queued", "running"}:
            break
        time.sleep(.01)
    assert job["status"] == "complete", job
    assert calls == [("ETHUSDT", START, START + 4 * MINUTE)]
    planned = client.post("/api/data/plan", json=batch).json()
    assert planned["status"] == "complete" and not planned["job_ids"]


def test_external_collectors_claim_only_uncovered_unreserved_ranges(tmp_path, isolated):
    root = tmp_path / "shared"
    headers = {"host": "127.0.0.1", "x-qtbs": "1"}
    a, b = [TestClient(create_app(start_background=False, data_root=root, library_path=tmp_path / "library.json"),
                       headers=headers) for _ in range(2)]
    key = {**KEY.__dict__, "venue": "custom-source"}

    def window(i, j):
        return {**key, "start": START + i * MINUTE, "end": START + j * MINUTE}

    first = a.post("/api/data/claims", json={"window": window(0, 3), "owner": "agent-a"}).json()
    second = b.post("/api/data/claims", json={"window": window(1, 5), "owner": "agent-b"}).json()
    assert first["claim"]["ranges"] == [[START, START + 3 * MINUTE]]
    assert second["claim"]["ranges"] == [[START + 3 * MINUTE, START + 5 * MINUTE]]
    assert second["waiting_on_claims"][0]["id"] == first["claim"]["id"]
    first_id = first["claim"]["id"]
    assert a.put("/api/data/claims/" + first_id, json={"ttl_seconds": 3600}).json()["expires_ms"] > first["claim"]["expires_ms"]

    for client, result in [(a, first), (b, second)]:
        claim = result["claim"]
        path = tmp_path / f"{claim['owner']}.csv"
        write_data(path, [t for lo, hi in claim["ranges"] for t in range(lo, hi, MINUTE)])
        assert client.post("/api/data/datasets", json=manifest(path, **key, storage="reference")).status_code == 200
        assert client.delete("/api/data/claims/" + claim["id"]).json()["released"]

    final = b.post("/api/data/plan", json={"requests": [window(0, 5)]}).json()
    assert final["status"] == "complete" and not final["job_ids"]
    assert len(final["requests"][0]["resolution"]["inputs"]) == 2
    assert a.post("/api/data/claims", json={"window": window(0, 5)}).json()["status"] == "reused"
    # Expired work is reclaimable, even if the previous process never sends DELETE.
    old = a.post("/api/data/claims", json={"window": window(7, 8)}).json()["claim"]
    with DataCatalog(root)._connect() as db:
        db.execute("UPDATE download_claims SET expires=0 WHERE id=?", (old["id"],))
    renewed = a.put("/api/data/claims/" + old["id"], json={"ttl_seconds": 15})
    assert renewed.status_code == 404
    assert b.post("/api/data/claims", json={"window": window(7, 8)}).json()["claim"]["id"] != old["id"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        contested = list(pool.map(lambda client: client.post(
            "/api/data/claims", json={"window": window(9, 10)}).json(), (a, b)))
    assert sorted(result["status"] for result in contested) == ["claimed", "waiting"]
    assert len([result for result in contested if result["claim"]]) == 1



def test_external_minute_claim_and_internal_downloader_do_not_overlap(tmp_path, isolated):
    spot, _ = isolated
    catalog = DataCatalog(tmp_path / "shared")
    external, _ = catalog.reserve_download(KEY, [(START + MINUTE, START + 2 * MINUTE)], "external", 60)
    downloaded = set()
    calls = []
    path = spot / "BTCUSDT_1MIN_data.csv"

    def fake(symbol, start, end, folder):
        calls.append((start, end))
        downloaded.update(range(start, end, MINUTE))
        write_data(path, sorted(downloaded))
        return (end - start) // MINUTE

    acquisition = DataAcquisition(catalog, downloader=fake)
    queued = acquisition.request(KEY, START, START + 3 * MINUTE)
    result = wait_job(acquisition, queued["job"]["id"])
    assert result["status"] == "partial"
    assert result["waiting_on_claims"][0]["id"] == external["id"]
    assert calls == [(START, START + MINUTE), (START + 2 * MINUTE, START + 3 * MINUTE)]
    file = tmp_path / "initial-external-minute.csv"
    write_data(file, [START + MINUTE])
    catalog.register(manifest(file))
    catalog.release_download(external["id"])
    assert acquisition.request(KEY, START, START + 3 * MINUTE)["status"] == "reused"
    assert len(calls) == 2


def test_agent_backtest_unbound_local_only_unless_auto_requested(tmp_path, isolated, monkeypatch):
    options = []
    def loader(*args, **kwargs):
        options.append(kwargs.get("auto_fetch", True))
        raise FileNotFoundError("test does not download")
    monkeypatch.setattr("server.jobs.load_for_backtest", loader)
    client = TestClient(create_app(start_background=False, data_root=tmp_path / "catalog",
                                   library_path=tmp_path / "library.json"),
                        headers={"host": "127.0.0.1", "x-qtbs": "1"})
    request = {"title": "Local opt-in check", "code": "def generate_signals(df):\n    df['target_position'] = 0\n    return df"}
    for config in ({}, {"data_policy": "auto"}):
        job = client.post("/api/agent/backtests", json={**request, **config}).json()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            status = client.get(job["job_url"]).json()
            if status["status"] == "error":
                break
            time.sleep(.015)
        assert status["status"] == "error" and "test does not download" in status["error"]
    assert options == [False, True]
