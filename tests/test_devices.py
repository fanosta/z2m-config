import json
from pathlib import Path

import pytest
from pydantic import TypeAdapter

from z2m_config import devices as dev

FIXTURES = Path(__file__).parent / "fixtures"
DEVICES = json.loads((FIXTURES / "devices.json").read_text())
GROUPS = json.loads((FIXTURES / "groups.json").read_text())
INFO = json.loads((FIXTURES / "info.json").read_text())

COLOR = "0x0017880103a95772"  # Dining Table 1, color ambiance
WHITE = "0x001788010db81885"  # Toilet Light, white only
THERMOSTAT = "0xa4c138251ab7ffff"  # Living Room Heating, TP-WGZBA
DIMMER = "0x001788010d2a5d00"  # Storage Dimmer, Philips but no light

changes_adapter = TypeAdapter(list[dev.Change])


def by_ieee(ieee):
    return next(d for d in DEVICES if d["ieee_address"] == ieee)


def test_discovery():
    assert {d["ieee_address"] for d in DEVICES if dev.is_hue_bulb(d)} == {COLOR, WHITE}
    assert [d["ieee_address"] for d in DEVICES if dev.is_thermostat(d)] == [THERMOSTAT]


def test_lights_view():
    state = {"Dining Table 1": {"power_on_behavior": "previous", "linkquality": 120}}
    view = dev.lights_view(DEVICES, GROUPS, INFO, state)
    rows = {r["ieee"]: r for r in view["devices"]}
    assert set(rows) == {COLOR, WHITE}

    color = rows[COLOR]["cells"]
    assert color["attr:power_on_behavior"]["value"] == "previous"
    assert color["attr:power_on_behavior"]["field"]["values"] == ["off", "on", "toggle", "previous"]
    assert color["attr:color_temp_startup"]["field"]["value_min"] == 153
    assert color["option:optimistic"]["value"] is True
    assert color["option:transition"] == {
        "field": color["option:transition"]["field"], "value": None, "default": 0.4}
    assert rows[COLOR]["lqi"] == 120

    white = rows[WHITE]["cells"]
    assert white["attr:color_temp_startup"] is None
    assert white["attr:power_on_behavior"]["value"] is None

    groups = {g["name"]: g for g in view["groups"]}
    assert groups["Lights minus Hallway"]["cells"]["option:optimistic"]["value"] is False
    assert groups["Dining Table"]["cells"]["option:retain"]["value"] is True
    assert groups["Living Room"]["cells"]["option:retain"]["value"] is None
    assert groups["Dining Table"]["members"] == 4


def test_thermostats_view():
    schedules = {THERMOSTAT: {"1": {d: "00:00/20" for d in dev.schedule.DAYS}}}
    [t] = dev.thermostats_view(DEVICES, {"Living Room Heating": {"schedule_active_group": "1"}},
                               schedules, {(THERMOSTAT, "2")})
    assert [s["title"] for s in t["sections"]] == ["Heating", "Protection", "Display", "Radar"]
    heating = {f["field"]["property"]: f["field"] for f in t["sections"][0]["fields"]}
    assert heating["system_mode"]["values"] == ["off", "auto", "heat"]  # nested in climate
    display = {f["field"]["property"]: f["field"] for f in t["sections"][2]["fields"]}
    assert "pattern" in display["night_mode_period"]
    assert t["schedule"]["active_group"] == "1"
    assert t["schedule"]["groups"]["2"] is None
    assert t["schedule"]["loading"] == ["2"]
    assert "radar_detection" in dev.thermostat_get_keys(by_ieee(THERMOSTAT))


def test_plan_ops_batches_per_target():
    changes = changes_adapter.validate_python([
        {"kind": "device_attr", "ieee": COLOR, "key": "power_on_behavior", "value": "off"},
        {"kind": "device_attr", "ieee": COLOR, "key": "color_temp_startup", "value": 366},
        {"kind": "device_option", "ieee": COLOR, "key": "transition", "value": 0.5},
        {"kind": "device_option", "ieee": COLOR, "key": "optimistic", "value": False},
        {"kind": "group_option", "id": 2, "key": "retain", "value": False},
        {"kind": "schedule", "ieee": THERMOSTAT, "group": "2",
         "days": {"monday": "07:00/23 00:00/20.0"}},
        {"kind": "schedule", "ieee": THERMOSTAT, "group": "2", "days": {"tuesday": "00:00/19"}},
        {"kind": "device_attr", "ieee": THERMOSTAT, "key": "child_lock", "value": "LOCK"},
    ])
    ops, errors = dev.plan_ops(changes, DEVICES, GROUPS)
    assert errors == {}
    got = {(op.kind, op.target, op.group): (op.payload, op.indices) for op in ops}
    assert got == {
        ("set", COLOR, None): ({"power_on_behavior": "off", "color_temp_startup": 366}, [0, 1]),
        ("device_options", COLOR, None): ({"transition": 0.5, "optimistic": False}, [2, 3]),
        ("group_options", 2, None): ({"retain": False}, [4]),
        ("schedule", THERMOSTAT, "2"): ({"weekly_schedule_monday": "00:00/20 07:00/23",
                                         "weekly_schedule_tuesday": "00:00/19"}, [5, 6]),
        ("set", THERMOSTAT, None): ({"child_lock": "LOCK"}, [7]),
    }


@pytest.mark.parametrize("change, error", [
    ({"kind": "device_attr", "ieee": COLOR, "key": "power_on_behavior", "value": "maybe"}, "not one of"),
    ({"kind": "device_attr", "ieee": COLOR, "key": "color_temp_startup", "value": 600}, "above maximum"),
    ({"kind": "device_attr", "ieee": COLOR, "key": "color_temp_startup", "value": True}, "not a number"),
    ({"kind": "device_attr", "ieee": WHITE, "key": "color_temp_startup", "value": 300}, "not editable"),
    ({"kind": "device_attr", "ieee": COLOR, "key": "state", "value": "ON"}, "not editable"),
    ({"kind": "device_attr", "ieee": THERMOSTAT, "key": "factory_reset", "value": "reset"}, "not editable"),
    ({"kind": "device_attr", "ieee": THERMOSTAT, "key": "child_lock", "value": True}, "must be"),
    ({"kind": "device_attr", "ieee": THERMOSTAT, "key": "night_mode_period", "value": "1-2"}, "format"),
    ({"kind": "device_option", "ieee": DIMMER, "key": "optimistic", "value": False}, "not editable"),
    ({"kind": "group_option", "id": 99, "key": "retain", "value": True}, "unknown group"),
    ({"kind": "schedule", "ieee": COLOR, "group": "1", "days": {"monday": "00:00/20"}}, "no editable"),
    ({"kind": "schedule", "ieee": THERMOSTAT, "group": "1", "days": {"monday": "06:00/20"}}, "monday"),
    ({"kind": "device_attr", "ieee": "0xdead", "key": "x", "value": 1}, "unknown device"),
])
def test_plan_ops_rejects(change, error):
    ops, errors = dev.plan_ops(changes_adapter.validate_python([change]), DEVICES, GROUPS)
    assert ops == []
    assert error in errors[0]
