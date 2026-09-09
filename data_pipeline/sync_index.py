"""同步关键指数日线到 ``index_daily`` 表。"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta

import config
from db import fetch_one, log_sync, upsert

from . import source_akshare

logger = logging.getLogger(__name__)


def sync_index_daily() -> dict:
    """对 ``config.BENCHMARK_INDEX_CODES`` 中的每个指数按 last_date 增量拉日线。"""
    today = datetime.now().strftime("%Y-%m-%d")
    stats = {"updated": 0, "skipped": 0, "failed": 0}
    total = len(config.BENCHMARK_INDEX_CODES)

    for i, (code, name) in enumerate(config.BENCHMARK_INDEX_CODES.items(), 1):
        last_row = fetch_one(
            "SELECT MAX(date) AS d FROM index_daily WHERE code = ?", (code,)
        )
        last_date = last_row["d"] if last_row and last_row["d"] else None

        if last_date and last_date >= today:
            log_sync("index", "skipped", target_code=code, target_date=last_date)
            stats["skipped"] += 1
            continue

        if last_date is None:
            start = config.HISTORY_START_DATE
        else:
            # +1 day
            d = datetime.strptime(last_date, "%Y-%m-%d") + timedelta(days=1)
            start = d.strftime("%Y-%m-%d")

        try:
            df = source_akshare.fetch_index_daily(code, start, today)
        except Exception as exc:  # noqa: BLE001
            logger.warning("index %s fetch 失败: %s", code, exc)
            log_sync("index", "failed", target_code=code, message=str(exc))
            stats["failed"] += 1
            time.sleep(config.AKSHARE_REQUEST_DELAY)
            continue

        if df.empty:
            log_sync("index", "skipped", target_code=code, target_date=today, message="empty")
            stats["skipped"] += 1
        else:
            rows = df.to_dict(orient="records")
            try:
                written = upsert("index_daily", rows, key_columns=["code", "date"])
            except Exception as exc:  # noqa: BLE001
                logger.warning("index %s upsert 失败: %s", code, exc)
                log_sync("index", "failed", target_code=code, message=str(exc))
                stats["failed"] += 1
                time.sleep(config.AKSHARE_REQUEST_DELAY)
                continue
            log_sync("index", "success", target_code=code, target_date=today, rows_affected=written)
            stats["updated"] += written

        if i < total:
            time.sleep(config.AKSHARE_REQUEST_DELAY)

    log_sync(
        "index", "success",
        rows_affected=stats["updated"],
        message=f"skipped={stats['skipped']} failed={stats['failed']}",
    )
    return stats
