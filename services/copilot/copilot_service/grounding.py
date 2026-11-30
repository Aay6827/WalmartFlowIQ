"""Grounding check: every number and date in an answer must come from the tool results.

This catches fabricated figures; it does not prove the wording is right. A number counts as
grounded when it equals a source value after rounding to the digits shown (or the source
value times 100, for percentages).
"""
from __future__ import annotations

import json
import re

IDENT_RE = re.compile(r"\b[A-Za-z][\w\-]*\d[\w\-]*")       # ITEM-001, p50, model versions
DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
NUM_RE = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")


def _strip(text: str) -> str:
    return IDENT_RE.sub(" ", text)


def dates_in(text: str) -> set[str]:
    return set(DATE_RE.findall(text))


def numbers_in(text: str) -> list[str]:
    return NUM_RE.findall(DATE_RE.sub(" ", _strip(text)))


def _leaf_numbers(value, out: list[float]) -> None:
    if isinstance(value, bool):
        return
    if isinstance(value, (int, float)):
        out.append(float(value))
    elif isinstance(value, dict):
        for v in value.values():
            _leaf_numbers(v, out)
    elif isinstance(value, (list, tuple)):
        for v in value:
            _leaf_numbers(v, out)


def allowed_values(*sources) -> tuple[list[float], set[str]]:
    """Numbers and dates that an answer may use, collected from JSON-like sources."""
    nums: list[float] = []
    dates: set[str] = set()
    for src in sources:
        _leaf_numbers(src, nums)
        blob = src if isinstance(src, str) else json.dumps(src, default=str)
        dates |= dates_in(blob)
        nums.extend(float(n.replace(",", "")) for n in numbers_in(blob))
    return nums, dates


def _matches(shown: str, allowed: list[float]) -> bool:
    value = float(shown.replace(",", ""))
    digits = len(shown.split(".")[1]) if "." in shown else 0
    for a in allowed:
        if abs(round(a, digits) - value) < 1e-9 or abs(round(a * 100, digits) - value) < 1e-9:
            return True
    return False


def ungrounded(answer: str, *sources) -> list[str]:
    """Numbers and dates in the answer that none of the sources support."""
    nums, dates = allowed_values(*sources)
    bad = [d for d in sorted(dates_in(answer)) if d not in dates]
    bad += [n for n in numbers_in(answer) if not _matches(n, nums)]
    return bad
