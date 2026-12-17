"""Checks done by code, not by a model: every figure in an answer must appear in its sources."""

from __future__ import annotations

import re

NUMBER = re.compile(r"(?<![\w.])(?:₹|rs\.?|inr|\$|usd)?\s?\d[\d,]*(?:\.\d+)?\s?(?:%|cr(?:ore)?s?|lakhs?|lacs?|mn|million|bn|billion|k)?",
                    re.I)


def numbers(text: str) -> list[str]:
    """Figures worth checking: amounts, percentages, multi-digit numbers. Not 1-2 digit counts or list numbers."""
    out = []
    for m in NUMBER.finditer(text):
        raw = m.group(0).strip()
        digits = re.sub(r"[^\d.]", "", raw).strip(".")
        if not digits:
            continue
        has_unit = bool(re.search(r"%|₹|rs|inr|\$|usd|cr|lakh|lac|mn|million|bn|billion|k$", raw, re.I))
        significant = len(digits.replace(".", "").lstrip("0")) >= 3 or has_unit or "." in digits
        if significant and not re.fullmatch(r"(19|20)\d\d", digits):  # years are rarely the risky part
            out.append(raw)
    return list(dict.fromkeys(out))


def _plain(text: str) -> str:
    return re.sub(r"(?<=\d),(?=\d)", "", text).replace(" ", "").lower()


def unverified(answer_text: str, sources: list[str]) -> list[str]:
    """Figures in `answer_text` that do not appear in any of `sources`."""
    pool = _plain(" ".join(sources))
    missing = []
    for raw in numbers(answer_text):
        core = re.sub(r"[^\d.]", "", raw.replace(",", "")).strip(".")
        variants = {core, core.rstrip("0").rstrip(".") if "." in core else core}
        if not any(v and v in pool for v in variants):
            missing.append(raw)
    return missing


def flatten(value) -> str:
    """All text inside a generated JSON document."""
    if isinstance(value, dict):
        return "\n".join(flatten(v) for v in value.values())
    if isinstance(value, list):
        return "\n".join(flatten(v) for v in value)
    return str(value) if value is not None else ""


ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
TENS = "zero ten twenty thirty forty fifty sixty seventy eighty ninety".split()


def _words(n: int) -> str:
    if n < 20:
        return ONES[n]
    if n < 100:
        return TENS[n // 10] + ("" if n % 10 == 0 else "-" + ONES[n % 10])
    if n < 1000:
        return ONES[n // 100] + " hundred" + ("" if n % 100 == 0 else " and " + _words(n % 100))
    for size, name in ((10**7, "crore"), (10**5, "lakh"), (10**3, "thousand")):
        if n >= size:
            return _words(n // size) + " " + name + ("" if n % size == 0 else " " + _words(n % size))
    return str(n)


def rupees_in_words(amount: float) -> str:
    """Indian numbering, as written on invoices: 'Rupees one lakh twenty thousand and fifty paise only'."""
    rupees = int(round(amount * 100)) // 100
    paise = int(round(amount * 100)) % 100
    text = "Rupees " + _words(rupees)
    if paise:
        text += " and " + _words(paise) + " paise"
    return text[0].upper() + text[1:] + " only"
