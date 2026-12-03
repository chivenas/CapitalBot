"""Per-window background trading worker thread managing ML inference, orders, and trailing stops."""

from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Final

import pandas as pd

from config import BotConfig, TIMEFRAME_SECONDS, generate_magic_number
from features import compute_features
from model import CLASS_BUY, CLASS_SELL, StrategyModelManager, TrainedModelBundle
from mt5_connector import MT5Connector
from news_filter import NewsFilter
from risk_and_execution import RiskAndExecutionManager


TRAILING_CHECK_INTERVAL_SEC: Final[float] = 12.0
IDLE_TELEMETRY_INTERVAL_SEC: Final[float] = 10.0


class WorkerState(str, Enum):
    STOPPED = "STOPPED / ENDED FOR DAY"
    TRAINING = "TRAINING MODEL..."
    ACTIVE = "ACTIVE - TRADING"


@dataclass(frozen=True, slots=True)
class WorkerTelemetry:
    """Thread-safe snapshot polled by the Tkinter window."""

    state: WorkerState
    symbol: str
    timeframe: str
    magic_number: int
    spread_pips: float | None
    news_blackout: bool
    news_status: str
    open_position_count: int
    open_pnl: float
    account_currency: str
    daily_drawdown_pct: float
    last_signal_text: str
    is_demo: bool
    algo_trading_enabled: bool


