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
-- 触发器:统一维护 updated_at
-- ---------------------------------------------------------------------------
CREATE TRIGGER IF NOT EXISTS trg_stock_basic_updated_at
AFTER UPDATE ON stock_basic
FOR EACH ROW
BEGIN
    UPDATE stock_basic SET updated_at = datetime('now') WHERE code = OLD.code;
END;
