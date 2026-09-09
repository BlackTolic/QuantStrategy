"""回测业绩指标 — 全部为纯函数。

为什么是纯函数:
- 测试容易 — 不依赖全局状态,给定相同 Series 必出相同结果。
- 复用性 — 同一套指标可以同时跑策略 / 基准 / 子组合,无副作用。
- 解耦 — 计算逻辑不耦合在 :class:`BacktestEngine` 里,后续
  :class:`PortfolioEngine` / 外部 API 都能直接调用。
"""
from __future__ import annotations

import math
from typing import Final, Sequence

import numpy as np
import pandas as pd

from config import BACKTEST_TRADING_DAYS_PER_YEAR

_TRADING_DAYS: Final[int] = int(BACKTEST_TRADING_DAYS_PER_YEAR)


# ---------------------------------------------------------------------------
# 单指标
# ---------------------------------------------------------------------------
def total_return(equity: pd.Series) -> float:
    """累计收益率(%)。

    ``equity`` 是带 DatetimeIndex 的资产曲线(单位:元 或 净值均可,只看比例)。
    """
    if equity is None or len(equity) == 0:
        return 0.0
    start = float(equity.iloc[0])
    end = float(equity.iloc[-1])
    if start == 0 or math.isnan(start):
        return 0.0
    return (end / start - 1.0) * 100.0


def annual_return(equity: pd.Series) -> float:
    """年化收益率(%)。使用实际交易日数(非自然年)做年化。"""
    if equity is None or len(equity) < 2:
        return 0.0
    n_days = max(int(len(equity) - 1), 1)
    total = total_return(equity) / 100.0
    return ((1.0 + total) ** (_TRADING_DAYS / n_days) - 1.0) * 100.0


def sharpe_ratio(returns: pd.Series, rf: float = 0.0) -> float:
    """年化夏普。``rf`` 为日化无风险利率(默认 0)。

    使用样本标准差(``ddof=1``)和均值,公式:
    ``sharpe = (mean - rf) / std * sqrt(252)``。

    注:对完全常数序列,``ddof=1`` 下的 ``np.std`` 在浮点精度内
    不严格为 0(会有 ``~1e-17`` 量级),这里用 ``1e-12`` 的绝对阈值
    兜底,避免算出 ``inf``/``huge``。
    """
    if returns is None or len(returns) < 2:
        return 0.0
    arr = pd.Series(returns).astype(float).to_numpy()
    excess = arr - rf
    std = float(np.std(excess, ddof=1))
    if math.isnan(std) or std < 1e-12:
        return 0.0
    return float(np.mean(excess) / std * math.sqrt(_TRADING_DAYS))


def max_drawdown(equity: pd.Series) -> float:
    """最大回撤(%),返回负数(0 表示没有回撤)。

    算法:对 equity 计算累计最高 / 当前 比值 - 1,再取最小值。
    """
    if equity is None or len(equity) == 0:
        return 0.0
    arr = np.asarray(equity, dtype=float)
    if np.all(np.isnan(arr)):
        return 0.0
    # 累计最高
    running_max = np.maximum.accumulate(arr)
    # 防 0
    running_max = np.where(running_max == 0, np.nan, running_max)
    drawdown = arr / running_max - 1.0
    return float(np.nanmin(drawdown) * 100.0)


def win_rate(trades: Sequence[dict]) -> float:
    """胜率(%)。

    评判标准:对每笔"完成"的交易(buy 之后跟 sell),计算 sell.amount - buy.amount
    减去对应佣金/印花税,>0 算盈利。
    """
    if not trades:
        return 0.0
    pairs: list[tuple[dict, dict]] = []
    open_buy: dict | None = None
    for t in trades:
        if t.get("side") == "buy":
            open_buy = t
        elif t.get("side") == "sell" and open_buy is not None:
            pairs.append((open_buy, t))
            open_buy = None
    if not pairs:
        return 0.0

    wins = 0
    for buy, sell in pairs:
        buy_cost = float(buy.get("amount", 0.0)) + float(buy.get("commission", 0.0))
        sell_recv = float(sell.get("amount", 0.0)) \
            - float(sell.get("commission", 0.0)) \
            - float(sell.get("stamp_tax", 0.0))
        if sell_recv - buy_cost > 0:
            wins += 1
    return wins / len(pairs) * 100.0


