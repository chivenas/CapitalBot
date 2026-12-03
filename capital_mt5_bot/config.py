"""Configuration loader, timeframe mapping, and deterministic Magic Number utilities."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from dotenv import load_dotenv

try:
    import MetaTrader5 as mt5
except ImportError:  # Allows static inspection on non-Windows hosts
    mt5 = None  # type: ignore[assignment]


TIMEFRAME_MINUTES: Final[dict[str, int]] = {
    "M1": 1,
    "M5": 5,
    "M15": 15,
    "M30": 30,
    "H1": 60,
    "H4": 240,
    "D1": 1440,
}

TIMEFRAME_SECONDS: Final[dict[str, int]] = {
    tf: minutes * 60 for tf, minutes in TIMEFRAME_MINUTES.items()
}

SUPPORTED_TIMEFRAMES: Final[tuple[str, ...]] = tuple(TIMEFRAME_MINUTES.keys())

# Canonical symbol aliases used for deterministic magic numbers & symbol matching
SYMBOL_ALIASES: Final[dict[str, tuple[str, ...]]] = {
    "GOLD": ("GOLD", "XAUUSD"),
    "XAUUSD": ("XAUUSD", "GOLD"),
    "SILVER": ("SILVER", "XAGUSD"),
    "XAGUSD": ("XAGUSD", "SILVER"),
    "US100": ("US100", "NAS100", "USTEC"),
    "US500": ("US500", "SPX500", "US500.cash"),
    "US30": ("US30", "DJ30", "WS30"),
    "UK100": ("UK100", "FTSE100"),
    "DE40": ("DE40", "GER40", "DAX40"),
}

CANONICAL_SYMBOL_GROUP: Final[dict[str, str]] = {
    "GOLD": "XAUUSD",
    "XAUUSD": "XAUUSD",
    "SILVER": "XAGUSD",
    "XAGUSD": "XAGUSD",
}


def get_mt5_timeframe(timeframe: str) -> int:
    """Map timeframe string (M1..D1) to MetaTrader5 TIMEFRAME_* constant."""
    tf = timeframe.strip().upper()
    if tf not in TIMEFRAME_MINUTES:
        raise ValueError(
            f"Unsupported timeframe '{timeframe}'. Valid options: {', '.join(SUPPORTED_TIMEFRAMES)}"
        )
    if mt5 is None:
        # Fallback numeric values matching MT5 constants for offline testing
        fallback_map = {
            "M1": 1,
            "M5": 5,
            "M15": 15,
            "M30": 30,
            "H1": 16385,
            "H4": 16388,
            "D1": 16408,
        }
        return fallback_map[tf]

    attr_name = f"TIMEFRAME_{tf}"
    tf_val = getattr(mt5, attr_name, None)
    if tf_val is None:
        raise RuntimeError(f"MetaTrader5 package does not expose {attr_name}")
    return int(tf_val)


def normalize_canonical_symbol(symbol: str) -> str:
    """Normalize symbol casing and map equivalent broker aliases to a canonical key."""
    cleaned = symbol.strip().upper().split(".")[0]
    return CANONICAL_SYMBOL_GROUP.get(cleaned, cleaned)


def generate_magic_number(symbol: str) -> int:
    """
    Generate a deterministic, unique MT5 Magic Number per canonical symbol.

    Range: 20_000_000 .. 20_999_999 (fits cleanly within signed 32-bit MT5 integer).
    """
    canonical = normalize_canonical_symbol(symbol)
    digest = hashlib.sha256(f"CAPCOM_MT5_{canonical}".encode("utf-8")).hexdigest()
    offset = int(digest[:8], 16) % 900_000
    return 20_000_000 + offset


@dataclass(frozen=True, slots=True)
class BotConfig:
    """Validated application configuration loaded from environment variables."""

    mt5_login: int
    mt5_password: str
    mt5_server: str
    mt5_path: str
    available_symbols: tuple[str, ...]
    default_symbol: str
    default_timeframe: str
    max_spread_pips: float
    risk_per_trade_pct: float
    max_total_bot_trades: int
    max_daily_drawdown_pct: float
    news_pause_minutes_before: int
    news_pause_minutes_after: int
    trailing_atr_multiplier: float
    models_dir: Path
    cache_dir: Path

    @classmethod
    def load(cls, env_path: str | Path | None = None) -> "BotConfig":
        """Load and validate configuration from .env and process environment."""
        if env_path is not None:
            load_dotenv(dotenv_path=env_path, override=False)
        else:
            load_dotenv(override=False)

        login_raw = os.getenv("MT5_LOGIN", "").strip()
        if not login_raw.isdigit() or int(login_raw) <= 0:
            raise ValueError(
                "MT5_LOGIN must be a positive numeric MetaTrader 5 account ID in .env."
            )
        mt5_login = int(login_raw)

        mt5_password = os.getenv("MT5_PASSWORD", "").strip()
        if not mt5_password or mt5_password == "your_mt5_password_here":
            raise ValueError("MT5_PASSWORD must be configured in .env.")

        mt5_server = os.getenv("MT5_SERVER", "CapitalCom-Demo").strip()
        if not mt5_server:
            raise ValueError("MT5_SERVER cannot be empty.")

        mt5_path = os.getenv(
            "MT5_PATH", r"C:\Program Files\MetaTrader 5\terminal64.exe"
        ).strip()
        if not mt5_path:
            raise ValueError("MT5_PATH cannot be empty.")

        symbols_raw = os.getenv(
            "AVAILABLE_SYMBOLS",
            "EURUSD,GBPUSD,USDJPY,GOLD,XAUUSD,AUDUSD,USDCAD,EURJPY",
        )
        available_symbols = tuple(
            dict.fromkeys(
                s.strip().upper() for s in symbols_raw.split(",") if s.strip()
            )
        )
        if not available_symbols:
            raise ValueError("AVAILABLE_SYMBOLS must contain at least one instrument.")

        default_symbol = os.getenv("DEFAULT_SYMBOL", available_symbols[0]).strip().upper()
        if default_symbol not in available_symbols:
            available_symbols = (default_symbol, *available_symbols)

        default_timeframe = os.getenv("DEFAULT_TIMEFRAME", "M15").strip().upper()
        if default_timeframe not in SUPPORTED_TIMEFRAMES:
            raise ValueError(
                f"DEFAULT_TIMEFRAME '{default_timeframe}' invalid. "
                f"Expected one of: {', '.join(SUPPORTED_TIMEFRAMES)}"
            )

        max_spread_pips = cls._parse_positive_float("MAX_SPREAD_PIPS", "2.5")
        risk_per_trade_pct = cls._parse_positive_float("RISK_PER_TRADE_PCT", "1.0")
        if risk_per_trade_pct > 10.0:
            raise ValueError("RISK_PER_TRADE_PCT cannot exceed 10.0% for safety.")

        max_total_bot_trades = cls._parse_positive_int("MAX_TOTAL_BOT_TRADES", "4")
        max_daily_drawdown_pct = cls._parse_positive_float(
            "MAX_DAILY_DRAWDOWN_PCT", "3.0"
        )
        if max_daily_drawdown_pct > 25.0:
            raise ValueError("MAX_DAILY_DRAWDOWN_PCT cannot exceed 25.0% for safety.")

        news_before = cls._parse_non_negative_int("NEWS_PAUSE_MINUTES_BEFORE", "30")
        news_after = cls._parse_non_negative_int("NEWS_PAUSE_MINUTES_AFTER", "30")
        trailing_atr = cls._parse_positive_float("TRAILING_ATR_MULTIPLIER", "1.2")

        base_dir = Path(__file__).resolve().parent
        models_dir = base_dir / "models"
        cache_dir = base_dir / "cache"
        models_dir.mkdir(parents=True, exist_ok=True)
        cache_dir.mkdir(parents=True, exist_ok=True)

        return cls(
            mt5_login=mt5_login,
            mt5_password=mt5_password,
            mt5_server=mt5_server,
            mt5_path=mt5_path,
            available_symbols=available_symbols,
            default_symbol=default_symbol,
            default_timeframe=default_timeframe,
            max_spread_pips=max_spread_pips,
            risk_per_trade_pct=risk_per_trade_pct,
            max_total_bot_trades=max_total_bot_trades,
            max_daily_drawdown_pct=max_daily_drawdown_pct,
            news_pause_minutes_before=news_before,
            news_pause_minutes_after=news_after,
            trailing_atr_multiplier=trailing_atr,
            models_dir=models_dir,
            cache_dir=cache_dir,
        )

    @staticmethod
    def _parse_positive_float(name: str, default: str) -> float:
        raw = os.getenv(name, default).strip()
        try:
            val = float(raw)
        except ValueError as exc:
            raise ValueError(f"{name} must be a valid float, got '{raw}'.") from exc
        if val <= 0.0:
            raise ValueError(f"{name} must be > 0, got {val}.")
        return val

    @staticmethod
    def _parse_positive_int(name: str, default: str) -> int:
        raw = os.getenv(name, default).strip()
        try:
            val = int(raw)
        except ValueError as exc:
            raise ValueError(f"{name} must be a valid integer, got '{raw}'.") from exc
        if val <= 0:
            raise ValueError(f"{name} must be > 0, got {val}.")
        return val

    @staticmethod
    def _parse_non_negative_int(name: str, default: str) -> int:
        raw = os.getenv(name, default).strip()
        try:
            val = int(raw)
        except ValueError as exc:
            raise ValueError(f"{name} must be a valid integer, got '{raw}'.") from exc
        if val < 0:
            raise ValueError(f"{name} must be >= 0, got {val}.")
        return val
