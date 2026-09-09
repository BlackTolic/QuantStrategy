"""Momentum 策略 — N 日动量(跳过最近 K 天避免反转)。"""
from __future__ import annotations

from typing import ClassVar

import pandas as pd

from .base import Strategy


class MomentumStrategy(Strategy):
    """``lookback`` 日动量(跳过最近 ``skip_recent`` 天),正 → 买,负 → 卖。"""

    name: ClassVar[str] = "Momentum"
    description: ClassVar[str] = (
        "计算 lookback 日动量,跳过最近 skip_recent 天;动量为正买入,为负卖出。"
    )
    default_params: ClassVar[dict] = {"lookback": 20, "skip_recent": 5}

    def __init__(self, **params) -> None:
        super().__init__(**params)
        if self.lookback <= 0 or self.skip_recent < 0:
            raise ValueError("lookback must be > 0, skip_recent must be >= 0")
        # 总需要的历史长度:取 lookback + skip_recent
        self._min_len = self.lookback + self.skip_recent

    def on_bar(self, date: pd.Timestamp, history: pd.DataFrame) -> int:
        if len(history) < self._min_len:
            return 0
        closes = history["close"].astype(float)
        # 取 skip_recent 天之前的那根 vs 之前 lookback 天的收盘
        target_idx = -(self.skip_recent + 1)
        ref_idx = -(self._min_len)
        try:
            target_price = float(closes.iloc[target_idx])
            ref_price = float(closes.iloc[ref_idx])
        except (IndexError, ValueError):
            return 0
        if ref_price <= 0 or pd.isna(target_price) or pd.isna(ref_price):
            return 0
        change = target_price / ref_price - 1.0
        if change > 0:
            return 1
        if change < 0:
            return -1
        return 0
