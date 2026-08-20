"""A 股行情与估值筛选命令行工具。"""

from __future__ import annotations

import argparse
from pathlib import Path

from quant_screening import (
    fetch_a_share_spot,
    filter_volume_breakouts,
    load_csv,
    restrict_to_codes,
    screen_stocks,
    write_csv,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="A 股成交量、PE、PB 筛选工具")
    # 子命令将“获取快照”和“筛选数据”分开，避免筛选本地 CSV 时产生网络依赖。
    commands = parser.add_subparsers(dest="command", required=True)

    fetch = commands.add_parser("fetch", help="从 AKShare 拉取 A 股实时快照")
    fetch.add_argument("--cache", default="data/a_share_spot.csv", help="原始数据缓存路径")

    screen = commands.add_parser("screen", help="按指标筛选股票")
    # 两种数据来源只能选其一：--fetch 获取最新快照，--source 则复用已有数据。
    source = screen.add_mutually_exclusive_group(required=True)
    source.add_argument("--fetch", action="store_true", help="实时拉取数据")
    source.add_argument("--source", help="输入 CSV 路径")
    screen.add_argument("--cache", default="data/a_share_spot.csv", help="实时拉取时的缓存路径")
    screen.add_argument("--watchlist", help="可选观察池 CSV；须含 code（或代码）列")
    screen.add_argument("--min-volume", type=float, help="最小成交量（手）")
    screen.add_argument("--max-volume", type=float, help="最大成交量（手）")
    screen.add_argument("--min-amount", type=float, help="最小成交额（元）")
    screen.add_argument("--max-pe", type=float, help="最大动态 PE")
    screen.add_argument("--min-pe", type=float, help="最小动态 PE")
    screen.add_argument("--max-pb", type=float, help="最大 PB")
    screen.add_argument("--min-pb", type=float, help="最小 PB")
    screen.add_argument("--min-turnover", type=float, help="最小换手率（%%）")
    screen.add_argument("--max-turnover", type=float, help="最大换手率（%%）")
    screen.add_argument("--volume-breakout-window", type=int, help="当日成交量须突破此前 N 个交易日最大值")
    screen.add_argument("--history-delay", type=float, default=0.5, help="新浪日线请求间隔（秒，默认 0.5）")
    screen.add_argument("--sort", default="volume", choices=["volume", "amount", "pe", "pb", "turnover_rate", "market_cap"], help="排序字段")
    screen.add_argument("--ascending", action="store_true", help="升序排序（默认降序）")
    screen.add_argument("--limit", type=int, default=50, help="最多显示的结果数，0 表示不限制")
    screen.add_argument("--output", help="结果 CSV 输出路径")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    if args.command == "fetch":
        data = fetch_a_share_spot()
        write_csv(data, args.cache)
        print(f"已获取 {len(data)} 条记录，缓存至: {args.cache}")
        return

    # 统一为 DataFrame 后再执行筛选，使实时数据和离线 CSV 走同一套业务逻辑。
    data = fetch_a_share_spot() if args.fetch else load_csv(args.source)
    if args.fetch:
        write_csv(data, args.cache)
        print(f"已获取 {len(data)} 条记录，缓存至: {args.cache}")

    # screen_stocks 只接收实际启用的边界；值为 None 的条件会被安全忽略。
    if args.watchlist:
        watchlist = load_csv(args.watchlist)
        data = restrict_to_codes(data, watchlist["code"])
        print(f"观察池: {len(data)} 只")

    filters = {
        "min_volume": args.min_volume, "max_volume": args.max_volume,
        "min_amount": args.min_amount, "min_pe": args.min_pe, "max_pe": args.max_pe,
        "min_pb": args.min_pb, "max_pb": args.max_pb,
        "min_turnover": args.min_turnover, "max_turnover": args.max_turnover,
    }
    # 先筛选再排序，既减少排序的数据量，也保证 limit 取得的是筛选后的最优结果。
    result = screen_stocks(data, **filters)
    if args.volume_breakout_window is not None:
        result = filter_volume_breakouts(result, args.volume_breakout_window, args.history_delay)
    result = result.sort_values(args.sort, ascending=args.ascending)
    if args.output:
        write_csv(result, args.output)
        print(f"筛选结果已保存至: {args.output}")
    # limit=0 是显式的“不截断”约定，便于导出或查看全量匹配记录。
    shown = result if args.limit == 0 else result.head(args.limit)
    print(f"符合条件: {len(result)} 只（展示 {len(shown)} 只）")
    print(shown.to_string(index=False))


if __name__ == "__main__":
    main()

