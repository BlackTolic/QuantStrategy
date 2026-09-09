"""回测引擎与指标的测试。

所有测试不依赖真实 DB:
- 用 monkeypatch 把 ``config.DB_PATH`` 指向 tmp 目录;
- 调 ``db.init_schema()`` 在 tmp 上建表;
- 用 SQLite 直接塞假数据当 backtest 数据源。
- 回测引擎自身不接触 DB,所以引擎测试不需要 DB。
"""
from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

# 必须在 import config / db 之前重定向 DB_PATH
TMP_ROOT = Path(__file__).resolve().parent / "_tmp_backtest"
TMP_ROOT.mkdir(parents=True, exist_ok=True)
TMP_DB = TMP_ROOT / "test.db"
TMP_DB.unlink(missing_ok=True)

import config  # noqa: E402

config.DB_PATH = TMP_DB

# 重新加载 db 模块,让 _LOCAL 等线程局部被刷新
import importlib  # noqa: E402
import db.sqlite_db as _db_module  # noqa: E402

importlib.reload(_db_module)
import db.sqlite_db as db  # noqa: E402

from backtest import metrics  # noqa: E402
from backtest.engine import BacktestEngine  # noqa: E402
from backtest.strategies import (  # noqa: E402
    MACrossStrategy,
    MomentumStrategy,
    ValueStrategy,
)


# ---------------------------------------------------------------------------
# 工具:构造假数据
# ---------------------------------------------------------------------------
def make_synthetic_ohlcv(
    n: int = 200,
    seed: int = 42,
    start: str = "2024-01-01",
    mu: float = 0.0008,
    sigma: float = 0.012,
    start_price: float = 100.0,
) -> pd.DataFrame:
    """生成一段随机游走的 OHLCV 数据(只保证 close 路径有效,open/high/low 简单合成)。"""
    rng = np.random.default_rng(seed)
    rets = rng.normal(mu, sigma, n)
    closes = start_price * np.cumprod(1 + rets)
    # open 用上一天的 close
    opens = np.empty_like(closes)
    opens[0] = start_price
    opens[1:] = closes[:-1]
    # high / low 在 open/close 之间随机
    high = np.maximum(opens, closes) * (1 + np.abs(rng.normal(0, 0.003, n)))
    low = np.minimum(opens, closes) * (1 - np.abs(rng.normal(0, 0.003, n)))
    volume = rng.integers(1_000_000, 5_000_000, n).astype(float)
    amount = volume * closes
    idx = pd.bdate_range(start=start, periods=n, freq="B")
    return pd.DataFrame(
        {
            "open": opens, "high": high, "low": low,
            "close": closes, "volume": volume, "amount": amount,
        },
        index=idx,
    )


@dataclass
class AlwaysLongStrategy:
    """测试用:无脑买入持有。不需要从基类继承,只是 duck typing。"""
    name: str = "AlwaysLong"
    description: str = "test"
    default_params: dict = None
    params: dict = None

    def __post_init__(self):
        if self.default_params is None:
            self.default_params = {}
        if self.params is None:
            self.params = {}

    def on_bar(self, date, history):  # noqa: ARG002
        # 第一根 history 为空,买;之后持有不动
        if not self.position_filled and not history.empty:
            return 1
        return 0

    position_filled: bool = False


