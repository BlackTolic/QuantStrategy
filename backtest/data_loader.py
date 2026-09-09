"""回测数据加载层。

把 SQLite 里的 ``stock_daily`` / ``index_daily`` / ``stock_basic`` / ``stock_daily_basic``
转换成回测引擎需要的 pandas DataFrame。所有函数都是只读的、纯 IO,不做计算。
"""
from __future__ import annotations

import logging
from typing import Final

import pandas as pd

from db.sqlite_db import fetch_all, fetch_one

logger: Final = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 列名规范(回测引擎内部使用的标准列名)
# ---------------------------------------------------------------------------
DAILY_COLUMNS: Final[list[str]] = [
    "open", "high", "low", "close", "volume", "amount",
]


def _normalize_code(code: str | int) -> str:
    """统一代码为 6 位字符串,避免前导零丢失。"""
    return str(code).strip().zfill(6)


def _rows_to_df(rows: list, columns: list[str]) -> pd.DataFrame:
    """把 sqlite3.Row 列表转成指定列的 DataFrame,缺失列自动 NaN。"""
    if not rows:
        return pd.DataFrame(columns=columns)
    data = {col: [r[col] if col in r.keys() else None for r in rows] for col in columns}
    return pd.DataFrame(data)


# ---------------------------------------------------------------------------
# 公共加载函数
# ---------------------------------------------------------------------------
def load_stock_daily(code: str, start: str, end: str) -> pd.DataFrame:
    """加载单只股票的日线数据。

    Args:
        code: 6 位股票代码,允许传入整数 / 缺前导零的字符串,内部归一。
        start: 起始日期(包含),``YYYY-MM-DD``。
        end: 结束日期(包含),``YYYY-MM-DD``。

    Returns:
        DataFrame,index 为 ``DatetimeIndex(date)``,列为
        ``[open, high, low, close, volume, amount]``,NaN 行已 drop。
        当数据库无数据时返回空 DataFrame(列结构仍正确)。
    """
    code = _normalize_code(code)
    logger.debug("load_stock_daily code=%s start=%s end=%s", code, start, end)
    rows = fetch_all(
        """
        SELECT date, open, high, low, close, volume, amount
        FROM stock_daily
        WHERE code = ? AND date BETWEEN ? AND ?
        ORDER BY date
        """,
        (code, start, end),
    )
    df = _rows_to_df(rows, ["date", *DAILY_COLUMNS])
    if df.empty:
        return pd.DataFrame(columns=DAILY_COLUMNS).astype(float)
    df["date"] = pd.to_datetime(df["date"])
    df = df.set_index("date").sort_index()
    df = df.dropna(how="all")
    return df


def load_index_daily(code: str, start: str, end: str) -> pd.DataFrame:
    """加载指数日线,字段同股票。返回空表时调用方应自行兜底。"""
    code = _normalize_code(code)
    logger.debug("load_index_daily code=%s start=%s end=%s", code, start, end)
    rows = fetch_all(
        """
        SELECT date, open, high, low, close, volume, amount
        FROM index_daily
        WHERE code = ? AND date BETWEEN ? AND ?
        ORDER BY date
        """,
        (code, start, end),
    )
    df = _rows_to_df(rows, ["date", *DAILY_COLUMNS])
    if df.empty:
        return pd.DataFrame(columns=DAILY_COLUMNS).astype(float)
    df["date"] = pd.to_datetime(df["date"])
    df = df.set_index("date").sort_index()
    df = df.dropna(how="all")
    return df


def load_universe(start: str, end: str, min_list_days: int = 60) -> list[str]:
    """返回回测期初已经上市 ≥ min_list_days 天的股票 code 列表。

    规则:
    - ``list_date <= start``(期初已上市)
    - ``list_date <= today - min_list_days``(至少有 min_list_days 上市历史)
    - 状态为 listed(忽略 suspended / delisted)
    """
    logger.debug("load_universe start=%s end=%s min_list_days=%s", start, end, min_list_days)
    rows = fetch_all(
        """
        SELECT code FROM stock_basic
        WHERE list_date IS NOT NULL
          AND list_date <= ?
          AND list_date <= date(?, '-' || ? || ' days')
          AND (delist_date IS NULL OR delist_date > ?)
          AND status = 'listed'
        ORDER BY code
        """,
        (start, start, min_list_days, start),
    )
    return [str(r["code"]) for r in rows]


def align_to_trading_days(prices: pd.DataFrame) -> pd.DataFrame:
    """把任意日线序列对齐到连续交易日索引。

    缺失的日期 forward-fill(成交量、金额填 0,价格用前值)。
    内部会推断一个近似的"所有交易日"日历(工作日),因为
    回测引擎不强制依赖 trade_calendar(若库中已有,效果会
    自动与未来扩展的 calendar 同步)。

    Args:
        prices: index 为 ``DatetimeIndex`` 的日线 DataFrame,必须含
            ``open/high/low/close``,最好还有 ``volume/amount``。

    Returns:
        与输入同列的 DataFrame,index 已被重采样到工作日(周一到周五),
        缺失日期已前向填充。
    """
    if prices.empty:
        return prices.copy()

    if not isinstance(prices.index, pd.DatetimeIndex):
        raise TypeError("prices.index must be a DatetimeIndex")

    start = prices.index.min()
    end = prices.index.max()
    if pd.isna(start) or pd.isna(end):
        return prices.copy()

    # 业务日历:工作日(后续可换成 trade_calendar 精确化)
    full_idx = pd.bdate_range(start=start, end=end, freq="B")
    aligned = prices.reindex(full_idx)

    # 价格类用 ffill,成交量 / 金额用 0 填
    price_cols = [c for c in ("open", "high", "low", "close") if c in aligned.columns]
    flow_cols = [c for c in ("volume", "amount") if c in aligned.columns]

    if price_cols:
        aligned[price_cols] = aligned[price_cols].ffill()
    if flow_cols:
        aligned[flow_cols] = aligned[flow_cols].fillna(0.0)

    # 仍然有空值(最前几个交易日没有前值)→ 删掉
    aligned = aligned.dropna(subset=price_cols or None, how="all")
    return aligned


# ---------------------------------------------------------------------------
# Value 策略专用:在 on_bar 触发的按日估值查询
# ---------------------------------------------------------------------------
def fetch_latest_basic(code: str, date: str) -> dict[str, float | None]:
    """取指定日期(含)之前最近一条 ``stock_daily_basic`` 记录。

    用于 ValueStrategy:每个交易日触发一次,只读 1 行,不会成为热点。
    """
    code = _normalize_code(code)
    row = fetch_one(
        """
        SELECT pe_ttm, pb, ps_ttm, pcf, total_mv, turnover_rate
        FROM stock_daily_basic
        WHERE code = ? AND date <= ?
        ORDER BY date DESC
        LIMIT 1
        """,
        (code, date),
    )
    if row is None:
        return {"pe_ttm": None, "pb": None, "ps_ttm": None,
                "pcf": None, "total_mv": None, "turnover_rate": None}
    return {
        "pe_ttm": row["pe_ttm"],
        "pb": row["pb"],
        "ps_ttm": row["ps_ttm"],
        "pcf": row["pcf"],
        "total_mv": row["total_mv"],
        "turnover_rate": row["turnover_rate"],
    }
