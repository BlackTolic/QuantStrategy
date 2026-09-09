"""同步日线行情到 ``stock_daily`` 表(增量)。"""
from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta

import config
from db import fetch_all, fetch_one, log_sync, upsert

from . import source_akshare

logger = logging.getLogger(__name__)


def _today_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _add_one_day(iso_date: str) -> str:
    """YYYY-MM-DD + 1 day -> YYYY-MM-DD。空串原样返回。"""
    if not iso_date:
        return ""
    try:
        d = datetime.strptime(iso_date, "%Y-%m-%d") + timedelta(days=1)
        return d.strftime("%Y-%m-%d")
    except ValueError:
        return iso_date


def _fetch_one(code: str, start: str, end: str) -> tuple[str, "pd.DataFrame | None", str | None]:
    """单只拉取,异常返回 (code, None, err_msg)。"""
    try:
        df = source_akshare.fetch_stock_daily(code, start, end, adjust="qfq")
        return (code, df, None)
    except Exception as exc:  # noqa: BLE001
        return (code, None, str(exc))


def sync_stock_daily(progress_every: int = 100) -> dict:
    """遍历全市场 code,按 last_date 增量拉日线。

    **并发**:用 ThreadPoolExecutor 并发 fetch(网络 IO 是瓶颈,CPU/DB 不忙),
    8 路并发实测把全市场 5559 只的同步从 6h 压缩到 ~50min。fetch 走 sina,稳定。

    增量规则(见 ARCHITECTURE.md §5):
        last_date is None -> 拉 HISTORY_START_DATE ~ today
        last_date == today -> skipped
        last_date <  today -> 拉 (last_date + 1) ~ today

    :param progress_every: 每完成 N 只打一次进度

    返回: ``{'updated': N, 'skipped': K, 'failed': M}``
    """
    today = _today_iso()

    codes = [row["code"] for row in fetch_all("SELECT code FROM stock_basic ORDER BY code")]
    if not codes:
        log_sync("daily", "failed", rows_affected=0, message="stock_basic is empty")
        return {"updated": 0, "skipped": 0, "failed": 0}

    # 1) 一次性查 last_date,避免在并发循环里反复打 DB
    last_dates: dict[str, str | None] = {}
    for row in fetch_all("SELECT code, MAX(date) AS d FROM stock_daily GROUP BY code"):
        last_dates[row["code"]] = row["d"]

    # 2) 计算每只的 start,过滤掉已最新
    todo: list[tuple[str, str]] = []
    skipped = 0
    for code in codes:
        last = last_dates.get(code)
        if last is None:
            start = config.HISTORY_START_DATE
        elif last >= today:
            log_sync("daily", "skipped", target_code=code, target_date=last)
            skipped += 1
            continue
        else:
            start = _add_one_day(last)
        todo.append((code, start))

    if not todo:
        log_sync("daily", "success", rows_affected=0, message="nothing to do")
        return {"updated": 0, "skipped": skipped, "failed": 0}

    # 3) 并发 fetch
    workers = getattr(config, "DAILY_SYNC_WORKERS", 8)
    logger.info("daily: todo=%d, workers=%d", len(todo), workers)
    stats = {"updated": 0, "skipped": skipped, "failed": 0}
    done = 0

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(_fetch_one, code, start, today): (code, start)
            for code, start in todo
        }
        for fut in as_completed(futures):
            code, df, err = fut.result()
            done += 1
            if err:
                logger.warning("daily %s fetch 失败: %s", code, err)
                log_sync("daily", "failed", target_code=code, message=err)
                stats["failed"] += 1
            elif df is None or df.empty:
                log_sync("daily", "skipped", target_code=code, target_date=today, message="empty")
                stats["skipped"] += 1
            else:
                try:
                    rows = df.to_dict(orient="records")
                    written = upsert("stock_daily", rows, key_columns=["code", "date"])
                    log_sync("daily", "success", target_code=code,
                             target_date=today, rows_affected=written)
                    stats["updated"] += written
                except Exception as exc:  # noqa: BLE001
                    logger.warning("daily %s upsert 失败: %s", code, exc)
                    log_sync("daily", "failed", target_code=code, message=str(exc))
                    stats["failed"] += 1

            if done % progress_every == 0:
                logger.info(
                    "daily progress: %d/%d (updated=%d skipped=%d failed=%d)",
                    done, len(todo), stats["updated"], stats["skipped"], stats["failed"],
                )

    log_sync(
        "daily", "success",
        rows_affected=stats["updated"],
        message=f"todo={len(todo)} skipped={stats['skipped']} failed={stats['failed']}",
    )
    return stats
