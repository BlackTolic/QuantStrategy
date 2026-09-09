"""同步全市场股票基础信息到 ``stock_basic`` 表。"""
from __future__ import annotations

import logging

from db import fetch_all, log_sync, upsert

from . import source_akshare

logger = logging.getLogger(__name__)


def sync_stock_basic() -> dict:
    """拉取全市场股票列表并 upsert 到 ``stock_basic``。

    保留已有 ``industry / list_date``(不被本次写入覆盖),``update_columns``
    显式限定为 ``name / exchange / status``,避免无谓覆盖人工补的行业分类。

    返回: ``{'updated': N, 'failed': M}``。
    """
    try:
        df = source_akshare.fetch_stock_basic()
    except Exception as exc:  # noqa: BLE001
        logger.exception("sync_stock_basic: 拉取失败: %s", exc)
        log_sync("basic", "failed", rows_affected=0, message=str(exc))
        return {"updated": 0, "failed": 1}

    if df.empty:
        log_sync("basic", "failed", rows_affected=0, message="empty dataframe")
        return {"updated": 0, "failed": 0}

    rows: list[dict] = []
    for _, r in df.iterrows():
        if not r.get("code") or not r.get("exchange"):
            continue
        rows.append({
            "code": r["code"],
            "name": r.get("name", "") or "",
            "exchange": r["exchange"],
            "industry": r.get("industry") or "",
            "list_date": r.get("list_date") or "",
            "status": "listed",
        })

    if not rows:
        log_sync("basic", "failed", rows_affected=0, message="no valid rows after filter")
        return {"updated": 0, "failed": 0}

    try:
        written = upsert(
            "stock_basic",
            rows,
            key_columns=["code"],
            update_columns=["name", "exchange", "status"],
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("sync_stock_basic: upsert 失败: %s", exc)
        log_sync("basic", "failed", rows_affected=0, message=str(exc))
        return {"updated": 0, "failed": 1}

    log_sync("basic", "success", rows_affected=written)
    total_row = fetch_all('SELECT COUNT(*) FROM "stock_basic"')
    total = int(total_row[0][0]) if total_row else 0
    logger.info("sync_stock_basic: written=%d total_in_db=%d", written, total)
    return {"updated": written, "failed": 0}
