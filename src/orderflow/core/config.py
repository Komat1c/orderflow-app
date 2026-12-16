"""Typed, validated application configuration.

All thresholds come from ``config/settings.yaml``. Secrets are read from environment
variables whose *names* are configured, never from the YAML file itself.
"""

from __future__ import annotations

import os
import re
from datetime import time, timedelta
from enum import Enum
from pathlib import Path
from typing import Annotated, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

from orderflow.core.models import Venue
from orderflow.core.schema import (
    BaseModel,
    Field,
    ValidationError,  # noqa: F401 - re-exported for callers
    field_validator,
    model_validator,
)

LIVE_ENV_FLAG = "ORDERFLOW_ALLOW_LIVE"
LIVE_ENV_VALUE = "yes"

_INTERVAL_RE = re.compile(r"^(\d+)([smhd])$")
_INTERVAL_UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}

Positive = Annotated[float, Field(gt=0)]
PositiveInt = Annotated[int, Field(gt=0)]


STANDARD_STRATEGY = "standard"
PROFILES_DIR = "profiles"


class _Strict(BaseModel):
    """Frozen, extra keys forbidden (see orderflow.core.schema)."""


class Mode(str, Enum):
    BACKTEST = "backtest"
    PAPER = "paper"
    LIVE = "live"


class OverflowPolicy(str, Enum):
    DROP_OLDEST = "drop_oldest"
    BLOCK = "block"


def parse_interval(text: str) -> timedelta:
    """Parse '1m', '4h', '30s', '1d' into a timedelta."""
    match = _INTERVAL_RE.match(text.strip())
    if not match:
        raise ValueError(f"invalid interval {text!r}; expected e.g. '1m', '4h'")
    amount, unit = int(match.group(1)), match.group(2)
    if amount <= 0:
        raise ValueError(f"interval must be positive: {text!r}")
    return timedelta(**{_INTERVAL_UNITS[unit]: amount})


class AppSettings(_Strict):
    mode: Mode = Mode.PAPER
    log_level: str = "INFO"
    log_json: bool = False


class SessionSettings(_Strict):
    timezone: str
    start_time: time

    @field_validator("timezone")
    @classmethod
    def _valid_tz(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"unknown IANA timezone {value!r}") from exc
        return value


class UniverseEntry(_Strict):
    venue: Venue
    symbols: list[str]

    @field_validator("symbols")
    @classmethod
    def _upper(cls, value: list[str]) -> list[str]:
        return [s.strip().upper() for s in value]


class BinanceSettings(_Strict):
    ws_base_url: str
    rest_base_url: str
    depth_snapshot_limit: PositiveInt
    depth_update_speed_ms: PositiveInt
    exchange_info_path: str
    depth_path: str


class BybitSettings(_Strict):
    ws_url: str
    orderbook_depth: PositiveInt
    ping_interval_s: Positive
    rest_base_url: str
    max_topics_per_request: PositiveInt


class ReconnectSettings(_Strict):
    initial_backoff_s: Positive
    max_backoff_s: Positive
    backoff_multiplier: Annotated[float, Field(ge=1.0)]

    @model_validator(mode="after")
    def _order(self) -> ReconnectSettings:
        if self.max_backoff_s < self.initial_backoff_s:
            raise ValueError("max_backoff_s must be >= initial_backoff_s")
        return self


class DataSettings(_Strict):
    binance_usdm: BinanceSettings
    bybit_linear: BybitSettings
    reconnect: ReconnectSettings
    http_timeout_s: Positive
    max_buffered_depth_events: PositiveInt


class BusSettings(_Strict):
    queue_size: PositiveInt
    overflow_policy: OverflowPolicy


class StorageSettings(_Strict):
    dsn_env: str
    batch_size: PositiveInt
    flush_interval_s: Positive
    book_snapshot_interval_s: Positive
    book_snapshot_levels: PositiveInt

    def dsn(self) -> str:
        value = os.environ.get(self.dsn_env)
        if not value:
            raise RuntimeError(f"environment variable {self.dsn_env} is not set")
        return value


class BarAlignment(str, Enum):
    SESSION = "session"
    UTC = "utc"


class BarSettings(_Strict):
    intervals: list[str]
    align: BarAlignment
    session_bars: bool

    @field_validator("intervals")
    @classmethod
    def _valid(cls, value: list[str]) -> list[str]:
        for item in value:
            parse_interval(item)
        return value

    def interval_deltas(self) -> list[tuple[str, timedelta]]:
        return [(label, parse_interval(label)) for label in self.intervals]


