"""策略基类。

约定:
- :meth:`Strategy.on_bar` 接收 **截至 date 前一天** 的历史窗口(不含 date 当天),
  避免未来函数。
- 返回值: ``1`` 全仓买入、``0`` 持有不动、``-1`` 全部卖出。
- 策略不做仓位 / 资金管理,只给信号;具体撮合由
  :class:`backtest.engine.BacktestEngine` 完成。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import ClassVar

import pandas as pd


class Strategy(ABC):
    """所有策略的抽象基类。"""

    #: 人类可读的名字(用于报告 / 数据库记录)
    name: ClassVar[str] = ""
    #: 策略说明
    description: ClassVar[str] = ""
    #: 默认参数字典
    default_params: ClassVar[dict] = {}

    def __init__(self, **params) -> None:
        # 默认参数 + 用户参数(覆盖)
        merged = {**self.default_params, **params}
        for k, v in merged.items():
            setattr(self, k, v)
        self.params: dict = dict(merged)

    @abstractmethod
    def on_bar(self, date: pd.Timestamp, history: pd.DataFrame) -> int:
        """每个交易日触发一次。

        Args:
            date: 当前交易日(收盘价已确定)。
            history: 截至 ``date - 1`` 的所有历史 OHLCV(列:open/high/low/close/volume/amount)。

        Returns:
            ``1`` 买入 / ``0`` 持有 / ``-1`` 卖出。
        """

    def __repr__(self) -> str:  # pragma: no cover - 调试辅助
        params = ", ".join(f"{k}={v!r}" for k, v in self.params.items())
        return f"{type(self).__name__}({params})"
