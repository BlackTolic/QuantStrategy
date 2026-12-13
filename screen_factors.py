"""全市场选股因子面板 —— 基本面(估值 / 财报)+ 技术面(趋势 / 动量 / 摆动 / 量能波动)。

设计要点:
1. **一次算完,反复筛选**:全市场 5000+ 只 × 260 个交易日的因子全部预先算好,
   缓存成一张宽表(``code`` 为行),之后任何筛选都只是 pandas 的布尔索引,毫秒级返回。
2. **口径统一**:
   - ``volume`` 统一换成"手"(DB 里 ``stock_daily.volume`` 是股,除以 100);
   - ``amount`` 由 ``close × volume(股)`` 估算(DB 里 amount 列全为 NULL);
   - PE/PB/市值/换手率取 ``stock_daily_basic`` 最近一个"有值"的交易日;
   - 财报类指标取 ``stock_performance`` 每个 code 的最新报告期。
3. **字段元数据与前端共用**:``FILTER_FIELDS`` 同时驱动后端过滤和前端条件栏渲染,
   避免两边字段名/单位/分组各写一套而对不上。

技术面指标基于经典定义:
    MA(n)          简单移动平均
    RSI(n)         Wilder 平滑(``ewm(alpha=1/n)``)
    MACD           EMA12 - EMA26,DEA = EMA9(DIF),柱 = 2 × (DIF - DEA)
    KDJ            RSV(9) → K = EMA(RSV, 1/3) → D = EMA(K, 1/3) → J = 3K - 2D
    年化波动率     日收益标准差 × √252
"""
from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from config import PROJECT_ROOT

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------
#: 因子面板缓存版本:计算逻辑变了就 +1,缓存文件名跟着变,避免吃到旧缓存
FACTOR_PANEL_VERSION = 3

#: 因子面板回看窗口(交易日)。60 日均线 + 年化波动率 + 60 日回撤需要足够历史。
FACTOR_LOOKBACK = 260
#: 缓存目录(按 trade_date 分文件)
FACTOR_CACHE_DIR = PROJECT_ROOT / "results" / "screen_factors"
#: 缓存有效期:行情数据同步后 4 小时内可复用,超过则重算
FACTOR_CACHE_TTL = 4 * 3600

TRADING_DAYS_PER_YEAR = 252

