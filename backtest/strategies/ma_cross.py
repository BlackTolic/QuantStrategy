"""MA Cross 策略 — 经典均线交叉。"""
from __future__ import annotations

from collections import deque
from typing import ClassVar

import pandas as pd

from .base import Strategy


class MACrossStrategy(Strategy):
    """短均线上穿长均线 → 买入;下穿 → 卖出。

    性能:内部用 deque + 滑动和,on_bar 一次 O(1)。
    """

    name: ClassVar[str] = "MA Cross"
    description: ClassVar[str] = "短周期均线上穿长周期均线买入,下穿卖出。"
    default_params: ClassVar[dict] = {"short_window": 5, "long_window": 20}

    def __init__(self, **params) -> None:
        super().__init__(**params)
        if self.short_window <= 0 or self.long_window <= 0:
            raise ValueError("window must be positive")
        if self.short_window >= self.long_window:
            raise ValueError(
                f"short_window ({self.short_window}) must be < long_window ({self.long_window})"
            )
        self._buf: deque[float] = deque(maxlen=self.long_window)
        self._short_sum: float = 0.0
        self._short_count: int = 0
        self._prev_diff: float | None = None

    def on_bar(self, date: pd.Timestamp, history: pd.DataFrame) -> int:
        # 兼容旧 API: 直接读 history 最后一根的 close
        if history is None or history.empty:
            return 0
        last_close = float(history["close"].iloc[-1])

        if pd.isna(last_close):
            return 0

        # 更新 short 滑动和(只维护 short_window 长度)
        if self._short_count < self.short_window:
            self._short_sum += last_close
            self._short_count += 1
        else:
            # 弹出最早一值(下面 _buf 提供)
            old = self._buf[0] if len(self._buf) >= self.short_window else 0
            self._short_sum = self._short_sum - old + last_close
        self._buf.append(last_close)

        if len(self._buf) < self.long_window:
            return 0

        long_ma = sum(self._buf) / self.long_window
        short_ma = self._short_sum / self.short_window
        diff = short_ma - long_ma
        prev = self._prev_diff
        self._prev_diff = diff

        if prev is None:
            return 0
        if prev <= 0 and diff > 0:
            return 1
        if prev >= 0 and diff < 0:
            return -1
        return 0
