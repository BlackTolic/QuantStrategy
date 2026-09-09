"""同步单只股票财务摘要到 ``stock_financial`` 表。

财务接口非常慢(sina 单只股票约 2-3s),所以节奏比日线更慢;
``max_stocks`` 提供"先同步前 N 只试跑"能力,``None`` 表示全量。
"""
from __future__ import annotations

import logging
import time

import config
from db import fetch_all, log_sync, upsert

from . import source_akshare

logger = logging.getLogger(__name__)

# 财务接口限流比日线更激进
_FINANCIAL_DELAY = max(config.AKSHARE_REQUEST_DELAY * 4, 1.0)
_FINANCIAL_BATCH = 20
_FINANCIAL_BATCH_PAUSE = 5.0


def sync_stock_financial(max_stocks: int | None = None) -> dict:
    """遍历 ``stock_basic``,拉每只股票历史财务 upsert 到 ``stock_financial``。

    :param max_stocks: 只同步前 N 只(测试用);``None`` = 全量
    """
    rows_codes = fetch_all("SELECT code FROM stock_basic ORDER BY code")
    codes = [r["code"] for r in rows_codes]
    if max_stocks is not None:
        codes = codes[: max(0, int(max_stocks))]
    if not codes:
        log_sync("financial", "failed", rows_affected=0, message="stock_basic is empty")
        return {"updated": 0, "failed": 0}

    stats = {"updated": 0, "skipped": 0, "failed": 0}
    total = len(codes)
    for i, code in enumerate(codes, 1):
        try:
            df = source_akshare.fetch_stock_financial(code)
        except Exception as exc:  # noqa: BLE001
            logger.warning("financial %s fetch 失败: %s", code, exc)
            log_sync("financial", "failed", target_code=code, message=str(exc))
            stats["failed"] += 1
            time.sleep(_FINANCIAL_DELAY)
            continue

        if df.empty:
            log_sync("financial", "skipped", target_code=code, message="empty")
            stats["skipped"] += 1
        else:
            rows = df.to_dict(orient="records")
            try:
                written = upsert("stock_financial", rows, key_columns=["code", "report_date"])
            except Exception as exc:  # noqa: BLE001
                logger.warning("financial %s upsert 失败: %s", code, exc)
                log_sync("financial", "failed", target_code=code, message=str(exc))
                stats["failed"] += 1
                time.sleep(_FINANCIAL_DELAY)
                continue
            log_sync("financial", "success", target_code=code, rows_affected=written)
            stats["updated"] += written

        if i < total:
            time.sleep(_FINANCIAL_DELAY)
        if i % _FINANCIAL_BATCH == 0:
            logger.info(
                "financial progress: %d/%d (updated=%d skipped=%d failed=%d)",
                i, total, stats["updated"], stats["skipped"], stats["failed"],
            )
            time.sleep(_FINANCIAL_BATCH_PAUSE)

    log_sync(
        "financial", "success",
        rows_affected=stats["updated"],
        message=f"skipped={stats['skipped']} failed={stats['failed']}",
    )
    return stats
