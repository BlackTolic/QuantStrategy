"""akshare 数据源适配层。

设计原则:
1. 整个包内**只有这一个文件** import akshare,换数据源时只改这里。
2. 所有 fetch_* 函数**绝不 raise** —— akshare 抛错时打 warning + 返回空 DataFrame。
3. 重试在 fetch_* 内部完成(`config.AKSHARE_MAX_RETRIES` + 指数退避),调用方零负担。
4. 返回字段**全部英文 / 规范格式**,DB 层只接稳定的契约,不接触中文列名。

实现细节 / 已知 ak 接口列名(akshare 1.18 实测):

* ``stock_info_a_code_name()``    -> ``code, name`` 两列(无 industry)
* ``stock_zh_a_hist(...)``         -> ``日期, 股票代码, 开盘, 收盘, 最高, 最低, 成交量, 成交额, 振幅, 涨跌幅, 涨跌额, 换手率``
* ``stock_zh_a_spot_em()``         -> ``序号, 代码, 名称, 最新价, ..., 市盈率-动态, 市净率, 总市值, 流通市值, 换手率, ...``
  (没有 PE-TTM / PE-Static / PS-TTM / PCF,相关字段返回 NULL,前端允许为空)
* ``stock_zh_index_daily(...)``    -> ``date, open, high, low, close, volume``(无 amount)
* ``tool_trade_date_hist_sina()``  -> ``trade_date``(单列;只返回交易日,需要补 is_open=1)
* ``stock_financial_abstract(...)``-> 宽表,列名是 GBK 字节被 UTF-8 解码后的乱码,需要 :func:`decode_gbk_str` 还原

:func:`decode_gbk_str` 的存在原因:
    akshare 1.18 的 ``stock_financial_abstract`` 把"指标"列做成中文 GBK 编码的字符串,
    而 pandas 内部按 UTF-8 解码,因此 Python 里看到的是乱码(``\xBE\xC9`` 这种)。
    我们用 ``s.encode('latin-1').decode('gbk')`` 把它还原成"净利润"等真正中文再匹配。
"""
from __future__ import annotations

import logging
import os
import socket
import time
from datetime import datetime
from typing import Any, Callable, TypeVar

import pandas as pd

import config

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 代理自动探测(应对公司网络强制走代理场景)
# ---------------------------------------------------------------------------
def _detect_proxy() -> str | None:
    """探测本机常见代理端口,返回第一个可达的 HTTP 代理 URL。"""
    candidates = [7897, 7890, 7891, 8889, 10809, 1080]
    for port in candidates:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.4):
                proxy_url = f"http://127.0.0.1:{port}"
                logger.info("auto-detect proxy: %s (available)", proxy_url)
                return proxy_url
        except OSError:
            continue
    return None


# 如果用户没显式设代理 + 我们能探测到本机代理,自动注入。
# 直连被公司网络屏蔽的常见场景下,这一步是 source_akshare 能跑通的关键。
if not os.environ.get("HTTPS_PROXY") and not os.environ.get("https_proxy"):
    _auto_proxy = _detect_proxy()
    if _auto_proxy:
        os.environ["HTTPS_PROXY"] = _auto_proxy
        os.environ["HTTP_PROXY"] = _auto_proxy
        os.environ["https_proxy"] = _auto_proxy
        os.environ["http_proxy"] = _auto_proxy

T = TypeVar("T")

# ---------------------------------------------------------------------------
# akshare 导入(顶层 import,失败给出明确错误;不抛出来阻塞 sync_* 调用)
# ---------------------------------------------------------------------------
try:
    import akshare as ak  # type: ignore