class AccountSettings(_Strict):
    paper_starting_balance: Positive
    quote_currency: str


class SizingMode(str, Enum):
    RISK_PCT = "risk_pct"  # lose risk_per_trade_pct of equity if the stop is hit
    FIXED_NOTIONAL = "fixed_notional"  # order value between fixed_notional_min/max_usd


class RiskSettings(_Strict):
    sizing: SizingMode = SizingMode.RISK_PCT
    fixed_notional_min_usd: Positive = 5.0  # order value for a setup at the strategy's min score
    fixed_notional_max_usd: Positive = 10.0  # order value for a perfect score (1.0)
    # When a coin's smallest order (one lot / exchange minimum) costs more than the maximum,
    # still place that one smallest order if it costs at most this (0 = skip such coins).
    fixed_notional_lot_cap_usd: Annotated[float, Field(ge=0)] = 0.0
    risk_per_trade_pct: Positive
    risk_per_trade_ceiling_pct: Positive
    max_daily_loss_pct: Positive
    max_open_trades: PositiveInt
    max_trades_per_day: PositiveInt
    cooldown_after_stop_minutes: Annotated[int, Field(ge=0)] = 0

    max_consecutive_losses: Annotated[int, Field(ge=0)] = 0
    post_trade_cooldown_minutes: Annotated[int, Field(ge=0)] = 0
    skip_asia_session: bool = False
    asia_start_hour_utc: Annotated[int, Field(ge=0, le=23)] = 0
    asia_end_hour_utc: Annotated[int, Field(ge=0, le=23)] = 7
    @model_validator(mode="after")
    def _ceiling(self) -> RiskSettings:
        if self.risk_per_trade_pct > self.risk_per_trade_ceiling_pct:
            raise ValueError(
                f"risk_per_trade_pct={self.risk_per_trade_pct} exceeds "
                f"risk_per_trade_ceiling_pct={self.risk_per_trade_ceiling_pct}"
            )
        if self.risk_per_trade_ceiling_pct > 100 or self.max_daily_loss_pct > 100:
            raise ValueError("percentages must be <= 100")
        if self.fixed_notional_min_usd > self.fixed_notional_max_usd:
            raise ValueError("fixed_notional_min_usd must not exceed fixed_notional_max_usd")
        return self


Fraction = Annotated[float, Field(gt=0, le=1)]


class AtrMethod(str, Enum):
    WILDER = "wilder"
    SMA = "sma"


class AtLowMode(str, Enum):
    ATR = "atr"
    TICKS = "ticks"


def _check_interval(value: str) -> str:
    parse_interval(value)
    return value


class ScannerSettings(_Strict):
    lookback_sessions: list[PositiveInt]
    atr_period_sessions: PositiveInt
    atr_method: AtrMethod
    at_low_mode: AtLowMode
    at_low_atr_fraction: Positive
    at_low_ticks: PositiveInt
    follow_through_atr_fraction: Positive
    follow_through_min_closes: PositiveInt
    intraday_interval: str
    rvol_lookback_sessions: PositiveInt
    min_rvol: Annotated[float, Field(ge=0)]

    @field_validator("lookback_sessions")
    @classmethod
    def _sorted_unique(cls, value: list[int]) -> list[int]:
        if not value or sorted(set(value)) != value:
            raise ValueError("lookback_sessions must be non-empty, ascending and unique")
        return value

    @field_validator("intraday_interval")
    @classmethod
    def _interval(cls, value: str) -> str:
        return _check_interval(value)


class ProfileSettings(_Strict):
    row_atr_fraction: Positive
    row_ticks_override: dict[str, PositiveInt]
    value_area_pct: Annotated[float, Field(gt=0, le=100)]
    tpo_period: str
    initial_balance_periods: PositiveInt
    min_tail_rows: PositiveInt
    poor_extreme_min_tpos: Annotated[int, Field(ge=2)]
    single_print_min_rows: PositiveInt

    @field_validator("tpo_period")
    @classmethod
    def _interval(cls, value: str) -> str:
        return _check_interval(value)


class DayTypeSettings(_Strict):
    nontrend_max_range_atr: Positive
    normal_max_range_ib_ratio: Annotated[float, Field(ge=1)]
    trend_min_range_ib_ratio: Annotated[float, Field(ge=1)]
    close_extreme_fraction: Annotated[float, Field(gt=0, le=0.5)]
    double_distribution_min_single_rows: PositiveInt

    @model_validator(mode="after")
    def _order(self) -> DayTypeSettings:
        if self.trend_min_range_ib_ratio <= self.normal_max_range_ib_ratio:
            raise ValueError("trend_min_range_ib_ratio must exceed normal_max_range_ib_ratio")
        return self


