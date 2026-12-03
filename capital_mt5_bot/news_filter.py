"""Thread-safe economic calendar filter blocking trades around High-Impact news."""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Final

import requests


CALENDAR_FEED_URL: Final[str] = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
CACHE_TTL_SECONDS: Final[int] = 1800  # Refresh feed every 30 minutes
REQUEST_TIMEOUT_SECONDS: Final[float] = 10.0

# Mapping from indices/commodities/CFDs to macroeconomic currencies
CFD_CURRENCY_MAP: Final[dict[str, tuple[str, ...]]] = {
    "GOLD": ("USD", "XAU"),
    "XAUUSD": ("USD", "XAU"),
    "SILVER": ("USD", "XAG"),
    "XAGUSD": ("USD", "XAG"),
    "US100": ("USD",),
    "NAS100": ("USD",),
    "USTEC": ("USD",),
    "US500": ("USD",),
    "SPX500": ("USD",),
    "US30": ("USD",),
    "DJ30": ("USD",),
    "WS30": ("USD",),
    "UK100": ("GBP",),
    "FTSE100": ("GBP",),
    "DE40": ("EUR",),
    "GER40": ("EUR",),
    "DAX40": ("EUR",),
    "JP225": ("JPY",),
    "AU200": ("AUD",),
    "OIL": ("USD",),
    "USOIL": ("USD",),
    "UKOIL": ("USD", "GBP"),
}

KNOWN_CURRENCIES: Final[frozenset[str]] = frozenset(
    {"USD", "EUR", "GBP", "JPY", "AUD", "CAD", "CHF", "NZD", "CNY"}
)


@dataclass(frozen=True, slots=True)
class EconomicEvent:
    """Normalized high-impact economic calendar event in UTC."""

    title: str
    country: str
    impact: str
    event_time_utc: datetime


def extract_relevant_currencies(symbol: str) -> set[str]:
    """
    Map a Capital.com MT5 symbol (FX pair, metal alias, or index CFD)
    to its underlying economic calendar currencies.
    """
    clean = symbol.strip().upper().split(".")[0].split("_")[0]

    if clean in CFD_CURRENCY_MAP:
        return set(CFD_CURRENCY_MAP[clean])

    # Check standard 6-letter FX pairs (e.g., EURUSD, EURJPY)
    if len(clean) >= 6:
        base = clean[:3]
        quote = clean[3:6]
        currencies = {c for c in (base, quote) if c in KNOWN_CURRENCIES}
        if base == "XAU" or quote == "XAU":
            currencies.update({"USD", "XAU"})
        if base == "XAG" or quote == "XAG":
            currencies.update({"USD", "XAG"})
        if currencies:
            return currencies

    # Fallback: match any currency substring inside instrument name
    matched = {cur for cur in KNOWN_CURRENCIES if cur in clean}
    return matched if matched else {"USD"}


