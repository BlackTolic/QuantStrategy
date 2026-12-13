"""同步申万行业数据,并由本地个股估值聚合出行业日频估值。

四步:

1. ``sync_industry_meta``          行业清单(一级 31 / 二级 124)+ 一级静态估值快照
2. ``sync_industry_constituents``   行业成分股 + 反填 ``stock_basic.industry``
3. ``_assign_parent_codes``         由成分股重叠度推二级 -> 一级 归属
4. ``sync_industry_index_daily``    行业指数日线(申万官方指数行情)
5. ``build_industry_valuation``     个股估值 -> 行业日频估值(PE/PB/PS 整体法 + 等权 + 分位原料)

⚠️ 口径说明:
    * 行业 PE 采用**整体法**(sum(总市值) / sum(总市值/PE)),与申万/中证指数公司口径一致;
      同时保留**等权平均**(成分股 PE 的简单平均)作为对照,避免巨型股主导。
    * 成分股用**当前**名单回溯历史,存在"当期成分股回溯偏差",页面上会标注。
    * 行业涨跌家数来自 ``stock_daily`` 的前复权收盘价(与估值表存在 1 天错位,
      估值表最新日期通常比行情表晚一天,两个日期分别取各自的最新值)。
"""
from __future__ import annotations

import logging
import socket
import time
from datetime import date, timedelta
from typing import Any, Iterable

import pandas as pd

import db
from . import source_akshare

logger = logging.getLogger(__name__)

# akshare 内部用 requests 且**不设超时**,一旦对端不回数据就永久挂起。
# 这里给 socket 设默认超时(30s),让挂起的请求变成一次异常,由 _retry 兜住。
socket.setdefaulttimeout(30)

# 参与同步的层级(1 = 申万一级,2 = 申万二级)
INDUSTRY_LEVELS: tuple[int, ...] = (1, 2)

# 成分股重叠度低于该比例时,改用"代码前缀"规则推断二级 -> 一级 归属
PARENT_OVERLAP_MIN = 0.5


# ---------------------------------------------------------------------------
# 1. 行业元信息
# ---------------------------------------------------------------------------
def sync_industry_meta(levels: Iterable[int] = INDUSTRY_LEVELS) -> dict[str, Any]:
    """同步行业清单 + 一级行业静态估值快照到 ``industry_info``。"""
    levels = tuple(levels)
    rows: list[dict[str, Any]] = []
    for level in levels:
        df = source_akshare.fetch_sw_industry_list(level)
        if df.empty:
            logger.warning("行业清单为空: level=%s", level)
            continue
        for _, r in df.iterrows():
            rows.append({
                "code": str(r["code"]),
                "name": str(r["name"]),
                "level": level,
                "parent_code": None,
                "stock_count": None,
                "static_pe": None,
                "ttm_pe": None,
                "pb": None,
                "dividend_yield": None,
            })
    if not rows:
        log_status = "failed"
        db.log_sync("industry_meta", log_status, rows_affected=0, message="empty industry list")
        return {"updated": 0, "failed": 1}

    # 一级行业的静态估值快照(乐咕乐股;二级该接口为空,自动跳过)
    snap = source_akshare.fetch_sw_industry_valuation()
    if not snap.empty:
        snap_map = {
            str(r["code"]): r for _, r in snap.iterrows()
        }
        for row in rows:
            hit = snap_map.get(row["code"])
            if hit is None:
                continue
            row["stock_count"] = _opt_int(hit.get("stock_count"))
            row["static_pe"] = _opt_float(hit.get("static_pe"))
            row["ttm_pe"] = _opt_float(hit.get("ttm_pe"))
            row["pb"] = _opt_float(hit.get("pb"))
            row["dividend_yield"] = _opt_float(hit.get("dividend_yield"))

    written = db.upsert(
        "industry_info",
        rows,
        key_columns=["code"],
        # parent_code 由 _assign_parent_codes 维护,这里不覆盖
        update_columns=["name", "level", "stock_count", "static_pe", "ttm_pe", "pb",
                        "dividend_yield"],
    )
    db.log_sync("industry_meta", "success", rows_affected=written,
                message=f"levels={levels} industries={len(rows)}")
    logger.info("sync_industry_meta: industries=%d written=%d", len(rows), written)
    return {"updated": written, "failed": 0}