class OpeningSettings(_Strict):
    anchor_time: time | None
    window_minutes: PositiveInt
    bar_interval: str
    drive_min_atr: Positive
    drive_max_adverse_atr: Positive
    first_move_min_atr: Positive
    reverse_min_atr: Positive
    reference_tolerance_atr: Positive

    @field_validator("bar_interval")
    @classmethod
    def _interval(cls, value: str) -> str:
        return _check_interval(value)


class MarketStateSettings(_Strict):
    va_overlap_min: Fraction
    balance_min_fraction: Fraction


class AcceptanceSettings(_Strict):
    min_periods_closed_beyond: PositiveInt


class AmtSettings(_Strict):
    day_type: DayTypeSettings
    opening: OpeningSettings
    market_state: MarketStateSettings
    acceptance: AcceptanceSettings


class VolumeNodeSettings(_Strict):
    smoothing_rows: Annotated[int, Field(ge=1)]
    min_prominence_pct: Fraction
    hvn_min_volume_ratio: Positive
    lvn_max_volume_ratio: Positive
    edge_exclusion_rows: Annotated[int, Field(ge=0)]
    max_nodes_per_side: PositiveInt
    naked_poc_lookback_sessions: PositiveInt
    naked_poc_touch_tolerance_ticks: Annotated[int, Field(ge=0)]

    @field_validator("smoothing_rows")
    @classmethod
    def _odd(cls, value: int) -> int:
        if value % 2 == 0:
            raise ValueError("smoothing_rows must be odd (centred window)")
        return value

    @model_validator(mode="after")
    def _ratios(self) -> VolumeNodeSettings:
        if self.lvn_max_volume_ratio >= self.hvn_min_volume_ratio:
            raise ValueError("lvn_max_volume_ratio must be below hvn_min_volume_ratio")
        return self


class CvdReset(str, Enum):
    SESSION = "session"
    NONE = "none"


class FootprintSettings(_Strict):
    interval: str
    row_atr_fraction: Positive
    row_ticks_override: dict[str, PositiveInt]
    imbalance_ratio: Annotated[float, Field(gt=1)]
    min_stacked_levels: Annotated[int, Field(ge=2)]
    min_imbalance_level_volume_ratio: Annotated[float, Field(ge=0)]
    cvd_reset: CvdReset
    large_trade_multiple: Annotated[float, Field(gt=1)]
    large_trade_ewma_alpha: Fraction
    large_trade_min_notional: Annotated[float, Field(ge=0)]
    max_large_trades_kept_per_bar: PositiveInt
    divergence_lookback_bars: Annotated[int, Field(ge=3)]
    pivot_left_bars: PositiveInt
    pivot_right_bars: Annotated[int, Field(ge=0)]
    keep_bars: PositiveInt

    @field_validator("interval")
    @classmethod
    def _interval(cls, value: str) -> str:
        return _check_interval(value)

    @model_validator(mode="after")
    def _window(self) -> FootprintSettings:
        if self.keep_bars < self.divergence_lookback_bars:
            raise ValueError("keep_bars must be >= divergence_lookback_bars")
        return self


class PenetrationUnit(str, Enum):
    LEVELS = "levels"
    TICKS = "ticks"


class AbsorptionSettings(_Strict):
    min_volume_multiple: Annotated[float, Field(gt=1)]
    reference_bars: PositiveInt
    min_reference_bars: PositiveInt
    min_aggressor_share: Annotated[float, Field(gt=0.5, le=1)]
    extreme_zone_levels: PositiveInt
    penetration_unit: PenetrationUnit
    max_penetration: Annotated[int, Field(ge=0)]
    confirm_bars: PositiveInt
    lookback_bars: PositiveInt

    @model_validator(mode="after")
    def _refs(self) -> AbsorptionSettings:
        if self.min_reference_bars > self.reference_bars:
            raise ValueError("min_reference_bars must be <= reference_bars")
        return self


class IcebergSettings(_Strict):
    min_executed_multiple: Annotated[float, Field(gt=1)]
    min_refreshes: PositiveInt
    min_executed_notional: Annotated[float, Field(ge=0)]
    match_window_bars: Annotated[int, Field(ge=0)]
    max_events_kept: PositiveInt


EXHAUSTION_COMPONENTS = ("volume", "print", "divergence", "range")


