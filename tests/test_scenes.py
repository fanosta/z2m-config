import asyncio
import json
from typing import Any

import pytest

from z2m_config import devices as dev
from z2m_config import z2m
from z2m_config.presets import PresetData


def light(name: str, ieee: str, features: list[str], ct=(153, 454), scenes=None) -> dict[str, Any]:
    feats = [{"name": f, **({"value_min": ct[0], "value_max": ct[1]} if f == "color_temp" else {})}
             for f in features]
    return {"ieee_address": ieee, "friendly_name": name,
            "definition": {"vendor": "Philips", "model": "x",
                           "exposes": [{"type": "light", "features": feats}]},
            "endpoints": {"11": {"scenes": scenes or []}}}


COLOR = light("A Color", "0x01", ["state", "brightness", "color_temp", "color_xy"])
CT = light("B Ambiance", "0x02", ["state", "brightness", "color_temp"], ct=(153, 454))
DIM = light("C White", "0x03", ["state", "brightness"], scenes=[{"id": 2, "name": "Dimmed"}])
REMOTE = {"ieee_address": "0x04", "friendly_name": "Remote",
          "definition": {"vendor": "Philips", "exposes": [{"type": "enum", "property": "action"}]}}
DEVICES = [DIM, REMOTE, CT, COLOR]
GROUP = {"id": 5, "friendly_name": "Living", "scenes": [{"id": 3, "name": "Rest"}],
         "members": [{"ieee_address": d["ieee_address"], "endpoint": 11} for d in DEVICES]}

PRESETS = PresetData.model_validate({
    "categories": [{"id": "c", "name": "Defaults"}],
    "presets": [
        {"id": "p2", "categoryId": "c", "name": "Two", "bri": 255, "img": "x.jpeg",
         "lights": [{"x": 0.6, "y": 0.35}, {"x": 0.3127, "y": 0.329}]},
    ],
})


def test_capability():
    assert dev.light_capability(COLOR) == ("color", (153, 454))
    assert dev.light_capability(CT) == ("color_temp", (153, 454))
    assert dev.light_capability(DIM) == ("brightness", None)
    assert dev.light_capability(REMOTE) is None


def test_xy_to_mired():
    assert abs(dev.xy_to_mired(0.3127, 0.3290) - 154) <= 3  # D65 ≈ 6500 K
    assert abs(dev.xy_to_mired(0.4476, 0.4074) - 351) <= 5  # illuminant A ≈ 2856 K
    assert dev.xy_to_mired(0.7, 0.3, 153, 454) == 454  # deep red: warmest the bulb can do
    assert dev.xy_to_mired(0.15, 0.06, 153, 454) == 153  # deep blue: coldest


def test_group_lights_sorted_without_non_lights():
    assert [d["friendly_name"] for d in dev.group_lights(GROUP, DEVICES)] == ["A Color", "B Ambiance", "C White"]


def test_preset_states_per_capability_and_wrap():
    lights = dev.group_lights(GROUP, DEVICES)
    out = dev.preset_states(lights, PRESETS.presets[0])
    assert [n for n, _ in out] == ["A Color", "B Ambiance", "C White"]
    a, b, c = (s for _, s in out)
    assert a == {"state": "ON", "brightness": 254, "color": {"x": 0.6, "y": 0.35}}
    assert abs(b["color_temp"] - 154) <= 3 and "color" not in b  # second colour (D65)
    assert c == {"state": "ON", "brightness": 254}  # third light wraps, dimmable only
    assert dev.preset_states([COLOR], PRESETS.presets[0], brightness=10)[0][1]["brightness"] == 10


def test_state_matches():
    target = {"state": "ON", "brightness": 10, "color": {"x": 0.6, "y": 0.35}}
    assert dev.state_matches({**target, "color": {"x": 0.6001, "y": 0.3499, "hue": 5}, "linkquality": 9}, target)
    assert not dev.state_matches({**target, "brightness": 11}, target)
    assert not dev.state_matches({**target, "color": {"x": 0.5, "y": 0.35}}, target)
    assert not dev.state_matches({"state": "ON", "brightness": 10}, target)