# ---------------------------------------------------------------------------
# 2. 行业成分股
# ---------------------------------------------------------------------------
def sync_industry_constituents(levels: Iterable[int] = INDUSTRY_LEVELS) -> dict[str, Any]:
    """同步行业成分股到 ``industry_constituent``,并把一级行业名回填到 ``stock_basic.industry``。"""
    levels = tuple(levels)
    codes = _industry_codes(levels)
    if not codes:
        db.log_sync("industry_cons", "failed", rows_affected=0, message="no industry codes")
        return {"updated": 0, "failed": 1}

    rows: list[dict[str, Any]] = []
    failed: list[str] = []
    t0 = time.time()
    for i, code in enumerate(codes, 1):
        df = source_akshare.fetch_sw_industry_constituents(code)
        if df.empty:
            failed.append(code)
            continue
        for _, r in df.iterrows():
            rows.append({
                "industry_code": code,
                "stock_code": str(r["code"]),
                "stock_name": str(r["name"]),
                "weight": _opt_float(r.get("weight")),
                "in_date": str(r.get("in_date") or ""),
            })
        if i % 20 == 0 or i == len(codes):
            logger.info("industry constituents: %d/%d (rows=%d, %.1fs)",
                        i, len(codes), len(rows), time.time() - t0)

    written = db.upsert(
        "industry_constituent",
        rows,
        key_columns=["industry_code", "stock_code"],
        update_columns=["stock_name", "weight", "in_date"],
    ) if rows else 0

    filled = _fill_stock_basic_industry() if 1 in levels else 0
    parents = _assign_parent_codes()

    db.log_sync(
        "industry_cons", "success" if not failed else "partial",
        rows_affected=written,
        message=f"industries={len(codes)} rows={written} failed={len(failed)} "
                f"stock_basic_filled={filled} parents_assigned={parents}",
    )
    logger.info("sync_industry_constituents: rows=%d failed=%d filled=%d parents=%d",
                written, len(failed), filled, parents)
    return {"updated": written, "failed": len(failed)}