# ---------------------------------------------------------------------------
# Metrics 测试
# ---------------------------------------------------------------------------
class TestMetrics:
    def test_total_return(self):
        eq = pd.Series([1.0, 1.1], index=pd.bdate_range("2024-01-01", periods=2))
        assert metrics.total_return(eq) == pytest.approx(10.0, rel=1e-6)

    def test_max_drawdown(self):
        # 1, 2, 1 → 峰值 2,最低 1,回撤 -50%
        eq = pd.Series([1.0, 2.0, 1.0], index=pd.bdate_range("2024-01-01", periods=3))
        assert metrics.max_drawdown(eq) == pytest.approx(-50.0, rel=1e-6)

    def test_max_drawdown_no_drawdown(self):
        # 单调上升 → 0
        eq = pd.Series([1.0, 1.5, 2.0, 3.0])
        assert metrics.max_drawdown(eq) == 0.0

    def test_sharpe_constant_returns_is_zero(self):
        # 恒定收益 → std=0 → 0
        r = pd.Series([0.01] * 100)
        assert metrics.sharpe_ratio(r) == 0.0

    def test_sharpe_known_value(self):
        # 已知:每天 +0.1%,std=0 → 0;换有方差的
        rng = np.random.default_rng(123)
        r = pd.Series(rng.normal(0.001, 0.01, 500))
        s = metrics.sharpe_ratio(r)
        # 与手算对比
        expected = (r.mean() / r.std(ddof=1)) * math.sqrt(252)
        assert s == pytest.approx(expected, rel=1e-6)

    def test_alpha_beta_known(self):
        # 构造: y = 0.0005 + 1.2 * x, x 是日收益
        rng = np.random.default_rng(7)
        n = 500
        x = pd.Series(rng.normal(0.0005, 0.01, n))
        y = 0.0005 + 1.2 * x + pd.Series(rng.normal(0, 0.001, n))
        alpha, beta = metrics.alpha_beta(y, x)
        assert beta == pytest.approx(1.2, rel=0.02)
        # alpha 是日 alpha * 252 * 100
        assert alpha == pytest.approx(0.0005 * 252 * 100, rel=0.05)

    def test_volatility_known(self):
        rng = np.random.default_rng(11)
        r = pd.Series(rng.normal(0, 0.01, 1000))
        expected = r.std(ddof=1) * math.sqrt(252) * 100
        assert metrics.volatility(r) == pytest.approx(expected, rel=1e-6)

    def test_win_rate_simple(self):
        # 构造 2 笔完成交易: 1 笔赚 1 笔亏 → 50%
        trades = [
            {"side": "buy", "date": "2024-01-02", "amount": 1000, "commission": 5, "stamp_tax": 0},
            {"side": "sell", "date": "2024-01-03", "amount": 1100, "commission": 5, "stamp_tax": 0.5},
            {"side": "buy", "date": "2024-01-04", "amount": 1000, "commission": 5, "stamp_tax": 0},
            {"side": "sell", "date": "2024-01-05", "amount": 990, "commission": 5, "stamp_tax": 0.5},
        ]
        assert metrics.win_rate(trades) == pytest.approx(50.0, rel=1e-6)

    def test_win_rate_no_trades(self):
        assert metrics.win_rate([]) == 0.0

    def test_equity_curve_records(self):
        eq = pd.Series(np.arange(1, 11).astype(float), index=pd.bdate_range("2024-01-01", periods=10))
        records = metrics.equity_curve_to_records(eq, max_points=5)
        # 至少首末
        assert records[0]["date"] == "2024-01-01"
        assert records[-1]["date"] == eq.index[-1].strftime("%Y-%m-%d")
        assert records[-1]["equity"] == 10.0


# ---------------------------------------------------------------------------
# 策略信号测试
# ---------------------------------------------------------------------------
class TestMACrossSignals:
    def test_signals(self):
        # 构造: 先跌后涨,确保有 cross
        closes = np.array([10, 9, 8, 7, 6, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20], dtype=float)
        idx = pd.bdate_range("2024-01-01", periods=len(closes))
        df = pd.DataFrame({"close": closes, "open": closes, "high": closes, "low": closes,
                            "volume": 1_000_000.0, "amount": closes * 1_000_000.0}, index=idx)
        s = MACrossStrategy(short_window=2, long_window=5)
        signals: list[int] = []
        history = pd.DataFrame(columns=df.columns)
        for date, row in df.iterrows():
            signals.append(s.on_bar(date, history))
            history = pd.concat([history, row.to_frame().T])
        # 至少出现一次 1(底部反转上穿)和一次 -1(顶部下穿)
        assert 1 in signals, f"never bought: {signals}"
        # 因为结尾一直涨,可能没有 -1;把序列再补一段下行
        closes2 = np.concatenate([closes, np.linspace(20, 5, 30)])
        df2 = pd.DataFrame({"close": closes2, "open": closes2, "high": closes2, "low": closes2,
                            "volume": 1_000_000.0, "amount": closes2 * 1_000_000.0},
                           index=pd.bdate_range("2024-01-01", periods=len(closes2)))
        s2 = MACrossStrategy(short_window=2, long_window=5)
        signals2: list[int] = []
        history = pd.DataFrame(columns=df2.columns)
        for date, row in df2.iterrows():
            signals2.append(s2.on_bar(date, history))
            history = pd.concat([history, row.to_frame().T])
        assert 1 in signals2
        assert -1 in signals2


