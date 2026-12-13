"""市场宽度 / 情绪指标计算 —— 全部基于本地 SQLite 真实数据。

设计要点:
1. **不落库也能算**,但结果写进 ``market_breadth`` 表,方便前端一次查询拿到
   全部指标 + 历史序列(避免每次请求都跑 13.6M 行的窗口函数)。
2. 涨跌停阈值按板块区分:ST 5% / 主板 10% / 创业板+科创板 20% / 北交所 30%。
   判定留 0.3pct 容差,吸收四舍五入误差(sina 的 close 是 2 位小数)。
3. 成交额本地库为 NULL(新浪 K 线接口不返回),用 ``close * volume`` 估算;
   换手率同理,用 ``Σ(close*volume) / Σ(total_mv)`` 估算总市值口径的换手率。
4. 情绪温度是**技术面**合成(用户选定口径):上涨占比 + 涨跌停净强度 +
   量能分位 + 指数动量,全部映射到 0-100。
"""
from __future__ import annotations

import logging
import math

import pandas as pd

from db import fetch_all, fetch_one, log_sync, upsert

logger = logging.getLogger(__name__)

# 情绪温度的权重(技术面为主,资金面不参与)
WEIGHT_ADVANCE = 0.35      # 上涨家数占比
WEIGHT_LIMIT = 0.20        # 涨跌停净强度
WEIGHT_VOLUME = 0.20       # 成交额分位
WEIGHT_MOMENTUM = 0.25     # 指数动量

# 量能/换手率分位的回看窗口(交易日)
PERCENTILE_WINDOW = 120
# 推断个股涨跌幅上限时使用的历史极值窗口(交易日)
# 要足够长,才能跨越 ST 状态变化(摘帽 / 戴帽),否则会把 10% 票误判成 5%
LIMIT_INFER_WINDOW = 250
# 指数动量回看窗口(交易日)
MOMENTUM_SHORT = 5
MOMENTUM_LONG = 20
# 回撤计算的回看窗口
DRAWDOWN_WINDOW = 20

# 主表与基准指数
BENCHMARK_INDEX = "000300"


# ---------------------------------------------------------------------------
# 情绪温度
# ---------------------------------------------------------------------------
def _clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    """把数值夹到 [low, high]。"""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return 50.0
    return max(low, min(high, value))


def _sentiment_level(score: float) -> str:
    """情绪温度分档。"""
    if score is None:
        return "未知"
    if score < 20:
        return "冰点"
    if score < 40:
        return "偏冷"
    if score < 60:
        return "中性"
    if score < 80:
        return "偏热"
    return "过热"


def compute_sentiment(row: pd.Series) -> tuple[float, str]:
    """由一行市场宽度数据算出情绪温度 (0-100)。

    四个分项各自映射到 0-100 后加权:

    * **上涨占比**    直接就是 0-100(涨 100% 家 → 100 分)。
    * **涨跌停净强度** ``(涨停 - 跌停) / 总家数`` 放大 500 倍后夹到 0-100。
    * **量能分位**    成交额在过去 120 日的分位,直接就是 0-100。
    * **指数动量**    沪深300 近 5 日涨跌幅,±3% 映射到 0-100。

    缺项时按剩余权重归一化(而不是当作 50 分),避免某个分项缺失把整体拉向中性。
    """
    parts: list[tuple[float, float]] = []  # (权重, 得分)

    advance_ratio = row.get("advance_ratio")
    if advance_ratio is not None and not pd.isna(advance_ratio):
        parts.append((WEIGHT_ADVANCE, _clamp(float(advance_ratio))))

    total = row.get("total_stocks")
    lim_up = row.get("limit_up_count")
    lim_dn = row.get("limit_down_count")
    if total and not pd.isna(total) and lim_up is not None and not pd.isna(lim_up):
        net_strength = (float(lim_up) - float(lim_dn)) / float(total) * 500.0
        parts.append((WEIGHT_LIMIT, _clamp(net_strength)))

    amount_pct = row.get("amount_percentile")
    if amount_pct is not None and not pd.isna(amount_pct):
        parts.append((WEIGHT_VOLUME, _clamp(float(amount_pct))))

    chg5 = row.get("index_chg_5d")
    if chg5 is not None and not pd.isna(chg5):
        # ±3% → 0~100,50 分对应 0%
        parts.append((WEIGHT_MOMENTUM, _clamp(50.0 + float(chg5) / 3.0 * 50.0)))

    if not parts:
        return 50.0, "未知"

    total_weight = sum(w for w, _ in parts)
    score = sum(w * s for w, s in parts) / total_weight
    score = round(_clamp(score), 2)
    return score, _sentiment_level(score)


