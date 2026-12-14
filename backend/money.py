from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP
from typing import Any, Optional
from zoneinfo import ZoneInfo

TZ_UTC = timezone.utc
TZ_NY = ZoneInfo("America/New_York")
TZ_LV = ZoneInfo("America/Los_Angeles")  # Las Vegas shares Pacific Time (America/Los_Angeles)

ZERO = Decimal("0")
CENT = Decimal("0.01")
FOUR_DP = Decimal("0.0001")
NUMERIC_RE = re.compile(r"^-?\d+(\.\d+)?$")


def d(value: Any, default: Optional[Decimal] = None) -> Decimal:
    """Convert any numeric or string input to exact Decimal without binary float drift."""
    if value is None or value == "":
        if default is not None:
            return default
        raise ValueError("Missing decimal value")
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(str(value))
    try:
        cleaned = str(value).strip().replace(",", "").replace("$", "")
        return Decimal(cleaned)
    except (InvalidOperation, ValueError) as exc:
        if default is not None:
            return default
        raise ValueError(f"Invalid decimal value: {value!r}") from exc


def d_opt(value: Any) -> Optional[Decimal]:
    if value is None or value == "":
        return None
    return d(value)


def q2(value: Any) -> Decimal:
    return d(value).quantize(CENT, rounding=ROUND_HALF_UP)


def q4(value: Any) -> Decimal:
    return d(value).quantize(FOUR_DP, rounding=ROUND_HALF_UP)


def fmt_dec(value: Optional[Decimal], places: int = 2) -> Optional[str]:
    if value is None:
        return None
    quant = Decimal("10") ** (-places)
    return str(d(value).quantize(quant, rounding=ROUND_HALF_UP))


def round_to_tick(price: Decimal, tick: Decimal, mode: str) -> Decimal:
    """Round price to valid option combo tick size.
    mode='FLOOR' for buyback limit cap (cannot exceed cap),
    mode='CEIL' for sell limit floor (cannot go below floor).
    """
    if tick <= ZERO:
        raise ValueError("Tick size must be positive")
    units = price / tick
    if mode == "FLOOR":
        rounded_units = units.to_integral_value(rounding=ROUND_FLOOR)
    elif mode == "CEIL":
        rounded_units = units.to_integral_value(rounding=ROUND_CEILING)
    else:
        rounded_units = units.to_integral_value(rounding=ROUND_HALF_UP)
    return (rounded_units * tick).quantize(tick, rounding=ROUND_HALF_UP)


def allocate_fee_to_cents(
    total_open_fee: Decimal,
    matched_qty: Decimal,
    total_open_qty: Decimal,
    remaining_unallocated_fee: Decimal,
    is_final_close: bool,
) -> Decimal:
    """Pro-rate opening fee to the cent; remainder goes to the final close."""
    if remaining_unallocated_fee <= ZERO or total_open_fee <= ZERO:
        return ZERO
    if is_final_close:
        return q2(remaining_unallocated_fee)
    raw = (d(total_open_fee) * d(matched_qty)) / d(total_open_qty)
    allocated = q2(raw)
    if allocated > remaining_unallocated_fee:
        return q2(remaining_unallocated_fee)
    return allocated


def parse_iso_to_utc(ts: str) -> datetime:
    """Parse ISO-8601 string (with Z or offset; naive assumed America/New_York) into UTC datetime."""
    s = ts.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    if len(s) == 10:
        # Date-only string YYYY-MM-DD -> assume 09:30 NY market open
        dt = datetime.fromisoformat(s).replace(hour=9, minute=30, tzinfo=TZ_NY)
        return dt.astimezone(TZ_UTC)
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ_NY)
    return dt.astimezone(TZ_UTC)


def now_utc() -> datetime:
    return datetime.now(TZ_UTC)


def format_utc(dt: datetime) -> str:
    return dt.astimezone(TZ_UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def format_dual_times(utc_iso: Optional[str]) -> dict:
    if not utc_iso:
        return {"utc": None, "ny": None, "las_vegas": None, "trade_date_ny": None}
    dt = parse_iso_to_utc(utc_iso)
    dt_ny = dt.astimezone(TZ_NY)
    dt_lv = dt.astimezone(TZ_LV)
    return {
        "utc": format_utc(dt),
        "ny": dt_ny.strftime("%Y-%m-%d %H:%M:%S %Z"),
        "las_vegas": dt_lv.strftime("%Y-%m-%d %H:%M:%S %Z"),
        "trade_date_ny": dt_ny.strftime("%Y-%m-%d"),
    }


def ny_trade_date(utc_iso: str) -> str:
    return parse_iso_to_utc(utc_iso).astimezone(TZ_NY).strftime("%Y-%m-%d")


def ny_week_start_for_date(date_str: str) -> str:
    """Return the Monday (YYYY-MM-DD) of the NY trading week containing date_str."""
    dt = date.fromisoformat(date_str)
    monday = dt - timedelta(days=dt.weekday())
    return monday.isoformat()


def current_ny_date() -> str:
    return now_utc().astimezone(TZ_NY).strftime("%Y-%m-%d")


def _third_friday_of_month(year: int, month: int) -> date:
    first_day = date(year, month, 1)
    # Friday is weekday() == 4
    offset = (4 - first_day.weekday()) % 7
    first_friday = first_day + timedelta(days=offset)
    return first_friday + timedelta(days=14)


def default_future_expiry_ny(min_days: int = 32, ref_date_ny: Optional[str] = None) -> str:
    """Return the next standard 3rd-Friday monthly option expiry at least min_days after NY today."""
    base = date.fromisoformat(ref_date_ny) if ref_date_ny else date.fromisoformat(current_ny_date())
    cutoff = base + timedelta(days=min_days)
    y, m = cutoff.year, cutoff.month
    for _ in range(24):
        tf = _third_friday_of_month(y, m)
        if tf >= cutoff:
            return tf.isoformat()
        m += 1
        if m > 12:
            m = 1
            y += 1
    return (base + timedelta(days=min_days)).isoformat()


def default_far_expiry_ny(min_days: int = 380, ref_date_ny: Optional[str] = None) -> str:
    """Return a far-dated LEAPS 3rd-Friday expiry at least min_days after NY today."""
    return default_future_expiry_ny(min_days=min_days, ref_date_ny=ref_date_ny)


def is_ny_regular_market_hours() -> bool:
    """Return True if current America/New_York time is Mon-Fri 09:30-16:00 ET."""
    dt_ny = now_utc().astimezone(TZ_NY)
    if dt_ny.weekday() >= 5:
        return False
    mins = dt_ny.hour * 60 + dt_ny.minute
    return (9 * 60 + 30) <= mins <= (16 * 60)


def sanitize_csv_cell(val: Any) -> str:
    """Prevent spreadsheet formula injection (=, +, -, @, tab, CR) on export."""
    if val is None:
        return ""
    s = str(val)
    if s == "":
        return ""
    # Allow clean negative/positive numbers (e.g. -144.00) without breaking numeric formulas
    if NUMERIC_RE.match(s):
        return s
    stripped = s.lstrip(" ")
    if stripped and stripped[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s