class ExhaustionSettings(_Strict):
    lookback_bars: Annotated[int, Field(ge=3)]
    min_pushes: Annotated[int, Field(ge=2)]
    max_pushes: Annotated[int, Field(ge=2)]
    max_bars_since_extreme: Annotated[int, Field(ge=0)]
    volume_full_decline: Fraction
    range_full_decline: Fraction
    print_full_ratio: Annotated[float, Field(ge=0)]
    print_zero_ratio: Positive
    delta_improvement_weight: Annotated[float, Field(ge=0, le=1)]
    weights: dict[str, Annotated[float, Field(ge=0)]]

    @model_validator(mode="after")
    def _checks(self) -> ExhaustionSettings:
        if set(self.weights) != set(EXHAUSTION_COMPONENTS):
            raise ValueError(f"weights must have exactly these keys: {EXHAUSTION_COMPONENTS}")
        if sum(self.weights.values()) <= 0:
            raise ValueError("at least one exhaustion weight must be positive")
        if self.max_pushes < self.min_pushes:
            raise ValueError("max_pushes must be >= min_pushes")
        if self.print_full_ratio >= self.print_zero_ratio:
            raise ValueError("print_full_ratio must be below print_zero_ratio")
        return self


class GexSettings(_Strict):
    enabled: bool
    symbols: dict[str, str]  # perp symbol -> Deribit currency
    rest_base_url: str
    book_summary_path: str
    index_price_path: str
    refresh_minutes: PositiveInt
    max_staleness_minutes: PositiveInt
    expiry_hour_utc: Annotated[int, Field(ge=0, le=23)]
    dealer_call_sign: int
    dealer_put_sign: int
    max_days_to_expiry: PositiveInt
    min_hours_to_expiry: Annotated[float, Field(ge=0)]
    profile_range_pct: Annotated[float, Field(gt=0, lt=1)]
    profile_step_pct: Annotated[float, Field(gt=0, lt=1)]
    neutral_band_ratio: Annotated[float, Field(ge=0, lt=1)]
    top_strikes: PositiveInt

    provider: Annotated[str, Field(pattern=r"^(auto|bybit|deribit)$")] = "auto"
    bybit_rest_base_url: str = "https://api.bybit.com"
    include_sol_on_bybit: bool = True
    @model_validator(mode="after")
    def _signs(self) -> GexSettings:
        if self.dealer_call_sign not in (-1, 1) or self.dealer_put_sign not in (-1, 1):
            raise ValueError("dealer_call_sign and dealer_put_sign must be +1 or -1")
        if self.profile_step_pct >= self.profile_range_pct:
            raise ValueError("profile_step_pct must be smaller than profile_range_pct")
        return self


SCORE_COMPONENTS = (
    "failed_sweep",
    "excess",
    "absorption",
    "exhaustion",
    "divergence",
    "value_reclaim",
    "gamma",
    "invalidation",
)


class EntryMode(str, Enum):
    MARKET = "market"
    LIMIT_POST_ONLY = "limit_post_only"


# Values of orderflow.modules.amt.DayType (kept here so config stays import-free; a test
# checks they match).
DAY_TYPES = (
    "non_trend", "normal", "normal_variation", "trend", "double_distribution_trend",
    "neutral_center", "neutral_extreme",
)  # fmt: skip


class RrBasis(str, Enum):
    WEIGHTED = "weighted"  # allocation-weighted average of all targets
    FIRST = "first"  # first target only (most conservative)


class TargetSource(str, Enum):
    POC = "poc"
    VAH = "vah"
    HVN = "hvn"
    NAKED_POC = "naked_poc"
    CALL_WALL = "call_wall"


