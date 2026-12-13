"""同步全市场两融(融资融券)概况到 ``margin_market`` 表。

数据源: akshare ``stock_margin_account_info()``(全市场口径,单位亿元)。
策略: 全量 upsert —— 接口一次返回全部历史(2012-09 至今),增量同步反而更慢,
所以每次都全量拉再 upsert,靠主键 ``date`` 保证幂等。
"""
from __future__ import annotations

import logging

from db import log_sync, upsert

from . import source_akshare

logger = logging.getLogger(__name__)


def sync_margin_market() -> dict:
    """拉取全市场两融概况并 upsert 到 ``margin_market``。"""
    try:
        df = source_akshare.fetch_margin_market()
    except Exception as exc:  # noqa: BLE001
        logger.exception("sync_margin_market: 拉取失败: %s", exc)
        log_sync("margin", "failed", message=str(exc))
        return {"updated": 0, "failed": 1}

    if df.empty:
        log_sync("margin", "failed", message="empty dataframe")
        return {"updated": 0, "failed": 0}

    rows = df.to_dict(orient="records")
    try:
        written = upsert("margin_market", rows, key_columns=["date"])
    except Exception as exc:  # noqa: BLE001
        logger.exception("sync_margin_market: upsert 失败: %s", exc)
        log_sync("margin", "failed", message=str(exc))
        return {"updated": 0, "failed": 1}

    latest = df.iloc[-1]
    log_sync(
        "margin", "success",
        target_date=str(latest["date"]),
        rows_affected=written,
        message=f"rows={len(df)} latest={latest['date']} margin_balance={latest.get('margin_balance')}",
    )
    return {
        "updated": written,
        "failed": 0,
        "rows": len(df),
        "latest_date": str(latest["date"]),
    }
