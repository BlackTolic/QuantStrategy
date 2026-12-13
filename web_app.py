"""量化投资 Web 后端 —— Flask API 服务(全部从 SQLite 读真实数据)

关键设计:
1. 所有 API 入口都用 db.fetch_all / db.fetch_one 读真实数据,不再用 np.random。
2. backtest / data_pipeline 模块可能在并行 worker 完成前/后到位,因此顶层用 try/except
   标记 BACKTEST_READY / DATA_PIPELINE_READY,所有相关 API 入口先看 flag 决定返回 501/503。
3. 自选股(sina_watchlist)用独立 DDL 在启动时建表,避免动 db/schema.sql;同时一次性把
   老的 data/sina_watchlist.csv 迁移到 DB(幂等)。
4. 同步触发走 subprocess(独立进程),避免与 Flask 主进程争抢 SQLite 连接。
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import math
import os
import subprocess
import sys
import threading
import time
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote

import numpy as np
import pandas as pd
from flask import Flask, Response, jsonify, render_template, request

import db
import screen_factors
from db.sqlite_db import _get_connection as _db_get_connection  # noqa: E402  用于自建表
from config import (
    BACKTEST_DEFAULT_COMMISSION,
    BACKTEST_DEFAULT_INITIAL_CASH,
    BACKTEST_DEFAULT_SLIPPAGE,
    BACKTEST_DEFAULT_STAMP_TAX,
    DAILY_SYNC_CRON_HOUR,
    DAILY_SYNC_CRON_MINUTE,
    DATA_DIR,
    PROJECT_ROOT,
)
from quant_screening import CANONICAL_COLUMNS  # noqa: F401  保留给旧脚本导入

# ---------------------------------------------------------------------------
# 自选股表(项目 schema.sql 没有,启动时自建,IF NOT EXISTS 幂等)
# ---------------------------------------------------------------------------
WATCHLIST_DDL = """
CREATE TABLE IF NOT EXISTS sina_watchlist (
    code     TEXT PRIMARY KEY,
    name     TEXT,
    note     TEXT,
    added_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

# 同步支持的子任务类型(subprocess 跑 data_pipeline.sync_runner 用)
SYNC_SUPPORTED_TYPES = {
    "basic", "daily", "daily_basic", "calendar", "index", "financial", "performance",
    "industry", "all",
}

# 简易内存中的 task 状态(进程级;只用于前端"我刚点了同步"的反馈)
# 真正的状态以 data_sync_log 表为准。
_TASK_STATE: dict[str, dict[str, Any]] = {}
# 子进程对象单独存:不能放进 _TASK_STATE,否则 jsonify 会因为 Popen 不可序列化而报错
_TASK_PROC: dict[str, Any] = {}

# ---------------------------------------------------------------------------
# Flask app
# ---------------------------------------------------------------------------
app = Flask(__name__, template_folder="templates", static_folder="static")
app.config["JSON_AS_ASCII"] = False
# 改了 templates/index.html 刷新即可生效,不用重启服务
app.config["TEMPLATES_AUTO_RELOAD"] = True


# ---------------------------------------------------------------------------
# 可选模块的延迟探测(顶层 try,失败就降级;运行时不再重试,避免把慢模块每次请求都 import 一次)
# ---------------------------------------------------------------------------
BACKTEST_READY: bool = False
DATA_PIPELINE_READY: bool = False
_BACKTEST_ENGINE: Any = None
_STRATEGY_REGISTRY: dict[str, Any] = {}
_DATA_LOADER: Any = None
_IMPORT_ERRORS: dict[str, str] = {}

try:
    from backtest.engine import BacktestEngine  # type: ignore
    # 兼容两种命名:接口约定里的 STRATEGY_REGISTRY,以及 worker 实际用的 builtins
    from backtest import strategies as _bt_strategies  # type: ignore
    from backtest.data_loader import (  # type: ignore
        load_stock_daily,
        load_index_daily,
    )
    _BACKTEST_ENGINE = BacktestEngine
    _STRATEGY_REGISTRY = (
        getattr(_bt_strategies, "STRATEGY_REGISTRY", None)
        or getattr(_bt_strategies, "builtins", None)
        or {}
    )
    _DATA_LOADER = {"load_stock_daily": load_stock_daily, "load_index_daily": load_index_daily}
    if _STRATEGY_REGISTRY:
        BACKTEST_READY = True
    else:
        _IMPORT_ERRORS["backtest"] = "策略注册表为空(STRATEGY_REGISTRY / builtins 都未找到)"
except Exception as exc:  # noqa: BLE001
    _IMPORT_ERRORS["backtest"] = f"{type(exc).__name__}: {exc}"


try:
    import data_pipeline  # noqa: F401  (只用来确认模块存在)
    DATA_PIPELINE_READY = True
except Exception as exc:  # noqa: BLE001
    _IMPORT_ERRORS["data_pipeline"] = f"{type(exc).__name__}: {exc}"


# ---------------------------------------------------------------------------
# 启动钩子:建表 + 迁移老 CSV
# ---------------------------------------------------------------------------
def _bootstrap() -> None:
    """在第一次请求前准备好表与自选股迁移。

    Flask 3 移除了 before_first_request,因此放在第一次请求时延迟执行,
    也可以被 __main__ 显式调用。
    """
    db.init_schema()
    # 注意:db.transaction() 在 autocommit 模式下与 executescript 不兼容
    # (executescript 会自己 BEGIN/COMMIT,导致外层 COMMIT 报 "no transaction")。
    # 这里直接复用 init_schema 的写法,绕开 db.transaction()。
    with _db_get_connection() as conn:
        conn.executescript(WATCHLIST_DDL)
    _migrate_legacy_watchlist()


def _migrate_legacy_watchlist() -> None:
    """把 data/sina_watchlist.csv 的内容一次性搬到 sina_watchlist 表(若表为空)。"""
    csv_path = DATA_DIR / "sina_watchlist.csv"
    if not csv_path.exists():
        return
    row = db.fetch_one("SELECT COUNT(*) FROM sina_watchlist")
    if row is None or row[0] > 0:
        return  # 已经迁过,跳过
    # 老 CSV 是 GBK;读失败再试 utf-8-sig
    df: pd.DataFrame | None = None
    for enc in ("utf-8-sig", "gbk", "utf-8"):
        try:
            df = pd.read_csv(csv_path, dtype=str, encoding=enc).fillna("")
            break
        except Exception:  # noqa: BLE001
            continue
    if df is None or df.empty:
        return
    rows = []
    for _, r in df.iterrows():
        code = str(r.get("code", "")).strip().zfill(6)
        if len(code) != 6 or not code.isdigit():
            continue
        name = str(r.get("name", "")).strip()
        rows.append({"code": code, "name": name})
    if not rows:
        return
    db.upsert("sina_watchlist", rows, key_columns=["code"], update_columns=["name"])


_bootstrap_done = False


@app.before_request
def _ensure_bootstrap() -> None:  # pragma: no cover
    global _bootstrap_done
    if not _bootstrap_done:
        _bootstrap()
        _bootstrap_done = True


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------
def _ok(data: Any) -> Any:
    return jsonify({"success": True, "data": data})


def _err(msg: str, status: int = 500) -> Any:
    return jsonify({"success": False, "error": str(msg)}), status


def _rows_to_df(rows: list[Any]) -> pd.DataFrame:
    """sqlite3.Row 列表 -> DataFrame(空集合返回空 df)。"""
    if not rows:
        return pd.DataFrame()
    return pd.DataFrame([dict(r) for r in rows])


def _df_records(df: pd.DataFrame, limit: int | None = None) -> list[dict[str, Any]]:
    """DataFrame -> JSON 友好 records;float 保留 2 位,NaN -> None。"""
    if df is None or df.empty:
        return []
    out = df.copy()
    if limit is not None and len(out) > limit:
        out = out.head(limit)
    for col in out.select_dtypes(include=["float64", "float32"]).columns:
        out[col] = out[col].apply(lambda x: round(float(x), 4) if pd.notna(x) else None)
    for col in out.select_dtypes(include=["int64", "int32"]).columns:
        out[col] = out[col].apply(lambda x: int(x) if pd.notna(x) else None)
    # float 列的 None 会被 pandas 重新提升为 NaN,显式转 object 才能输出 JSON null
    out = out.astype(object).where(pd.notna(out), None)
    return out.to_dict(orient="records")


def _latest_two_dates(table: str = "stock_daily") -> list[str]:
    """返回某表最近两个交易日的字符串(YYYY-MM-DD),按时间倒序。"""
    rows = db.fetch_all(
        f'SELECT DISTINCT date FROM "{table}" ORDER BY date DESC LIMIT 2'
    )
    return [r["date"] for r in rows]


def _safe_float(x: Any, default: float | None = None) -> float | None:
    try:
        if x is None or (isinstance(x, float) and math.isnan(x)):
            return default
        return float(x)
    except (TypeError, ValueError):
        return default


def _to_int(x: Any, default: int = 0) -> int:
    """NaN / None 安全转 int(pandas 读出来的空值是 NaN,不能直接 int())。"""
    f = _safe_float(x)
    return int(f) if f is not None else default


# ---------------------------------------------------------------------------
# 页面路由(保持兼容,所有 SPA 入口都返回 index.html)
# ---------------------------------------------------------------------------
@app.route("/")
def index():
    return render_template("index.html")


@app.route("/screen")
def screen_page():
    return render_template("index.html")


@app.route("/backtest")
def backtest_page():
    return render_template("index.html")


@app.route("/portfolio")
def portfolio_page():
    return render_template("index.html")


@app.route("/risk")
def risk_page():
    return render_template("index.html")


@app.route("/industry")
def industry_page():
    return render_template("index.html")


# ---------------------------------------------------------------------------
# 系统健康 + 策略清单
# ---------------------------------------------------------------------------
@app.route("/api/system/health")
def api_system_health():
    try:
        info = db.health_check()
        recent = db.fetch_all(
            "SELECT id, sync_type, target_code, target_date, status, rows_affected, "
            "message, started_at, finished_at "
            "FROM data_sync_log ORDER BY id DESC LIMIT 5"
        )
        info["recent_sync"] = [
            {
                "id": r["id"],
                "sync_type": r["sync_type"],
                "target_code": r["target_code"],
                "target_date": r["target_date"],
                "status": r["status"],
                "rows_affected": r["rows_affected"],
                "message": r["message"],
                "started_at": r["started_at"],
                "finished_at": r["finished_at"],
            }
            for r in recent
        ]
        info["module_ready"] = {
            "backtest": BACKTEST_READY,
            "data_pipeline": DATA_PIPELINE_READY,
        }
        if _IMPORT_ERRORS:
            info["import_warnings"] = _IMPORT_ERRORS
        return _ok(info)
    except Exception as exc:  # noqa: BLE001
        return _err(f"health check failed: {exc}")


@app.route("/api/strategies")
def api_strategies():
    if not BACKTEST_READY:
        return _err(
            f"backtest module not ready: {_IMPORT_ERRORS.get('backtest', '未安装')}",
            status=503,
        )
    items = []
    for name, cls in _STRATEGY_REGISTRY.items():
        items.append({
            "name": name,
            "class_name": getattr(cls, "__name__", str(cls)),
            "doc": (cls.__doc__ or "").strip().splitlines()[0] if cls.__doc__ else "",
        })
    return _ok({"count": len(items), "strategies": items})


# ---------------------------------------------------------------------------
# 市场概览
# ---------------------------------------------------------------------------
@app.route("/api/market/overview")
def api_market_overview():
    """全市场估值/涨跌/成交 Top。"""
    try:
        latest_two = _latest_two_dates("stock_daily")
        if not latest_two:
            return _ok({
                "total_stocks": 0,
                "up_count": 0, "down_count": 0, "flat_count": 0,
                "avg_pe": None, "avg_pb": None,
                "top_gainers": [], "top_volume": [],
                "trade_date": None,
                "update_time": datetime.now().strftime("%H:%M:%S"),
            })

        today = latest_two[0]
        prev = latest_two[1] if len(latest_two) > 1 else None

        # 当日 + 昨日的 stock_daily(用来算 change_pct)
        daily_rows = db.fetch_all(
            "SELECT code, date, close, volume, amount FROM stock_daily "
            "WHERE date IN (?, ?) ORDER BY code, date",
            (today, prev) if prev else (today, today),
        )
        daily_df = _rows_to_df(daily_rows)
        if daily_df.empty:
            return _ok({
                "total_stocks": 0,
                "up_count": 0, "down_count": 0, "flat_count": 0,
                "avg_pe": None, "avg_pb": None,
                "top_gainers": [], "top_volume": [],
                "trade_date": today,
                "update_time": datetime.now().strftime("%H:%M:%S"),
            })

        # 在 pandas 里算 change_pct
        if prev and (daily_df["date"] == prev).any() and (daily_df["date"] == today).any():
            daily_df = daily_df.sort_values(["code", "date"])
            daily_df["change_pct"] = daily_df.groupby("code")["close"].pct_change() * 100
            latest = daily_df[daily_df["date"] == today].copy()
        else:
            daily_df["change_pct"] = np.nan
            latest = daily_df[daily_df["date"] == today].copy()

        # 合并 stock_daily_basic(估值)
        basic_rows = db.fetch_all(
            "SELECT code, pe_ttm, pb, total_mv, turnover_rate FROM stock_daily_basic WHERE date=?",
            (today,),
        )
        basic_df = _rows_to_df(basic_rows)
        if not basic_df.empty:
            latest = latest.merge(
                basic_df, on="code", how="left", suffixes=("", "_basic")
            )

        total = int(len(latest))
        up = int((latest["change_pct"] > 0).sum())
        down = int((latest["change_pct"] < 0).sum())
        flat = total - up - down

        pe_series = (
            pd.to_numeric(latest["pe_ttm"], errors="coerce")
            if "pe_ttm" in latest.columns else pd.Series(dtype=float)
        )
        pb_series = (
            pd.to_numeric(latest["pb"], errors="coerce")
            if "pb" in latest.columns else pd.Series(dtype=float)
        )
        avg_pe = _safe_float(pe_series.where(pe_series > 0).mean())
        avg_pb = _safe_float(pb_series.where(pb_series > 0).mean())

        # 补上 name(用于 top_* 展示)
        name_rows = db.fetch_all("SELECT code, name FROM stock_basic")
        name_df = _rows_to_df(name_rows)
        if not name_df.empty:
            latest = latest.merge(name_df, on="code", how="left")

        # top_gainers / top_volume
        top_gainers_df = latest.dropna(subset=["change_pct"]).nlargest(10, "change_pct")
        top_volume_df = latest.nlargest(10, "volume") if "volume" in latest.columns else top_gainers_df

        # 选输出的列
        keep_cols = ["code", "name", "close", "change_pct", "volume", "amount",
                     "pe_ttm", "pb", "total_mv"]
        for df in (top_gainers_df, top_volume_df):
            for c in keep_cols:
                if c not in df.columns:
                    df[c] = np.nan

        return _ok({
            "total_stocks": total,
            "up_count": up, "down_count": down, "flat_count": flat,
            "avg_pe": round(avg_pe, 2) if avg_pe is not None else None,
            "avg_pb": round(avg_pb, 2) if avg_pb is not None else None,
            "top_gainers": _df_records(top_gainers_df[keep_cols]),
            "top_volume": _df_records(top_volume_df[keep_cols]),
            "trade_date": today,
            "update_time": datetime.now().strftime("%H:%M:%S"),
        })
    except Exception as exc:  # noqa: BLE001
        return _err(f"market overview failed: {exc}")


# ---------------------------------------------------------------------------
# 大盘指数
# ---------------------------------------------------------------------------
@app.route("/api/market/index")
def api_market_index():
    """读 index_daily 中 000300(沪深300)最近 120 天。"""
    try:
        code = request.args.get("code", "000300")
        rows = db.fetch_all(
            "SELECT date, open, high, low, close, volume, amount FROM index_daily "
            "WHERE code=? ORDER BY date DESC LIMIT 120",
            (code,),
        )
        df = _rows_to_df(rows).sort_values("date")
        if df.empty:
            return _ok({
                "name": code, "current": None, "change": None, "change_pct": None,
                "chart_data": [],
            })
        name_row = db.fetch_one("SELECT name FROM index_daily WHERE code=? LIMIT 1", (code,))
        name = name_row["name"] if name_row else code
        current = _safe_float(df.iloc[-1]["close"])
        prev_close = _safe_float(df.iloc[-2]["close"]) if len(df) >= 2 else None
        change = (current - prev_close) if (current is not None and prev_close is not None) else None
        change_pct = (change / prev_close * 100) if (change is not None and prev_close not in (None, 0)) else None
        chart = [
            {"date": str(r["date"]), "value": _safe_float(r["close"])}
            for _, r in df.iterrows()
        ]
        return _ok({
            "name": name,
            "current": round(current, 2) if current is not None else None,
            "change": round(change, 2) if change is not None else None,
            "change_pct": round(change_pct, 2) if change_pct is not None else None,
            "chart_data": chart,
        })
    except Exception as exc:  # noqa: BLE001
        return _err(f"market index failed: {exc}")


# ---------------------------------------------------------------------------
# 两融余额走势
# ---------------------------------------------------------------------------
@app.route("/api/market/margin")
def api_market_margin():
    """全市场两融(融资融券)余额走势 + 杠杆水平。

    数据来自 ``margin_market`` 表(akshare stock_margin_account_info,单位亿元)。
    ``days`` 参数控制返回的交易日数量,默认 250。
    """
    try:
        days = int(request.args.get("days", "250"))
        days = max(20, min(days, 2000))

        rows = db.fetch_all(
            "SELECT date, margin_balance, short_balance, margin_buy_amount, "
            "short_sell_amount, investor_count, collateral_value, maintenance_ratio "
            "FROM margin_market ORDER BY date DESC LIMIT ?",
            (days,),
        )
        if not rows:
            return _ok({
                "name": "全市场两融余额",
                "unit": "亿元",
                "current": None, "change": None, "change_pct": None,
                "chart_data": [], "latest": None,
            })

        records = _df_records(_rows_to_df(rows).sort_values("date"))
        latest = records[-1]

        # 变化:相对上一个交易日
        change = None
        change_pct = None
        if len(records) >= 2 and records[-2]["margin_balance"] and latest["margin_balance"]:
            change = round(latest["margin_balance"] - records[-2]["margin_balance"], 2)
            change_pct = round(change / records[-2]["margin_balance"] * 100, 3)

        # 杠杆水平:融资余额 / 总市值(%)—— market_breadth 里已经算好
        lev_row = db.fetch_one(
            "SELECT date, margin_to_mv FROM market_breadth "
            "WHERE margin_to_mv IS NOT NULL ORDER BY date DESC LIMIT 1"
        )
        leverage = {
            "date": lev_row["date"],
            "margin_to_mv": round(float(lev_row["margin_to_mv"]), 4),
        } if lev_row else None

        # 近一年融资买入额均值
        buy_rows = db.fetch_all(
            "SELECT margin_buy_amount FROM margin_market "
            "WHERE margin_buy_amount IS NOT NULL ORDER BY date DESC LIMIT 250"
        )
        avg_buy = (
            round(sum(float(r["margin_buy_amount"]) for r in buy_rows) / len(buy_rows), 2)
            if buy_rows else None
        )

        return _ok({
            "name": "全市场两融余额",
            "unit": "亿元",
            "current": latest["margin_balance"],
            "change": change,
            "change_pct": change_pct,
            "short_balance": latest["short_balance"],
            "margin_buy_amount": latest["margin_buy_amount"],
            "maintenance_ratio": latest["maintenance_ratio"],
            "investor_count": latest["investor_count"],
            "avg_buy_amount_250d": avg_buy,
            "leverage": leverage,
            "chart_data": [
                {"date": r["date"], "value": r["margin_balance"],
                 "buy_amount": r["margin_buy_amount"]}
                for r in records
            ],
            "latest": latest,
        })
    except Exception as exc:  # noqa: BLE001
        return _err(f"market margin failed: {exc}")


# ---------------------------------------------------------------------------
# 市场宽度 / 情绪温度
# ---------------------------------------------------------------------------
@app.route("/api/market/sentiment")
def api_market_sentiment():
    """情绪温度 + 市场宽度指标(涨跌家数、涨跌停、量能分位、指数动量)。

    数据来自 ``market_breadth`` 表,由 ``sync_breadth`` 子任务从本地行情算出。
    """
    try:
        days = int(request.args.get("days", "120"))
        days = max(20, min(days, 500))

        rows = db.fetch_all(
            "SELECT date, total_stocks, up_count, down_count, flat_count, "
            "advance_ratio, limit_up_count, limit_down_count, turnover_amount, "
            "avg_turnover_rate, amount_percentile, index_chg_5d, index_chg_20d, "
            "index_drawdown, margin_balance, margin_to_mv, sentiment, sentiment_level "
            "FROM market_breadth ORDER BY date DESC LIMIT ?",
            (days,),
        )
        if not rows:
            return _ok({
                "name": "情绪温度",
                "current": None, "level": None, "latest": None,
                "chart_data": [], "momentum": None,
            })

        records = _df_records(_rows_to_df(rows).sort_values("date"))
        latest = records[-1]

        # 情绪温度变化
        prev_sentiment = records[-2]["sentiment"] if len(records) >= 2 else None
        sentiment_change = (
            round(latest["sentiment"] - prev_sentiment, 2)
            if (latest["sentiment"] is not None and prev_sentiment is not None)
            else None
        )

        # 情绪分项(给前端展示"温度是怎么来的")
        components = {
            "advance_ratio": latest["advance_ratio"],
            "limit_up_count": latest["limit_up_count"],
            "limit_down_count": latest["limit_down_count"],
            "amount_percentile": latest["amount_percentile"],
            "index_chg_5d": latest["index_chg_5d"],
            "index_chg_20d": latest["index_chg_20d"],
            "index_drawdown": latest["index_drawdown"],
            "turnover_amount": latest["turnover_amount"],
            "avg_turnover_rate": latest["avg_turnover_rate"],
        }

        # 杠杆水平(融资余额 / 总市值)—— 随宽度数据一起给,前端不必再单独请求 margin
        leverage = None
        lev_row = db.fetch_one(
            "SELECT date, margin_to_mv FROM market_breadth "
            "WHERE margin_to_mv IS NOT NULL ORDER BY date DESC LIMIT 1"
        )
        if lev_row:
            leverage = {
                "date": lev_row["date"],
                "margin_to_mv": round(float(lev_row["margin_to_mv"]), 4),
            }

        return _ok({
            "name": "情绪温度",
            "current": latest["sentiment"],
            "level": latest["sentiment_level"],
            "change": sentiment_change,
            "latest": latest,
            "components": components,
            "leverage": leverage,
            "chart_data": [
                {"date": r["date"], "value": r["sentiment"], "level": r["sentiment_level"]}
                for r in records
            ],
        })
    except Exception as exc:  # noqa: BLE001
        return _err(f"market sentiment failed: {exc}")


# ---------------------------------------------------------------------------
# 多因子选股
# ---------------------------------------------------------------------------
# 旧版接口用的扁平筛选键 → 新因子面板字段(保持老客户端/脚本可用)
LEGACY_SCREEN_FILTERS: dict[str, tuple[str, str]] = {
    "min_pe": ("pe_ttm", "min"), "max_pe": ("pe_ttm", "max"),
    "min_pb": ("pb", "min"), "max_pb": ("pb", "max"),
    "min_turnover": ("turnover_rate", "min"), "max_turnover": ("turnover_rate", "max"),
    "min_volume": ("volume", "min"), "max_volume": ("volume", "max"),
    "min_amount": ("amount", "min"), "max_amount": ("amount", "max"),
}


def _screen_request_filters(source: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """从 JSON 体或查询参数里取筛选条件(导出接口用 query,主接口用 body)。"""
    raw = source.get("filters")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            raw = None
    body: dict[str, Any] = {"filters": raw} if raw else {}
    for legacy_key in LEGACY_SCREEN_FILTERS:
        value = source.get(legacy_key)
        if value is not None and value != "":
            body[legacy_key] = value
    return _normalize_screen_filters(body)


def _normalize_screen_filters(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """把请求体里的筛选条件统一成 ``{字段: {"min": x, "max": y, "flag": b}}``。

    同时兼容两种写法:
        - 新版:``{"filters": {"pe_ttm": {"min": 0, "max": 20}, "ma_bull": {"flag": true}}}``
        - 旧版:``{"min_pe": 0, "max_pe": 20}``
    """
    filters: dict[str, dict[str, Any]] = {}

    raw = body.get("filters")
    if isinstance(raw, dict):
        for field, spec in raw.items():
            if isinstance(spec, dict):
                cleaned = {
                    key: value for key, value in spec.items()
                    if value is not None and value != ""
                }
                if cleaned:
                    filters[str(field)] = cleaned
            elif spec is not None and spec != "":
                filters[str(field)] = {"eq": spec}

    for legacy_key, (field, bound) in LEGACY_SCREEN_FILTERS.items():
        value = body.get(legacy_key)
        if value is None or value == "":
            continue
        filters.setdefault(field, {})[bound] = value

    return filters


def _scale_screen_filters(filters: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """把用户输入的"展示单位"换算成面板里的"存储单位"。

    例如总市值面板存的是元,界面上填的是亿元,需要 × 1e8。
    """
    meta = {field["key"]: field for field in screen_factors.filter_fields()}
    out: dict[str, dict[str, Any]] = {}
    for field, spec in filters.items():
        scale = float(meta.get(field, {}).get("scale", 1) or 1)
        if scale == 1:
            out[field] = spec
            continue
        converted = dict(spec)
        for bound in ("min", "max"):
            value = converted.get(bound)
            if value is None:
                continue
            try:
                converted[bound] = float(value) * scale
            except (TypeError, ValueError):
                continue
        out[field] = converted
    return out


def _apply_screen_extras(result: pd.DataFrame, body: dict[str, Any]) -> pd.DataFrame:
    """处理"排除 ST""行业""关键字"这类非数值筛选。"""
    exclude_st = body.get("exclude_st")
    if isinstance(exclude_st, str):
        exclude_st = exclude_st.strip().lower() not in {"", "0", "false", "no"}
    if exclude_st and "is_st" in result.columns:
        result = result[~result["is_st"].fillna(False).astype(bool)]
    industries = body.get("industries")
    if isinstance(industries, str):
        industries = [industries] if industries.strip() else []
    if industries and "industry" in result.columns:
        wanted = [str(x) for x in industries]
        result = result[result["industry"].astype("string").isin(wanted)]
    keyword = str(body.get("keyword") or "").strip()
    if keyword:
        mask = (
            result.get("name", pd.Series(index=result.index, dtype="object")).astype("string").str.contains(keyword, na=False)
            | result.index.astype("string").str.contains(keyword, na=False)
        )
        result = result[mask]
    return result


def _warm_factor_panel() -> None:
    """后台预热因子面板(启动时调用,失败不影响服务)。"""
    try:
        panel = screen_factors.get_factor_panel()
        if not panel.empty:
            print(f"  选股因子面板就绪: {len(panel)} 只 × {panel.shape[1]} 指标")
    except Exception as exc:  # noqa: BLE001
        print(f"  选股因子面板预热失败(不影响启动): {exc}")


@app.route("/api/stock/detail")
def api_stock_detail():
    """个股详情:K 线 + 全部因子快照(选股页点击个股时用)。"""
    try:
        code = str(request.args.get("code", "")).strip().zfill(6)
        if len(code) != 6 or not code.isdigit():
            return _err("无效的股票代码(需 6 位数字)", status=400)
        bars = max(30, min(_to_int(request.args.get("bars", 180), 180), 500))
        data = screen_factors.load_stock_detail(code, bars)
        if not data.get("kline"):
            return _err(f"没有 {code} 的行情数据", status=404)
        return _ok(data)
    except Exception as exc:  # noqa: BLE001
        return _err(f"stock detail failed: {exc}")


@app.route("/api/screen/meta")
def api_screen_meta():
    """选股页的元数据:分组 / 筛选字段 / 结果列 / 行业列表。"""
    try:
        panel = screen_factors.get_factor_panel()
        return _ok({
            "groups": screen_factors.FILTER_GROUPS,
            "fields": screen_factors.filter_fields(),
            "columns": screen_factors.column_meta(),
            "default_columns": screen_factors.DEFAULT_COLUMNS,
            "percentile_windows": [
                {"key": key, "label": label}
                for key, label in screen_factors.PERCENTILE_WINDOW_LABELS.items()
            ],
            "industries": screen_factors.industries(panel),
            "trade_date": str(panel["trade_date"].iloc[0]) if len(panel) and "trade_date" in panel else None,
        })
    except Exception as exc:  # noqa: BLE001
        return _err(f"screen meta failed: {exc}")


@app.route("/api/screen/export")
def api_screen_export():
    """把当前筛选结果导出成 CSV(浏览器直接下载)。

    参数与 ``/api/screen`` 一致,只是走 query string:
    ``filters=<json>`` / ``sort`` / ``ascending`` / ``columns`` / ``limit``。
    """
    try:
        source = request.args
        panel = screen_factors.get_factor_panel()
        if panel.empty:
            return _err("没有可导出的数据", status=404)

        filters = _scale_screen_filters(_screen_request_filters(source))
        result = screen_factors.apply_filters(panel, filters)
        result = _apply_screen_extras(result, dict(source))

        sort_by = source.get("sort") or "amount"
        ascending = str(source.get("ascending", "")).lower() in {"1", "true", "yes"}
        if sort_by in result.columns:
            result = result.sort_values(sort_by, ascending=ascending, na_position="last")

        raw_columns = source.get("columns") or ""
        columns = [c for c in raw_columns.split(",") if c] or screen_factors.DEFAULT_COLUMNS
        columns = [c for c in columns if c in result.columns]
        for extra in ("code", "name"):
            if extra not in columns:
                columns.insert(0, extra)

        limit = _to_int(source.get("limit", 0), 0)
        page = result.head(limit) if limit > 0 else result
        page = page.reset_index()

        buffer = io.StringIO()
        writer = csv.writer(buffer)
        meta_map = {c["key"]: c for c in screen_factors.column_meta()}
        writer.writerow([_screen_column_title(screen_factors.column_meta(), key) for key in columns])
        for record in _df_records(page[columns]):
            writer.writerow([
                _screen_export_value(key, record.get(key), meta_map.get(key, {}))
                for key in columns
            ])

        trade_date = str(panel["trade_date"].iloc[0]) if "trade_date" in panel else ""
        filename = f"选股结果_{trade_date}.csv"
        # BOM 让 Excel 直接认 UTF-8,不然中文表头会乱码
        payload = "\ufeff" + buffer.getvalue()
        return Response(
            payload,
            mimetype="text/csv",
            headers={
                "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
            },
        )
    except Exception as exc:  # noqa: BLE001
        return _err(f"screen export failed: {exc}")


def _screen_column_title(meta: list[dict[str, Any]], key: str) -> str:
    for column in meta:
        if column.get("key") == key:
            if column.get("type") in {"text", "flag"}:
                return str(column.get("label", key))
            unit = column.get("unit")
            return f"{column.get('label', key)}({unit})" if unit else str(column.get("label", key))
    return key


def _screen_export_value(key: str, value: Any, meta: dict[str, Any]) -> Any:
    """把面板里的原始值换算成表头标注的单位(与页面表格口径一致)。"""
    if value is None:
        return ""
    if key == "volume":
        return round(float(value) / 10000.0, 1)          # 手 → 万手
    if key == "amount":
        return round(float(value) / 1e8, 2)               # 元 → 亿元
    scale = float(meta.get("scale", 1) or 1)
    if scale != 1:
        return round(float(value) * scale, int(meta.get("digits", 2)))
    digits = int(meta.get("digits", 2))
    if meta.get("display") in {"percent", "number"} or meta.get("type") == "number":
        return round(float(value), digits)
    return value


@app.route("/api/screen", methods=["POST"])
def api_screen():
    """多因子选股:基本面 + 技术面筛选,返回排序后的结果。"""
    try:
        body = request.get_json(silent=True) or {}
        started = time.time()
        panel = screen_factors.get_factor_panel()
        if panel.empty:
            return _ok({
                "total_matches": 0, "results": [], "trade_date": None,
                "universe": 0, "coverage": {}, "build_seconds": 0.0,
            })

        filters = _scale_screen_filters(_normalize_screen_filters(body))
        result = screen_factors.apply_filters(panel, filters)
        result = _apply_screen_extras(result, body)

        sort_by = str(body.get("sort") or "amount")
        ascending = bool(body.get("ascending", False))
        if sort_by in result.columns:
            result = result.sort_values(sort_by, ascending=ascending, na_position="last")

        total = int(len(result))
        limit = _to_int(body.get("limit", 50), 50)
        offset = max(0, _to_int(body.get("offset", 0), 0))
        if limit > 0:
            page = result.iloc[offset:offset + limit]
        else:
            page = result.iloc[offset:]

        # code 是面板的索引,先转成普通列,后面按列裁剪才不会找不到
        page = page.reset_index()

        # 结果表只要展示需要的列,别把 50 多个因子全塞给前端
        columns = body.get("columns")
        if isinstance(columns, list) and columns:
            keep = [c for c in columns if c in page.columns]
            for extra in ("code", "name"):
                if extra not in keep:
                    keep.insert(0, extra)
            page = page[keep]

        records = _df_records(page)
        for record in records:
            record["code"] = str(record.get("code", "")).zfill(6)

        return _ok({
            "total_matches": total,
            "returned": len(records),
            "results": records,
            "trade_date": str(panel["trade_date"].iloc[0]) if "trade_date" in panel else None,
            "universe": int(len(panel)),
            "coverage": screen_factors.coverage(panel),
            "build_seconds": round(time.time() - started, 2),
        })
    except Exception as exc:  # noqa: BLE001
        return _err(f"screen failed: {exc}")


# ---------------------------------------------------------------------------
# 自选股(完全用 DB)
# ---------------------------------------------------------------------------
@app.route("/api/watchlist", methods=["GET"])
def api_watchlist_list():
    try:
        rows = db.fetch_all(
            "SELECT code, name, note, added_at FROM sina_watchlist ORDER BY added_at DESC"
        )
        return _ok({
            "count": len(rows),
            "items": [
                {"code": r["code"], "name": r["name"], "note": r["note"], "added_at": r["added_at"]}
                for r in rows
            ],
        })
    except Exception as exc:  # noqa: BLE001
        return _err(f"watchlist read failed: {exc}")


@app.route("/api/watchlist", methods=["POST"])
def api_watchlist_add():
    try:
        body = request.get_json(silent=True) or {}
        code = str(body.get("code", "")).strip().zfill(6)
        if len(code) != 6 or not code.isdigit():
            return _err("无效的股票代码(需 6 位数字)", status=400)
        name = body.get("name", "") or ""
        note = body.get("note", "") or ""
        existing = db.fetch_one("SELECT 1 FROM sina_watchlist WHERE code=?", (code,))
        if existing:
            return _err("该股票已在自选中", status=409)
        db.execute(
            "INSERT INTO sina_watchlist (code, name, note) VALUES (?, ?, ?)",
            (code, name, note),
        )
        return _ok({"code": code, "name": name, "note": note}, )
    except Exception as exc:  # noqa: BLE001
        return _err(f"watchlist add failed: {exc}")


@app.route("/api/watchlist", methods=["DELETE"])
def api_watchlist_remove():
    try:
        body = request.get_json(silent=True) or {}
        code = str(body.get("code", "")).strip().zfill(6)
        if len(code) != 6 or not code.isdigit():
            return _err("无效的股票代码", status=400)
        affected = db.execute("DELETE FROM sina_watchlist WHERE code=?", (code,))
        if affected == 0:
            return _err("未找到该股票", status=404)
        return _ok({"code": code, "removed": True})
    except Exception as exc:  # noqa: BLE001
        return _err(f"watchlist remove failed: {exc}")


# ---------------------------------------------------------------------------
# 回测
# ---------------------------------------------------------------------------
def _persist_backtest_result(
    strategy_name: str,
    params: dict[str, Any],
    start_date: str,
    end_date: str,
    initial_cash: float,
    metrics: dict[str, Any],
    equity_curve: list[dict[str, Any]],
    trades: list[dict[str, Any]],
) -> int | None:
    try:
        return db.execute(
            "INSERT INTO backtest_result ("
            "strategy_name, parameters, start_date, end_date, initial_cash,"
            "total_return, annual_return, sharpe_ratio, max_drawdown, win_rate,"
            "trade_count, benchmark_code, benchmark_return, alpha, beta,"
            "equity_curve, trades, notes"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                strategy_name,
                json.dumps(params, ensure_ascii=False),
                start_date, end_date, initial_cash,
                metrics.get("total_return"),
                metrics.get("annual_return"),
                metrics.get("sharpe_ratio"),
                metrics.get("max_drawdown"),
                metrics.get("win_rate"),
                metrics.get("trade_count"),
                metrics.get("benchmark_code"),
                metrics.get("benchmark_return"),
                metrics.get("alpha"),
                metrics.get("beta"),
                json.dumps(equity_curve, ensure_ascii=False),
                json.dumps(trades, ensure_ascii=False),
                metrics.get("notes"),
            ),
        )
    except Exception:  # noqa: BLE001
        return None


@app.route("/api/backtest", methods=["POST"])
def api_backtest():
    if not BACKTEST_READY:
        return _err(
            f"backtest module not ready: {_IMPORT_ERRORS.get('backtest', '未安装')}",
            status=501,
        )
    try:
        body = request.get_json(silent=True) or {}
        strategy = body.get("strategy") or body.get("strategy_name")
        code = body.get("code")
        if not strategy or not code:
            return _err("缺少 strategy 或 code 参数", status=400)
        code = str(code).zfill(6)
        start_date = body.get("start_date")
        end_date = body.get("end_date")
        if not start_date or not end_date:
            return _err("缺少 start_date / end_date(YYYY-MM-DD)", status=400)
        cash = float(body.get("cash", BACKTEST_DEFAULT_INITIAL_CASH))
        benchmark = body.get("benchmark", "000300")
        params = body.get("parameters", {}) or {}

        # 读行情
        stock_df = _DATA_LOADER["load_stock_daily"](code, start_date, end_date)
        if stock_df is None or stock_df.empty:
            return _err(f"未找到 {code} 在 {start_date}~{end_date} 的日线数据", status=404)

        bench_df = _DATA_LOADER["load_index_daily"](benchmark, start_date, end_date)

        strategy_cls = _STRATEGY_REGISTRY.get(strategy)
        if strategy_cls is None:
            return _err(
                f"未知策略 {strategy!r};可用: {sorted(_STRATEGY_REGISTRY.keys())}",
                status=400,
            )

        # 先实例化策略(策略类自己消化 params)
        try:
            strategy_obj = strategy_cls(**params) if params else strategy_cls()
        except Exception as exc:  # noqa: BLE001
            return _err(f"策略初始化失败: {exc}", status=400)

        engine = _BACKTEST_ENGINE(
            data=stock_df,
            initial_cash=cash,
            strategy=strategy_obj,
            benchmark=bench_df,
            commission=BACKTEST_DEFAULT_COMMISSION,
            stamp_tax=BACKTEST_DEFAULT_STAMP_TAX,
            slippage=BACKTEST_DEFAULT_SLIPPAGE,
            code=code,
        )
        result = engine.run()

        # BacktestResult 是 dataclass,统一拿属性
        metrics = getattr(result, "metrics", {}) or {}
        equity_curve_raw = getattr(result, "equity_curve", None)
        bench_curve_raw = getattr(result, "benchmark_curve", None)
        trades = getattr(result, "trades", []) or []
        # equity_curve 可能是 pd.Series,统一转成 [{date, value, benchmark?}, ...]
        if equity_curve_raw is None:
            equity_curve = []
        elif hasattr(equity_curve_raw, "to_dict"):
            ec_dict = equity_curve_raw.to_dict()
            bench_map: dict[str, float] = {}
            if bench_curve_raw is not None and hasattr(bench_curve_raw, "items"):
                bench_map = {
                    str(d): float(v)
                    for d, v in bench_curve_raw.items()
                    if pd.notna(v)
                }
            equity_curve = [
                {"date": str(d), "value": float(v), "benchmark": bench_map.get(str(d))}
                for d, v in ec_dict.items()
            ]
        else:
            equity_curve = list(equity_curve_raw) if isinstance(equity_curve_raw, list) else []
        # 兼容 old-style 返回 dict
        if isinstance(result, dict):
            metrics = result.get("metrics", metrics) or metrics
            if not equity_curve and isinstance(result.get("equity_curve"), list):
                equity_curve = result["equity_curve"]
            if not trades and isinstance(result.get("trades"), list):
                trades = result["trades"]

        # 采样 equity_curve(防止 1 万行塞前端)
        if isinstance(equity_curve, list) and len(equity_curve) > 500:
            step = max(1, len(equity_curve) // 500)
            equity_curve = equity_curve[::step]

        out_metrics = {
            "total_return": _safe_float(metrics.get("total_return")),
            "annual_return": _safe_float(metrics.get("annual_return")),
            "sharpe_ratio": _safe_float(metrics.get("sharpe_ratio")),
            "max_drawdown": _safe_float(metrics.get("max_drawdown")),
            "win_rate": _safe_float(metrics.get("win_rate")),
            "trade_count": int(metrics.get("trade_count", 0) or 0),
            "benchmark_code": benchmark,
            "benchmark_return": _safe_float(metrics.get("benchmark_return")),
            "alpha": _safe_float(metrics.get("alpha")),
            "beta": _safe_float(metrics.get("beta")),
        }
        for k in ("total_return", "annual_return", "max_drawdown", "win_rate", "benchmark_return"):
            if out_metrics[k] is not None:
                out_metrics[k] = round(out_metrics[k], 4)
        for k in ("sharpe_ratio", "alpha", "beta"):
            if out_metrics[k] is not None:
                out_metrics[k] = round(out_metrics[k], 4)

        # 持久化
        persist_id = _persist_backtest_result(
            strategy_name=strategy,
            params={"code": code, **params},
            start_date=start_date, end_date=end_date,
            initial_cash=cash,
            metrics=out_metrics,
            equity_curve=equity_curve if isinstance(equity_curve, list) else [],
            trades=trades if isinstance(trades, list) else [],
        )

        return _ok({
            "metrics": out_metrics,
            "equity_curve": equity_curve,
            "trades": trades[:200] if isinstance(trades, list) else [],
            "trade_count_total": len(trades) if isinstance(trades, list) else 0,
            "persist_id": persist_id,
            "strategy": strategy,
            "code": code,
            "start_date": start_date,
            "end_date": end_date,
        })
    except Exception as exc:  # noqa: BLE001
        return _err(f"backtest failed: {exc}")


# ---------------------------------------------------------------------------
# 组合优化(用真实收益,不再 random)
# ---------------------------------------------------------------------------
def _load_returns_matrix(codes: list[str], lookback_days: int = 252) -> tuple[pd.DataFrame, list[str]]:
    """读最近 lookback_days 的 close,转成收益率矩阵(行=日期,列=code)。"""
    if not codes:
        return pd.DataFrame(), []
    placeholders = ",".join("?" * len(codes))
    # 取 lookback_days + 5 天的数据
    rows = db.fetch_all(
        f"SELECT code, date, close FROM stock_daily "
        f"WHERE code IN ({placeholders}) "
        f"ORDER BY date DESC LIMIT ?",
        (*codes, (lookback_days + 5) * len(codes) + 100),
    )
    df = _rows_to_df(rows)
    if df.empty:
        return pd.DataFrame(), []
    df["close"] = pd.to_numeric(df["close"], errors="coerce")
    pivot = df.pivot_table(index="date", columns="code", values="close").sort_index()
    pivot = pivot.tail(lookback_days + 1)  # 留一行算 pct_change
    rets = pivot.pct_change().dropna(how="all")
    rets = rets.dropna(axis=1, how="any")  # 只要完整的
    return rets, list(rets.columns)


@app.route("/api/portfolio/optimize", methods=["POST"])
def api_portfolio_optimize():
    try:
        body = request.get_json(silent=True) or {}
        stocks = body.get("stocks")
        if not stocks:
            return _err("缺少 stocks(每项含 code 与 weight)", status=400)
        lookback = int(body.get("lookback_days", 252))
        codes: list[str] = []
        weights: list[float] = []
        for s in stocks:
            c = str(s.get("code", "")).zfill(6)
            if len(c) == 6 and c.isdigit():
                codes.append(c)
                weights.append(float(s.get("weight", 0.0)))
        if not codes:
            return _err("stocks 全部无效", status=400)
        # 归一化权重
        w_sum = sum(weights) or 1.0
        weights_arr = np.array([w / w_sum for w in weights], dtype=float)

        rets, valid_codes = _load_returns_matrix(codes, lookback_days=lookback)
        if rets.empty or not valid_codes:
            return _err("所选股票在回看窗口内无完整收益数据", status=404)
        # 对齐 weights
        idx_map = {c: i for i, c in enumerate(codes)}
        w_aligned = np.array([weights_arr[idx_map[c]] for c in valid_codes])
        w_aligned = w_aligned / w_aligned.sum()

        rets = rets[valid_codes]
        mean_daily = rets.mean()
        cov_daily = rets.cov()
        ann_factor = 252

        port_mean_daily = float(np.dot(w_aligned, mean_daily.values))
        port_var_daily = float(w_aligned @ cov_daily.values @ w_aligned)
        port_vol_annual = float(math.sqrt(max(port_var_daily, 0)) * math.sqrt(ann_factor))
        port_return_annual = port_mean_daily * ann_factor
        sharpe = (port_return_annual / port_vol_annual) if port_vol_annual > 0 else 0.0

        # 最大回撤
        port_daily = rets.values @ w_aligned
        cum = np.cumprod(1 + port_daily)
        running_max = np.maximum.accumulate(cum)
        drawdown = (cum - running_max) / running_max
        max_dd = float(drawdown.min() * 100) if len(drawdown) else 0.0

        # 各持仓贡献
        per_ann_return = (mean_daily * ann_factor)
        per_ann_vol = np.sqrt(np.diag(cov_daily.values) * ann_factor)
        holdings = []
        for i, c in enumerate(valid_codes):
            holdings.append({
                "code": c,
                "weight": round(float(w_aligned[i]), 4),
                "annual_return": round(float(per_ann_return.iloc[i]) * 100, 2),
                "volatility": round(float(per_ann_vol[i]) * 100, 2),
                "contribution": round(
                    float(w_aligned[i] * per_ann_return.iloc[i])
                    / port_return_annual * 100, 2
                ) if port_return_annual else 0.0,
            })

        # equity 曲线(采样)
        step = max(1, len(cum) // 200)
        chart = []
        for i in range(0, len(cum), step):
            chart.append({
                "date": str(rets.index[i]),
                "value": round(float(cum[i] - 1) * 100, 2),
            })

        return _ok({
            "portfolio_return": round(port_return_annual * 100, 2),
            "portfolio_volatility": round(port_vol_annual * 100, 2),
            "sharpe_ratio": round(sharpe, 2),
            "max_drawdown": round(max_dd, 2),
            "lookback_days": len(rets),
            "holdings": holdings,
            "chart_data": chart,
        })
    except Exception as exc:  # noqa: BLE001
        return _err(f"portfolio optimize failed: {exc}")


# ---------------------------------------------------------------------------
# 风险指标(用真实收益)
# ---------------------------------------------------------------------------
def _load_returns_for_codes(codes: list[str], start_date: str, end_date: str) -> pd.Series:
    if not codes:
        return pd.Series(dtype=float)
    placeholders = ",".join("?" * len(codes))
    rows = db.fetch_all(
        f"SELECT code, date, close FROM stock_daily "
        f"WHERE code IN ({placeholders}) AND date BETWEEN ? AND ? "
        f"ORDER BY date",
        (*codes, start_date, end_date),
    )
    df = _rows_to_df(rows)
    if df.empty:
        return pd.Series(dtype=float)
    df["close"] = pd.to_numeric(df["close"], errors="coerce")
    # 等权组合
    pivot = df.pivot_table(index="date", columns="code", values="close").sort_index()
    pivot = pivot.ffill().dropna(how="all")
    rets = pivot.pct_change().dropna(how="all")
    if rets.empty:
        return pd.Series(dtype=float)
    return rets.mean(axis=1)


@app.route("/api/risk/metrics", methods=["POST"])
def api_risk_metrics():
    try:
        body = request.get_json(silent=True) or {}
        codes = body.get("codes")
        if not codes:
            # 默认拿自选股
            rows = db.fetch_all("SELECT code FROM sina_watchlist")
            codes = [r["code"] for r in rows]
        if not codes:
            return _err("缺少 codes(自选股也为空)", status=400)
        end_date = body.get("end_date", date.today().isoformat())
        lookback = int(body.get("lookback_days", 252))
        end_dt = datetime.strptime(end_date, "%Y-%m-%d").date()
        start_dt = end_dt - timedelta(days=int(lookback * 1.6))
        start_date = start_dt.isoformat()

        rets = _load_returns_for_codes(
            [str(c).zfill(6) for c in codes], start_date, end_date
        )
        if rets.empty or len(rets) < 20:
            return _err("收益数据不足(需要 ≥ 20 个交易日)", status=404)

        var_95 = float(np.percentile(rets, 5))
        var_99 = float(np.percentile(rets, 1))
        cvar_95 = float(rets[rets <= var_95].mean()) if (rets <= var_95).any() else var_95

        cum = np.cumprod(1 + rets.values)
        running_max = np.maximum.accumulate(cum)
        drawdown = (cum - running_max) / running_max
        max_dd = float(drawdown.min() * 100)

        ann_vol = float(rets.std() * math.sqrt(252) * 100)
        skewness = float(pd.Series(rets).skew())
        kurtosis = float(pd.Series(rets).kurtosis())

        win_window = min(20, max(5, len(rets) // 10))
        rolling_vol = pd.Series(rets).rolling(win_window).std() * math.sqrt(252) * 100
        step = max(1, len(rolling_vol) // 200)
        chart = []
        for i in range(0, len(rolling_vol), step):
            v = rolling_vol.iloc[i]
            chart.append({
                "date": str(rets.index[i]),
                "value": round(float(v), 2) if pd.notna(v) else None,
            })

        return _ok({
            "var_95": round(var_95 * 100, 4),
            "var_99": round(var_99 * 100, 4),
            "cvar_95": round(cvar_95 * 100, 4),
            "max_drawdown": round(max_dd, 2),
            "annual_volatility": round(ann_vol, 2),
            "skewness": round(skewness, 4),
            "kurtosis": round(kurtosis, 4),
            "sample_size": int(len(rets)),
            "codes": codes,
            "start_date": start_date,
            "end_date": end_date,
            "chart_data": chart,
        })
    except Exception as exc:  # noqa: BLE001
        return _err(f"risk metrics failed: {exc}")


# ---------------------------------------------------------------------------
# 行业指数(申万一级 / 二级)
# ---------------------------------------------------------------------------
# 口径:
#   * 行业分类 = 申万(SWS),一级 31 个 / 二级 124 个;
#   * 估值分位 = 当前值在【窗口内历史序列】中的分位(0-100,越小越便宜);
#   * PE/PB = 整体法(Σ总市值 / Σ(总市值/指标)),与指数公司口径一致;
#   * 涨跌 = 申万行业指数涨跌幅(industry_index_daily);
#   * 历史回溯使用**当前成分股**,存在当期成分股偏差,页面已标注。
INDUSTRY_WINDOWS: dict[str, int] = {"1y": 1, "3y": 3, "5y": 5, "all": 0}
INDUSTRY_WINDOW_LABELS: dict[str, str] = {
    "1y": "近 1 年", "3y": "近 3 年", "5y": "近 5 年", "all": "全部历史",
}
# 行业指数涨跌幅的观察区间(交易日)
INDUSTRY_RETURN_WINDOWS: tuple[int, ...] = (1, 5, 20, 60, 250)

# 行业列表每次请求要扫 3 年估值 + 90 天行情,约 2~4 秒;
# 这里做 60 秒的进程内缓存,前端切层级/窗口时体感更快。
_INDUSTRY_CACHE: dict[str, tuple[float, Any]] = {}
_INDUSTRY_CACHE_TTL = 60.0


def _industry_window_start(window: str) -> str | None:
    """估值分位窗口的起始日期;None = 全部历史。"""
    years = INDUSTRY_WINDOWS.get(window, 3)
    if not years:
        return None
    return (date.today() - timedelta(days=365 * years + 15)).strftime("%Y-%m-%d")


def _pct_rank(series: np.ndarray, value: Any) -> float | None:
    """当前值在历史序列中的分位(0-100);value 无效时返回 None。"""
    if value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(v):
        return None
    arr = np.asarray(series, dtype=float)
    arr = arr[np.isfinite(arr)]
    if arr.size == 0:
        return None
    return round(float((arr < v).sum()) / arr.size * 100, 1)


def _percentile_by_group(
    df: pd.DataFrame,
    code_col: str,
    value_col: str,
    date_col: str = "date",
) -> dict[str, float]:
    """按 code 分组算"最新值在自身历史中的分位"(0-100)。

    实现:把每组的最新值广播到组内每一行,统计小于该值的比例。
    """
    if df.empty or code_col not in df.columns or value_col not in df.columns:
        return {}
    work = df[[code_col, value_col, date_col]].copy()
    work[value_col] = pd.to_numeric(work[value_col], errors="coerce")
    work = work.sort_values([code_col, date_col])
    last = work.groupby(code_col)[value_col].transform("last")
    below = (work[value_col] < last).astype(float).where(work[value_col].notna())
    grp = work.groupby(code_col)
    pct = (below.groupby(work[code_col]).mean() * 100).round(1)
    return {str(k): float(v) for k, v in pct.items() if np.isfinite(v)}


def _industry_index_returns(codes: list[str], lookback_days: int = 600) -> dict[str, dict[str, Any]]:
    """行业指数涨跌幅:近 1 / 5 / 20 / 60 / 250 日 + 年初至今 + 最新点位。"""
    if not codes:
        return {}
    start = (date.today() - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    placeholders = ",".join("?" for _ in codes)
    sql = (
        f"SELECT code, date, close FROM industry_index_daily "
        f"WHERE code IN ({placeholders}) AND date >= ? ORDER BY code, date"
    )
    with db.get_connection() as conn:
        df = pd.read_sql_query(sql, conn, params=[*codes, start])
    if df.empty:
        return {}
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df["close"] = pd.to_numeric(df["close"], errors="coerce")
    df = df.dropna(subset=["close"]).sort_values(["code", "date"])

    out: dict[str, dict[str, Any]] = {}
    for code, grp in df.groupby("code"):
        closes = grp["close"].to_numpy(dtype=float)
        dates = grp["date"].to_numpy()
        if closes.size == 0:
            continue
        last = float(closes[-1])
        last_ts = pd.Timestamp(dates[-1])
        item: dict[str, Any] = {"close": round(last, 2), "date": last_ts.strftime("%Y-%m-%d")}
        for n in INDUSTRY_RETURN_WINDOWS:
            if closes.size > n and closes[-1 - n]:
                item[f"chg_{n}d"] = round((last / closes[-1 - n] - 1) * 100, 2)
            else:
                item[f"chg_{n}d"] = None
        # 年初至今:取上一年最后一个交易日的收盘
        year_start = pd.Timestamp(year=last_ts.year, month=1, day=1)
        prev_year = grp[grp["date"] < year_start]
        if len(prev_year):
            base = float(prev_year["close"].iloc[-1])
            item["chg_ytd"] = round((last / base - 1) * 100, 2) if base else None
        else:
            item["chg_ytd"] = None
        out[str(code)] = item
    return out


def _industry_activity(
    codes: list[str],
    level: int,
    lookback_days: int = 90,
) -> tuple[dict[str, dict[str, Any]], str | None]:
    """行业成交活跃度。

    本地 ``stock_daily_basic`` 没有换手率(东财快照接口不返回),``stock_daily.amount``
    也全空(新浪 K 线不带成交额),所以这里用 ``close * volume`` 估算成交额:

        换手率≈ = 行业成交额 / 行业总市值(比真实换手率略高,趋势一致)
        量能比 = 最新交易日成交额 / 近 20 日平均成交额

    返回 (按行业的活跃度字典, 最新行情日期)。
    """
    if not codes:
        return {}, None
    start = (date.today() - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    with db.get_connection() as conn:
        px = pd.read_sql_query(
            "SELECT code, date, close, volume FROM stock_daily WHERE date >= ?",
            conn, params=[start],
        )
        mapping = pd.read_sql_query(
            "SELECT c.stock_code AS code, c.industry_code AS ic FROM industry_constituent c "
            "JOIN industry_info i ON i.code = c.industry_code WHERE i.level = ?",
            conn, params=[level],
        )
    if px.empty or mapping.empty:
        return {}, None

    px["date"] = px["date"].astype(str)
    px["close"] = pd.to_numeric(px["close"], errors="coerce")
    px["volume"] = pd.to_numeric(px["volume"], errors="coerce")
    px["amount"] = px["close"] * px["volume"]
    px = px.dropna(subset=["amount"])
    if px.empty:
        return {}, None

    price_date = px["date"].max()
    latest = px[px["date"] == price_date].set_index("code")["amount"]
    ma = (
        px[px["date"] <= price_date]
        .sort_values(["code", "date"])
        .groupby("code")["amount"]
        .rolling(20).mean()
        .reset_index(level=0)
        .groupby("code")["amount"].last()
    )
    market_amount = float(latest.sum()) if len(latest) else 0.0

    per_code = pd.DataFrame({
        "amount": latest,
        "ma20": ma.reindex(latest.index),
    })
    joined = mapping.merge(per_code, left_on="code", right_index=True, how="left")
    joined["amount"] = joined["amount"].fillna(0.0)
    joined["ma20"] = joined["ma20"].fillna(0.0)
    grouped = joined.groupby("ic").agg(
        amount=("amount", "sum"),
        ma20=("ma20", "sum"),
        members=("code", "count"),
    )
    out: dict[str, dict[str, Any]] = {}
    for ic, row in grouped.iterrows():
        amount = float(row["amount"] or 0.0)
        out[str(ic)] = {
            "amount": round(amount, 2),
            "amount_share": round(amount / market_amount * 100, 3) if market_amount else None,
            "activity_ratio": round(amount / float(row["ma20"]) * 100, 1) if float(row["ma20"] or 0) else None,
        }
    return out, price_date


def _industry_turnover_proxy(amount: float | None, total_mv: float | None) -> float | None:
    """换手率估算 = 成交额 / 总市值。"""
    if not amount or not total_mv:
        return None
    return round(amount / total_mv * 100, 3)


@app.route("/api/industry/list")
def api_industry_list():
    """行业列表:估值分位 + 平均指标 + 涨跌幅。"""
    try:
        level = int(request.args.get("level", 1))
        window = request.args.get("window", "3y")
        sort_key = request.args.get("sort", "pe_pct")
        order = request.args.get("order", "desc")
        keyword = (request.args.get("keyword") or "").strip()

        cache_key = f"{level}|{window}"
        hit = _INDUSTRY_CACHE.get(cache_key)
        if hit and (time.time() - hit[0]) < _INDUSTRY_CACHE_TTL:
            result = hit[1]
        else:
            result = _industry_base_data(level, window)

        industries = [
            it for it in result["industries"]
            if not keyword or keyword.lower() in it["name"].lower() or keyword.lower() in it["code"]
        ]
        industries = _sort_industries(industries, sort_key, order)
        return _ok({
            "industries": industries,
            "meta": {
                "level": level,
                "window": window,
                "window_label": INDUSTRY_WINDOW_LABELS.get(window, window),
                "valuation_date": result.get("valuation_date"),
                "price_date": result.get("price_date"),
                "data_start": result.get("data_start"),
                "count": len(industries),
                "market": result.get("market") or {},
            },
        })
    except Exception as exc:  # noqa: BLE001
        return _err(f"industry list failed: {exc}")


def _sort_industries(
    industries: list[dict[str, Any]],
    sort_key: str,
    order: str,
) -> list[dict[str, Any]]:
    if not sort_key or not industries:
        return industries

    def _key(it: dict[str, Any]):
        v = it.get(sort_key)
        return (v is None, v if v is not None else 0)

    return sorted(industries, key=_key, reverse=(order != "asc"))


def _industry_base_data(level: int, window: str) -> dict[str, Any]:
    """加载行业估值序列 / 指数涨跌幅 / 成交活跃度(较重,带 60 秒缓存)。"""
    cache_key = f"{level}|{window}"
    hit = _INDUSTRY_CACHE.get(cache_key)
    if hit and (time.time() - hit[0]) < _INDUSTRY_CACHE_TTL:
        return hit[1]

    def _impl():
        info_rows = db.fetch_all(
            "SELECT code, name, level, parent_code, stock_count, static_pe, ttm_pe, pb, "
            "dividend_yield FROM industry_info WHERE level = ? ORDER BY code",
            (level,),
        )
        if not info_rows:
            return {
                "industries": [],
                "valuation_date": None,
                "price_date": None,
                "data_start": None,
            }

        codes = [r["code"] for r in info_rows]
        name_map = {r["code"]: r["name"] for r in info_rows}
        parent_map = {
            r["code"]: r["parent_code"] for r in info_rows if r["parent_code"]
        }
        parent_names = {
            r["code"]: r["name"] for r in db.fetch_all(
                "SELECT code, name FROM industry_info WHERE level = 1"
            )
        }

        start = _industry_window_start(window)
        placeholders = ",".join("?" for _ in codes)
        params: list[Any] = list(codes)
        sql = (
            f"SELECT industry_code, date, pe_weighted, pe_avg, pb_weighted, pb_avg, "
            f"ps_avg, turnover_rate, total_mv, earnings_sum, book_sum, sales_sum, "
            f"up_count, stock_count FROM industry_valuation_daily "
            f"WHERE industry_code IN ({placeholders})"
        )
        if start:
            sql += " AND date >= ?"
            params.append(start)
        with db.get_connection() as conn:
            val_df = pd.read_sql_query(sql, conn, params=params)

        index_returns = _industry_index_returns(codes)
        activity, price_date = _industry_activity(codes, level)

        industries: list[dict[str, Any]] = []
        latest_date = None
        data_start = None
        for code in codes:
            if val_df.empty:
                break
            sub = val_df[val_df["industry_code"] == code].sort_values("date")
            if sub.empty:
                continue
            latest = sub.iloc[-1]
            latest_date = latest_date or str(latest["date"])
            data_start = data_start or str(sub.iloc[0]["date"])
            pe = _safe_float(latest.get("pe_weighted"))
            pb = _safe_float(latest.get("pb_weighted"))
            ps = _safe_float(latest.get("ps_avg"))
            ret = index_returns.get(code, {})
            # 上涨家数来自行情表(比估值表晚一天),单独取"最后一条有值"的记录
            up_row = sub[sub["up_count"].notna()]
            up_row = up_row.iloc[-1] if len(up_row) else None
            up_count = _to_int(up_row.get("up_count")) if up_row is not None else 0
            stock_count = _to_int(latest.get("stock_count"))
            act = activity.get(code, {})
            industries.append({
                "code": code,
                "name": name_map.get(code, code),
                "level": level,
                "parent_name": parent_names.get(parent_map.get(code), ""),
                "pe": pe,
                "pe_pct": _pct_rank(sub["pe_weighted"].to_numpy(dtype=float), pe),
                "pe_avg": _safe_float(latest.get("pe_avg")),
                "pb": pb,
                "pb_pct": _pct_rank(sub["pb_weighted"].to_numpy(dtype=float), pb),
                "pb_avg": _safe_float(latest.get("pb_avg")),
                "ps": ps,
                "ps_pct": _pct_rank(sub["ps_avg"].to_numpy(dtype=float), ps),
                "turnover_rate": _industry_turnover_proxy(act.get("amount"), latest.get("total_mv")),
                "amount": act.get("amount"),
                "amount_share": act.get("amount_share"),
                "activity_ratio": act.get("activity_ratio"),
                "total_mv": _safe_float(latest.get("total_mv")),
                "up_ratio": round(up_count / stock_count * 100, 1) if stock_count else None,
                "stock_count": stock_count,
                "dividend_yield": next(
                    (r["dividend_yield"] for r in info_rows if r["code"] == code), None
                ),
                "chg_1d": ret.get("chg_1d"),
                "chg_5d": ret.get("chg_5d"),
                "chg_20d": ret.get("chg_20d"),
                "chg_60d": ret.get("chg_60d"),
                "chg_250d": ret.get("chg_250d"),
                "chg_ytd": ret.get("chg_ytd"),
                "index_close": ret.get("close"),
            })

        payload = {
            "industries": industries,
            "valuation_date": latest_date,
            "price_date": price_date,
            "data_start": data_start,
            "market": _market_valuation(level, window),
        }
        _INDUSTRY_CACHE[cache_key] = (time.time(), payload)
        return payload

    return _impl()


def _market_valuation(level: int, window: str) -> dict[str, Any]:
    """全市场估值(用一级行业聚合,避免二级重复计数)及其历史分位。"""
    start = _industry_window_start(window)
    sql = (
        "SELECT date, SUM(total_mv) AS mv, SUM(earnings_sum) AS earnings, "
        "SUM(book_sum) AS book, SUM(sales_sum) AS sales "
        "FROM industry_valuation_daily v "
        "JOIN industry_info i ON i.code = v.industry_code AND i.level = 1 "
    )
    params: list[Any] = []
    if start:
        sql += "WHERE v.date >= ? "
        params.append(start)
    sql += "GROUP BY v.date ORDER BY v.date"
    with db.get_connection() as conn:
        df = pd.read_sql_query(sql, conn, params=params)
    if df.empty:
        return {}
    mv = pd.to_numeric(df["mv"], errors="coerce")
    earnings = pd.to_numeric(df["earnings"], errors="coerce")
    book = pd.to_numeric(df["book"], errors="coerce")
    sales = pd.to_numeric(df["sales"], errors="coerce")
    pe = (mv / earnings).replace([np.inf, -np.inf], np.nan)
    pb = (mv / book).replace([np.inf, -np.inf], np.nan)
    ps = (mv / sales).replace([np.inf, -np.inf], np.nan)
    last_pe = _safe_float(pe.iloc[-1]) if len(pe) else None
    last_pb = _safe_float(pb.iloc[-1]) if len(pb) else None
    return {
        "date": str(df["date"].iloc[-1])[:10],
        "pe": last_pe,
        "pe_pct": _pct_rank(pe.to_numpy(dtype=float), last_pe),
        "pb": last_pb,
        "pb_pct": _pct_rank(pb.to_numpy(dtype=float), last_pb),
        "ps": _safe_float(ps.iloc[-1]) if len(ps) else None,
        "total_mv": _safe_float(mv.iloc[-1]) if len(mv) else None,
    }


@app.route("/api/industry/detail")
def api_industry_detail():
    """单行业详情:指标 + 估值历史 + 指数走势 + 成分股(含个股估值分位)。"""
    try:
        code = (request.args.get("code") or "").strip()
        window = request.args.get("window", "3y")
        if not code:
            return _err("缺少 code 参数", status=400)

        info = db.fetch_one(
            "SELECT code, name, level, parent_code, stock_count, static_pe, ttm_pe, pb, "
            "dividend_yield FROM industry_info WHERE code = ?",
            (code,),
        )
        if info is None:
            return _err(f"行业 {code} 不存在", status=404)
        parent_name = ""
        if info["parent_code"]:
            prow = db.fetch_one("SELECT name FROM industry_info WHERE code = ?", (info["parent_code"],))
            parent_name = prow["name"] if prow else ""

        start = _industry_window_start(window)
        sql = (
            "SELECT date, pe_weighted, pe_avg, pb_weighted, pb_avg, ps_avg, turnover_rate, "
            "total_mv, up_count, stock_count FROM industry_valuation_daily "
            "WHERE industry_code = ?"
        )
        params: list[Any] = [code]
        if start:
            sql += " AND date >= ?"
            params.append(start)
        sql += " ORDER BY date"
        with db.get_connection() as conn:
            val_df = pd.read_sql_query(sql, conn, params=params)

        metrics: dict[str, Any] = {}
        series: list[dict[str, Any]] = []
        bands: dict[str, Any] = {}
        if not val_df.empty:
            latest = val_df.iloc[-1]
            pe = _safe_float(latest.get("pe_weighted"))
            pb = _safe_float(latest.get("pb_weighted"))
            ps = _safe_float(latest.get("ps_avg"))
            stock_count = _to_int(latest.get("stock_count"))
            up_row = val_df[val_df["up_count"].notna()]
            up_row = up_row.iloc[-1] if len(up_row) else None
            up_count = _to_int(up_row.get("up_count")) if up_row is not None else 0
            act, act_date = _industry_activity([code], info["level"])
            act = act.get(code, {})
            metrics = {
                "date": str(latest["date"])[:10],
                "pe": pe,
                "pe_pct": _pct_rank(val_df["pe_weighted"].to_numpy(dtype=float), pe),
                "pe_avg": _safe_float(latest.get("pe_avg")),
                "pb": pb,
                "pb_pct": _pct_rank(val_df["pb_weighted"].to_numpy(dtype=float), pb),
                "pb_avg": _safe_float(latest.get("pb_avg")),
                "ps": ps,
                "ps_pct": _pct_rank(val_df["ps_avg"].to_numpy(dtype=float), ps),
                "turnover_rate": _industry_turnover_proxy(act.get("amount"), latest.get("total_mv")),
                "amount": act.get("amount"),
                "amount_share": act.get("amount_share"),
                "activity_ratio": act.get("activity_ratio"),
                "price_date": act_date,
                "total_mv": _safe_float(latest.get("total_mv")),
                "up_ratio": round(up_count / stock_count * 100, 1) if stock_count else None,
                "stock_count": stock_count,
            }
            for metric_key, col in (
                ("pe", "pe_weighted"), ("pb", "pb_weighted"), ("ps", "ps_avg"),
            ):
                arr = pd.to_numeric(val_df[col], errors="coerce").to_numpy(dtype=float)
                arr = arr[np.isfinite(arr)]
                if arr.size == 0:
                    continue
                bands[metric_key] = {
                    "min": round(float(arr.min()), 2),
                    "p25": round(float(np.percentile(arr, 25)), 2),
                    "median": round(float(np.percentile(arr, 50)), 2),
                    "p75": round(float(np.percentile(arr, 75)), 2),
                    "max": round(float(arr.max()), 2),
                    "avg": round(float(arr.mean()), 2),
                    "current": _safe_float(latest.get(col)),
                }
            step = max(1, len(val_df) // 260)
            for _, r in val_df.iloc[::step].iterrows():
                series.append({
                    "date": str(r["date"])[:10],
                    "pe": _safe_float(r.get("pe_weighted")),
                    "pb": _safe_float(r.get("pb_weighted")),
                    "ps": _safe_float(r.get("ps_avg")),
                })

        index_series = db.fetch_all(
            "SELECT date, close FROM industry_index_daily WHERE code = ? ORDER BY date DESC LIMIT 260",
            (code,),
        )
        index_points = [
            {"date": str(r["date"])[:10], "value": _safe_float(r["close"])}
            for r in reversed(index_series)
        ]
        index_returns = _industry_index_returns([code]).get(code, {})

        stocks = _industry_stocks(code, window)

        return _ok({
            "info": {
                "code": info["code"],
                "name": info["name"],
                "level": info["level"],
                "parent_code": info["parent_code"],
                "parent_name": parent_name,
                "dividend_yield": info["dividend_yield"],
                "static_pe": info["static_pe"],
                "ttm_pe": info["ttm_pe"],
                "pb_snapshot": info["pb"],
                "constituent_count": info["stock_count"],
            },
            "metrics": metrics,
            "bands": bands,
            "series": series,
            "index_series": index_points,
            "index": index_returns,
            "stocks": stocks,
            "meta": {"window": window, "window_label": INDUSTRY_WINDOW_LABELS.get(window, window)},
        })
    except Exception as exc:  # noqa: BLE001
        return _err(f"industry detail failed: {exc}")


def _industry_stocks(industry_code: str, window: str) -> list[dict[str, Any]]:
    """行业成分股:行情 + 估值 + 个股自身的历史估值分位。"""
    cons_rows = db.fetch_all(
        "SELECT stock_code, stock_name, weight FROM industry_constituent "
        "WHERE industry_code = ?",
        (industry_code,),
    )
    if not cons_rows:
        return []
    codes = [r["stock_code"] for r in cons_rows]
    weight_map = {r["stock_code"]: r["weight"] for r in cons_rows}
    name_map = {r["stock_code"]: r["stock_name"] for r in cons_rows}

    placeholders = ",".join("?" for _ in codes)
    latest_two = _latest_two_dates("stock_daily")
    today = latest_two[0] if latest_two else ""
    prev = latest_two[1] if len(latest_two) > 1 else today

    with db.get_connection() as conn:
        price_df = pd.read_sql_query(
            f"SELECT code, date, close, volume, amount FROM stock_daily "
            f"WHERE code IN ({placeholders}) AND date IN (?, ?)",
            conn, params=[*codes, today, prev],
        )
        # 个股估值全历史(既取最新快照,也用来算个股自身的历史分位)
        val_df = pd.read_sql_query(
            f"SELECT code, date, pe_ttm, pb, ps_ttm, turnover_rate, total_mv "
            f"FROM stock_daily_basic WHERE code IN ({placeholders})",
            conn, params=list(codes),
        )

    pe_pct = _percentile_by_group(val_df, "code", "pe_ttm")
    pb_pct = _percentile_by_group(val_df, "code", "pb")

    basic_map: dict[str, Any] = {}
    if not val_df.empty:
        val_df = val_df.sort_values(["code", "date"])
        for code, grp in val_df.groupby("code"):
            basic_map[str(code)] = grp.iloc[-1]

    if not price_df.empty:
        price_df = price_df.sort_values(["code", "date"])
        price_df["change_pct"] = price_df.groupby("code")["close"].pct_change() * 100
        latest_price = price_df[price_df["date"] == today] if today else price_df
        if latest_price.empty:
            latest_price = price_df.groupby("code").tail(1)
    else:
        latest_price = pd.DataFrame(columns=["code", "close", "change_pct", "volume", "amount"])

    out: list[dict[str, Any]] = []
    for code in codes:
        prow = latest_price[latest_price["code"] == code]
        prow = prow.iloc[0] if len(prow) else None
        brow = basic_map.get(code)
        price = _safe_float(prow.get("close")) if prow is not None else None
        volume = _safe_float(prow.get("volume")) if prow is not None else None
        # stock_daily.amount 全空(新浪 K 线不带成交额),用 close*volume 估算
        amount = round(price * volume, 2) if (price and volume) else None
        mv = _safe_float(brow.get("total_mv")) if brow is not None else None
        out.append({
            "code": code,
            "name": name_map.get(code) or code,
            "price": price,
            "change_pct": _safe_float(prow.get("change_pct")) if prow is not None else None,
            "volume": volume,
            "amount": amount,
            "pe": _safe_float(brow.get("pe_ttm")) if brow is not None else None,
            "pb": _safe_float(brow.get("pb")) if brow is not None else None,
            "ps": _safe_float(brow.get("ps_ttm")) if brow is not None else None,
            "turnover_rate": _industry_turnover_proxy(amount, mv),
            "total_mv": mv,
            "pe_pct": pe_pct.get(code),
            "pb_pct": pb_pct.get(code),
            "weight": _safe_float(weight_map.get(code)),
        })

    out.sort(key=lambda x: (x["total_mv"] is None, -(x["total_mv"] or 0)))
    return out


# ---------------------------------------------------------------------------
# 同步触发
# ---------------------------------------------------------------------------
# 界面上「数据更新」面板的文案与耗时预估(不是硬约束,只是给人看的)
SYNC_TASK_META: dict[str, dict[str, Any]] = {
    "basic": {
        "name": "股票基础信息",
        "desc": "全市场代码 / 名称 / 交易所 / 上市日期",
        "cost": "约 1 分钟",
    },
    "calendar": {
        "name": "交易日历",
        "desc": "拉取交易日清单(回测/统计的分母)",
        "cost": "约 10 秒",
    },
    "daily": {
        "name": "日线行情",
        "desc": "全市场前复权日线,增量:只补最近缺失的交易日",
        "cost": "约 10-20 分钟",
    },
    "daily_basic": {
        "name": "每日估值快照",
        "desc": "全市场 PE / PB / 总市值 / 换手率(当日快照)",
        "cost": "约 1-3 分钟",
    },
    "valuation": {
        "name": "历史估值(日频)",
        "desc": "补 PE_TTM / PB / 总市值的日频历史;估值分位与 Value 回测的原料",
        "cost": "约 20-25 分钟",
        "args": [
            {"flag": "--period", "type": "choice",
             "choices": ["近一年", "近三年", "近五年", "近十年", "全部"],
             "placeholder": "近三年"},
        ],
    },
    "index": {
        "name": "指数日线",
        "desc": "沪深300 / 中证500 / 中证1000 / 上证50 等关键指数",
        "cost": "约 1 分钟",
    },
    "industry": {
        "name": "行业(申万)",
        "desc": "一级 31 / 二级 124 行业清单 + 成分股 + 指数日线,并聚合行业日频估值",
        "cost": "约 4 分钟",
        "args": [
            {"flag": "--levels", "type": "choice", "choices": ["1", "2", "1,2"],
             "placeholder": "1,2"},
        ],
    },
    "margin": {
        "name": "融资融券概况",
        "desc": "全市场两融余额与投资者结构(一次拉全量历史)",
        "cost": "约 5 秒",
    },
    "breadth": {
        "name": "市场宽度 / 情绪",
        "desc": "涨跌家数、涨跌停家数等宽度指标(纯本地计算,不联网)",
        "cost": "约 60 秒",
    },
    "financial": {
        "name": "财务摘要",
        "desc": "逐只拉取财报指标(很慢,先用 --limit 试跑)",
        "cost": "很慢",
        "args": [
            {"flag": "--limit", "type": "int", "placeholder": "如 50"},
        ],
    },
    "performance": {
        "name": "业绩报表(全市场)",
        "desc": "按报告期整批拉全市场 ROE / 营收净利增速 / 毛利率(选股页财报指标来源)",
        "cost": "约 30 秒 / 4 个报告期",
        "args": [
            {"flag": "--periods", "type": "text",
             "placeholder": "留空=最近4个季末"},
        ],
    },
    "all": {
        "name": "一键全量",
        "desc": "按顺序跑完所有子任务",
        "cost": "很长",
    },
}

# 一个界面任务对应 data_sync_log 里的哪些 sync_type(行业拆成了 4 步)
SYNC_LOG_TYPES: dict[str, list[str]] = {
    "industry": ["industry_meta", "industry_cons", "industry_index", "industry_val"],
}


def _sync_log_types(sync_type: str) -> list[str]:
    return SYNC_LOG_TYPES.get(sync_type, [sync_type])


def _table_counts() -> dict[str, int]:
    """各业务表当前行数(写库结果的直观佐证)。"""
    try:
        info = db.health_check()
        return {k: int(v) for k, v in info.get("tables", {}).items()}
    except Exception:  # noqa: BLE001
        return {}


def _task_log_tail(task: dict[str, Any], lines: int = 12) -> list[str]:
    """读取同步子进程日志的最后 N 行(前端实时显示)。"""
    log_path = task.get("log_path")
    if not log_path:
        return []
    path = Path(log_path)
    if not path.exists():
        return []
    try:
        content = path.read_text(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        return []
    rows = [ln for ln in content.splitlines() if ln.strip()]
    return rows[-lines:]


def _pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    if os.name == "nt":
        try:
            out = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                capture_output=True, text=True, timeout=10,
            )
            return str(pid) in (out.stdout or "")
        except Exception:  # noqa: BLE001
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _build_sync_args(sync_type: str, raw_args: Any) -> list[str]:
    """把界面传来的参数拼成 CLI 参数(只允许该任务声明过的参数)。"""
    spec = SYNC_TASK_META.get(sync_type, {}).get("args", [])
    allowed = {a["flag"]: a for a in spec}
    out: list[str] = []
    for flag, value in (raw_args or {}).items():
        if flag not in allowed:
            raise ValueError(f"{sync_type} 不支持参数 {flag}")
        rule = allowed[flag]
        if rule.get("type") == "int":
            out += [flag, str(int(value))]
        elif rule.get("type") == "text":
            text = str(value).strip()
            if text:
                out += [flag, text]
        else:
            if str(value) not in rule.get("choices", []):
                raise ValueError(f"{flag} 取值只能是 {rule.get('choices')}")
            out += [flag, str(value)]
    return out


def _spawn_sync(sync_type: str, extra_args: list[str] | None = None) -> dict[str, Any]:
    """subprocess 跑 data_pipeline.sync_runner;非阻塞,返回 task_id。"""
    task_id = uuid.uuid4().hex[:12]
    started = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _TASK_STATE[task_id] = {
        "task_id": task_id,
        "sync_type": sync_type,
        "status": "running",
        "started_at": started,
        "pid": None,
        "baseline": _table_counts(),
    }
    log_path = PROJECT_ROOT / "logs" / f"sync_{task_id}.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    # DETACHED_PROCESS + CREATE_NEW_PROCESS_GROUP 让子进程独立于父进程
    flags = 0
    if os.name == "nt":
        flags = subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
    cmd = [sys.executable, "-m", "data_pipeline.sync_runner", sync_type] + list(extra_args or [])
    try:
        log_file = open(log_path, "ab", buffering=0)
        proc = subprocess.Popen(
            cmd,
            cwd=str(PROJECT_ROOT),
            stdout=log_file,
            stderr=log_file,
            stdin=subprocess.DEVNULL,
            creationflags=flags,
        )
        _TASK_STATE[task_id]["pid"] = proc.pid
        _TASK_PROC[task_id] = proc
        _TASK_STATE[task_id]["log_path"] = str(log_path)
    except Exception as exc:  # noqa: BLE001
        _TASK_STATE[task_id]["status"] = "failed"
        _TASK_STATE[task_id]["error"] = str(exc)
    return _TASK_STATE[task_id]


@app.route("/api/sync/tasks")
def api_sync_tasks():
    """界面上「数据更新」面板的清单:每个任务 + 上次同步情况 + 当前表行数。"""
    try:
        tables = _table_counts()
        tasks: list[dict[str, Any]] = []
        for sync_type, meta in SYNC_TASK_META.items():
            last = None
            for log_type in _sync_log_types(sync_type):
                row = db.fetch_one(
                    "SELECT sync_type, status, rows_affected, message, started_at, finished_at "
                    "FROM data_sync_log WHERE sync_type = ? AND status <> 'running' "
                    "ORDER BY id DESC LIMIT 1",
                    (log_type,),
                )
                if row is None:
                    continue
                item = {k: (row[k] if not isinstance(row[k], datetime) else row[k].isoformat())
                        for k in row.keys()}
                if last is None or (item["started_at"] or "") > (last["started_at"] or ""):
                    last = item
            tasks.append({
                "type": sync_type,
                "name": meta["name"],
                "desc": meta["desc"],
                "cost": meta["cost"],
                "args": meta.get("args", []),
                "last": last,
            })

        running = [
            {
                "task_id": t["task_id"],
                "sync_type": t["sync_type"],
                "started_at": t["started_at"],
            }
            for t in _TASK_STATE.values()
            if t.get("status") == "running"
        ]
        return _ok({"tasks": tasks, "tables": tables, "running": running})
    except Exception as exc:  # noqa: BLE001
        return _err(f"sync tasks failed: {exc}")


@app.route("/api/sync/trigger", methods=["POST"])
def api_sync_trigger():
    if not DATA_PIPELINE_READY:
        return _err(
            f"data_pipeline module not ready: {_IMPORT_ERRORS.get('data_pipeline', '未安装')}",
            status=503,
        )
    body = request.get_json(silent=True) or {}
    sync_type = body.get("type", "all")
    if sync_type not in SYNC_SUPPORTED_TYPES:
        return _err(
            f"未知 sync_type {sync_type!r};支持: {sorted(SYNC_SUPPORTED_TYPES)}",
            status=400,
        )
    try:
        extra_args = _build_sync_args(sync_type, body.get("args"))
    except (TypeError, ValueError) as exc:
        return _err(f"参数不合法: {exc}", status=400)
    task = _spawn_sync(sync_type, extra_args)
    # 立即写一条 data_sync_log(子进程自己也会写最终记录,这条用于结束时收尾补状态)
    try:
        task["log_id"] = db.log_sync(
            sync_type, "running", started_at=datetime.now(), message="前台触发"
        )
    except Exception:  # noqa: BLE001
        pass
    return _ok(task)


def _finalize_task(task: dict[str, Any], delta: dict[str, int] | None = None) -> None:
    """子进程结束后把「前台触发」那条 running 记录收尾(补最终状态与 finished_at)。

    子进程被强杀 / 启动失败时,不会有它自己的 success 记录,
    这里补一条 failed,面板的「上次同步」才不会一直停在 running。
    """
    if task.get("finalized"):
        return
    task["finalized"] = True
    log_id = task.get("log_id")
    if not log_id:
        return
    proc = _TASK_PROC.get(task.get("task_id", ""))
    code = proc.poll() if proc is not None else None
    failed = task.get("status") == "failed" or (code is not None and code != 0)
    status = "failed" if failed else "success"
    rows = sum(
        int(v) for k, v in (delta or {}).items()
        if int(v) > 0 and k != "data_sync_log"   # 日志表自身的增长不算业务写入
    )
    message = f"前台触发失败(退出码 {code})" if failed else "前台触发已结束"
    if rows:
        message += f",本次写入 {rows} 行"
    try:
        db.execute(
            "UPDATE data_sync_log SET status=?, finished_at=?, message=? WHERE id=?",
            (status, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), message, log_id),
        )
    except Exception:  # noqa: BLE001
        pass


@app.route("/api/sync/status/<task_id>")
def api_sync_status(task_id: str):
    """单个同步任务的实时状态:是否还在跑、日志尾部、写库行数变化。"""
    task = _TASK_STATE.get(task_id)
    if task is None:
        return _err(f"未知 task_id {task_id}", status=404)

    alive = _pid_alive(task.get("pid"))
    state = "running" if alive else "done"
    if task.get("status") == "failed":
        state = "failed"
    elif not alive and task.get("status") == "running":
        task["status"] = "done"

    log_types = _sync_log_types(task.get("sync_type", ""))
    placeholders = ",".join("?" for _ in log_types)
    recent = db.fetch_all(
        f"SELECT id, sync_type, status, rows_affected, message, started_at, finished_at "
        f"FROM data_sync_log WHERE sync_type IN ({placeholders}) ORDER BY id DESC LIMIT 8",
        log_types,
    )

    tables_now = _table_counts()
    baseline = task.get("baseline") or {}
    delta = {
        table: tables_now.get(table, 0) - int(baseline.get(table, 0))
        for table in tables_now
        if tables_now.get(table, 0) != int(baseline.get(table, 0))
    }
    if not alive:
        _finalize_task(task, delta)

    return _ok({
        "task": {
            "task_id": task["task_id"],
            "sync_type": task.get("sync_type"),
            "status": state,
            "started_at": task.get("started_at"),
            "pid": task.get("pid"),
            "error": task.get("error"),
        },
        "alive": alive,
        "log_tail": _task_log_tail(task),
        "tables_now": tables_now,
        "tables_delta": delta,
        "recent_log": [
            {k: (r[k] if not isinstance(r[k], datetime) else r[k].isoformat())
             for k in r.keys()}
            for r in recent
        ],
    })


# ---------------------------------------------------------------------------
# CLI helper
# ---------------------------------------------------------------------------
def _cli() -> int:
    parser = argparse.ArgumentParser(prog="python web_app.py")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args()
    _bootstrap()
    # 后台预热选股因子面板:第一次构建要十几秒,提前算好用户点进来就是秒开
    threading.Thread(target=_warm_factor_panel, name="factor-warmup", daemon=True).start()
    print(f"  QuantStrategy Web UI on http://{args.host}:{args.port}")
    print(f"  backtest_ready={BACKTEST_READY}  data_pipeline_ready={DATA_PIPELINE_READY}")
    if _IMPORT_ERRORS:
        print("  import warnings:", _IMPORT_ERRORS)
    app.run(host=args.host, port=args.port, debug=args.debug, threaded=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
