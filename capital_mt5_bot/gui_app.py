"""Multi-window Tkinter desktop workstation GUI (one dedicated pair per window)."""

from __future__ import annotations

import queue
import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk
from typing import Final

from config import (
    BotConfig,
    SUPPORTED_TIMEFRAMES,
    normalize_canonical_symbol,
)
from model import StrategyModelManager
from mt5_connector import AccountSnapshot, MT5Connector
from news_filter import NewsFilter
from risk_and_execution import RiskAndExecutionManager
from trading_worker import TradingWorker, WorkerState


UI_POLL_INTERVAL_MS: Final[int] = 250

# Clean institutional dark slate palette
BG_ROOT: Final[str] = "#0F172A"
BG_SURFACE: Final[str] = "#1E293B"
BG_INPUT: Final[str] = "#334155"
FG_PRIMARY: Final[str] = "#F8FAFC"
FG_MUTED: Final[str] = "#94A3B8"
BORDER_COLOR: Final[str] = "#334155"

COLOR_GREEN: Final[str] = "#16A34A"
COLOR_GREEN_HOVER: Final[str] = "#15803D"
COLOR_RED: Final[str] = "#DC2626"
COLOR_RED_HOVER: Final[str] = "#B91C1C"
COLOR_BLUE: Final[str] = "#2563EB"
COLOR_BLUE_HOVER: Final[str] = "#1D4ED8"
COLOR_AMBER: Final[str] = "#D97706"


