"""每日同步任务 —— APScheduler + Windows 计划任务。

典型用法:

    # 1) 立即同步一次(适合手工触发 / 计划任务调用)
    python -m scheduler.daily_job run-now
    python -m scheduler.daily_job --with-financial run-now

    # 2) 启动后台 scheduler(开发期使用,会阻塞当前进程)
    python -m scheduler.daily_job start

    # 3) 注册为 Windows 计划任务(生产环境)
    powershell -ExecutionPolicy Bypass -File scheduler\\install_task.ps1

子任务清单:
    - basic / calendar —— 每月 1 号
    - daily / daily_basic / index —— 每天
    - financial —— 默认关闭(--with-financial 开启;akshare 财务接口很慢)
"""
from __future__ import annotations

import argparse
import sys
import traceback
from datetime import datetime, date
from typing import Any, Callable

import db
from config import DAILY_SYNC_CRON_HOUR, DAILY_SYNC_CRON_MINUTE


# ---------------------------------------------------------------------------
# 子任务定义
# ---------------------------------------------------------------------------
# 每月 1 号才跑的基础类任务
MONTHLY_TASKS: list[tuple[str, Callable[[], Any]]] = [
    ("basic", "data_pipeline.sync_basic:sync_stock_basic"),
    ("calendar", "data_pipeline.sync_calendar:sync_trade_calendar"),
]

# 每天都要跑的行情类任务
DAILY_TASKS: list[tuple[str, Callable[[], Any]]] = [
    ("daily", "data_pipeline.sync_daily:sync_stock_daily"),
    ("daily_basic", "data_pipeline.sync_daily_basic:sync_stock_daily_basic"),
    ("index", "data_pipeline.sync_index:sync_index_daily"),
    # 两融概况先于市场宽度:后者要读 margin_market 算杠杆水平
    ("margin", "data_pipeline.sync_margin:sync_margin_market"),
    ("breadth", "data_pipeline.sync_breadth:sync_market_breadth"),
]

# 默认不跑;用 --with-financial 才会拉
FINANCIAL_TASKS: list[tuple[str, Callable[[], Any]]] = [
    ("financial", "data_pipeline.sync_financial:sync_financial"),
]


def _resolve_task(dotted: str) -> Callable[[], Any] | None:
    """把 'pkg.module:func' 字符串解析成可调用对象;失败返回 None。"""
    mod_path, _, attr = dotted.partition(":")
    if not mod_path or not attr:
        return None
    try:
        mod = __import__(mod_path, fromlist=[attr])
    except Exception:
        return None
    return getattr(mod, attr, None)


def _is_trade_day(today: date) -> bool:
    """查 trade_calendar 表;若表为空就放行(首次同步前 calendar 还没建,不要误判)。"""
    row = db.fetch_one("SELECT is_open FROM trade_calendar WHERE date=?", (today.isoformat(),))
    if row is None:
        # 表里没有今天 —— 可能是没同步过交易日历,放行
        return True
    return int(row["is_open"]) == 1


def _run_subtask(
    sync_type: str,
    func: Callable[[], Any] | None,
    *,
    target_code: str | None = None,
    target_date: str | None = None,
) -> dict[str, Any]:
    """跑一个子任务;异常不抛出,统一打 log_sync。"""
    started_at = datetime.now()
    if func is None:
        msg = f"子任务 {sync_type} 未就绪(模块可能还没装好)"
        db.log_sync(sync_type, "skipped", target_code=target_code, target_date=target_date,
                    started_at=started_at, finished_at=datetime.now(), message=msg)
        return {"sync_type": sync_type, "status": "skipped", "message": msg}

    try:
        result = func()
        finished = datetime.now()
        # 兼容 func 返回 dict{rows_affected, message} 或 None
        rows = 0
        msg = ""
        if isinstance(result, dict):
            rows = int(result.get("rows_affected", 0) or 0)
            msg = str(result.get("message", ""))[:1000]
        db.log_sync(sync_type, "success", target_code=target_code, target_date=target_date,
                    rows_affected=rows, started_at=started_at, finished_at=finished, message=msg)
        return {"sync_type": sync_type, "status": "success", "rows_affected": rows, "message": msg}
    except Exception as exc:  # noqa: BLE001
        finished = datetime.now()
        err = f"{type(exc).__name__}: {exc}"[:1000]
        db.log_sync(sync_type, "failed", target_code=target_code, target_date=target_date,
                    started_at=started_at, finished_at=finished, message=err)
        return {"sync_type": sync_type, "status": "failed", "error": err,
                "traceback": traceback.format_exc(limit=4)}