def test_light_view():
    group = dev.light_view("Living", DEVICES, [GROUP])
    assert group is not None and group["kind"] == "group" and group["id"] == 5
    assert group["scenes"] == [{"id": 3, "name": "Rest"}]
    assert [m["capability"] for m in group["members"]] == ["color", "color_temp", "brightness"]
    single = dev.light_view("C White", DEVICES, [GROUP])
    assert single is not None and single["kind"] == "device" and single["scenes"] == [{"id": 2, "name": "Dimmed"}]
    assert dev.light_view("Remote", DEVICES, [GROUP]) is None


def plan(change: dict[str, Any], presets: PresetData | None = PRESETS):
    from pydantic import TypeAdapter
    ch = TypeAdapter(dev.Change).validate_python(change)
    return dev.plan_ops([ch], DEVICES, [GROUP], presets)


def test_plan_scene_add_group():
    ops, errors = plan({"kind": "scene_add", "id": 5, "scene": 4, "name": "Two", "preset": "p2"})
    assert errors == {}
    (op,) = ops
    assert op.kind == "scene_add" and op.target == 5 and op.indices == [0]
    assert [n for n, _ in op.payload["lights"]] == ["A Color", "B Ambiance", "C White"]
    assert op.payload["name"] == "Two" and op.payload["group_id"] == 5


@pytest.mark.parametrize("change, error", [
    ({"kind": "scene_add", "id": 9, "scene": 1, "name": "x", "preset": "p2"}, "unknown group"),
    ({"kind": "scene_add", "id": 5, "scene": 1, "name": "x", "preset": "nope"}, "unknown preset"),
    ({"kind": "scene_add", "ieee": "0x04", "scene": 1, "name": "x", "preset": "p2"}, "not a light"),
])
def test_plan_scene_errors(change, error):
    ops, errors = plan(change)
    assert ops == [] and error in errors[0]


def test_plan_scene_add_without_presets():
    _, errors = plan({"kind": "scene_add", "id": 5, "scene": 1, "name": "x", "preset": "p2"}, None)
    assert "not available" in errors[0]


@pytest.mark.parametrize("change", [
    {"kind": "scene_add", "id": 5, "scene": 0, "name": "x", "preset": "p2"},  # scene 0 reserved
    {"kind": "scene_remove", "scene": 1},  # no target
    {"kind": "scene_remove", "id": 5, "ieee": "0x01", "scene": 1},  # two targets
])
def test_scene_change_validation(change):
    with pytest.raises(ValueError):
        plan(change)


# --- MQTT ------------------------------------------------------------------------------


class SceneClient:
    """Answers scene commands like zigbee2mqtt: optional error log, then bridge/groups."""

    def __init__(self, bridge: z2m.Z2M, error: str | None = None, groups: bool = True) -> None:
        self.bridge, self.error, self.groups = bridge, error, groups
        self.published: list[tuple[str, dict]] = []

    def publish(self, topic: str, body: str, qos: int = 0) -> None:
        self.published.append((topic, json.loads(body)))
        loop = asyncio.get_running_loop()
        if self.error:
            log = {"level": "error", "message": f"Publish 'set' 'scene_add' to 'A Color' failed: '{self.error}'"}
            loop.call_soon(self.bridge._handle, "zigbee2mqtt/bridge/logging", json.dumps(log).encode())
        if self.groups:
            loop.call_soon(self.bridge._handle, "zigbee2mqtt/bridge/groups", json.dumps([GROUP]).encode())


def scene_command(check=lambda: True, **client_args):
    async def main():
        bridge: Any = z2m.Z2M()
        bridge._loop = asyncio.get_running_loop()
        bridge._client = client = SceneClient(bridge, **client_args)
        result = await bridge.scene_command("A Color", {"scene_add": {"ID": 1}}, check, timeout=0.2)
        assert not bridge._groups_waiters and not bridge._waiters["A Color"]
        return result, client.published

    return asyncio.run(main())