def alpha_beta(
    strategy_ret: pd.Series,
    bench_ret: pd.Series,
) -> tuple[float, float]:
    """用 OLS 回归 ``strategy_ret = alpha + beta * bench_ret + eps`` 求 alpha / beta。

    收益已是日度百分比(例如 0.01 表示 +1%),alpha 按年化返回(%)。
    """
    if strategy_ret is None or bench_ret is None or len(strategy_ret) < 2:
        return 0.0, 0.0
    # 按日期对齐
    sr = pd.Series(strategy_ret).astype(float)
    br = pd.Series(bench_ret).astype(float)
    aligned = pd.concat([sr.rename("s"), br.rename("b")], axis=1, join="inner").dropna()
    if len(aligned) < 2:
        return 0.0, 0.0

    x = aligned["b"].to_numpy()
    y = aligned["s"].to_numpy()
    x_mean = x.mean()
    y_mean = y.mean()
    var_x = float(((x - x_mean) ** 2).sum())
    if var_x <= 0:
        return 0.0, 0.0
    beta = float(((x - x_mean) * (y - y_mean)).sum() / var_x)
    alpha_daily = float(y_mean - beta * x_mean)
    alpha_annual = alpha_daily * _TRADING_DAYS * 100.0  # 输入是比例,转 %
    return alpha_annual, beta


def volatility(returns: pd.Series) -> float:
    """年化波动率(%)。"""
    if returns is None or len(returns) < 2:
        return 0.0
    arr = pd.Series(returns).astype(float).to_numpy()
    std = float(np.std(arr, ddof=1))
    if math.isnan(std):
        return 0.0
    return std * math.sqrt(_TRADING_DAYS) * 100.0


# ---------------------------------------------------------------------------
# 辅助:序列转换
# ---------------------------------------------------------------------------
def equity_curve_to_records(
    equity: pd.Series,
    bench: pd.Series | None = None,
    max_points: int = 500,
) -> list[dict]:
    """把 equity / bench 序列压成最多 ``max_points`` 个点的列表。

    优先等距采样;benchmark 用 index 联合 + reindex 对齐。
    """
    if equity is None or len(equity) == 0:
        return []

    if len(equity) > max_points:
        step = max(1, len(equity) // max_points)
        idx = list(range(0, len(equity), step))
        if idx[-1] != len(equity) - 1:
            idx.append(len(equity) - 1)
        eq_sample = equity.iloc[idx]
        if bench is not None:
            bench_aligned = bench.reindex(equity.index)
            bench_sample = bench_aligned.iloc[idx]
        else:
            bench_sample = None
    else:
        eq_sample = equity
        bench_sample = bench.reindex(equity.index) if bench is not None else None

    records: list[dict] = []
    for i, (dt, eq_val) in enumerate(eq_sample.items()):
        record = {
            "date": pd.Timestamp(dt).strftime("%Y-%m-%d"),
            "equity": round(float(eq_val), 2) if not math.isnan(float(eq_val)) else None,
        }
        if bench_sample is not None and i < len(bench_sample):
            bv = float(bench_sample.iloc[i]) if not pd.isna(bench_sample.iloc[i]) else None
            record["benchmark"] = round(bv, 2) if bv is not None else None
        else:
            record["benchmark"] = None
        records.append(record)
    return records


def compute_all(
    equity: pd.Series,
    bench_equity: pd.Series | None,
    trades: Sequence[dict],
) -> dict:
    """一次性拿全所有指标,返回 dict。

    字段:
        total_return, annual_return, sharpe_ratio, max_drawdown,
        win_rate, alpha, beta, volatility, trade_count, benchmark_return
    """
    eq = equity.dropna() if equity is not None else pd.Series(dtype=float)
    bench = bench_equity.dropna() if bench_equity is not None else None

    # 收益序列(百分比)
    if len(eq) >= 2:
        strat_ret = eq.pct_change().dropna()
    else:
        strat_ret = pd.Series(dtype=float)

    if bench is not None and len(bench) >= 2:
        bench_ret = bench.pct_change().dropna()
        bench_return = total_return(bench)
    else:
        bench_ret = pd.Series(dtype=float)
        bench_return = 0.0

    alpha, beta = alpha_beta(strat_ret, bench_ret) if len(bench_ret) > 0 else (0.0, 0.0)

    return {
        "total_return": round(total_return(eq), 4),
        "annual_return": round(annual_return(eq), 4),
        "sharpe_ratio": round(sharpe_ratio(strat_ret), 4),
        "max_drawdown": round(max_drawdown(eq), 4),
        "win_rate": round(win_rate(trades), 4),
        "alpha": round(alpha, 4),
        "beta": round(beta, 4),
        "volatility": round(volatility(strat_ret), 4),
        "trade_count": len(trades),
        "benchmark_return": round(bench_return, 4),
    }
