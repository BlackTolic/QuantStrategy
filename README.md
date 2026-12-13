# QuantStrategy · A 股量化数据基础设施

> 每天自动拉取**沪市 + 深市**全部 A 股的日线行情、每日估值、财务摘要,落进本地 SQLite,
> 供回测引擎复盘任意量化策略。
> 自带 Web UI(Flask) + 回测引擎(向量化,自研) + 每日调度(Windows 计划任务)。

## ✨ 能力清单

| 模块 | 路径 | 能力 |
|------|------|------|
| **数据采集** | `data_pipeline/` | 8 类 sync 脚本 + 适配层;akshare → SQLite;增量 + 断点续传 |
| **回测引擎** | `backtest/` | 向量化,T+1、佣金最低 5 元、印花税、滑点全支持 |
| **策略库** | `backtest/strategies/` | MA Cross / Momentum / Value (Low PE/PB) |
| **Web UI** | `web_app.py` | 6 页面 + 18 个真实 API(不再 `np.random` 假数据);含界面内手动同步写库 |
| **调度** | `scheduler/` | APScheduler 进程内 + Windows 计划任务双轨 |
| **数据库** | `db/quant.db` | SQLite(WAL 模式),9 张业务表 + 完整索引 |

## 🚀 快速开始

### 1. 安装

```powershell
# 克隆后进入项目目录
cd F:\Code\Project\13INVESTMENT\QuantStrategy

# 创建/激活虚拟环境(项目里已经有 .venv,直接激活)
.\.venv\Scripts\Activate.ps1

# 安装依赖(若 venv 是空的)
pip install -r requirements.txt
```

### 2. 初始化数据库(建表)

```powershell
python -m db.sqlite_db init
```

### 3. 拉数据(增量 / 首次全量)

```powershell
# 先同步股票基础信息(只列名/行业/上市日,1 次即可,变化少)
python -m data_pipeline.sync_runner basic

# 同步交易日历(每月 1 号同步,跑 1 次即可)
python -m data_pipeline.sync_runner calendar

# 同步日线行情(每天跑;首次全量估计 30-60 分钟,后续每日增量 5-10 分钟)
python -m data_pipeline.sync_runner daily

# 同步每日估值(PE/PB/总市值),全市场一次
python -m data_pipeline.sync_runner daily_basic

# 同步主要指数(沪深300/中证500/创业板等)
python -m data_pipeline.sync_runner index

# 补**历史**估值(PE_TTM/PB/总市值,日频)—— Value 策略回测必需
# 数据源:百度估值接口;默认"近三年"日频最全,首次约 20-25 分钟
python -m data_pipeline.sync_runner valuation --period 近三年

# 同步全市场两融(融资融券)概况 —— 仪表盘"融资余额走势"数据源
# 一次返回全部历史(2012-09 至今),全量 upsert,约 3 秒
python -m data_pipeline.sync_runner margin

# 计算市场宽度与情绪指标 —— 仪表盘"情绪温度/市场宽度"数据源
# 从本地行情实时算,不入网;约 60 秒
python -m data_pipeline.sync_runner breadth

# 同步申万行业(一级 31 / 二级 124)—— "行业指数"页面数据源
# 成分股 + 行业指数行情 + 由本地个股估值聚合出行业日频估值(整体法 PE/PB 及历史分位)
python -m data_pipeline.sync_runner industry

# 一键跑所有(顺序: basic → calendar → daily → daily_basic → index → margin → breadth → industry)
python -m data_pipeline.sync_runner all
```

> **首次跑可以加 `--limit` 限制只同步前 N 只**(看 `python -m data_pipeline.sync_runner financial --help`),
> 验证网络通、数据正常后再跑全量。
>
> `valuation` 断了可以断点续跑:`--start-code 600000` 从某个代码往后接着补。

### 4. 跑回测

```powershell
# 列出所有策略
python -m backtest.run --list

# 跑 MA Cross(贵州茅台 5 年)
python -m backtest.run --strategy ma_cross --code 600519 --start 2020-01-01 --end 2024-12-31

# 跑 Momentum,自定义参数
python -m backtest.run --strategy momentum --code 600519 --start 2022-01-01 --end 2024-12-31

# Value(低 PE/PB)
python -m backtest.run --strategy value --code 600519 --start 2023-01-01 --end 2024-12-31
```

