"""CLI 入口: ``python -m backtest.run ...``。

功能:
- ``--list`` 列出所有内置策略
- ``--strategy <key> --code <600519> --start ... --end ... [--cash ...] [--benchmark ...] [--no-bench]``
  跑单次回测,生成 PNG 报告 + 写 ``backtest_result`` 表
"""
from __future__ import annotations

import argparse
import io
import json
import logging
import sys
import time
from datetime import datetime
from pathlib import Path

import matplotlib
# 必须在 import pyplot 之前设置 backend,避免 headless 环境崩溃
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

import pandas as pd  # noqa: E402

# 中文字体兼容
plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "Arial Unicode MS", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False

# 让 ``python -m backtest.run`` 与 ``python backtest/run.py`` 都能跑
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import BACKTEST_DEFAULT_INITIAL_CASH  # noqa: E402
from db.sqlite_db import execute as db_execute  # noqa: E402
from db.sqlite_db import init_schema  # noqa: E402
from .data_loader import load_index_daily, load_stock_daily  # noqa: E402
from .engine import BacktestEngine  # noqa: E402
from .strategies import get_strategy, list_strategies  # noqa: E402

# 日志
LOG_DIR = Path(__file__).resolve().parent.parent / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stderr),
        logging.FileHandler(LOG_DIR / "backtest.log", encoding="utf-8"),
    ],
)
logger = logging.getLogger("backtest.run")

# 报告输出目录
RESULTS_DIR = Path(__file__).resolve().parent.parent / "results"
RESULTS_DIR.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
def _ensure_utf8_stdio() -> None:
    """强制 stdout/stderr 用 UTF-8,避免 Windows GBK 控制台乱码。

    只在 __main__ 入口调用;import 阶段调用会破坏 pytest 的 capsys。
    """
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is None or not hasattr(stream, "buffer"):
            continue
        try:
            if stream.closed:
                continue
            new_stream = io.TextIOWrapper(
                stream.buffer, encoding="utf-8",
                errors="replace", line_buffering=True,
            )
            setattr(sys, stream_name, new_stream)
        except Exception:
            # pytest / IDE 已接管,直接放过
            pass
def _format_metrics(metrics: dict) -> str:
    return (
        f"  累计收益: {metrics['total_return']:>8.2f}%\n"
        f"  年化收益: {metrics['annual_return']:>8.2f}%\n"
        f"  夏普比率: {metrics['sharpe_ratio']:>8.3f}\n"
        f"  最大回撤: {metrics['max_drawdown']:>8.2f}%\n"
        f"  胜    率: {metrics['win_rate']:>8.2f}%\n"
        f"  波动率  : {metrics['volatility']:>8.2f}%\n"
        f"  Alpha   : {metrics['alpha']:>8.4f}\n"
        f"  Beta    : {metrics['beta']:>8.4f}\n"
        f"  交易次数: {metrics['trade_count']:>8d}\n"
        f"  基准收益: {metrics['benchmark_return']:>8.2f}%"
    )


def _make_report_png(result, out_path: Path) -> Path:
    """生成 PNG 报告。"""
    fig, (ax1, ax2) = plt.subplots(
        2, 1, figsize=(12, 8), dpi=110,
        gridspec_kw={"height_ratios": [3, 1]},
    )
    eq = result.equity_curve
    ax1.plot(eq.index, eq.values, label=f"策略 {result.strategy_name}", color="#1f77b4", linewidth=1.6)
    if result.benchmark_curve is not None:
        ax2_bench = result.benchmark_curve
        ax1.plot(
            ax2_bench.index, ax2_bench.values,
            label="基准 (Buy & Hold)", color="#ff7f0e",
            linewidth=1.2, alpha=0.85,
        )
    ax1.set_title(
        f"{result.strategy_name} on {result.parameters.get('code', '?')} "
        f"({result.start_date} → {result.end_date})"
    )
    ax1.set_ylabel("Equity (元)")
    ax1.grid(True, alpha=0.3)
    ax1.legend(loc="best")

    # 回撤
    cummax = eq.cummax()
    drawdown = (eq / cummax - 1.0) * 100.0
    ax2.fill_between(eq.index, drawdown.values, 0, color="#d62728", alpha=0.35, label="回撤 %")
    ax2.set_ylabel("Drawdown %")
    ax2.set_xlabel("Date")
    ax2.grid(True, alpha=0.3)
    ax2.legend(loc="best")

    # 在副标题里塞主要指标
    metrics_text = (
        f"Total {result.metrics['total_return']:.2f}%  "
        f"Annual {result.metrics['annual_return']:.2f}%  "
        f"Sharpe {result.metrics['sharpe_ratio']:.2f}  "
        f"MDD {result.metrics['max_drawdown']:.2f}%"
    )
    fig.suptitle(metrics_text, fontsize=10, y=0.995)

    fig.tight_layout()
    fig.savefig(out_path, bbox_inches="tight")
    plt.close(fig)
    return out_path


