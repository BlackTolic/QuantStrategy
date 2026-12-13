"""SQLite 封装层。

设计目标:
1. 极简 — 不引入 SQLAlchemy,直接走标准库 sqlite3。
2. 线程安全 — 每个调用都从连接池借连接,确保 Flask 多线程下不出现 "Recursive use of cursors not allowed"。
3. 友好的批量 upsert — 高频同步日线数据时显著简化调用方代码。
4. 同步日志写入 — 业务层只需 log_sync(sync_type, status, ...) 就能完整记录一次同步。
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Sequence

from config import DB_PATH

# ---------------------------------------------------------------------------
# 连接管理
# ---------------------------------------------------------------------------
_SCHEMA_FILE = Path(__file__).resolve().parent / "schema.sql"
_LOCAL = threading.local()


def _connect() -> sqlite3.Connection:
    """创建一个新的 SQLite 连接。"""
    connection = sqlite3.connect(
        DB_PATH,
        detect_types=sqlite3.PARSE_DECLTYPES,
        timeout=30,
        isolation_level=None,  # 由显式 transaction 控制
    )
    connection.row_factory = sqlite3.Row
    # PRAGMA 必须每次都设置,因为 sqlite3 默认每个 connection 是独立状态
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _get_connection() -> sqlite3.Connection:
    """为当前线程获取一个稳定连接,避免每条 SQL 都重新打开。"""
    conn = getattr(_LOCAL, "connection", None)
    if conn is None:
        conn = _connect()
        _LOCAL.connection = conn
    return conn


def get_connection() -> sqlite3.Connection:
    """对外暴露线程内连接(供需要 pandas.read_sql_query / 事务控制的调用方使用)。"""
    return _get_connection()


def close_thread_connection() -> None:
    """释放当前线程的连接(用于 scheduler 长期线程退出前清理)。"""
    conn = getattr(_LOCAL, "connection", None)
    if conn is not None:
        try:
            conn.close()
        finally:
            _LOCAL.connection = None


# ---------------------------------------------------------------------------
# Schema 初始化
# ---------------------------------------------------------------------------
def init_schema() -> None:
    """读取 schema.sql 并执行。

    大部分 CREATE 语句都带 IF NOT EXISTS,因此重复执行是幂等的。
    """
    with _get_connection() as conn:
        conn.executescript(_SCHEMA_FILE.read_text(encoding="utf-8"))
        _apply_column_migrations(conn)


# 增量列迁移:schema.sql 里的 CREATE TABLE IF NOT EXISTS 不会给**已存在**的表补列,
# 新增字段时在这里补一条 ALTER(幂等:列已存在则跳过)。
_COLUMN_MIGRATIONS: tuple[tuple[str, str, str], ...] = (
    ("industry_valuation_daily", "pe_avg", "REAL"),
    ("industry_valuation_daily", "pb_avg", "REAL"),
    ("industry_valuation_daily", "ps_avg", "REAL"),
    ("industry_valuation_daily", "earnings_sum", "REAL"),
    ("industry_valuation_daily", "book_sum", "REAL"),
    ("industry_valuation_daily", "sales_sum", "REAL"),
)

# 早期版本用 pe_median / pb_median,现改为等权平均(pe_avg / pb_avg),旧列清掉
_LEGACY_COLUMNS: tuple[tuple[str, str], ...] = (
    ("industry_valuation_daily", "pe_median"),
    ("industry_valuation_daily", "pb_median"),
)


def _apply_column_migrations(conn: sqlite3.Connection) -> None:
    for table, column, ddl in _COLUMN_MIGRATIONS:
        rows = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
        if not rows:
            continue  # 表还不存在,交给 schema.sql 建
        if column in {r[1] for r in rows}:
            continue
        conn.execute(f'ALTER TABLE "{table}" ADD COLUMN "{column}" {ddl}')

    for table, column in _LEGACY_COLUMNS:
        rows = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
        if not rows or column not in {r[1] for r in rows}:
            continue
        try:
            conn.execute(f'ALTER TABLE "{table}" DROP COLUMN "{column}"')
        except Exception:  # noqa: BLE001 — 旧 SQLite 不支持 DROP COLUMN,留着也不影响
            pass


# ---------------------------------------------------------------------------
# 执行辅助
# ---------------------------------------------------------------------------
@contextmanager
def transaction():
    """显式事务上下文。"""
    conn = _get_connection()
    conn.execute("BEGIN")
    try:
        yield conn
    except Exception:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def execute(sql: str, params: Sequence[Any] | None = None) -> int:
    """执行单条 SQL,返回受影响行数。"""
    with _get_connection() as conn:
        cursor = conn.execute(sql, params or [])
        return cursor.rowcount


def executemany(sql: str, seq_of_params: Iterable[Sequence[Any]]) -> int:
    """批量执行 SQL,返回总受影响行数。

    连接是 ``isolation_level=None``(autocommit),直接 executemany 会让**每一行
    都是一个独立事务**(每行一次 fsync),批量写几百上千行时慢到不可用。
    这里显式包一层 BEGIN/COMMIT,让整批只提交一次。
    """
    conn = _get_connection()
    conn.execute("BEGIN")
    try:
        cursor = conn.executemany(sql, seq_of_params)
        conn.execute("COMMIT")
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:  # noqa: BLE001 — 回滚失败时保留原始异常
            pass
        raise
    return cursor.rowcount


def fetch_one(sql: str, params: Sequence[Any] | None = None) -> sqlite3.Row | None:
    with _get_connection() as conn:
        return conn.execute(sql, params or []).fetchone()


def fetch_all(sql: str, params: Sequence[Any] | None = None) -> list[sqlite3.Row]:
    with _get_connection() as conn:
        return conn.execute(sql, params or []).fetchall()


# ---------------------------------------------------------------------------
# Upsert
# ---------------------------------------------------------------------------
def upsert(
    table: str,
    rows: Sequence[dict[str, Any]],
    *,
    key_columns: Sequence[str],
    update_columns: Sequence[str] | None = None,
) -> int:
    """把一批 dict 写入指定表,冲突时按 key_columns 决定去留/更新。

    参数:
        table           表名
        rows            每条记录是一个 dict,key 必须与列名一致
        key_columns     唯一键列(用于 ON CONFLICT 判定)
        update_columns  冲突时要更新的列;为 None 时表示整行覆盖(update_columns = 除主键外的所有列)
    """
    if not rows:
        return 0

    columns = list(rows[0].keys())
    if update_columns is None:
        update_columns = [c for c in columns if c not in key_columns]
    update_columns = [c for c in update_columns if c not in key_columns]

    placeholders = ", ".join(["?"] * len(columns))
    column_list = ", ".join(f'"{c}"' for c in columns)
    update_clause = ", ".join(f'"{c}"=excluded."{c}"' for c in update_columns)
    key_list = ", ".join(f'"{c}"' for c in key_columns)

    # 所有 key_columns 都必须是 NOT NULL,否则 ON CONFLICT 无法触发
    sql = (
        f'INSERT INTO "{table}" ({column_list}) VALUES ({placeholders}) '
        f"ON CONFLICT({key_list}) DO UPDATE SET {update_clause}"
    )

    # 过滤掉 None 主键的行,避免触发 NOT NULL 约束
    cleaned = [
        tuple(r.get(c) for c in columns)
        for r in rows
        if all(r.get(c) not in (None, "") for c in key_columns)
    ]
    if not cleaned:
        return 0
    return executemany(sql, cleaned)


# ---------------------------------------------------------------------------
# 同步日志
# ---------------------------------------------------------------------------
def log_sync(
    sync_type: str,
    status: str,
    *,
    target_code: str | None = None,
    target_date: str | None = None,
    rows_affected: int = 0,
    message: str | None = None,
    started_at: datetime | None = None,
    finished_at: datetime | None = None,
) -> int:
    """写入一条同步日志,返回 log.id。"""
    started = (started_at or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    finished = finished_at.strftime("%Y-%m-%d %H:%M:%S") if finished_at else None
    with _get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO data_sync_log (
                sync_type, target_code, target_date, status,
                rows_affected, message, started_at, finished_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sync_type, target_code, target_date, status,
                rows_affected, message, started, finished,
            ),
        )
        return cursor.lastrowid


# ---------------------------------------------------------------------------
# Database 高级封装(可选语法糖,让上层 import 看起来更"面向对象")
# ---------------------------------------------------------------------------
class Database:
    """与模块级函数同义的类封装,便于在测试中 mock 或在依赖注入时使用。"""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or DB_PATH

    def init(self) -> None:
        init_schema()

    def execute(self, sql: str, params: Sequence[Any] | None = None) -> int:
        return execute(sql, params)

    def fetch_all(self, sql: str, params: Sequence[Any] | None = None) -> list[sqlite3.Row]:
        return fetch_all(sql, params)

    def upsert(self, *args: Any, **kwargs: Any) -> int:
        return upsert(*args, **kwargs)


database = Database()


# ---------------------------------------------------------------------------
# 健康检查(供 /api/system/health 调用)
# ---------------------------------------------------------------------------
def health_check() -> dict[str, Any]:
    """返回数据库基础健康信息(行数、最近同步状态等)。"""
    info: dict[str, Any] = {
        "db_path": str(DB_PATH),
        "db_size_bytes": DB_PATH.stat().st_size if DB_PATH.exists() else 0,
        "tables": {},
    }
    for (table,) in fetch_all(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
    ):
        (count,) = fetch_one(f'SELECT COUNT(*) FROM "{table}"') or (0,)
        info["tables"][table] = count
    return info


# ---------------------------------------------------------------------------
# CLI:允许 `python -m db.sqlite_db init` 直接初始化
# ---------------------------------------------------------------------------
if __name__ == "__main__":  # pragma: no cover
    import sys

    if len(sys.argv) >= 2 and sys.argv[1] == "init":
        init_schema()
        print(f"Schema initialized at: {DB_PATH}")
    elif len(sys.argv) >= 2 and sys.argv[1] == "health":
        print(json.dumps(health_check(), ensure_ascii=False, indent=2))
    else:
        print("usage: python -m db.sqlite_db [init|health]")
        sys.exit(1)