报告产出:
- `results/backtest_<strategy>_<code>_<start>_<end>.png` — 资金曲线 + 回撤图
- 写入 `backtest_result` 表(可在 Web UI 查看历史回测)

### 5. 启动 Web UI

```powershell
python web_app.py
# 浏览器打开 http://127.0.0.1:5000
```

页面:
- `/` 首页 + 选股
- `/backtest` 回测(已接入真实回测引擎)
- `/portfolio` 组合优化
- `/risk` 风险指标
- `/industry` 行业指数(申万一级/二级:估值分位、平均指标、涨跌幅、成分股)

**界面内手动更新数据**:顶栏「⇅ 数据更新」按钮打开同步面板,可在界面里直接触发
基础信息 / 交易日历 / 日线行情 / 估值快照 / 历史估值 / 指数 / 财务摘要 / 行业(申万)等任务,
子进程后台跑同步并**实时写库**;面板下方显示各表当前行数与本次写入增量(`+N 行`)、实时运行日志。

| 任务 | 可填参数 | 预计耗时 |
|------|---------|---------|
| 股票基础信息 | — | ~1 分钟 |
| 交易日历 | — | ~10 秒 |
| 日线行情 | — | 10-20 分钟 |
| 每日估值快照 | — | 1-3 分钟 |
| 历史估值(日频) | `--period` 近一年/近三年/近五年 | 20-25 分钟 |
| 指数日线 | — | ~1 分钟 |
| 财务摘要 | `--limit` 如 50(先跑少量试水) | 3 分钟/50 只 |
| 行业(申万) | `--levels` 1,2 | ~4 分钟 |

> 参数是白名单,填错会直接拒绝;同步在**子进程**里跑,页面不会被阻塞。
> 触发瞬间会快照各表行数,面板显示的 `+N 行` 就是本次真正写进库的净增行数。

### 6. 开启每天自动同步

```powershell
# 方式 A:Windows 计划任务(推荐,生产环境)
powershell -ExecutionPolicy Bypass -File scheduler\install_task.ps1
# 每天 16:30 收盘后自动跑

# 方式 B:进程内 scheduler(开发环境)
python -m scheduler.daily_job start
```

## 📁 目录结构

```
QuantStrategy/
├── ARCHITECTURE.md            # 架构说明(决策记录)
├── README.md                  # 本文件
├── requirements.txt
├── config.py                  # 全局配置(路径/限流/回测默认)
│
├── db/                        # SQLite 封装
│   ├── schema.sql             # 13 张业务表 + 索引
│   ├── sqlite_db.py           # 连接管理 / upsert / 同步日志 / health
│   └── quant.db               # 实际数据库(WAL 模式)
│
├── data_pipeline/             # 数据采集
│   ├── source_akshare.py      # 唯一与 akshare 耦合的适配层
│   ├── sync_basic.py          # 股票基础信息
│   ├── sync_daily.py          # 日线行情(增量)
│   ├── sync_daily_basic.py    # 每日估值(实时快照)
│   ├── sync_valuation.py     # 历史估值(百度接口,日频 PE/PB/市值)
│   ├── sync_margin.py        # 全市场两融(融资融券)概况
│   ├── sync_breadth.py       # 市场宽度 / 情绪温度(本地行情算,不联网)
│   ├── sync_industry.py      # 申万行业(清单/成分股/指数日线) + 行业估值聚合
│   ├── sync_calendar.py       # 交易日历
│   ├── sync_index.py          # 指数日线
│   ├── sync_financial.py      # 财务摘要
│   └── sync_runner.py         # CLI 入口
│
├── backtest/                  # 回测引擎
│   ├── data_loader.py         # DB → DataFrame
│   ├── metrics.py             # 业绩指标(纯函数)
│   ├── engine.py              # 向量化回测 + T+1 + 佣金
│   ├── run.py                 # CLI + PNG 报告
│   └── strategies/
│       ├── base.py
│       ├── ma_cross.py        # 均线交叉
│       ├── momentum.py        # 动量
│       └── value.py           # 低 PE/PB
│
├── scheduler/                 # 调度
│   ├── daily_job.py           # APScheduler + CLI
│   └── install_task.ps1       # Windows 计划任务
│
├── app.py                     # 旧版 CLI 工具(保留)
├── quant_screening.py         # 旧版筛选(保留)
├── web_app.py                 # Flask Web(已重写,接真实 DB)
│
├── templates/                 # Jinja2 模板
├── static/                    # 静态资源
└── tests/                     # pytest 测试(39 个)
    ├── test_quant_screening.py
    ├── test_sync_smoke.py
    ├── test_backtest.py
    ├── test_web_api.py
    └── test_scheduler_smoke.py
```

