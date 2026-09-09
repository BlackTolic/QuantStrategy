"""Web API 烟雾测试 —— 验证 Flask 路由在 db / backtest 未就绪时也能正确响应。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

# 保证在项目根运行 pytest 时能找到模块
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# 必须先确保 schema 已建(否则 health 也会跑空)
import db  # noqa: E402

db.init_schema()

# 现在才 import web_app —— 它的 import-time 探测会看到 backtest/data_pipeline 没装
import web_app  # noqa: E402


# ---------------------------------------------------------------------------
# 1. /api/system/health
# ---------------------------------------------------------------------------
def test_health_returns_success():
    client = web_app.app.test_client()
    resp = client.get("/api/system/health")
    assert resp.status_code == 200, resp.get_data(as_text=True)
    body = resp.get_json()
    assert body["success"] is True
    data = body["data"]
    # 必含字段
    assert "db_path" in data
    assert "db_size_bytes" in data
    assert "tables" in data
    assert "recent_sync" in data
    assert isinstance(data["tables"], dict)
    # module_ready 应是 dict 且 backtest / data_pipeline 都列出来
    assert "backtest" in data["module_ready"]
    assert "data_pipeline" in data["module_ready"]
    # recent_sync 是个 list
    assert isinstance(data["recent_sync"], list)


# ---------------------------------------------------------------------------
# 2. /api/screen
# ---------------------------------------------------------------------------
def test_screen_accepts_post_and_returns_success_shape():
    client = web_app.app.test_client()
    body = {
        "min_pe": 0,
        "max_pe": 100,
        "min_pb": 0,
        "max_pb": 10,
        "min_volume": 0,
        "limit": 20,
    }
    resp = client.post("/api/screen", json=body)
    assert resp.status_code == 200, resp.get_data(as_text=True)
    payload = resp.get_json()
    assert payload["success"] is True
    data = payload["data"]
    assert "total_matches" in data
    assert "results" in data
    assert isinstance(data["results"], list)
    # 库内可能没数据,但 results 必须是 list(可能为空)
    for r in data["results"][:5]:
        assert "code" in r
        assert len(r["code"]) == 6


def test_screen_with_empty_body():
    client = web_app.app.test_client()
    resp = client.post("/api/screen", json={})
    # 即使空 body,也不能崩;成功 / 业务错误都允许,但 success=True
    assert resp.status_code in (200, 400)
    if resp.status_code == 200:
        assert resp.get_json()["success"] is True


# ---------------------------------------------------------------------------
# 3. /api/backtest 在 backtest 模块未就绪时返回 501
# ---------------------------------------------------------------------------
def test_backtest_returns_501_when_module_unavailable(monkeypatch):
    client = web_app.app.test_client()
    # 强制 backtest 未就绪
    monkeypatch.setattr(web_app, "BACKTEST_READY", False)
    resp = client.post("/api/backtest", json={
        "strategy": "ma_cross",
        "code": "600519",
        "start_date": "2020-01-01",
        "end_date": "2024-12-31",
        "cash": 1_000_000,
    })
    assert resp.status_code == 501, resp.get_data(as_text=True)
    body = resp.get_json()
    assert body["success"] is False
    assert "backtest" in body["error"].lower()


# ---------------------------------------------------------------------------
# 4. /api/strategies 在 backtest 未就绪时返回 503
# ---------------------------------------------------------------------------
def test_strategies_returns_503_when_module_unavailable(monkeypatch):
    client = web_app.app.test_client()
    monkeypatch.setattr(web_app, "BACKTEST_READY", False)
    resp = client.get("/api/strategies")
    assert resp.status_code == 503, resp.get_data(as_text=True)
    body = resp.get_json()
    assert body["success"] is False


# ---------------------------------------------------------------------------
# 5. /api/sync/trigger 在 data_pipeline 未就绪时返回 503
# ---------------------------------------------------------------------------
def test_sync_trigger_returns_503_when_module_unavailable(monkeypatch):
    client = web_app.app.test_client()
    monkeypatch.setattr(web_app, "DATA_PIPELINE_READY", False)
    resp = client.post("/api/sync/trigger", json={"type": "daily"})
    assert resp.status_code == 503, resp.get_data(as_text=True)


# ---------------------------------------------------------------------------
# 6. 页面路由(必须都能返回 HTML 200)
# ---------------------------------------------------------------------------
def test_page_routes_return_html():
    client = web_app.app.test_client()
    for path in ("/", "/screen", "/backtest", "/portfolio", "/risk"):
        resp = client.get(path)
        assert resp.status_code == 200, f"{path} -> {resp.status_code}"
        body = resp.get_data(as_text=True)
        assert "<html" in body.lower()


# ---------------------------------------------------------------------------
# 7. 自选股(完全 DB 操作,不应该依赖 backtest)
# ---------------------------------------------------------------------------
def test_watchlist_add_list_remove_cycle():
    client = web_app.app.test_client()
    test_code = "999999"  # 测试用代码,真实不存在的股票也能加
    # 先清掉
    client.delete("/api/watchlist", json={"code": test_code})
    # add
    resp = client.post("/api/watchlist", json={"code": test_code, "name": "TEST"})
    assert resp.status_code == 200, resp.get_data(as_text=True)
    assert resp.get_json()["success"] is True
    # 重复加应该 409
    resp = client.post("/api/watchlist", json={"code": test_code, "name": "TEST"})
    assert resp.status_code == 409
    # list 应该能找到
    resp = client.get("/api/watchlist")
    body = resp.get_json()
    codes = [it["code"] for it in body["data"]["items"]]
    assert test_code in codes
    # delete
    resp = client.delete("/api/watchlist", json={"code": test_code})
    assert resp.status_code == 200
    # 再删 -> 404
    resp = client.delete("/api/watchlist", json={"code": test_code})
    assert resp.status_code == 404