class ScoringSettings(_Strict):
    directions: list[str]
    min_score: Fraction
    min_coverage: Fraction
    min_rr: Positive
    rr_basis: RrBasis
    weights: dict[str, Annotated[float, Field(ge=0)]]
    trap_credit: Fraction
    veto_no_follow_through_sweep: bool = False
    veto_imbalance_down: bool = False
    require_deep_sweep: bool = False
    # Strategy filter: component -> minimum value (0-1); a missing or lower value is a veto.
    require_components: dict[str, Annotated[float, Field(ge=0, le=1)]] | None = None
    # Strategy filter: only lows of at least this many sessions (7 = 7-day lows only).
    require_min_window_sessions: Annotated[int, Field(ge=1)] | None = None
    # Strategy filter: trade only when today's auction so far is one of these day types
    # (amt day-type classification at the moment of the scan, e.g. [trend]).
    require_day_types: list[str] | None = None
    # Strategy filter, "wait for the turn": after today's low, a confirm_interval bar must
    # have CLOSED above the high of the confirm_interval bar that made the low.
    confirm_turn: bool = False
    confirm_interval: str = "15m"
    # Limit (post-only) entries are priced this many ticks below the last trade, so the
    # order rests on the book instead of crossing the spread (post-only would reject it).
    limit_offset_ticks: Annotated[int, Field(ge=0)] = 1
    at_low_untested_credit: Annotated[float, Field(ge=0, le=1)]
    absorption_pending_credit: Annotated[float, Field(ge=0, le=1)]
    iceberg_bonus: Annotated[float, Field(ge=0, le=1)]
    absorption_max_distance_atr: Positive
    exhaustion_partial_factor: Fraction
    responsive_credit: Annotated[float, Field(ge=0, le=1)]
    val_reclaim_bonus: Annotated[float, Field(ge=0, le=1)]
    undetermined_credit: Annotated[float, Field(ge=0, le=1)]
    gamma_credit: dict[str, Annotated[float, Field(ge=0, le=1)]]
    put_wall_near_atr: Positive
    put_wall_bonus: Annotated[float, Field(ge=0, le=1)]
    imbalance_down_penalty: Fraction
    entry: EntryMode
    stop_buffer_atr: Annotated[float, Field(ge=0)]
    min_stop_atr: Positive
    max_stop_atr: Positive
    target_sources: list[TargetSource]
    min_target_atr: Positive
    merge_targets_atr: Annotated[float, Field(ge=0)]
    max_targets: PositiveInt
    target_allocations: list[Positive]
    fee_rate_round_trip: Annotated[float, Field(ge=0, lt=0.05)]
    slippage_ticks: Annotated[int, Field(ge=0)]
    decision_log_path: str | None

    @model_validator(mode="after")
    def _checks(self) -> ScoringSettings:
        if set(self.weights) != set(SCORE_COMPONENTS):
            raise ValueError(f"scoring.weights must have exactly these keys: {SCORE_COMPONENTS}")
        if sum(self.weights.values()) <= 0:
            raise ValueError("at least one scoring weight must be positive")
        if self.require_components and not set(self.require_components) <= set(SCORE_COMPONENTS):
            raise ValueError(f"scoring.require_components keys must be among {SCORE_COMPONENTS}")
        if self.require_day_types is not None and (
            not self.require_day_types or not set(self.require_day_types) <= set(DAY_TYPES)
        ):
            raise ValueError(f"scoring.require_day_types must be a non-empty list of {DAY_TYPES}")
        parse_interval(self.confirm_interval)
        if set(self.gamma_credit) != {"positive", "neutral", "negative"}:
            raise ValueError("gamma_credit needs keys positive, neutral, negative")
        if self.directions != ["long"]:
            raise ValueError("only directions: [long] is implemented (reversal longs at lows)")
        if len(self.target_allocations) != self.max_targets:
            raise ValueError("target_allocations needs one entry per max_targets")
        if abs(sum(self.target_allocations) - 1) > 1e-9:
            raise ValueError("target_allocations must sum to 1")
        if self.min_stop_atr >= self.max_stop_atr:
            raise ValueError("min_stop_atr must be below max_stop_atr")
        return self


class OrphanAction(str, Enum):
    ALERT = "alert"
    FLATTEN = "flatten"


class DailyLossAction(str, Enum):
    BLOCK_NEW = "block_new"
    FLATTEN = "flatten"


class PaperSettings(_Strict):
    slippage_ticks: Annotated[int, Field(ge=0)]
    limit_fill_through_ticks: Annotated[int, Field(ge=0)]
    taker_fee_rate: Annotated[float, Field(ge=0, lt=0.01)]
    maker_fee_rate: Annotated[float, Field(ge=-0.01, lt=0.01)]
    partial_fill_ratio: Fraction


class BinanceTradingSettings(_Strict):
    use_testnet: bool
    rest_base_url: str
    ws_base_url: str
    testnet_rest_base_url: str
    testnet_ws_base_url: str
    api_key_env: str
    api_secret_env: str
    recv_window_ms: PositiveInt
    listen_key_keepalive_min: PositiveInt

    def credentials(self) -> tuple[str, str]:
        key, secret = os.environ.get(self.api_key_env), os.environ.get(self.api_secret_env)
        if not key or not secret:
            raise RuntimeError(f"set {self.api_key_env} and {self.api_secret_env}")
        return key, secret


