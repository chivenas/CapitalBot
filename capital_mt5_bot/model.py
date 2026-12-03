"""Per-symbol/timeframe LightGBM classifier with Triple Barrier labeling and walk-forward validation."""

from __future__ import annotations

import pickle
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Final

import numpy as np
import pandas as pd
from lightgbm import LGBMClassifier
from sklearn.metrics import precision_score, recall_score

from features import FEATURE_COLUMNS, compute_features


CLASS_HOLD: Final[int] = 0
CLASS_BUY: Final[int] = 1
CLASS_SELL: Final[int] = 2

TP_ATR_MULT: Final[float] = 2.0
SL_ATR_MULT: Final[float] = 1.0
VERTICAL_BARS: Final[int] = 12
SIGNAL_PROB_THRESHOLD: Final[float] = 0.60


@dataclass(frozen=True, slots=True)
class ValidationMetrics:
    """Out-of-sample walk-forward validation performance summary."""

    n_samples: int
    n_folds: int
    n_oos_trades: int
    win_rate: float
    precision_macro: float
    recall_macro: float
    precision_buy: float
    precision_sell: float
    profit_factor: float

    def format_summary(self) -> str:
        pf_str = f"{self.profit_factor:.2f}" if np.isfinite(self.profit_factor) else "inf"
        return (
            f"WF-OOS ({self.n_folds} folds, {self.n_samples} bars) | "
            f"Signals >= {SIGNAL_PROB_THRESHOLD:.0%}: {self.n_oos_trades} | "
            f"WinRate: {self.win_rate:.1%} | "
            f"Prec(B/S/M): {self.precision_buy:.2f}/{self.precision_sell:.2f}/{self.precision_macro:.2f} | "
            f"Recall(M): {self.recall_macro:.2f} | PF: {pf_str}"
        )


@dataclass(frozen=True, slots=True)
class PredictionResult:
    """Live inference output for the latest closed bar."""

    signal: int  # 0 = Hold, 1 = Buy, 2 = Sell
    prob_hold: float
    prob_buy: float
    prob_sell: float
    atr: float
    close_price: float
    bar_time: datetime


@dataclass
class TrainedModelBundle:
    """Serializable per-symbol/timeframe LightGBM bundle."""

    symbol: str
    timeframe: str
    model: LGBMClassifier
    feature_columns: tuple[str, ...]
    metrics: ValidationMetrics
    trained_at_utc: datetime


def label_triple_barrier(
    df_feat: pd.DataFrame,
    tp_mult: float = TP_ATR_MULT,
    sl_mult: float = SL_ATR_MULT,
    vertical_bars: int = VERTICAL_BARS,
) -> pd.Series:
    """
    Label bars via Triple Barrier Method:
      1 (Buy):  Price hits +2.0*ATR before -1.0*ATR within `vertical_bars`.
      2 (Sell): Price hits -2.0*ATR before +1.0*ATR within `vertical_bars`.
      0 (Hold): Neither directional 2:1 setup resolves cleanly, or ambiguous same-bar conflict.
    """
    n = len(df_feat)
    labels = np.full(n, np.nan, dtype=float)

    closes = df_feat["close"].to_numpy(dtype=float)
    highs = df_feat["high"].to_numpy(dtype=float)
    lows = df_feat["low"].to_numpy(dtype=float)
    atrs = df_feat["atr_14"].to_numpy(dtype=float)

    limit = n - vertical_bars
    for i in range(limit):
        atr_i = atrs[i]
        if not np.isfinite(atr_i) or atr_i <= 0.0:
            labels[i] = CLASS_HOLD
            continue

        entry = closes[i]
        long_tp = entry + tp_mult * atr_i
        long_sl = entry - sl_mult * atr_i
        short_tp = entry - tp_mult * atr_i
        short_sl = entry + sl_mult * atr_i

        long_win_bar: int | None = None
        long_alive = True
        short_win_bar: int | None = None
        short_alive = True

        for j in range(i + 1, i + 1 + vertical_bars):
            hi = highs[j]
            lo = lows[j]

            if long_alive:
                hit_sl = lo <= long_sl
                hit_tp = hi >= long_tp
                if hit_sl and hit_tp:
                    long_alive = False  # Conservative tie-break: stop hit
                elif hit_sl:
                    long_alive = False
                elif hit_tp:
                    long_win_bar = j
                    long_alive = False

            if short_alive:
                hit_sl = hi >= short_sl
                hit_tp = lo <= short_tp
                if hit_sl and hit_tp:
                    short_alive = False
                elif hit_sl:
                    short_alive = False
                elif hit_tp:
                    short_win_bar = j
                    short_alive = False

            if not long_alive and not short_alive:
                break

        if long_win_bar is not None and short_win_bar is None:
            labels[i] = CLASS_BUY
        elif short_win_bar is not None and long_win_bar is None:
            labels[i] = CLASS_SELL
        elif long_win_bar is not None and short_win_bar is not None:
            if long_win_bar < short_win_bar:
                labels[i] = CLASS_BUY
            elif short_win_bar < long_win_bar:
                labels[i] = CLASS_SELL
            else:
                labels[i] = CLASS_HOLD
        else:
            labels[i] = CLASS_HOLD

    return pd.Series(labels, index=df_feat.index, name="target")