class NewsFilter:
    """Thread-safe shared economic calendar cache and blackout evaluator."""

    def __init__(
        self,
        pause_before_minutes: int,
        pause_after_minutes: int,
        cache_dir: Path,
        feed_url: str = CALENDAR_FEED_URL,
    ) -> None:
        self._pause_before = timedelta(minutes=pause_before_minutes)
        self._pause_after = timedelta(minutes=pause_after_minutes)
        self._cache_file = cache_dir / "ff_calendar_cache.json"
        self._feed_url = feed_url
        self._lock = threading.RLock()
        self._events: list[EconomicEvent] = []
        self._last_fetch_utc: datetime | None = None
        self._last_error: str | None = None

    def refresh_if_needed(self, force: bool = False) -> None:
        """Fetch weekly economic calendar if cache is stale or uninitialized."""
        with self._lock:
            now = datetime.now(timezone.utc)
            if (
                not force
                and self._last_fetch_utc is not None
                and (now - self._last_fetch_utc).total_seconds() < CACHE_TTL_SECONDS
            ):
                return

            raw_items: list[dict[str, object]] | None = None
            try:
                response = requests.get(
                    self._feed_url,
                    timeout=REQUEST_TIMEOUT_SECONDS,
                    headers={"User-Agent": "CapitalMT5QuantBot/1.0"},
                )
                response.raise_for_status()
                payload = response.json()
                if isinstance(payload, list):
                    raw_items = payload
                    self._save_disk_cache(payload)
                    self._last_error = None
            except Exception as exc:
                self._last_error = str(exc)
                raw_items = self._load_disk_cache()

            if raw_items is not None:
                self._events = self._parse_high_impact_events(raw_items)
            self._last_fetch_utc = now

    def is_news_blackout(self, symbol: str) -> tuple[bool, str]:
        """
        Return (True, event_description) if a High-Impact event affecting `symbol`
        occurs within [now - pause_after, now + pause_before], else (False, status).
        """
        self.refresh_if_needed(force=False)
        relevant_currencies = extract_relevant_currencies(symbol)
        now = datetime.now(timezone.utc)

        with self._lock:
            for event in self._events:
                if event.country not in relevant_currencies and event.country != "ALL":
                    continue

                # Window around event: [event_time - pause_before, event_time + pause_after]
                window_start = event.event_time_utc - self._pause_before
                window_end = event.event_time_utc + self._pause_after
                if window_start <= now <= window_end:
                    delta_min = int((event.event_time_utc - now).total_seconds() // 60)
                    timing = (
                        f"in {delta_min}m"
                        if delta_min > 0
                        else ("now" if delta_min == 0 else f"{abs(delta_min)}m ago")
                    )
                    return True, f"[{event.country}] {event.title} ({timing})"

            next_evt = self._find_next_event_locked(relevant_currencies, now)
            if next_evt is not None:
                mins_until = int((next_evt.event_time_utc - now).total_seconds() // 60)
                if mins_until < 60:
                    eta = f"in {mins_until}m"
                elif mins_until < 1440:
                    eta = f"in {mins_until // 60}h {mins_until % 60}m"
                else:
                    eta = f"in {mins_until // 1440}d"
                return False, f"Clear (Next: {next_evt.country} {next_evt.title} {eta})"

            if self._last_error and not self._events:
                return False, "Clear (Offline calendar fallback)"
            return False, "Clear (No upcoming High-Impact events)"

    def _find_next_event_locked(
        self, currencies: set[str], now: datetime
    ) -> EconomicEvent | None:
        upcoming = [
            e
            for e in self._events
            if (e.country in currencies or e.country == "ALL")
            and e.event_time_utc >= now
        ]
        if not upcoming:
            return None
        return min(upcoming, key=lambda e: e.event_time_utc)

    @staticmethod
    def _parse_high_impact_events(
        raw_items: list[dict[str, object]],
    ) -> list[EconomicEvent]:
        parsed: list[EconomicEvent] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            impact = str(item.get("impact", "")).strip()
            if impact.lower() != "high":
                continue

            date_raw = str(item.get("date", "")).strip()
            if not date_raw:
                continue
            try:
                normalized_iso = date_raw.replace("Z", "+00:00")
                dt = datetime.fromisoformat(normalized_iso)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                else:
                    dt = dt.astimezone(timezone.utc)
            except ValueError:
                continue

            title = str(item.get("title", "High-Impact Event")).strip()
            country = str(item.get("country", "")).strip().upper()
            if not country:
                continue

            parsed.append(
                EconomicEvent(
                    title=title,
                    country=country,
                    impact=impact,
                    event_time_utc=dt,
                )
            )
        parsed.sort(key=lambda e: e.event_time_utc)
        return parsed

    def _save_disk_cache(self, payload: list[dict[str, object]]) -> None:
        try:
            self._cache_file.write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8"
            )
        except OSError:
            pass

    def _load_disk_cache(self) -> list[dict[str, object]] | None:
        if not self._cache_file.exists():
            return None
        try:
            loaded = json.loads(self._cache_file.read_text(encoding="utf-8"))
            return loaded if isinstance(loaded, list) else None
        except (OSError, json.JSONDecodeError):
            return None
