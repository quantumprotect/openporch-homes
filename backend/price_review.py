"""Auto price review helpers for newly added Openporch Homes listings."""
from __future__ import annotations

import random

AUTO_PRICE_REVIEW_MODES = ("subtract", "add")
AUTO_PRICE_REVIEW_STEPS = (50, 100)
AUTO_PRICE_REVIEW_KEYS = (
    "auto_price_review_enabled",
    "auto_price_review_mode",
    "auto_price_review_step",
    "auto_price_review_min",
    "auto_price_review_max",
    "auto_price_review_floor_min",
    "auto_price_review_floor_max",
)
DEFAULT_AUTO_PRICE_REVIEW = {
    "auto_price_review_enabled": "0",
    "auto_price_review_mode": "subtract",
    "auto_price_review_step": "50",
    "auto_price_review_min": "50",
    "auto_price_review_max": "200",
    "auto_price_review_floor_min": "1800",
    "auto_price_review_floor_max": "1950",
}
RENT_FLOOR = 50
RENT_MIN_POSITIVE = 1
FLOOR_MIN_ALLOWED = 50


def _flag_enabled(value):
    if value in {True, 1, "1", "true", "on", "yes"}:
        return True
    if value in {False, 0, "0", "false", "off", "no", ""}:
        return False
    return str(value or "").strip().lower() not in {"0", "false", "off", "no", ""}


def normalize_auto_price_review_enabled(value):
    return "1" if _flag_enabled(value) else "0"


def normalize_auto_price_review_mode(value):
    mode = str(value or "").strip().lower()
    if mode not in AUTO_PRICE_REVIEW_MODES:
        raise ValueError("auto_price_review_mode must be subtract or add.")
    return mode


def _parse_positive_int(value, label):
    if isinstance(value, bool) or value is None or value == "":
        raise ValueError(f"{label} must be a positive integer.")
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError(f"{label} must be a positive integer.")
        number = int(value)
    elif isinstance(value, int):
        number = value
    else:
        text = str(value).strip().replace(",", "").replace("$", "")
        if not text or not text.isdigit():
            raise ValueError(f"{label} must be a positive integer.")
        number = int(text)
    if number <= 0:
        raise ValueError(f"{label} must be a positive integer.")
    return number


def normalize_auto_price_review_step(value):
    step = _parse_positive_int(value, "auto_price_review_step")
    if step not in AUTO_PRICE_REVIEW_STEPS:
        raise ValueError("auto_price_review_step must be 50 or 100.")
    return step


def auto_price_review_amounts(step, minimum, maximum):
    step = normalize_auto_price_review_step(step)
    minimum = _parse_positive_int(minimum, "auto_price_review_min")
    maximum = _parse_positive_int(maximum, "auto_price_review_max")
    if minimum < step:
        raise ValueError("auto_price_review_min must be at least the selected step.")
    if maximum < minimum:
        raise ValueError("auto_price_review_max must be greater than or equal to auto_price_review_min.")
    if minimum % step or maximum % step:
        raise ValueError("auto_price_review_min and auto_price_review_max must be multiples of the selected step.")
    return list(range(minimum, maximum + 1, step))