# ---------------------------------------------------------------------------
# 主计算
# ---------------------------------------------------------------------------
def _fetch_breadth_rows(start_date: str, infer_start: str) -> list[dict]:
    """跑窗口函数,算出每日的涨跌家数 / 涨跌停 / 成交额 / 换手率。

    :param start_date: 实际计算区间起点
    :param infer_start: 推断个股涨跌幅上限所用的历史区间起点(必须早于 start_date)

    涨跌停阈值的推导逻辑:
        1. **先按板块定基础档位**:主板 10% / 创业板+科创板 20% / 北交所 30%。
           ⚠️ ST 股的涨跌幅限制**跟着板块走**:创业板/科创板 ST 是 20%、北交所 ST 是 30%,
           只有**主板** ST 才是 5%。
        2. **主板 ST 降到 5%**:仅当该股近窗口内完全没碰到过 10% 档、却多次碰到 5% 档,
           才认定它当前确实被限制在 5%。这样能排除"曾经 ST、现已摘帽"的票
           (如 002501 现名 *ST利源,但 2026-12-04 当日实际跌 9.91%,是 10% 限制)。
    """
    sql = """
    WITH raw AS (
      SELECT d.code, d.date, d.close, d.volume,
             (d.close - LAG(d.close) OVER w) / NULLIF(LAG(d.close) OVER w, 0) * 100 AS pct,
             dbv.total_mv
      FROM stock_daily d
      LEFT JOIN stock_daily_basic dbv ON dbv.code = d.code AND dbv.date = d.date
      WHERE d.date >= ?
      WINDOW w AS (PARTITION BY d.code ORDER BY d.date)
    ),
    -- 每只股票的"触板分布":用它判断该股实际被限制在哪个档位。
    -- 不用 ST 名称:stock_basic.name 是**当前**名称,历史上 ST 状态会变,
    -- 实测 002501 现名 *ST利源,但 2026-12-04 当日实际跌 9.91%(10% 限制)。
    -- 也不用单纯的历史极值:一个从未涨过 9% 的主板票会被误判成 5% 档。
    -- 判据:窗口内**完全没碰到过 10% 档**,却多次碰到 5% 档 → 它被限制在 5%。
    stat AS (
      SELECT code,
             SUM(CASE WHEN ABS(pct) BETWEEN 4.4 AND 5.6 THEN 1 ELSE 0 END) AS n5,
             SUM(CASE WHEN ABS(pct) BETWEEN 9.4 AND 10.6 THEN 1 ELSE 0 END) AS n10,
             SUM(CASE WHEN ABS(pct) BETWEEN 19.4 AND 20.6 THEN 1 ELSE 0 END) AS n20,
             SUM(CASE WHEN ABS(pct) BETWEEN 29.4 AND 30.6 THEN 1 ELSE 0 END) AS n30
      FROM raw WHERE pct IS NOT NULL GROUP BY code
    ),
    w AS (
      SELECT r.code, r.date, r.close, r.volume, r.pct, r.total_mv,
             -- 涨跌幅上限档位:
             --   创业板/科创板 → 20%（⚠️ ST 股也是 20%，不是 5%）
             --   北交所       → 30%（ST 股同样 30%）
             --   主板         → 10%；若是 ST 且近期完全没碰到过 10% 档
             --                  (说明当前确实被限制在 5%)→ 降级到 5%
             CASE
               WHEN r.code LIKE '30%' OR r.code LIKE '68%' THEN 20.0
               WHEN r.code LIKE '4%' OR r.code LIKE '8%' OR r.code LIKE '92%' THEN 30.0
               WHEN b.name LIKE '%ST%'
                    AND COALESCE(s.n10, 0) = 0
                    AND COALESCE(s.n5, 0) >= 3 THEN 5.0
               ELSE 10.0
             END AS lim
      FROM raw r
      LEFT JOIN stat s ON s.code = r.code
      LEFT JOIN stock_basic b ON b.code = r.code
    )
    SELECT date,
           COUNT(*) AS total_stocks,
           SUM(CASE WHEN pct > 0.05 THEN 1 ELSE 0 END) AS up_count,
           SUM(CASE WHEN pct < -0.05 THEN 1 ELSE 0 END) AS down_count,
           SUM(CASE WHEN pct IS NULL OR ABS(pct) <= 0.05 THEN 1 ELSE 0 END) AS flat_count,
           SUM(CASE WHEN pct >= lim - 0.3 THEN 1 ELSE 0 END) AS limit_up_count,
           SUM(CASE WHEN pct <= -lim + 0.3 THEN 1 ELSE 0 END) AS limit_down_count,
           SUM(close * volume) / 1e8 AS turnover_amount,
           SUM(close * volume) / NULLIF(SUM(total_mv), 0) * 100 AS avg_turnover_rate
    FROM w
    WHERE date >= ?
    GROUP BY date ORDER BY date
    """
    return [dict(r) for r in fetch_all(sql, (infer_start, start_date))]