## 🗄️ 数据表

`db/quant.db` 共 9 张业务表:

| 表 | 用途 |
|----|------|
| `stock_basic` | 股票基础(code, exchange=SH/SZ/BJ, name, industry, list_date, status) |
| `stock_daily` | 日线行情(code, date, OHLC, volume, amount, turnover_rate) |
| `stock_daily_basic` | 每日估值(PE_TTM, PB, 总市值, 流通市值, 换手率);含历史日频序列 |
| `stock_financial` | 财务摘要(收入, 净利, 毛利率, ROE, EPS) |
| `index_daily` | 指数日线(沪深300, 中证500, 创业板指...) |
| `margin_market` | 全市场两融概况(融资余额/融券余额/买入额,单位亿元) |
| `market_breadth` | 市场宽度与情绪温度(涨跌家数/涨跌停/量能分位/情绪温度) |
| `trade_calendar` | 交易日历 |
| `data_sync_log` | 同步日志(断点续传 / 排查用) |
| `strategy` | 策略元数据 |
| `backtest_result` | 回测结果(含资金曲线 / 交易明细 JSON) |

## 🧪 测试

```powershell
# 跑全部测试(39 个,约 3 秒)
python -m pytest tests/ -v

# 跑单个模块
python -m pytest tests/test_backtest.py -v
python -m pytest tests/test_sync_smoke.py -v
python -m pytest tests/test_web_api.py -v
```

## ❓ 常见问题

### Q1:akshare 拉数据失败(SSL/Proxy 错误)

公司代理拦了 `82.push2.eastmoney.com` 等域。在防火墙加白名单,或:
```powershell
$env:HTTP_PROXY="http://your-proxy:8080"
$env:HTTPS_PROXY="http://your-proxy:8080"
python -m data_pipeline.sync_runner basic
```

### Q2:Web UI `/api/backtest` 返回 501

回测模块未就绪。检查 `backtest/` 目录是否存在,或 `pip install -r requirements.txt` 重装依赖。

### Q3:PowerShell 中文乱码

不影响功能(数据 UTF-8,DB 正确)。只影响 stdout 打印。设:
```powershell
$env:PYTHONIOENCODING="utf-8"
chcp 65001
```
或用 Windows Terminal / pwsh 7+。

### Q4:首次同步要多久?

- `basic` 1-2 分钟(5000+ 只)
- `daily` 30-60 分钟(5000+ 只 × 5 年)
- `daily_basic` 1-2 分钟(1 次拿全市场)
- `index` < 10 秒(8 个指数)
- `margin` 约 3 秒(一次拿全历史,全量 upsert)
- `breadth` 约 60 秒(本地 13.6M 行行情跑窗口函数)
- 财务(`financial`):**默认不跑**,接口慢且变化少。需要时单独跑 `python -m data_pipeline.sync_runner financial --limit 100`

### Q5:回测结果怎么查看?

```powershell
# 直接看 PNG 报告
explorer results\

# 查 DB
python -c "from db import fetch_all; import json; [print(dict(r)) for r in fetch_all('SELECT id, strategy_name, start_date, total_return, sharpe_ratio FROM backtest_result ORDER BY id DESC LIMIT 10')]"

# Web UI
python web_app.py  # 浏览器 http://127.0.0.1:5000/backtest
```

## 🛣️ Roadmap(已规划,未实现)

- [ ] 多标的组合回测(目前是单标的)
- [ ] 因子挖掘 / 机器学习策略
- [ ] 实盘下单接口(目前是研究 / 回测)
- [ ] 港股 / 美股(akshare 已有接口,需要新加 sync)

## 📜 License

本项目仅用于量化研究,**不构成投资建议**。股市有风险,投资需谨慎。