class StrategyModelManager:
    """Trains, caches, validates, and serves per-(symbol, timeframe) LightGBM models."""

    def __init__(self, models_dir: Path) -> None:
        self._models_dir = models_dir
        self._models_dir.mkdir(parents=True, exist_ok=True)
        self._memory_cache: dict[tuple[str, str], TrainedModelBundle] = {}

    def get_model_path(self, symbol: str, timeframe: str) -> Path:
        safe_sym = symbol.strip().upper().replace("/", "_")
        safe_tf = timeframe.strip().upper()
        return self._models_dir / f"lgbm_{safe_sym}_{safe_tf}.pkl"

    def load_or_train(
        self, symbol: str, timeframe: str, ohlcv_df: pd.DataFrame, force_retrain: bool = False
    ) -> TrainedModelBundle:
        """Load cached model from disk/memory or train a fresh LightGBM model."""
        key = (symbol.strip().upper(), timeframe.strip().upper())
        model_path = self.get_model_path(*key)

        if not force_retrain:
            if key in self._memory_cache:
                return self._memory_cache[key]
            if model_path.exists():
                try:
                    with model_path.open("rb") as fh:
                        bundle = pickle.load(fh)
                    if isinstance(bundle, TrainedModelBundle) and tuple(bundle.feature_columns) == FEATURE_COLUMNS:
                        self._memory_cache[key] = bundle
                        return bundle
                except Exception:
                    pass  # Fall through to clean retrain if pickle is incompatible

        return self.train_and_save(symbol=key[0], timeframe=key[1], ohlcv_df=ohlcv_df)

    def train_and_save(
        self, symbol: str, timeframe: str, ohlcv_df: pd.DataFrame
    ) -> TrainedModelBundle:
        """
        Compute features, label via Triple Barrier, execute purged walk-forward
        validation, fit final LightGBM model, and persist to disk.
        """
        # Drop currently forming bar so training strictly uses closed candles
        closed_df = ohlcv_df.iloc[:-1].copy() if len(ohlcv_df) > 100 else ohlcv_df.copy()
        feat_df = compute_features(closed_df)
        labels = label_triple_barrier(feat_df)

        dataset = feat_df.copy()
        dataset["target"] = labels
        dataset = dataset.dropna(subset=["target"])
        dataset["target"] = dataset["target"].astype(int)

        if len(dataset) < 300:
            raise ValueError(
                f"Need at least 300 labeled closed bars for {symbol} {timeframe}, got {len(dataset)}."
            )

        X = dataset[list(FEATURE_COLUMNS)]
        y = dataset["target"]

        metrics = self._walk_forward_validate(X, y)

        final_model = self._build_classifier()
        final_model.fit(X, y)

        bundle = TrainedModelBundle(
            symbol=symbol.strip().upper(),
            timeframe=timeframe.strip().upper(),
            model=final_model,
            feature_columns=FEATURE_COLUMNS,
            metrics=metrics,
            trained_at_utc=datetime.now(timezone.utc),
        )

        model_path = self.get_model_path(bundle.symbol, bundle.timeframe)
        with model_path.open("wb") as fh:
            pickle.dump(bundle, fh, protocol=pickle.HIGHEST_PROTOCOL)

        self._memory_cache[(bundle.symbol, bundle.timeframe)] = bundle
        return bundle

    def predict_latest_closed(
        self, bundle: TrainedModelBundle, ohlcv_df: pd.DataFrame
    ) -> PredictionResult:
        """
        Run inference strictly on the most recent COMPLETED candle (iloc[-2]).
        """
        if len(ohlcv_df) < 80:
            raise ValueError("Insufficient bars for inference.")

        # Exclude the currently forming bar (iloc[-1]) to guarantee leak-free signal
        closed_df = ohlcv_df.iloc[:-1]
        feat_df = compute_features(closed_df)
        if feat_df.empty:
            raise ValueError("Feature matrix empty after preprocessing.")

        latest_row = feat_df.iloc[[-1]]
        X_live = latest_row[list(bundle.feature_columns)]
        probs = self._aligned_probabilities(bundle.model, X_live)[0]

        prob_hold = float(probs[CLASS_HOLD])
        prob_buy = float(probs[CLASS_BUY])
        prob_sell = float(probs[CLASS_SELL])

        signal = CLASS_HOLD
        if prob_buy >= SIGNAL_PROB_THRESHOLD and prob_buy > prob_sell:
            signal = CLASS_BUY
        elif prob_sell >= SIGNAL_PROB_THRESHOLD and prob_sell > prob_buy:
            signal = CLASS_SELL

        bar_ts = feat_df.index[-1].to_pydatetime()
        if bar_ts.tzinfo is None:
            bar_ts = bar_ts.replace(tzinfo=timezone.utc)

        return PredictionResult(
            signal=signal,
            prob_hold=prob_hold,
            prob_buy=prob_buy,
            prob_sell=prob_sell,
            atr=float(latest_row["atr_14"].iloc[0]),
            close_price=float(latest_row["close"].iloc[0]),
            bar_time=bar_ts,
        )

    @staticmethod
    def _build_classifier() -> LGBMClassifier:
        return LGBMClassifier(
            objective="multiclass",
            num_class=3,
            n_estimators=220,
            learning_rate=0.035,
            num_leaves=23,
            max_depth=5,
            min_child_samples=25,
            subsample=0.8,
            subsample_freq=1,
            colsample_bytree=0.8,
            reg_alpha=0.2,
            reg_lambda=0.5,
            random_state=42,
            n_jobs=-1,
            verbose=-1,
        )

    @staticmethod
    def _aligned_probabilities(model: LGBMClassifier, X: pd.DataFrame) -> np.ndarray:
        """Ensure returned probability columns always align with [0=Hold, 1=Buy, 2=Sell]."""
        raw_probs = model.predict_proba(X)
        aligned = np.zeros((len(X), 3), dtype=float)
        classes = list(model.classes_)
        for col_idx, cls_label in enumerate(classes):
            cls_int = int(cls_label)
            if 0 <= cls_int <= 2:
                aligned[:, cls_int] = raw_probs[:, col_idx]
        return aligned

    def _walk_forward_validate(self, X: pd.DataFrame, y: pd.Series) -> ValidationMetrics:
        """
        Purged expanding-window walk-forward validation (5 folds) computing
        out-of-sample precision, recall, and thresholded profit factor.
        """
        n = len(X)
        n_folds = 5
        min_train = max(int(n * 0.40), 150)
        remaining = n - min_train
        fold_size = max(remaining // n_folds, 25)

        oos_true: list[int] = []
        oos_pred_cls: list[int] = []
        oos_probs_list: list[np.ndarray] = []
        folds_completed = 0

        for fold in range(n_folds):
            val_start = min_train + fold * fold_size
            val_end = min(val_start + fold_size, n)
            train_end = val_start - VERTICAL_BARS  # Purge overlapping label horizon

            if train_end < 120 or val_end - val_start < 15:
                continue

            X_tr, y_tr = X.iloc[:train_end], y.iloc[:train_end]
            X_va, y_va = X.iloc[val_start:val_end], y.iloc[val_start:val_end]

            if y_tr.nunique() < 2:
                continue

            clf = self._build_classifier()
            clf.fit(X_tr, y_tr)
            probs = self._aligned_probabilities(clf, X_va)

            pred_cls = np.zeros(len(X_va), dtype=int)
            for idx in range(len(X_va)):
                p_buy, p_sell = probs[idx, CLASS_BUY], probs[idx, CLASS_SELL]
                if p_buy >= SIGNAL_PROB_THRESHOLD and p_buy > p_sell:
                    pred_cls[idx] = CLASS_BUY
                elif p_sell >= SIGNAL_PROB_THRESHOLD and p_sell > p_buy:
                    pred_cls[idx] = CLASS_SELL

            oos_true.extend(y_va.to_list())
            oos_pred_cls.extend(pred_cls.tolist())
            oos_probs_list.append(probs)
            folds_completed += 1

        if not oos_true:
            return ValidationMetrics(
                n_samples=n,
                n_folds=0,
                n_oos_trades=0,
                win_rate=0.0,
                precision_macro=0.0,
                recall_macro=0.0,
                precision_buy=0.0,
                precision_sell=0.0,
                profit_factor=0.0,
            )

        y_true_arr = np.asarray(oos_true, dtype=int)
        y_pred_arr = np.asarray(oos_pred_cls, dtype=int)

        prec_macro = float(
            precision_score(y_true_arr, y_pred_arr, labels=[0, 1, 2], average="macro", zero_division=0)
        )
        rec_macro = float(
            recall_score(y_true_arr, y_pred_arr, labels=[0, 1, 2], average="macro", zero_division=0)
        )
        prec_per_class = precision_score(
            y_true_arr, y_pred_arr, labels=[0, 1, 2], average=None, zero_division=0
        )

        # Simulate 2R TP / 1R SL payoff on triggered signals (Buy or Sell >= 0.60)
        gross_profit_r = 0.0
        gross_loss_r = 0.0
        wins = 0
        trades = 0

        for yt, yp in zip(y_true_arr, y_pred_arr):
            if yp in (CLASS_BUY, CLASS_SELL):
                trades += 1
                if yp == yt:
                    wins += 1
                    gross_profit_r += TP_ATR_MULT
                else:
                    gross_loss_r += SL_ATR_MULT

        win_rate = (wins / trades) if trades > 0 else 0.0
        if gross_loss_r > 0.0:
            profit_factor = gross_profit_r / gross_loss_r
        elif gross_profit_r > 0.0:
            profit_factor = float("inf")
        else:
            profit_factor = 0.0

        return ValidationMetrics(
            n_samples=n,
            n_folds=folds_completed,
            n_oos_trades=trades,
            win_rate=win_rate,
            precision_macro=prec_macro,
            recall_macro=rec_macro,
            precision_buy=float(prec_per_class[1]),
            precision_sell=float(prec_per_class[2]),
            profit_factor=profit_factor,
        )
