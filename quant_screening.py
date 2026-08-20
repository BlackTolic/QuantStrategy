"""数据获取、标准化与指标筛选逻辑。"""

from __future__ import annotations

from datetime import date
from pathlib import Path
import time
from typing import Any

import pandas as pd

# 模块内部与输出 CSV 均遵循这一稳定字段契约，隔离上游数据源的中文列名变化。
CANONICAL_COLUMNS = [
    "code", "name", "price", "change_pct", "volume", "amount", "turnover_rate",
    "pe", "pb", "market_cap",
]

# AKShare 新浪实时行情字段 -> 程序标准字段
SINA_COLUMNS = {
    "代码": "code", "名称": "name", "最新价": "price", "涨跌幅": "change_pct",
    "成交量": "volume", "成交额": "amount", "换手率": "turnover_rate",
    "市盈率-动态": "pe", "市净率": "pb", "总市值": "market_cap",
}


def fetch_a_share_spot() -> pd.DataFrame:
    """获取 A 股实时快照，并规范为英文列名。

    首次使用需安装 akshare。数据来自公开行情接口，交易时段外返回最近快照。
    """
    try:
        # 延迟导入：仅使用实时行情时才要求安装可选依赖 akshare。
        import akshare as ak
    except ImportError as exc:
        raise RuntimeError("未安装 akshare，请先运行: pip install -r requirements.txt") from exc

    try:
        raw = ak.stock_zh_a_spot()
    except Exception as exc:
        raise RuntimeError(f"行情获取失败，请检查网络或稍后重试: {exc}") from exc
    # 先映射上游字段，再交给统一入口补齐列、转换类型与代码格式。
    # 新浪接口的成交量单位是“股”，而本程序统一使用“手”（100 股）。
    raw = raw.rename(columns=SINA_COLUMNS)
    if "volume" in raw.columns:
        raw["volume"] = pd.to_numeric(raw["volume"], errors="coerce") / 100
    return normalize_columns(raw)


def normalize_columns(data: pd.DataFrame) -> pd.DataFrame:
    """接收 AKShare 或标准字段 CSV，补全字段并转换数值列。"""
    # 同时兼容 AKShare 新浪原始列名和已经标准化过的缓存 CSV。
    # copy() 防止数值转换和补列意外修改调用方持有的 DataFrame。
    frame = data.rename(columns=SINA_COLUMNS).copy()
    missing = {"code", "name"} - set(frame.columns)
    if missing:
        raise ValueError(f"输入数据缺少必要字段: {', '.join(sorted(missing))}")
    # 非关键指标允许缺失；补为 NA 后仍可参与不依赖该指标的筛选。
    for column in CANONICAL_COLUMNS:
        if column not in frame.columns:
            frame[column] = pd.NA
    numeric = [c for c in CANONICAL_COLUMNS if c not in {"code", "name"}]
    # 脏数据统一转为 NaN，后续比较会自然排除它们，而不是让整个筛选失败。
    for column in numeric:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    # A 股代码固定为 6 位，保留前导零以便与外部证券代码匹配。
    frame["code"] = frame["code"].astype(str).str.extract(r"(\d{6})", expand=False).fillna("").str.zfill(6)
    return frame[CANONICAL_COLUMNS]


def load_csv(path: str | Path) -> pd.DataFrame:
    """加载 UTF-8-SIG CSV 并标准化字段。"""
    source = Path(path)
    if not source.is_file():
        raise FileNotFoundError(f"找不到数据文件: {source}")
    # 在读取阶段锁定代码列为文本，避免 pandas 将 000001 推断成整数而丢失前导零。
    return normalize_columns(pd.read_csv(source, dtype={"code": str, "代码": str}))


def restrict_to_codes(data: pd.DataFrame, codes: pd.Series) -> pd.DataFrame:
    """Return only securities whose normalized code appears in a watchlist."""
    normalized_codes = codes.astype(str).str.extract(r"(\d{6})", expand=False).dropna().str.zfill(6)
    return normalize_columns(data)[lambda frame: frame["code"].isin(normalized_codes)].reset_index(drop=True)


