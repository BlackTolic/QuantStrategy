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
import json
import math
import os
import subprocess
import sys
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from flask import Flask, jsonify, render_template, request

import db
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
from quant_screening import CANONICAL_COLUMNS, screen_stocks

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
    "basic", "daily", "daily_basic", "calendar", "index", "financial", "all",
}

# 简易内存中的 task 状态(进程级;只用于前端"我刚点了同步"的反馈)
# 真正的状态以 data_sync_log 表为准。
_TASK_STATE: dict[str, dict[str, Any]] = {}

# ---------------------------------------------------------------------------
# Flask app
# ---------------------------------------------------------------------------
app = Flask(__name__, template_folder="templates", static_folder="static")
app.config["JSON_AS_ASCII"] = False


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

        pe_series = pd.to_numeric(latest.get("pe_ttm"), errors="coerce")
        pb_series = pd.to_numeric(latest.get("pb"), errors="coerce")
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
# 多因子选股
# ---------------------------------------------------------------------------
def _load_screen_frame(limit: int | None = None) -> tuple[pd.DataFrame, str | None]:
    """构造 screen_stocks 期望的 DataFrame:stock_daily_basic + stock_daily + stock_basic join。

    返回 (df, trade_date);trade_date 可能为 None(库为空)。
    """
    latest_two = _latest_two_dates("stock_daily")
    if not latest_two:
        return pd.DataFrame(), None
    today = latest_two[0]
    prev = latest_two[1] if len(latest_two) > 1 else today

    basic_rows = db.fetch_all(
        "SELECT code, pe_ttm, pb, total_mv, turnover_rate, circ_mv "
        "FROM stock_daily_basic WHERE date=?",
        (today,),
    )
    basic_df = _rows_to_df(basic_rows)
    if basic_df.empty:
        return pd.DataFrame(), today

    daily_rows = db.fetch_all(
        "SELECT code, date, close, volume, amount FROM stock_daily WHERE date IN (?, ?)",
        (today, prev),
    )
    daily_df = _rows_to_df(daily_rows)
    if not daily_df.empty:
        daily_df = daily_df.sort_values(["code", "date"])
        daily_df["change_pct"] = daily_df.groupby("code")["close"].pct_change() * 100
        daily_latest = daily_df[daily_df["date"] == today][["code", "change_pct", "volume", "amount"]]
    else:
        daily_latest = pd.DataFrame(columns=["code", "change_pct", "volume", "amount"])

    df = basic_df.merge(daily_latest, on="code", how="left")
    # 兼容 CANONICAL_COLUMNS
    df = df.rename(columns={
        "pe_ttm": "pe",
        "total_mv": "market_cap",
        "volume": "volume",
        "amount": "amount",
    })
    if "volume" in df.columns and "amount" in df.columns:
        pass  # 已有
    # 给 name
    name_rows = db.fetch_all("SELECT code, name FROM stock_basic")
    name_df = _rows_to_df(name_rows)
    if not name_df.empty:
        df = df.merge(name_df, on="code", how="left")
    # price 用 stock_daily.close;若空用 NaN
    if not daily_df.empty:
        price_df = daily_df[daily_df["date"] == today][["code", "close"]].rename(columns={"close": "price"})
        df = df.merge(price_df, on="code", how="left")

    # 补齐 CANONICAL_COLUMNS
    for col in CANONICAL_COLUMNS:
        if col not in df.columns:
            df[col] = pd.NA
    df = df[CANONICAL_COLUMNS + ["market_cap"]]  # 保留 market_cap 给前端排序
    if limit is not None and len(df) > limit * 20:
        df = df.head(limit * 20)  # 先粗筛,避免内存爆
    return df, today


@app.route("/api/screen", methods=["POST"])
def api_screen():
    try:
        body = request.get_json(silent=True) or {}
        df, trade_date = _load_screen_frame()
        if df.empty:
            return _ok({"total_matches": 0, "results": [], "trade_date": trade_date})

        filters = {
            k: body.get(k) for k in [
                "min_volume", "max_volume", "min_amount",
                "min_pe", "max_pe", "min_pb", "max_pb",
                "min_turnover", "max_turnover",
            ]
        }
        try:
            result = screen_stocks(df, **filters)
        except Exception as exc:  # noqa: BLE001
            return _err(f"screen failed: {exc}", status=400)

        sort_by = body.get("sort", "volume")
        ascending = bool(body.get("ascending", False))
        sort_options = CANONICAL_COLUMNS + ["market_cap", "change_pct", "price"]
        if sort_by in sort_options and sort_by in result.columns:
            result = result.sort_values(sort_by, ascending=ascending, na_position="last")

        limit = int(body.get("limit", 50))
        return _ok({
            "total_matches": int(len(result)),
            "results": _df_records(result, limit),
            "trade_date": trade_date,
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
        trades = getattr(result, "trades", []) or []
        # equity_curve 可能是 pd.Series,统一转成 [{date, value, benchmark?}, ...]
        if equity_curve_raw is None:
            equity_curve = []
        elif hasattr(equity_curve_raw, "to_dict"):
            ec_dict = equity_curve_raw.to_dict()
            equity_curve = [
                {"date": str(d), "value": float(v)} for d, v in ec_dict.items()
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
# 同步触发
# ---------------------------------------------------------------------------
def _spawn_sync(sync_type: str) -> dict[str, Any]:
    """subprocess 跑 data_pipeline.sync_runner;非阻塞,返回 task_id。"""
    task_id = uuid.uuid4().hex[:12]
    started = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _TASK_STATE[task_id] = {
        "task_id": task_id,
        "sync_type": sync_type,
        "status": "running",
        "started_at": started,
        "pid": None,
    }
    log_path = PROJECT_ROOT / "logs" / f"sync_{task_id}.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    # DETACHED_PROCESS + CREATE_NEW_PROCESS_GROUP 让子进程独立于父进程
    flags = 0
    if os.name == "nt":
        flags = subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
    cmd = [sys.executable, "-m", "data_pipeline.sync_runner", sync_type]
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
        _TASK_STATE[task_id]["log_path"] = str(log_path)
    except Exception as exc:  # noqa: BLE001
        _TASK_STATE[task_id]["status"] = "failed"
        _TASK_STATE[task_id]["error"] = str(exc)
    return _TASK_STATE[task_id]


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
    task = _spawn_sync(sync_type)
    # 立即写一条 data_sync_log
    try:
        db.log_sync(sync_type, "running", started_at=datetime.now(), message="前台触发")
    except Exception:  # noqa: BLE001
        pass
    return _ok(task)


@app.route("/api/sync/status/<task_id>")
def api_sync_status(task_id: str):
    """task_id 是前端给的短 id;这里只返回该任务当时 spawn 时的快照,
    最新同步结果以 data_sync_log 为准(取最近 5 条)。"""
    task = _TASK_STATE.get(task_id)
    recent = db.fetch_all(
        "SELECT id, sync_type, status, rows_affected, message, started_at, finished_at "
        "FROM data_sync_log WHERE sync_type=? ORDER BY id DESC LIMIT 5",
        (task.get("sync_type") if task else "unknown",),
    )
    return _ok({
        "task": task,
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
    print(f"  QuantStrategy Web UI on http://{args.host}:{args.port}")
    print(f"  backtest_ready={BACKTEST_READY}  data_pipeline_ready={DATA_PIPELINE_READY}")
    if _IMPORT_ERRORS:
        print("  import warnings:", _IMPORT_ERRORS)
    app.run(host=args.host, port=args.port, debug=args.debug, threaded=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
