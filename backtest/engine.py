"""向量化单标的日线回测引擎。

本引擎 **不是事件循环**,而是按天推进:
- 每个交易日:取截至前一天的历史 → 调 ``strategy.on_bar`` → 根据信号成交
- 成交遵循 A 股规则:T+1、100 股一手、佣金最低 5 元、印花税只卖
- 同时维护一条 buy-and-hold 基准曲线,便于对比

为什么不引入 backtrader / vectorbt:
- 数据已经在 DB,只需日线频次,自研足够,见 ARCHITECTURE §3。
- 依赖更少,debug 更容易,性能在单标的下没问题(目标 5 年 < 1 秒)。
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, ClassVar

import numpy as np
import pandas as pd

from config import (
    BACKTEST_DEFAULT_COMMISSION,
    BACKTEST_DEFAULT_INITIAL_CASH,
    BACKTEST_DEFAULT_SLIPPAGE,
    BACKTEST_DEFAULT_STAMP_TAX,
)
from . import metrics
from .strategies.base import Strategy

logger = logging.getLogger(__name__)

# A 股一手 = 100 股
LOT_SIZE: int = 100
# 佣金最低 5 元
COMMISSION_MIN: float = 5.0


# ---------------------------------------------------------------------------
# 数据类
# ---------------------------------------------------------------------------
@dataclass
class Position:
    """单标的持仓。"""
    code: str
    qty: int = 0
    cost_basis: float = 0.0          # 加权平均成本(不含费)
    entry_date: pd.Timestamp | None = None

    @property
    def is_long(self) -> bool:
        return self.qty > 0


@dataclass
class Trade:
    """一次成交记录。"""
    date: str
    code: str
    side: str                         # 'buy' / 'sell'
    price: float                      # 含滑点
    qty: int
    amount: float                     # 成交金额(不含费)
    commission: float
    stamp_tax: float

    def to_dict(self) -> dict:
        return {
            "date": self.date,
            "code": self.code,
            "side": self.side,
            "price": round(self.price, 4),
            "qty": self.qty,
            "amount": round(self.amount, 2),
            "commission": round(self.commission, 2),
            "stamp_tax": round(self.stamp_tax, 2),
        }


@dataclass
class BacktestResult:
    """回测结果汇总。"""
    strategy_name: str
    parameters: dict
    start_date: str
    end_date: str
    initial_cash: float
    final_equity: float
    metrics: dict
    equity_curve: pd.Series
    benchmark_curve: pd.Series | None
    trades: list[dict] = field(default_factory=list)
    notes: str = ""

    def to_dict(self) -> dict:
        return {
            "strategy_name": self.strategy_name,
            "parameters": self.parameters,
            "start_date": self.start_date,
            "end_date": self.end_date,
            "initial_cash": self.initial_cash,
            "final_equity": round(self.final_equity, 2),
            "metrics": self.metrics,
            "trade_count": len(self.trades),
        }


# ---------------------------------------------------------------------------
# 引擎
# ---------------------------------------------------------------------------
class BacktestEngine:
    """单标的日线回测引擎。"""

    def __init__(
        self,
        data: pd.DataFrame,
        initial_cash: float = BACKTEST_DEFAULT_INITIAL_CASH,
        strategy: Strategy | None = None,
        benchmark: pd.DataFrame | None = None,
        commission: float = BACKTEST_DEFAULT_COMMISSION,
        stamp_tax: float = BACKTEST_DEFAULT_STAMP_TAX,
        slippage: float = BACKTEST_DEFAULT_SLIPPAGE,
        code: str = "",
    ) -> None:
        if data is None or data.empty:
            raise ValueError("BacktestEngine requires non-empty price data")
        required = {"open", "high", "low", "close"}
        missing = required - set(data.columns)
        if missing:
            raise ValueError(f"data missing required columns: {missing}")
        if not isinstance(data.index, pd.DatetimeIndex):
            raise ValueError("data.index must be DatetimeIndex")
        self.data = data.sort_index()
        self.benchmark = benchmark
        self.initial_cash = float(initial_cash)
        self.strategy = strategy
        self.commission = float(commission)
        self.stamp_tax = float(stamp_tax)
        self.slippage = float(slippage)
        self.code = code or (self.strategy.params.get("code", "") if self.strategy else "")

        # 状态
        self.cash: float = self.initial_cash
        self.position = Position(code=self.code)
        self.trades: list[Trade] = []
        self.equity_records: list[tuple[pd.Timestamp, float]] = []
        self.bench_records: list[tuple[pd.Timestamp, float]] = []

    # ------------------------------------------------------------------
    # 主入口
    # ------------------------------------------------------------------
    def run(self) -> BacktestResult:
        """执行完整回测,返回 :class:`BacktestResult`。"""
        if self.strategy is None:
            raise ValueError("BacktestEngine.run() requires a strategy")

        logger.info(
            "Backtest start: code=%s strategy=%s cash=%.2f rows=%d",
            self.code or "?", type(self.strategy).__name__,
            self.initial_cash, len(self.data),
        )

        # 第一个交易日尚未开盘 → 用 close 估值,作为期初净值
        first_date = self.data.index[0]
        first_close = float(self.data["close"].iloc[0])
        self.equity_records.append((first_date, self.initial_cash))

        # 准备基准 buy-and-hold 曲线(回测期首日按 close 全仓买入,末日按 close 估值)
        self._prepare_benchmark(first_date, first_close)

        history = self.data  # 用 iloc 视图,避免 O(n²) 的 pd.concat

        for i, (date, row) in enumerate(self.data.iterrows()):
            close = float(row["close"])
            if math.isnan(close) or close <= 0:
                # 数据异常,跳过
                self.equity_records.append((date, self._current_equity(close=first_close)))
                self._record_benchmark(date, first_close)
                continue

            # 1) 调策略(history 用 iloc[:i] 切片,不含 date 当天,避免未来函数)
            signal = 0
            window = history.iloc[:i] if i > 0 else history.iloc[:0]
            if self.strategy is not None and not window.empty:
                try:
                    signal = int(self.strategy.on_bar(date, window))
                except Exception:
                    logger.exception("Strategy on_bar failed at %s", date)
                    signal = 0
            else:
                # 第一根,history 为空 → 视为 0
                signal = 0

            # 2) 按 signal 撮合
            self._execute(signal, date, close)

            # 3) 收市后记 equity / bench
            self.equity_records.append((date, self._current_equity(close=close)))
            self._record_benchmark(date, close)

        # 构造返回对象
        equity_curve = pd.Series(
            [v for _, v in self.equity_records],
            index=[d for d, _ in self.equity_records],
            name="equity",
        )
        if self.bench_records:
            bench_curve = pd.Series(
                [v for _, v in self.bench_records],
                index=[d for d, _ in self.bench_records],
                name="benchmark",
            )
        else:
            bench_curve = None

        # 终值若仍有持仓 → 按最后一日 close 强制平仓(只是估值,记录为一笔模拟 sell)
        final_equity = float(equity_curve.iloc[-1])
        if self.position.is_long and not math.isnan(final_equity):
            # 不写实际 trade,仅在 notes 提醒
            note = "回测结束时仍有持仓,按末日收盘价估值"
        else:
            note = ""

        all_metrics = metrics.compute_all(equity_curve, bench_curve, [t.to_dict() for t in self.trades])

        result = BacktestResult(
            strategy_name=self.strategy.name or type(self.strategy).__name__,
            parameters=dict(self.strategy.params),
            start_date=str(self.data.index[0].date()),
            end_date=str(self.data.index[-1].date()),
            initial_cash=self.initial_cash,
            final_equity=final_equity,
            metrics=all_metrics,
            equity_curve=equity_curve,
            benchmark_curve=bench_curve,
            trades=[t.to_dict() for t in self.trades],
            notes=note,
        )
        logger.info(
            "Backtest done: total_return=%.2f%% sharpe=%.2f mdd=%.2f%% trades=%d",
            all_metrics.get("total_return", 0),
            all_metrics.get("sharpe_ratio", 0),
            all_metrics.get("max_drawdown", 0),
            len(self.trades),
        )
        return result

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------
    def _execute(self, signal: int, date: pd.Timestamp, close: float) -> None:
        """根据 signal 在 ``date`` 收盘时按 close +/- 滑点撮合。"""
        if signal == 1 and not self.position.is_long:
            self._buy(date, close)
        elif signal == -1 and self.position.is_long:
            # T+1:今天买入的不能当天卖
            if (
                self.position.entry_date is not None
                and pd.Timestamp(date) <= pd.Timestamp(self.position.entry_date)
            ):
                return
            self._sell(date, close)
        # signal == 0: 无操作

    def _buy(self, date: pd.Timestamp, close: float) -> None:
        price = close * (1.0 + self.slippage)
        if price <= 0:
            return
        # 预留 5% 现金做 buffer(避免全部卡死),保证不超买
        affordable_amount = self.cash * (1.0 - self.slippage)
        # 最大可买金额(扣佣金)
        max_buy_amount = affordable_amount / (1.0 + self.commission)
        # 100 股一手
        qty = int(max_buy_amount // (price * LOT_SIZE)) * LOT_SIZE
        if qty <= 0:
            return
        amount = price * qty
        commission = max(amount * self.commission, COMMISSION_MIN)
        total_cost = amount + commission
        if total_cost > self.cash:
            # 重新算 qty,保证不超
            max_amount = (self.cash - COMMISSION_MIN) / (1.0 + self.commission)
            qty = int(max_amount // (price * LOT_SIZE)) * LOT_SIZE
            if qty <= 0:
                return
            amount = price * qty
            commission = max(amount * self.commission, COMMISSION_MIN)
            total_cost = amount + commission
            if total_cost > self.cash:
                return

        # 加权平均成本
        new_cost = self.position.cost_basis * self.position.qty + amount
        new_qty = self.position.qty + qty
        self.position.cost_basis = new_cost / new_qty if new_qty > 0 else 0.0
        self.position.qty = new_qty
        if self.position.entry_date is None:
            self.position.entry_date = pd.Timestamp(date)
        self.cash -= total_cost

        self.trades.append(Trade(
            date=pd.Timestamp(date).strftime("%Y-%m-%d"),
            code=self.code,
            side="buy",
            price=price,
            qty=qty,
            amount=amount,
            commission=commission,
            stamp_tax=0.0,
        ))

    def _sell(self, date: pd.Timestamp, close: float) -> None:
        if not self.position.is_long:
            return
        price = close * (1.0 - self.slippage)
        if price <= 0:
            return
        qty = self.position.qty
        amount = price * qty
        commission = max(amount * self.commission, COMMISSION_MIN)
        stamp = amount * self.stamp_tax
        total_received = amount - commission - stamp
        self.cash += total_received

        self.trades.append(Trade(
            date=pd.Timestamp(date).strftime("%Y-%m-%d"),
            code=self.code,
            side="sell",
            price=price,
            qty=qty,
            amount=amount,
            commission=commission,
            stamp_tax=stamp,
        ))

        # 清仓
        self.position.qty = 0
        self.position.cost_basis = 0.0
        self.position.entry_date = None

    def _current_equity(self, close: float) -> float:
        if math.isnan(close) or close <= 0:
            return self.cash
        return self.cash + self.position.qty * close

    # ------------------------------------------------------------------
    # 基准(buy-and-hold)
    # ------------------------------------------------------------------
    def _prepare_benchmark(self, first_date: pd.Timestamp, first_close: float) -> None:
        """准备基准曲线。

        规则:回测期第一根 bar 用 close 全仓买入,记录股数;之后每天按 close 估值。
        同样按 100 股一手 + 佣金最低 5 元(只算一次)。
        """
        if self.benchmark is None or self.benchmark.empty:
            # 退路:用 data 自身的 close 当基准(buy-and-hold of the same stock)
            if first_close <= 0:
                self._bench_initial = None
                return
            # 用 data 的 close 当基准
            self._bench_use_data = True
            self._bench_shares = int(
                (self.initial_cash * (1.0 - self.slippage))
                / (first_close * (1.0 + self.slippage) * LOT_SIZE)
            ) * LOT_SIZE
            self._bench_shares = max(self._bench_shares, 0)
            commission = max(
                first_close * self._bench_shares * self.commission, COMMISSION_MIN
            )
            self._bench_cash = self.initial_cash - first_close * self._bench_shares - commission
        else:
            self._bench_use_data = False
            bench_close = float(self.benchmark["close"].iloc[0])
            if bench_close <= 0 or math.isnan(bench_close):
                self._bench_initial = None
                return
            self._bench_shares = int(
                (self.initial_cash * (1.0 - self.slippage))
                / (bench_close * (1.0 + self.slippage) * LOT_SIZE)
            ) * LOT_SIZE
            self._bench_shares = max(self._bench_shares, 0)
            commission = max(
                bench_close * self._bench_shares * self.commission, COMMISSION_MIN
            )
            self._bench_cash = self.initial_cash - bench_close * self._bench_shares - commission

    def _record_benchmark(self, date: pd.Timestamp, close: float) -> None:
        """每个交易日记录基准净值。"""
        if not hasattr(self, "_bench_shares"):
            return
        if getattr(self, "_bench_use_data", False):
            price = close
        else:
            try:
                row = self.benchmark.loc[date]
                price = float(row["close"])
            except (KeyError, ValueError):
                # 基准当天没数据,沿用前一个值(取最后一个已知)
                if self.bench_records:
                    # 用最后记录的价格平推 → 直接复制上一条
                    self.bench_records.append((date, self.bench_records[-1][1]))
                    return
                price = float("nan")
        if math.isnan(price) or price <= 0:
            return
        equity = self._bench_cash + self._bench_shares * price
        self.bench_records.append((date, equity))