def _persist_result(result, code: str, benchmark_code: str | None) -> int:
    """把回测结果写入 ``backtest_result`` 表,返回 lastrowid。"""
    insert_sql = """
        INSERT INTO backtest_result(
            strategy_name, parameters, start_date, end_date,
            initial_cash, total_return, annual_return, sharpe_ratio, max_drawdown,
            win_rate, trade_count, benchmark_code, benchmark_return, alpha, beta,
            equity_curve, trades, notes
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """
    params = (
        result.strategy_name,
        json.dumps(result.parameters, ensure_ascii=False),
        result.start_date,
        result.end_date,
        result.initial_cash,
        result.metrics["total_return"],
        result.metrics["annual_return"],
        result.metrics["sharpe_ratio"],
        result.metrics["max_drawdown"],
        result.metrics["win_rate"],
        result.metrics["trade_count"],
        benchmark_code,
        result.metrics["benchmark_return"],
        result.metrics["alpha"],
        result.metrics["beta"],
        json.dumps(
            [
                {"date": str(idx.date()), "equity": round(float(v), 2)}
                for idx, v in result.equity_curve.items()
            ],
            ensure_ascii=False,
        ),
        json.dumps(result.trades, ensure_ascii=False),
        result.notes or "",
    )
    # 直接用 cursor.lastrowid 取 id
    from db.sqlite_db import _get_connection  # 局部引用避免污染

    with _get_connection() as conn:
        cur = conn.execute(insert_sql, params)
        return int(cur.lastrowid or 0)