def _fetch_index_momentum(start_date: str) -> dict[str, dict]:
    """沪深300 的动量指标:近 5/20 日涨跌幅 + 20 日回撤。

    从 ``start_date`` 往前多取 ``MOMENTUM_LONG`` 根,保证区间首日也能算出
    5 日 / 20 日涨跌幅(需要区间外的基准收盘价)。
    """
    # 先定位 start_date 往前第 MOMENTUM_LONG 个交易日的日期
    anchor = fetch_one(
        "SELECT date FROM index_daily WHERE code=? AND date < ? "
        "ORDER BY date DESC LIMIT 1 OFFSET ?",
        (BENCHMARK_INDEX, start_date, MOMENTUM_LONG - 1),
    )
    query_start = anchor["date"] if anchor else start_date

    rows = fetch_all(
        "SELECT date, close FROM index_daily WHERE code=? AND date >= ? ORDER BY date",
        (BENCHMARK_INDEX, query_start),
    )
    if len(rows) < 2:
        return {}
    closes = [(r["date"], float(r["close"])) for r in rows if r["close"] is not None]
    out: dict[str, dict] = {}
    for i, (date, close) in enumerate(closes):
        item: dict = {}
        if i >= MOMENTUM_SHORT:
            base = closes[i - MOMENTUM_SHORT][1]
            item["index_chg_5d"] = (close - base) / base * 100 if base else None
        if i >= MOMENTUM_LONG:
            base = closes[i - MOMENTUM_LONG][1]
            item["index_chg_20d"] = (close - base) / base * 100 if base else None
            window = [c for _, c in closes[max(0, i - DRAWDOWN_WINDOW + 1): i + 1]]
            peak = max(window) if window else close
            item["index_drawdown"] = (close - peak) / peak * 100 if peak else None
        out[date] = item
    return out


