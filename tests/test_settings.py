"""设置页可改的两项：AI 各环节的模型名 / 新会话默认运行配置（本机 settings.json），以及替换 API Key（.env）。
全部写到临时目录，不碰真实的 .env 和 Past_data。"""

import json

import pytest
from fastapi.testclient import TestClient

from module.AI import api_config
from module.modules import app_settings
from server.app import create_app


@pytest.fixture()
def env(tmp_path, monkeypatch):
    settings = tmp_path / "settings.json"
    dotenv = tmp_path / ".env"
    dotenv.write_text("OTHER_VAR=keep-me\n# comment\nDEEPSEEK_API_KEY=old-key-123\n", encoding="utf-8")
    monkeypatch.setattr(app_settings, "SETTINGS_PATH", str(settings))
    monkeypatch.setattr(api_config, "ENV_PATH", str(dotenv))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "old-key-123")
    client = TestClient(create_app(start_background=False), headers={"host": "127.0.0.1", "x-qtbs": "1"})
    return client, settings, dotenv


def test_defaults_until_changed(env):
    client, settings, _ = env
    c = client.get("/api/config").json()
    assert c["models"] == app_settings.MODEL_DEFAULTS
    assert c["defaults"] == app_settings.RUN_DEFAULTS
    assert not settings.exists()


def test_save_models_and_defaults_round_trip(env):
    client, settings, _ = env
    r = client.put("/api/config", json={"models": {"generate": "deepseek-chat", "inquiry": "deepseek-reasoner"},
                                        "defaults": {"symbol": "ethusdt", "timeframe": "1h", "initial_cash": 5000,
                                                     "fee_rate_percent": 0.1}})
    assert r.status_code == 200, r.text
    c = client.get("/api/config").json()
    assert c["models"]["generate"] == "deepseek-chat" and c["models"]["review"] == app_settings.MODEL_DEFAULTS["review"]
    assert c["defaults"]["symbol"] == "ETHUSDT" and c["defaults"]["timeframe"] == "1h"
    assert c["defaults"]["initial_cash"] == 5000 and c["defaults"]["start"] == app_settings.RUN_DEFAULTS["start"]
    # AI 调用实际取到的模型名
    assert app_settings.model_for("generate") == "deepseek-chat"
    assert app_settings.model_for("inquiry") == "deepseek-reasoner"
    assert json.loads(settings.read_text(encoding="utf-8"))["models"]["generate"] == "deepseek-chat"


@pytest.mark.parametrize("body", [
    {"models": {"generate": ""}},
    {"models": {"generate": "bad name with spaces"}},
    {"models": {"unknown_role": "deepseek-chat"}},
    {"defaults": {"timeframe": "3h"}},
    {"defaults": {"symbol": "BTC"}},
    {"defaults": {"initial_cash": -1}},
    {"defaults": {"leverage": 1.5}},
    {"defaults": {"start": "2020/01/01"}},
    {"defaults": {"what": 1}},
    {"api_key": "has spaces in it"},
])
def test_rejects_bad_input_without_writing(env, body):
    client, settings, dotenv = env
    before = dotenv.read_text(encoding="utf-8")
    r = client.put("/api/config", json={**body, "models": {**body.get("models", {})}} if "models" in body else body)
    assert r.status_code == 400
    assert not settings.exists()
    assert dotenv.read_text(encoding="utf-8") == before


def test_bad_model_does_not_half_apply_new_key(env):
    client, settings, dotenv = env
    r = client.put("/api/config", json={"api_key": "new-key-456", "models": {"generate": "bad name"}})
    assert r.status_code == 400
    assert "old-key-123" in dotenv.read_text(encoding="utf-8")


def test_replace_api_key_keeps_other_lines_and_never_echoes(env):
    client, _, dotenv = env
    r = client.put("/api/config", json={"api_key": "new-key-456"})
    assert r.status_code == 200
    assert "new-key-456" not in r.text
    text = dotenv.read_text(encoding="utf-8")
    assert "DEEPSEEK_API_KEY=new-key-456" in text and "old-key-123" not in text
    assert "OTHER_VAR=keep-me" in text and "# comment" in text
    assert api_config.get_api_key() == "new-key-456"
    assert r.json()["api_key_configured"] is True


def test_save_requires_write_header(env):
    client, _, _ = env
    bare = TestClient(client.app, headers={"host": "127.0.0.1"})
    assert bare.put("/api/config", json={"models": {"generate": "deepseek-chat"}}).status_code == 403


def test_broken_settings_file_falls_back_to_defaults(env):
    client, settings, _ = env
    settings.write_text('{"models": {"generate": "bad name", "review": "deepseek-chat"}, "defaults": {"timeframe": "9h"}}',
                        encoding="utf-8")
    c = client.get("/api/config").json()
    assert c["models"]["generate"] == app_settings.MODEL_DEFAULTS["generate"]
    assert c["models"]["review"] == "deepseek-chat"
    assert c["defaults"]["timeframe"] == app_settings.RUN_DEFAULTS["timeframe"]
