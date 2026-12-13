"""同步历史估值(PE_TTM / PB / 总市值)到 ``stock_daily_basic`` 表。

背景:``sync_daily_basic`` 只能写"当下快照",历史日期拿不到估值,导致
``backtest/strategies/value.py`` 只能回测有估值的少数几天。本脚本走
百度估值接口补**日频历史**估值,让 Value 策略可以回测长区间。

并发:每只股票要拉 3 个指标(PE/PB/市值),网络 IO 是瓶颈,默认 8 路并发。
"""
from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from db import fetch_all, log_sync, upsert

from . import source_akshare

logger = logging.getLogger(__name__)


def _fetch_one(code: str, period: str) -> tuple[str, list[dict] | None, str | None]:
    """单只拉取,异常返回 (code, None, err_msg)。"""
    try:
        df = source_akshare.fetch_stock_valuation(code, period=period)
        if df is None or df.empty:
            return (code, None, "empty")
        rows = df.to_dict(orient="records")
        for r in rows:
            r["code"] = code
        return (code, rows, None)
    except Exception as exc:  # noqa: BLE001
        return (code, None, str(exc))


def sync_stock_valuation(
    period: str = "近三年",
    workers: int = 8,
    limit: int | None = None,
    start_code: str | None = None,
    progress_every: int = 100,
) -> dict:
    """全市场历史估值增量 upsert 到 ``stock_daily_basic``。

    :param period: 百度估值接口的时间窗口(近一年/近三年/近五年/近十年/全部)
    :param workers: 并发线程数
    :param limit: 只处理前 N 只(测试用)
    :param start_code: 只处理 code >= 该值的股票(断点续跑)
    :param progress_every: 每完成 N 只打一次进度

    返回: ``{'updated': N, 'skipped': K, 'failed': M}``
    """
    codes = [row["code"] for row in fetch_all("SELECT code FROM stock_basic ORDER BY code")]
    if start_code:
        codes = [c for c in codes if c >= start_code]
    if limit:
        codes = codes[:limit]
    if not codes:
        log_sync("valuation", "failed", rows_affected=0, message="no codes to sync")
        return {"updated": 0, "skipped": 0, "failed": 0}

    stats = {"updated": 0, "skipped": 0, "failed": 0}
    done = 0
    t0 = time.time()
    logger.info("valuation: todo=%d, workers=%d, period=%s", len(codes), workers, period)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(_fetch_one, code, period): code for code in codes
        }
        for fut in as_completed(futures):
            code, rows, err = fut.result()
            done += 1
            if err or not rows:
                stats["failed"] += 1
                if stats["failed"] <= 5:
                    logger.warning("valuation %s 失败: %s", code, err)
            else:
                try:
                    written = upsert(
                        "stock_daily_basic",
                        rows,
                        key_columns=["code", "date"],
                        update_columns=["pe_ttm", "pb", "total_mv"],
                    )
                    stats["updated"] += written
                except Exception as exc:  # noqa: BLE001
                    stats["failed"] += 1
                    logger.warning("valuation %s upsert 失败: %s", code, exc)

            if done % progress_every == 0:
                rate = done / max(time.time() - t0, 1e-6)
                logger.info(
                    "valuation progress: %d/%d (updated=%d failed=%d) %.1f 只/s 预计剩余 %.0f 分钟",
                    done, len(codes), stats["updated"], stats["failed"], rate,
                    (len(codes) - done) / rate / 60 if rate else 0,
                )

    log_sync(
        "valuation", "success",
        rows_affected=stats["updated"],
        message=(
            f"period={period} todo={len(codes)} skipped={stats['skipped']} "
            f"failed={stats['failed']}"
        ),
    )
    return stats
