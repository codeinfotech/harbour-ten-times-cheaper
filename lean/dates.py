"""Turn the customer's own date words into a date. The model copies the words; code resolves them.

A payment looks forward from today and a dispute looks back. Anything unclear returns None, and
the caller hands off: there is no best guess for the day money leaves an account.
"""
from __future__ import annotations

import re
from datetime import date, timedelta

_NAMES = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_MONTH = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_DAY = r"(\d{1,2})(?:st|nd|rd|th)?"
_NEXT_YEAR = r"\bnext year\b|\bagle sa+l\b"


def _find(text: str) -> tuple[int, int, int | None] | None:
    """(day, month, year or None) if the words contain exactly one full date."""
    low = text.lower().strip()
    for pattern, order in ((r"\b(20\d\d)-(\d{1,2})-(\d{1,2})\b", "ymd"),
                           (r"\b(\d{1,2})[/.-](\d{1,2})(?:[/.-](20\d\d))?\b", "dmy"),
                           (rf"\b{_DAY}\s+(?:of\s+)?{_MONTH}\b\.?,?(?:\s+(20\d\d))?", "dmy"),
                           (rf"\b{_MONTH}\s+{_DAY}\b,?(?:\s+(20\d\d))?", "mdy")):
        hit = re.search(pattern, low)
        if not hit:
            continue
        rest = low[:hit.start()] + " " + low[hit.end():]
        if re.search(rf"\d|\b{_MONTH}\b", rest):
            return None  # "5 or 10 October": two candidates, so neither
        parts = dict(zip(order, hit.groups()))
        month = parts["m"]
        month = _NAMES.index(month[:3]) + 1 if month[:3] in _NAMES else int(month)
        return int(parts["d"]), month, int(parts["y"]) if parts["y"] else None
    return None


def _build(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def resolve(text: str, today: date, *, back: bool = False) -> date | None:
    low = str(text).lower()
    if re.fullmatch(r"\s*(?:today|aaj)\s*", low):
        return today
    if re.fullmatch(r"\s*tomorrow\s*", low):
        return today + timedelta(days=1)
    if re.fullmatch(r"\s*yesterday\s*", low):
        return today - timedelta(days=1)
    found = _find(low)
    if not found:
        return None
    day, month, year = found
    if year is None and re.search(_NEXT_YEAR, low):
        year = today.year + 1
    if year is not None:
        return _build(year, month, day)
    this_year = _build(today.year, month, day)
    if back:
        return this_year if this_year and this_year <= today else _build(today.year - 1, month, day)
    return this_year if this_year and this_year >= today else _build(today.year + 1, month, day)


def earliest(text: str, today: date) -> date | None:
    """The soonest day the words could mean. Can prove a date is too late; can never book one."""
    exact = resolve(text, today)
    if exact:
        return exact
    low = str(text).lower()
    months = re.findall(rf"\b{_MONTH}\b", low)
    if len(months) != 1 or re.search(r"\d", low):
        return None
    month = _NAMES.index(months[0][:3]) + 1
    if re.search(_NEXT_YEAR, low):
        return date(today.year + 1, month, 1)
    return date(today.year + (month < today.month), month, 1)
