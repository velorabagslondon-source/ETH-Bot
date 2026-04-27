"""
app/utils/time_utils.py

Time and date utilities for the ETH Deribit Options Signal Bot.

Responsibilities:
  - Parse Deribit instrument expiry strings (e.g. "ETH-28MAR25-3200-C")
  - Compute Days-To-Expiry (DTE) from any reference datetime
  - UTC-aware datetime helpers
  - Deribit expiry convention: options expire at 08:00 UTC on expiry date
  - Quarterly expiry detection (last Friday of Mar/Jun/Sep/Dec)
  - Scan cycle timing utilities
  - Human-readable duration formatting for Telegram messages
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Optional, Tuple
from zoneinfo import ZoneInfo

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

UTC = timezone.utc
DERIBIT_EXPIRY_HOUR_UTC = 8       # Options expire at 08:00 UTC
TRADING_TZ = ZoneInfo("UTC")      # All internal datetimes are UTC-aware

# Deribit month abbreviation → month number
_MONTH_MAP: dict[str, int] = {
    "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4,
    "MAY": 5, "JUN": 6, "JUL": 7, "AUG": 8,
    "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12,
}

# Regex for Deribit instrument names:
# Format: ETH-<DDMMMYY>-<STRIKE>-<C|P>
# Example: ETH-28MAR25-3200-C
_INSTRUMENT_RE = re.compile(
    r"^(?P<asset>[A-Z]+)-"
    r"(?P<day>\d{1,2})(?P<month>[A-Z]{3})(?P<year>\d{2})-"
    r"(?P<strike>\d+)-"
    r"(?P<option_type>[CP])$"
)

# Quarterly expiry months (Deribit last-Friday-of-quarter convention)
_QUARTERLY_MONTHS = {3, 6, 9, 12}


# ---------------------------------------------------------------------------
# Core datetime helpers
# ---------------------------------------------------------------------------


def utcnow() -> datetime:
    """Return the current UTC time as a timezone-aware datetime."""
    return datetime.now(tz=UTC)


def utc_from_timestamp(ts_ms: int | float) -> datetime:
    """
    Convert a Deribit millisecond timestamp to a UTC datetime.

    Args:
        ts_ms: Unix timestamp in milliseconds (as returned by Deribit API).

    Returns:
        Timezone-aware datetime in UTC.
    """
    return datetime.fromtimestamp(ts_ms / 1000.0, tz=UTC)


def to_utc(dt: datetime) -> datetime:
    """
    Ensure a datetime is UTC-aware.

    If the datetime is naive (no tzinfo), it is assumed to be UTC.
    If it has another timezone, it is converted to UTC.
    """
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def now_iso() -> str:
    """Return current UTC time as ISO 8601 string."""
    return utcnow().isoformat()


# ---------------------------------------------------------------------------
# Deribit instrument parsing
# ---------------------------------------------------------------------------


class InstrumentParseError(ValueError):
    """Raised when an instrument name cannot be parsed."""
    pass


def parse_instrument_name(instrument_name: str) -> dict:
    """
    Parse a Deribit ETH option instrument name into its components.

    Args:
        instrument_name: e.g. "ETH-28MAR25-3200-C"

    Returns:
        dict with keys: asset, expiry_date, strike, option_type
            expiry_date is a timezone-aware datetime at 08:00 UTC on expiry day
            strike is a float
            option_type is "call" or "put"

    Raises:
        InstrumentParseError: if the name does not match expected format.
    """
    m = _INSTRUMENT_RE.match(instrument_name.strip().upper())
    if not m:
        raise InstrumentParseError(
            f"Cannot parse instrument name: {instrument_name!r}. "
            "Expected format: ETH-DDMMMYY-STRIKE-C/P"
        )

    day = int(m.group("day"))
    month_str = m.group("month")
    year_short = int(m.group("year"))
    strike = float(m.group("strike"))
    raw_type = m.group("option_type")

    month = _MONTH_MAP.get(month_str)
    if month is None:
        raise InstrumentParseError(
            f"Unknown month abbreviation: {month_str!r} in {instrument_name!r}"
        )

    # Deribit uses 2-digit years; assume 2000s
    year = 2000 + year_short

    try:
        expiry_date = datetime(
            year=year,
            month=month,
            day=day,
            hour=DERIBIT_EXPIRY_HOUR_UTC,
            minute=0,
            second=0,
            tzinfo=UTC,
        )
    except ValueError as exc:
        raise InstrumentParseError(
            f"Invalid date in instrument name {instrument_name!r}: {exc}"
        ) from exc

    option_type = "call" if raw_type == "C" else "put"

    return {
        "asset": m.group("asset"),
        "expiry_date": expiry_date,
        "expiry_date_only": expiry_date.date(),
        "strike": strike,
        "option_type": option_type,
        "raw": instrument_name,
    }


def expiry_date_from_instrument(instrument_name: str) -> datetime:
    """
    Extract only the expiry datetime from an instrument name.
    Convenience wrapper around parse_instrument_name().
    """
    return parse_instrument_name(instrument_name)["expiry_date"]


def strike_from_instrument(instrument_name: str) -> float:
    """Extract the strike price from an instrument name."""
    return parse_instrument_name(instrument_name)["strike"]


def option_type_from_instrument(instrument_name: str) -> str:
    """Extract 'call' or 'put' from an instrument name."""
    return parse_instrument_name(instrument_name)["option_type"]


# ---------------------------------------------------------------------------
# DTE computation
# ---------------------------------------------------------------------------


def compute_dte(
    expiry: datetime | str,
    reference: Optional[datetime] = None,
) -> float:
    """
    Compute fractional Days-To-Expiry.

    Args:
        expiry:    Expiry datetime (UTC-aware) or Deribit instrument name string.
        reference: Reference time. Defaults to utcnow() if None.

    Returns:
        Float DTE. Can be negative if expiry is in the past.
        Returns 0.0 if expiry == reference.

    Examples:
        compute_dte("ETH-28MAR25-3200-C")
        compute_dte(expiry_dt, reference=entry_time)
    """
    if isinstance(expiry, str):
        expiry = expiry_date_from_instrument(expiry)

    ref = to_utc(reference) if reference else utcnow()
    expiry_utc = to_utc(expiry)

    delta = expiry_utc - ref
    return delta.total_seconds() / 86_400.0


def compute_dte_int(
    expiry: datetime | str,
    reference: Optional[datetime] = None,
) -> int:
    """
    Compute integer DTE (floor of fractional DTE).
    Minimum return value is 0.
    """
    return max(0, int(compute_dte(expiry, reference)))


def is_expired(
    expiry: datetime | str,
    reference: Optional[datetime] = None,
) -> bool:
    """Return True if the instrument has already expired."""
    return compute_dte(expiry, reference) <= 0.0


# ---------------------------------------------------------------------------
# Quarterly expiry detection
# ---------------------------------------------------------------------------


def is_quarterly_expiry(expiry_date: date | datetime) -> bool:
    """
    Return True if the given date is a Deribit quarterly expiry.

    Deribit quarterly expiries are on the last Friday of Mar/Jun/Sep/Dec.
    """
    d = expiry_date.date() if isinstance(expiry_date, datetime) else expiry_date
    if d.month not in _QUARTERLY_MONTHS:
        return False
    return d == last_friday_of_month(d.year, d.month)


def last_friday_of_month(year: int, month: int) -> date:
    """Return the date of the last Friday in the given year/month."""
    # Start from last day of month, walk back to Friday (weekday 4)
    # Find last day
    if month == 12:
        last_day = date(year + 1, 1, 1) - timedelta(days=1)
    else:
        last_day = date(year, month + 1, 1) - timedelta(days=1)

    days_since_friday = (last_day.weekday() - 4) % 7
    return last_day - timedelta(days=days_since_friday)


def days_to_next_quarterly_expiry(reference: Optional[datetime] = None) -> int:
    """
    Return the number of calendar days from reference to the next
    Deribit quarterly expiry date.

    Useful for the event risk engine's quarterly proximity check.
    """
    ref = (reference or utcnow()).date()

    # Check each upcoming quarterly month
    candidates: list[date] = []
    for delta_months in range(0, 5):
        month = ref.month + delta_months
        year = ref.year + (month - 1) // 12
        month = ((month - 1) % 12) + 1
        if month in _QUARTERLY_MONTHS:
            lf = last_friday_of_month(year, month)
            if lf >= ref:
                candidates.append(lf)

    if not candidates:
        # Fallback: next calendar year's first quarterly
        candidates = [last_friday_of_month(ref.year + 1, 3)]

    nearest = min(candidates)
    return (nearest - ref).days


def is_near_quarterly_expiry(
    proximity_days: int = 3,
    reference: Optional[datetime] = None,
) -> bool:
    """
    Return True if we are within `proximity_days` of a quarterly expiry.
    Used by the event risk engine to apply confidence penalties.
    """
    return days_to_next_quarterly_expiry(reference) <= proximity_days


# ---------------------------------------------------------------------------
# Signal ID generation
# ---------------------------------------------------------------------------


def generate_signal_id(counter: int, reference: Optional[datetime] = None) -> str:
    """
    Generate a human-readable, sortable signal ID.

    Format: ETH-YYYY-MM-NNN
    Example: ETH-2026-04-001

    Args:
        counter: Signal counter for the current month (1-based).
        reference: Reference datetime. Defaults to utcnow().
    """
    ref = reference or utcnow()
    return f"ETH-{ref.year:04d}-{ref.month:02d}-{counter:03d}"


def generate_scan_id(reference: Optional[datetime] = None) -> str:
    """
    Generate a unique scan cycle ID based on timestamp.

    Format: scan-YYYYMMDD-HHMMSS
    Example: scan-20260420-143022
    """
    ref = reference or utcnow()
    return f"scan-{ref.strftime('%Y%m%d-%H%M%S')}"


# ---------------------------------------------------------------------------
# Entry validity window helpers
# ---------------------------------------------------------------------------


def entry_valid_until(
    validity_minutes: int,
    reference: Optional[datetime] = None,
) -> datetime:
    """
    Compute the entry validity window end time.

    Args:
        validity_minutes: How long the entry opportunity stays valid.
        reference:        Start of validity window. Defaults to utcnow().

    Returns:
        UTC datetime after which the entry attempt should be cancelled.
    """
    ref = reference or utcnow()
    return ref + timedelta(minutes=validity_minutes)


def is_entry_window_expired(
    valid_until: datetime,
    reference: Optional[datetime] = None,
) -> bool:
    """Return True if the entry validity window has closed."""
    ref = reference or utcnow()
    return to_utc(ref) >= to_utc(valid_until)


def time_stop_datetime(
    entry_time: datetime,
    dte_at_entry: int,
    dte_fraction: float = 0.50,
) -> datetime:
    """
    Compute the time-stop datetime for an open signal.

    Time stop = entry_time + (dte_at_entry × dte_fraction) days

    Args:
        entry_time:   When the signal was entered.
        dte_at_entry: DTE at signal entry.
        dte_fraction: Fraction of DTE to use as time stop (default 0.50).

    Returns:
        UTC datetime when the time stop triggers.
    """
    hold_days = dte_at_entry * dte_fraction
    return to_utc(entry_time) + timedelta(days=hold_days)


# ---------------------------------------------------------------------------
# Human-readable formatting
# ---------------------------------------------------------------------------


def format_duration(seconds: float) -> str:
    """
    Format a duration in seconds as a human-readable string.

    Examples:
        45    → "45s"
        90    → "1m 30s"
        3700  → "1h 1m"
        90000 → "1d 1h"
    """
    seconds = int(abs(seconds))
    days, remainder = divmod(seconds, 86_400)
    hours, remainder = divmod(remainder, 3_600)
    minutes, secs = divmod(remainder, 60)

    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes and not days:
        parts.append(f"{minutes}m")
    if secs and not days and not hours:
        parts.append(f"{secs}s")

    return " ".join(parts) if parts else "0s"


def format_dte(dte: float) -> str:
    """
    Format DTE for display in Telegram messages.

    Examples:
        14.8 → "14d 19h"
        0.5  → "12h"
        2.0  → "2d"
    """
    if dte <= 0:
        return "expired"
    total_hours = dte * 24
    days = int(total_hours // 24)
    hours = int(total_hours % 24)
    if days == 0:
        return f"{hours}h"
    if hours == 0:
        return f"{days}d"
    return f"{days}d {hours}h"


def format_datetime_utc(dt: datetime) -> str:
    """Format a datetime for Telegram message display."""
    return to_utc(dt).strftime("%Y-%m-%d %H:%M UTC")


def format_expiry_label(expiry: datetime) -> str:
    """
    Format an expiry date in Deribit-style label.
    Example: 2025-03-28 → "28 Mar 2025"
    """
    return expiry.strftime("%-d %b %Y")


# ---------------------------------------------------------------------------
# Candle timing helpers (for entry timing engine)
# ---------------------------------------------------------------------------


def current_candle_open_time(interval_minutes: int) -> datetime:
    """
    Return the open time of the current candle for a given interval.

    Args:
        interval_minutes: Candle interval in minutes (e.g. 15, 60, 240).

    Returns:
        UTC datetime of the current candle's open.

    Example (if now is 14:37 UTC and interval=60):
        → 14:00 UTC
    """
    now = utcnow()
    total_minutes = now.hour * 60 + now.minute
    floored_minutes = (total_minutes // interval_minutes) * interval_minutes
    return now.replace(
        hour=floored_minutes // 60,
        minute=floored_minutes % 60,
        second=0,
        microsecond=0,
    )


def next_candle_close_time(interval_minutes: int) -> datetime:
    """
    Return the close time of the current candle for a given interval.
    Useful for REQUIRE_CANDLE_CLOSE confirmation logic.
    """
    open_time = current_candle_open_time(interval_minutes)
    return open_time + timedelta(minutes=interval_minutes)


def seconds_until_candle_close(interval_minutes: int) -> float:
    """Return seconds until the current candle closes."""
    close_time = next_candle_close_time(interval_minutes)
    return (close_time - utcnow()).total_seconds()


def has_candle_closed_since(
    check_time: datetime,
    interval_minutes: int,
) -> bool:
    """
    Return True if at least one full candle has closed since check_time.

    Used by entry timing engine to detect whether a confirmation candle
    has formed since the entry signal was generated.
    """
    now = utcnow()
    elapsed_seconds = (now - to_utc(check_time)).total_seconds()
    candle_seconds = interval_minutes * 60
    return elapsed_seconds >= candle_seconds


# ---------------------------------------------------------------------------
# Expiry grouping helpers
# ---------------------------------------------------------------------------


def expiry_date_str(expiry: datetime) -> str:
    """Return expiry as ISO date string (YYYY-MM-DD). Used as DB key."""
    return expiry.strftime("%Y-%m-%d")


def group_instruments_by_expiry(
    instruments: list[dict],
) -> dict[str, list[dict]]:
    """
    Group a list of parsed instrument dicts by expiry date string.

    Args:
        instruments: List of dicts each with an 'expiry_date' datetime key.

    Returns:
        Dict mapping "YYYY-MM-DD" → list of instruments with that expiry.
    """
    groups: dict[str, list[dict]] = {}
    for inst in instruments:
        key = expiry_date_str(inst["expiry_date"])
        groups.setdefault(key, []).append(inst)
    return groups


def sort_expiries(expiry_dates: list[datetime]) -> list[datetime]:
    """Sort expiry datetimes in ascending order (nearest first)."""
    return sorted(expiry_dates)


def filter_expiries_by_dte(
    expiry_dates: list[datetime],
    min_dte: int,
    max_dte: int,
    reference: Optional[datetime] = None,
) -> list[datetime]:
    """
    Filter a list of expiry datetimes to those within [min_dte, max_dte].

    Args:
        expiry_dates: List of expiry datetimes.
        min_dte:      Minimum DTE (inclusive).
        max_dte:      Maximum DTE (inclusive).
        reference:    Reference time (defaults to utcnow()).

    Returns:
        Filtered and sorted list of expiry datetimes.
    """
    ref = reference or utcnow()
    return sort_expiries(
        [
            e for e in expiry_dates
            if min_dte <= compute_dte_int(e, ref) <= max_dte
        ]
    )
