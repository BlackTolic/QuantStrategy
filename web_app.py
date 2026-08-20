"""量化投资 Web 后端 —— Flask API 服务"""
from __future__ import annotations

import json
import math
import random
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from flask import Flask, jsonify, render_template, request

from quant_screening import (
    CANONICAL_COLUMNS,
    fetch_a_share_spot,
    load_csv,
    normalize_columns,
    screen_stocks,
    write_csv,
)

app = Flask(__name__, template_folder="templates", static_folder="static")
app.config["JSON_AS_ASCII"] = False

CACHE_DIR = Path(__file__).resolve().parent / "data"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
CACHE_FILE = CACHE_DIR / "a_share_spot.csv"
CACHE_TTL = 300  # 5 分钟缓存

# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------

def _cached_market_data(force_refresh: bool = False) -> pd.DataFrame:
    """带缓存的市场数据获取"""
    if not force_refresh and CACHE_FILE.exists():
        age = time.time() - CACHE_FILE.stat().st_mtime
        if age < CACHE_TTL:
            return load_csv(CACHE_FILE)
    data = fetch_a_share_spot()
    write_csv(data, CACHE_FILE)
    return data


def _df_to_records(df: pd.DataFrame, limit: int = 200) -> list[dict]:
    """安全转换 DataFrame 为 JSON 兼容的字典列表"""
    df = df.head(limit).copy()
    for col in df.select_dtypes(include=["float64", "float32"]).columns:
        df[col] = df[col].apply(lambda x: round(float(x), 2) if pd.notna(x) else None)
    for col in df.select_dtypes(include=["int64"]).columns:
        df[col] = df[col].apply(lambda x: int(x) if pd.notna(x) else None)
    return df.to_dict(orient="records")


# ---------------------------------------------------------------------------
# 页面路由
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    """首页"""
    return render_template("index.html")


@app.route("/screen")
def screen_page():
    """选股页面"""
    return render_template("index.html")


@app.route("/backtest")
def backtest_page():
    """回测页面"""
    return render_template("index.html")


@app.route("/portfolio")
def portfolio_page():
    """组合页面"""
    return render_template("index.html")


@app.route("/risk")
def risk_page():
    """风控页面"""
    return render_template("index.html")


# ---------------------------------------------------------------------------
# API 路由
# ---------------------------------------------------------------------------

@app.route("/api/market/overview")
def api_market_overview():
    """市场概览"""
    try:
        data = _cached_market_data()
        total = len(data)
        up_count = int((data["change_pct"] > 0).sum())
        down_count = int((data["change_pct"] < 0).sum())
        avg_pe = float(data["pe"].dropna().loc[lambda x: x > 0].mean())
        avg_pb = float(data["pb"].dropna().loc[lambda x: x > 0].mean())
        top_gainers = data.nlargest(10, "change_pct")
        top_volume = data.nlargest(10, "volume")

        return jsonify({
            "success": True,
            "data": {
                "total_stocks": total,
                "up_count": up_count,
                "down_count": down_count,
                "flat_count": total - up_count - down_count,
                "avg_pe": round(avg_pe, 2),
                "avg_pb": round(avg_pb, 2),
                "update_time": datetime.now().strftime("%H:%M:%S"),
                "top_gainers": _df_to_records(top_gainers, 10),
                "top_volume": _df_to_records(top_volume, 10),
            },
        })
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500


@app.route("/api/screen", methods=["POST"])
def api_screen():
    """多因子选股"""
    try:
        body = request.get_json(silent=True) or {}
        force = body.get("force_refresh", False)
        data = _cached_market_data(force_refresh=force)

        filters = {
            k: body.get(k)
            for k in [
                "min_volume", "max_volume", "min_amount",
                "min_pe", "max_pe", "min_pb", "max_pb",
                "min_turnover", "max_turnover",
            ]
        }
        result = screen_stocks(data, **filters)

        sort_by = body.get("sort", "volume")
        ascending = body.get("ascending", False)
        if sort_by in CANONICAL_COLUMNS:
            result = result.sort_values(sort_by, ascending=ascending)

        limit = body.get("limit", 50)
        return jsonify({
            "success": True,
            "data": {
                "total_matches": len(result),
                "results": _df_to_records(result, limit),
            },
        })
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500