class BybitTradingSettings(_Strict):
    use_testnet: bool
    use_demo_trading: bool = False
    rest_base_url: str
    testnet_rest_base_url: str
    private_ws_url: str
    testnet_private_ws_url: str
    api_key_env: str
    api_secret_env: str
    recv_window_ms: PositiveInt
    ping_interval_s: Positive
    trigger_by: Annotated[str, Field(pattern=r"^(MarkPrice|LastPrice|IndexPrice)$")]

    def credentials(self) -> tuple[str, str]:
        key, secret = os.environ.get(self.api_key_env), os.environ.get(self.api_secret_env)
        if not key or not secret:
            raise RuntimeError(f"set {self.api_key_env} and {self.api_secret_env}")
        return key, secret


class ExecutionSettings(_Strict):
    client_id_prefix: Annotated[str, Field(pattern=r"^[A-Za-z0-9]{1,6}$")]
    entry_timeout_s: Positive
    reconcile_interval_s: Positive
    move_stop_to_breakeven_after_targets: Annotated[int, Field(ge=0)]
    breakeven_offset_ticks: Annotated[int, Field(ge=0)]
    stop_working_type: Annotated[str, Field(pattern=r"^(MARK_PRICE|CONTRACT_PRICE)$")]
    stop_price_protect: bool
    orphan_position_action: OrphanAction
    kill_switch_flatten: bool
    daily_loss_action: DailyLossAction
    max_leverage: Positive
    store_path: str
    paper: PaperSettings
    binance: BinanceTradingSettings
    bybit: BybitTradingSettings


class NewsSettings(_Strict):
    calendar_path: str | None
    default_before_minutes: Annotated[int, Field(ge=0)]
    default_after_minutes: Annotated[int, Field(ge=0)]


class Feed(str, Enum):
    BINANCE = "binance"
    SYNTHETIC = "synthetic"  # offline demo: generated trades, no network


class ScreenerSettings(_Strict):
    enabled: bool
    refresh_minutes: PositiveInt
    min_turnover_24h: Annotated[float, Field(ge=0)]
    max_symbols_screened: PositiveInt
    deep_slots: Annotated[int, Field(ge=0, le=30)]
    shortlist_max_distance_atr: Positive
    drop_after_minutes: Annotated[int, Field(ge=0)]
    request_concurrency: Annotated[int, Field(ge=1, le=20)]
    quote_coin: str
    # Bybit also lists TradFi perpetuals (stocks, ETFs, commodities, FX) as USDT contracts.
    # The order-flow logic, sessions and cost model assume crypto, so only crypto contracts
    # (empty symbolType) are traded, and none whose taker fee is above the cap.
    crypto_only: bool = True
    max_taker_fee_rate: Annotated[float, Field(gt=0)] = 0.001


class RuntimeSettings(_Strict):
    venue: Venue
    feed: Feed
    api_host: str
    api_port: Annotated[int, Field(ge=1024, le=65535)]
    api_token_env: str
    warmup_days: Annotated[int, Field(ge=2, le=60)]
    min_live_minutes: Annotated[int, Field(ge=0)]
    require_approval: bool
    approval_timeout_s: Positive
    max_entry_drift_atr: Positive
    tick_interval_s: Positive
    synthetic_speed: Positive
    synthetic_history_days: Annotated[int, Field(ge=2, le=60)]
    events_kept: PositiveInt
    strategy: str = STANDARD_STRATEGY  # or the name of a file in config/profiles
    account_history_days: Annotated[int, Field(ge=1, le=365)] = 30
    account_history_refresh_s: Positive = 120.0
    account_match_window_s: Positive = 120.0
    candle_cache_path: str = "data/candles.sqlite"
    fast_start_from_cache: bool = False
    arena_enabled: bool = True
    multi_strategy_live: bool = True
    # False = this strategy may trade paper, demo and testnet accounts but never real money
    # (strategy profiles set it; a real-money account only takes tested strategies)
    live_eligible: bool = True
    arena_strategies: list[str] | None = None
    arena_starting_balance: Positive = 10000.0


class RecordingSettings(BaseModel):
    """Record order-book icebergs and options GEX for future backtests (runtime.recorder)."""

    enabled: bool = True
    dir: str = "recordings"
    upload: bool = True  # upload complete days to GitHub (needs Contents: read and write)
    branch: str = "recordings"
    upload_interval_s: Positive = 3600.0
    keep_days: Annotated[int, Field(ge=1)] = 14  # local copies kept after upload


