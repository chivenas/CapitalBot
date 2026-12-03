"""Application entrypoint for the Capital.com MT5 Multi-Window Quant Trading Workstation."""

from __future__ import annotations

import sys
import tkinter as tk
from tkinter import messagebox

from config import BotConfig
from gui_app import TradingAppManager
from model import StrategyModelManager
from mt5_connector import MT5Connector
from news_filter import NewsFilter


def _show_fatal_error(title: str, message: str) -> None:
    try:
        err_root = tk.Tk()
        err_root.withdraw()
        messagebox.showerror(title, message, parent=err_root)
        err_root.destroy()
    except Exception:
        print(f"{title}: {message}", file=sys.stderr)


def main() -> int:
    try:
        config = BotConfig.load()
    except Exception as exc:
        _show_fatal_error(
            "Configuration Error",
            f"Failed to load .env configuration:\n\n{exc}\n\n"
            "Copy .env.example to .env and fill in your Capital.com MT5 credentials.",
        )
        return 1

    mt5_conn = MT5Connector(config)
    try:
        acct = mt5_conn.connect()
        print(
            f"Connected to {acct.server} | Account #{acct.login} ({acct.account_mode_label}) "
            f"| Equity: {acct.equity:.2f} {acct.currency} | AlgoTrading: {acct.algo_trading_enabled}"
        )
    except Exception as exc:
        _show_fatal_error(
            "MT5 Connection Error",
            f"Could not connect to Capital.com MetaTrader 5 terminal:\n\n{exc}",
        )
        return 1

    news_filter = NewsFilter(
        pause_before_minutes=config.news_pause_minutes_before,
        pause_after_minutes=config.news_pause_minutes_after,
        cache_dir=config.cache_dir,
    )
    # Warm up economic calendar cache in background or on startup
    news_filter.refresh_if_needed(force=False)

    model_mgr = StrategyModelManager(models_dir=config.models_dir)

    app_mgr = TradingAppManager(
        config=config,
        mt5_conn=mt5_conn,
        news_filter=news_filter,
        model_mgr=model_mgr,
    )

    try:
        app_mgr.run()
    finally:
        app_mgr.shutdown_all()
        mt5_conn.shutdown()
        print("All trading workers stopped and MT5 connection closed cleanly.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