except ImportError as exc:  # pragma: no cover
    raise RuntimeError(
        "未安装 akshare,请先运行: pip install -r requirements.txt"
    ) from exc


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------
def _retry(
    fn: Callable[[], pd.DataFrame],
    *,
    context: str = "",
    max_retries: int | None = None,
) -> pd.DataFrame:
    """用指数退避调用 fn,失败返回空 DataFrame(不 raise)。

    ``context`` 出现在 warning 日志里,方便排错。
    退避采用 "退避 + 随机抖动",在公司代理飘忽(单次 ~13% 成功率)的场景下,
    30 次重试可以让通过率达到 ~98%。
    """
    import random

    retries = max_retries if max_retries is not None else config.AKSHARE_MAX_RETRIES
    backoff = config.AKSHARE_RETRY_BACKOFF
    min_wait = getattr(config, "AKSHARE_RETRY_MIN_WAIT", 1.0)
    max_wait = getattr(config, "AKSHARE_RETRY_MAX_WAIT", 5.0)
    last_exc: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            result = fn()
            if result is None:
                return pd.DataFrame()
            return result
        except Exception as exc:  # noqa: BLE001 — 适配层要吞掉所有 akshare 异常
            last_exc = exc
            if attempt >= retries:
                break
            # 短等待 + 长等待交替,避免持续撞同一窗口
            sleep_for = min(max_wait, min_wait + random.uniform(0, backoff ** attempt))
            # 失败 3 次后插一个长等,给代理/网络喘息机会
            if attempt % 3 == 0:
                sleep_for = max(sleep_for, 4.0)
            logger.warning(
                "%s 第 %d/%d 次失败: %s;%.1fs 后重试",
                context or "akshare",
                attempt,
                retries,
                exc,
                sleep_for,
            )
            time.sleep(sleep_for)
    logger.warning("%s 最终失败: %s", context or "akshare", last_exc)
    return pd.DataFrame()


def decode_gbk_str(value: Any) -> Any:
    """还原 akshare 财务接口里的"乱码"字符串。

    思路:Python 字符串里的每个字符其实是单字节(0x00-0xFF),这些字节
    实际是 GBK 编码的字节序列。用 ``encode('latin-1')`` 把它们原样变成
    bytes,再 ``decode('gbk')`` 还原成真正的中文。

    若 ``value`` 不是字符串 / 不是单字节字符 / 还原失败,原样返回。
    """
    if not isinstance(value, str):
        return value
    try:
        return value.encode("latin-1").decode("gbk")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return value


def _infer_exchange(code: str) -> str:
    """根据 6 位证券代码推断交易所(SH / SZ / BJ)。

    规则:
        6 / 9 开头     -> SH(沪市 A 股 + B 股 + 基金)
        0 / 3 开头     -> SZ(深市主板 / 创业板)
        4 / 8 / 92 开头 -> BJ(北交所,2023 起新股用 92 段)
    其它 -> 返回空串
    """
    if not code:
        return ""
    head = code[0]
    if head in ("6", "9"):
        return config.EXCHANGE_SH
    if head in ("0", "3"):
        return config.EXCHANGE_SZ
    if head in ("4", "8") or code.startswith("92"):
        return config.EXCHANGE_BJ
    return ""


def _to_yyyymmdd(date_str: str) -> str:
    """'YYYY-MM-DD' -> 'YYYYMMDD'。akshare 部分接口要求紧凑格式。"""
    return (date_str or "").replace("-", "")


