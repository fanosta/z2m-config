"""MQTT bridge to zigbee2mqtt.

paho-mqtt runs its network loop in a background thread; every callback is
handed to the asyncio event loop with ``call_soon_threadsafe`` so that all
caches and futures are only touched from the event loop thread.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import re
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from paho.mqtt.client import CallbackAPIVersion, Client

from . import schedule
from .config import Mqtt

log = logging.getLogger(__name__)

CONFIRM_TIMEOUT = 10.0
# The TP-WGZBA answers a schedule group read with one message per day, about
# 0.5 s apart. zigbee2mqtt logs each answer (log_level info) before it publishes
# the state; the read is complete with the state after the seventh day. Without
# those log lines, it is complete once the device has been quiet SCHEDULE_IDLE.
SCHEDULE_IDLE = 1.5
SCHEDULE_MAX = 12.0
# dayofweek is a bitmask, one bit per day (0x01 Sunday ... 0x40 Saturday). The
# line carries no device name: it only counts if one thermostat reads that group.
SCHEDULE_READ_RESPONSE = re.compile(
    r"TP-WGZBA parsed scheduleGroup read response group=(\d+) dayofweek=0x([0-9a-fA-F]+)")
ALL_DAYS = 0x7F
# The device's answer to a schedule write only appears as a zigbee2mqtt log line
# (zigbee-herdsman-converters, sonoff.ts, tpWgzbaWeeklySchedule); it carries no
# device name, so schedule writes are serialized across devices.
SCHEDULE_WRITE_RESPONSE = re.compile(
    r"TP-WGZBA parsed scheduleGroup write response group=(\d+) rawStatus=0x([0-9a-fA-F]+)")

StateCheck = Callable[[dict[str, Any]], bool]
Result = tuple[bool, str]


@dataclass
class _Capture:
    """State messages received for a thermostat while a schedule group is read."""
    group: str
    state: dict[str, Any] | None = None
    count: int = 0
    days: int = 0  # dayofweek bits of the logged read responses
    complete: bool = False  # state received after all days were logged
    event: asyncio.Event = field(default_factory=asyncio.Event)


class Z2M:
    def __init__(self, base_topic: str = "zigbee2mqtt", *, dry_run: bool = False,
                 mqtt: Mqtt | None = None) -> None:
        self.base = base_topic
        self.dry_run = dry_run
        self.mqtt = mqtt or Mqtt()

        self.devices: list[dict[str, Any]] = []
        self.groups: list[dict[str, Any]] = []
        self.info: dict[str, Any] = {}
        self.state: dict[str, dict[str, Any]] = {}  # friendly name -> merged state
        # ieee -> schedule group -> day -> schedule string. zigbee2mqtt only keeps
        # the schedule of the group selected via schedule_group_to_edit.
        self.schedules: dict[str, dict[str, dict[str, str | None]]] = defaultdict(dict)
        self.schedule_loading: set[tuple[str, str]] = set()
        self.connected = False

        self._loop: asyncio.AbstractEventLoop | None = None
        self._client: Client | None = None
        self._bridge: dict[str, asyncio.Event] = {}
        self._listeners: set[asyncio.Queue[dict[str, Any] | None]] = set()  # None: stream ends
        self._waiters: dict[str, list[tuple[StateCheck, asyncio.Future[Result]]]] = defaultdict(list)
        self._responses: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._groups_waiters: list[asyncio.Future[None]] = []  # next bridge/groups message
        self._captures: dict[str, _Capture] = {}
        self._schedule_ack: tuple[str, asyncio.Future[int]] | None = None  # (group, status)
        self._schedule_write_lock = asyncio.Lock()
        self._txn = itertools.count(1)
        self.locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    # --- lifecycle --------------------------------------------------------------

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._bridge = {k: asyncio.Event() for k in ("devices", "groups", "info")}
        m = self.mqtt
        client = Client(CallbackAPIVersion.VERSION2)
        if m.username is not None:
            client.username_pw_set(m.username, m.password and m.password.get_secret_value())
        if m.tls:
            client.tls_set(ca_certs=str(m.cafile) if m.cafile else None)
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.on_message = self._on_message
        await asyncio.to_thread(client.connect, m.host, m.effective_port)
        client.loop_start()
        self._client = client

    def stop(self) -> None:
        if self._client is not None:
            self._client.loop_stop()
            self._client.disconnect()

    async def wait_bridge(self, timeout: float) -> bool:
        try:
            await asyncio.wait_for(asyncio.gather(*(e.wait() for e in self._bridge.values())),
                                   timeout)
            return True
        except TimeoutError:
            missing = [k for k, e in self._bridge.items() if not e.is_set()]
            log.warning("timed out waiting for bridge topics: %s", ", ".join(missing))
            return False

    # --- paho callbacks (network thread) ---------------------------------------------

    def _on_connect(self, client: Client, _userdata, _flags, reason_code, _properties) -> None:
        if reason_code.is_failure:
            log.error("MQTT connection failed: %s", reason_code)
            return
        b = self.base
        topics = [f"{b}/bridge/devices", f"{b}/bridge/groups", f"{b}/bridge/info",
                  f"{b}/bridge/response/#", f"{b}/bridge/logging",
                  f"{b}/+"]  # device/group state; friendly names containing "/" are not matched
        # Subscribe in a single SUBSCRIBE packet: some brokers only flush
        # retained messages for the first of several back-to-back packets.
        client.subscribe([(t, 0) for t in topics])
        self._call(self._set_connected, True)

    def _on_disconnect(self, _client, _userdata, _flags, reason_code, _properties) -> None:
        log.warning("MQTT disconnected: %s", reason_code)
        self._call(self._set_connected, False)

    def _on_message(self, _client, _userdata, msg) -> None:
        self._call(self._handle, msg.topic, msg.payload)

    def _call(self, fn: Callable[..., None], *args: Any) -> None:
        assert self._loop is not None
        self._loop.call_soon_threadsafe(fn, *args)

    # --- message handling (event loop) --------------------------------------------------

    def _set_connected(self, value: bool) -> None:
        self.connected = value
        self._notify({"type": "status"})

    def _handle(self, topic: str, payload: bytes) -> None:
        prefix = self.base + "/"
        if not topic.startswith(prefix) or not payload:
            return
        try:
            data = json.loads(payload)
        except json.JSONDecodeError:
            return
        sub = topic.removeprefix(prefix)

        match sub:
            case "bridge/devices":
                self.devices = data
            case "bridge/groups":
                self.groups = data
                for fut in self._groups_waiters:
                    if not fut.done():
                        fut.set_result(None)
            case "bridge/info":
                self.info = data
            case "bridge/logging":
                self._handle_log(data)
                return
            case _ if sub.startswith("bridge/response/"):
                fut = self._responses.pop(data.get("transaction"), None)
                if fut is not None and not fut.done():
                    fut.set_result(data)
                return
            case _ if sub.startswith("bridge/"):
                return
            case _:
                if isinstance(data, dict):
                    self._handle_state(sub, data)
                return

        self._bridge[sub.removeprefix("bridge/")].set()
        self._notify({"type": "bridge"})

    def _handle_state(self, name: str, data: dict[str, Any]) -> None:
        state = self.state.setdefault(name, {})
        state.update(data)

        capture = self._captures.get(name)
        if capture and state.get("schedule_group_to_edit") == capture.group:
            capture.state = dict(state)
            capture.count += 1
            capture.complete = capture.days == ALL_DAYS
            capture.event.set()

        for check, fut in self._waiters.get(name, []):
            if not fut.done() and check(state):
                fut.set_result((True, "ok"))
        self._notify({"type": "state", "name": name})

    def _handle_log(self, data: dict[str, Any]) -> None:
        if not isinstance(data, dict):
            return
        message = str(data.get("message", ""))
        if self._schedule_ack and (m := SCHEDULE_WRITE_RESPONSE.search(message)):
            group, fut = self._schedule_ack
            if m.group(1) == group and not fut.done():
                fut.set_result(int(m.group(2), 16))
            return
        if m := SCHEDULE_READ_RESPONSE.search(message):
            readers = [c for c in self._captures.values() if c.group == m.group(1)]
            if len(readers) == 1:
                readers[0].days |= int(m.group(2), 16)
            return
        # Best effort: zigbee2mqtt logs failed set/get commands as errors that
        # quote the friendly name, e.g. "Publish 'set' 'x' to 'Name' failed: ...".
        if data.get("level") != "error":
            return
        for name, waiters in self._waiters.items():
            if f"'{name}'" in message:
                for _, fut in waiters:
                    if not fut.done():
                        fut.set_result((False, message))

    # --- events for the web frontend ----------------------------------------------------

    def subscribe(self) -> asyncio.Queue[dict[str, Any] | None]:
        """Queue of events for one client; ``None`` means the stream should end."""
        q: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(maxsize=1000)
        self._listeners.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any] | None]) -> None:
        self._listeners.discard(q)

    def close_subscribers(self) -> None:
        """End every event stream (server shutdown). Safe to call from a signal handler."""
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._close_subscribers)

    def _close_subscribers(self) -> None:
        for q in self._listeners:
            if q.full():
                q.get_nowait()  # make room for the end marker
            q.put_nowait(None)

    def _notify(self, event: dict[str, Any]) -> None:
        for q in self._listeners:
            if not q.full():
                q.put_nowait(event)

    # --- publishing ---------------------------------------------------------------------

    def _publish(self, sub_topic: str, payload: dict[str, Any], *, write: bool) -> bool:
        """Publish below the base topic; writes are suppressed in dry-run mode."""
        topic, body = f"{self.base}/{sub_topic}", json.dumps(payload)
        if write and self.dry_run:
            log.info("dry-run, not publishing %s %s", topic, body)
            return False
        assert self._client is not None
        log.info("publish %s %s", topic, body)
        self._client.publish(topic, body, qos=1)
        return True

    def get(self, name: str, keys: list[str]) -> None:
        if keys:
            self._publish(f"{name}/get", {k: "" for k in keys}, write=False)

    async def set_and_confirm(self, name: str, payload: dict[str, Any], check: StateCheck,
                              timeout: float = CONFIRM_TIMEOUT) -> Result:
        """Publish ``<name>/set`` and wait for a state message passing ``check``."""
        assert self._loop is not None
        fut: asyncio.Future[Result] = self._loop.create_future()
        waiter = (check, fut)
        self._waiters[name].append(waiter)
        try:
            if not self._publish(f"{name}/set", payload, write=True):
                return True, "dry-run: not sent"
            return await asyncio.wait_for(fut, timeout)
        except TimeoutError:
            return False, f"no confirmation within {timeout:g}s (see zigbee2mqtt log)"
        finally:
            self._waiters[name].remove(waiter)

    async def bridge_request(self, path: str, payload: dict[str, Any],
                             timeout: float = CONFIRM_TIMEOUT) -> Result:
        """Send ``bridge/request/<path>`` and wait for the matching response."""
        assert self._loop is not None
        txn = f"z2m-config-{next(self._txn)}"
        fut: asyncio.Future[dict[str, Any]] = self._loop.create_future()
        self._responses[txn] = fut
        try:
            if not self._publish(f"bridge/request/{path}", {**payload, "transaction": txn},
                                 write=True):
                return True, "dry-run: not sent"
            data = await asyncio.wait_for(fut, timeout)
        except TimeoutError:
            return False, f"no response within {timeout:g}s"
        finally:
            self._responses.pop(txn, None)
        if data.get("status") == "ok":
            return True, "ok"
        return False, str(data.get("error", "unknown error"))

    # --- scenes ---------------------------------------------------------------------------

    async def scene_command(self, name: str, payload: dict[str, Any], check: Callable[[], bool],
                            timeout: float = CONFIRM_TIMEOUT) -> Result:
        """Publish a scene command (e.g. ``scene_add``) to ``<name>/set``.

        zigbee2mqtt republishes bridge/devices and bridge/groups after every scene
        command, whether it worked or not; a failure (including a non-zero status
        from the device) is logged as "Publish 'set' 'scene_add' to '<name>' failed".
        So: wait for the next bridge/groups, then fail on a logged error or if
        ``check()`` (run on the updated device/group lists) is false.
        """
        assert self._loop is not None
        groups: asyncio.Future[None] = self._loop.create_future()
        error: asyncio.Future[Result] = self._loop.create_future()
        waiter: tuple[StateCheck, asyncio.Future[Result]] = (lambda _state: False, error)
        self._groups_waiters.append(groups)
        self._waiters[name].append(waiter)
        try:
            if not self._publish(f"{name}/set", payload, write=True):
                return True, "dry-run: not sent"
            await asyncio.wait((groups, error), timeout=timeout,
                               return_when=asyncio.FIRST_COMPLETED)
            if error.done():
                return error.result()
            if not groups.done():
                return False, f"no confirmation within {timeout:g}s (see zigbee2mqtt log)"
            if not check():
                return False, "zigbee2mqtt does not list the expected scenes afterwards"
            return True, "ok"
        finally:
            self._groups_waiters.remove(groups)
            self._waiters[name].remove(waiter)

    def set(self, name: str, payload: dict[str, Any]) -> bool:
        """Publish ``<name>/set`` without waiting for confirmation; False in dry-run mode."""
        return self._publish(f"{name}/set", payload, write=True)

    def scene_recall(self, name: str, scene: int) -> bool:
        """Recall a stored scene on a light or group; False in dry-run mode."""
        return self._publish(f"{name}/set", {"scene_recall": scene}, write=True)

    # --- thermostat schedules -------------------------------------------------------------

    async def load_schedule_group(self, ieee: str, name: str, group: str) -> bool:
        """Read one schedule group from the device into ``self.schedules``.

        Selecting ``schedule_group_to_edit`` (zigbee2mqtt-side only) makes the
        converter read that group from the device. zigbee2mqtt first publishes
        the selection with the previous group's (cached) schedule, then one
        state per day as the device answers. We keep the state that follows
        the seventh logged day; without logged days, the last state once the
        device has been quiet for ``SCHEDULE_IDLE`` seconds. A read with some
        but not all days logged fails: the missing days would be stale.
        Caller must hold ``self.locks[ieee]``.
        """
        assert self._loop is not None
        capture = self._captures[name] = _Capture(group)
        self.schedule_loading.add((ieee, group))
        self._notify({"type": "schedule", "ieee": ieee})
        deadline = self._loop.time() + SCHEDULE_MAX
        try:
            self._publish(f"{name}/set", {"schedule_group_to_edit": group}, write=False)
            while (remaining := deadline - self._loop.time()) > 0:
                capture.event.clear()
                try:
                    await asyncio.wait_for(capture.event.wait(), min(SCHEDULE_IDLE, remaining))
                except TimeoutError:
                    if capture.count > 1:  # selection echo + at least one device answer
                        break
                if capture.complete:
                    break
        finally:
            del self._captures[name]
            self.schedule_loading.discard((ieee, group))
        ok = (capture.state is not None and capture.count > 1
              and capture.days in (0, ALL_DAYS))
        if capture.days not in (0, ALL_DAYS):
            log.warning("%s: schedule group %s read incomplete (days 0x%02x)", name, group, capture.days)
        if ok:
            self.schedules[ieee][group] = {
                d: capture.state.get(f"weekly_schedule_{d}") for d in schedule.DAYS}
        self._notify({"type": "schedule", "ieee": ieee})
        return ok

    async def write_schedule(self, ieee: str, name: str, group: str,
                             days: dict[str, str]) -> Result:
        """Write normalized ``weekly_schedule_<day>`` strings into ``group``.

        One ``/set`` per day: zigbee2mqtt combines days with identical schedules
        into one multi-day write, which the TP-WGZBA (firmware 4104) rejects with
        status 0x04. Stops at the first failing day.
        Caller must hold ``self.locks[ieee]``.
        """
        written: list[str] = []
        try:
            for day, value in days.items():
                ok, message = await self._write_schedule_day(name, group, day, value)
                if not ok:
                    done = f" ({', '.join(written)} saved)" if written else ""
                    return False, f"{day}: {message}{done}"
                written.append(day)
            return True, message
        finally:
            if written and not self.dry_run:
                self.schedules[ieee].setdefault(group, {}).update({d: days[d] for d in written})
                self._notify({"type": "schedule", "ieee": ieee})

    async def _write_schedule_day(self, name: str, group: str, day: str, value: str,
                                  timeout: float = CONFIRM_TIMEOUT) -> Result:
        """Write one day and wait for the device's write status."""
        assert self._loop is not None
        key = f"weekly_schedule_{day}"

        def check(state: dict[str, Any]) -> bool:
            return state.get("schedule_group_to_edit") == group and schedule.equal(state.get(key), value)

        async with self._schedule_write_lock:
            fut: asyncio.Future[int] = self._loop.create_future()
            self._schedule_ack = (group, fut)
            try:
                ok, message = await self.set_and_confirm(
                    name, {"schedule_group_to_edit": group, key: value}, check, timeout)
                if not ok or self.dry_run:
                    return ok, message
                # zigbee2mqtt updates its state before the device answers; only
                # the logged write response says whether the device stored it.
                try:
                    status = await asyncio.wait_for(fut, timeout)
                except TimeoutError:
                    return False, (f"no write response from the device within {timeout:g}s "
                                   "(needs zigbee2mqtt log_level info)")
                if status != 0:
                    return False, f"device rejected the write (status 0x{status:02x})"
                return True, "ok"
            finally:
                self._schedule_ack = None