# ---------------------------------------------------------------------------
# 筛选字段元数据(前端条件栏直接按这个渲染)
# ---------------------------------------------------------------------------
# type: range = 数值区间(可只填下限/上限) | flag = 布尔开关 | choice = 下拉枚举
FILTER_FIELDS: list[dict[str, Any]] = [
    # ---- 估值与规模 ----
    {"key": "pe_ttm", "label": "PE(TTM)", "group": "valuation", "type": "range",
     "step": 0.1, "unit": "", "hint": "滚动市盈率,负值(亏损)自动排除"},
    {"key": "pb", "label": "市净率 PB", "group": "valuation", "type": "range",
     "step": 0.1, "unit": "", "hint": "股价 / 每股净资产"},
    {"key": "ep", "label": "盈利收益率 EP", "group": "valuation", "type": "range",
     "step": 0.1, "unit": "%", "hint": "1 / PE × 100,越高越便宜"},
    {"key": "total_mv", "label": "总市值", "group": "valuation", "type": "range",
     "step": 10, "unit": "亿", "scale": 1e-8, "digits": 0,
     "hint": "单位:亿元"},
    {"key": "circ_mv", "label": "流通市值", "group": "valuation", "type": "range",
     "step": 10, "unit": "亿", "scale": 1e-8, "digits": 0,
     "hint": "单位:亿元"},
    {"key": "turnover_rate", "label": "换手率", "group": "valuation", "type": "range",
     "step": 0.1, "unit": "%", "hint": "当日换手率"},
    # ---- 估值历史百分位(窗口由前端下拉切换:1y / 3y)----
    {"key": "pe_pct", "label": "PE 历史百分位", "group": "percentile", "type": "range",
     "step": 1, "unit": "%", "digits": 1, "display": "number", "windowed": True,
     "targets": {"1y": "pe_pct_1y", "3y": "pe_pct_3y"},
     "hint": "当前 PE 在历史序列中的位置,越低越便宜(窗口见上方下拉)"},
    {"key": "pb_pct", "label": "PB 历史百分位", "group": "percentile", "type": "range",
     "step": 1, "unit": "%", "digits": 1, "display": "number", "windowed": True,
     "targets": {"1y": "pb_pct_1y", "3y": "pb_pct_3y"},
     "hint": "当前 PB 在历史序列中的位置,越低越便宜(窗口见上方下拉)"},
    # ---- 财报基本面 ----
    {"key": "roe", "label": "净资产收益率 ROE", "group": "financial", "type": "range",
     "step": 0.5, "unit": "%", "hint": "业绩报表口径(加权)"},
    {"key": "yoy_revenue", "label": "营收同比", "group": "financial", "type": "range",
     "step": 1, "unit": "%", "hint": "最新报告期同比增速"},
    {"key": "yoy_net_profit", "label": "净利润同比", "group": "financial", "type": "range",
     "step": 1, "unit": "%", "hint": "最新报告期同比增速"},
    {"key": "gross_margin", "label": "销售毛利率", "group": "financial", "type": "range",
     "step": 1, "unit": "%", "hint": "最新报告期"},
    {"key": "net_margin", "label": "净利率", "group": "financial", "type": "range",
     "step": 0.5, "unit": "%", "hint": "净利润 / 营业总收入"},
    {"key": "debt_ratio", "label": "资产负债率", "group": "financial", "type": "range",
     "step": 1, "unit": "%", "hint": "需同步资产负债表(接口不稳,可能为空)"},
    {"key": "eps", "label": "每股收益 EPS", "group": "financial", "type": "range",
     "step": 0.1, "unit": "元", "hint": "最新报告期"},
    {"key": "bvps", "label": "每股净资产", "group": "financial", "type": "range",
     "step": 0.1, "unit": "元", "hint": "最新报告期"},
    # ---- 均线与趋势 ----
    {"key": "ma_bull", "label": "均线多头排列", "group": "trend", "type": "flag",
     "hint": "MA5 > MA10 > MA20 > MA60"},
    {"key": "above_ma20", "label": "站上 MA20", "group": "trend", "type": "flag",
     "hint": "收盘价在 20 日均线之上"},
    {"key": "above_ma60", "label": "站上 MA60", "group": "trend", "type": "flag",
     "hint": "收盘价在 60 日均线之上"},
    {"key": "bias_ma20", "label": "MA20 乖离率", "group": "trend", "type": "range",
     "step": 0.5, "unit": "%", "hint": "(收盘 / MA20 - 1) × 100"},
    {"key": "ma20_slope", "label": "MA20 斜率", "group": "trend", "type": "range",
     "step": 0.2, "unit": "%", "hint": "MA20 5 日变化率"},
    # ---- 动量与区间收益 ----
    {"key": "chg_5", "label": "5 日涨跌幅", "group": "momentum", "type": "range",
     "step": 1, "unit": "%", "hint": ""},
    {"key": "chg_20", "label": "20 日涨跌幅", "group": "momentum", "type": "range",
     "step": 1, "unit": "%", "hint": ""},
    {"key": "chg_60", "label": "60 日涨跌幅", "group": "momentum", "type": "range",
     "step": 1, "unit": "%", "hint": ""},
    {"key": "pos_60", "label": "60 日位置", "group": "momentum", "type": "range",
     "step": 5, "unit": "%", "hint": "0 = 60 日最低,100 = 60 日最高"},
    {"key": "dd_60", "label": "距 60 日高点回撤", "group": "momentum", "type": "range",
     "step": 1, "unit": "%", "hint": "负值,越接近 0 越强"},
    # ---- 摆动指标 ----
    {"key": "rsi_6", "label": "RSI(6)", "group": "oscillator", "type": "range",
     "step": 1, "unit": "", "hint": "Wilder 平滑"},
    {"key": "rsi_12", "label": "RSI(12)", "group": "oscillator", "type": "range",
     "step": 1, "unit": "", "hint": "Wilder 平滑"},
    {"key": "rsi_24", "label": "RSI(24)", "group": "oscillator", "type": "range",
     "step": 1, "unit": "", "hint": "Wilder 平滑"},
    {"key": "macd_dif", "label": "MACD DIF", "group": "oscillator", "type": "range",
     "step": 0.05, "unit": "", "hint": ""},
    {"key": "macd_dea", "label": "MACD DEA", "group": "oscillator", "type": "range",
     "step": 0.05, "unit": "", "hint": ""},
    {"key": "macd_hist", "label": "MACD 柱", "group": "oscillator", "type": "range",
     "step": 0.05, "unit": "", "hint": "2 × (DIF - DEA)"},
    {"key": "kdj_k", "label": "KDJ K", "group": "oscillator", "type": "range",
     "step": 1, "unit": "", "hint": ""},
    {"key": "kdj_d", "label": "KDJ D", "group": "oscillator", "type": "range",
     "step": 1, "unit": "", "hint": ""},
    {"key": "kdj_j", "label": "KDJ J", "group": "oscillator", "type": "range",
     "step": 1, "unit": "", "hint": ""},
    # ---- 量能与波动 ----
    {"key": "vol_ratio", "label": "量比", "group": "volume", "type": "range",
     "step": 0.1, "unit": "", "hint": "当日成交量 / 5 日均量"},
    {"key": "amount_ratio", "label": "成交额放大倍数", "group": "volume", "type": "range",
     "step": 0.1, "unit": "", "hint": "当日成交额 / 5 日均额"},
    {"key": "vol_annual_20", "label": "年化波动率(20日)", "group": "volume", "type": "range",
     "step": 1, "unit": "%", "hint": "日收益标准差 × √252"},
    {"key": "max_dd_60", "label": "60 日最大回撤", "group": "volume", "type": "range",
     "step": 1, "unit": "%", "hint": "负值"},
    {"key": "up_streak", "label": "连阳天数", "group": "volume", "type": "range",
     "step": 1, "unit": "天", "hint": "连续收阳天数"},
]