def _to_iso_date(value: Any) -> str:
    """把 date / datetime / 字符串统一成 'YYYY-MM-DD'。失败返回空串。"""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    text = str(value).strip()
    if not text:
        return ""
    # 兼容 'YYYYMMDD' / 'YYYY-MM-DD' / 'YYYY-MM-DD HH:MM:SS'
    for fmt in ("%Y%m%d", "%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d"):
        try:
            return datetime.strptime(text[: len(fmt) + 2 if "%H" in fmt else len(fmt)], fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    # 最后兜底:pandas
    try:
        return pd.to_datetime(text).strftime("%Y-%m-%d")
    except Exception:  # noqa: BLE001
        return ""


# ---------------------------------------------------------------------------
# 1. 全市场股票列表
# ---------------------------------------------------------------------------
def _http_get_json(url: str, params: dict, timeout: int = 10) -> dict | list | None:
    """绕开 akshare 内部 requests(走 OpenSSL,跟公司代理的 schannel 不兼容),
    直接用标准库 urllib(走 Windows schannel)发请求。"""
    import json
    import urllib.parse
    import urllib.request
    query = urllib.parse.urlencode(params)
    full = f"{url}?{query}" if query else url
    req = urllib.request.Request(full, headers={
        "User-Agent": "Mozilla/5.0",
        "Accept": "*/*",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read()
            return json.loads(data.decode("utf-8", errors="replace"))
    except Exception as exc:
        raise RuntimeError(f"http get failed: {exc}") from exc


def _http_get_gbk_json(url: str, params: dict, timeout: int = 10) -> dict | list | None:
    """新浪接口走 GBK 编码的版本。"""
    import json
    import urllib.parse
    import urllib.request
    query = urllib.parse.urlencode(params)
    full = f"{url}?{query}" if query else url
    req = urllib.request.Request(full, headers={
        "User-Agent": "Mozilla/5.0",
        "Accept": "*/*",
        "Referer": "https://vip.stock.finance.sina.com.cn/",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read()
            return json.loads(data.decode("gbk", errors="replace"))
    except Exception as exc:
        raise RuntimeError(f"http get failed: {exc}") from exc


def fetch_stock_basic() -> pd.DataFrame:
    """全市场 A 股列表。

    **走新浪**``vip.stock.finance.sina.com.cn`` 的 ``Market_Center.getHQNodeData``
    —— 80/页分页,实测 3/3 100% 通,比 eastmoney 稳定一个数量级。
    sina 的 ``node=hs_a`` 一次拿齐沪 + 深 + 北,数据是 GBK 编码,字段全(顺带还
    给了 PE/PB/市值,后续 fetch_stock_daily_basic 可复用同一接口)。

    字段约定(返回): ``code, name, exchange, industry, list_date``
        * ``industry``  默认空串,后续可由独立任务补充
        * ``list_date`` 默认空
    """

    def _do() -> pd.DataFrame:
        all_rows: list[dict] = []
        # hs_a 单次 80 行,A 股全市场约 5300+ 只,80 页足够
        for page in range(1, 101):
            data = _http_get_gbk_json(
                "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData",
                {
                    "num": "80", "page": str(page),
                    "sort": "symbol", "asc": "1",
                    "node": "hs_a", "symbol": "", "_s_r_a": "page",
                },
            )
            if not data or not isinstance(data, list) or not data:
                break
            for row in data:
                if "code" in row and "name" in row:
                    all_rows.append({"code": row["code"], "name": row["name"]})
            # 末页通常 < 80 条;防御:本页 < 80 视为结束
            if len(data) < 80:
                break
        if not all_rows:
            return pd.DataFrame()
        return pd.DataFrame(all_rows)

    raw = _retry(_do, context="fetch_stock_basic", max_retries=5)
    if raw.empty:
        logger.warning("fetch_stock_basic: 返回空 DataFrame")
        return pd.DataFrame(columns=["code", "name", "exchange", "industry", "list_date"])

    out = pd.DataFrame()
    out["code"] = raw["code"].astype(str).str.extract(r"(\d{6})", expand=False).fillna("").str.zfill(6)
    out["name"] = raw["name"].astype(str).str.strip()
    out["exchange"] = out["code"].map(_infer_exchange)
    out["industry"] = ""  # akshare 不直接给行业,留给后续任务
    out["list_date"] = ""
    # 过滤掉空 code(理论上不应该出现)
    out = out[out["code"].str.len() == 6].reset_index(drop=True)
    return out


# ---------------------------------------------------------------------------
# 2. 单只股票日线
# ---------------------------------------------------------------------------
def fetch_stock_daily(
    code: str,
    start_date: str,
    end_date: str,
    adjust: str = "qfq",
) -> pd.DataFrame:
    """单只股票日线。

    **走新浪** ``CN_MarketData.getKLineData`` —— 一次拉最多 ~4000 行(15 年),
    0.4-0.7s,实测代理 100% 通。akshare 的 ``stock_zh_a_hist`` 走东方财富
    ``push2his.eastmoney.com``,在公司代理下全死,这里不依赖。

    :param code: 6 位代码,例如 ``"600519"``
    :param start_date / end_date: ``'YYYY-MM-DD'`` 或 ``'YYYYMMDD'`` 都行
        (sina 接口本身不接 start/end,我们拉全量后用 DataFrame 过滤)
    :param adjust: sina 实际不区分复权(返回前复权);参数保留仅为接口兼容。

    返回字段: ``date, code, open, high, low, close, volume, amount, turnover_rate``

    ⚠️ sina 这个接口**没有 amount / turnover_rate 字段**;两列固定为 ``None``(DB 落 NULL)。
    后续如需成交额/换手率,可单独从 sina 的 ``HQNodeData`` 全市场快照补,
    或换 tushare(需 token)。
    """
    if not code or len(code) != 6:
        return pd.DataFrame(columns=[
            "date", "code", "open", "high", "low", "close",
            "volume", "amount", "turnover_rate",
        ])

    # sina 的 symbol 形如 sh600519 / sz000001 / bj920000
    if code.startswith(("6", "9")):
        sina_symbol = "sh" + code
    elif code.startswith(("0", "3")):
        sina_symbol = "sz" + code
    elif code.startswith(("4", "8")) or code.startswith("92"):
        sina_symbol = "bj" + code
    else:
        sina_symbol = "sh" + code

    def _do() -> pd.DataFrame:
        raw = _http_get_gbk_json(
            "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData",
            {"symbol": sina_symbol, "scale": "240", "ma": "no", "datalen": "4000"},
        )
        if not raw or not isinstance(raw, list) or not raw:
            return pd.DataFrame()
        df = pd.DataFrame(raw)
        # sina 字段: day / open / high / low / close / volume
        df = df.rename(columns={"day": "date"})
        df["date"] = df["date"].astype(str)
        df["code"] = code
        for c in ("open", "high", "low", "close", "volume"):
            df[c] = pd.to_numeric(df[c], errors="coerce")
        df["amount"] = None
        df["turnover_rate"] = None
        return df[["date", "code", "open", "high", "low", "close", "volume", "amount", "turnover_rate"]]

    raw = _retry(_do, context=f"fetch_stock_daily({code})", max_retries=5)
    if raw.empty:
        return pd.DataFrame(columns=[
            "date", "code", "open", "high", "low", "close",
            "volume", "amount", "turnover_rate",
        ])

    # 客户端按 start_date / end_date 过滤
    start_iso = _to_iso_date(start_date) if start_date else ""
    end_iso = _to_iso_date(end_date) if end_date else ""
    if start_iso:
        raw = raw[raw["date"] >= start_iso]
    if end_iso:
        raw = raw[raw["date"] <= end_iso]
    return raw.reset_index(drop=True)


# ---------------------------------------------------------------------------
# 3. 某一天的全市场每日指标
# ---------------------------------------------------------------------------
def fetch_stock_daily_basic(date_str: str) -> pd.DataFrame:
    """某一天的全市场每日指标(PE / PB / 总市值 / 换手率 / 流通市值 ...)。

    **走新浪**,跟 fetch_stock_basic 共用同一接口;``date_str`` 仅用于标注写入 DB 的日期,
    sina 的实时行情接口本身就是"当下快照"。

    字段(返回): ``code, date, pe_ttm, pe_static, pb, ps_ttm, pcf, total_mv, circ_mv, turnover_rate``

    ⚠️ sina 的 ``per`` 字段是动态市盈率(等价 pe_ttm);``pe_static / ps_ttm / pcf`` 不暴露,
    这三列固定返回 ``None``(DB 落 NULL)。
    """
    iso = _to_iso_date(date_str)
    if not iso:
        return pd.DataFrame(columns=[
            "code", "date", "pe_ttm", "pe_static", "pb",
            "ps_ttm", "pcf", "total_mv", "circ_mv", "turnover_rate",
        ])

    def _do() -> pd.DataFrame:
        all_rows: list[dict] = []
        for page in range(1, 101):
            data = _http_get_gbk_json(
                "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData",
                {
                    "num": "80", "page": str(page),
                    "sort": "symbol", "asc": "1",
                    "node": "hs_a", "symbol": "", "_s_r_a": "page",
                },
            )
            if not data or not isinstance(data, list) or not data:
                break
            for row in data:
                if "code" not in row:
                    continue
                all_rows.append(row)
            if len(data) < 80:
                break
        if not all_rows:
            return pd.DataFrame()
        return pd.DataFrame(all_rows)

    raw = _retry(_do, context=f"fetch_stock_daily_basic({iso})", max_retries=5)
    if raw.empty:
        return pd.DataFrame(columns=[
            "code", "date", "pe_ttm", "pe_static", "pb",
            "ps_ttm", "pcf", "total_mv", "circ_mv", "turnover_rate",
        ])

    out = pd.DataFrame()
    out["code"] = raw["code"].astype(str).str.extract(r"(\d{6})", expand=False).fillna("").str.zfill(6)
    out["date"] = iso
    # sina 字段:trade 当前价;per 动态市盈率;pb 市净率;mktcap 总市值;nmc 流通市值;turnoverratio 换手率
    # ⚠️ sina 的 mktcap / nmc 单位是**万元**,DB schema 要求存**元**,此处 ×10000
    out["pe_ttm"] = pd.to_numeric(raw.get("per"), errors="coerce")
    out["pe_static"] = None  # sina 不暴露
    out["pb"] = pd.to_numeric(raw.get("pb"), errors="coerce")
    out["ps_ttm"] = None  # sina 不暴露
    out["pcf"] = None  # sina 不暴露
    out["total_mv"] = pd.to_numeric(raw.get("mktcap"), errors="coerce") * 10000
    out["circ_mv"] = pd.to_numeric(raw.get("nmc"), errors="coerce") * 10000
    out["turnover_rate"] = pd.to_numeric(raw.get("turnoverratio"), errors="coerce")
    out = out[out["code"].str.len() == 6].reset_index(drop=True)
    return out


# ---------------------------------------------------------------------------
# 4. 指数日线
# ---------------------------------------------------------------------------
def fetch_index_daily(code: str, start_date: str, end_date: str) -> pd.DataFrame:
    """指数日线(走 sina,跟 fetch_stock_daily 同一接口)。

    :param code: 6 位指数代码,如 ``"000300"`` / ``"399006"``,也接受 ``"sh000300"`` 前缀写法。
    :param start_date / end_date: 客户端过滤用。

    返回字段: ``code, name, date, open, high, low, close, volume, amount``

    ⚠️ sina 的 getKLineData 没有 amount 字段,该列固定 None。
    """
    if not code:
        return pd.DataFrame(columns=[
            "code", "name", "date", "open", "high", "low", "close", "volume", "amount",
        ])

    # 兼容纯 6 位 / 已带 sh/sz/bj 前缀
    symbol = code.lower()
    if not symbol.startswith(("sh", "sz", "bj")):
        head = symbol[0]
        if head in ("0", "3"):
            symbol = "sh" + symbol  # 指数统一用 sh 前缀
        elif head in ("6", "9"):
            symbol = "sh" + symbol
        elif head in ("4", "8") or symbol.startswith("92"):
            symbol = "bj" + symbol
        else:
            symbol = "sh" + symbol  # 兜底

    # 指数名(冗余写入 index_daily.name)
    code6 = code.lstrip("shszbj").upper()
    name = config.BENCHMARK_INDEX_CODES.get(code, config.BENCHMARK_INDEX_CODES.get(code6, ""))

    def _do() -> pd.DataFrame:
        raw = _http_get_gbk_json(
            "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData",
            {"symbol": symbol, "scale": "240", "ma": "no", "datalen": "4000"},
        )
        if not raw or not isinstance(raw, list) or not raw:
            return pd.DataFrame()
        df = pd.DataFrame(raw).rename(columns={"day": "date"})
        df["date"] = df["date"].astype(str)
        for c in ("open", "high", "low", "close", "volume"):
            df[c] = pd.to_numeric(df[c], errors="coerce")
        df["code"] = code6  # 存 6 位数字,不带前缀
        df["name"] = name
        df["amount"] = None
        return df[["code", "name", "date", "open", "high", "low", "close", "volume", "amount"]]

    raw = _retry(_do, context=f"fetch_index_daily({symbol})", max_retries=5)
    if raw.empty:
        return pd.DataFrame(columns=[
            "code", "name", "date", "open", "high", "low", "close", "volume", "amount",
        ])

    # 客户端按窗口过滤
    start_iso = _to_iso_date(start_date) if start_date else ""
    end_iso = _to_iso_date(end_date) if end_date else ""
    if start_iso:
        raw = raw[raw["date"] >= start_iso]
    if end_iso:
        raw = raw[raw["date"] <= end_iso]
    return raw.reset_index(drop=True)


# ---------------------------------------------------------------------------
# 5. 交易日历
# ---------------------------------------------------------------------------
def fetch_trade_calendar(start_date: str, end_date: str) -> pd.DataFrame:
    """A 股交易日历(从新浪)。

    返回字段: ``date, is_open``(1=交易日, 0=非交易日)

    注:``ak.tool_trade_date_hist_sina()`` 只返回交易日列表,**不**返回非交易日。
    需求里只关心"哪天能交易",因此 ``is_open`` 全部填 1,非交易日靠"不在表里"判断。
    """
    iso_start = _to_iso_date(start_date)
    iso_end = _to_iso_date(end_date)

    def _do() -> pd.DataFrame:
        return ak.tool_trade_date_hist_sina()

    raw = _retry(_do, context="fetch_trade_calendar")
    if raw.empty:
        return pd.DataFrame(columns=["date", "is_open"])

    dates = pd.to_datetime(raw["trade_date"], errors="coerce").dt.strftime("%Y-%m-%d")
    out = pd.DataFrame({"date": dates, "is_open": 1})
    # 过滤窗口
    if iso_start:
        out = out[out["date"] >= iso_start]
    if iso_end:
        out = out[out["date"] <= iso_end]
    out = out.dropna(subset=["date"]).reset_index(drop=True)
    return out


# ---------------------------------------------------------------------------
# 6. 单只股票财务摘要
# ---------------------------------------------------------------------------
# 把我们要的指标映射到 stock_financial 表的列。
# 键是 schema 列名,值是"还原成中文后的指标名"的列表(同一财务概念可能有多个叫法)。
FINANCIAL_METRIC_MAP: dict[str, list[str]] = {
    "revenue": ["营业总收入"],
    "net_profit": ["净利润"],
    "gross_margin": ["毛利率"],
    "net_margin": ["净利率"],
    "roe": ["净资产收益率", "ROE"],
    "roa": ["总资产净利率", "总资产报酬率", "ROA"],
    "debt_ratio": ["资产负债率"],
    "eps": ["基本每股收益", "每股收益"],
    "bvps": ["每股净资产"],
    "yoy_revenue": ["营业总收入同比增长", "营业收入同比增长", "营收同比增长"],
    "yoy_net_profit": ["净利润同比增长", "归母净利润同比增长"],
}
# 哪些"选项"分类包含我们关心的指标
FINANCIAL_CATEGORIES = {
    "常用指标", "每股指标", "盈利能力", "成长能力", "财务风险",
}


def fetch_stock_financial(code: str) -> pd.DataFrame:
    """单只股票财务摘要(全历史,按报告期一行)。

    返回字段: ``code, report_date, revenue, net_profit, gross_margin, net_margin,
    roe, roa, debt_ratio, eps, bvps, yoy_revenue, yoy_net_profit``

    ⚠️ akshare 1.18 的 ``stock_financial_abstract`` 返回的"指标"列在 Python
    里显示为乱码(GBK 字节被 UTF-8 解码),用 :func:`decode_gbk_str` 还原成中文再匹配。
    """
    if not code or len(code) != 6:
        return _empty_financial_df()

    def _do() -> pd.DataFrame:
        return ak.stock_financial_abstract(symbol=code)

    raw = _retry(_do, context=f"fetch_stock_financial({code})")
    if raw.empty:
        return _empty_financial_df()

    # 还原乱码列
    raw = raw.copy()
    raw["选项"] = raw["选项"].map(decode_gbk_str)
    raw["指标"] = raw["指标"].map(decode_gbk_str)

    # 过滤"选项"分类(拿不到分类就退到全表)
    if "选项" in raw.columns:
        raw = raw[raw["选项"].isin(FINANCIAL_CATEGORIES)]
    if raw.empty:
        return _empty_financial_df()

    # melt:宽表 -> 长表 (选项, 指标, report_date=YYYYMMDD, value)
    id_cols = [c for c in ("选项", "指标") if c in raw.columns]
    date_cols = [c for c in raw.columns if c not in id_cols]
    long = raw.melt(
        id_vars=id_cols,
        value_vars=date_cols,
        var_name="report_date_raw",
        value_name="value",
    )
    long["report_date"] = long["report_date_raw"].map(_to_iso_date)
    long["value"] = pd.to_numeric(long["value"], errors="coerce")
    long = long.dropna(subset=["report_date", "value"])

    # 构造"反向索引":metric_name -> schema_field
    metric_to_field: dict[str, str] = {}
    for field, names in FINANCIAL_METRIC_MAP.items():
        for name in names:
            metric_to_field[name] = field

    # pivot 长表 -> 每个 report_date 一行
    long["field"] = long["指标"].map(metric_to_field)
    long = long.dropna(subset=["field"])
    if long.empty:
        return _empty_financial_df()
    long = long.drop_duplicates(subset=["report_date", "field"], keep="last")

    pivot = long.pivot_table(
        index="report_date",
        columns="field",
        values="value",
        aggfunc="last",
    ).reset_index()

    # 补齐所有 schema 字段,缺失填 None
    for col in [
        "revenue", "net_profit", "gross_margin", "net_margin",
        "roe", "roa", "debt_ratio", "eps", "bvps",
        "yoy_revenue", "yoy_net_profit",
    ]:
        if col not in pivot.columns:
            pivot[col] = None
    pivot["code"] = code
    pivot = pivot.rename(columns={"report_date": "report_date"})
    cols = [
        "code", "report_date",
        "revenue", "net_profit", "gross_margin", "net_margin",
        "roe", "roa", "debt_ratio", "eps", "bvps",
        "yoy_revenue", "yoy_net_profit",
    ]
    return pivot[cols]


def _empty_financial_df() -> pd.DataFrame:
    return pd.DataFrame(columns=[
        "code", "report_date",
        "revenue", "net_profit", "gross_margin", "net_margin",
        "roe", "roa", "debt_ratio", "eps", "bvps",
        "yoy_revenue", "yoy_net_profit",
    ])
