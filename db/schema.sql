-- ===========================================================================
-- QuantStrategy SQLite Schema
-- 覆盖 A 股全市场(日线行情 / 每日估值 / 财务摘要 / 指数 / 交易日历)、
-- 同步日志、策略与回测结果。
-- 所有表默认带 (created_at / updated_at) 便于审计。
-- ===========================================================================

PRAGMA journal_mode = WAL;          -- 并发读写更友好
PRAGMA foreign_keys = ON;
PRAGMA synchronous = NORMAL;        -- 写盘吞吐与安全的折中

-- ---------------------------------------------------------------------------
-- 1. 股票基础信息
--    code        6 位证券代码(主键,前导零保留)
--    exchange    SH / SZ / BJ
--    name        中文简称
--    industry    申万行业(可选,初次同步可能为空)
--    list_date   上市日
--    delist_date 退市日(未退市为 NULL)
--    status      listed / suspended / delisted
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS stock_basic (
    code           TEXT PRIMARY KEY,
    exchange       TEXT NOT NULL CHECK (exchange IN ('SH','SZ','BJ')),
    name           TEXT NOT NULL,
    industry       TEXT,
    list_date      TEXT,
    delist_date    TEXT,
    status         TEXT NOT NULL DEFAULT 'listed',
    created_at     TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_stock_basic_exchange ON stock_basic(exchange);
CREATE INDEX IF NOT EXISTS idx_stock_basic_industry ON stock_basic(industry);

-- ---------------------------------------------------------------------------
-- 2. 交易日历
--    date 格式 YYYY-MM-DD
--    is_open 1 交易日 / 0 非交易日
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS trade_calendar (
    date          TEXT PRIMARY KEY,
    is_open       INTEGER NOT NULL CHECK (is_open IN (0,1))
);

-- ---------------------------------------------------------------------------
-- 3. 日线行情(前复权)
--    PRIMARY KEY (code, date) 保证同一只股票每个交易日只有一条记录
--    amount 单位 元; volume 单位 股
--    adj_factor 复权因子(后复权 = 1.0;前复权按此因子)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS stock_daily (
    code          TEXT NOT NULL,
    date          TEXT NOT NULL,
    open          REAL,
    high          REAL,
    low           REAL,
    close         REAL,
    volume        REAL,
    amount        REAL,
    turnover_rate REAL,
    adj_factor    REAL DEFAULT 1.0,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (code, date),
    FOREIGN KEY (code) REFERENCES stock_basic(code) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_stock_daily_date ON stock_daily(date);
CREATE INDEX IF NOT EXISTS idx_stock_daily_code_date ON stock_daily(code, date);

-- ---------------------------------------------------------------------------
-- 4. 每日指标(总市值/流通市值/PE/PB/换手率等)
--    来自东方财富 stock_zh_a_spot_em();每天每只股票一行
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS stock_daily_basic (
    code           TEXT NOT NULL,
    date           TEXT NOT NULL,
    pe_ttm         REAL,            -- 滚动市盈率
    pe_static      REAL,            -- 静态市盈率
    pb             REAL,            -- 市净率
    ps_ttm         REAL,            -- 滚动市销率
    pcf            REAL,            -- 市现率
    total_mv       REAL,            -- 总市值(元)
    circ_mv        REAL,            -- 流通市值(元)
    turnover_rate  REAL,            -- 换手率(%)
    created_at     TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (code, date),
    FOREIGN KEY (code) REFERENCES stock_basic(code) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_stock_daily_basic_date ON stock_daily_basic(date);

-- ---------------------------------------------------------------------------
-- 5. 指数日线
--    code 指数代码;name 冗余存储便于直接展示
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS index_daily (
    code           TEXT NOT NULL,
    name           TEXT,
    date           TEXT NOT NULL,
    open           REAL,
    high           REAL,
    low            REAL,
    close          REAL,
    volume         REAL,
    amount         REAL,
    created_at     TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (code, date)
);

CREATE INDEX IF NOT EXISTS idx_index_daily_date ON index_daily(date);
CREATE INDEX IF NOT EXISTS idx_index_daily_code ON index_daily(code, date);

-- ---------------------------------------------------------------------------
-- 6. 财务主要指标(每个报告期一行)
--    report_date 报告期(YYYY-MM-DD,通常为季末/半年末/年末)
--    data 来源:akshare stock_financial_abstract / tushare fina_indicator
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS stock_financial (
    code               TEXT NOT NULL,
    report_date        TEXT NOT NULL,
    revenue            REAL,
    net_profit         REAL,
    gross_margin       REAL,
    net_margin         REAL,
    roe                REAL,
    roa                REAL,
    debt_ratio         REAL,
    eps                REAL,
    bvps               REAL,
    yoy_revenue        REAL,    -- 营收同比
    yoy_net_profit     REAL,    -- 净利润同比
    created_at         TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (code, report_date),
    FOREIGN KEY (code) REFERENCES stock_basic(code) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_stock_financial_report_date ON stock_financial(report_date);

-- ---------------------------------------------------------------------------
-- 7. 数据同步日志(用于断点续传 / 排查失败)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS data_sync_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    sync_type       TEXT NOT NULL,         -- basic / daily / daily_basic / financial / index / calendar
    target_code     TEXT,                  -- 单只股票代码;全市场/指数同步时为 NULL
    target_date     TEXT,                  -- 单日同步时记录日期
    status          TEXT NOT NULL,         -- success / failed / skipped
    rows_affected   INTEGER DEFAULT 0,
    message         TEXT,
    started_at      TEXT NOT NULL,
    finished_at     TEXT
);

CREATE INDEX IF NOT EXISTS idx_data_sync_log_type ON data_sync_log(sync_type, started_at);
CREATE INDEX IF NOT EXISTS idx_data_sync_log_code ON data_sync_log(target_code, sync_type);

-- ---------------------------------------------------------------------------
-- 8. 策略元数据
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS strategy (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL UNIQUE,
    description     TEXT,
    class_name      TEXT NOT NULL,        -- backtest.strategies 下对应的类名
    parameters      TEXT,                 -- JSON
    is_builtin      INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

-- ---------------------------------------------------------------------------
-- 9. 回测结果
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS backtest_result (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy_id          INTEGER,
    strategy_name        TEXT NOT NULL,
    parameters           TEXT,            -- JSON
    start_date           TEXT NOT NULL,
    end_date             TEXT NOT NULL,
    initial_cash         REAL NOT NULL,
    total_return         REAL,
    annual_return        REAL,
    sharpe_ratio         REAL,
    max_drawdown         REAL,
    win_rate             REAL,
    trade_count          INTEGER,
    benchmark_code       TEXT,
    benchmark_return     REAL,
    alpha                REAL,
    beta                 REAL,
    equity_curve         TEXT,            -- JSON 序列, [{date, equity, benchmark}, ...]
    trades               TEXT,            -- JSON, [{date, code, side, price, qty, ...}]
    notes                TEXT,
    created_at           TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (strategy_id) REFERENCES strategy(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_backtest_result_strategy ON backtest_result(strategy_id);
CREATE INDEX IF NOT EXISTS idx_backtest_result_created ON backtest_result(created_at);

-- ---------------------------------------------------------------------------
-- 10. 行业信息(申万一级 / 二级)
--     code    申万指数代码,如 801010(农林牧渔) / 801012(农产品加工)
--     level   1 = 申万一级行业,2 = 申万二级行业
--     parent_code  二级行业指向其一级行业;一级为 NULL
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS industry_info (
    code           TEXT PRIMARY KEY,
    name           TEXT NOT NULL,
    level          INTEGER NOT NULL CHECK (level IN (1, 2)),
    parent_code    TEXT,
    stock_count    INTEGER,
    static_pe      REAL,
    ttm_pe         REAL,
    pb             REAL,
    dividend_yield REAL,
    created_at     TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_industry_info_level ON industry_info(level);
CREATE INDEX IF NOT EXISTS idx_industry_info_parent ON industry_info(parent_code);

-- ---------------------------------------------------------------------------
-- 11. 行业成分股(申万口径,一级/二级各存一份)
--     weight 申万最新权重(%);in_date 计入日期
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS industry_constituent (
    industry_code TEXT NOT NULL,
    stock_code    TEXT NOT NULL,
    stock_name    TEXT,
    weight        REAL,
    in_date       TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (industry_code, stock_code),
    FOREIGN KEY (industry_code) REFERENCES industry_info(code) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_industry_constituent_stock ON industry_constituent(stock_code);

-- ---------------------------------------------------------------------------
-- 12. 行业指数日线(申万行业指数行情)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS industry_index_daily (
    code          TEXT NOT NULL,
    date          TEXT NOT NULL,
    open          REAL,
    high          REAL,
    low           REAL,
    close         REAL,
    volume        REAL,
    amount        REAL,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (code, date)
);

CREATE INDEX IF NOT EXISTS idx_industry_index_daily_date ON industry_index_daily(date);

-- ---------------------------------------------------------------------------
-- 13. 行业日频估值聚合(由个股 stock_daily_basic + 成分股聚合而来)
--     pe_weighted / pe_avg : 行业 PE(整体法市值加权 / 成分股等权平均)
--     pb_weighted / pb_avg : 行业 PB
--     ps_avg              : 行业 PS(等权平均)
--     turnover_rate       : 成分股平均换手率(%)
--     total_mv            : 成分股总市值(元)
--     up_count / stock_count : 上涨家数 / 有估值数据的家数
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS industry_valuation_daily (
    industry_code TEXT NOT NULL,
    date          TEXT NOT NULL,
    pe_weighted   REAL,
    pe_avg        REAL,
    pb_weighted   REAL,
    pb_avg        REAL,
    ps_avg        REAL,
    turnover_rate REAL,
    total_mv      REAL,
    earnings_sum  REAL,   -- Σ(总市值/PE),市场级 PE = Σtotal_mv / Σearnings_sum
    book_sum      REAL,   -- Σ(总市值/PB)
    sales_sum     REAL,   -- Σ(总市值/PS)
    up_count      INTEGER,
    stock_count   INTEGER,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (industry_code, date)
);

CREATE INDEX IF NOT EXISTS idx_industry_valuation_date ON industry_valuation_daily(date);

-- ---------------------------------------------------------------------------
-- 10. 两融(融资融券)市场概况 —— 全市场口径,每日一行
--    source: akshare stock_margin_account_info()
--    单位: 融资余额 / 融券余额 / 融资买入额 / 融券卖出额 / 担保物总价值 = 亿元
--          参与交易的投资者数量等 = 万户;平均维持担保比例 = %
--    注: 交易所明细接口(上交所 stock_margin_sse)返回的是"元",口径不同,
--        本表统一用全市场概况接口,避免单位混用。
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS margin_market (
    date                    TEXT PRIMARY KEY,
    margin_balance          REAL,    -- 融资余额(亿元)
    short_balance           REAL,    -- 融券余额(亿元)
    margin_buy_amount       REAL,    -- 融资买入额(亿元)
    short_sell_amount       REAL,    -- 融券卖出额(亿元)
    broker_count            INTEGER,-- 证券公司数量
    branch_count            INTEGER,-- 营业部数量
    investor_count          REAL,    -- 参与交易的投资者数量(万户)
    collateral_value        REAL,    -- 担保物总价值(亿元)
    maintenance_ratio       REAL,    -- 平均维持担保比例(%)
    created_at              TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_margin_market_date ON margin_market(date);

-- ---------------------------------------------------------------------------
-- 11. 市场宽度与情绪指标 —— 每日一行,全部由本地行情实时算出
--    source: 本地 stock_daily / index_daily / stock_daily_basic / margin_market
--    advance_ratio   上涨家数占比(%)
--    limit_up/down   涨停 / 跌停家数(按板块涨跌幅阈值判定)
--    turnover_amount 当日全市场成交额(亿元;本地 close*volume 估算)
--    avg_turnover_rate 当日估算换手率(%,Σclose*volume / Σ总市值)
--    amount_percentile 当日成交额在过去 120 个交易日的分位(%)
--    turnover_percentile 当日换手率在过去 120 个交易日的分位(%)
--    index_chg_5d/20d 沪深300 近 5 / 20 个交易日涨跌幅(%)
--    index_drawdown   沪深300 距 20 日最高点的回撤(%)
--    sentiment       情绪温度(0-100),技术面加权合成
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS market_breadth (
    date                  TEXT PRIMARY KEY,
    total_stocks          INTEGER,
    up_count              INTEGER,
    down_count            INTEGER,
    flat_count            INTEGER,
    advance_ratio         REAL,
    limit_up_count        INTEGER,
    limit_down_count      INTEGER,
    turnover_amount       REAL,
    avg_turnover_rate     REAL,
    amount_percentile     REAL,
    turnover_percentile   REAL,
    index_chg_5d          REAL,
    index_chg_20d         REAL,
    index_drawdown        REAL,
    margin_balance        REAL,     -- 融资余额(亿元),当天无两融数据时为 NULL
    margin_to_mv          REAL,     -- 融资余额 / 总市值(%)。⚠️ 本地 circ_mv(流通市值)
                                      -- 全为 NULL(新浪接口不返回),只能用总市值做分母,
                                      -- 该口径低于"占流通市值比",引用时需注明
    sentiment             REAL,     -- 情绪温度 0-100
    sentiment_level       TEXT,     -- 冰点/偏冷/中性/偏热/过热
    created_at            TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_market_breadth_date ON market_breadth(date);

-- ---------------------------------------------------------------------------
-- 14. 业绩报表(全市场批量快照,来源 akshare stock_yjbb_em)
--     按报告期(report_date)整批拉取,一次覆盖全市场 5000+ 只,
--     用来支撑选股页的财报类基本面指标(ROE / 增长 / 毛利率 ...)。
--     与 stock_financial(逐只摘要)互补,不互相覆盖。
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS stock_performance (
    code            TEXT NOT NULL,
    report_date     TEXT NOT NULL,   -- 报告期 YYYY-MM-DD(季末)
    eps             REAL,            -- 每股收益(元)
    revenue         REAL,            -- 营业总收入(元)
    yoy_revenue     REAL,            -- 营收同比(%)
    net_profit      REAL,            -- 净利润(元)
    yoy_net_profit  REAL,            -- 净利润同比(%)
    bvps            REAL,            -- 每股净资产(元)
    roe             REAL,            -- 净资产收益率(%)
    ocf_ps          REAL,            -- 每股经营现金流(元)
    gross_margin    REAL,            -- 销售毛利率(%)
    net_margin      REAL,            -- 净利率(%,由净利润/营收计算)
    debt_ratio      REAL,            -- 资产负债率(%,可选来源)
    industry        TEXT,            -- 业绩报表口径所属行业
    announce_date   TEXT,            -- 最新公告日期
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (code, report_date)
);

CREATE INDEX IF NOT EXISTS idx_stock_performance_report_date ON stock_performance(report_date);

-- ---------------------------------------------------------------------------
-- 触发器:统一维护 updated_at
-- ---------------------------------------------------------------------------
CREATE TRIGGER IF NOT EXISTS trg_stock_basic_updated_at
AFTER UPDATE ON stock_basic
FOR EACH ROW
BEGIN
    UPDATE stock_basic SET updated_at = datetime('now') WHERE code = OLD.code;
END;