#: 分组元数据(顺序即前端显示顺序)
FILTER_GROUPS: list[dict[str, Any]] = [
    {"key": "valuation", "label": "估值与规模", "icon": "¥"},
    {"key": "percentile", "label": "估值历史百分位", "icon": "◑"},
    {"key": "financial", "label": "财报基本面", "icon": "▤"},
    {"key": "trend", "label": "均线与趋势", "icon": "⟋"},
    {"key": "momentum", "label": "动量与区间收益", "icon": "↗"},
    {"key": "oscillator", "label": "摆动指标", "icon": "∿"},
    {"key": "volume", "label": "量能与波动", "icon": "◧"},
]

#: 估值百分位的窗口名(给前端下拉用)
PERCENTILE_WINDOW_LABELS = {"1y": "近 1 年", "3y": "近 3 年"}

#: 结果表基础列(行情 / 名称 / 行业 / 报告期)
BASE_COLUMNS: list[dict[str, Any]] = [
    {"key": "code", "label": "代码", "group": "base", "type": "text"},
    {"key": "name", "label": "名称", "group": "base", "type": "text"},
    {"key": "price", "label": "最新价", "group": "base", "type": "number", "digits": 2, "unit": "元"},
    {"key": "change_pct", "label": "涨跌幅", "group": "base", "type": "percent", "digits": 2},
    {"key": "volume", "label": "成交量", "group": "base", "type": "number", "digits": 1, "unit": "万手"},
    {"key": "amount", "label": "成交额", "group": "base", "type": "number", "digits": 2, "unit": "亿元"},
    {"key": "industry", "label": "行业", "group": "base", "type": "text"},
    {"key": "report_date", "label": "报告期", "group": "base", "type": "text"},
]


def filter_fields() -> list[dict[str, Any]]:
    """筛选字段元数据(带展示精度/单位/缩放的标准化版本)。"""
    out: list[dict[str, Any]] = []
    for field in FILTER_FIELDS:
        item = dict(field)
        item.setdefault("scale", 1)
        if item["type"] == "range":
            item.setdefault("digits", 2)
            item.setdefault("display", "percent" if item.get("unit") == "%" else "number")
        elif item["type"] == "flag":
            item.setdefault("display", "bool")
        out.append(item)
    return out


def column_meta() -> list[dict[str, Any]]:
    """结果表可选列的完整元数据(基础列 + 全部筛选字段 + 百分位具体列)。"""
    columns = [*BASE_COLUMNS, *filter_fields()]
    # 窗口化的筛选字段(估值百分位)拆成具体列,前端按当前窗口挑
    for field in FILTER_FIELDS:
        targets = field.get("targets")
        if not targets:
            continue
        for window, key in targets.items():
            columns.append({
                "key": key,
                "label": f"{field['label']}({PERCENTILE_WINDOW_LABELS.get(window, window)})",
                "group": field["group"],
                "type": "number",
                "digits": field.get("digits", 1),
                "unit": field.get("unit", "%"),
                "display": "number",
            })
    return columns


#: 结果表默认展示列(前端可切换)
DEFAULT_COLUMNS: list[str] = [
    "code", "name", "price", "change_pct", "pe_ttm", "pb", "total_mv",
    "turnover_rate", "ma_bull", "chg_20", "rsi_12", "macd_hist", "vol_ratio",
]

#: 数值型字段(可排序 / 可区间筛选)
NUMERIC_FIELDS = [
    f["key"] for f in FILTER_FIELDS if f["type"] == "range"
] + [
    "price", "change_pct", "volume", "amount", "market_cap",
    "ma5", "ma10", "ma20", "ma60", "total_mv", "circ_mv",
]

#: 布尔型字段(开关)
FLAG_FIELDS = [f["key"] for f in FILTER_FIELDS if f["type"] == "flag"]

#: 估值分位窗口(交易日数);None 表示用全部可用历史
VALUATION_PERCENTILE_WINDOWS: dict[str, int | None] = {"1y": 244, "3y": None}


#: 分位结果列名
PERCENTILE_COLUMNS = ["pe_pct_1y", "pe_pct_3y", "pb_pct_1y", "pb_pct_3y"]

# 用 RLock:build_factor_panel 在持锁状态下还会去取估值分位缓存(同线程重入)
_CACHE_LOCK = threading.RLock()


# ---------------------------------------------------------------------------
# 数据读取
# ---------------------------------------------------------------------------
def _connect():
    """复用 db 层的线程内连接,避免每次新建 SQLite 连接。"""
    import db

    return db.get_connection()


def _latest_trade_date(conn) -> str | None:
    row = conn.execute("SELECT MAX(date) FROM stock_daily").fetchone()
    return row[0] if row and row[0] else None


def _recent_dates(conn, trade_date: str, count: int) -> list[str]:
    rows = conn.execute(
        "SELECT DISTINCT date FROM stock_daily WHERE date <= ? ORDER BY date DESC LIMIT ?",
        (trade_date, count),
    ).fetchall()
    return [r[0] for r in rows]


def _load_daily_wide(conn, start_date: str, end_date: str) -> dict[str, pd.DataFrame]:
    """读取日线并转成 ``{列名: DataFrame(日期 × 代码)}`` 的宽表。"""
    frame = pd.read_sql_query(
        "SELECT code, date, close, high, low, volume FROM stock_daily "
        "WHERE date >= ? AND date <= ?",
        conn,
        params=(start_date, end_date),
    )
    if frame.empty:
        return {}
    wide: dict[str, pd.DataFrame] = {}
    for column in ("close", "high", "low", "volume"):
        pivot = frame.pivot(index="date", columns="code", values=column)
        pivot.index = pd.to_datetime(pivot.index)
        pivot = pivot.sort_index()
        wide[column] = pivot.astype("float64")
    return wide


