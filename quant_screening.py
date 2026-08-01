"""数据获取、标准化与指标筛选逻辑。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd

CANONICAL_COLUMNS = [
    "code", "name", "price", "change_pct", "volume", "amount", "turnover_rate",
    "pe", "pb", "market_cap",
]

# AKShare 东方财富快照字段 -> 程序标准字段
AKSHARE_COLUMNS = {
    "代码": "code", "名称": "name", "最新价": "price", "涨跌幅": "change_pct",
    "成交量": "volume", "成交额": "amount", "换手率": "turnover_rate",
    "市盈率-动态": "pe", "市净率": "pb", "总市值": "market_cap",
}


def fetch_a_share_spot() -> pd.DataFrame:
    """获取 A 股实时快照，并规范为英文列名。

    首次使用需安装 akshare。数据来自公开行情接口，交易时段外返回最近快照。
    """
    try:
        import akshare as ak
    except ImportError as exc:
        raise RuntimeError("未安装 akshare，请先运行: pip install -r requirements.txt") from exc

    try:
        raw = ak.stock_zh_a_spot_em()
    except Exception as exc:
        raise RuntimeError(f"行情获取失败，请检查网络或稍后重试: {exc}") from exc
    return normalize_columns(raw.rename(columns=AKSHARE_COLUMNS))


def normalize_columns(data: pd.DataFrame) -> pd.DataFrame:
    """接收 AKShare 或标准字段 CSV，补全字段并转换数值列。"""
    frame = data.rename(columns=AKSHARE_COLUMNS).copy()
    missing = {"code", "name"} - set(frame.columns)
    if missing:
        raise ValueError(f"输入数据缺少必要字段: {', '.join(sorted(missing))}")
    for column in CANONICAL_COLUMNS:
        if column not in frame.columns:
            frame[column] = pd.NA
    numeric = [c for c in CANONICAL_COLUMNS if c not in {"code", "name"}]
    for column in numeric:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame["code"] = frame["code"].astype(str).str.zfill(6)
    return frame[CANONICAL_COLUMNS]


def load_csv(path: str | Path) -> pd.DataFrame:
    """加载 UTF-8-SIG CSV 并标准化字段。"""
    source = Path(path)
    if not source.is_file():
        raise FileNotFoundError(f"找不到数据文件: {source}")
    return normalize_columns(pd.read_csv(source, dtype={"code": str, "代码": str}))


def write_csv(data: pd.DataFrame, path: str | Path) -> None:
    """写入 Excel 兼容的 UTF-8-SIG CSV。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    data.to_csv(target, index=False, encoding="utf-8-sig")


def screen_stocks(data: pd.DataFrame, **filters: Any) -> pd.DataFrame:
    """根据非空筛选条件筛选数据；PE/PB 条件会自动排除非正值。"""
    result = normalize_columns(data)
    constraints = {
        "volume": (filters.get("min_volume"), filters.get("max_volume")),
        "amount": (filters.get("min_amount"), None),
        "pe": (filters.get("min_pe"), filters.get("max_pe")),
        "pb": (filters.get("min_pb"), filters.get("max_pb")),
        "turnover_rate": (filters.get("min_turnover"), filters.get("max_turnover")),
    }
    for field, (lower, upper) in constraints.items():
        if lower is not None:
            result = result[result[field] >= lower]
        if upper is not None:
            result = result[result[field] <= upper]
    # 在用户启用估值筛选时，明确剔除亏损/异常估值。
    if filters.get("min_pe") is not None or filters.get("max_pe") is not None:
        result = result[result["pe"] > 0]
    if filters.get("min_pb") is not None or filters.get("max_pb") is not None:
        result = result[result["pb"] > 0]
    return result.reset_index(drop=True)