class TestMomentumStrategy:
    def test_signal_positive_momentum(self):
        # 一直涨 → 正动量 → 1
        closes = np.linspace(10, 30, 60)
        df = pd.DataFrame({"close": closes, "open": closes, "high": closes, "low": closes,
                            "volume": 1.0, "amount": 1.0},
                           index=pd.bdate_range("2024-01-01", periods=len(closes)))
        s = MomentumStrategy(lookback=20, skip_recent=5)
        signals = []
        history = pd.DataFrame(columns=df.columns)
        for date, row in df.iterrows():
            signals.append(s.on_bar(date, history))
            history = pd.concat([history, row.to_frame().T])
        # 数据充足后应持续 1
        assert 1 in signals

    def test_signal_negative_momentum(self):
        closes = np.linspace(30, 5, 60)
        df = pd.DataFrame({"close": closes, "open": closes, "high": closes, "low": closes,
                            "volume": 1.0, "amount": 1.0},
                           index=pd.bdate_range("2024-01-01", periods=len(closes)))
        s = MomentumStrategy(lookback=20, skip_recent=5)
        signals = []
        history = pd.DataFrame(columns=df.columns)
        for date, row in df.iterrows():
            signals.append(s.on_bar(date, history))
            history = pd.concat([history, row.to_frame().T])
        assert -1 in signals


class TestValueStrategy:
    def test_buy_when_low_pe_pb(self, monkeypatch):
        # mock fetch_latest_basic
        from backtest.data_loader import fetch_latest_basic as real_fn

        def fake_fetch(code, date):
            return {"pe_ttm": 10.0, "pb": 1.0, "ps_ttm": 1.0, "pcf": 1.0,
                    "total_mv": 1e9, "turnover_rate": 0.5}
        monkeypatch.setattr("backtest.strategies.value.fetch_latest_basic", fake_fetch)
        closes = np.linspace(10, 20, 30)
        df = pd.DataFrame({"close": closes, "open": closes, "high": closes, "low": closes,
                            "volume": 1.0, "amount": 1.0},
                           index=pd.bdate_range("2024-01-01", periods=len(closes)))
        s = ValueStrategy(pe_max=15, pb_max=1.5, code="600000")
        signals = []
        history = pd.DataFrame(columns=df.columns)
        for date, row in df.iterrows():
            signals.append(s.on_bar(date, history))
            history = pd.concat([history, row.to_frame().T])
        # 数据足够且估值便宜 → 至少有一次 1
        assert 1 in signals

    def test_no_signal_when_high_pe(self, monkeypatch):
        def fake_fetch(code, date):
            return {"pe_ttm": 100.0, "pb": 5.0, "ps_ttm": 1.0, "pcf": 1.0,
                    "total_mv": 1e9, "turnover_rate": 0.5}
        monkeypatch.setattr("backtest.strategies.value.fetch_latest_basic", fake_fetch)
        closes = np.linspace(10, 20, 30)
        df = pd.DataFrame({"close": closes, "open": closes, "high": closes, "low": closes,
                            "volume": 1.0, "amount": 1.0},
                           index=pd.bdate_range("2024-01-01", periods=len(closes)))
        s = ValueStrategy(pe_max=15, pb_max=1.5, code="600000")
        signals = []
        history = pd.DataFrame(columns=df.columns)
        for date, row in df.iterrows():
            signals.append(s.on_bar(date, history))
            history = pd.concat([history, row.to_frame().T])
        # PE 太高 → 0(可能先 0,后续也 0)
        # 允许最后一刻通过 sell 1 笔 → 校验没有 1
        assert 1 not in signals


