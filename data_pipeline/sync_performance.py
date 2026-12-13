"""同步全市场业绩报表到 ``stock_performance`` 表。

与 ``sync_financial``(逐只拉财报摘要,2-3s/只,全量约 4 小时)互补:
业绩报表按**报告期整批**拉取,一次请求覆盖 5000+ 只,单期约 5 秒,
因此财报类基本面指标(ROE / 营收净利增速 / 毛利率)可以做到"随时可更新"。
"""
from __future__ import annotations

import logging
from datetime import date, datetime

import numpy as np

from config import PROJECT_ROOT
from db import log_sync, upsert

from . import source_akshare

logger = logging.getLogger(__name__)

# 季末日期(月, 日):3/31、6/30、9/30、12/31
_QUARTER_ENDS = ((3, 31), (6, 30), (9, 30), (12, 31))


def default_report_periods(count: int = 4, today: date | None = None) -> list[str]:
    """返回最近 ``count`` 个已过去的季末报告期(``'YYYY-MM-DD'``,倒序)。

    只取"已经到期"的季末:未来的报告期还没有数据,拉了也是空。
    """
    current = today or date.today()
    periods: list[str] = []
    year = current.year
    while len(periods) < count:
        for month, day in reversed(_QUARTER_ENDS):
            try:
                candidate = date(year, month, day)
            except ValueError:  # pragma: no cover —— 季末日期都是合法值
                continue
            if candidate <= current:
                periods.append(candidate.strftime("%Y-%m-%d"))
                if len(periods) >= count:
                    break
        year -= 1
    return periods


def sync_stock_performance(
    periods: list[str] | None = None,
    with_balance: bool = False,
) -> dict:
    """按报告期整批同步业绩报表。

    :param periods: 报告期列表(``'YYYY-MM-DD'``);``None`` = 最近 4 个季末。
    :param with_balance: 是否额外尝试拉资产负债表补 ``debt_ratio``
        (该接口不稳定,失败只记 warning,不影响主流程)。
    """
    targets = periods or default_report_periods()
    stats = {"updated": 0, "failed": 0, "periods": len(targets)}

    for period in targets:
        try:
            frame = source_akshare.fetch_stock_performance(period)
        except Exception as exc:  # noqa: BLE001
            logger.warning("performance %s 拉取失败: %s", period, exc)
            log_sync("performance", "failed", target_date=period, message=str(exc))
            stats["failed"] += 1
            continue

        if frame.empty:
            logger.info("performance %s 无数据", period)
            log_sync("performance", "skipped", target_date=period, message="empty")
            continue

        if with_balance:
            balance = source_akshare.fetch_stock_debt_ratio(period)
            if not balance.empty:
                frame = frame.merge(balance, on=["code", "report_date"], how="left")
            else:
                frame["debt_ratio"] = np.nan

        rows = frame.to_dict(orient="records")
        try:
            written = upsert("stock_performance", rows, key_columns=["code", "report_date"])
        except Exception as exc:  # noqa: BLE001
            logger.warning("performance %s upsert 失败: %s", period, exc)
            log_sync("performance", "failed", target_date=period, message=str(exc))
            stats["failed"] += 1
            continue

        log_sync("performance", "success", target_date=period, rows_affected=written)
        stats["updated"] += written
        logger.info("performance %s 完成: %d 行", period, written)

    log_sync(
        "performance", "success",
        rows_affected=stats["updated"],
        message=f"periods={stats['periods']} failed={stats['failed']} at {datetime.now():%Y-%m-%d %H:%M:%S}",
    )
    _invalidate_factor_cache()
    return stats


def _invalidate_factor_cache() -> None:
    """财报数据变了,选股因子面板的缓存也要作废(下次访问会重算)。"""
    cache_dir = PROJECT_ROOT / "results" / "screen_factors"
    if not cache_dir.is_dir():
        return
    for path in cache_dir.glob("panel_*"):
        try:
            path.unlink()
        except OSError:  # pragma: no cover
            pass
