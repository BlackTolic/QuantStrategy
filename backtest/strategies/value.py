"""Value 策略 — 低 PE / 低 PB。

每日根据 ``stock_daily_basic`` 拿最近一次估值;
PE/PB 都低于阈值 → 买入;任一高于阈值 → 0(不卖空);数据缺失 → 0。
"""
from __future__ import annotations

from typing import ClassVar

import pandas as pd

from backtest.data_loader import fetch_latest_basic

from .base import Strategy


class ValueStrategy(Strategy):
    """PE_TTM 和 PB 同时低于阈值时买入;不满足则空仓。"""

    name: ClassVar[str] = "Value (Low PE/PB)"
    description: ClassVar[str] = (
        "每天取 stock_daily_basic 最近一条 PE_TTM/PB,均低于阈值时买入。"
    )
    default_params: ClassVar[dict] = {"pe_max": 15.0, "pb_max": 1.5, "code": ""}

    def __init__(self, **params) -> None:
        super().__init__(**params)
        if self.pe_max <= 0 or self.pb_max <= 0:
            raise ValueError("pe_max / pb_max must be positive")
        if not self.code:
            raise ValueError("ValueStrategy requires a non-empty 'code' parameter")
        self._held: bool = False

    def on_bar(self, date: pd.Timestamp, history: pd.DataFrame) -> int:
        date_str = pd.Timestamp(date).strftime("%Y-%m-%d")
        basic = fetch_latest_basic(self.code, date_str)
        pe = basic.get("pe_ttm")
        pb = basic.get("pb")
        # 数据缺失 → 维持现状
        if pe is None or pb is None:
            return 0
        if pe <= 0 or pb <= 0:
            # 负 PE / 负 PB 通常意味着亏损,价值策略不参与
            return 0
        if pe <= self.pe_max and pb <= self.pb_max:
            if not self._held:
                self._held = True
                return 1
            return 0
        # 不满足阈值
        if self._held:
            self._held = False
            return -1
        return 0
