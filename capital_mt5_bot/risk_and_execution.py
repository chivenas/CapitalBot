"""Isolated per-window risk sizing, safety gates, execution, and ATR trailing manager."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Callable

from config import BotConfig
from model import CLASS_BUY, CLASS_SELL, SL_ATR_MULT, TP_ATR_MULT
from mt5_connector import MT5Connector, SymbolSpec
from news_filter import NewsFilter

try:
    import MetaTrader5 as mt5
except ImportError:
    mt5 = None  # type: ignore[assignment]


@dataclass(frozen=True, slots=True)
class RiskGateResult:
    """Outcome of pre-trade safety & portfolio checks."""

    allowed: bool
    reason: str
    spread_pips: float
    daily_drawdown_pct: float
    total_bot_positions: int


@dataclass(frozen=True, slots=True)
class TradeExecutionReport:
    """Result of an MT5 order execution or close request."""

    success: bool
    message: str
    retcode: int | None = None
    order_ticket: int | None = None
    volume: float = 0.0


class RiskAndExecutionManager:
    """
    Executes and manages trades strictly scoped to each window's `magic_number`.
    """

    def __init__(
        self,
        config: BotConfig,
        mt5_conn: MT5Connector,
        news_filter: NewsFilter,
        bot_magics_provider: Callable[[], set[int]] | None = None,
    ) -> None:
        self._config = config
        self._mt5 = mt5_conn
        self._news = news_filter
        self._bot_magics_provider = bot_magics_provider

    def count_total_bot_positions(self) -> int:
        """
        Count all currently open positions across all bot windows.
        Matches both actively registered window magics and our deterministic 20_xxx_xxx range.
        """
        active_magics = self._bot_magics_provider() if self._bot_magics_provider else set()
        positions = self._mt5.get_positions()
        count = 0
        for pos in positions:
            magic = int(pos.magic)
            if magic in active_magics or (20_000_000 <= magic < 21_000_000):
                count += 1
        return count

    def calculate_dynamic_lot_size(
        self,
        spec: SymbolSpec,
        equity: float,
        sl_distance_price: float,
        order_type: int,
        entry_price: float,
    ) -> float:
        """
        Compute exact lot size so hitting `sl_distance_price` loses strictly
        `RISK_PER_TRADE_PCT` of current account equity, normalized to broker steps.
        """
        if equity <= 0.0 or sl_distance_price <= 0.0:
            return 0.0
        if spec.trade_tick_size <= 0.0 or spec.trade_tick_value_loss <= 0.0:
            raise ValueError(
                f"Invalid tick metadata for {spec.broker_symbol}: "
                f"tick_size={spec.trade_tick_size}, tick_value_loss={spec.trade_tick_value_loss}"
            )

        risk_amount = equity * (self._config.risk_per_trade_pct / 100.0)
        ticks_to_sl = sl_distance_price / spec.trade_tick_size
        loss_per_lot = ticks_to_sl * spec.trade_tick_value_loss
        if loss_per_lot <= 0.0:
            return 0.0

        raw_lots = risk_amount / loss_per_lot
        step = spec.volume_step if spec.volume_step > 0.0 else 0.01

        # Floor to broker volume step so actual risk never exceeds target risk %
        steps = math.floor((raw_lots + 1e-12) / step)
        normalized = round(steps * step, 8)
        lots = max(spec.volume_min, min(spec.volume_max, normalized))

        # Verify required margin fits inside 90% of free margin
        acct = self._mt5.get_account_snapshot()
        margin_req = self._mt5.calc_margin(order_type, spec.broker_symbol, lots, entry_price)
        if margin_req is not None and margin_req > acct.margin_free * 0.90 and margin_req > 0.0:
            scale = (acct.margin_free * 0.90) / margin_req
            scaled_steps = math.floor((lots * scale) / step)
            lots = max(spec.volume_min, round(scaled_steps * step, 8))

        return round(lots, 2 if step >= 0.01 else 4)

    def evaluate_entry_gates(
        self,
        symbol: str,
        magic_number: int,
        is_window_active: bool,
    ) -> RiskGateResult:
        """Run all pre-trade risk, news, spread, and concurrency safety checks."""
        bid, ask, spread_pips, spec = self._mt5.get_tick_and_spread_pips(symbol)
        del bid, ask
        dd_pct, _ = self._mt5.get_daily_drawdown_pct()
        total_bot_pos = self.count_total_bot_positions()

        if not is_window_active:
            return RiskGateResult(
                False,
                "Window is paused/ended for the day.",
                spread_pips,
                dd_pct,
                total_bot_pos,
            )

        acct = self._mt5.get_account_snapshot()
        if not acct.algo_trading_enabled:
            return RiskGateResult(
                False,
                "MetaTrader 5 'Algo Trading' button is disabled in terminal.",
                spread_pips,
                dd_pct,
                total_bot_pos,
            )

        blackout, news_desc = self._news.is_news_blackout(symbol)
        if blackout:
            return RiskGateResult(
                False,
                f"News blackout active: {news_desc}",
                spread_pips,
                dd_pct,
                total_bot_pos,
            )

        if spread_pips > self._config.max_spread_pips:
            return RiskGateResult(
                False,
                f"Spread {spread_pips:.2f} pips exceeds max {self._config.max_spread_pips:.2f} pips.",
                spread_pips,
                dd_pct,
                total_bot_pos,
            )

        own_positions = self._mt5.get_positions(symbol=spec.broker_symbol, magic_number=magic_number)
        if own_positions:
            return RiskGateResult(
                False,
                f"Window (Magic {magic_number}) already holds {len(own_positions)} open position on {spec.broker_symbol}.",
                spread_pips,
                dd_pct,
                total_bot_pos,
            )

        if total_bot_pos >= self._config.max_total_bot_trades:
            return RiskGateResult(
                False,
                f"Portfolio cap reached ({total_bot_pos}/{self._config.max_total_bot_trades} bot trades open).",
                spread_pips,
                dd_pct,
                total_bot_pos,
            )

        if dd_pct >= self._config.max_daily_drawdown_pct:
            return RiskGateResult(
                False,
                f"Daily drawdown limit hit ({dd_pct:.2f}% >= {self._config.max_daily_drawdown_pct:.2f}%).",
                spread_pips,
                dd_pct,
                total_bot_pos,
            )

        return RiskGateResult(True, "All risk gates clear.", spread_pips, dd_pct, total_bot_pos)

    def execute_signal(
        self,
        symbol: str,
        magic_number: int,
        signal: int,
        atr: float,
        is_window_active: bool,
    ) -> TradeExecutionReport:
        """Validate safety gates, size position via ATR risk, and send MT5 market order."""
        if mt5 is None:
            return TradeExecutionReport(False, "MetaTrader5 package unavailable.")

        if signal not in (CLASS_BUY, CLASS_SELL):
            return TradeExecutionReport(False, "Signal is Hold (0); no order sent.")

        if atr <= 0.0:
            return TradeExecutionReport(False, f"Invalid ATR ({atr}) for SL/TP calculation.")

        gate = self.evaluate_entry_gates(symbol, magic_number, is_window_active)
        if not gate.allowed:
            return TradeExecutionReport(False, f"Blocked: {gate.reason}")

        with self._mt5.lock:
            bid, ask, _, spec = self._mt5.get_tick_and_spread_pips(symbol)
            acct = self._mt5.get_account_snapshot()

            is_buy = signal == CLASS_BUY
            order_type = mt5.ORDER_TYPE_BUY if is_buy else mt5.ORDER_TYPE_SELL
            entry_price = ask if is_buy else bid

            sl_dist = max(SL_ATR_MULT * atr, (spec.stops_level_points + 2) * spec.point)
            tp_dist = max(TP_ATR_MULT * atr, (spec.stops_level_points + 2) * spec.point)

            sl_price = round(entry_price - sl_dist if is_buy else entry_price + sl_dist, spec.digits)
            tp_price = round(entry_price + tp_dist if is_buy else entry_price - tp_dist, spec.digits)

            lots = self.calculate_dynamic_lot_size(
                spec=spec,
                equity=acct.equity,
                sl_distance_price=sl_dist,
                order_type=order_type,
                entry_price=entry_price,
            )
            if lots < spec.volume_min:
                return TradeExecutionReport(
                    False, f"Computed volume {lots} below broker minimum {spec.volume_min}."
                )

            filling_candidates = self._get_filling_candidates(spec.filling_mode)
            last_result: Any = None

            for fill_mode in filling_candidates:
                request: dict[str, Any] = {
                    "action": mt5.TRADE_ACTION_DEAL,
                    "symbol": spec.broker_symbol,
                    "volume": lots,
                    "type": order_type,
                    "price": round(entry_price, spec.digits),
                    "sl": sl_price,
                    "tp": tp_price,
                    "deviation": 20,
                    "magic": int(magic_number),
                    "comment": f"CapBot_{spec.requested_symbol}",
                    "type_time": mt5.ORDER_TIME_GTC,
                    "type_filling": fill_mode,
                }
                result = self._mt5.send_order(request)
                last_result = result
                if result is None:
                    continue
                if int(result.retcode) in (
                    mt5.TRADE_RETCODE_DONE,
                    mt5.TRADE_RETCODE_DONE_PARTIAL,
                    mt5.TRADE_RETCODE_PLACED,
                ):
                    side_str = "BUY" if is_buy else "SELL"
                    return TradeExecutionReport(
                        success=True,
                        retcode=int(result.retcode),
                        order_ticket=int(result.order),
                        volume=lots,
                        message=(
                            f"{side_str} {lots:.2f} {spec.broker_symbol} @ {entry_price:.{spec.digits}f} "
                            f"| SL={sl_price:.{spec.digits}f} TP={tp_price:.{spec.digits}f} "
                            f"| retcode={result.retcode} ticket={result.order}"
                        ),
                    )
                # Retry next filling mode only on invalid fill error (10030)
                if int(result.retcode) != getattr(mt5, "TRADE_RETCODE_INVALID_FILL", 10030):
                    break

            retcode = int(last_result.retcode) if last_result is not None else None
            comment = str(last_result.comment) if last_result is not None else "No response"
            return TradeExecutionReport(
                success=False,
                retcode=retcode,
                message=f"Order failed for {spec.broker_symbol}: retcode={retcode} ({comment})",
            )

    def close_window_positions(self, magic_number: int, symbol: str) -> list[TradeExecutionReport]:
        """
        Close ONLY open positions owned by `magic_number` on `symbol`.
        """
        if mt5 is None:
            return [TradeExecutionReport(False, "MetaTrader5 package unavailable.")]

        reports: list[TradeExecutionReport] = []
        with self._mt5.lock:
            spec = self._mt5.get_symbol_spec(symbol)
            positions = self._mt5.get_positions(symbol=spec.broker_symbol, magic_number=magic_number)
            if not positions:
                return [
                    TradeExecutionReport(
                        True, f"No open positions owned by Magic {magic_number} on {spec.broker_symbol}."
                    )
                ]

            filling_candidates = self._get_filling_candidates(spec.filling_mode)
            for pos in positions:
                bid, ask, _, _ = self._mt5.get_tick_and_spread_pips(symbol)
                is_buy_pos = int(pos.type) == int(mt5.POSITION_TYPE_BUY)
                close_type = mt5.ORDER_TYPE_SELL if is_buy_pos else mt5.ORDER_TYPE_BUY
                close_price = bid if is_buy_pos else ask

                closed = False
                last_res: Any = None
                for fill_mode in filling_candidates:
                    req: dict[str, Any] = {
                        "action": mt5.TRADE_ACTION_DEAL,
                        "symbol": spec.broker_symbol,
                        "volume": float(pos.volume),
                        "type": close_type,
                        "position": int(pos.ticket),
                        "price": round(close_price, spec.digits),
                        "deviation": 25,
                        "magic": int(magic_number),
                        "comment": f"CapBot_Close_{magic_number}",
                        "type_time": mt5.ORDER_TIME_GTC,
                        "type_filling": fill_mode,
                    }
                    res = self._mt5.send_order(req)
                    last_res = res
                    if res is not None and int(res.retcode) in (
                        mt5.TRADE_RETCODE_DONE,
                        mt5.TRADE_RETCODE_DONE_PARTIAL,
                    ):
                        reports.append(
                            TradeExecutionReport(
                                success=True,
                                retcode=int(res.retcode),
                                order_ticket=int(pos.ticket),
                                volume=float(pos.volume),
                                message=(
                                    f"Closed ticket {pos.ticket} ({spec.broker_symbol}, {pos.volume:.2f} lots) "
                                    f"@ {close_price:.{spec.digits}f} | P&L={pos.profit:.2f} | retcode={res.retcode}"
                                ),
                            )
                        )
                        closed = True
                        break
                    if res is not None and int(res.retcode) != getattr(
                        mt5, "TRADE_RETCODE_INVALID_FILL", 10030
                    ):
                        break

                if not closed:
                    rc = int(last_res.retcode) if last_res is not None else None
                    cmt = str(last_res.comment) if last_res is not None else "No response"
                    reports.append(
                        TradeExecutionReport(
                            success=False,
                            retcode=rc,
                            order_ticket=int(pos.ticket),
                            message=f"Failed closing ticket {pos.ticket}: retcode={rc} ({cmt})",
                        )
                    )
        return reports

    def manage_window_positions(
        self, magic_number: int, symbol: str, atr: float
    ) -> list[str]:
        """
        Apply breakeven at +1.0*ATR and dynamic trailing stop at TRAILING_ATR_MULTIPLIER*ATR
        strictly for positions owned by `magic_number` on `symbol`.
        """
        if mt5 is None or atr <= 0.0:
            return []

        logs: list[str] = []
        with self._mt5.lock:
            spec = self._mt5.get_symbol_spec(symbol)
            positions = self._mt5.get_positions(symbol=spec.broker_symbol, magic_number=magic_number)
            if not positions:
                return []

            bid, ask, _, _ = self._mt5.get_tick_and_spread_pips(symbol)
            min_stop_dist = max((spec.stops_level_points + 1) * spec.point, spec.point)
            trail_dist = self._config.trailing_atr_multiplier * atr

            for pos in positions:
                is_buy = int(pos.type) == int(mt5.POSITION_TYPE_BUY)
                entry = float(pos.price_open)
                current_sl = float(pos.sl)
                current_tp = float(pos.tp)

                new_sl: float | None = None
                reason = ""

                if is_buy:
                    profit_dist = bid - entry
                    max_allowed_sl = round(bid - min_stop_dist, spec.digits)

                    # 1. Breakeven move once profit >= 1.0 * ATR
                    if profit_dist >= 1.0 * atr and (current_sl == 0.0 or current_sl < entry):
                        be_sl = round(min(entry + spec.point, max_allowed_sl), spec.digits)
                        if be_sl > current_sl + spec.point and be_sl <= max_allowed_sl:
                            new_sl = be_sl
                            reason = "Breakeven (+1.0 ATR)"

                    # 2. Dynamic ATR trail (only tighten upward)
                    if profit_dist > trail_dist:
                        candidate_trail = round(min(bid - trail_dist, max_allowed_sl), spec.digits)
                        ref_sl = new_sl if new_sl is not None else current_sl
                        if candidate_trail > ref_sl + spec.point and candidate_trail <= max_allowed_sl:
                            new_sl = candidate_trail
                            reason = f"ATR Trail ({self._config.trailing_atr_multiplier:.1f}x ATR)"
                else:
                    profit_dist = entry - ask
                    min_allowed_sl = round(ask + min_stop_dist, spec.digits)

                    if profit_dist >= 1.0 * atr and (current_sl == 0.0 or current_sl > entry):
                        be_sl = round(max(entry - spec.point, min_allowed_sl), spec.digits)
                        if (current_sl == 0.0 or be_sl < current_sl - spec.point) and be_sl >= min_allowed_sl:
                            new_sl = be_sl
                            reason = "Breakeven (+1.0 ATR)"

                    if profit_dist > trail_dist:
                        candidate_trail = round(max(ask + trail_dist, min_allowed_sl), spec.digits)
                        ref_sl = new_sl if new_sl is not None else current_sl
                        if (ref_sl == 0.0 or candidate_trail < ref_sl - spec.point) and candidate_trail >= min_allowed_sl:
                            new_sl = candidate_trail
                            reason = f"ATR Trail ({self._config.trailing_atr_multiplier:.1f}x ATR)"

                if new_sl is None:
                    continue

                req: dict[str, Any] = {
                    "action": mt5.TRADE_ACTION_SLTP,
                    "symbol": spec.broker_symbol,
                    "position": int(pos.ticket),
                    "sl": new_sl,
                    "tp": current_tp,
                    "magic": int(magic_number),
                }
                res = self._mt5.send_order(req)
                if res is not None and int(res.retcode) == int(mt5.TRADE_RETCODE_DONE):
                    logs.append(
                        f"Ticket {pos.ticket} SL updated ({reason}): "
                        f"{current_sl:.{spec.digits}f} -> {new_sl:.{spec.digits}f}"
                    )
                else:
                    rc = int(res.retcode) if res is not None else None
                    cmt = str(res.comment) if res is not None else "No response"
                    logs.append(
                        f"SL modify failed for ticket {pos.ticket}: retcode={rc} ({cmt})"
                    )
        return logs

    @staticmethod
    def _get_filling_candidates(symbol_filling_mode: int) -> list[int]:
        """Determine supported MT5 order filling modes from symbol bitmask."""
        if mt5 is None:
            return []
        candidates: list[int] = []
        sym_fok = getattr(mt5, "SYMBOL_FILLING_FOK", 1)
        sym_ioc = getattr(mt5, "SYMBOL_FILLING_IOC", 2)

        if symbol_filling_mode & sym_ioc:
            candidates.append(mt5.ORDER_FILLING_IOC)
        if symbol_filling_mode & sym_fok:
            candidates.append(mt5.ORDER_FILLING_FOK)
        candidates.append(mt5.ORDER_FILLING_RETURN)

        # Ensure all standard modes exist as ordered fallbacks without duplicates
        for fallback in (mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_RETURN):
            if fallback not in candidates:
                candidates.append(fallback)
        return candidates
