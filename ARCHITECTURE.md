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
        │  sync_daily_basic.py 同步估值快照│
│  sync_valuation.py  同步历史估值│
│  sync_industry.py   同步行业    │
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
| 历史估值来源 | 百度估值接口(`stock_zh_valuation_baidu`) | 新浪的 `fetch_stock_daily_basic` 只是"当下快照",`date` 只是写库标签,拿不到历史 PE/PB;百度接口给日频历史,Value 策略回测的唯一可行来源。实测与新浪同日快照 PB/市值 100% 一致、PE 中位误差 0.00% |
| 行业分类口径 | 申万(SWS)一级 31 + 二级 124 | 东财行业板块在本机代理下 push2 接口不通;申万接口稳定,且一级/二级都有官方成分股与指数行情,能满足"细分行业"需求 |
| 行业 PE/PB 口径 | 整体法 `Σ总市值 / Σ(总市值/指标)` | 与申万/中证指数公司口径一致(实测家用电器 PE 16.57 vs 官方 16.69);同时保留等权平均作对照 |
| 批量写库 | `db.executemany` 显式 BEGIN/COMMIT | 连接是 autocommit(`isolation_level=None`),直接 executemany 会让每行成一个事务(每行一次 fsync);显式包事务后全市场历史估值同步从 38 只/分钟 提到 280+ 只/分钟 |

## 4. 数据表约定(详见 `db/schema.sql`)

- **统一主键**:`stock_basic.code`(6 位字符串,前导零保留)
- **统一日期格式**:`YYYY-MM-DD` 字符串,SQLite 排序按字符串即可
- **同步日志**:所有同步脚本都通过 `db.log_sync()` 写一条记录,便于排查/重试
- **价格单位**:amount/市值 = 元,volume = 股,与 akshare 原始一致;前端展示时按需换算
- **复权**:`stock_daily` 保存前复权数据;`adj_factor` 留作扩展

### 4.1 行业指数模块(申万一级/二级)

| 表 | 内容 |
|----|------|
| `industry_info` | 行业代码/名称/层级(1=一级,2=二级)/上级行业;一级另有官方静态 PE、PB、股息率快照 |
| `industry_constituent` | 行业成分股(含申万权重、计入日期),一级与二级各存一份 |
| `industry_index_daily` | 申万行业指数日线(涨跌幅、走势图数据源) |
| `industry_valuation_daily` | **由本地个股估值聚合出的行业日频估值**:PE/PB 整体法与等权、PS、换手率、总市值、上涨家数 |

口径约定:

- **估值分位** = 当前值在窗口(近1/3/5年/全部)历史序列中的分位,0~100,越小越便宜;
  本地估值历史只有 2023-12 起(约 3 年),"近5年/全部"实际可用长度就是现有数据。
- **行业 PE/PB** = 整体法 `Σ总市值 / Σ(总市值/指标)`,排除 PE<=0 的个股;另给等权平均作对照。
- **涨跌幅**来自申万行业指数行情;**上涨家数占比**来自 `stock_daily` 前复权收盘价,
  与估值表存在 1 天错位(估值表最新日通常比行情表晚一天),两者分别取各自的最新值。
- **换手率**本地没有原始字段(东财快照接口不返回),用 `收盘价×成交量 / 总市值` 估算;
  同时给出**成交额占比**与**量能比**(当日成交额 / 近20日均额)。
- 历史回溯按**当前成分股**名单,存在当期成分股偏差(页面上已标注)。

### 4.2 手动数据更新(界面内触发 → 真正写库)

顶栏「⇅ 数据更新」按钮打开同步面板,可在界面里直接触发各同步任务,并**看到本次真正写进库的行数**。

| 接口 | 说明 |
|------|------|
| `GET /api/sync/tasks` | 任务清单(名称/耗时预估/参数) + 每个任务上次同步状态 + 当前各表行数 + 运行中的任务 |
| `POST /api/sync/trigger` | 触发任务;参数按任务白名单校验,非法参数返回 400 |
| `GET /api/sync/status/<task_id>` | 任务存活状态、实时日志尾部、各表当前行数与**相对触发时快照的行数增量** |

关键约定:

- **子进程执行**:同步在 `python -m data_pipeline.sync_runner <task>` 子进程里跑,
  不在 Flask 主进程内执行(避免与 Web 请求抢同一个 SQLite 连接,也不阻塞页面)。
- **增量口径**:触发瞬间快照各表行数作 `baseline`,任务结束后用
  `tables_now - baseline` 得出本次真实写入量;全量覆盖的任务(如估值)净增为 0,面板显示 `-`。
- **参数白名单**:`financial --limit`、`valuation --period`、`industry --levels` 等,
  其它参数一律拒绝,避免前端拼错命令。
- **前端**:面板每 2 秒轮询 `status`,实时刷日志与行数;任务结束后**保留**日志尾部与增量,
  关掉再打开面板仍能看到上一次结果。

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
- **例外:`valuation` 不按 last_date 增量**。它按 `--period`(近一年/近三年/近五年)整体覆盖写,
  同一只股票重复跑是幂等的;中断后用 `--start-code <code>` 从断点往后接着补。
  周期选择的取舍:近三年日频最全(每交易日一条),近五年及以后会被抽样拉稀。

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