def test_scene_command_ok():
    (ok, message), published = scene_command()
    assert ok and message == "ok"
    assert published == [("zigbee2mqtt/A Color/set", {"scene_add": {"ID": 1}})]


def test_scene_command_logged_error_wins():
    (ok, message), _ = scene_command(error="Status 'INSUFFICIENT_SPACE'")
    assert not ok and "INSUFFICIENT_SPACE" in message


def test_scene_command_check_fails():
    (ok, message), _ = scene_command(check=lambda: False)
    assert not ok and "does not list" in message


def test_scene_command_timeout():
    (ok, message), _ = scene_command(groups=False)
    assert not ok and "no confirmation" in message


# --- HTTP routes -------------------------------------------------------------------------

def client(monkeypatch: pytest.MonkeyPatch, presets_url: str | None = "https://ha.example/p.json"):
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    from z2m_config import app, presets
    from z2m_config.config import ScenePresets

    async def fetch(url: str) -> PresetData:
        assert url == presets_url
        return PRESETS

    monkeypatch.setattr(presets, "fetch", fetch)
    monkeypatch.setattr(app, "GET_SPACING", 0)
    stub: Any = SimpleNamespace(devices=DEVICES, groups=[GROUP], dry_run=False, recalled=[], published=[],
                                state={"A Color": {"state": "ON", "brightness": 80, "color_mode": "xy",
                                                   "color": {"x": 0.4, "y": 0.4}},
                                       "B Ambiance": {"state": "OFF", "brightness": 20}})
    stub.scene_recall = lambda name, scene: stub.recalled.append((name, scene)) or True
    stub.set = lambda name, payload: stub.published.append((name, payload)) or True

    async def set_and_confirm(name, payload, check):
        stub.published.append((name, payload))
        return check({**stub.state.get(name, {}), **payload}), "ok"

    async def scene_command(name, payload, check):
        stub.published.append((name, payload))
        return True, "ok"

    stub.set_and_confirm, stub.scene_command = set_and_confirm, scene_command
    monkeypatch.setattr(app, "SCENE_SETTLE", 0)
    cfg = ScenePresets(url=presets_url) if presets_url else None
    return TestClient(app.create_app(stub, scene_presets=cfg), follow_redirects=False), stub


def test_light_page_routes(monkeypatch):
    c, _ = client(monkeypatch)
    r = c.get("/lights/C White")
    assert r.status_code == 308 and r.headers["location"] == "/light/C%20White"
    assert c.get("/light/C%20White").headers["content-type"].startswith("text/html")
    assert c.get("/api/light/Living").json()["kind"] == "group"
    assert c.get("/api/light/Remote").status_code == 404


def test_scene_presets_endpoint(monkeypatch):
    c, _ = client(monkeypatch)
    body = c.get("/api/scene-presets").json()
    assert body["presets"][0]["categoryId"] == "c"
    assert body["presets"][0]["imgUrl"] == "https://ha.example/x.jpeg"  # next to the JSON
    assert body["presets"][0]["suits"] == ["color", "color_temp", "brightness"]  # a Default
    c, _ = client(monkeypatch, presets_url=None)
    assert c.get("/api/scene-presets").status_code == 404


def test_preset_suits_by_category():
    data = PresetData.model_validate({
        "categories": [{"id": c, "name": n} for c, n in [("d", "Defaults"), ("y", "Daily"), ("p", "Party vibes")]],
        "presets": [{"id": c, "categoryId": c, "name": c, "lights": [{"x": 0.3, "y": 0.3}]} for c in "dyp"],
    })
    from z2m_config import presets
    assert [presets.suits(p, data) for p in data.presets] == [
        ["color", "color_temp", "brightness"], ["color", "color_temp"], ["color"]]


def test_scene_recall(monkeypatch):
    c, stub = client(monkeypatch)
    assert c.post("/api/light/Living/scenes/3/recall").json() == {"sent": True}
    assert stub.recalled == [("Living", 3)]
    assert c.post("/api/light/Nope/scenes/3/recall").status_code == 404