def auto_price_review_floor_amounts(step, floor_min, floor_max):
    step = normalize_auto_price_review_step(step)
    floor_min = _parse_positive_int(floor_min, "auto_price_review_floor_min")
    floor_max = _parse_positive_int(floor_max, "auto_price_review_floor_max")
    if floor_min < FLOOR_MIN_ALLOWED:
        raise ValueError("auto_price_review_floor_min must be at least 50.")
    if floor_max < floor_min:
        raise ValueError("auto_price_review_floor_max must be greater than or equal to auto_price_review_floor_min.")
    start = ((floor_min + step - 1) // step) * step
    amounts = list(range(start, floor_max + 1, step)) if start <= floor_max else []
    if not amounts:
        raise ValueError(
            "auto_price_review_floor_min and auto_price_review_floor_max must include at least one "
            f"${step} multiple."
        )
    return amounts


def normalize_auto_price_review_settings(payload, current=None):
    source = dict(DEFAULT_AUTO_PRICE_REVIEW)
    if current:
        source.update({key: current.get(key, source[key]) for key in AUTO_PRICE_REVIEW_KEYS})
    incoming = payload if isinstance(payload, dict) else {}
    for key in AUTO_PRICE_REVIEW_KEYS:
        if key in incoming:
            source[key] = incoming[key]
    enabled = normalize_auto_price_review_enabled(source.get("auto_price_review_enabled"))
    mode = normalize_auto_price_review_mode(source.get("auto_price_review_mode"))
    step = normalize_auto_price_review_step(source.get("auto_price_review_step"))
    minimum = _parse_positive_int(source.get("auto_price_review_min"), "auto_price_review_min")
    maximum = _parse_positive_int(source.get("auto_price_review_max"), "auto_price_review_max")
    auto_price_review_amounts(step, minimum, maximum)
    floor_min = _parse_positive_int(source.get("auto_price_review_floor_min"), "auto_price_review_floor_min")
    floor_max = _parse_positive_int(source.get("auto_price_review_floor_max"), "auto_price_review_floor_max")
    auto_price_review_floor_amounts(step, floor_min, floor_max)
    return {
        "auto_price_review_enabled": enabled,
        "auto_price_review_mode": mode,
        "auto_price_review_step": str(step),
        "auto_price_review_min": str(minimum),
        "auto_price_review_max": str(maximum),
        "auto_price_review_floor_min": str(floor_min),
        "auto_price_review_floor_max": str(floor_max),
    }


def coerce_auto_price_review_settings(payload):
    try:
        return normalize_auto_price_review_settings(payload)
    except ValueError:
        return dict(DEFAULT_AUTO_PRICE_REVIEW)


def pick_auto_price_review_amount(step, minimum, maximum, rng=None):
    amounts = auto_price_review_amounts(step, minimum, maximum)
    chooser = rng.choice if rng is not None else random.choice
    amount = chooser(amounts)
    if amount not in amounts:
        raise ValueError("Auto price review selected an amount outside the allowed range.")
    return int(amount)


def pick_auto_price_review_floor_amount(step, floor_min, floor_max, rng=None):
    amounts = auto_price_review_floor_amounts(step, floor_min, floor_max)
    chooser = rng.choice if rng is not None else random.choice
    amount = chooser(amounts)
    if amount not in amounts:
        raise ValueError("Auto price review selected a fallback rent outside the allowed range.")
    return int(amount)


def _clean_rent(value):
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    if number.is_integer():
        return int(number)
    return number


def apply_auto_price_review(rent, settings, rng=None):
    """Adjust a newly added official rent. Returns None when review should be skipped."""
    normalized = coerce_auto_price_review_settings(settings or {})
    if normalized["auto_price_review_enabled"] != "1":
        return None
    base = _clean_rent(rent)
    if base is None:
        return None
    amount = pick_auto_price_review_amount(
        normalized["auto_price_review_step"],
        normalized["auto_price_review_min"],
        normalized["auto_price_review_max"],
        rng=rng,
    )
    mode = normalized["auto_price_review_mode"]
    if mode == "add":
        adjusted = base + amount
    else:
        floor = RENT_FLOOR if base >= RENT_FLOOR else RENT_MIN_POSITIVE
        adjusted = max(floor, base - amount)
        if adjusted <= 0:
            adjusted = RENT_MIN_POSITIVE
    if isinstance(adjusted, float) and adjusted.is_integer():
        adjusted = int(adjusted)
    floor_min = int(normalized["auto_price_review_floor_min"])
    if adjusted < floor_min:
        adjusted = pick_auto_price_review_floor_amount(
            normalized["auto_price_review_step"],
            normalized["auto_price_review_floor_min"],
            normalized["auto_price_review_floor_max"],
            rng=rng,
        )
    actual = adjusted - base
    if isinstance(actual, float) and actual.is_integer():
        actual = int(actual)
    return {
        "rent_price": adjusted,
        "price_review_base_rent": base,
        "price_review_adjustment": actual,
        "price_review_amount": amount,
        "price_review_mode": mode,
    }