def _last_valid(frame: pd.DataFrame) -> pd.Series:
    """每个 code 取该列最后一个非空值(跨日期)。"""
    return frame.ffill().iloc[-1]


def _load_valuation(conn, trade_date: str, lookback_dates: list[str]) -> pd.DataFrame:
    """取最近几个交易日的估值快照,每列各取最后一个非空值。

    ``stock_daily_basic`` 的填充并不整齐(比如某天有 PE 没换手率),
    逐列取"最后一个有值的日期"比死盯某一天稳。
    """
    if not lookback_dates:
        return pd.DataFrame()
    placeholders = ",".join("?" for _ in lookback_dates)
    frame = pd.read_sql_query(
        "SELECT code, date, pe_ttm, pb, total_mv, circ_mv, turnover_rate "
        f"FROM stock_daily_basic WHERE date IN ({placeholders})",
        conn,
        params=list(lookback_dates),
    )
    if frame.empty:
        return pd.DataFrame()
    frame = frame.sort_values(["code", "date"])
    out = pd.DataFrame(index=pd.Index(sorted(frame["code"].unique()), name="code"))
    for column in ("pe_ttm", "pb", "total_mv", "circ_mv", "turnover_rate"):
        if column in frame.columns:
            pivot = frame.pivot(index="code", columns="date", values=column)
            pivot = pivot.reindex(columns=sorted(pivot.columns))
            out[column] = pivot.ffill(axis=1).iloc[:, -1] if not pivot.empty else np.nan
        else:
            out[column] = np.nan
    out.index.name = "code"
    return out


def _load_performance(conn) -> pd.DataFrame:
    """取 ``stock_performance`` 里每个 code 的最新报告期。"""
    try:
        frame = pd.read_sql_query(
            "SELECT code, report_date, eps, revenue, yoy_revenue, net_profit, "
            "yoy_net_profit, bvps, roe, gross_margin, net_margin, debt_ratio "
            "FROM stock_performance",
            conn,
        )
    except Exception as exc:  # noqa: BLE001 —— 表还没建时不该拖垮整个面板
        logger.warning("读取 stock_performance 失败: %s", exc)
        return pd.DataFrame()
    if frame.empty:
        return pd.DataFrame()
    frame = frame.sort_values(["code", "report_date"])
    latest = frame.groupby("code").tail(1).set_index("code")
    latest.index.name = "code"
    return latest


def _load_basic(conn) -> pd.DataFrame:
    frame = pd.read_sql_query(
        "SELECT code, name, industry, status, list_date FROM stock_basic", conn
    )
    if frame.empty:
        return pd.DataFrame()
    frame = frame.set_index("code")
    frame.index.name = "code"
    return frame


# ---------------------------------------------------------------------------
# 技术面计算
# ---------------------------------------------------------------------------
def _streak(flags: pd.DataFrame) -> pd.DataFrame:
    """每行结尾处连续 True 的个数(连阳天数这类指标)。"""
    array = flags.to_numpy(dtype=bool)
    counts = np.zeros(array.shape[1], dtype="float64")
    out = np.zeros(array.shape, dtype="float64")
    for index in range(array.shape[0]):
        counts = np.where(array[index], counts + 1.0, 0.0)
        out[index] = counts
    return pd.DataFrame(out, index=flags.index, columns=flags.columns)


def _rsi(close: pd.DataFrame, window: int) -> pd.DataFrame:
    """Wilder 平滑 RSI。"""
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / window, adjust=False, min_periods=window).mean()
    avg_loss = loss.ewm(alpha=1.0 / window, adjust=False, min_periods=window).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    result = 100.0 - 100.0 / (1.0 + rs)
    # 全程无下跌(avg_loss = 0)时 RSI 定义为 100
    result = result.where(avg_loss.notna() & (avg_loss != 0), np.nan)
    result = result.mask((avg_loss == 0) & avg_gain.notna(), 100.0)
    return result