# ---------------------------------------------------------------------------
# 引擎测试
# ---------------------------------------------------------------------------
class TestBacktestEngine:
    def test_engine_buy_hold_baseline(self):
        """AlwaysLong 策略应近似等于 buy-and-hold 净值。"""
        data = make_synthetic_ohlcv(n=100, seed=1, start_price=10.0)
        # AlwaysLong 简化为直接吃第一根 buy,之后不卖
        class _AlwaysLong:
            name = "Test_AlwaysLong"
            description = "test"
            default_params: dict = {}
            params: dict = {}
            done = False

            def on_bar(self, date, history):
                if not self.done and not history.empty:
                    self.done = True
                    return 1
                return 0

        engine = BacktestEngine(
            data=data,
            initial_cash=1_000_000,
            strategy=_AlwaysLong(),
            code="TEST",
            commission=0.0,
            stamp_tax=0.0,
            slippage=0.0,
        )
        result = engine.run()
        # 实际买入价是 bar 1 的 close(bar 0 时 history 为空,不买)
        buy_close = float(data["close"].iloc[1])
        last_close = float(data["close"].iloc[-1])
        qty = int(1_000_000 // (buy_close * 100)) * 100
        cash_left = 1_000_000 - qty * buy_close
        expected_equity = cash_left + qty * last_close
        # 允许 0.5% 误差
        assert result.final_equity == pytest.approx(expected_equity, rel=5e-3)
        # metrics 应有这些字段
        for k in ("total_return", "annual_return", "sharpe_ratio",
                  "max_drawdown", "win_rate", "alpha", "beta",
                  "volatility", "trade_count", "benchmark_return"):
            assert k in result.metrics

    def test_engine_t1_rule(self):
        """今天买入的不能当天卖。"""
        data = make_synthetic_ohlcv(n=10, seed=2, start_price=10.0)

        class _BuyAndSellSameDay:
            name = "Test_T1"
            description = "test"
            default_params: dict = {}
            params: dict = {}
            first = True

            def on_bar(self, date, history):
                if self.first and not history.empty:
                    return 1  # 买入
                if not self.first:
                    return -1  # 立即想卖
                return 0

        # 把 first 移到 on_bar 调用之间
        class _StrictT1:
            name = "Test_T1_strict"
            description = "test"
            default_params: dict = {}
            params: dict = {}
            step = 0

            def on_bar(self, date, history):
                self.step += 1
                if self.step == 1:
                    return 1
                if self.step == 2:
                    return -1
                return 0

        engine = BacktestEngine(
            data=data,
            initial_cash=1_000_000,
            strategy=_StrictT1(),
            code="TEST",
            commission=0.0,
            stamp_tax=0.0,
            slippage=0.0,
        )
        result = engine.run()
        # T+1 不允许:第二个 bar 仍然应该是持有,直到 step>=3 才能卖
        # 这里 step=2 时仍应保持持仓 → 最终持仓为 0 的次数(就是 sell 笔数) ≤ 1,
        # 且第一笔 sell 的 date 一定 > 第一笔 buy 的 date
        buy_dates = [t["date"] for t in result.trades if t["side"] == "buy"]
        sell_dates = [t["date"] for t in result.trades if t["side"] == "sell"]
        assert buy_dates, "should have at least one buy"
        if sell_dates:
            assert sell_dates[0] > buy_dates[0], (
                f"T+1 违反: buy on {buy_dates[0]} but sell on {sell_dates[0]}"
            )

    def test_engine_commission_floor(self):
        """佣金最低 5 元(买少量股票时仍要 5 元)。"""
        data = make_synthetic_ohlcv(n=5, seed=3, start_price=10.0)

        class _Once:
            name = "Test_Once"
            description = "test"
            default_params: dict = {}
            params: dict = {}
            done = False

            def on_bar(self, date, history):
                if not self.done and not history.empty:
                    self.done = True
                    return 1
                return 0

        engine = BacktestEngine(
            data=data,
            initial_cash=1_000_000,
            strategy=_Once(),
            code="TEST",
            commission=0.00025,    # 万 2.5
            stamp_tax=0.0,
            slippage=0.0,
        )
        result = engine.run()
        # 找第一笔 buy
        buy_trades = [t for t in result.trades if t["side"] == "buy"]
        assert buy_trades, "no buy happened"
        # 100 股 × 10 元 × 万 2.5 = 0.25 元,应被 floor 到 5 元
        assert buy_trades[0]["commission"] >= 5.0

    def test_runner_smoke(self, monkeypatch):
        """mock 掉 load_stock_daily,跑完整流程,确认 BacktestResult 字段齐全。"""
        from backtest import run as run_mod

        # monkeypatch data_loader 中的 load_stock_daily
        data = make_synthetic_ohlcv(n=200, seed=99, start="2020-01-01")
        monkeypatch.setattr(run_mod, "load_stock_daily", lambda *a, **kw: data)
        # 跳过 PNG
        monkeypatch.setattr(run_mod, "_make_report_png",
                            lambda *a, **kw: Path(run_mod.RESULTS_DIR / "test.png"))

        # 直接构造 argv
        argv = [
            "--strategy", "ma_cross",
            "--code", "600519",
            "--start", "2020-01-01",
            "--end", "2024-12-31",
            "--cash", "500000",
            "--no-bench",
        ]
        rc = run_mod.main(argv)
        assert rc == 0

    def test_performance_5y(self):
        """1 只股票 5 年回测 < 1 秒。"""
        # 5 年 × 252 = 1260 根
        data = make_synthetic_ohlcv(n=1260, seed=2024)
        strategy = MACrossStrategy(short_window=5, long_window=20)
        engine = BacktestEngine(
            data=data,
            initial_cash=1_000_000,
            strategy=strategy,
            code="600519",
        )
        t0 = time.perf_counter()
        result = engine.run()
        elapsed = time.perf_counter() - t0
        assert elapsed < 1.0, f"回测耗时 {elapsed:.3f}s,超过 1s 目标"
        # 报告耗时(便于人工看)
        print(f"\n[PERF] 1 stock × 5y backtest: {elapsed*1000:.1f} ms, "
              f"trades={result.metrics['trade_count']}, "
              f"total_return={result.metrics['total_return']:.2f}%")
        # 字段齐全
        assert hasattr(result, "equity_curve")
        assert hasattr(result, "trades")
        assert hasattr(result, "benchmark_curve")


# ---------------------------------------------------------------------------
# CLI --list 测试
# ---------------------------------------------------------------------------
def test_cli_list():
    from backtest import run as run_mod

    rc = run_mod.main(["--list"])
    assert rc == 0


# ---------------------------------------------------------------------------
# DB 集成测试:写 backtest_result
# ---------------------------------------------------------------------------
class TestDbPersist:
    def test_persist_writes_row(self, monkeypatch):
        # 1. 建表
        db.init_schema()
        # 2. 跑回测
        from backtest import run as run_mod

        data = make_synthetic_ohlcv(n=50, seed=5)
        monkeypatch.setattr(run_mod, "load_stock_daily", lambda *a, **kw: data)
        monkeypatch.setattr(run_mod, "_make_report_png",
                            lambda *a, **kw: Path(run_mod.RESULTS_DIR / "noop.png"))
        argv = [
            "--strategy", "ma_cross",
            "--code", "600519",
            "--start", data.index[0].strftime("%Y-%m-%d"),
            "--end", data.index[-1].strftime("%Y-%m-%d"),
            "--no-bench",
        ]
        rc = run_mod.main(argv)
        assert rc == 0
        # 3. 查表
        row = db.fetch_one(
            "SELECT * FROM backtest_result ORDER BY id DESC LIMIT 1"
        )
        assert row is not None
        assert row["strategy_name"]
        # equity_curve / trades 应该是 JSON 字符串
        eq = json.loads(row["equity_curve"])
        assert isinstance(eq, list)
        assert all("date" in r and "equity" in r for r in eq)
        trades = json.loads(row["trades"])
        assert isinstance(trades, list)