class EndTradingDialog(tk.Toplevel):
    """Explicit confirmation dialog for 'END TRADING FOR THE DAY'."""

    def __init__(self, parent: tk.Misc, symbol: str, has_open_trades: bool) -> None:
        super().__init__(parent)
        self.title(f"End Trading For The Day - {symbol}")
        self.configure(bg=BG_SURFACE)
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()

        self.choice: str | None = None  # "close_and_stop" | "keep_and_stop" | None

        container = tk.Frame(self, bg=BG_SURFACE, padx=20, pady=18)
        container.pack(fill="both", expand=True)

        tk.Label(
            container,
            text=f"Stop automated trading on {symbol}?",
            bg=BG_SURFACE,
            fg=FG_PRIMARY,
            font=("Segoe UI", 12, "bold"),
            anchor="w",
        ).pack(fill="x", pady=(0, 6))

        detail = (
            "Choose whether to immediately close open positions owned by this window "
            "or halt new entries while keeping existing Stop-Loss / Take-Profit orders."
            if has_open_trades
            else "No open positions are currently held by this window. Confirm halting new entries for the day."
        )
        tk.Label(
            container,
            text=detail,
            bg=BG_SURFACE,
            fg=FG_MUTED,
            font=("Segoe UI", 9),
            wraplength=420,
            justify="left",
            anchor="w",
        ).pack(fill="x", pady=(0, 16))

        btn_row = tk.Frame(container, bg=BG_SURFACE)
        btn_row.pack(fill="x")

        tk.Button(
            btn_row,
            text="Close Open Trade on This Pair & Stop",
            command=lambda: self._select("close_and_stop"),
            bg=COLOR_RED,
            fg=FG_PRIMARY,
            activebackground=COLOR_RED_HOVER,
            activeforeground=FG_PRIMARY,
            relief="flat",
            padx=12,
            pady=8,
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
        ).pack(fill="x", pady=(0, 8))

        tk.Button(
            btn_row,
            text="Stop New Trades Only & Keep SL/TP",
            command=lambda: self._select("keep_and_stop"),
            bg=COLOR_AMBER,
            fg=FG_PRIMARY,
            activebackground="#B45309",
            activeforeground=FG_PRIMARY,
            relief="flat",
            padx=12,
            pady=8,
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
        ).pack(fill="x", pady=(0, 8))

        tk.Button(
            btn_row,
            text="Cancel",
            command=lambda: self._select(None),
            bg=BG_INPUT,
            fg=FG_PRIMARY,
            activebackground="#475569",
            activeforeground=FG_PRIMARY,
            relief="flat",
            padx=12,
            pady=6,
            font=("Segoe UI", 9),
            cursor="hand2",
        ).pack(fill="x")

        self.protocol("WM_DELETE_WINDOW", lambda: self._select(None))
        self.update_idletasks()
        # Center over parent window
        px = parent.winfo_rootx() + max(0, (parent.winfo_width() - self.winfo_width()) // 2)
        py = parent.winfo_rooty() + max(0, (parent.winfo_height() - self.winfo_height()) // 2)
        self.geometry(f"+{px}+{py}")
        self.wait_window(self)

    def _select(self, choice: str | None) -> None:
        self.choice = choice
        self.destroy()


class TradingWindow(tk.Toplevel):
    """Independent Tkinter workstation window dedicated to a single trading symbol."""

    def __init__(
        self,
        manager: "TradingAppManager",
        window_id: int,
        initial_symbol: str,
        initial_timeframe: str,
        account_snapshot: AccountSnapshot,
    ) -> None:
        super().__init__(manager.root)
        self._manager = manager
        self._window_id = window_id
        self._config = manager.config
        self._closing = False

        self.title(f"Capital.com MT5 Bot — Window #{window_id} [{initial_symbol}]")
        self.geometry("920x640")
        self.minsize(780, 540)
        self.configure(bg=BG_ROOT)

        self._worker = TradingWorker(
            window_id=window_id,
            symbol=initial_symbol,
            timeframe=initial_timeframe,
            config=manager.config,
            mt5_conn=manager.mt5_conn,
            news_filter=manager.news_filter,
            model_mgr=manager.model_mgr,
            risk_exec=manager.risk_exec,
        )

        self._symbol_var = tk.StringVar(value=initial_symbol)
        self._timeframe_var = tk.StringVar(value=initial_timeframe)

        self._build_ui(account_snapshot)
        self.protocol("WM_DELETE_WINDOW", self._on_close_requested)
        self.after(UI_POLL_INTERVAL_MS, self._poll_ui)

    @property
    def worker(self) -> TradingWorker:
        return self._worker

    def _build_ui(self, acct: AccountSnapshot) -> None:
        # 1. Top Bar: Symbol Dropdown, Timeframe Dropdown, + New Window, DEMO/LIVE badge
        top_bar = tk.Frame(self, bg=BG_SURFACE, padx=16, pady=12, highlightthickness=1, highlightbackground=BORDER_COLOR)
        top_bar.pack(fill="x", padx=14, pady=(14, 8))

        tk.Label(
            top_bar,
            text="Instrument:",
            bg=BG_SURFACE,
            fg=FG_MUTED,
            font=("Segoe UI", 9, "bold"),
        ).pack(side="left", padx=(0, 6))

        self._symbol_combo = ttk.Combobox(
            top_bar,
            textvariable=self._symbol_var,
            values=list(self._config.available_symbols),
            state="readonly",
            width=12,
            font=("Consolas", 10, "bold"),
        )
        self._symbol_combo.pack(side="left", padx=(0, 14))
        self._symbol_combo.bind("<<ComboboxSelected>>", self._on_config_changed)

        tk.Label(
            top_bar,
            text="Timeframe:",
            bg=BG_SURFACE,
            fg=FG_MUTED,
            font=("Segoe UI", 9, "bold"),
        ).pack(side="left", padx=(0, 6))

        self._tf_combo = ttk.Combobox(
            top_bar,
            textvariable=self._timeframe_var,
            values=list(SUPPORTED_TIMEFRAMES),
            state="readonly",
            width=6,
            font=("Consolas", 10, "bold"),
        )
        self._tf_combo.pack(side="left", padx=(0, 16))
        self._tf_combo.bind("<<ComboboxSelected>>", self._on_config_changed)

        tk.Button(
            top_bar,
            text="+ New Trading Window",
            command=self._manager.spawn_new_window,
            bg=BG_INPUT,
            fg=FG_PRIMARY,
            activebackground="#475569",
            activeforeground=FG_PRIMARY,
            relief="flat",
            padx=12,
            pady=5,
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
        ).pack(side="left")

        # Right-side Account Mode Badge (DEMO / LIVE)
        badge_color = COLOR_GREEN if acct.is_demo else COLOR_RED
        badge_text = f" {acct.account_mode_label} ACCOUNT | #{acct.login} "
        self._mode_badge = tk.Label(
            top_bar,
            text=badge_text,
            bg=badge_color,
            fg=FG_PRIMARY,
            font=("Consolas", 9, "bold"),
            padx=10,
            pady=4,
        )
        self._mode_badge.pack(side="right")

        # 2. Status Banner & Live Telemetry Grid
        status_frame = tk.Frame(self, bg=BG_SURFACE, padx=16, pady=12, highlightthickness=1, highlightbackground=BORDER_COLOR)
        status_frame.pack(fill="x", padx=14, pady=6)

        banner_row = tk.Frame(status_frame, bg=BG_SURFACE)
        banner_row.pack(fill="x", pady=(0, 10))

        self._status_banner = tk.Label(
            banner_row,
            text=WorkerState.STOPPED.value,
            bg=BG_INPUT,
            fg=FG_PRIMARY,
            font=("Segoe UI", 11, "bold"),
            padx=14,
            pady=6,
        )
        self._status_banner.pack(side="left")

        self._magic_label = tk.Label(
            banner_row,
            text=f"Magic: {self._worker.magic_number} | Max Risk/Trade: {self._config.risk_per_trade_pct:.1f}%",
            bg=BG_SURFACE,
            fg=FG_MUTED,
            font=("Consolas", 9),
        )
        self._magic_label.pack(side="right")

        # 4-Column Telemetry Strip
        metrics_row = tk.Frame(status_frame, bg=BG_SURFACE)
        metrics_row.pack(fill="x")
        for col in range(4):
            metrics_row.columnconfigure(col, weight=1)

        self._spread_lbl = self._create_metric_cell(metrics_row, 0, "LIVE SPREAD", "-- pips")
        self._news_lbl = self._create_metric_cell(metrics_row, 1, "ECONOMIC NEWS", "Checking...")
        self._pnl_lbl = self._create_metric_cell(metrics_row, 2, "WINDOW P&L", "0.00 USD")
        self._dd_lbl = self._create_metric_cell(
            metrics_row,
            3,
            f"DAILY DD (MAX {self._config.max_daily_drawdown_pct:.1f}%)",
            "0.00%",
        )

        # Last signal readout
        self._signal_lbl = tk.Label(
            status_frame,
            text="Last Signal: Waiting for closed bar...",
            bg=BG_SURFACE,
            fg=FG_MUTED,
            font=("Consolas", 9),
            anchor="w",
        )
        self._signal_lbl.pack(fill="x", pady=(10, 0))

        # 3. Action Controls Row
        action_bar = tk.Frame(self, bg=BG_ROOT)
        action_bar.pack(fill="x", padx=14, pady=8)

        self._start_btn = tk.Button(
            action_bar,
            text="START TRADING",
            command=self._on_start_clicked,
            bg=COLOR_GREEN,
            fg=FG_PRIMARY,
            activebackground=COLOR_GREEN_HOVER,
            activeforeground=FG_PRIMARY,
            relief="flat",
            padx=18,
            pady=9,
            font=("Segoe UI", 10, "bold"),
            cursor="hand2",
        )
        self._start_btn.pack(side="left", padx=(0, 10))

        self._stop_btn = tk.Button(
            action_bar,
            text="END TRADING FOR THE DAY",
            command=self._on_end_for_day_clicked,
            bg=COLOR_RED,
            fg=FG_PRIMARY,
            activebackground=COLOR_RED_HOVER,
            activeforeground=FG_PRIMARY,
            relief="flat",
            padx=18,
            pady=9,
            font=("Segoe UI", 10, "bold"),
            cursor="hand2",
        )
        self._stop_btn.pack(side="left", padx=(0, 10))

        self._retrain_btn = tk.Button(
            action_bar,
            text="Retrain Model Now",
            command=self._on_retrain_clicked,
            bg=COLOR_BLUE,
            fg=FG_PRIMARY,
            activebackground=COLOR_BLUE_HOVER,
            activeforeground=FG_PRIMARY,
            relief="flat",
            padx=16,
            pady=9,
            font=("Segoe UI", 10, "bold"),
            cursor="hand2",
        )
        self._retrain_btn.pack(side="right")

        # 4. Window-Specific Scrolling Log Console
        log_container = tk.Frame(
            self,
            bg=BG_SURFACE,
            padx=10,
            pady=10,
            highlightthickness=1,
            highlightbackground=BORDER_COLOR,
        )
        log_container.pack(fill="both", expand=True, padx=14, pady=(2, 14))

        tk.Label(
            log_container,
            text="Execution & Model Log",
            bg=BG_SURFACE,
            fg=FG_MUTED,
            font=("Segoe UI", 9, "bold"),
            anchor="w",
        ).pack(fill="x", pady=(0, 6))

        self._log_text = scrolledtext.ScrolledText(
            log_container,
            wrap="word",
            bg="#0B1120",
            fg="#E2E8F0",
            insertbackground=FG_PRIMARY,
            font=("Consolas", 9),
            relief="flat",
            state="disabled",
            height=14,
        )
        self._log_text.pack(fill="both", expand=True)

    @staticmethod
    def _create_metric_cell(
        parent: tk.Frame, col: int, label_text: str, value_text: str
    ) -> tk.Label:
        cell = tk.Frame(parent, bg="#0B1120", padx=10, pady=8)
        cell.grid(row=0, column=col, sticky="ew", padx=(0 if col == 0 else 6, 0))
        tk.Label(
            cell,
            text=label_text,
            bg="#0B1120",
            fg=FG_MUTED,
            font=("Segoe UI", 8, "bold"),
            anchor="w",
        ).pack(fill="x")
        val_lbl = tk.Label(
            cell,
            text=value_text,
            bg="#0B1120",
            fg=FG_PRIMARY,
            font=("Consolas", 10, "bold"),
            anchor="w",
        )
        val_lbl.pack(fill="x", pady=(2, 0))
        return val_lbl

    def _on_config_changed(self, _event: tk.Event | None = None) -> None:
        new_sym = self._symbol_var.get().strip().upper()
        new_tf = self._timeframe_var.get().strip().upper()

        # Warn if another window is already actively trading this canonical symbol
        conflict_win = self._manager.find_active_window_for_symbol(
            new_sym, exclude_window=self
        )
        if conflict_win is not None:
            messagebox.showwarning(
                "Duplicate Symbol Active",
                f"Window #{conflict_win._window_id} is already actively trading {new_sym}.\n"
                "Please choose a different instrument or stop the other window first.",
                parent=self,
            )
            self._symbol_var.set(self._worker.symbol)
            self._timeframe_var.set(self._worker.timeframe)
            return

        if self._worker.update_config(new_sym, new_tf):
            self.title(f"Capital.com MT5 Bot — Window #{self._window_id} [{new_sym}]")
            self._magic_label.config(
                text=f"Magic: {self._worker.magic_number} | Max Risk/Trade: {self._config.risk_per_trade_pct:.1f}%"
            )

    def _on_start_clicked(self) -> None:
        sym = self._symbol_var.get().strip().upper()
        conflict_win = self._manager.find_active_window_for_symbol(sym, exclude_window=self)
        if conflict_win is not None:
            messagebox.showwarning(
                "Duplicate Symbol Active",
                f"Window #{conflict_win._window_id} is already trading {sym}.\n"
                "Two windows cannot simultaneously trade the exact same instrument.",
                parent=self,
            )
            return

        if not self._worker.get_telemetry().is_demo:
            proceed = messagebox.askyesno(
                "LIVE Account Confirmation",
                f"You are connected to a LIVE Capital.com MT5 account.\n"
                f"Start automated live trading on {sym} ({self._timeframe_var.get()})?",
                parent=self,
            )
            if not proceed:
                return

        self._worker.start()

    def _on_end_for_day_clicked(self) -> None:
        tel = self._worker.get_telemetry()
        dialog = EndTradingDialog(
            parent=self,
            symbol=tel.symbol,
            has_open_trades=tel.open_position_count > 0,
        )
        if dialog.choice == "close_and_stop":
            self._worker.end_for_day(close_trades=True)
        elif dialog.choice == "keep_and_stop":
            self._worker.end_for_day(close_trades=False)

    def _on_retrain_clicked(self) -> None:
        self._worker.retrain_now()

    def _poll_ui(self) -> None:
        if self._closing:
            return

        # 1. Drain log lines
        lines: list[str] = []
        while not self._worker.log_queue.empty():
            try:
                lines.append(self._worker.log_queue.get_nowait())
            except queue.Empty:
                break

        if lines:
            self._log_text.configure(state="normal")
            for line in lines:
                self._log_text.insert("end", line + "\n")
            self._log_text.see("end")
            self._log_text.configure(state="disabled")

        # 2. Update telemetry & control locks
        tel = self._worker.get_telemetry()
        is_stopped = tel.state == WorkerState.STOPPED

        combo_state = "readonly" if is_stopped else "disabled"
        if str(self._symbol_combo.cget("state")) != combo_state:
            self._symbol_combo.configure(state=combo_state)
        if str(self._tf_combo.cget("state")) != combo_state:
            self._tf_combo.configure(state=combo_state)

        self._start_btn.configure(state="normal" if is_stopped else "disabled")
        self._retrain_btn.configure(
            state="disabled" if tel.state == WorkerState.TRAINING else "normal"
        )

        if tel.state == WorkerState.ACTIVE:
            banner_bg = COLOR_GREEN
        elif tel.state == WorkerState.TRAINING:
            banner_bg = COLOR_BLUE
        else:
            banner_bg = BG_INPUT
        self._status_banner.configure(text=tel.state.value, bg=banner_bg)

        if tel.spread_pips is None:
            self._spread_lbl.configure(text="-- pips", fg=FG_MUTED)
        else:
            spread_bad = tel.spread_pips > self._config.max_spread_pips
            self._spread_lbl.configure(
                text=f"{tel.spread_pips:.2f} pips (max {self._config.max_spread_pips:.1f})",
                fg=COLOR_RED if spread_bad else FG_PRIMARY,
            )

        self._news_lbl.configure(
            text=tel.news_status[:42] + ("..." if len(tel.news_status) > 42 else ""),
            fg=COLOR_AMBER if tel.news_blackout else FG_PRIMARY,
        )

        if tel.open_position_count > 0:
            pnl_color = COLOR_GREEN if tel.open_pnl >= 0 else COLOR_RED
            self._pnl_lbl.configure(
                text=f"{tel.open_pnl:+.2f} {tel.account_currency} ({tel.open_position_count} open)",
                fg=pnl_color,
            )
        else:
            self._pnl_lbl.configure(text=f"0.00 {tel.account_currency} (Flat)", fg=FG_MUTED)

        dd_hit = tel.daily_drawdown_pct >= self._config.max_daily_drawdown_pct
        self._dd_lbl.configure(
            text=f"{tel.daily_drawdown_pct:.2f}%",
            fg=COLOR_RED if dd_hit else FG_PRIMARY,
        )

        algo_warn = "" if tel.algo_trading_enabled else "  [WARNING: MT5 Algo Trading OFF]"
        self._signal_lbl.configure(
            text=f"Last Signal: {tel.last_signal_text}{algo_warn}",
            fg=COLOR_RED if algo_warn else FG_MUTED,
        )

        self.after(UI_POLL_INTERVAL_MS, self._poll_ui)

    def _on_close_requested(self) -> None:
        tel = self._worker.get_telemetry()
        if tel.state != WorkerState.STOPPED or tel.open_position_count > 0:
            confirm = messagebox.askyesno(
                "Close Trading Window",
                f"Window #{self._window_id} ({tel.symbol}) is active or holds open trades.\n"
                "Stop this window's worker thread and close the window?\n"
                "(Open MT5 positions will remain protected by their server SL/TP.)",
                parent=self,
            )
            if not confirm:
                return

        self._closing = True
        self._worker.shutdown()
        self._manager.unregister_window(self)
        self.destroy()


class TradingAppManager:
    """Coordinates multiple independent TradingWindow instances over one shared MT5 IPC."""

    def __init__(
        self,
        config: BotConfig,
        mt5_conn: MT5Connector,
        news_filter: NewsFilter,
        model_mgr: StrategyModelManager,
    ) -> None:
        self.config = config
        self.mt5_conn = mt5_conn
        self.news_filter = news_filter
        self.model_mgr = model_mgr
        self.risk_exec = RiskAndExecutionManager(
            config=config,
            mt5_conn=mt5_conn,
            news_filter=news_filter,
            bot_magics_provider=self.get_active_magics,
        )

        self.root = tk.Tk()
        self.root.withdraw()  # Hidden root owns event loop so windows close independently
        self._configure_ttk_styles()

        self._windows: list[TradingWindow] = []
        self._next_window_id = 1

    @staticmethod
    def _configure_ttk_styles() -> None:
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "TCombobox",
            fieldbackground=BG_INPUT,
            background=BG_INPUT,
            foreground=FG_PRIMARY,
            arrowcolor=FG_PRIMARY,
            borderwidth=0,
        )

    def get_active_magics(self) -> set[int]:
        return {w.worker.magic_number for w in self._windows}

    def find_active_window_for_symbol(
        self, symbol: str, exclude_window: TradingWindow | None = None
    ) -> TradingWindow | None:
        target_canon = normalize_canonical_symbol(symbol)
        for win in self._windows:
            if win is exclude_window:
                continue
            if (
                normalize_canonical_symbol(win.worker.symbol) == target_canon
                and win.worker.state != WorkerState.STOPPED
            ):
                return win
        return None

    def spawn_new_window(self) -> TradingWindow:
        """Open a new independent TradingWindow, preferring an unused instrument."""
        used_canon = {normalize_canonical_symbol(w.worker.symbol) for w in self._windows}
        chosen_symbol = self.config.default_symbol
        if normalize_canonical_symbol(chosen_symbol) in used_canon:
            for candidate in self.config.available_symbols:
                if normalize_canonical_symbol(candidate) not in used_canon:
                    chosen_symbol = candidate
                    break

        acct = self.mt5_conn.get_account_snapshot()
        win = TradingWindow(
            manager=self,
            window_id=self._next_window_id,
            initial_symbol=chosen_symbol,
            initial_timeframe=self.config.default_timeframe,
            account_snapshot=acct,
        )
        self._next_window_id += 1
        self._windows.append(win)
        return win

    def unregister_window(self, window: TradingWindow) -> None:
        if window in self._windows:
            self._windows.remove(window)
        if not self._windows:
            self.root.quit()

    def run(self) -> None:
        acct = self.mt5_conn.get_account_snapshot()
        if not acct.is_demo:
            messagebox.showwarning(
                "LIVE Capital.com Account Detected",
                f"Connected to LIVE account #{acct.login} on {acct.server}.\n"
                "Proceed carefully—automated orders will execute with real capital.",
                parent=self.root,
            )
        if not acct.algo_trading_enabled:
            messagebox.showwarning(
                "Algo Trading Disabled in MT5",
                "MetaTrader 5 'Algo Trading' is currently turned OFF.\n"
                "Click the 'Algo Trading' button in the MT5 toolbar before starting trades.",
                parent=self.root,
            )

        self.spawn_new_window()
        self.root.mainloop()

    def shutdown_all(self) -> None:
        for win in list(self._windows):
            win.worker.shutdown()
        self._windows.clear()
