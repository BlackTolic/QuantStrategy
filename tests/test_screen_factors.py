"""选股因子引擎单元测试(纯计算,不依赖 DB 数据)。"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import screen_factors as sf  # noqa: E402


def _panel() -> pd.DataFrame:
    frame = pd.DataFrame(
        {
            "code": ["000001", "000002", "000003", "000004"],
            "name": ["甲", "乙", "丙", "丁"],
            "pe_ttm": [10.0, 30.0, -5.0, np.nan],
            "pb": [1.0, 3.0, 2.0, 1.5],
            "ma_bull": [True, False, True, True],
            "chg_20": [5.0, -3.0, 12.0, np.nan],
            "is_st": [False, False, True, False],
            "industry": ["银行", "银行", "通信", "食品饮料"],
        }
    )
    frame = frame.set_index("code")
    frame.index.name = "code"
    return frame


def test_apply_filters_range_excludes_missing_values():
    """给了区间条件时,缺该指标的股票直接排除(不能证明满足条件)。"""
    result = sf.apply_filters(_panel(), {"pe_ttm": {"min": 0, "max": 20}})
    assert list(result.index) == ["000001"]


def test_apply_filters_excludes_negative_pe_when_valuation_used():
    """亏损股 PE 为负,按估值筛选时必须排除(与 CLI 版口径一致)。"""
    result = sf.apply_filters(_panel(), {"pe_ttm": {"max": 40}})
    assert "000003" not in result.index
    assert "000004" not in result.index   # PE 缺失
    assert list(result.index) == ["000001", "000002"]


def test_apply_filters_only_lower_bound():
    result = sf.apply_filters(_panel(), {"chg_20": {"min": 0}})
    assert list(result.index) == ["000001", "000003"]


def test_apply_filters_flag_true_keeps_only_true():
    result = sf.apply_filters(_panel(), {"ma_bull": {"flag": True}})
    assert list(result.index) == ["000001", "000003", "000004"]


def test_apply_filters_flag_false_keeps_only_false():
    result = sf.apply_filters(_panel(), {"ma_bull": {"flag": False}})
    assert list(result.index) == ["000002"]


def test_apply_filters_ignores_unknown_field_and_empty_spec():
    panel = _panel()
    result = sf.apply_filters(panel, {"no_such_field": {"min": 1}, "pe_ttm": {}})
    assert list(result.index) == list(panel.index)


def test_coverage_reports_non_null_ratio():
    coverage = sf.coverage(_panel())
    assert coverage["pe_ttm"] == 75.0
    assert coverage["pb"] == 100.0


def test_filter_fields_metadata_is_consistent():
    fields = sf.filter_fields()
    keys = [f["key"] for f in fields]
    assert len(keys) == len(set(keys)), "筛选字段 key 不能重复"
    for field in fields:
        assert field["type"] in {"range", "flag"}
        if field["type"] == "range":
            assert field.get("scale", 1) > 0


def test_column_meta_contains_base_and_filter_columns():
    keys = {c["key"] for c in sf.column_meta()}
    assert {"code", "name", "price", "change_pct"} <= keys
    assert {"pe_ttm", "ma_bull", "rsi_12"} <= keys


def test_rsi_bounds_on_monotonic_series():
    """一路上涨的序列 RSI 应接近 100,一路下跌接近 0。"""
    index = pd.date_range("2024-01-01", periods=60, freq="D")
    up = pd.DataFrame({"A": np.arange(1.0, 61.0)}, index=index)
    down = pd.DataFrame({"A": np.arange(60.0, 0.0, -1.0)}, index=index)
    rsi_up = sf._rsi(up, 12)["A"].iloc[-1]
    rsi_down = sf._rsi(down, 12)["A"].iloc[-1]
    assert rsi_up > 95
    assert rsi_down < 5


def test_streak_counts_consecutive_true():
    flags = pd.DataFrame({"A": [False, True, True, False, True]}, index=range(5))
    result = sf._streak(flags)
    assert list(result["A"]) == [0.0, 1.0, 2.0, 0.0, 1.0]


def test_max_drawdown_is_deeper_than_distance_to_high():
    """V 形走势:距高点回撤接近 0,但窗口内最大回撤要深得多。"""
    index = pd.date_range("2024-01-01", periods=80, freq="D")
    # 先从 100 跌到 60,再回到 100 —— 收盘几乎回到原点,但中途回撤 40%
    close = pd.DataFrame({"A": np.concatenate([np.linspace(100, 60, 40), np.linspace(60, 100, 40)])},
                          index=index)
    high = close + 1.0
    low = close - 1.0
    volume = pd.DataFrame({"A": 1000.0}, index=index)
    factors = sf._compute_technical(
        {"close": close, "high": high, "low": low, "volume": volume}
    )
    dd_60 = float(factors["dd_60"]["A"])
    max_dd_60 = float(factors["max_dd_60"]["A"])
    assert max_dd_60 < dd_60, "最大回撤必须比当前距高点回撤更深"
    assert max_dd_60 < -30, f"V 形走势的 60 日最大回撤应超过 30%,实际 {max_dd_60:.1f}%"


def test_default_report_periods_are_past_quarters():
    from datetime import date

    from data_pipeline.sync_performance import default_report_periods

    periods = default_report_periods(4, today=date(2026, 12, 13))
    assert periods == ["2026-09-30", "2026-06-30", "2026-03-31", "2025-12-31"]


# ---------------------------------------------------------------------------
# 估值历史百分位
# ---------------------------------------------------------------------------
def test_percentile_of_history_position():
    """当前值在历史序列里的位置:越高越接近 100。"""
    matrix = np.array([
        [10.0, 20.0],
        [12.0, 18.0],
        [14.0, 16.0],
        [16.0, 14.0],
    ], dtype=np.float32)
    current = np.array([16.0, 14.0], dtype=np.float32)
    result = sf._percentile_of_history(matrix, current, None)
    # 第 1 列:历史 [10,12,14,16],当前 16 → 4/4 = 100
    assert result[0] == 100.0
    # 第 2 列:历史 [20,18,16,14],当前 14 → 1/4 = 25
    assert result[1] == 25.0


def test_percentile_negative_current_is_nan():
    """亏损股(当前 PE 为负)没有分位,必须是 NaN 而不是 0。"""
    matrix = np.array([[10.0], [12.0], [14.0]], dtype=np.float32)
    result = sf._percentile_of_history(matrix, np.array([-5.0], dtype=np.float32), None)
    assert np.isnan(result[0])


def test_percentile_window_limits_history():
    """窗口只取最近 N 根,更早的历史不参与计算。"""
    matrix = np.array([
        [1.0],   # 很久以前(估值很低)
        [1.0],
        [50.0],
        [50.0],
    ], dtype=np.float32)
    current = np.array([25.0], dtype=np.float32)
    # 只看最近 2 根(都是 50)→ 没有不高于 25 的 → 0%
    assert sf._percentile_of_history(matrix, current, 2)[0] == 0.0
    # 看全部 4 根 → 2 天不高于 25 → 2/4 = 50%
    assert sf._percentile_of_history(matrix, current, None)[0] == 50.0


def test_percentile_fields_are_windowed_with_targets():
    """PE/PB 百分位是窗口化字段:同一个 key 在不同窗口落到不同列。"""
    fields = {f["key"]: f for f in sf.filter_fields()}
    assert fields["pe_pct"]["windowed"] is True
    assert fields["pe_pct"]["targets"] == {"1y": "pe_pct_1y", "3y": "pe_pct_3y"}
    assert fields["pb_pct"]["targets"] == {"1y": "pb_pct_1y", "3y": "pb_pct_3y"}
    # 面板里必须有这些具体列
    columns = {c["key"] for c in sf.column_meta()}
    assert {"pe_pct_1y", "pe_pct_3y", "pb_pct_1y", "pb_pct_3y"} <= columns


def test_percentile_columns_exist_in_panel_definition():
    assert set(sf.PERCENTILE_COLUMNS) == {
        "pe_pct_1y", "pe_pct_3y", "pb_pct_1y", "pb_pct_3y",
    }


def test_valuation_matrix_excludes_non_trading_days():
    """周末/节假日的"前值填充"行不能进历史样本。

    否则"近 1 年"窗口(244 根)实际只覆盖约 8 个月,分位也会被重复样本扭曲。
    """
    import sqlite3

    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE stock_daily_basic (code TEXT, date TEXT, pe_ttm REAL, pb REAL)")
    conn.execute("CREATE TABLE trade_calendar (date TEXT PRIMARY KEY, is_open INTEGER)")
    conn.execute("CREATE TABLE stock_daily (code TEXT, date TEXT)")
    conn.executemany(
        "INSERT INTO trade_calendar VALUES (?, 1)",
        [("2024-01-04",), ("2024-01-05",)],
    )
    conn.executemany(
        "INSERT INTO stock_daily VALUES (?, ?)",
        [("000001", "2024-01-04"), ("000001", "2024-01-05")],
    )
    conn.executemany(
        "INSERT INTO stock_daily_basic VALUES (?, ?, ?, ?)",
        [
            ("000001", "2024-01-04", 10.0, 1.0),   # 交易日
            ("000001", "2024-01-05", 20.0, 2.0),   # 交易日
            ("000001", "2024-01-06", 20.0, 2.0),   # 周六:前值填充,应被剔除
            ("000001", "2024-01-07", 20.0, 2.0),   # 周日:前值填充,应被剔除
        ],
    )
    pe_matrix, pb_matrix, dates, codes = sf._load_valuation_matrices(conn)
    conn.close()

    assert dates == ["2024-01-04", "2024-01-05"]
    assert codes == ["000001"]
    assert pe_matrix.shape == (2, 1)
    assert pb_matrix[0, 0] == 1.0 and pb_matrix[1, 0] == 2.0