def compute_market_breadth(start_date: str | None = None) -> list[dict]:
    """计算指定起始日期之后的市场宽度指标(含情绪温度),返回待落库的记录列表。

    :param start_date: ``'YYYY-MM-DD'``;``None`` 表示自动回溯
                       (``PERCENTILE_WINDOW + MOMENTUM_LONG`` 个交易日)
    """
    if start_date is None:
        # 多取一段,保证分位窗口和动量窗口有足够的历史
        rows = fetch_all(
            "SELECT DISTINCT date FROM stock_daily ORDER BY date DESC LIMIT ?",
            (PERCENTILE_WINDOW + MOMENTUM_LONG + 10,),
        )
        dates = sorted(r["date"] for r in rows)
        if not dates:
            return []
        start_date = dates[0]

    # 推断个股涨跌幅上限需要更长的历史(跨越 ST 状态变化),单独取一段
    infer_rows = fetch_all(
        "SELECT DISTINCT date FROM stock_daily WHERE date < ? ORDER BY date DESC LIMIT ?",
        (start_date, LIMIT_INFER_WINDOW),
    )
    infer_dates = sorted(r["date"] for r in infer_rows)
    infer_start = infer_dates[0] if infer_dates else start_date

    raw_rows = _fetch_breadth_rows(start_date, infer_start)
    if not raw_rows:
        return []

    df = pd.DataFrame(raw_rows)
    momentum = _fetch_index_momentum(start_date)

    # 量能分位:当前值在过去 PERCENTILE_WINDOW 个交易日的百分位
    df["amount_percentile"] = (
        df["turnover_amount"]
        .rolling(window=PERCENTILE_WINDOW, min_periods=20)
        .apply(lambda s: float((s <= s.iloc[-1]).sum()) / len(s) * 100.0, raw=False)
    )
    df["turnover_percentile"] = (
        df["avg_turnover_rate"]
        .rolling(window=PERCENTILE_WINDOW, min_periods=20)
        .apply(lambda s: float((s <= s.iloc[-1]).sum()) / len(s) * 100.0, raw=False)
    )

    # 指数动量
    df["index_chg_5d"] = df["date"].map(lambda d: momentum.get(d, {}).get("index_chg_5d"))
    df["index_chg_20d"] = df["date"].map(lambda d: momentum.get(d, {}).get("index_chg_20d"))
    df["index_drawdown"] = df["date"].map(lambda d: momentum.get(d, {}).get("index_drawdown"))

    # 上涨占比
    df["advance_ratio"] = (
        df["up_count"] / df["total_stocks"].replace(0, pd.NA) * 100
    ).astype(float)

    # 融资余额(亿元)与杠杆水平
    margin_rows = fetch_all("SELECT date, margin_balance FROM margin_market")
    margin_map = {r["date"]: r["margin_balance"] for r in margin_rows}
    df["margin_balance"] = df["date"].map(lambda d: margin_map.get(d))

    mv_rows = fetch_all(
        "SELECT date, SUM(total_mv) AS mv FROM stock_daily_basic GROUP BY date"
    )
    mv_map = {r["date"]: r["mv"] for r in mv_rows}
    # 杠杆水平:融资余额(亿元) / 总市值(元)*100
    # ⚠️ 单位换算:亿元 -> 元 要 ×1e8,否则结果会差 1e8 量级
    df["margin_to_mv"] = [
        (mb * 1e8 / mv * 100.0) if (mb is not None and mv) else None
        for mb, mv in zip(df["margin_balance"], df["date"].map(mv_map))
    ]

    # 情绪温度
    sentiments = df.apply(compute_sentiment, axis=1)
    df["sentiment"] = [s[0] for s in sentiments]
    df["sentiment_level"] = [s[1] for s in sentiments]

    out_cols = [
        "date", "total_stocks", "up_count", "down_count", "flat_count",
        "advance_ratio", "limit_up_count", "limit_down_count",
        "turnover_amount", "avg_turnover_rate",
        "amount_percentile", "turnover_percentile",
        "index_chg_5d", "index_chg_20d", "index_drawdown",
        "margin_balance", "margin_to_mv",
        "sentiment", "sentiment_level",
    ]
    return df[out_cols].to_dict(orient="records")


def sync_market_breadth(start_date: str | None = None) -> dict:
    """计算市场宽度指标并 upsert 到 ``market_breadth`` 表。"""
    try:
        records = compute_market_breadth(start_date)
    except Exception as exc:  # noqa: BLE001
        logger.exception("sync_market_breadth: 计算失败: %s", exc)
        log_sync("breadth", "failed", message=str(exc))
        return {"updated": 0, "failed": 1}

    if not records:
        log_sync("breadth", "failed", message="no records computed")
        return {"updated": 0, "failed": 0}

    try:
        written = upsert("market_breadth", records, key_columns=["date"])
    except Exception as exc:  # noqa: BLE001
        logger.exception("sync_market_breadth: upsert 失败: %s", exc)
        log_sync("breadth", "failed", message=str(exc))
        return {"updated": 0, "failed": 1}

    latest = records[-1]
    log_sync(
        "breadth", "success",
        target_date=str(latest["date"]),
        rows_affected=written,
        message=(
            f"rows={len(records)} sentiment={latest.get('sentiment')} "
            f"level={latest.get('sentiment_level')}"
        ),
    )
    return {
        "updated": written,
        "failed": 0,
        "rows": len(records),
        "latest_date": str(latest["date"]),
    }
