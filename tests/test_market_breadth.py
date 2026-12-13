"""市场宽度 / 情绪指标的单元测试(不联网、不碰真实 DB)。

覆盖:
* ``compute_sentiment`` 的加权合成与分档边界
* 涨跌停阈值的推导规则(板块档位 + 主板 ST 降级)
* ``sync_market_breadth`` 的端到端(用 tmp DB + 造出来的行情数据)
"""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pandas as pd
import pytest

import config


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
@pytest.fixture()
def tmp_db(monkeypatch, tmp_path: Path):
    """重定向 config.DB_PATH 到 tmp 目录,并 reload db 包。"""
    tmp_db_file = tmp_path / "test_breadth.db"
    monkeypatch.setattr(config, "DB_PATH", tmp_db_file)

    for mod_name in [k for k in sys.modules if k == "db" or k.startswith("db.")]:
        del sys.modules[mod_name]
    import db  # noqa: F401
    import db.sqlite_db  # noqa: F401
    for mod_name in [k for k in sys.modules if k.startswith("data_pipeline.")]:
        del sys.modules[mod_name]
    import data_pipeline  # noqa: F401

    import db.sqlite_db as _sqlite
    _sqlite.close_thread_connection()
    db.init_schema()

    # 硬性 assert:确保 DB 真的指向 tmp(防止以后 reload 顺序变了写穿真实 DB)
    real_db = Path(r"F:\Code\Project\13INVESTMENT\QuantStrategy\db\quant.db")
    assert _sqlite.DB_PATH != real_db, (
        f"DB_PATH 没切到 tmp!当前={_sqlite.DB_PATH},这会污染真实 DB。"
    )
    assert _sqlite.DB_PATH == tmp_db_file, (
        f"DB_PATH 指向不明位置: {_sqlite.DB_PATH}"
    )

    yield tmp_db_file
    _sqlite.close_thread_connection()


def _seed_market(db, series: dict[str, list[tuple[str, float]]]):
    """往 stock_daily / stock_basic 里塞测试行情。

    :param series: ``{code: [(date, close), ...]}``
    """
    rows = []
    basics = []
    for code, points in series.items():
        basics.append((code, f"名称{code}", "SH" if code.startswith("6") else "SZ"))
        for date, close in points:
            rows.append((code, date, close, 1_000_000.0, close * 1_000_000.0))
    # stock_daily 有指向 stock_basic 的外键,必须先插基础信息
    db.executemany(
        "INSERT OR REPLACE INTO stock_basic (code, name, exchange) VALUES (?, ?, ?)",
        basics,
    )
    db.executemany(
        "INSERT OR REPLACE INTO stock_daily (code, date, close, volume, amount) "
        "VALUES (?, ?, ?, ?, ?)",
        rows,
    )


# ---------------------------------------------------------------------------
# 情绪温度合成
# ---------------------------------------------------------------------------
def test_sentiment_all_components_max():
    """四个分项都给满分时,情绪温度应接近 100 且档位为"过热"。"""
    from data_pipeline.sync_breadth import compute_sentiment

    row = pd.Series({
        "advance_ratio": 100.0,
        "total_stocks": 100,
        "limit_up_count": 20,
        "limit_down_count": 0,
        "amount_percentile": 100.0,
        "index_chg_5d": 3.0,
    })
    score, level = compute_sentiment(row)
    assert score > 95
    assert level == "过热"


def test_sentiment_all_components_min():
    """四个分项都给最低分时,情绪温度应接近 0 且档位为"冰点"。"""
    from data_pipeline.sync_breadth import compute_sentiment

    row = pd.Series({
        "advance_ratio": 0.0,
        "total_stocks": 100,
        "limit_up_count": 0,
        "limit_down_count": 20,
        "amount_percentile": 0.0,
        "index_chg_5d": -3.0,
    })
    score, level = compute_sentiment(row)
    assert score < 5
    assert level == "冰点"


def test_sentiment_missing_component_renormalizes():
    """缺一个分项时,其余分项按剩余权重归一化 —— 不能把整体拉向 50 分。"""
    from data_pipeline.sync_breadth import compute_sentiment

    row = pd.Series({
        "advance_ratio": 100.0,
        "total_stocks": 100,
        "limit_up_count": 0,
        "limit_down_count": 0,
        "amount_percentile": None,
        "index_chg_5d": None,
    })
    score, _ = compute_sentiment(row)
    # 上涨占比 100 + 涨跌停净强度 0 -> 加权后应明显高于 50
    assert score > 60