def _fill_stock_basic_industry() -> int:
    """把一级行业名写回 ``stock_basic.industry``(原来是空的)。"""
    rows = db.fetch_all(
        "SELECT c.stock_code AS code, i.name AS name "
        "FROM industry_constituent c "
        "JOIN industry_info i ON i.code = c.industry_code "
        "WHERE i.level = 1 AND c.stock_code <> '' "
        "GROUP BY c.stock_code"
    )
    if not rows:
        return 0
    payload = [(r["name"], r["code"]) for r in rows]
    conn = db.get_connection()
    conn.execute("BEGIN")
    try:
        conn.executemany(
            "UPDATE stock_basic SET industry = ? WHERE code = ?", payload
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return len(payload)


def _assign_parent_codes() -> int:
    """推二级 -> 一级 归属。

    规则:取成分股重叠度最高的一级行业(重叠/二级成分数 >= 0.5);
    不足时退回"代码前缀"规则(申万二级代码前 5 位与其一级一致)。
    """
    l1 = _constituent_map(1)
    l2 = _constituent_map(2)
    if not l1 or not l2:
        return 0

    updates: list[tuple[str, str]] = []
    for code2, set2 in l2.items():
        if not set2:
            continue
        best_code, best_ratio = None, 0.0
        for code1, set1 in l1.items():
            ratio = len(set1 & set2) / len(set2)
            if ratio > best_ratio:
                best_code, best_ratio = code1, ratio
        parent = None
        if best_code and best_ratio >= PARENT_OVERLAP_MIN:
            parent = best_code
        else:
            prefix = code2[:5]
            for code1 in l1:
                if code1[:5] == prefix and code1[5:6] == "0":
                    parent = code1
                    break
        if parent:
            updates.append((parent, code2))

    if not updates:
        return 0
    conn = db.get_connection()
    conn.execute("BEGIN")
    try:
        conn.executemany(
            "UPDATE industry_info SET parent_code = ? WHERE code = ?", updates
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return len(updates)


# ---------------------------------------------------------------------------
# 3. 行业指数日线
# ---------------------------------------------------------------------------
def sync_industry_index_daily(
    levels: Iterable[int] = INDUSTRY_LEVELS,
    history_days: int = 800,
) -> dict[str, Any]:
    """同步申万行业指数日线到 ``industry_index_daily``。

    * 每个行业单独 upsert(中途失败也保留已完成的进度);
    * 只保留最近 ``history_days`` 个自然日,避免表膨胀(全历史 1M+ 行,页面用不到);
    * akshare 的 requests 没有超时,这里用 socket 默认超时兜底,避免单点挂起拖死整批。
    """
    codes = _industry_codes(tuple(levels))
    if not codes:
        db.log_sync("industry_index", "failed", rows_affected=0, message="no industry codes")
        return {"updated": 0, "failed": 0}

    start = (date.today() - timedelta(days=history_days)).strftime("%Y-%m-%d")
    written = 0
    failed: list[str] = []
    t0 = time.time()
    for i, code in enumerate(codes, 1):
        try:
            df = source_akshare.fetch_sw_industry_index_daily(code, start_date=start)
        except Exception as exc:  # noqa: BLE001
            logger.warning("industry index %s 失败: %s", code, exc)
            failed.append(code)
            continue
        if df.empty:
            failed.append(code)
            continue
        rows = [
            {
                "code": code,
                "date": str(r["date"]),
                "open": _opt_float(r.get("open")),
                "high": _opt_float(r.get("high")),
                "low": _opt_float(r.get("low")),
                "close": _opt_float(r.get("close")),
                "volume": _opt_float(r.get("volume")),
                "amount": _opt_float(r.get("amount")),
            }
            for _, r in df.iterrows()
        ]
        written += db.upsert(
            "industry_index_daily",
            rows,
            key_columns=["code", "date"],
            update_columns=["open", "high", "low", "close", "volume", "amount"],
        )
        if i % 20 == 0 or i == len(codes):
            logger.info("industry index daily: %d/%d (rows=%d, %.1fs)",
                        i, len(codes), written, time.time() - t0)

    db.log_sync("industry_index", "success" if not failed else "partial",
                rows_affected=written,
                message=f"industries={len(codes)} rows={written} failed={len(failed)}")
    logger.info("sync_industry_index_daily: rows=%d failed=%d", written, len(failed))
    return {"updated": written, "failed": len(failed)}


# ---------------------------------------------------------------------------
# 4. 行业日频估值聚合(本地计算,不联网)
# ---------------------------------------------------------------------------
def build_industry_valuation(
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict[str, Any]:
    """由 ``stock_daily_basic`` + 成分股聚合出 ``industry_valuation_daily``。

    产出字段:
        pe_weighted / pe_avg(等权) / pb_weighted / pb_avg / ps_avg /
        turnover_rate(平均换手率) / total_mv(总市值) / up_count / stock_count
    """
    bounds = db.fetch_one(
        "SELECT MIN(date) AS mn, MAX(date) AS mx FROM stock_daily_basic"
    )
    if not bounds or not bounds["mn"]:
        db.log_sync("industry_val", "failed", rows_affected=0, message="no valuation data")
        return {"updated": 0, "failed": 1}
    start = start_date or bounds["mn"]
    end = end_date or bounds["mx"]

    t0 = time.time()
    val_df = _query_valuation_agg(start, end)
    logger.info("build_industry_valuation: valuation rows=%d (%.1fs)",
                len(val_df), time.time() - t0)

    t1 = time.time()
    up_df = _query_up_count(start, end)
    logger.info("build_industry_valuation: up_count rows=%d (%.1fs)",
                len(up_df), time.time() - t1)

    if val_df.empty:
        db.log_sync("industry_val", "failed", rows_affected=0,
                    message="empty aggregation (no constituents?)")
        return {"updated": 0, "failed": 1}

    merged = val_df.merge(up_df, on=["industry_code", "date"], how="left")

    rows: list[dict[str, Any]] = []
    for _, r in merged.iterrows():
        rows.append({
            "industry_code": r["industry_code"],
            "date": r["date"],
            "pe_weighted": _opt_float(r.get("pe_weighted")),
            "pe_avg": _opt_float(r.get("pe_avg")),
            "pb_weighted": _opt_float(r.get("pb_weighted")),
            "pb_avg": _opt_float(r.get("pb_avg")),
            "ps_avg": _opt_float(r.get("ps_avg")),
            "turnover_rate": _opt_float(r.get("turnover_rate")),
            "total_mv": _opt_float(r.get("total_mv")),
            "earnings_sum": _opt_float(r.get("earnings_sum")),
            "book_sum": _opt_float(r.get("book_sum")),
            "sales_sum": _opt_float(r.get("sales_sum")),
            "up_count": _opt_int(r.get("up_count")),
            "stock_count": _opt_int(r.get("stock_count")),
        })

    written = db.upsert(
        "industry_valuation_daily",
        rows,
        key_columns=["industry_code", "date"],
        update_columns=["pe_weighted", "pe_avg", "pb_weighted", "pb_avg", "ps_avg",
                        "turnover_rate", "total_mv", "earnings_sum", "book_sum",
                        "sales_sum", "up_count", "stock_count"],
    )
    db.log_sync("industry_val", "success", rows_affected=written,
                message=f"range={start}~{end} rows={written}")
    logger.info("build_industry_valuation: written=%d", written)
    return {"updated": written, "failed": 0}


def _query_valuation_agg(start: str, end: str) -> pd.DataFrame:
    """整体法 + 等权平均的行业估值聚合。"""
    sql = """
    SELECT c.industry_code AS industry_code,
           v.date AS date,
           SUM(CASE WHEN v.pe_ttm > 0 THEN v.total_mv END)
             / SUM(CASE WHEN v.pe_ttm > 0 THEN v.total_mv / v.pe_ttm END) AS pe_weighted,
           AVG(CASE WHEN v.pe_ttm > 0 THEN v.pe_ttm END) AS pe_avg,
           SUM(CASE WHEN v.pb > 0 THEN v.total_mv END)
             / SUM(CASE WHEN v.pb > 0 THEN v.total_mv / v.pb END) AS pb_weighted,
           AVG(CASE WHEN v.pb > 0 THEN v.pb END) AS pb_avg,
           AVG(CASE WHEN v.ps_ttm > 0 THEN v.ps_ttm END) AS ps_avg,
           AVG(v.turnover_rate) AS turnover_rate,
           SUM(v.total_mv) AS total_mv,
           SUM(CASE WHEN v.pe_ttm > 0 THEN v.total_mv / v.pe_ttm END) AS earnings_sum,
           SUM(CASE WHEN v.pb > 0 THEN v.total_mv / v.pb END) AS book_sum,
           SUM(CASE WHEN v.ps_ttm > 0 THEN v.total_mv / v.ps_ttm END) AS sales_sum,
           COUNT(*) AS stock_count
    FROM industry_constituent c
    JOIN stock_daily_basic v ON v.code = c.stock_code
    WHERE v.date >= ? AND v.date <= ?
    GROUP BY c.industry_code, v.date
    """
    with db.get_connection() as conn:
        return pd.read_sql_query(sql, conn, params=(start, end))


def _query_up_count(start: str, end: str) -> pd.DataFrame:
    """行业每日上涨家数(前复权收盘价 vs 前一交易日)。"""
    sql = """
    WITH px AS (
        SELECT code, date, close,
               LAG(close) OVER (PARTITION BY code ORDER BY date) AS prev_close
        FROM stock_daily
        WHERE date >= ? AND date <= ?
    )
    SELECT c.industry_code AS industry_code,
           px.date AS date,
           SUM(CASE WHEN px.close > px.prev_close THEN 1 ELSE 0 END) AS up_count
    FROM industry_constituent c
    JOIN px ON px.code = c.stock_code
    GROUP BY c.industry_code, px.date
    """
    with db.get_connection() as conn:
        return pd.read_sql_query(sql, conn, params=(start, end))


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
def _industry_codes(levels: Iterable[int]) -> list[str]:
    levels = tuple(levels)
    placeholders = ",".join("?" for _ in levels)
    rows = db.fetch_all(
        f"SELECT code FROM industry_info WHERE level IN ({placeholders}) ORDER BY code",
        levels,
    )
    return [r["code"] for r in rows]


def _constituent_map(level: int) -> dict[str, set[str]]:
    rows = db.fetch_all(
        "SELECT c.industry_code AS ic, c.stock_code AS sc "
        "FROM industry_constituent c JOIN industry_info i ON i.code = c.industry_code "
        "WHERE i.level = ?",
        (level,),
    )
    out: dict[str, set[str]] = {}
    for r in rows:
        out.setdefault(r["ic"], set()).add(r["sc"])
    return out


def _opt_float(value: Any) -> float | None:
    try:
        if value is None or pd.isna(value):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _opt_int(value: Any) -> int | None:
    f = _opt_float(value)
    return int(f) if f is not None else None


# ---------------------------------------------------------------------------
# 一键同步
# ---------------------------------------------------------------------------
def sync_industry_all(
    levels: Iterable[int] = INDUSTRY_LEVELS,
    with_index_daily: bool = True,
    with_valuation: bool = True,
) -> dict[str, Any]:
    """行业全套同步:元信息 -> 成分股 -> 指数日线 -> 估值聚合。"""
    levels = tuple(levels)
    result: dict[str, Any] = {}
    result["meta"] = sync_industry_meta(levels)
    result["constituents"] = sync_industry_constituents(levels)
    if with_index_daily:
        result["index_daily"] = sync_industry_index_daily(levels)
    if with_valuation:
        result["valuation"] = build_industry_valuation()
    return result
