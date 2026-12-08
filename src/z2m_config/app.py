"""FastAPI app: JSON API, server-sent events and the static frontend."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx2
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.sse import EventSourceResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import auth
from . import devices as dev
from . import presets as pre
from .config import Oidc, ScenePresets
from .z2m import Z2M

log = logging.getLogger(__name__)

STATIC = Path(__file__).parent / "static"
GET_SPACING = 0.1  # seconds between /get requests, to not flood the Zigbee mesh
# Wait after the lights report a scene's state before storing it, so a bulb that is
# still adjusting does not store an in-between value.
SCENE_SETTLE = 0.3
PAGES = ("/lights", "/thermostat")  # single-page app; the frontend picks the tab by path
LIGHT_PAGE = "/light/"  # + friendly name: scenes of one light or group


class ApplyRequest(BaseModel):
    changes: list[dev.Change]


class ChangeResult(BaseModel):
    ok: bool
    message: str


class PreviewRequest(BaseModel):
    preset: str
    brightness: int | None = Field(None, ge=1, le=dev.BRIGHTNESS_MAX)


def create_app(z2m: Z2M, oidc: Oidc | None = None,
               scene_presets: ScenePresets | None = None) -> FastAPI:
    preset_cache: list[pre.PresetData] = []  # zero or one element
    preset_lock = asyncio.Lock()
    # Light or group name -> light name -> /set payload restoring the state the
    # light had before the first preview. Lights with unknown state are missing.
    previews: dict[str, dict[str, dict[str, Any]]] = {}

    async def load_presets(refresh: bool = False) -> pre.PresetData:
        if scene_presets is None:
            raise HTTPException(404, "scene presets are not configured")
        async with preset_lock:
            if refresh or not preset_cache:
                try:
                    data = await pre.fetch(scene_presets.url)
                except (httpx2.HTTPError, ValueError) as e:
                    log.warning("loading scene presets from %s failed: %s", scene_presets.url, e)
                    raise HTTPException(502, f"loading scene presets failed: {e}") from e
                preset_cache[:] = [data]
            return preset_cache[0]

    def device(ieee: str) -> dict[str, Any]:
        for d in z2m.devices:
            if d["ieee_address"] == ieee:
                return d
        raise HTTPException(404, f"unknown device {ieee}")

    async def refresh_lights() -> int:
        bulbs = [d for d in z2m.devices if dev.is_hue_bulb(d)]
        for d in bulbs:
            z2m.get(d["friendly_name"], dev.hue_attr_keys(d))
            await asyncio.sleep(GET_SPACING)
        return len(bulbs)

    async def refresh_thermostat(d: dict[str, Any], groups: list[str], settings: bool) -> None:
        ieee, name = d["ieee_address"], d["friendly_name"]
        if settings:
            z2m.get(name, dev.thermostat_get_keys(d))
        async with z2m.locks[ieee]:
            for g in groups:
                if not await z2m.load_schedule_group(ieee, name, g):
                    log.warning("%s: no schedule received for group %s", name, g)

    async def initial_refresh() -> None:
        if not await z2m.wait_bridge(15):
            return
        await refresh_lights()
        for d in z2m.devices:
            if dev.is_thermostat(d):
                await refresh_thermostat(d, list(dev.SCHEDULE_GROUPS), settings=True)

    def scene_target(op: dev.Op) -> str:
        """Friendly name of the op's light (ieee) or group (id)."""
        if isinstance(op.target, int):
            group = next((g for g in z2m.groups if g["id"] == op.target), None)
            if group is None:
                raise HTTPException(404, f"unknown group {op.target}")
            return group["friendly_name"]
        return device(op.target)["friendly_name"]

    def current_scene_ids(name: str) -> set[int]:
        found = dev.find_entity(name, z2m.devices, z2m.groups)
        if found is None:
            return set()
        kind, entity = found
        scenes = dev.group_scenes(entity) if kind == "group" else dev.device_scenes(entity)
        return {s["id"] for s in scenes}

    async def run_scene_op(op: dev.Op) -> tuple[bool, str]:
        name = scene_target(op)
        scene = op.payload["scene"]
        if op.kind == "scene_remove":
            return await z2m.scene_command(name, {"scene_remove": scene},
                                           lambda: scene not in current_scene_ids(name))
        # Like zigbee2mqtt's frontend: set the lights, then scene_store, so the bulb picks
        # the transition. scene_store keeps an existing scene's transition: remove it first.
        if scene in current_scene_ids(name):
            ok, message = await z2m.scene_command(name, {"scene_remove": scene},
                                                  lambda: scene not in current_scene_ids(name))
            if not ok:
                return False, f"removing the old scene failed: {message}"
        lights: list[tuple[str, dict[str, Any]]] = op.payload["lights"]
        saved = {light: dev.restore_payload(z2m.state.get(light, {})) for light, _ in lights}
        store = {"ID": scene, "name": op.payload["name"]}
        if op.payload["group_id"] is not None:
            store["group_id"] = op.payload["group_id"]
        failed = []
        try:
            # all lights at once and without transition, confirmed by their state messages
            applied = await asyncio.gather(*(
                z2m.set_and_confirm(light, {**state, "transition": 0},
                                    lambda s, state=state: dev.state_matches(s, state))
                for light, state in lights))
            await asyncio.sleep(SCENE_SETTLE)
            for (light, _), (ok, message) in zip(lights, applied):
                if ok:
                    ok, message = await z2m.scene_command(light, {"scene_store": store},
                                                          lambda: scene in current_scene_ids(name))
                    await asyncio.sleep(GET_SPACING)
                if not ok:
                    failed.append(f"{light}: {message}")
        finally:
            for light, payload in saved.items():  # back to the state from before, all at once
                if payload is not None:
                    z2m.set(light, payload)
        if failed:
            return False, f"stored on {len(lights) - len(failed)}/{len(lights)} lights; " + "; ".join(failed)
        return True, "dry-run: not sent" if z2m.dry_run else "ok"

    async def run_op(op: dev.Op) -> tuple[bool, str]:
        match op.kind:
            case "scene_add" | "scene_remove":
                return await run_scene_op(op)
            case "device_options":
                return await z2m.bridge_request("device/options",
                                                {"id": op.target, "options": op.payload})
            case "group_options":
                return await z2m.bridge_request("group/options",
                                                {"id": op.target, "options": op.payload})
        name = device(str(op.target))["friendly_name"]
        async with z2m.locks[str(op.target)]:
            if op.kind == "schedule":
                assert op.group is not None
                days = {k.removeprefix("weekly_schedule_"): v for k, v in op.payload.items()}
                return await z2m.write_schedule(str(op.target), name, op.group, days)
            return await z2m.set_and_confirm(
                name, op.payload,
                lambda state: all(state.get(k) == v for k, v in op.payload.items()))

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        await z2m.start()
        task = asyncio.create_task(initial_refresh())
        try:
            yield
        finally:
            task.cancel()
            z2m.stop()

    app = FastAPI(title="z2m-config", lifespan=lifespan)
    if oidc is not None:
        auth.install(app, oidc)

    @app.get("/api/status")
    def status(request: Request) -> dict[str, Any]:
        return {"connected": z2m.connected, "dry_run": z2m.dry_run, "base_topic": z2m.base,
                "z2m_version": z2m.info.get("version"), "user": auth.current_user(request)}

    @app.get("/api/lights")
    def lights() -> dict[str, Any]:
        return dev.lights_view(z2m.devices, z2m.groups, z2m.info, z2m.state)

    @app.post("/api/lights/refresh")
    async def lights_refresh() -> dict[str, int]:
        return {"requested": await refresh_lights()}

    @app.get("/api/thermostats")
    def thermostats() -> list[dict[str, Any]]:
        return dev.thermostats_view(z2m.devices, z2m.state, z2m.schedules, z2m.schedule_loading)

    @app.post("/api/thermostats/{ieee}/refresh")
    async def thermostat_refresh(ieee: str,
                                 groups: list[str] = Query(default=list(dev.SCHEDULE_GROUPS)),
                                 settings: bool = True) -> dict[str, bool]:
        d = device(ieee)
        if not dev.is_thermostat(d):
            raise HTTPException(404, f"{ieee} is not a supported thermostat")
        if bad := set(groups) - set(dev.SCHEDULE_GROUPS):
            raise HTTPException(422, f"unknown schedule groups {sorted(bad)}")
        await refresh_thermostat(d, groups, settings)
        return {"ok": True}

    @app.get("/api/scene-presets")
    async def scene_presets_data(refresh: bool = False) -> dict[str, Any]:
        presets = await load_presets(refresh)
        data = presets.model_dump(by_alias=True)
        assert scene_presets is not None  # load_presets raises 404 otherwise
        for p, preset in zip(data["presets"], presets.presets, strict=True):
            # the browser loads the images from Home Assistant directly
            p["imgUrl"] = pre.image_url(scene_presets.url, p["img"]) if p["img"] else None
            p["suits"] = pre.suits(preset, presets)  # light capabilities, for the preset filter
        return data

    @app.get("/api/light/{name:path}")
    def light(name: str) -> dict[str, Any]:
        view = dev.light_view(name, z2m.devices, z2m.groups)
        if view is None:
            raise HTTPException(404, f"no light or group named {name!r}")
        return {**view, "preview": name in previews}

    @app.post("/api/light/{name:path}/preview")
    async def preview(name: str, req: PreviewRequest) -> dict[str, Any]:
        """Show a preset on the lights; the first preview remembers their state.

        All lights are sent at once and without ``transition``, so they change
        together with their own ``transition`` option.
        """
        found = dev.find_entity(name, z2m.devices, z2m.groups)
        if found is None:
            raise HTTPException(404, f"no light or group named {name!r}")
        kind, entity = found
        lights = dev.group_lights(entity, z2m.devices) if kind == "group" else [entity]
        preset = (await load_presets()).find(req.preset)
        if preset is None:
            raise HTTPException(404, f"unknown preset {req.preset!r}")
        states = dev.preset_states(lights, preset, req.brightness)
        if name not in previews:
            saved = {light: dev.restore_payload(z2m.state.get(light, {})) for light, _ in states}
            previews[name] = {light: p for light, p in saved.items() if p is not None}
        unknown = [light for light, _ in states if light not in previews[name]]
        sent = [z2m.set(light, state) for light, state in states]
        return {"sent": any(sent), "unknown": unknown}

    @app.post("/api/light/{name:path}/preview/end")
    def preview_end(name: str, restore: bool = True) -> dict[str, int]:
        """End a preview, by default restoring the state from before it (all lights at once)."""
        saved = previews.pop(name, {})
        if restore:
            for light, payload in saved.items():
                z2m.set(light, payload)
        return {"restored": len(saved) if restore else 0}

    @app.post("/api/light/{name:path}/scenes/{scene}/recall")
    def scene_recall(name: str, scene: int) -> dict[str, bool]:
        if dev.find_entity(name, z2m.devices, z2m.groups) is None:
            raise HTTPException(404, f"no light or group named {name!r}")
        return {"sent": z2m.scene_recall(name, scene)}

    @app.post("/api/apply")
    async def apply(req: ApplyRequest) -> list[ChangeResult]:
        presets = None
        if scene_presets is not None and any(isinstance(c, dev.SceneAdd) for c in req.changes):
            try:
                presets = await load_presets()
            except HTTPException:
                pass  # scene_add changes fail validation with "presets are not available"
        ops, errors = dev.plan_ops(req.changes, z2m.devices, z2m.groups, presets)
        results = {i: ChangeResult(ok=False, message=m) for i, m in errors.items()}
        for op in ops:
            ok, message = await run_op(op)
            for i in op.indices:
                results[i] = ChangeResult(ok=ok, message=message)
        return [results[i] for i in range(len(req.changes))]

    @app.get("/api/events", response_class=EventSourceResponse)
    async def events(request: Request) -> AsyncIterator[dict[str, Any]]:
        q = z2m.subscribe()
        try:
            while not await request.is_disconnected():
                event = await q.get()
                if event is None:  # server shutdown: let the connection close
                    return
                yield event
        finally:
            z2m.unsubscribe(q)

    @app.get("/", include_in_schema=False)
    def index() -> RedirectResponse:
        return RedirectResponse(PAGES[0])

    for path in PAGES:
        app.add_api_route(path, lambda: FileResponse(STATIC / "index.html"), include_in_schema=False)
    app.add_api_route(LIGHT_PAGE + "{name:path}", lambda name: FileResponse(STATIC / "index.html"),
                      include_in_schema=False)

    @app.get("/lights/{name:path}", include_in_schema=False)
    def light_redirect(name: str) -> RedirectResponse:
        return RedirectResponse(LIGHT_PAGE + quote(name, safe=""), status_code=308)

    app.mount("/", StaticFiles(directory=STATIC), name="static")
    return app
