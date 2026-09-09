"""同步 A 股交易日历到 ``trade_calendar`` 表。"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from db import log_sync, upsert

from . import source_akshare

logger = logging.getLogger(__name__)


def sync_trade_calendar(years_back: int = 3) -> dict:
    """拉取过去 N 年 + 未来 1 年的交易日历,upsert 到 ``trade_calendar``。

    :param years_back: 起点回溯年数
    """
    today = datetime.now().strftime("%Y-%m-%d")
    start_iso = (datetime.now() - timedelta(days=365 * years_back)).strftime("%Y-%m-%d")
    end_iso = (datetime.now() + timedelta(days=365)).strftime("%Y-%m-%d")

    try:
        df = source_akshare.fetch_trade_calendar(start_iso, end_iso)
    except Exception as exc:  # noqa: BLE001
        logger.exception("sync_trade_calendar: 拉取失败: %s", exc)
        log_sync("calendar", "failed", message=str(exc))
        return {"updated": 0, "failed": 1}

    if df.empty:
        log_sync("calendar", "failed", message="empty dataframe")
        return {"updated": 0, "failed": 0}

    rows = df.to_dict(orient="records")
    try:
        written = upsert("trade_calendar", rows, key_columns=["date"])
    except Exception as exc:  # noqa: BLE001
        logger.exception("sync_trade_calendar: upsert 失败: %s", exc)
        log_sync("calendar", "failed", message=str(exc))
        return {"updated": 0, "failed": 1}

    log_sync("calendar", "success", rows_affected=written, target_date=today)
    return {"updated": written, "failed": 0}
