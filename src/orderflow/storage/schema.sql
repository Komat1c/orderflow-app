-- TimescaleDB schema for orderflow-app (phase 1: market data).
-- Signals, orders, fills and positions tables are added with modules 8-9.
-- Prices use NUMERIC for exactness. If ingest volume grows, switch hot tables to
-- BIGINT ticks (price / tick_size) to make storage and compression cheaper.

CREATE EXTENSION IF NOT EXISTS timescaledb;

CREATE TABLE IF NOT EXISTS instruments (
    instrument_key      TEXT PRIMARY KEY,         -- e.g. binance_usdm:BTCUSDT
    venue               TEXT NOT NULL,
    symbol              TEXT NOT NULL,
    asset_class         TEXT NOT NULL,
    tick_size           NUMERIC NOT NULL,
    lot_size            NUMERIC NOT NULL,
    min_notional        NUMERIC NOT NULL,
    contract_multiplier NUMERIC NOT NULL DEFAULT 1,
    has_liquid_options  BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS trades (
    ts              TIMESTAMPTZ NOT NULL,
    instrument_key  TEXT NOT NULL,
    trade_id        TEXT NOT NULL,
    price           NUMERIC NOT NULL,
    size            NUMERIC NOT NULL,
    aggressor       CHAR(1) NOT NULL CHECK (aggressor IN ('B', 'S')),
    recv_ts         TIMESTAMPTZ
);
SELECT create_hypertable('trades', 'ts', chunk_time_interval => INTERVAL '1 day',
                         if_not_exists => TRUE);
CREATE UNIQUE INDEX IF NOT EXISTS trades_uniq ON trades (instrument_key, trade_id, ts);
CREATE INDEX IF NOT EXISTS trades_key_ts ON trades (instrument_key, ts DESC);

-- Periodic top-N book snapshots (not every diff): enough for absorption/iceberg
-- studies without storing the full firehose.
CREATE TABLE IF NOT EXISTS book_snapshots (
    ts              TIMESTAMPTZ NOT NULL,
    instrument_key  TEXT NOT NULL,
    bid_prices      NUMERIC[] NOT NULL,
    bid_sizes       NUMERIC[] NOT NULL,
    ask_prices      NUMERIC[] NOT NULL,
    ask_sizes       NUMERIC[] NOT NULL,
    update_id       BIGINT NOT NULL
);
SELECT create_hypertable('book_snapshots', 'ts', chunk_time_interval => INTERVAL '1 day',
                         if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS book_key_ts ON book_snapshots (instrument_key, ts DESC);

CREATE TABLE IF NOT EXISTS bars (
    start_ts        TIMESTAMPTZ NOT NULL,
    end_ts          TIMESTAMPTZ NOT NULL,
    instrument_key  TEXT NOT NULL,
    interval        TEXT NOT NULL,
    open            NUMERIC NOT NULL,
    high            NUMERIC NOT NULL,
    low             NUMERIC NOT NULL,
    close           NUMERIC NOT NULL,
    volume          NUMERIC NOT NULL,
    buy_volume      NUMERIC NOT NULL,
    sell_volume     NUMERIC NOT NULL,
    trade_count     INTEGER NOT NULL,
    PRIMARY KEY (instrument_key, interval, start_ts)
);
SELECT create_hypertable('bars', 'start_ts', chunk_time_interval => INTERVAL '30 days',
                         if_not_exists => TRUE);

-- Compress raw data older than 7 days (tune per disk budget).
ALTER TABLE trades SET (timescaledb.compress, timescaledb.compress_segmentby = 'instrument_key');
SELECT add_compression_policy('trades', INTERVAL '7 days', if_not_exists => TRUE);
ALTER TABLE book_snapshots SET (timescaledb.compress,
                                timescaledb.compress_segmentby = 'instrument_key');
SELECT add_compression_policy('book_snapshots', INTERVAL '7 days', if_not_exists => TRUE);