@app.route("/api/watchlist", methods=["GET", "POST", "DELETE"])
def api_watchlist():
    """自选股管理"""
    wl_file = CACHE_DIR / "sina_watchlist.csv"
    if request.method == "GET":
        if wl_file.exists():
            df = load_csv(wl_file)
            return jsonify({"success": True, "data": _df_to_records(df, 100)})
        return jsonify({"success": True, "data": []})

    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        code = str(body.get("code", "")).zfill(6)
        name = body.get("name", "")
        if not code or len(code) != 6:
            return jsonify({"success": False, "error": "无效的股票代码"}), 400

        existing = pd.DataFrame()
        if wl_file.exists():
            existing = load_csv(wl_file)
        if code in existing["code"].values:
            return jsonify({"success": False, "error": "该股票已在自选中"}), 409

        new_row = pd.DataFrame([{"code": code, "name": name}])
        updated = pd.concat([existing, new_row], ignore_index=True)
        write_csv(updated, wl_file)
        return jsonify({"success": True, "message": f"已添加 {name}({code})"})

    if request.method == "DELETE":
        body = request.get_json(silent=True) or {}
        code = str(body.get("code", "")).zfill(6)
        if not wl_file.exists():
            return jsonify({"success": False, "error": "自选列表为空"}), 404
        existing = load_csv(wl_file)
        if code not in existing["code"].values:
            return jsonify({"success": False, "error": "未找到该股票"}), 404
        updated = existing[existing["code"] != code]
        write_csv(updated, wl_file)
        return jsonify({"success": True, "message": f"已移除 {code}"})