class TradingWorker:
    """
    Isolated background thread dedicated to a single TradingWindow (one symbol/timeframe).
    """

    def __init__(
        self,
        window_id: int,
        symbol: str,
        timeframe: str,
        config: BotConfig,
        mt5_conn: MT5Connector,
        news_filter: NewsFilter,
        model_mgr: StrategyModelManager,
        risk_exec: RiskAndExecutionManager,
    ) -> None:
        self._window_id = window_id
        self._symbol = symbol.strip().upper()
        self._timeframe = timeframe.strip().upper()
        self._magic_number = generate_magic_number(self._symbol)

        self._config = config
        self._mt5 = mt5_conn
        self._news = news_filter
        self._model_mgr = model_mgr
        self._risk_exec = risk_exec

        self._state_lock = threading.RLock()
        self._state = WorkerState.STOPPED
        self._active_bundle: TrainedModelBundle | None = None
        self._last_processed_bar_time: datetime | None = None
        self._last_signal_text = "No signals yet"

        self._telemetry = WorkerTelemetry(
            state=WorkerState.STOPPED,
            symbol=self._symbol,
            timeframe=self._timeframe,
            magic_number=self._magic_number,
            spread_pips=None,
            news_blackout=False,
            news_status="Checking...",
            open_position_count=0,
            open_pnl=0.0,
            account_currency="USD",
            daily_drawdown_pct=0.0,
            last_signal_text=self._last_signal_text,
            is_demo=True,
            algo_trading_enabled=True,
        )

        self.log_queue: queue.Queue[str] = queue.Queue(maxsize=1000)
        self._cmd_queue: queue.Queue[tuple[str, dict[str, object]]] = queue.Queue()
        self._wake_event = threading.Event()
        self._stop_event = threading.Event()

        self._thread = threading.Thread(
            target=self._run_loop,
            name=f"Worker-Win{window_id}-{self._symbol}",
            daemon=True,
        )
        self._thread.start()
        self.log(
            f"Initialized window worker for {self._symbol} ({self._timeframe}) "
            f"| Magic={self._magic_number}."
        )

    @property
    def symbol(self) -> str:
        with self._state_lock:
            return self._symbol

    @property
    def timeframe(self) -> str:
        with self._state_lock:
            return self._timeframe

    @property
    def magic_number(self) -> int:
        with self._state_lock:
            return self._magic_number

    @property
    def state(self) -> WorkerState:
        with self._state_lock:
            return self._state

    def get_telemetry(self) -> WorkerTelemetry:
        with self._state_lock:
            return self._telemetry

    def log(self, message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{stamp}] {message}"
        try:
            self.log_queue.put_nowait(line)
        except queue.Full:
            try:
                self.log_queue.get_nowait()
                self.log_queue.put_nowait(line)
            except queue.Empty:
                pass

    def update_config(self, symbol: str, timeframe: str) -> bool:
        """Update symbol/timeframe when stopped. Returns False if currently busy."""
        with self._state_lock:
            if self._state != WorkerState.STOPPED:
                return False
            new_sym = symbol.strip().upper()
            new_tf = timeframe.strip().upper()
            if new_sym == self._symbol and new_tf == self._timeframe:
                return True

            self._symbol = new_sym
            self._timeframe = new_tf
            self._magic_number = generate_magic_number(new_sym)
            self._active_bundle = None
            self._last_processed_bar_time = None
            self._last_signal_text = "Configuration updated"

        self.log(
            f"Switched instrument to {new_sym} ({new_tf}) | Magic={self._magic_number}."
        )
        self._wake_event.set()
        return True

    def start(self) -> None:
        """Train/load model and begin automated scanning and trailing management."""
        with self._state_lock:
            if self._state in (WorkerState.ACTIVE, WorkerState.TRAINING):
                self.log("Trading or model training is already in progress.")
                return
            self._state = WorkerState.TRAINING
        self._cmd_queue.put(("start_trading", {}))
        self._wake_event.set()

    def retrain_now(self) -> None:
        """Trigger background retraining and walk-forward validation without freezing UI."""
        with self._state_lock:
            resume_active = self._state == WorkerState.ACTIVE
            if self._state == WorkerState.TRAINING:
                self.log("Model training is already running.")
                return
            self._state = WorkerState.TRAINING
        self._cmd_queue.put(("retrain_model", {"resume_active": resume_active}))
        self._wake_event.set()

    def end_for_day(self, close_trades: bool) -> None:
        """Halt new entries immediately and optionally close this window's open positions."""
        with self._state_lock:
            self._state = WorkerState.STOPPED
        self._cmd_queue.put(("end_for_day", {"close_trades": close_trades}))
        self._wake_event.set()

    def shutdown(self) -> None:
        """Terminate worker thread cleanly."""
        with self._state_lock:
            self._state = WorkerState.STOPPED
        self._stop_event.set()
        self._wake_event.set()
        if self._thread.is_alive():
            self._thread.join(timeout=4.0)

    def _run_loop(self) -> None:
        last_trailing_check = 0.0
        last_telemetry_check = 0.0

        while not self._stop_event.is_set():
            self._drain_commands()

            now_mono = time.monotonic()
            current_state = self.state

            # Refresh live telemetry periodically
            telemetry_interval = (
                TRAILING_CHECK_INTERVAL_SEC
                if current_state == WorkerState.ACTIVE
                else IDLE_TELEMETRY_INTERVAL_SEC
            )
            if now_mono - last_telemetry_check >= telemetry_interval:
                self._refresh_telemetry()
                last_telemetry_check = now_mono

            if current_state == WorkerState.ACTIVE:
                if now_mono - last_trailing_check >= TRAILING_CHECK_INTERVAL_SEC:
                    self._active_cycle()
                    last_trailing_check = now_mono

            self._wake_event.wait(timeout=1.0)
            self._wake_event.clear()

    def _drain_commands(self) -> None:
        while not self._cmd_queue.empty():
            try:
                cmd, payload = self._cmd_queue.get_nowait()
            except queue.Empty:
                break

            if cmd == "start_trading":
                self._handle_start_trading()
            elif cmd == "retrain_model":
                resume = bool(payload.get("resume_active", False))
                self._handle_retrain(resume_active=resume)
            elif cmd == "end_for_day":
                close_trades = bool(payload.get("close_trades", False))
                self._handle_end_for_day(close_trades=close_trades)

    def _handle_start_trading(self) -> None:
        sym = self.symbol
        tf = self.timeframe
        self.log(f"Preparing model for {sym} {tf}...")
        try:
            ohlcv = self._mt5.fetch_ohlcv(sym, tf, count=3000)
            bundle = self._model_mgr.load_or_train(sym, tf, ohlcv, force_retrain=False)
            with self._state_lock:
                self._active_bundle = bundle
                self._last_processed_bar_time = None
                self._state = WorkerState.ACTIVE

            self.log(f"Model ready ({bundle.trained_at_utc.strftime('%Y-%m-%d %H:%M UTC')}).")
            self.log(bundle.metrics.format_summary())
            self.log(f"Automated trading ACTIVE on {sym} {tf} (Magic {self.magic_number}).")
            self._refresh_telemetry()
            self._active_cycle(ohlcv_prefetched=ohlcv)
        except Exception as exc:
            with self._state_lock:
                self._state = WorkerState.STOPPED
            self.log(f"ERROR starting trading on {sym} {tf}: {exc}")
            self._refresh_telemetry()

    def _handle_retrain(self, resume_active: bool) -> None:
        sym = self.symbol
        tf = self.timeframe
        self.log(f"Retraining LightGBM + Walk-Forward validation for {sym} {tf}...")
        try:
            ohlcv = self._mt5.fetch_ohlcv(sym, tf, count=3500)
            bundle = self._model_mgr.train_and_save(sym, tf, ohlcv)
            with self._state_lock:
                self._active_bundle = bundle
                self._state = WorkerState.ACTIVE if resume_active else WorkerState.STOPPED
            self.log("Retraining complete. Validation summary:")
            self.log(bundle.metrics.format_summary())
        except Exception as exc:
            with self._state_lock:
                self._state = WorkerState.ACTIVE if resume_active else WorkerState.STOPPED
            self.log(f"ERROR during retraining ({sym} {tf}): {exc}")
        self._refresh_telemetry()

    def _handle_end_for_day(self, close_trades: bool) -> None:
        sym = self.symbol
        magic = self.magic_number
        if close_trades:
            self.log(f"END TRADING FOR THE DAY: Closing positions for {sym} (Magic {magic})...")
            try:
                reports = self._risk_exec.close_window_positions(magic, sym)
                for rep in reports:
                    self.log(rep.message)
            except Exception as exc:
                self.log(f"ERROR closing positions on {sym}: {exc}")
        else:
            self.log(
                f"END TRADING FOR THE DAY: New entries halted on {sym}; "
                "existing positions kept with active SL/TP."
            )
        self._refresh_telemetry()

    def _active_cycle(self, ohlcv_prefetched: pd.DataFrame | None = None) -> None:
        """
        1. Run ATR trailing stop / breakeven checks on open positions owned by this window.
        2. If a new closed bar has arrived for (symbol, timeframe), run LightGBM inference
           and evaluate risk gates for order entry.
        """
        sym = self.symbol
        tf = self.timeframe
        magic = self.magic_number

        try:
            df = (
                ohlcv_prefetched
                if ohlcv_prefetched is not None
                else self._mt5.fetch_ohlcv(sym, tf, count=500)
            )
            if len(df) < 80:
                return

            closed_df = df.iloc[:-1]
            feat_df = compute_features(closed_df)
            if feat_df.empty:
                return

            latest_atr = float(feat_df["atr_14"].iloc[-1])
            latest_closed_bar_time = feat_df.index[-1].to_pydatetime()
            if latest_closed_bar_time.tzinfo is None:
                latest_closed_bar_time = latest_closed_bar_time.replace(tzinfo=timezone.utc)

            # 1. Manage trailing stops / breakeven for open positions owned by this window
            trail_logs = self._risk_exec.manage_window_positions(
                magic_number=magic,
                symbol=sym,
                atr=latest_atr,
            )
            for msg in trail_logs:
                self.log(msg)

            # 2. Check if we already processed this closed candle
            with self._state_lock:
                already_done = (
                    self._last_processed_bar_time is not None
                    and latest_closed_bar_time <= self._last_processed_bar_time
                )
                bundle = self._active_bundle

            if already_done or bundle is None:
                return

            # Run ML prediction on the new closed candle
            pred = self._model_mgr.predict_latest_closed(bundle, df)
            with self._state_lock:
                self._last_processed_bar_time = latest_closed_bar_time

            sig_label = {0: "HOLD", 1: "BUY", 2: "SELL"}.get(pred.signal, "HOLD")
            sig_summary = (
                f"{sig_label} (P_buy={pred.prob_buy:.2f}, P_sell={pred.prob_sell:.2f}, "
                f"P_hold={pred.prob_hold:.2f}) @ {latest_closed_bar_time.strftime('%H:%M UTC')}"
            )
            with self._state_lock:
                self._last_signal_text = sig_summary

            self.log(
                f"Bar closed {sym} {tf} [{latest_closed_bar_time.strftime('%Y-%m-%d %H:%M UTC')}] -> {sig_summary}"
            )

            if pred.signal in (CLASS_BUY, CLASS_SELL):
                is_active = self.state == WorkerState.ACTIVE
                report = self._risk_exec.execute_signal(
                    symbol=sym,
                    magic_number=magic,
                    signal=pred.signal,
                    atr=pred.atr,
                    is_window_active=is_active,
                )
                self.log(report.message)

        except Exception as exc:
            self.log(f"Active cycle error ({sym} {tf}): {exc}")

    def _refresh_telemetry(self) -> None:
        sym = self.symbol
        tf = self.timeframe
        magic = self.magic_number

        spread_pips: float | None = None
        news_blackout = False
        news_status = "Unknown"
        open_count = 0
        open_pnl = 0.0
        currency = "USD"
        dd_pct = 0.0
        is_demo = True
        algo_enabled = True

        try:
            acct = self._mt5.get_account_snapshot()
            currency = acct.currency
            is_demo = acct.is_demo
            algo_enabled = acct.algo_trading_enabled
        except Exception:
            pass

        try:
            _, _, spread_pips, spec = self._mt5.get_tick_and_spread_pips(sym)
            positions = self._mt5.get_positions(symbol=spec.broker_symbol, magic_number=magic)
            open_count = len(positions)
            open_pnl = sum(float(p.profit) + float(p.swap) for p in positions)
        except Exception:
            pass

        try:
            news_blackout, news_status = self._news.is_news_blackout(sym)
        except Exception:
            pass

        try:
            dd_pct, _ = self._mt5.get_daily_drawdown_pct()
        except Exception:
            pass

        with self._state_lock:
            self._telemetry = WorkerTelemetry(
                state=self._state,
                symbol=sym,
                timeframe=tf,
                magic_number=magic,
                spread_pips=spread_pips,
                news_blackout=news_blackout,
                news_status=news_status,
                open_position_count=open_count,
                open_pnl=open_pnl,
                account_currency=currency,
                daily_drawdown_pct=dd_pct,
                last_signal_text=self._last_signal_text,
                is_demo=is_demo,
                algo_trading_enabled=algo_enabled,
            )

    def get_bar_interval_seconds(self) -> int:
        return TIMEFRAME_SECONDS.get(self.timeframe, 900)
