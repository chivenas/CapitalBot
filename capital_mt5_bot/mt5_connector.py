"""Thread-safe Capital.com MetaTrader 5 IPC connector and symbol utility layer."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import pandas as pd

from config import BotConfig, SYMBOL_ALIASES, get_mt5_timeframe

try:
    import MetaTrader5 as mt5
except ImportError as exc:
    mt5 = None  # type: ignore[assignment]
    _MT5_IMPORT_ERROR = exc
else:
    _MT5_IMPORT_ERROR = None


@dataclass(frozen=True, slots=True)
class AccountSnapshot:
    """Thread-safe snapshot of MT5 account & terminal state."""

    login: int
    server: str
    currency: str
    balance: float
    equity: float
    margin_free: float
    is_demo: bool
    account_mode_label: str
    algo_trading_enabled: bool


@dataclass(frozen=True, slots=True)
class SymbolSpec:
    """Broker symbol metadata and pip-scaling parameters."""

    requested_symbol: str
    broker_symbol: str
    digits: int
    point: float
    pip_size: float
    trade_tick_size: float
    trade_tick_value: float
    trade_tick_value_loss: float
    volume_min: float
    volume_max: float
    volume_step: float
    stops_level_points: int
    filling_mode: int


class MT5Connector:
    """
    Thread-safe wrapper around the official MetaTrader5 Python package.

    All MT5 IPC calls are serialized via `threading.RLock()` so multiple Tkinter
    trading windows can concurrently query bars, inspect positions, and send orders.
    """

    def __init__(self, config: BotConfig) -> None:
        self._config = config
        self._lock = threading.RLock()
        self._connected = False
        self._resolved_symbol_cache: dict[str, str] = {}
        self._day_start_equity: float | None = None
        self._day_start_date_utc = datetime.now(timezone.utc).date()

    @property
    def lock(self) -> threading.RLock:
        return self._lock

    def connect(self) -> AccountSnapshot:
        """Initialize the MT5 desktop terminal IPC connection and verify account."""
        if mt5 is None:
            raise RuntimeError(
                "MetaTrader5 package is required on Windows 64-bit Python 3.12. "
                f"Import error: {_MT5_IMPORT_ERROR}"
            )

        with self._lock:
            initialized = mt5.initialize(
                path=self._config.mt5_path,
                login=self._config.mt5_login,
                password=self._config.mt5_password,
                server=self._config.mt5_server,
                timeout=15_000,
            )
            if not initialized:
                err_code, err_msg = mt5.last_error()
                raise ConnectionError(
                    f"MT5 initialize() failed ({err_code}): {err_msg}. "
                    "Ensure Capital.com MT5 terminal is installed and accessible."
                )

            acct = mt5.account_info()
            if acct is None:
                # Attempt explicit login if terminal opened on a different account
                logged_in = mt5.login(
                    login=self._config.mt5_login,
                    password=self._config.mt5_password,
                    server=self._config.mt5_server,
                )
                if not logged_in:
                    err_code, err_msg = mt5.last_error()
                    raise ConnectionError(
                        f"MT5 login() failed ({err_code}): {err_msg}."
                    )
                acct = mt5.account_info()

            if acct is None:
                raise ConnectionError("Unable to retrieve MT5 account_info() after login.")

            self._connected = True
            self._day_start_equity = float(acct.equity)
            self._day_start_date_utc = datetime.now(timezone.utc).date()
            return self.get_account_snapshot()

    def shutdown(self) -> None:
        """Cleanly close the MetaTrader5 IPC connection."""
        with self._lock:
            if mt5 is not None and self._connected:
                mt5.shutdown()
            self._connected = False

    def get_account_snapshot(self) -> AccountSnapshot:
        """Fetch current account balance, equity, mode (DEMO/LIVE), and Algo Trading status."""
        with self._lock:
            self._ensure_connected()
            acct = mt5.account_info()
            term = mt5.terminal_info()
            if acct is None or term is None:
                err_code, err_msg = mt5.last_error()
                raise RuntimeError(f"Failed to read MT5 account/terminal info: {err_code} {err_msg}")

            demo_mode = getattr(mt5, "ACCOUNT_TRADE_MODE_DEMO", 0)
            is_demo = int(acct.trade_mode) == int(demo_mode)
            mode_label = "DEMO" if is_demo else "LIVE"

            return AccountSnapshot(
                login=int(acct.login),
                server=str(acct.server),
                currency=str(acct.currency),
                balance=float(acct.balance),
                equity=float(acct.equity),
                margin_free=float(acct.margin_free),
                is_demo=is_demo,
                account_mode_label=mode_label,
                algo_trading_enabled=bool(term.trade_allowed),
            )

    def resolve_symbol(self, requested_symbol: str) -> str:
        """
        Discover and activate the exact Capital.com MT5 Market Watch symbol name.

        Supports direct match, broker suffixes (e.g. EURUSD.c / EURUSD_SB), and
        alias resolution (e.g. GOLD <-> XAUUSD).
        """
        key = requested_symbol.strip().upper()
        with self._lock:
            self._ensure_connected()
            if key in self._resolved_symbol_cache:
                cached = self._resolved_symbol_cache[key]
                mt5.symbol_select(cached, True)
                return cached

            all_symbols = mt5.symbols_get()
            if not all_symbols:
                raise RuntimeError("mt5.symbols_get() returned no symbols.")

            names = [s.name for s in all_symbols]
            upper_to_actual = {name.upper(): name for name in names}

            candidates: list[str] = [key]
            if key in SYMBOL_ALIASES:
                for alias in SYMBOL_ALIASES[key]:
                    if alias not in candidates:
                        candidates.append(alias)

            resolved: str | None = None
            # 1. Exact match (including aliases)
            for cand in candidates:
                if cand in upper_to_actual:
                    resolved = upper_to_actual[cand]
                    break

            # 2. Prefix / suffix match (e.g., EURUSD.pro, GOLD.cash)
            if resolved is None:
                for cand in candidates:
                    matches = [
                        actual
                        for up, actual in upper_to_actual.items()
                        if up.startswith(cand)
                    ]
                    if matches:
                        matches.sort(key=len)
                        resolved = matches[0]
                        break

            if resolved is None:
                raise ValueError(
                    f"Instrument '{requested_symbol}' (or aliases {candidates}) was not found "
                    "in Capital.com MT5 Market Watch."
                )

            if not mt5.symbol_select(resolved, True):
                err_code, err_msg = mt5.last_error()
                raise RuntimeError(
                    f"Failed to activate symbol '{resolved}' in Market Watch ({err_code}): {err_msg}"
                )

            self._resolved_symbol_cache[key] = resolved
            return resolved

    def get_symbol_spec(self, requested_symbol: str) -> SymbolSpec:
        """Retrieve SymbolSpec with accurate pip sizing across FX, JPY, Metals, and Indices."""
        with self._lock:
            broker_symbol = self.resolve_symbol(requested_symbol)
            info = mt5.symbol_info(broker_symbol)
            if info is None:
                raise RuntimeError(f"mt5.symbol_info('{broker_symbol}') returned None.")

            digits = int(info.digits)
            point = float(info.point)
            pip_size = self._compute_pip_size(broker_symbol, digits, point)

            tick_val = float(info.trade_tick_value)
            tick_val_loss = float(getattr(info, "trade_tick_value_loss", tick_val) or tick_val)

            return SymbolSpec(
                requested_symbol=requested_symbol.strip().upper(),
                broker_symbol=broker_symbol,
                digits=digits,
                point=point,
                pip_size=pip_size,
                trade_tick_size=float(info.trade_tick_size),
                trade_tick_value=tick_val,
                trade_tick_value_loss=tick_val_loss,
                volume_min=float(info.volume_min),
                volume_max=float(info.volume_max),
                volume_step=float(info.volume_step),
                stops_level_points=int(getattr(info, "trade_stops_level", 0) or 0),
                filling_mode=int(getattr(info, "filling_mode", 0) or 0),
            )

    @staticmethod
    def _compute_pip_size(broker_symbol: str, digits: int, point: float) -> float:
        """
        Determine 1 pip in price units for Capital.com instruments:
        - 5-digit FX: 0.0001 (10 * point)
        - 3-digit JPY FX: 0.01 (10 * point)
        - Gold (GOLD / XAUUSD): 0.10 per pip regardless of 2 or 3 decimal places
        - Indices (US100 / US500 / DE40 / UK100): 1.0 index point (or point * 10 if 2-digit)
        """
        upper = broker_symbol.upper()
        if "XAU" in upper or "GOLD" in upper:
            return 0.10 if point <= 0.01 else point
        if "XAG" in upper or "SILVER" in upper:
            return 0.01 if point <= 0.001 else point
        if any(idx in upper for idx in ("US100", "NAS100", "USTEC", "US500", "US30", "UK100", "DE40", "GER40", "JP225")):
            return 1.0 if point < 1.0 else point
        if digits in (3, 5):
            return point * 10.0
        return point

    def get_tick_and_spread_pips(
        self, requested_symbol: str
    ) -> tuple[float, float, float, SymbolSpec]:
        """Return (bid, ask, spread_in_pips, SymbolSpec) under lock."""
        with self._lock:
            spec = self.get_symbol_spec(requested_symbol)
            tick = mt5.symbol_info_tick(spec.broker_symbol)
            if tick is None:
                raise RuntimeError(f"No live tick available for '{spec.broker_symbol}'.")
            bid = float(tick.bid)
            ask = float(tick.ask)
            spread_pips = max(0.0, (ask - bid) / spec.pip_size) if spec.pip_size > 0 else 0.0
            return bid, ask, spread_pips, spec

    def fetch_ohlcv(
        self, requested_symbol: str, timeframe: str, count: int = 3000
    ) -> pd.DataFrame:
        """
        Fetch recent OHLCV bars from MT5, sorted ascending with UTC DatetimeIndex.
        """
        tf_const = get_mt5_timeframe(timeframe)
        with self._lock:
            broker_symbol = self.resolve_symbol(requested_symbol)
            rates = mt5.copy_rates_from_pos(broker_symbol, tf_const, 0, count)
            if rates is None or len(rates) == 0:
                err_code, err_msg = mt5.last_error()
                raise RuntimeError(
                    f"copy_rates_from_pos failed for {broker_symbol} {timeframe} "
                    f"({err_code}): {err_msg}"
                )

        df = pd.DataFrame(rates)
        df["time"] = pd.to_datetime(df["time"], unit="s", utc=True)
        df = df.set_index("time").sort_index()
        df = df[~df.index.duplicated(keep="last")]
        for col in ("open", "high", "low", "close"):
            df[col] = df[col].astype(float)
        return df

    def get_positions(
        self, symbol: str | None = None, magic_number: int | None = None
    ) -> list[Any]:
        """Fetch open MT5 positions, optionally filtered by symbol and magic number."""
        with self._lock:
            self._ensure_connected()
            if symbol is not None:
                broker_symbol = self.resolve_symbol(symbol)
                raw = mt5.positions_get(symbol=broker_symbol)
            else:
                raw = mt5.positions_get()
            positions = list(raw) if raw else []
            if magic_number is not None:
                positions = [p for p in positions if int(p.magic) == int(magic_number)]
            return positions

    def get_daily_drawdown_pct(self) -> tuple[float, float]:
        """
        Calculate account-wide daily drawdown % and net daily P&L in account currency.

        Uses realized closed deals since 00:00 UTC plus current open floating profit
        relative to start-of-day equity (balance - realized_today if started mid-day).
        """
        with self._lock:
            self._ensure_connected()
            now_utc = datetime.now(timezone.utc)
            today_start = datetime(
                now_utc.year, now_utc.month, now_utc.day, tzinfo=timezone.utc
            )
            acct = mt5.account_info()
            if acct is None:
                return 0.0, 0.0

            deals = mt5.history_deals_get(today_start, now_utc)
            realized_today = 0.0
            if deals:
                entry_out = getattr(mt5, "DEAL_ENTRY_OUT", 1)
                entry_inout = getattr(mt5, "DEAL_ENTRY_INOUT", 2)
                for d in deals:
                    if int(d.entry) in (int(entry_out), int(entry_inout)):
                        realized_today += (
                            float(d.profit) + float(d.swap) + float(d.commission)
                        )

            floating_pnl = float(acct.equity) - float(acct.balance)
            net_daily_pnl = realized_today + floating_pnl

            if self._day_start_date_utc != now_utc.date():
                self._day_start_date_utc = now_utc.date()
                self._day_start_equity = max(float(acct.balance) - realized_today, 1.0)
            elif self._day_start_equity is None:
                self._day_start_equity = max(float(acct.balance) - realized_today, 1.0)

            base_equity = max(float(self._day_start_equity), float(acct.balance) - realized_today, 1.0)
            drawdown_pct = max(0.0, (-net_daily_pnl / base_equity) * 100.0)
            return drawdown_pct, net_daily_pnl

    def calc_margin(self, order_type: int, broker_symbol: str, volume: float, price: float) -> float | None:
        """Compute required margin via MT5 under lock."""
        with self._lock:
            self._ensure_connected()
            margin = mt5.order_calc_margin(order_type, broker_symbol, volume, price)
            return float(margin) if margin is not None else None

    def send_order(self, request: dict[str, Any]) -> Any:
        """Send an MT5 trade request under thread lock."""
        with self._lock:
            self._ensure_connected()
            return mt5.order_send(request)

    def _ensure_connected(self) -> None:
        if mt5 is None:
            raise RuntimeError("MetaTrader5 package is unavailable.")
        if not self._connected:
            raise ConnectionError("MT5Connector is not connected. Call connect() first.")