def test_sentiment_levels():
    """分档边界:20/40/60/80。"""
    from data_pipeline.sync_breadth import _sentiment_level

    assert _sentiment_level(10) == "冰点"
    assert _sentiment_level(30) == "偏冷"
    assert _sentiment_level(50) == "中性"
    assert _sentiment_level(70) == "偏热"
    assert _sentiment_level(90) == "过热"


# ---------------------------------------------------------------------------
# 涨跌停阈值推导
# ---------------------------------------------------------------------------
def test_limit_threshold_by_board(tmp_db):
    """创业板单日涨 20% 算涨停;主板单日涨 10% 才算涨停。"""
    import db
    import data_pipeline.sync_breadth as sb

    dates = [f"2026-01-{i:02d}" for i in range(1, 21)]
    # 前 19 天横盘,最后一天跳涨
    # 创业板 300001:10.0 -> 12.0 = +20%
    chuangye = [(d, 10.0) for d in dates[:-1]] + [(dates[-1], 12.0)]
    # 主板 600001:10.0 -> 11.0 = +10%
    main = [(d, 10.0) for d in dates[:-1]] + [(dates[-1], 11.0)]
    _seed_market(db, {"300001": chuangye, "600001": main})

    records = sb.compute_market_breadth(start_date=dates[0])
    assert records, "应当算出至少一天的宽度数据"

    last = records[-1]
    assert last["limit_up_count"] == 2, "创业板 20% 与主板 10% 都应算涨停"
    assert last["up_count"] == 2


def test_main_board_nine_percent_not_limit(tmp_db):
    """主板单日涨 9.5%(未到 10%)不应算涨停。"""
    import db
    import data_pipeline.sync_breadth as sb

    dates = [f"2026-01-{i:02d}" for i in range(1, 21)]
    main = [(d, 10.0) for d in dates[:-1]] + [(dates[-1], 10.95)]
    _seed_market(db, {"600001": main})

    records = sb.compute_market_breadth(start_date=dates[0])
    last = records[-1]
    assert last["limit_up_count"] == 0
    assert last["up_count"] == 1


def test_chuangye_nineteen_percent_not_limit(tmp_db):
    """创业板单日涨 19%(未到 20%)不算涨停 —— 阈值确实按板块区分。"""
    import db
    import data_pipeline.sync_breadth as sb

    dates = [f"2026-01-{i:02d}" for i in range(1, 21)]
    chuangye = [(d, 10.0) for d in dates[:-1]] + [(dates[-1], 11.9)]
    _seed_market(db, {"300001": chuangye})

    records = sb.compute_market_breadth(start_date=dates[0])
    last = records[-1]
    assert last["limit_up_count"] == 0
    assert last["up_count"] == 1


# ---------------------------------------------------------------------------
# 端到端
# ---------------------------------------------------------------------------
def test_sync_market_breadth_writes_table(tmp_db):
    """sync_market_breadth 应把结果写进 market_breadth,并记一条同步日志。"""
    import db
    import data_pipeline.sync_breadth as sb

    dates = [f"2026-01-{i:02d}" for i in range(1, 21)]
    series = {
        "600001": [(d, 10.0 + i * 0.05) for i, d in enumerate(dates)],   # 主板涨
        "300001": [(d, 10.0 - i * 0.05) for i, d in enumerate(dates)],   # 创业板跌
    }
    _seed_market(db, series)

    result = sb.sync_market_breadth(start_date=dates[0])
    assert result["failed"] == 0
    assert result["updated"] > 0

    rows = db.fetch_all("SELECT date, sentiment, sentiment_level FROM market_breadth")
    assert rows
    assert all(r["sentiment"] is not None for r in rows)
    assert all(r["sentiment_level"] for r in rows)

    log = db.fetch_all(
        "SELECT sync_type, status FROM data_sync_log WHERE sync_type='breadth' "
        "ORDER BY id DESC LIMIT 1"
    )
    assert log, "expected a 'breadth' sync log row"
    assert log[0]["status"] == "success"


def test_sync_market_breadth_empty_db(tmp_db):
    """空库时不应崩,应返回 0 行。"""
    import data_pipeline.sync_breadth as sb

    result = sb.sync_market_breadth()
    assert result["updated"] == 0
    assert result["failed"] == 0