class DiagnosticsSettings(BaseModel):
    """Error log and exportable diagnostics (orderflow.runtime.diagnostics)."""

    file_level: str = "INFO"  # what goes to the rotating log file
    log_file_mb: Positive = 2.0
    log_files_kept: Annotated[int, Field(ge=1, le=20)] = 3
    recent_errors_kept: Annotated[int, Field(ge=10)] = 300
    export_days: Annotated[int, Field(ge=1, le=365)] = 30
    exports_kept: Annotated[int, Field(ge=1, le=50)] = 5
    upload_branch: str = "diagnostics"  # GitHub branch for uploaded exports


class GitHubSettings(BaseModel):
    """Real-data backtests run on GitHub (see orderflow.runtime.github_backtest)."""

    api_url: str = "https://api.github.com"
    api_version: str = "2022-11-28"
    default_repo: str = ""
    workflow: str = "backtest.yml"
    search_workflow: str = "search.yml"  # strategy search (orderflow.search)
    search_dataset: str = "setups-v1"  # release holding the recorded setups
    ref: str = "main"
    reports_dir: str = "reports"
    timeout_s: Positive = 20.0
    default_days: Annotated[int, Field(ge=1)] = 60
    max_days: Annotated[int, Field(ge=1)] = 366
    max_symbols: Annotated[int, Field(ge=1)] = 6
    runs_listed: Annotated[int, Field(ge=1, le=100)] = 8
    reports_listed: Annotated[int, Field(ge=1, le=100)] = 20


class AlertSettings(_Strict):
    telegram_token_env: str
    telegram_chat_id_env: str
    events: list[str]
    min_interval_s: Annotated[float, Field(ge=0)]


class WalkForwardMode(str, Enum):
    ANCHORED = "anchored"  # train on everything before the test fold
    ROLLING = "rolling"  # train on the previous fold only


class DataSource(str, Enum):
    BINANCE = "binance"  # Binance USD-M aggTrades (data.binance.vision)
    BYBIT = "bybit"  # Bybit USDT perpetual trades (public.bybit.com), the bot's exchange


class BacktestSettings(_Strict):
    data_dir: str
    data_url: str
    compression_ms: Annotated[int, Field(ge=0, le=60_000)]
    study_min_score: Annotated[float, Field(ge=0, le=1)]
    study_min_rr: Annotated[float, Field(ge=0)]
    folds: Annotated[int, Field(ge=2, le=20)]
    walk_forward: WalkForwardMode
    grid_min_score: list[Annotated[float, Field(ge=0, le=1)]]
    grid_min_rr: list[Annotated[float, Field(ge=0)]]
    min_trades_per_fold: PositiveInt
    min_trades_for_verdict: PositiveInt
    bootstrap_samples: Annotated[int, Field(ge=100)]
    seed: int
    embargo_minutes: Annotated[int, Field(ge=0)] = 60
    cost_stress_multiplier: Annotated[float, Field(ge=1.0, le=5.0)] = 2.0
    auto_gate_min_pf: Annotated[float, Field(ge=0.0)] = 1.0
    # Research: test SHORTS at highs by replaying mirrored data (price -> M - price, buyers
    # <-> sellers) through the unchanged long-side analysis. M = multiplier x first price,
    # rounded to the tick; it must stay above every price in the data (raise it for strong
    # uptrends). Fees are charged on the real price.
    mirror_short: bool = False
    mirror_multiplier: Annotated[float, Field(gt=1.0)] = 2.0
    # Icebergs and GEX recorded by the app (the 'recordings' branch, see runtime.recorder).
    recordings_dir: str = "data/recordings"
    # Where the trades come from (the command line's --source overrides this).
    data_source: DataSource = DataSource.BINANCE
    bybit_data_dir: str = "data/bybit"
    bybit_data_url: str = "https://public.bybit.com/trading"
    # Long runs are replayed in chunks of this many days (in parallel where possible); each
    # chunk keeps replaying up to chunk_exit_days past its end so open trades can close.
    chunk_days: Annotated[int, Field(ge=7)] = 183
    chunk_exit_days: Annotated[int, Field(ge=1, le=30)] = 5
    # Strategy search recordings (--record-dir): price path resolution in seconds.
    record_bar_seconds: Annotated[int, Field(ge=1, le=300)] = 15

    @model_validator(mode="after")
    def _grid(self) -> BacktestSettings:
        if not self.grid_min_score or not self.grid_min_rr:
            raise ValueError("walk-forward grids must not be empty")
        if (
            min(self.grid_min_score) < self.study_min_score
            or min(self.grid_min_rr) < self.study_min_rr
        ):
            raise ValueError(
                "grid values must be >= the study floor (study_min_score / study_min_rr)"
            )
        return self