def run_daily_sync(*, with_financial: bool = False, force: bool = False) -> dict[str, Any]:
    """跑一次完整同步(适合 run-now / scheduler job)。

    返回: 汇总 dict,含每个子任务的状态。
    """
    today = date.today()
    summary: dict[str, Any] = {
        "started_at": datetime.now().isoformat(timespec="seconds"),
        "today": today.isoformat(),
        "is_trade_day": None,
        "is_first_of_month": (today.day == 1),
        "with_financial": bool(with_financial),
        "force": bool(force),
        "results": [],
        "skipped_reason": None,
    }

    if not force and not _is_trade_day(today):
        summary["is_trade_day"] = False
        summary["skipped_reason"] = "非交易日"
        db.log_sync("daily_job", "skipped", target_date=today.isoformat(),
                    started_at=datetime.now(), finished_at=datetime.now(),
                    message="非交易日,跳过")
        return summary
    summary["is_trade_day"] = True

    # 解析所有可用的子任务(没装好的标 None,后面 _run_subtask 会写 skipped)
    def _resolve_list(tasks: list[tuple[str, str]]) -> list[tuple[str, Callable[[], Any] | None]]:
        return [(name, _resolve_task(dotted)) for name, dotted in tasks]

    plan: list[tuple[str, Callable[[], Any] | None]] = []
    if today.day == 1:
        plan.extend(_resolve_list(MONTHLY_TASKS))
    plan.extend(_resolve_list(DAILY_TASKS))
    if with_financial:
        plan.extend(_resolve_list(FINANCIAL_TASKS))

    for name, func in plan:
        summary["results"].append(_run_subtask(name, func, target_date=today.isoformat()))

    summary["finished_at"] = datetime.now().isoformat(timespec="seconds")
    # 写一条总日志,方便前端一条 sql 就能看到当天整体情况
    failed = [r for r in summary["results"] if r.get("status") == "failed"]
    skipped = [r for r in summary["results"] if r.get("status") == "skipped"]
    success = [r for r in summary["results"] if r.get("status") == "success"]
    overall = "failed" if failed else ("partial" if skipped else "success")
    msg = f"success={len(success)} skipped={len(skipped)} failed={len(failed)}"
    db.log_sync("daily_job", overall, target_date=today.isoformat(),
                started_at=datetime.now(), finished_at=datetime.now(),
                message=msg)
    return summary


# ---------------------------------------------------------------------------
# APScheduler 启动
# ---------------------------------------------------------------------------
def start_scheduler(*, with_financial: bool = False, run_once_on_start: bool = True,
                    blocking: bool = False) -> Any:
    """启动 APScheduler 守护。

    - 默认每天 DAILY_SYNC_CRON_HOUR:DAILY_SYNC_CRON_MINUTE 触发 run_daily_sync
    - run_once_on_start=True 时,在启动后 10 秒先跑一次(便于测试 / 错过 cron 后补跑)
    - blocking=True 用 BlockingScheduler(用于 `python -m scheduler.daily_job start`)
    - 默认用 BackgroundScheduler,便于测试 monkey-patch
    """
    try:
        from apscheduler.schedulers.background import BackgroundScheduler
        from apscheduler.schedulers.blocking import BlockingScheduler
        from apscheduler.triggers.cron import CronTrigger
        from apscheduler.triggers.date import DateTrigger
    except ImportError as exc:
        raise RuntimeError(
            "未安装 APScheduler,请先: pip install apscheduler>=3.10"
        ) from exc

    scheduler_cls = BlockingScheduler if blocking else BackgroundScheduler
    scheduler = scheduler_cls(timezone="Asia/Shanghai")

    job = scheduler.add_job(
        run_daily_sync,
        trigger=CronTrigger(
            hour=DAILY_SYNC_CRON_HOUR,
            minute=DAILY_SYNC_CRON_MINUTE,
            timezone="Asia/Shanghai",
        ),
        kwargs={"with_financial": with_financial},
        id="daily_sync",
        name="Daily sync (cron)",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    if run_once_on_start:
        scheduler.add_job(
            run_daily_sync,
            trigger=DateTrigger(run_date=datetime.now().replace(microsecond=0)),
            kwargs={"with_financial": with_financial},
            id="daily_sync_on_start",
            name="Daily sync (startup kickoff)",
            replace_existing=True,
        )

    scheduler.start()
    return scheduler


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _build_argparser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scheduler.daily_job",
        description="QuantStrategy 每日同步任务调度器",
    )
    parser.add_argument(
        "action", nargs="?", default="start", choices=["run-now", "start"],
        help="run-now = 立刻跑一次;start = 启动后台 scheduler(默认)",
    )
    parser.add_argument(
        "--with-financial", action="store_true",
        help="同时拉财务摘要(akshare 接口很慢,默认关闭)",
    )
    parser.add_argument(
        "--force", action="store_true",
        help="忽略非交易日判定,强制跑",
    )
    parser.add_argument(
        "--non-blocking", action="store_true",
        help="start 模式下用 BackgroundScheduler(默认就是非阻塞)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_argparser()
    args = parser.parse_args(argv)
    db.init_schema()

    if args.action == "run-now":
        summary = run_daily_sync(with_financial=args.with_financial, force=args.force)
        # 打印一份易读的汇总(UTF-8,Windows 控制台可能仍然乱码,但不影响日志文件)
        print("=" * 60)
        print(f" daily_sync @ {summary.get('today')}  "
              f"trade_day={summary.get('is_trade_day')}  "
              f"with_financial={summary.get('with_financial')}")
        if summary.get("skipped_reason"):
            print(f" skipped: {summary['skipped_reason']}")
        for r in summary.get("results", []):
            print(f"  - {r['sync_type']:14s} {r['status']:8s} "
                  f"rows={r.get('rows_affected', 0)}  {r.get('message') or r.get('error') or ''}")
        print("=" * 60)
        return 0

    # start —— 后台 scheduler
    try:
        scheduler = start_scheduler(
            with_financial=args.with_financial,
            run_once_on_start=True,
            blocking=not args.non_blocking,
        )
        print(f"Scheduler started. Next runs:")
        for j in scheduler.get_jobs():
            print(f"  - {j.id} next={j.next_run_time}")
        if not args.non_blocking:
            print("Press Ctrl+C to stop.")
            # BlockingScheduler 已经在 start() 处阻塞,这里不会再执行
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001
        print(f"scheduler start failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
