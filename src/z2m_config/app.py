"""FastAPI app: JSON API, server-sent events and the static frontend."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.sse import EventSourceResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import auth
from . import devices as dev
from .config import Oidc
from .z2m import Z2M

log = logging.getLogger(__name__)

STATIC = Path(__file__).parent / "static"
GET_SPACING = 0.1  # seconds between /get requests, to not flood the Zigbee mesh
PAGES = ("/lights", "/thermostat")  # single-page app; the frontend picks the tab by path


class ApplyRequest(BaseModel):
    changes: list[dev.Change]


class ChangeResult(BaseModel):
    ok: bool
    message: str


def create_app(z2m: Z2M, oidc: Oidc | None = None) -> FastAPI:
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

    async def run_op(op: dev.Op) -> tuple[bool, str]:
        match op.kind:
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

    @app.post("/api/apply")
    async def apply(req: ApplyRequest) -> list[ChangeResult]:
        ops, errors = dev.plan_ops(req.changes, z2m.devices, z2m.groups)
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
                yield await q.get()
        finally:
            z2m.unsubscribe(q)

    @app.get("/", include_in_schema=False)
    def index() -> RedirectResponse:
        return RedirectResponse(PAGES[0])

    for path in PAGES:
        app.add_api_route(path, lambda: FileResponse(STATIC / "index.html"), include_in_schema=False)

    app.mount("/", StaticFiles(directory=STATIC), name="static")
    return app