class Settings(_Strict):
    app: AppSettings
    session: SessionSettings
    universe: list[UniverseEntry]
    data: DataSettings
    bus: BusSettings
    storage: StorageSettings
    bars: BarSettings
    account: AccountSettings
    risk: RiskSettings
    scanner: ScannerSettings
    profile: ProfileSettings
    amt: AmtSettings
    volume_nodes: VolumeNodeSettings
    footprint: FootprintSettings
    absorption: AbsorptionSettings
    iceberg: IcebergSettings
    exhaustion: ExhaustionSettings
    gex: GexSettings
    scoring: ScoringSettings
    execution: ExecutionSettings
    news: NewsSettings
    runtime: RuntimeSettings
    screener: ScreenerSettings
    backtest: BacktestSettings
    alerts: AlertSettings
    github: GitHubSettings = GitHubSettings()
    diagnostics: DiagnosticsSettings = DiagnosticsSettings()
    recording: RecordingSettings = RecordingSettings()

    @model_validator(mode="after")
    def _bars_available(self) -> Settings:
        needed = {
            "scanner.intraday_interval": self.scanner.intraday_interval,
            "profile.tpo_period": self.profile.tpo_period,
            "amt.opening.bar_interval": self.amt.opening.bar_interval,
        }
        for name, label in needed.items():
            if label not in self.bars.intervals:
                raise ValueError(f"{name}={label!r} must also be listed in bars.intervals")
        need = max(
            self.scanner.atr_period_sessions + 1,
            max(self.scanner.lookback_sessions) + 2,
        )
        if self.runtime.warmup_days < need:
            raise ValueError(
                f"runtime.warmup_days must be >= {need} (ATR and lookbacks need history)"
            )
        return self

    @model_validator(mode="after")
    def _live_guard(self) -> Settings:
        if self.app.mode is Mode.LIVE and os.environ.get(LIVE_ENV_FLAG) != LIVE_ENV_VALUE:
            raise ValueError(
                f"mode=live requires environment variable {LIVE_ENV_FLAG}={LIVE_ENV_VALUE}"
            )
        return self

    def symbols_for(self, venue: Venue) -> list[str]:
        return [s for entry in self.universe if entry.venue is venue for s in entry.symbols]


def deep_merge(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    """Overlay wins; nested mappings are merged key by key."""
    out = dict(base)
    for k, v in overlay.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _yaml_mapping(p: Path) -> dict[str, Any]:
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise TypeError(f"{p}: top level must be a mapping")
    return data


def profile_names(config_dir: str | Path) -> list[str]:
    """Strategies available in ``config_dir/profiles`` (plus the standard one)."""
    d = Path(config_dir) / PROFILES_DIR
    return (
        [STANDARD_STRATEGY] + sorted(p.stem for p in d.glob("*.yaml"))
        if d.is_dir()
        else [STANDARD_STRATEGY]
    )


def load_settings(
    path: str | Path, overrides: str | Path | None = None, *, apply_strategy: bool = True
) -> Settings:
    """Load settings.yaml, optionally overlaid by a second YAML file (the phone app writes
    the user's choices, e.g. mode or symbols, to an overrides file).

    Layering: settings.yaml < strategy profile < overrides. The profile is the one named by
    ``runtime.strategy`` (from either file), read from ``config/profiles/<name>.yaml``.
    ``apply_strategy=False`` skips the profile: the clean base that every strategy in the
    arena and the multi-strategy backtests is built from (else "standard" would silently
    inherit the lead strategy's rules).
    """
    path = Path(path)
    raw = _yaml_mapping(path)
    extra = _yaml_mapping(Path(overrides)) if overrides and Path(overrides).exists() else {}
    merged = deep_merge(raw, extra)
    strategy = (merged.get("runtime") or {}).get("strategy", STANDARD_STRATEGY)
    if apply_strategy and strategy != STANDARD_STRATEGY:
        if not isinstance(strategy, str) or not strategy.replace("_", "").isalnum():
            raise ValueError(f"runtime.strategy: invalid name {strategy!r}")
        profile = path.parent / PROFILES_DIR / f"{strategy}.yaml"
        if not profile.exists():
            raise ValueError(f"runtime.strategy: no profile {profile}")
        merged = deep_merge(deep_merge(raw, _yaml_mapping(profile)), extra)
    return Settings.model_validate(merged)
