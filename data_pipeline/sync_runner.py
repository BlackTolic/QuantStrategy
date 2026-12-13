"""统一入口:命令行 ``python -m data_pipeline.sync_runner <sub>``。

支持子任务:

* ``basic``        同步股票基础
* ``calendar``     同步交易日历
* ``daily``        同步日线行情(全市场,慢)
* ``daily_basic [YYYY-MM-DD]``  同步某天估值
* ``index``        同步关键指数
* ``financial [--limit N]`` 同步财务摘要
* ``performance [--periods ...]`` 同步全市场业绩报表(按报告期整批,快)
* ``all``          按顺序跑完所有子任务

设计要点:
    1. 入口先 ``init_schema()`` 防止表没建(首次跑免去手动建表)
    2. 每个子任务前后打 banner,stdout 编码容错(GBK 终端)
    3. ``all`` 结束后调一次 ``db.health_check()`` 输出表行数
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import datetime
from typing import Any

import db


# ---------------------------------------------------------------------------
# Windows console 编码容错
# ---------------------------------------------------------------------------
def _safe_print(*args: Any, **kwargs: Any) -> None:
    """stdout 走 logging,绕过 Windows GBK 编码问题。"""
    try:
        msg = " ".join(str(a) for a in args)
        logging.info(msg)
    except UnicodeEncodeError:
        msg = " ".join(str(a).encode("ascii", "replace").decode("ascii") for a in args)
        logging.info(msg)


# ---------------------------------------------------------------------------
# 子任务分发
# ---------------------------------------------------------------------------
def _banner(name: str, status: str, *, secs: float | None = None, **extra: Any) -> None:
    parts = [f"[{name}] {status}"]
    if secs is not None:
        parts.append(f"in {secs:.1f}s")
    if extra:
        parts.append(str(extra))
    _safe_print("=== " + " ".join(parts) + " ===")


def _run_sub(name: str, fn) -> dict:
    start = time.time()
    _banner(name, "start")
    try:
        result = fn() or {}
    except Exception as exc:  # noqa: BLE001
        elapsed = time.time() - start
        logging.exception("sub %s crashed: %s", name, exc)
        _banner(name, "failed", secs=elapsed, error=str(exc))
        return {"updated": 0, "failed": 1}
    elapsed = time.time() - start
    _banner(name, "done", secs=elapsed, **result)
    return result


def run(args: argparse.Namespace) -> int:
    db.init_schema()

    sub = args.sub
    if sub == "basic":
        from .sync_basic import sync_stock_basic
        _run_sub("basic", sync_stock_basic)
    elif sub == "calendar":
        from .sync_calendar import sync_trade_calendar
        _run_sub("calendar", lambda: sync_trade_calendar(years_back=args.years_back))
    elif sub == "daily":
        from .sync_daily import sync_stock_daily
        _run_sub("daily", lambda: sync_stock_daily(progress_every=args.progress_every))
    elif sub == "daily_basic":
        from .sync_daily_basic import sync_stock_daily_basic
        _run_sub("daily_basic", lambda: sync_stock_daily_basic(args.date))
    elif sub == "valuation":
        from .sync_valuation import sync_stock_valuation
        _run_sub("valuation", lambda: sync_stock_valuation(
            period=args.period,
            workers=args.workers,
            limit=args.limit,
            start_code=args.start_code,
        ))
    elif sub == "margin":
        from .sync_margin import sync_margin_market
        _run_sub("margin", sync_margin_market)
    elif sub == "breadth":
        from .sync_breadth import sync_market_breadth
        _run_sub("breadth", lambda: sync_market_breadth(start_date=args.start_date))
    elif sub == "index":
        from .sync_index import sync_index_daily
        _run_sub("index", sync_index_daily)
    elif sub == "industry":
        from .sync_industry import sync_industry_all
        levels = tuple(int(x) for x in str(args.levels).split(",") if x.strip())
        _run_sub("industry", lambda: sync_industry_all(
            levels=levels or (1, 2),
            with_index_daily=not args.skip_index_daily,
            with_valuation=not args.skip_valuation,
        ))
    elif sub == "financial":
        from .sync_financial import sync_stock_financial
        _run_sub("financial", lambda: sync_stock_financial(max_stocks=args.limit))
    elif sub == "performance":
        from .sync_performance import sync_stock_performance
        _run_sub("performance", lambda: sync_stock_performance(
            periods=[p.strip() for p in args.periods.split(",") if p.strip()] or None,
            with_balance=args.with_balance,
        ))
    elif sub == "all":
        from .sync_basic import sync_stock_basic
        from .sync_calendar import sync_trade_calendar
        from .sync_daily import sync_stock_daily
        from .sync_daily_basic import sync_stock_daily_basic
        from .sync_financial import sync_stock_financial
        from .sync_performance import sync_stock_performance
        from .sync_index import sync_index_daily
        from .sync_margin import sync_margin_market
        from .sync_breadth import sync_market_breadth
        _run_sub("basic", sync_stock_basic)
        _run_sub("calendar", sync_trade_calendar)
        _run_sub("daily", sync_stock_daily)
        _run_sub("daily_basic", sync_stock_daily_basic)
        _run_sub("index", sync_index_daily)
        _run_sub("margin", sync_margin_market)
        _run_sub("breadth", sync_market_breadth)
        _run_sub("financial", lambda: sync_stock_financial(max_stocks=args.limit))
        _run_sub("performance", lambda: sync_stock_performance())
    else:
        _safe_print(f"未知子任务: {sub}")
        return 2

    _safe_print("=== ALL DONE ===")
    try:
        import json
        health = db.health_check()
        _safe_print("db health:", json.dumps(health, ensure_ascii=False))
    except Exception as exc:  # noqa: BLE001
        _safe_print("db health check failed:", exc)
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m data_pipeline.sync_runner",
        description="数据同步统一入口",
    )
    sub = parser.add_subparsers(dest="sub", required=True)
    sub.add_parser("basic", help="同步全市场股票基础信息")
    p_cal = sub.add_parser("calendar", help="同步交易日历")
    p_cal.add_argument("--years-back", type=int, default=3, help="回溯年数(默认 3)")
    p_daily = sub.add_parser("daily", help="同步日线行情(全市场,慢)")
    p_daily.add_argument("--progress-every", type=int, default=50)
    p_db = sub.add_parser("daily_basic", help="同步每日估值")
    p_db.add_argument("date", nargs="?", default=None, help="YYYY-MM-DD;默认今天")
    p_val = sub.add_parser("valuation", help="同步历史估值(PE/PB/市值),供 Value 策略回测")
    p_val.add_argument("--period", default="近三年", choices=["近一年", "近三年", "近五年", "近十年", "全部"])
    p_val.add_argument("--workers", type=int, default=8, help="并发线程数")
    p_val.add_argument("--limit", type=int, default=None, help="只处理前 N 只(测试用)")
    p_val.add_argument("--start-code", default=None, help="只处理 code >= 该值(断点续跑)")
    sub.add_parser("margin", help="同步全市场两融(融资融券)概况")
    p_breadth = sub.add_parser("breadth", help="计算市场宽度与情绪指标")
    p_breadth.add_argument("--start-date", default=None, help="YYYY-MM-DD;默认按分位窗口自动回溯")
    sub.add_parser("index", help="同步关键指数日线")
    p_ind = sub.add_parser("industry", help="同步申万行业(清单/成分股/指数日线)并聚合行业估值")
    p_ind.add_argument("--levels", default="1,2", help="行业层级,逗号分隔(默认 1,2)")
    p_ind.add_argument("--skip-index-daily", action="store_true", help="跳过行业指数日线")
    p_ind.add_argument("--skip-valuation", action="store_true", help="跳过行业估值聚合")
    p_fin = sub.add_parser("financial", help="同步财务摘要(很慢)")
    p_fin.add_argument("--limit", type=int, default=None, help="最多同步多少只股票(测试用)")
    p_perf = sub.add_parser("performance", help="同步全市场业绩报表(按报告期整批,快)")
    p_perf.add_argument("--periods", default="", help="报告期,逗号分隔(YYYY-MM-DD);默认最近 4 个季末")
    p_perf.add_argument("--with-balance", action="store_true", help="额外尝试拉资产负债表补资产负债率(接口不稳)")
    p_all = sub.add_parser("all", help="顺序跑完全部子任务")
    p_all.add_argument("--limit", type=int, default=None, help="financial 子任务只跑前 N 只")
    return parser


def main(argv: list[str] | None = None) -> int:
    # logging:不写 sys.stdout 以避开 GBK 编码问题;信息从 stderr 出去
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    parser = _build_parser()
    args = parser.parse_args(argv)
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
