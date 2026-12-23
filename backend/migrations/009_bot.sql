-- Private paper-trading bot: settings, runs, daily results and hand-entered fills. No order is ever sent.
CREATE TABLE bot_settings (
    id SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    enabled BOOLEAN NOT NULL DEFAULT FALSE,
    mode TEXT NOT NULL DEFAULT 'virtual' CHECK (mode IN ('virtual', 'manual')),
    per_stock NUMERIC(6, 4) NOT NULL DEFAULT 0.10 CHECK (per_stock BETWEEN 0.05 AND 0.50),
    stop_loss NUMERIC(6, 4) NOT NULL DEFAULT 0.15 CHECK (stop_loss BETWEEN 0.05 AND 0.30),
    cash_level SMALLINT NOT NULL DEFAULT 4 CHECK (cash_level IN (4, 6, 8)),
    use_kodex BOOLEAN NOT NULL DEFAULT TRUE,
    excluded JSONB NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(excluded) = 'array'),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
INSERT INTO bot_settings DEFAULT VALUES;

CREATE TABLE bot_settings_log (
    id BIGSERIAL PRIMARY KEY,
    changed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    change TEXT NOT NULL,
    settings JSONB NOT NULL
);

-- One open account per mode. Starting over closes the old one, so its records stay readable and never mix.
CREATE TABLE bot_accounts (
    id BIGSERIAL PRIMARY KEY,
    mode TEXT NOT NULL CHECK (mode IN ('virtual', 'manual')),
    start_cash NUMERIC(18, 2) NOT NULL CHECK (start_cash BETWEEN 100000 AND 100000000),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    closed_at TIMESTAMPTZ
);
CREATE UNIQUE INDEX bot_accounts_open ON bot_accounts (mode) WHERE closed_at IS NULL;
INSERT INTO bot_accounts (mode, start_cash) VALUES ('virtual', 100000), ('manual', 100000);

CREATE TABLE bot_runs (
    id BIGSERIAL PRIMARY KEY,
    trigger TEXT NOT NULL CHECK (trigger IN ('auto', 'manual')),
    target_day DATE NOT NULL,
    account_id BIGINT REFERENCES bot_accounts (id),
    status TEXT NOT NULL DEFAULT 'requested'
        CHECK (status IN ('requested', 'running', 'done', 'nothing', 'failed', 'cancelled')),
    stage TEXT,
    reason TEXT,
    trading_day DATE,
    requested_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ
);
CREATE UNIQUE INDEX bot_runs_one_active ON bot_runs ((TRUE)) WHERE status IN ('requested', 'running');

CREATE TABLE bot_worker (
    id SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    seen_at TIMESTAMPTZ,
    problem TEXT
);
INSERT INTO bot_worker DEFAULT VALUES;

-- state and plan are the engine's own resume data (JSON text keeps its digits and key order); screens use the NUMERIC columns.
CREATE TABLE bot_days (
    account_id BIGINT NOT NULL REFERENCES bot_accounts (id),
    day DATE NOT NULL,
    equity NUMERIC(18, 2) NOT NULL,
    cash NUMERIC(18, 2) NOT NULL,
    stock_value NUMERIC(18, 2) NOT NULL,
    kodex_value NUMERIC(18, 2) NOT NULL,
    kodex_quantity BIGINT NOT NULL,
    kodex_price NUMERIC(18, 2) NOT NULL,
    kospi NUMERIC(12, 2) NOT NULL,
    peak NUMERIC(18, 2) NOT NULL,
    invest_limit NUMERIC(8, 6),
    missed BOOLEAN NOT NULL DEFAULT FALSE,
    killed_on DATE,
    settings JSONB,
    state JSON,
    plan JSON,
    prices JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (account_id, day)
);

CREATE TABLE bot_holdings (
    account_id BIGINT NOT NULL,
    day DATE NOT NULL,
    stock_code TEXT NOT NULL,
    name TEXT NOT NULL,
    quantity BIGINT NOT NULL,
    bought_on DATE NOT NULL,
    buy_price NUMERIC(18, 2) NOT NULL,
    price NUMERIC(18, 2) NOT NULL,
    value NUMERIC(18, 2) NOT NULL,
    return_pct NUMERIC(12, 4) NOT NULL,
    weight_pct NUMERIC(8, 4) NOT NULL,
    stop_price NUMERIC(18, 2) NOT NULL,
    top_pct NUMERIC(8, 4),
    held_days INTEGER NOT NULL,
    sell_reason TEXT,
    note TEXT,
    PRIMARY KEY (account_id, day, stock_code),
    FOREIGN KEY (account_id, day) REFERENCES bot_days (account_id, day)
);

-- What to do on the next trading day. Quantities assume the open equals the last close.
CREATE TABLE bot_actions (
    id BIGSERIAL PRIMARY KEY,
    account_id BIGINT NOT NULL,
    day DATE NOT NULL,
    seq INTEGER NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('buy', 'sell', 'skip')),
    stock_code TEXT NOT NULL,
    name TEXT NOT NULL,
    quantity BIGINT,
    price NUMERIC(18, 2),
    reason TEXT NOT NULL,
    UNIQUE (account_id, day, seq),
    FOREIGN KEY (account_id, day) REFERENCES bot_days (account_id, day)
);

-- Trades the engine simulated at real opens (virtual mode only).
CREATE TABLE bot_trades (
    account_id BIGINT NOT NULL,
    day DATE NOT NULL,
    seq INTEGER NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
    stock_code TEXT NOT NULL,
    name TEXT NOT NULL,
    quantity BIGINT NOT NULL,
    price NUMERIC(18, 2) NOT NULL,
    return_pct NUMERIC(12, 4),
    reason TEXT NOT NULL,
    PRIMARY KEY (account_id, day, seq),
    FOREIGN KEY (account_id, day) REFERENCES bot_days (account_id, day)
);

-- Trades the user made and typed in (manual mode only). Removing one keeps the row with voided_at.
CREATE TABLE bot_fills (
    id BIGSERIAL PRIMARY KEY,
    account_id BIGINT NOT NULL REFERENCES bot_accounts (id),
    trade_date DATE NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
    stock_code TEXT NOT NULL,
    name TEXT NOT NULL,
    quantity BIGINT NOT NULL CHECK (quantity > 0),
    price NUMERIC(18, 2) NOT NULL CHECK (price > 0),
    fee NUMERIC(18, 2) NOT NULL DEFAULT 0 CHECK (fee >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    voided_at TIMESTAMPTZ
);
CREATE INDEX bot_fills_account ON bot_fills (account_id, trade_date, id) WHERE voided_at IS NULL;

-- Each day's score ranks, so a fill typed in late still gets the ranks of the days it was held.
CREATE TABLE bot_scores (
    day DATE PRIMARY KEY,
    ranks JSONB NOT NULL
);
