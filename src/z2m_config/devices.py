"""Device discovery, view models and change validation (no MQTT I/O here)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

from . import schedule

# --- field metadata ------------------------------------------------------------
#
# A "field" is the subset of a zigbee2mqtt expose/option definition the frontend
# needs to render a control: property, label, type (enum/binary/numeric/text),
# description, values, value_min/max/step, unit, value_on/off, pattern.

_FIELD_KEYS = ("property", "label", "type", "description", "values", "value_min",
               "value_max", "value_step", "unit", "value_on", "value_off")

ACCESS_SET = 0b010
ACCESS_GET = 0b100

# Generic zigbee2mqtt entity options that are not part of a device definition.
# https://www.zigbee2mqtt.io/guide/configuration/devices-groups.html
GENERIC_OPTIONS: dict[str, dict[str, Any]] = {
    "optimistic": {"property": "optimistic", "label": "Optimistic", "type": "binary",
                   "value_on": True, "value_off": False,
                   "description": "Publish optimistic state after a set command (default true)."},
    "retain": {"property": "retain", "label": "Retain", "type": "binary",
               "value_on": True, "value_off": False,
               "description": "Retain MQTT messages of this entity (default false)."},
}
OPTION_DEFAULTS: dict[str, Any] = {"optimistic": True, "retain": False,
                                   "hue_native_control": False, "transition": 0}

HUE_ATTRS = ("power_on_behavior", "color_temp_startup")
HUE_OPTIONS = ("optimistic", "transition", "hue_native_control")
GROUP_OPTIONS = ("optimistic", "retain")
SHORT_LABELS = {"power_on_behavior": "Power on", "color_temp_startup": "Startup CT",
                "hue_native_control": "Hue native"}

_PERIOD = r"^([01]\d|2[0-3]):[0-5]\d-([01]\d|2[0-3]):[0-5]\d$"
PATTERNS = {"night_mode_period": _PERIOD, "radar_do_not_disturb_period": _PERIOD}

# Long-term thermostat settings per model, grouped into UI sections. Day-to-day
# controls (setpoint, temporary mode), relay wiring, factory reset and pairing
# are deliberately left out.
THERMOSTATS: dict[str, list[tuple[str, list[str]]]] = {
    "TP-WGZBA": [
        ("Heating", ["system_mode", "schedule_active_group", "local_temperature_calibration",
                     "temperature_sensor_select", "hysteresis_low", "hysteresis_high"]),
        ("Protection", ["frost_protection_temperature", "open_window", "child_lock",
                        "ntc_overheat_protection", "ntc_overheat_protection_temperature"]),
        ("Display", ["standby_brightness", "active_brightness", "night_mode",
                     "night_mode_period", "night_brightness"]),
        ("Radar", ["radar_detection", "radar_sensitivity", "radar_do_not_disturb",
                   "radar_do_not_disturb_period"]),
    ],
}
SCHEDULE_GROUPS = ("1", "2", "3")


def make_field(definition: dict[str, Any]) -> dict[str, Any]:
    f = {k: definition[k] for k in _FIELD_KEYS if k in definition}
    f.setdefault("label", f["property"].replace("_", " ").capitalize())
    if f["property"] in PATTERNS:
        f["pattern"] = PATTERNS[f["property"]]
    return f


def find_expose(exposes: list[dict[str, Any]], prop: str) -> dict[str, Any] | None:
    for e in exposes:
        if e.get("property") == prop:
            return e
        if found := find_expose(e.get("features") or [], prop):
            return found
    return None


def _definition(device: dict[str, Any]) -> dict[str, Any]:
    return device.get("definition") or {}


def attr_field(device: dict[str, Any], prop: str) -> dict[str, Any] | None:
    """Field for a settable device attribute, or None if unsupported."""
    e = find_expose(_definition(device).get("exposes") or [], prop)
    if e is None or not e.get("access", 0) & ACCESS_SET:
        return None
    return make_field(e)


def option_field(device: dict[str, Any] | None, prop: str) -> dict[str, Any] | None:
    """Field for a zigbee2mqtt option (device-specific or generic)."""
    if device is not None:
        for o in _definition(device).get("options") or []:
            if (o.get("property") or o.get("name")) == prop:
                return make_field(o)
    if prop in GENERIC_OPTIONS:
        return dict(GENERIC_OPTIONS[prop])
    return None


def is_hue_bulb(device: dict[str, Any]) -> bool:
    """A Philips Hue device that exposes a light."""
    d = _definition(device)
    if (d.get("vendor") or "").lower() != "philips":
        return False
    return any(e.get("type") == "light" for e in d.get("exposes") or [])


def is_thermostat(device: dict[str, Any]) -> bool:
    return _definition(device).get("model") in THERMOSTATS


def _config(info: dict[str, Any]) -> dict[str, Any]:
    return (info or {}).get("config") or {}


def option_default(info: dict[str, Any], prop: str) -> Any:
    return (_config(info).get("device_options") or {}).get(prop, OPTION_DEFAULTS.get(prop))


def hue_attr_keys(device: dict[str, Any]) -> list[str]:
    """Hue attributes that can be read back with /get."""
    keys = []
    for prop in HUE_ATTRS:
        e = find_expose(_definition(device).get("exposes") or [], prop)
        if e is not None and e.get("access", 0) & ACCESS_GET:
            keys.append(prop)
    return keys


def thermostat_settings(device: dict[str, Any]) -> list[tuple[str, list[dict[str, Any]]]]:
    sections = []
    for title, props in THERMOSTATS.get(_definition(device).get("model") or "", []):
        fields = [f for p in props if (f := attr_field(device, p)) is not None]
        if fields:
            sections.append((title, fields))
    return sections


def thermostat_get_keys(device: dict[str, Any]) -> list[str]:
    exposes = _definition(device).get("exposes") or []
    return [f["property"] for _, fields in thermostat_settings(device) for f in fields
            if (find_expose(exposes, f["property"]) or {}).get("access", 0) & ACCESS_GET]


# --- views -------------------------------------------------------------------------

def _columns(kind: str, props: tuple[str, ...]) -> list[dict[str, str]]:
    return [{"id": f"{kind}:{p}", "kind": kind, "key": p,
             "label": SHORT_LABELS.get(p, p.replace("_", " ").capitalize())} for p in props]


def lights_view(devices: list[dict], groups: list[dict], info: dict,
                state: dict[str, dict]) -> dict[str, Any]:
    cfg_devices = _config(info).get("devices") or {}
    cfg_groups = _config(info).get("groups") or {}

    rows = []
    for d in sorted(filter(is_hue_bulb, devices), key=lambda d: d.get("friendly_name", "")):
        ieee, name = d["ieee_address"], d.get("friendly_name", d["ieee_address"])
        st = state.get(name, {})
        explicit = cfg_devices.get(ieee) or {}
        cells: dict[str, dict | None] = {}
        for p in HUE_ATTRS:
            f = attr_field(d, p)
            cells[f"attr:{p}"] = None if f is None else {"field": f, "value": st.get(p)}
        for p in HUE_OPTIONS:
            f = option_field(d, p)
            cells[f"option:{p}"] = None if f is None else {
                "field": f, "value": explicit.get(p), "default": option_default(info, p)}
        rows.append({"ieee": ieee, "name": name,
                     "model": _definition(d).get("model"),
                     "description": _definition(d).get("description"),
                     "firmware": d.get("software_build_id"),
                     "lqi": st.get("linkquality"),
                     "cells": cells})

    group_rows = []
    for g in sorted(groups, key=lambda g: g.get("friendly_name", "")):
        explicit = cfg_groups.get(str(g["id"])) or {}
        cells = {f"option:{p}": {"field": option_field(None, p), "value": explicit.get(p),
                                 "default": OPTION_DEFAULTS.get(p)} for p in GROUP_OPTIONS}
        group_rows.append({"id": g["id"], "name": g.get("friendly_name", str(g["id"])),
                           "members": len(g.get("members") or []), "cells": cells})

    return {"columns": _columns("attr", HUE_ATTRS) + _columns("option", HUE_OPTIONS),
            "devices": rows,
            "group_columns": _columns("option", GROUP_OPTIONS),
            "groups": group_rows}


def thermostats_view(devices: list[dict], state: dict[str, dict],
                     schedules: dict[str, dict[str, dict[str, str | None]]],
                     loading: set[tuple[str, str]]) -> list[dict[str, Any]]:
    out = []
    for d in sorted(filter(is_thermostat, devices), key=lambda d: d.get("friendly_name", "")):
        ieee, name = d["ieee_address"], d.get("friendly_name", d["ieee_address"])
        st = state.get(name, {})
        sp = attr_field(d, "occupied_heating_setpoint") or {}
        out.append({
            "ieee": ieee, "name": name, "model": _definition(d).get("model"),
            "sections": [{"title": title,
                          "fields": [{"field": f, "value": st.get(f["property"])} for f in fields]}
                         for title, fields in thermostat_settings(d)],
            "schedule": {
                "active_group": st.get("schedule_active_group"),
                "groups": {g: (schedules.get(ieee) or {}).get(g) for g in SCHEDULE_GROUPS},
                "loading": [g for g in SCHEDULE_GROUPS if (ieee, g) in loading],
                "temp": {"min": schedule.TEMP_MIN, "max": schedule.TEMP_MAX,
                         "step": sp.get("value_step", 0.5)},
            },
        })
    return out


# --- changes -----------------------------------------------------------------------

Value = str | int | float | bool


class DeviceAttr(BaseModel):
    kind: Literal["device_attr"]
    ieee: str
    key: str
    value: Value


class DeviceOption(BaseModel):
    kind: Literal["device_option"]
    ieee: str
    key: str
    value: Value


class GroupOption(BaseModel):
    kind: Literal["group_option"]
    id: int
    key: str
    value: Value


class Schedule(BaseModel):
    kind: Literal["schedule"]
    ieee: str
    group: Literal["1", "2", "3"]
    days: dict[schedule.Day, str]


Change = Annotated[DeviceAttr | DeviceOption | GroupOption | Schedule, Field(discriminator="kind")]


class ChangeError(ValueError):
    pass


def check_value(f: dict[str, Any], value: Value) -> Value:
    """Validate ``value`` against field metadata; returns the value to send."""
    match f["type"]:
        case "enum":
            if value not in f.get("values", []):
                raise ChangeError(f"{value!r} not one of {f.get('values')}")
        case "binary":
            if value not in (f.get("value_on"), f.get("value_off")):
                raise ChangeError(f"{value!r} must be {f.get('value_on')!r} or {f.get('value_off')!r}")
        case "numeric":
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise ChangeError(f"{value!r} is not a number")
            if "value_min" in f and value < f["value_min"]:
                raise ChangeError(f"{value} below minimum {f['value_min']}")
            if "value_max" in f and value > f["value_max"]:
                raise ChangeError(f"{value} above maximum {f['value_max']}")
        case "text":
            if not isinstance(value, str):
                raise ChangeError(f"{value!r} is not text")
            if "pattern" in f and not re.match(f["pattern"], value):
                raise ChangeError(f"{value!r} has an invalid format")
        case other:
            raise ChangeError(f"unsupported field type {other!r}")
    return value


def editable_attr(device: dict[str, Any], prop: str) -> dict[str, Any] | None:
    if is_hue_bulb(device) and prop in HUE_ATTRS:
        return attr_field(device, prop)
    if is_thermostat(device):
        for _, fields in thermostat_settings(device):
            for f in fields:
                if f["property"] == prop:
                    return f
    return None


@dataclass
class Op:
    """One MQTT write covering one or more changes."""
    kind: Literal["set", "schedule", "device_options", "group_options"]
    target: str | int  # ieee address or group id
    payload: dict[str, Any] = field(default_factory=dict)
    indices: list[int] = field(default_factory=list)
    group: str | None = None  # schedule group for kind == "schedule"


def plan_ops(changes: list[Change], devices: list[dict],
             groups: list[dict]) -> tuple[list[Op], dict[int, str]]:
    """Validate changes and batch them into one write per target.

    Returns the ops and a map of change index -> validation error.
    """
    by_ieee = {d["ieee_address"]: d for d in devices}
    group_ids = {g["id"] for g in groups}
    ops: dict[tuple, Op] = {}
    errors: dict[int, str] = {}

    def add(key: tuple, op: Op, i: int, payload: dict[str, Any]) -> None:
        op = ops.setdefault(key, op)
        op.payload.update(payload)
        op.indices.append(i)

    for i, ch in enumerate(changes):
        try:
            if isinstance(ch, GroupOption):
                if ch.id not in group_ids:
                    raise ChangeError(f"unknown group {ch.id}")
                if ch.key not in GROUP_OPTIONS:
                    raise ChangeError(f"option {ch.key!r} is not editable")
                value = check_value(GENERIC_OPTIONS[ch.key], ch.value)
                add(("group_options", ch.id), Op("group_options", ch.id), i, {ch.key: value})
                continue

            dev = by_ieee.get(ch.ieee)
            if dev is None:
                raise ChangeError(f"unknown device {ch.ieee}")
            if isinstance(ch, DeviceAttr):
                f = editable_attr(dev, ch.key)
                if f is None:
                    raise ChangeError(f"attribute {ch.key!r} is not editable")
                add(("set", ch.ieee), Op("set", ch.ieee), i, {ch.key: check_value(f, ch.value)})
            elif isinstance(ch, DeviceOption):
                f = option_field(dev, ch.key) if is_hue_bulb(dev) and ch.key in HUE_OPTIONS else None
                if f is None:
                    raise ChangeError(f"option {ch.key!r} is not editable")
                add(("device_options", ch.ieee), Op("device_options", ch.ieee), i,
                    {ch.key: check_value(f, ch.value)})
            elif isinstance(ch, Schedule):
                if not is_thermostat(dev):
                    raise ChangeError(f"{ch.ieee} has no editable schedule")
                if not ch.days:
                    raise ChangeError("no days given")
                payload = {}
                for day, value in ch.days.items():
                    try:
                        payload[f"weekly_schedule_{day}"] = schedule.normalize(value)
                    except schedule.ScheduleError as e:
                        raise ChangeError(f"{day}: {e}") from None
                add(("schedule", ch.ieee, ch.group), Op("schedule", ch.ieee, group=ch.group),
                    i, payload)
        except ChangeError as e:
            errors[i] = str(e)

    return list(ops.values()), errors