# ---------------------------------------------------------------------------
# 命令
# ---------------------------------------------------------------------------
def cmd_list(_: argparse.Namespace) -> int:
    strategies = list_strategies()
    print(f"已注册的内置策略({len(strategies)} 个):")
    print("=" * 60)
    for s in strategies:
        print(f"  * {s['key']:<12} {s['name']}")
        print(f"    description: {s['description']}")
        print(f"    default_params: {s['default_params']}")
        print()
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    # 1. 加载数据
    logger.info("加载 %s 的日线数据 [%s, %s]", args.code, args.start, args.end)
    try:
        data = load_stock_daily(args.code, args.start, args.end)
    except Exception as exc:
        logger.error("加载日线数据失败: %s", exc)
        print(f"\n[ERROR] 加载数据失败: {exc}\n请确认数据库已初始化并已同步 daily 数据。", file=sys.stderr)
        return 2

    if data.empty:
        msg = (
            f"没有找到 {args.code} 在 {args.start} ~ {args.end} 的日线数据。\n"
            "请先跑数据同步: python -m data_pipeline.sync_runner daily"
        )
        print(f"[ERROR] {msg}", file=sys.stderr)
        return 2

    # 2. 加载基准(可选)
    bench = None
    bench_code: str | None = None
    if not args.no_bench:
        bench_code = args.benchmark
        try:
            bench = load_index_daily(bench_code, args.start, args.end)
            if bench.empty:
                logger.warning("基准 %s 无数据,跳过基准", bench_code)
                bench = None
                bench_code = None
        except Exception:
            logger.exception("加载基准 %s 失败,继续无基准回测", bench_code)
            bench = None
            bench_code = None

    # 3. 实例化策略
    extra_params: dict = {}
    if args.strategy == "value":
        extra_params["code"] = args.code
    try:
        strategy = get_strategy(args.strategy, **extra_params, **(args.params or {}))
    except Exception as exc:
        logger.error("策略初始化失败: %s", exc)
        print(f"[ERROR] 策略初始化失败: {exc}", file=sys.stderr)
        return 2

    print("=" * 60)
    print(f"策略: {strategy.name} ({type(strategy).__name__})")
    print(f"参数: {strategy.params}")
    print(f"标的: {args.code}  区间: {args.start} → {args.end}")
    print(f"初始资金: {args.cash:,.2f}  基准: {bench_code or 'N/A'}")
    print(f"日线数据: {len(data)} 行  ({data.index[0].date()} ~ {data.index[-1].date()})")
    print("=" * 60)

    # 4. 跑回测
    t0 = time.perf_counter()
    engine = BacktestEngine(
        data=data,
        initial_cash=args.cash,
        strategy=strategy,
        benchmark=bench,
        code=args.code,
    )
    try:
        result = engine.run()
    except Exception as exc:
        logger.exception("回测失败")
        print(f"\n[ERROR] 回测失败: {exc}", file=sys.stderr)
        return 1
    elapsed = time.perf_counter() - t0
    print(f"\n[OK] 回测完成,耗时 {elapsed:.3f} 秒")
    print("\n[业绩]")
    print(_format_metrics(result.metrics))
    print(f"  最终权益: {result.final_equity:,.2f} 元\n")

    # 5. 出 PNG
    png_name = f"backtest_{args.strategy}_{args.code}_{args.start}_{args.end}.png"
    out_png = RESULTS_DIR / png_name
    try:
        _make_report_png(result, out_png)
        size_kb = out_png.stat().st_size / 1024
        print(f"[OK] 报告已生成: {out_png}  ({size_kb:.1f} KB)")
    except Exception:
        logger.exception("生成 PNG 报告失败")
        print("[WARN] 生成 PNG 报告失败,继续入库", file=sys.stderr)

    # 6. 入库
    try:
        init_schema()
        rid = _persist_result(result, args.code, bench_code)
        print(f"[OK] 已写入 backtest_result (id={rid})")
    except Exception:
        logger.exception("写入 backtest_result 失败")
        print("[WARN] 写入 backtest_result 失败,详见日志", file=sys.stderr)

    return 0


# ---------------------------------------------------------------------------
# 参数解析
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m backtest.run",
        description="A 股本地日线回测 CLI",
    )
    p.add_argument("--list", action="store_true", help="列出所有内置策略后退出")
    p.add_argument("--strategy", help="策略 key,例如 ma_cross / momentum / value")
    p.add_argument("--code", help="股票代码,例如 600519")
    p.add_argument("--start", help="起始日期 YYYY-MM-DD")
    p.add_argument("--end", help="结束日期 YYYY-MM-DD")
    p.add_argument(
        "--cash", type=float, default=BACKTEST_DEFAULT_INITIAL_CASH,
        help="初始资金(默认 1,000,000)",
    )
    p.add_argument(
        "--benchmark", default="000300",
        help="基准指数代码(默认 000300 沪深300)",
    )
    p.add_argument("--no-bench", action="store_true", help="不使用基准")
    p.add_argument(
        "--param", dest="params", action="append", default=[],
        help="策略参数覆盖,格式 key=value,可多次传入",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    # 解析 --param key=value
    parsed_params: dict = {}
    for raw in args.params:
        if "=" not in raw:
            print(f"[WARN] 忽略非法参数: {raw!r}(需要 key=value)", file=sys.stderr)
            continue
        k, v = raw.split("=", 1)
        try:
            parsed_params[k.strip()] = json.loads(v)
        except json.JSONDecodeError:
            # 当字符串
            parsed_params[k.strip()] = v
    args.params = parsed_params

    if args.list:
        return cmd_list(args)

    missing = [n for n in ("strategy", "code", "start", "end") if not getattr(args, n)]
    if missing:
        parser.error(f"缺少必填参数: {', '.join('--' + n for n in missing)}")

    return cmd_run(args)


if __name__ == "__main__":  # pragma: no cover
    _ensure_utf8_stdio()
    sys.exit(main())