def _sina_symbol(code: str) -> str:
    """Convert a six-digit A-share code to the symbol accepted by Sina."""
    if code.startswith("6"):
        return f"sh{code}"
    if code.startswith(("0", "3")):
        return f"sz{code}"
    return f"bj{code}"


def filter_volume_breakouts(
    data: pd.DataFrame, window: int, request_delay: float = 0.5
) -> pd.DataFrame:
    """Keep stocks whose current volume exceeds every volume in the prior window days."""
    if window <= 0:
        raise ValueError("volume breakout window must be positive")

    try:
        import akshare as ak
    except ImportError as exc:
        raise RuntimeError("未安装 akshare，请先运行: pip install -r requirements.txt") from exc

    matches: list[dict[str, Any]] = []
    frame = normalize_columns(data)
    cutoff = date.today()
    maximum_column = f"volume_{window}d_max"
    ratio_column = f"volume_vs_{window}d_max"

    for index, row in frame.iterrows():
        try:
            history = ak.stock_zh_a_daily(symbol=_sina_symbol(row["code"]))
            history_dates = pd.to_datetime(history["date"], errors="coerce").dt.date
            historical_volume = pd.to_numeric(
                history.loc[history_dates < cutoff, "volume"], errors="coerce"
            ).dropna().tail(window)
        except Exception as exc:
            raise RuntimeError(f"无法获取 {row['code']} 的新浪日线数据: {exc}") from exc

        # 新浪日线与实时快照的成交量均为“股”，而 frame 的 volume 已转为“手”。
        historical_volume = historical_volume / 100
        if len(historical_volume) < window:
            continue

        historical_maximum = historical_volume.max()
        if row["volume"] > historical_maximum:
            match = row.to_dict()
            match[maximum_column] = historical_maximum
            match[ratio_column] = row["volume"] / historical_maximum
            matches.append(match)

        if request_delay and index < len(frame) - 1:
            time.sleep(request_delay)

    columns = [*CANONICAL_COLUMNS, maximum_column, ratio_column]
    return pd.DataFrame(matches, columns=columns)


def write_csv(data: pd.DataFrame, path: str | Path) -> None:
    """写入 Excel 兼容的 UTF-8-SIG CSV。"""
    target = Path(path)
    # 输出路径通常含尚不存在的 results/ 或 data/ 目录，写入前一并创建。
    target.parent.mkdir(parents=True, exist_ok=True)
    # UTF-8-SIG 让 Excel 可自动识别中文编码，避免打开 CSV 时出现乱码。
    data.to_csv(target, index=False, encoding="utf-8-sig")


def screen_stocks(data: pd.DataFrame, **filters: Any) -> pd.DataFrame:
    """根据非空筛选条件筛选数据；PE/PB 条件会自动排除非正值。"""
    result = normalize_columns(data)
    # 用“字段 -> (下限, 上限)”描述所有区间条件，新增指标时不必重复筛选流程。
    constraints = {
        "volume": (filters.get("min_volume"), filters.get("max_volume")),
        "amount": (filters.get("min_amount"), None),
        "pe": (filters.get("min_pe"), filters.get("max_pe")),
        "pb": (filters.get("min_pb"), filters.get("max_pb")),
        "turnover_rate": (filters.get("min_turnover"), filters.get("max_turnover")),
    }
    for field, (lower, upper) in constraints.items():
        # None 表示调用方未设置该边界；比较操作会保留满足已设置边界的记录。
        if lower is not None:
            result = result[result[field] >= lower]
        if upper is not None:
            result = result[result[field] <= upper]
    # 负值 PE（亏损）和非正 PB 通常不具备估值可比性。
    # 仅在用户要求估值条件时排除它们，避免意外影响单纯的成交指标筛选。
    if filters.get("min_pe") is not None or filters.get("max_pe") is not None:
        result = result[result["pe"] > 0]
    if filters.get("min_pb") is not None or filters.get("max_pb") is not None:
        result = result[result["pb"] > 0]
    return result.reset_index(drop=True)