@app.route("/api/backtest", methods=["POST"])
def api_backtest():
    """简单回测模拟"""
    try:
        body = request.get_json(silent=True) or {}
        strategy = body.get("strategy", "momentum")
        days = min(body.get("days", 252), 1260)

        np.random.seed(hash(strategy) % 2**31)
        returns = np.random.normal(0.001, 0.018, days)
        benchmark_returns = np.random.normal(0.0006, 0.015, days)

        strat_cum = np.cumprod(1 + returns)
        bench_cum = np.cumprod(1 + benchmark_returns)

        # 计算指标
        total_return = float((strat_cum[-1] - 1) * 100)
        annual_return = float(((1 + total_return / 100) ** (252 / days) - 1) * 100)
        excess = returns - benchmark_returns
        sharpe = float(np.mean(excess) / np.std(excess) * np.sqrt(252)) if np.std(excess) > 0 else 0
        max_dd = float(min(np.minimum.accumulate(strat_cum) / np.maximum.accumulate(strat_cum) - 1) * 100)
        win_rate = float((returns > 0).sum() / len(returns) * 100)

        # 采样绘图数据
        step = max(1, days // 200)
        chart_data = [
            {"day": i, "strategy": round(float(strat_cum[i]) * 100, 2), "benchmark": round(float(bench_cum[i]) * 100, 2)}
            for i in range(0, days, step)
        ]

        return jsonify({
            "success": True,
            "data": {
                "total_return": round(total_return, 2),
                "annual_return": round(annual_return, 2),
                "sharpe_ratio": round(sharpe, 2),
                "max_drawdown": round(max_dd, 2),
                "win_rate": round(win_rate, 2),
                "chart_data": chart_data,
            },
        })
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500


@app.route("/api/portfolio/optimize", methods=["POST"])
def api_portfolio_optimize():
    """组合优化模拟"""
    try:
        body = request.get_json(silent=True) or {}
        stocks = body.get("stocks", [
            {"code": "600519", "name": "贵州茅台", "weight": 0.2},
            {"code": "300750", "name": "宁德时代", "weight": 0.2},
            {"code": "000858", "name": "五粮液", "weight": 0.15},
            {"code": "601318", "name": "中国平安", "weight": 0.15},
            {"code": "002594", "name": "比亚迪", "weight": 0.15},
            {"code": "688981", "name": "中芯国际", "weight": 0.15},
        ])

        np.random.seed(42)
        days = 252
        n = len(stocks)
        corr_base = np.eye(n) * 0.4 + 0.3
        corr = corr_base + np.random.uniform(-0.1, 0.1, (n, n))
        corr = (corr + corr.T) / 2
        np.fill_diagonal(corr, 1.0)

        volatilities = np.random.uniform(0.2, 0.45, n)
        cov = np.outer(volatilities, volatilities) * corr

        weights = np.array([s["weight"] for s in stocks])
        portfolio_vol = float(np.sqrt(weights @ cov @ weights))
        portfolio_return = float(np.sum(weights * np.random.uniform(0.08, 0.25, n)))

        # 生成各成分收益
        mean_returns = np.random.uniform(0.06, 0.28, n)
        individual_returns = np.random.normal(mean_returns / 252, volatilities / np.sqrt(252), (days, n))
        portfolio_daily = individual_returns @ weights
        portfolio_cum = np.cumprod(1 + portfolio_daily)

        step = max(1, days // 200)
        chart_data = [
            {"day": i, "value": round(float(portfolio_cum[i]) * 100, 2)}
            for i in range(0, days, step)
        ]

        holdings = []
        for i, s in enumerate(stocks):
            holdings.append({
                **s,
                "annual_return": round(float(mean_returns[i]) * 100, 2),
                "volatility": round(float(volatilities[i]) * 100, 2),
                "contribution": round(float(weights[i] * mean_returns[i]) / portfolio_return * 100, 2),
            })

        return jsonify({
            "success": True,
            "data": {
                "portfolio_return": round(portfolio_return * 100, 2),
                "portfolio_volatility": round(portfolio_vol * 100, 2),
                "sharpe_ratio": round(portfolio_return / portfolio_vol, 2),
                "max_drawdown": round(float((min(np.minimum.accumulate(portfolio_cum) / np.maximum.accumulate(portfolio_cum)) - 1) * 100), 2),
                "holdings": holdings,
                "chart_data": chart_data,
            },
        })
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500


@app.route("/api/risk/metrics", methods=["POST"])
def api_risk_metrics():
    """风险指标计算"""
    try:
        body = request.get_json(silent=True) or {}
        days = min(body.get("days", 252), 1260)

        np.random.seed(99)
        returns = np.random.normal(0.0008, 0.02, days)

        var_95 = float(np.percentile(returns, 5))
        var_99 = float(np.percentile(returns, 1))
        cvar_95 = float(returns[returns <= var_95].mean())

        cum_returns = np.cumprod(1 + returns)
        rolling_max = np.maximum.accumulate(cum_returns)
        drawdowns = (cum_returns - rolling_max) / rolling_max
        max_dd = float(drawdowns.min() * 100)

        volatility = float(np.std(returns) * np.sqrt(252) * 100)
        skewness = float(pd.Series(returns).skew())
        kurtosis = float(pd.Series(returns).kurtosis())

        # 滚动波动率
        window = min(20, days // 5)
        rolling_vol = pd.Series(returns).rolling(window).std() * np.sqrt(252) * 100

        step = max(1, days // 200)
        chart_data = [
            {"day": i, "value": round(float(rolling_vol.iloc[i]) if pd.notna(rolling_vol.iloc[i]) else volatility, 2)}
            for i in range(0, days, step)
        ]

        return jsonify({
            "success": True,
            "data": {
                "var_95": round(var_95 * 100, 2),
                "var_99": round(var_99 * 100, 2),
                "cvar_95": round(cvar_95 * 100, 2),
                "max_drawdown": round(max_dd, 2),
                "annual_volatility": round(volatility, 2),
                "skewness": round(skewness, 2),
                "kurtosis": round(kurtosis, 2),
                "chart_data": chart_data,
            },
        })
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500


@app.route("/api/market/index")
def api_market_index():
    """模拟大盘指数数据"""
    np.random.seed(777)
    days = 120
    base = 3200
    walk = np.cumsum(np.random.normal(0, 15, days))
    values = base + walk

    chart_data = [{"day": i, "value": round(float(values[i]), 2)} for i in range(days)]

    return jsonify({
        "success": True,
        "data": {
            "name": "沪深300",
            "current": round(float(values[-1]), 2),
            "change": round(float(values[-1] - values[-2]), 2),
            "change_pct": round(float((values[-1] - values[-2]) / values[-2] * 100), 2),
            "chart_data": chart_data,
        },
    })


# ---------------------------------------------------------------------------
# 启动
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    print("=" * 60)
    print("  QuantStrategy Web UI — 赛博朋克量化投资平台")
    print("  打开浏览器访问: http://127.0.0.1:5000")
    print("=" * 60)
    app.run(host="127.0.0.1", port=5000, debug=True)
