"""Détection des limites de quota / débit des moteurs et calcul de l'heure de reprise."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .config import TZ

PATTERNS = [
    r"usage limit",
    r"hit your (?:usage )?limit",
    r"limit reached",
    r"rate[ _-]?limit",
    r"too many requests",
    r"\b429\b",
    r"overloaded",
    r"\b529\b",
    r"resource[_ ]exhausted",
    r"quota (?:exceeded|exhausted|reached)",
    r"insufficient_quota",
    r"credit balance is too low",
]
_PAT = re.compile("|".join(f"(?:{p})" for p in PATTERNS), re.I)

# Une sortie longue avec code 0 est un vrai travail (qui peut parler de « quota ») : jamais une limite.
SHORT_OUTPUT = 600
MARGIN_S = 60
BACKOFF_BASE_S = 300
BACKOFF_MAX_S = 3600

_UNITS = {"s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1,
          "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
          "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600,
          "d": 86400, "day": 86400, "days": 86400}


@dataclass
class RateLimit:
    reason: str
    resume_at: float | None  # None = inconnue → backoff exponentiel


def detect(output: str, exit_code: int, timed_out: bool = False, now: float | None = None) -> RateLimit | None:
    if timed_out:
        return None
    text = output or ""
    if exit_code == 0 and len(text.strip()) > SHORT_OUTPUT:
        return None
    tail = text[-6000:]
    m = _PAT.search(tail)
    if not m:
        return None
    line = next((ln.strip() for ln in tail.splitlines() if m.group(0).lower() in ln.lower()), m.group(0))
    return RateLimit(reason=line[:300], resume_at=parse_reset(tail, now))


def parse_reset(text: str, now: float | None = None) -> float | None:
    import time as _t
    now = _t.time() if now is None else now

    m = re.search(r"\|(\d{10})\b", text)  # « Claude AI usage limit reached|1765540800 »
    if m:
        return float(m.group(1)) + MARGIN_S

    m = re.search(r"(?:try again|retry|resets?|available again)\s+in\s+((?:\d+(?:\.\d+)?\s*[a-z]+[\s,]*(?:and\s+)?)+)", text, re.I)
    if m:
        total = 0.0
        for num, unit in re.findall(r"(\d+(?:\.\d+)?)\s*([a-z]+)", m.group(1), re.I):
            mult = _UNITS.get(unit.lower())
            if mult:
                total += float(num) * mult
        if total > 0:
            return now + total + MARGIN_S

    m = re.search(r"retry[- ]after[\"':\s=]*(\d+)", text, re.I)
    if m:
        return now + int(m.group(1)) + MARGIN_S

    m = re.search(r"resets?(?:\s+at)?\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?(?:\s*\(([^)]+)\))?", text, re.I)
    if m:
        hour, minute = int(m.group(1)), int(m.group(2) or 0)
        ampm = (m.group(3) or "").lower()
        if ampm == "pm" and hour < 12:
            hour += 12
        if ampm == "am" and hour == 12:
            hour = 0
        if hour > 23 or minute > 59:
            return None
        try:
            tz = ZoneInfo(m.group(4).strip()) if m.group(4) else TZ
        except (ZoneInfoNotFoundError, ValueError):
            tz = TZ
        cur = datetime.fromtimestamp(now, tz)
        target = cur.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if target <= cur:
            target += timedelta(days=1)
        return target.timestamp() + MARGIN_S
    return None


def backoff_seconds(strikes: int) -> int:
    """5 min, 10 min, 20 min, 40 min, puis 60 min maximum."""
    strikes = max(1, strikes)
    return int(min(BACKOFF_BASE_S * 2 ** (strikes - 1), BACKOFF_MAX_S))
