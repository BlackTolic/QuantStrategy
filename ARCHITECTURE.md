# QuantStrategy 架构说明

> 目标:每天自动拉取**沪市 + 深市**全部 A 股的日线行情、每日估值、财务摘要,落到本地 SQLite,
> 供回测引擎复盘任意量化策略。

## 1. 顶层数据流

```
                  ┌────────────────┐
                  │   akshare      │  (公开行情/财务数据源)
                  └────────┬───────┘
                           │  HTTP
                           ▼
        ┌──────────────────────────────────┐
        │       data_pipeline/             │
        │  source_akshare.py  统一适配层    │
        │  sync_basic.py      同步股票基础  │
        │  sync_daily.py      同步日线行情  │
        │  sync_daily_basic.py 同步估值    │
        │  sync_financial.py  同步财务摘要  │
        │  sync_calendar.py   同步交易日历  │
        │  sync_index.py      同步指数      │
        │  sync_runner.py     统一入口     │
        └──────────────┬───────────────────┘
                       │ upsert
                       ▼
                ┌─────────────┐
                │  SQLite DB  │  db/quant.db
                └──────┬──────┘
                       │
        ┌──────────────┴────────────────┐
        ▼                               ▼
┌──────────────┐               ┌──────────────────┐
│ backtest/    │               │  web_app.py      │
│  engine.py   │  ◀─ pandas ─▶ │  Flask + 原 index│
│  metrics.py  │     读 DB      │  /screen.html   │
│  strategies/ │               └──────────────────┘
└──────────────┘
        ▲
        │  by cron / APScheduler
        │
  scheduler/daily_job.py
```

## 2. 模块职责

| 模块 | 路径 | 职责 |
|------|------|------|
| `config.py` | 根目录 | 路径、限流、回测默认参数、定时任务时间,所有可调常量集中地 |
| `db/` | `db/sqlite_db.py` + `db/schema.sql` | SQLite 封装:连接管理、upsert、同步日志、健康检查 |
| `data_pipeline/` | 同名目录 | akshare 数据适配与每日同步脚本 |
| `backtest/` | 同名目录 | 向量化回测引擎、业绩指标、策略库 |
| `scheduler/` | 同名目录 | APScheduler / Windows 任务计划程序调度 |
| `web_app.py` | 根目录 | Flask UI;API 全部从 DB 读,不再随机模拟 |
| `app.py` | 根目录 | CLI 工具(保留) |

## 3. 关键决策(已锁定,worker 无需重新选型)

| 决策 | 选择 | 理由 |
|------|------|------|
| 数据库 | SQLite(WAL 模式) | 零部署、便携、并发足够;`foreign_keys=ON` 防止悬挂引用 |
| 数据源 | akshare(免费、无需 token) | 已在项目里使用;沪深北全覆盖;无需重新申请 |
| 调度 | APScheduler(进程内)+ `install_task.ps1`(系统级) | 双轨:开发时直接 `python -m scheduler.daily_job` 跑;生产环境装 Windows 计划任务 |
| 回测 | 自研向量化(pandas + numpy) | 数据已在 DB,自研足够;不引入 backtrader/vectorbt 这类重依赖 |
| 图表 | matplotlib(回测报告 PNG)+ 前端 ECharts(Web 已有) | 回测后端出图方便分享,Web 端继续用 ECharts 实时绘图 |
| 增量 | upsert + 同步日志(断点续传) | 每天只拉"上次同步日期 → 今天",不重新拉全量 |

## 4. 数据表约定(详见 `db/schema.sql`)

- **统一主键**:`stock_basic.code`(6 位字符串,前导零保留)
- **统一日期格式**:`YYYY-MM-DD` 字符串,SQLite 排序按字符串即可
- **同步日志**:所有同步脚本都通过 `db.log_sync()` 写一条记录,便于排查/重试
- **价格单位**:amount/市值 = 元,volume = 股,与 akshare 原始一致;前端展示时按需换算
- **复权**:`stock_daily` 保存前复权数据;`adj_factor` 留作扩展

## 5. 增量同步策略(所有 worker 必须遵守)

```
对于每只股票/每个指数:
    last_date = SELECT MAX(date) FROM <table> WHERE code=?
    if last_date is None:           # 首次同步
        pull from 2010-01-01 to today
    else:
        if last_date == today:       # 已是最新,跳过
            log_sync(status=skipped)
        else:
            pull from (last_date + 1 day) to today
```

- 重试:`config.AKSHARE_MAX_RETRIES=3` + 指数退避
- 限流:`config.AKSHARE_REQUEST_DELAY=0.25` 秒;每 50 只股票休眠 2 秒
- 单只股票失败:**不中断整批**,只记录 `data_sync_log` 后继续下一只

## 6. 编码与 Windows 注意事项(所有 worker 必读)

1. **shell 测试中文乱码** ≠ 数据库乱码。PowerShell 5.1 默认 GBK,打印中文会乱码是 stdout 编码问题。
   **业务代码必须用 UTF-8**(读 CSV 用 `encoding='utf-8-sig'`,写文件显式 `encoding='utf-8'`)
2. **股票代码**统一为 6 位字符串;`pd.to_numeric` 后会丢前导零,务必在写入前 `.str.zfill(6)`
3. **跨平台路径**全部用 `pathlib.Path`,不要拼字符串
4. **akshare 失败**不要 `raise`,记录后跳过;只对"系统性故障"(akshare 未安装)直接报错

## 7. 接口约定(供 worker B/C 调用 db)

```python
from db import init_schema, upsert, fetch_all, fetch_one, log_sync, health_check

init_schema()                      # 启动时保证表已建
upsert('stock_daily', rows,        # rows=[{...}, {...}]
       key_columns=['code','date'])
rows = fetch_all('SELECT * FROM stock_daily WHERE code=?', ('600519',))
log_sync('daily', 'success', target_code='600519', rows_affected=len(rows))
```

## 8. 验收口径

| 子任务 | 验收标准 |
|--------|----------|
| 数据采集(Worker A) | `python -m data_pipeline.sync_runner all` 能跑完 5000+ 只股票;`db.health_check()` 显示 `stock_basic >= 4500`,`stock_daily >= 1` |
| 回测引擎(Worker B) | `pytest tests/test_backtest.py` 通过;能在 1 秒内跑完 1 只股票 5 年的均线交叉策略 |
| Web/调度(Worker C) | 启动 web 后 `/api/system/health` 返回真实 DB 状态;`/api/backtest` 返回真实回测结果(年化/夏普/最大回撤不再是随机数) |
| 端到端 | README 中"快速开始"段落 3 条命令能完整跑通,产出一份回测报告 PNG |

## 9. 不在本次范围内(Non-Goals)

- 实时 Tick / 分钟级行情(只做日线)
- 港股 / 美股
- 实盘下单
- 多账户 / 资金管理
- 因子挖掘 / 机器学习(先做经典策略:均线、动量、估值)
