"""data_pipeline 的 smoke test。

设计:
* 不依赖网络 —— 所有 akshare 接口都被 monkeypatch 掉
* 不污染真实 DB —— ``config.DB_PATH`` 被重定向到 tmp 目录,
  然后 ``importlib.reload`` 让 ``db.sqlite_db`` 重新读 ``config.DB_PATH``
* 验证 ``sync_basic`` 的端到端:
    - mock 出来的股票能正确 upsert 进 ``stock_basic``
    - exchange 按代码前缀推断(SH/SZ/BJ)
    - ``data_sync_log`` 多一条 ``sync_type='basic'`` 的记录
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
    """重定向 config.DB_PATH 到 tmp 目录,并 reload db.sqlite_db。"""
    tmp_db_file = tmp_path / "test_quant.db"
    monkeypatch.setattr(config, "DB_PATH", tmp_db_file)

    # 重新加载 db 包,使 ``db.sqlite_db`` 重新读 ``config.DB_PATH``(顶层 ``from config import DB_PATH``)
    if "db" in sys.modules:
        for mod_name in [k for k in sys.modules if k == "db" or k.startswith("db.")]:
            del sys.modules[mod_name]
    import db  # noqa: F401
    import db.sqlite_db  # noqa: F401
    # 重新加载 data_pipeline 子模块,避免它们持有旧 db 模块引用
    for mod_name in [k for k in sys.modules if k.startswith("data_pipeline.")]:
        del sys.modules[mod_name]
    import data_pipeline  # noqa: F401
    import data_pipeline.source_akshare  # noqa: F401
    import data_pipeline.sync_basic  # noqa: F401

    # 关闭旧线程的 db 连接(_LOCAL),让新 DB_PATH 生效
    import db.sqlite_db as _sqlite
    _sqlite.close_thread_connection()

    # 初始化 schema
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


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------
def test_basic_upsert_roundtrip(tmp_db, monkeypatch):
    """2 只 mock 股票 -> sync_stock_basic -> 表里 2 行,exchange 推断正确。"""
    import db
    import data_pipeline.sync_basic as sync_basic_mod
    from data_pipeline import source_akshare

    # mock fetch_stock_basic 返回固定 DataFrame
    fake = pd.DataFrame(
        [
            {"code": "600519", "name": "贵州茅台", "exchange": "SH", "industry": "", "list_date": ""},
            {"code": "000001", "name": "平安银行", "exchange": "SZ", "industry": "", "list_date": ""},
            {"code": "830799", "name": "北证股票", "exchange": "BJ", "industry": "", "list_date": ""},
        ]
    )

    def fake_fetch():
        return fake.copy()

    monkeypatch.setattr(source_akshare, "fetch_stock_basic", fake_fetch)
    # 注意:sync_basic 引用的是 ``from . import source_akshare``,
    # 由于 ``.`` 是 data_pipeline,需要 patch data_pipeline.sync_basic 看到的那一份
    monkeypatch.setattr(sync_basic_mod.source_akshare, "fetch_stock_basic", fake_fetch)

    result = sync_basic_mod.sync_stock_basic()
    assert result["updated"] == 3
    assert result["failed"] == 0

    # 验证 stock_basic 表内容
    rows = db.fetch_all("SELECT code, name, exchange FROM stock_basic ORDER BY code")
    codes = [(r["code"], r["exchange"]) for r in rows]
    assert ("000001", "SZ") in codes
    assert ("600519", "SH") in codes
    assert ("830799", "BJ") in codes


def test_log_sync_written(tmp_db, monkeypatch):
    """sync_basic 跑完后,data_sync_log 多一条 sync_type='basic', status='success'。"""
    import db
    import data_pipeline.sync_basic as sync_basic_mod
    from data_pipeline import source_akshare

    fake = pd.DataFrame(
        [
            {"code": "600000", "name": "浦发银行", "exchange": "SH", "industry": "", "list_date": ""},
        ]
    )

    def fake_fetch():
        return fake.copy()

    monkeypatch.setattr(sync_basic_mod.source_akshare, "fetch_stock_basic", fake_fetch)

    before = db.fetch_all("SELECT COUNT(*) FROM data_sync_log")[0][0]
    sync_basic_mod.sync_stock_basic()
    after = db.fetch_all("SELECT COUNT(*) FROM data_sync_log")[0][0]
    assert after - before >= 1

    last = db.fetch_all(
        "SELECT sync_type, status, target_code FROM data_sync_log "
        "WHERE sync_type='basic' ORDER BY id DESC LIMIT 1"
    )
    assert last, "expected a 'basic' log row"
    row = last[0]
    assert row["status"] == "success"
    # target_code 在 basic 同步时是 NULL(全市场)
    assert row["target_code"] is None
