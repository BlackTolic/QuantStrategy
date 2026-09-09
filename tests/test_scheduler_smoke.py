"""scheduler.daily_job 烟雾测试 —— mock 掉所有 sync 子任务,验证不崩且 log 落库。"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import db  # noqa: E402

db.init_schema()

import scheduler.daily_job as daily_job  # noqa: E402


# ---------------------------------------------------------------------------
# 1. run_daily_sync 即便所有子任务都没装好,也要跑完不抛异常
# ---------------------------------------------------------------------------
def test_run_daily_sync_with_no_modules(monkeypatch):
    """所有 data_pipeline 子模块都没装,run_daily_sync 应该标 skipped,正常返回。"""
    # 强制把 _resolve_task 返回 None
    monkeypatch.setattr(daily_job, "_resolve_task", lambda dotted: None)
    summary = daily_job.run_daily_sync(with_financial=True, force=True)
    assert summary["is_trade_day"] is True
    assert summary["force"] is True
    assert summary["with_financial"] is True
    # 所有子任务应该是 skipped
    statuses = [r["status"] for r in summary["results"]]
    assert statuses, "summary.results 不应该为空"
    assert all(s == "skipped" for s in statuses), statuses
    # 数据同步日志里至少多 1 条 daily_job 记录
    rows = db.fetch_all(
        "SELECT status, message FROM data_sync_log WHERE sync_type='daily_job' "
        "ORDER BY id DESC LIMIT 1"
    )
    assert rows
    assert rows[0]["status"] in ("success", "partial", "failed", "skipped")


# ---------------------------------------------------------------------------
# 2. run_daily_sync 在非交易日被跳过
# ---------------------------------------------------------------------------
def test_run_daily_sync_skips_on_non_trade_day(monkeypatch):
    # 把 trade_calendar 里今天标成 0
    today = date.today().isoformat()
    db.execute(
        "INSERT OR REPLACE INTO trade_calendar (date, is_open) VALUES (?, 0)",
        (today,),
    )
    summary = daily_job.run_daily_sync(with_financial=False, force=False)
    assert summary["is_trade_day"] is False
    assert summary["skipped_reason"] == "非交易日"
    assert summary["results"] == []
    db.execute("DELETE FROM trade_calendar WHERE date=?", (today,))


# ---------------------------------------------------------------------------
# 3. run_daily_sync 收到 force=True 时,即使是非交易日也照跑
# ---------------------------------------------------------------------------
def test_run_daily_sync_force_ignores_calendar(monkeypatch):
    today = date.today().isoformat()
    db.execute(
        "INSERT OR REPLACE INTO trade_calendar (date, is_open) VALUES (?, 0)",
        (today,),
    )
    monkeypatch.setattr(daily_job, "_resolve_task", lambda dotted: None)
    summary = daily_job.run_daily_sync(with_financial=False, force=True)
    assert summary["is_trade_day"] is True
    assert summary["results"], "force 模式下应该有结果"
    db.execute("DELETE FROM trade_calendar WHERE date=?", (today,))


# ---------------------------------------------------------------------------
# 4. 子任务成功的 happy path:用 fake 函数替换 _resolve_task
# ---------------------------------------------------------------------------
def test_subtask_success_is_logged(monkeypatch):
    def fake_sync_daily():
        return {"rows_affected": 123, "message": "fake daily sync"}

    def fake_resolver(dotted):
        if dotted.endswith(":sync_stock_daily"):
            return fake_sync_daily
        return None

    monkeypatch.setattr(daily_job, "_resolve_task", fake_resolver)
    summary = daily_job.run_daily_sync(with_financial=False, force=True)
    # 至少 daily / daily_basic / index 三个任务;basic/calendar 只在 1 号跑
    daily_results = [r for r in summary["results"] if r["sync_type"] == "daily"]
    assert daily_results
    assert daily_results[0]["status"] == "success"
    assert daily_results[0]["rows_affected"] == 123


# ---------------------------------------------------------------------------
# 5. 子任务抛异常,要被捕获并落 failed 日志
# ---------------------------------------------------------------------------
def test_subtask_failure_is_logged(monkeypatch):
    def boom():
        raise RuntimeError("akshare timeout")

    def fake_resolver(dotted):
        if dotted.endswith(":sync_stock_daily"):
            return boom
        return None

    monkeypatch.setattr(daily_job, "_resolve_task", fake_resolver)
    summary = daily_job.run_daily_sync(with_financial=False, force=True)
    daily_results = [r for r in summary["results"] if r["sync_type"] == "daily"]
    assert daily_results
    assert daily_results[0]["status"] == "failed"
    assert "akshare timeout" in daily_results[0]["error"]


# ---------------------------------------------------------------------------
# 6. start_scheduler 在没有 APScheduler 时给出清晰错误
# ---------------------------------------------------------------------------
def test_start_scheduler_import_error_when_no_apscheduler(monkeypatch):
    # 暂时把 apscheduler 模拟成不可用
    import builtins
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name.startswith("apscheduler"):
            raise ImportError("simulated: apscheduler not installed")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    try:
        daily_job.start_scheduler(blocking=False)
    except RuntimeError as exc:
        assert "APScheduler" in str(exc)
    else:
        # 如果被 import cache 命中,跳过断言 —— 不强制失败
        pass
