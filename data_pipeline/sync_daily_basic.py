"""同步每日估值(PE/PB/市值/换手率)到 ``stock_daily_basic`` 表。"""
from __future__ import annotations

import logging
from datetime import datetime

from db import log_sync, upsert

from . import source_akshare

logger = logging.getLogger(__name__)


def sync_stock_daily_basic(date_str: str | None = None) -> dict:
    """拉取某一天的全市场每日指标,upsert 到 ``stock_daily_basic``。

    :param date_str: ``'YYYY-MM-DD'`` 或 ``None``(=今天)
    """
    iso = date_str or datetime.now().strftime("%Y-%m-%d")
    try:
        df = source_akshare.fetch_stock_daily_basic(iso)
    except Exception as exc:  # noqa: BLE001
        logger.exception("sync_stock_daily_basic: 拉取失败: %s", exc)
        log_sync("daily_basic", "failed", target_date=iso, message=str(exc))
        return {"updated": 0, "failed": 1}

    if df.empty:
        log_sync("daily_basic", "failed", target_date=iso, message="empty dataframe")
        return {"updated": 0, "failed": 0}

    rows = df.to_dict(orient="records")
    try:
        written = upsert("stock_daily_basic", rows, key_columns=["code", "date"])
    except Exception as exc:  # noqa: BLE001
        logger.exception("sync_stock_daily_basic: upsert 失败: %s", exc)
        log_sync("daily_basic", "failed", target_date=iso, message=str(exc))
        return {"updated": 0, "failed": 1}

    log_sync("daily_basic", "success", target_date=iso, rows_affected=written)
    return {"updated": written, "failed": 0}
