"""Thermostat weekly schedule strings (``"HH:mm/temp HH:mm/temp ..."``).

Validation mirrors ``parseSonoffTrvzbtScheduleString`` in
zigbee-herdsman-converters (src/devices/sonoff.ts), used by the SONOFF
TP-WGZBA: whitespace-separated transitions, at most 12 per day, the first one
at 00:00, temperatures 5-30 with up to two decimals.
"""

from __future__ import annotations

import re
from typing import Literal, get_args

Day = Literal["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
DAYS: tuple[Day, ...] = get_args(Day)
MAX_TRANSITIONS = 12
TEMP_MIN = 5.0
TEMP_MAX = 30.0

_TRANSITION = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)/(\d+(?:\.\d{1,2})?)$")

Transition = tuple[int, float]  # (minutes since midnight, temperature)


class ScheduleError(ValueError):
    pass


def parse(value: str) -> list[Transition]:
    """Parse and validate a schedule string; transitions are returned sorted."""
    tokens = value.split()
    if not tokens:
        raise ScheduleError("schedule is empty")

    transitions: list[Transition] = []
    for token in tokens:
        m = _TRANSITION.match(token)
        if m is None:
            raise ScheduleError(f"invalid transition {token!r}, expected HH:mm/temperature")
        temp = float(m.group(3))
        if not TEMP_MIN <= temp <= TEMP_MAX:
            raise ScheduleError(f"temperature {temp:g} outside {TEMP_MIN:g}-{TEMP_MAX:g}")
        transitions.append((int(m.group(1)) * 60 + int(m.group(2)), temp))

    # The device pads read-back values to 12 transitions by repeating the last
    # one, so exact duplicates are dropped; conflicting duplicates are errors.
    transitions = sorted(set(transitions))
    if len(transitions) > MAX_TRANSITIONS:
        raise ScheduleError(f"at most {MAX_TRANSITIONS} transitions per day")
    times = [t for t, _ in transitions]
    if len(set(times)) != len(times):
        raise ScheduleError("duplicate transition times")
    if times[0] != 0:
        raise ScheduleError("first transition must start at 00:00")
    return transitions


def to_str(transitions: list[Transition]) -> str:
    return " ".join(f"{t // 60:02d}:{t % 60:02d}/{temp:g}" for t, temp in sorted(transitions))


def normalize(value: str) -> str:
    return to_str(parse(value))


def equal(a: str | None, b: str | None) -> bool:
    """Compare two schedule strings semantically (order, trailing zeros)."""
    if a is None or b is None:
        return a is b
    try:
        return parse(a) == parse(b)
    except ScheduleError:
        return a.split() == b.split()
