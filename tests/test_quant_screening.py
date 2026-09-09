import pandas as pd

from quant_screening import normalize_columns, screen_stocks


def test_normalize_akshare_fields_and_screening():
    # 代码必须以 6 位数字形式提供(pandas 3.0 + 新版 normalize_columns 的
    # \d{6} 正则要求),否则会被 zfill 成 "000000",旧测试的 "1" 不再适用。
    source = pd.DataFrame({
        "代码": ["000001", "000002", "000003"], "名称": ["甲", "乙", "丙"],
        "成交量": [1_500_000, 500_000, 2_000_000], "市盈率-动态": [20, -3, 35],
        "市净率": [2, 1, 4], "成交额": [100, 200, 300],
    })
    result = screen_stocks(normalize_columns(source), min_volume=1_000_000, max_pe=30, max_pb=3)
    assert result["code"].tolist() == ["000001"]
    assert result.iloc[0]["name"] == "甲"

