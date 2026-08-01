# Python 量化选股工具

一个轻量的 A 股基本面筛选工具，支持：

- 使用 [AKShare](https://akshare.akfamily.xyz/) 拉取当日 A 股行情与估值指标；
- 按成交量、成交额、PE、PB、涨跌幅、市值等条件组合筛选；
- 将原始数据缓存到本地，便于复用和离线分析；
- 从已有 CSV 文件筛选，适合接入自己的数据源。

## 安装

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## 快速开始

拉取全市场快照并筛选：

```powershell
python app.py fetch --cache data/a_share_spot.csv
python app.py screen --source data/a_share_spot.csv --min-volume 1000000 --max-pe 30 --max-pb 3
```

也可一步拉取并筛选：

```powershell
python app.py screen --fetch --min-volume 1000000 --min-pe 0 --max-pe 30 --min-pb 0 --max-pb 3 --sort volume
```

使用自己的 CSV：

```powershell
python app.py screen --source my_stocks.csv --min-volume 500000 --max-pe 20
```

输出可保存为 CSV：

```powershell
python app.py screen --fetch --max-pe 25 --max-pb 2.5 --output results/value_stocks.csv
```

## 字段与单位

| 字段 | 含义 | 单位 |
| --- | --- | --- |
| `volume` | 成交量 | 手（1 手 = 100 股） |
| `amount` | 成交额 | 元 |
| `pe` | 市盈率（动态） | 倍 |
| `pb` | 市净率 | 倍 |
| `turnover_rate` | 换手率 | % |
| `market_cap` | 总市值 | 元 |

PE/PB 为负值或缺失时通常没有可比意义；默认筛选会排除这些记录。行情和估值是快照数据，请勿将本工具输出视为投资建议。

## 命令说明

```text
python app.py fetch [--cache 路径]
python app.py screen [--fetch | --source 路径] [筛选条件]
```

运行 `python app.py screen --help` 查看所有筛选参数。