def test_preview_restores_state_from_before_the_first_preview(monkeypatch):
    c, stub = client(monkeypatch)
    body = {"preset": "p2", "brightness": 100}
    assert c.post("/api/light/Living/preview", json=body).json() == {"sent": True, "unknown": ["C White"]}
    assert [n for n, _ in stub.published] == ["A Color", "B Ambiance", "C White"]
    # no transition: the lights use their own transition option
    assert stub.published[0][1] == {"state": "ON", "brightness": 100, "color": {"x": 0.6, "y": 0.35}}
    assert c.get("/api/light/Living").json()["preview"] is True

    stub.state["A Color"] = {"state": "ON", "brightness": 100, "color_mode": "xy", "color": {"x": 0.6, "y": 0.35}}
    c.post("/api/light/Living/preview", json={"preset": "p2"})  # second preview keeps the saved state
    stub.published.clear()
    assert c.post("/api/light/Living/preview/end").json() == {"restored": 2}
    assert stub.published == [("A Color", {"state": "ON", "brightness": 80, "color": {"x": 0.4, "y": 0.4}}),
                              ("B Ambiance", {"state": "OFF"})]
    assert c.get("/api/light/Living").json()["preview"] is False


def test_preview_end_without_restore(monkeypatch):
    c, stub = client(monkeypatch)
    c.post("/api/light/A Color/preview", json={"preset": "p2"})
    stub.published.clear()
    assert c.post("/api/light/A Color/preview/end?restore=false").json() == {"restored": 0}
    assert stub.published == []
    assert c.post("/api/light/A Color/preview/end").json() == {"restored": 0}  # no preview running


def test_preview_errors(monkeypatch):
    c, _ = client(monkeypatch)
    assert c.post("/api/light/Nope/preview", json={"preset": "p2"}).status_code == 404
    assert c.post("/api/light/Living/preview", json={"preset": "nope"}).status_code == 404
    assert c.post("/api/light/Living/preview", json={"preset": "p2", "brightness": 0}).status_code == 422


@pytest.mark.parametrize("state, payload", [
    ({"state": "OFF", "brightness": 10}, {"state": "OFF"}),
    ({"state": "ON", "brightness": 10, "color_mode": "color_temp", "color_temp": 300, "color": {"x": 0.4, "y": 0.4}},
     {"state": "ON", "brightness": 10, "color_temp": 300}),
    ({"state": "ON", "color_mode": "hs", "color": {"hue": 120, "saturation": 50}},
     {"state": "ON", "color": {"hue": 120, "saturation": 50}}),
    ({"state": "ON", "brightness": 5}, {"state": "ON", "brightness": 5}),  # dimmable only
    ({"brightness": 5}, None),
    ({}, None),
])
def test_restore_payload(state, payload):
    assert dev.restore_payload(state) == payload


def test_scene_add_sets_lights_stores_and_restores(monkeypatch):
    c, stub = client(monkeypatch)
    change = {"kind": "scene_add", "id": 5, "scene": 3, "name": "Two", "preset": "p2", "brightness": 100}
    assert c.post("/api/apply", json={"changes": [change]}).json() == [{"ok": True, "message": "ok"}]
    names = [n for n, _ in stub.published]
    assert stub.published[0] == ("Living", {"scene_remove": 3})  # scene 3 exists: keep no old transition
    assert names[1:4] == ["A Color", "B Ambiance", "C White"]
    assert all(p["transition"] == 0 and p["brightness"] == 100 for _, p in stub.published[1:4])
    store = {"scene_store": {"ID": 3, "name": "Two", "group_id": 5}}
    assert stub.published[4:7] == [(n, store) for n in ["A Color", "B Ambiance", "C White"]]
    # restored afterwards; C White has no known state
    assert stub.published[7:] == [("A Color", {"state": "ON", "brightness": 80, "color": {"x": 0.4, "y": 0.4}}),
                                  ("B Ambiance", {"state": "OFF"})]