def _compute_technical(wide: dict[str, pd.DataFrame]) -> dict[str, pd.Series]:
    """由日线宽表算出所有技术面指标(返回每个指标的最后一期截面)。"""
    close, high, low = wide["close"], wide["high"], wide["low"]
    volume = wide["volume"]

    factors: dict[str, pd.DataFrame] = {}

    # ---- 均线与趋势 ----
    for window in (5, 10, 20, 60):
        factors[f"ma{window}"] = close.rolling(window, min_periods=max(2, window // 2)).mean()
    ma5, ma10, ma20, ma60 = (factors[f"ma{w}"] for w in (5, 10, 20, 60))
    factors["ma_bull"] = (ma5 > ma10) & (ma10 > ma20) & (ma20 > ma60)
    factors["above_ma20"] = close > ma20
    factors["above_ma60"] = close > ma60
    factors["bias_ma20"] = (close / ma20 - 1.0) * 100.0
    factors["ma20_slope"] = (ma20 / ma20.shift(5) - 1.0) * 100.0

    # ---- 动量与区间收益 ----
    for window in (5, 20, 60):
        factors[f"chg_{window}"] = close.pct_change(window) * 100.0
    high60 = high.rolling(60, min_periods=30).max()
    low60 = low.rolling(60, min_periods=30).min()
    factors["pos_60"] = (close - low60) / (high60 - low60).replace(0.0, np.nan) * 100.0
    # 距 60 日高点回撤:收盘价相对窗口内最高收盘价的位置
    close_peak60 = close.rolling(60, min_periods=30).max()
    drawdown = (close / close_peak60 - 1.0) * 100.0
    factors["dd_60"] = drawdown
    # 60 日最大回撤:窗口内最深的"峰 → 谷"跌幅(取回撤序列的 60 日最小值)
    factors["max_dd_60"] = drawdown.rolling(60, min_periods=30).min()

    # ---- 摆动指标 ----
    for window in (6, 12, 24):
        factors[f"rsi_{window}"] = _rsi(close, window)
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    dif = ema12 - ema26
    dea = dif.ewm(span=9, adjust=False).mean()
    factors["macd_dif"] = dif
    factors["macd_dea"] = dea
    factors["macd_hist"] = (dif - dea) * 2.0
    low9 = low.rolling(9, min_periods=5).min()
    high9 = high.rolling(9, min_periods=5).max()
    rsv = (close - low9) / (high9 - low9).replace(0.0, np.nan) * 100.0
    k = rsv.ewm(alpha=1.0 / 3.0, adjust=False).mean()
    d = k.ewm(alpha=1.0 / 3.0, adjust=False).mean()
    factors["kdj_k"] = k
    factors["kdj_d"] = d
    factors["kdj_j"] = 3.0 * k - 2.0 * d

    # ---- 量能与波动 ----
    # DB 里 volume 单位是股,统一换成手(除以 100)
    volume_hand = volume / 100.0
    factors["volume"] = volume_hand
    factors["vol_ratio"] = volume_hand / volume_hand.rolling(5, min_periods=2).mean()
    amount = close * volume  # 元(DB 的 amount 列全为 NULL,这里估算)
    factors["amount"] = amount
    factors["amount_ratio"] = amount / amount.rolling(5, min_periods=2).mean()
    returns = close.pct_change()
    factors["vol_annual_20"] = (
        returns.rolling(20, min_periods=10).std() * np.sqrt(TRADING_DAYS_PER_YEAR) * 100.0
    )
    factors["up_streak"] = _streak(close.diff() > 0)

    return {key: frame.iloc[-1] for key, frame in factors.items()}


# ---------------------------------------------------------------------------
# 面板构建
# ---------------------------------------------------------------------------
def build_factor_panel(trade_date: str | None = None) -> pd.DataFrame:
    """构建全市场因子面板(不读缓存)。

    :return: ``code`` 为索引的宽表,列含行情 / 估值 / 财报 / 技术面全部因子。
    """
    conn = _connect()
    trade_date = trade_date or _latest_trade_date(conn)
    if not trade_date:
        return pd.DataFrame()

    dates = _recent_dates(conn, trade_date, FACTOR_LOOKBACK)
    if not dates:
        return pd.DataFrame()
    start_date = min(dates)

    started = time.time()
    wide = _load_daily_wide(conn, start_date, trade_date)
    if not wide:
        return pd.DataFrame()
    logger.info("因子面板: 日线宽表 %s, 耗时 %.1fs", {k: v.shape for k, v in wide.items()},
                time.time() - started)

    technical = _compute_technical(wide)
    panel = pd.DataFrame(technical)
    panel.index.name = "code"

    # ---- 行情截面 ----
    close = wide["close"].iloc[-1]
    panel["price"] = close
    prev_close = wide["close"].iloc[-2] if len(wide["close"]) > 1 else close
    panel["change_pct"] = (close / prev_close - 1.0) * 100.0

    # ---- 估值与规模 ----
    valuation = _load_valuation(conn, trade_date, dates[:5])
    if not valuation.empty:
        valuation = valuation.reindex(panel.index)
        panel["pe_ttm"] = valuation["pe_ttm"]
        panel["pb"] = valuation["pb"]
        panel["total_mv"] = valuation["total_mv"]
        panel["circ_mv"] = valuation["circ_mv"]
        panel["turnover_rate"] = valuation["turnover_rate"]
    # 盈利收益率 EP = 1 / PE × 100(PE ≤ 0 无意义,置空)
    pe = pd.to_numeric(panel.get("pe_ttm"), errors="coerce")
    panel["ep"] = (100.0 / pe.where(pe > 0))
    # 市值(亿)便于阅读与筛选
    panel["total_mv_yi"] = panel["total_mv"] / 1e8
    panel["circ_mv_yi"] = panel["circ_mv"] / 1e8

    # ---- 估值历史百分位(当前 PE/PB 在历史序列里的位置)----
    percentiles = get_valuation_percentiles(panel)
    for column in PERCENTILE_COLUMNS:
        panel[column] = (
            percentiles.reindex(panel.index)[column] if column in percentiles else np.nan
        )

    # ---- 财报基本面 ----
    performance = _load_performance(conn)
    if not performance.empty:
        performance = performance.reindex(panel.index)
        for column in ("eps", "yoy_revenue", "yoy_net_profit", "bvps", "roe",
                       "gross_margin", "net_margin", "debt_ratio"):
            if column in performance.columns:
                panel[column] = performance[column]
        if "report_date" in performance.columns:
            panel["report_date"] = performance["report_date"]

    # ---- 名称 / 行业 / ST 标记 ----
    basic = _load_basic(conn)
    if not basic.empty:
        basic = basic.reindex(panel.index)
        panel["name"] = basic["name"]
        panel["industry"] = basic["industry"]
        panel["status"] = basic["status"]
        panel["is_st"] = basic["name"].astype("string").str.contains("ST", na=False)

    panel["trade_date"] = trade_date
    panel["built_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    logger.info("因子面板完成: %d 行 × %d 列, 耗时 %.1fs", len(panel), panel.shape[1],
                time.time() - started)
    return panel


# ---------------------------------------------------------------------------
# 缓存
# ---------------------------------------------------------------------------
def _cache_path(trade_date: str) -> Path:
    return FACTOR_CACHE_DIR / f"panel_v{FACTOR_PANEL_VERSION}_{trade_date}.pkl"


def _cache_meta_path(trade_date: str) -> Path:
    return FACTOR_CACHE_DIR / f"panel_v{FACTOR_PANEL_VERSION}_{trade_date}.json"


def get_factor_panel(force: bool = False, trade_date: str | None = None) -> pd.DataFrame:
    """取因子面板(带缓存)。缓存按交易日分文件,4 小时内复用。

    首次计算约 10-40 秒(取决于机器与 DB 体积),之后是秒级。
    """
    with _CACHE_LOCK:
        conn = _connect()
        resolved = trade_date or _latest_trade_date(conn)
        if not resolved:
            return pd.DataFrame()

        path = _cache_path(resolved)
        meta_path = _cache_meta_path(resolved)
        if not force and path.is_file() and meta_path.is_file():
            age = time.time() - path.stat().st_mtime
            if age < FACTOR_CACHE_TTL:
                try:
                    panel = pd.read_pickle(path)
                    logger.info("因子面板命中缓存: %s (%.0f 秒前)", resolved, age)
                    return panel
                except Exception as exc:  # noqa: BLE001 —— 缓存坏了就重算
                    logger.warning("因子面板缓存读取失败,重算: %s", exc)

        panel = build_factor_panel(resolved)
        if panel.empty:
            return panel
        try:
            FACTOR_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            panel.to_pickle(path)
            meta_path.write_text(
                json.dumps(
                    {
                        "trade_date": resolved,
                        "rows": int(len(panel)),
                        "columns": int(panel.shape[1]),
                        "built_at": panel["built_at"].iloc[0] if "built_at" in panel else "",
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("因子面板缓存写入失败: %s", exc)
        return panel


def clear_factor_cache() -> None:
    """清空因子面板缓存(行情同步后调用)。"""
    if not FACTOR_CACHE_DIR.is_dir():
        return
    for path in FACTOR_CACHE_DIR.glob("panel_*"):
        try:
            path.unlink()
        except OSError:  # pragma: no cover
            pass
    percentile_cache = FACTOR_CACHE_DIR / f"valuation_percentiles_v{FACTOR_PANEL_VERSION}.pkl"
    if percentile_cache.is_file():
        try:
            percentile_cache.unlink()
        except OSError:  # pragma: no cover
            pass


# ---------------------------------------------------------------------------
# 估值历史百分位
# ---------------------------------------------------------------------------
def _trading_dates(conn) -> set[str]:
    """取真实交易日集合。

    估值快照表 ``stock_daily_basic`` 里混了周末/节假日的"前值填充"行
    (同一个交易日的价格会被重复写成 3 条),直接拿来当历史样本会让
    "近 1 年"窗口实际只覆盖约 8 个月,而且重复样本会扭曲分位。
    这里统一按交易日过滤。

    两个来源取并集:``trade_calendar`` 是日历表(可能没同步到最新),
    ``stock_daily`` 是实际有成交的日期;任一单独用都可能漏掉一段历史。
    """
    dates: set[str] = set()
    for sql in (
        "SELECT date FROM trade_calendar WHERE is_open = 1",
        "SELECT DISTINCT date FROM stock_daily",
    ):
        try:
            rows = pd.read_sql_query(sql, conn)
        except Exception:  # pragma: no cover - 表不存在时降级
            continue
        if not rows.empty:
            dates.update(rows["date"].astype(str).tolist())
    return dates


def _load_valuation_matrices(conn) -> tuple[np.ndarray, np.ndarray, list[str], list[str]]:
    """把 ``stock_daily_basic`` 的 PE/PB 历史读成"日期 × 股票"矩阵。

    返回 ``(pe_matrix, pb_matrix, dates, codes)``。矩阵里缺失的位置是 NaN。
    只保留真实交易日(见 :func:`_trading_dates`)。
    走 ``category`` dtype + factorize,避免 590 万行字符串把内存打爆。
    """
    frame = pd.read_sql_query(
        "SELECT code, date, pe_ttm, pb FROM stock_daily_basic",
        conn,
        dtype={"code": "category", "date": "category"},
    )
    if frame.empty:
        empty = np.empty((0, 0), dtype=np.float32)
        return empty, empty, [], []

    trading = _trading_dates(conn)
    if trading:
        frame = frame[frame["date"].astype("string").isin(trading)]
        if frame.empty:
            empty = np.empty((0, 0), dtype=np.float32)
            return empty, empty, [], []

    dates = sorted(frame["date"].astype("string").unique().tolist())
    codes = sorted(frame["code"].astype("string").unique().tolist())
    date_pos = {value: index for index, value in enumerate(dates)}
    code_pos = {value: index for index, value in enumerate(codes)}

    date_idx = frame["date"].astype("string").map(date_pos).to_numpy(dtype=np.int64)
    code_idx = frame["code"].astype("string").map(code_pos).to_numpy(dtype=np.int64)

    pe_matrix = np.full((len(dates), len(codes)), np.nan, dtype=np.float32)
    pb_matrix = np.full((len(dates), len(codes)), np.nan, dtype=np.float32)
    pe_matrix[date_idx, code_idx] = frame["pe_ttm"].to_numpy(dtype=np.float32)
    pb_matrix[date_idx, code_idx] = frame["pb"].to_numpy(dtype=np.float32)
    return pe_matrix, pb_matrix, dates, codes


def _percentile_of_history(
    matrix: np.ndarray, current: np.ndarray, window: int | None
) -> np.ndarray:
    """当前值在历史序列中的百分位(0~100,越低越便宜)。

    定义:``历史里不高于当前值的天数 / 历史有效天数 × 100``。
    只有正数历史值参与(负 PE/PB 代表亏损,不可比)。
    """
    if matrix.size == 0:
        return np.full(current.shape, np.nan, dtype=np.float32)
    history = matrix if window is None else matrix[-window:]
    valid = np.isfinite(history) & (history > 0)
    total = valid.sum(axis=0)
    below = (valid & (history <= current[None, :])).sum(axis=0)
    # 当前值本身必须为正才有分位可言(亏损股 PE 为负,不可比)
    comparable = np.isfinite(current) & (current > 0)
    with np.errstate(invalid="ignore", divide="ignore"):
        result = np.where(
            (total > 0) & comparable,
            below / np.maximum(total, 1) * 100.0,
            np.nan,
        )
    return result.astype(np.float32)


def compute_valuation_percentiles(panel: pd.DataFrame) -> pd.DataFrame:
    """算每只股票的 PE/PB 历史百分位(近 1 年 / 近 3 年)。

    :param panel: 因子面板(需要含 ``pe_ttm`` / ``pb`` 当前值)
    :return: 以 code 为索引、含 ``pe_pct_1y/pe_pct_3y/pb_pct_1y/pb_pct_3y`` 的表
    """
    codes = list(panel.index.astype(str))
    result = pd.DataFrame(index=pd.Index(codes, name="code"))
    for column in PERCENTILE_COLUMNS:
        result[column] = np.nan
    if panel.empty:
        return result

    conn = _connect()
    pe_matrix, pb_matrix, dates, matrix_codes = _load_valuation_matrices(conn)
    if not dates:
        return result

    position = {code: index for index, code in enumerate(matrix_codes)}
    # 面板里的当前值是"最近有值的快照",矩阵里的可能是最新一天 —— 以面板为准
    current_pe = (
        pd.to_numeric(panel.get("pe_ttm"), errors="coerce")
        .reindex(codes)
        .to_numpy(dtype=np.float32)
    )
    current_pb = (
        pd.to_numeric(panel.get("pb"), errors="coerce")
        .reindex(codes)
        .to_numpy(dtype=np.float32)
    )
    # 把矩阵的列顺序对齐到面板的股票顺序
    order = np.array([position.get(code, -1) for code in codes], dtype=np.int64)
    valid = order >= 0
    order_safe = np.where(valid, order, 0)

    for window_key, window in VALUATION_PERCENTILE_WINDOWS.items():
        pe_pct = np.full(len(codes), np.nan, dtype=np.float32)
        pb_pct = np.full(len(codes), np.nan, dtype=np.float32)
        if valid.any():
            pe_pct[valid] = _percentile_of_history(
                pe_matrix[:, order_safe[valid]], current_pe[valid], window
            )
            pb_pct[valid] = _percentile_of_history(
                pb_matrix[:, order_safe[valid]], current_pb[valid], window
            )
        result[f"pe_pct_{window_key}"] = pe_pct
        result[f"pb_pct_{window_key}"] = pb_pct

    logger.info("估值百分位完成: %d 只, 窗口 %s", len(result), list(VALUATION_PERCENTILE_WINDOWS))
    return result


def get_valuation_percentiles(panel: pd.DataFrame) -> pd.DataFrame:
    """取估值百分位(带缓存;财报/估值同步后缓存作废)。"""
    with _CACHE_LOCK:
        path = FACTOR_CACHE_DIR / f"valuation_percentiles_v{FACTOR_PANEL_VERSION}.pkl"
        if path.is_file() and time.time() - path.stat().st_mtime < FACTOR_CACHE_TTL:
            try:
                cached = pd.read_pickle(path)
                if set(PERCENTILE_COLUMNS) <= set(cached.columns):
                    return cached.reindex(panel.index)
            except Exception as exc:  # noqa: BLE001
                logger.warning("估值百分位缓存读取失败,重算: %s", exc)
        result = compute_valuation_percentiles(panel)
        try:
            FACTOR_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            result.to_pickle(path)
        except Exception as exc:  # noqa: BLE001
            logger.warning("估值百分位缓存写入失败: %s", exc)
        return result

# ---------------------------------------------------------------------------
# 个股详情(蜡烛图 + 因子快照)
# ---------------------------------------------------------------------------
def load_stock_detail(code: str, bars: int = 180) -> dict[str, Any]:
    """取单只股票的 K 线与因子快照(给详情抽屉用)。"""
    code = str(code).strip().zfill(6)
    conn = _connect()
    rows = pd.read_sql_query(
        "SELECT date, open, high, low, close, volume, amount "
        "FROM stock_daily WHERE code=? ORDER BY date DESC LIMIT ?",
        conn,
        params=(code, int(bars)),
    )
    if rows.empty:
        return {"code": code, "kline": [], "ma": {}, "factors": {}, "basic": {}}

    frame = rows.sort_values("date").reset_index(drop=True)
    # volume 在库里是"股",这里换成"手",与面板口径一致
    frame["volume"] = frame["volume"] / 100.0
    close = frame["close"]
    ma: dict[str, list[float | None]] = {}
    for window in (5, 10, 20, 60):
        ma[f"ma{window}"] = [
            None if pd.isna(value) else round(float(value), 4)
            for value in close.rolling(window, min_periods=window).mean()
        ]

    panel = get_factor_panel()
    factors: dict[str, Any] = {}
    if code in panel.index:
        row = panel.loc[code]
        factors = {
            key: (None if pd.isna(value) else value)
            for key, value in row.to_dict().items()
            if key not in {"built_at", "trade_date"}
        }

    basic_rows = db_fetch_one_stock(conn, code)
    return {
        "code": code,
        "name": factors.get("name") or basic_rows.get("name", ""),
        "industry": factors.get("industry") or basic_rows.get("industry", ""),
        "kline": [
            {
                "date": str(row["date"]),
                "open": _round(row.get("open")),
                "high": _round(row.get("high")),
                "low": _round(row.get("low")),
                "close": _round(row.get("close")),
                "volume": _round(row.get("volume")),
            }
            for _, row in frame.iterrows()
        ],
        "ma": ma,
        "factors": factors,
        "basic": basic_rows,
    }


def db_fetch_one_stock(conn, code: str) -> dict[str, Any]:
    row = conn.execute(
        "SELECT code, name, industry, list_date, status FROM stock_basic WHERE code=?",
        (code,),
    ).fetchone()
    if row is None:
        return {}
    return {
        "code": row[0],
        "name": row[1],
        "industry": row[2] or "",
        "list_date": row[3] or "",
        "status": row[4] or "",
    }


def _round(value: Any, digits: int = 4) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if np.isnan(number):
        return None
    return round(number, digits)


# ---------------------------------------------------------------------------
# 筛选
# ---------------------------------------------------------------------------
def _as_number(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if np.isnan(number):
        return None
    return number


def apply_filters(panel: pd.DataFrame, filters: dict[str, Any]) -> pd.DataFrame:
    """按筛选条件过滤因子面板。

    ``filters`` 形如 ``{"pe_ttm": {"min": 0, "max": 20}, "ma_bull": {"flag": True}}``。
    规则:
        - 数值区间:该列为空(NaN)的行直接排除 —— 缺数据无法证明满足条件;
        - 布尔开关:``{"flag": true}`` 表示只保留为真的行;
        - 布尔取反:``{"flag": false}`` 表示只保留为假的行。
    """
    result = panel
    for field, spec in (filters or {}).items():
        if field not in result.columns or not isinstance(spec, dict):
            continue
        column = result[field]
        if spec.get("flag") is not None:
            wanted = bool(spec["flag"])
            mask = column.fillna(False).astype(bool) == wanted
            result = result[mask]
            continue
        lower = _as_number(spec.get("min"))
        upper = _as_number(spec.get("max"))
        if lower is None and upper is None:
            continue
        valid = column.notna()
        mask = valid
        if lower is not None:
            mask &= column >= lower
        if upper is not None:
            mask &= column <= upper
        result = result[mask]
    # 负值 PE(亏损)和非正 PB 不具备估值可比性:一旦按估值筛选,就把它们排除
    # (与 CLI 版 screen_stocks 的口径保持一致)。
    for field, positive_key in (("pe_ttm", "pe_ttm"), ("pb", "pb")):
        spec = (filters or {}).get(field)
        if not isinstance(spec, dict):
            continue
        if spec.get("min") is None and spec.get("max") is None:
            continue
        if field in result.columns:
            result = result[result[field] > 0]
    return result


def coverage(panel: pd.DataFrame) -> dict[str, float]:
    """每个筛选字段在当前面板里的非空覆盖率(前端提示"该指标覆盖多少股票")。"""
    total = len(panel)
    if not total:
        return {}
    out: dict[str, float] = {}
    for field in FILTER_FIELDS:
        key = field["key"]
        if key not in panel.columns:
            out[key] = 0.0
            continue
        out[key] = round(float(panel[key].notna().mean()) * 100.0, 1)
    return out


def industries(panel: pd.DataFrame) -> list[str]:
    """面板覆盖的行业列表(前端行业下拉)。"""
    if "industry" not in panel.columns:
        return []
    values = panel["industry"].dropna().astype("string").str.strip()
    return sorted({v for v in values if v})
