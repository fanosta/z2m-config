import asyncio
import json
from typing import Any

from z2m_config import z2m

NAME = "Heating"
IEEE = "0x01"
MON = "00:00/20 08:00/22 22:00/20"
TUE = "00:00/16 06:00/19 22:00/16"


class FakeClient:
    """Mimics zigbee2mqtt + TP-WGZBA: optimistic state echo, then the logged write status."""

    def __init__(self, bridge: z2m.Z2M, status: int | None = 0) -> None:
        self.bridge = bridge
        self.status = status  # None: no write response is logged
        self.published: list[dict] = []

    def publish(self, _topic: str, body: str, qos: int = 0) -> None:
        payload = json.loads(body)
        self.published.append(payload)
        loop = asyncio.get_running_loop()
        loop.call_soon(self.bridge._handle, f"zigbee2mqtt/{NAME}", body.encode())
        if self.status is not None:
            log = {"level": "info", "message": "zhc:sonoff: TP-WGZBA parsed scheduleGroup write "
                   f"response group={payload['schedule_group_to_edit']} rawStatus=0x{self.status:02x}"}
            loop.call_soon(self.bridge._handle, "zigbee2mqtt/bridge/logging",
                           json.dumps(log).encode())


def run(status: int | None, days: dict[str, str], timeout: float = z2m.CONFIRM_TIMEOUT):
    async def main():
        bridge: Any = z2m.Z2M()  # Any: test doubles replace typed members
        bridge._loop = asyncio.get_running_loop()
        bridge._client = client = FakeClient(bridge, status)
        write_day = bridge._write_schedule_day
        bridge._write_schedule_day = lambda *a: write_day(*a, timeout=timeout)
        result = await bridge.write_schedule(IEEE, NAME, "2", days)
        return result, client.published, bridge.schedules[IEEE]

    return asyncio.run(main())


def test_write_one_set_per_day():
    (ok, _), published, cached = run(0, {"monday": MON, "tuesday": MON})
    assert ok
    assert published == [{"schedule_group_to_edit": "2", "weekly_schedule_monday": MON},
                         {"schedule_group_to_edit": "2", "weekly_schedule_tuesday": MON}]
    assert cached == {"2": {"monday": MON, "tuesday": MON}}


def test_write_rejected_by_device():
    (ok, message), published, cached = run(4, {"monday": MON, "tuesday": TUE})
    assert not ok
    assert message == "monday: device rejected the write (status 0x04)"
    assert len(published) == 1
    assert cached == {}


def test_write_without_response_fails():
    (ok, message), _, cached = run(None, {"monday": MON}, timeout=0.1)
    assert not ok
    assert "no write response" in message
    assert cached == {}


def test_response_for_other_group_ignored():
    async def main():
        bridge = z2m.Z2M()
        fut = asyncio.get_running_loop().create_future()
        bridge._schedule_ack = ("2", fut)
        msg = "TP-WGZBA parsed scheduleGroup write response group={} rawStatus=0x00"
        bridge._handle_log({"level": "info", "message": msg.format(1)})
        assert not fut.done()
        bridge._handle_log({"level": "info", "message": msg.format(2)})
        assert fut.result() == 0

    asyncio.run(main())


# --- schedule reads ------------------------------------------------------------------------

DAY_BITS = {"sunday": 0x01, "monday": 0x02, "tuesday": 0x04, "wednesday": 0x08,
            "thursday": 0x10, "friday": 0x20, "saturday": 0x40}


class ReadClient:
    """Mimics a TP-WGZBA schedule group read: selection echo, then per day a log line and a state."""

    def __init__(self, bridge: z2m.Z2M, days: list[str], log: bool = True, gap: float = 0.01) -> None:
        self.bridge, self.days, self.log, self.gap = bridge, days, log, gap

    def publish(self, _topic: str, body: str, qos: int = 0) -> None:
        group = json.loads(body)["schedule_group_to_edit"]
        asyncio.get_running_loop().create_task(self.answer(group))

    async def answer(self, group: str) -> None:
        state = {"schedule_group_to_edit": group, **{f"weekly_schedule_{d}": "stale" for d in DAY_BITS}}
        self.bridge._handle(f"zigbee2mqtt/{NAME}", json.dumps(state).encode())
        for day in self.days:
            await asyncio.sleep(self.gap)
            if self.log:
                log = {"level": "info", "message": "zhc:sonoff: TP-WGZBA parsed scheduleGroup read response "
                       f"group={group} dayofweek=0x{DAY_BITS[day]:02x} mode=0x01 transitions=[]"}
                self.bridge._handle("zigbee2mqtt/bridge/logging", json.dumps(log).encode())
            state[f"weekly_schedule_{day}"] = MON
            self.bridge._handle(f"zigbee2mqtt/{NAME}", json.dumps(state).encode())


def read(days: list[str], **client_args):
    async def main():
        bridge: Any = z2m.Z2M()
        loop = bridge._loop = asyncio.get_running_loop()
        bridge._client = ReadClient(bridge, days, **client_args)
        start = loop.time()
        ok = await bridge.load_schedule_group(IEEE, NAME, "2")
        return ok, loop.time() - start, bridge.schedules[IEEE].get("2")

    return asyncio.run(main())


def test_read_ends_with_the_seventh_day(monkeypatch):
    monkeypatch.setattr(z2m, "SCHEDULE_IDLE", 5)  # must not be waited for
    ok, elapsed, schedule = read(list(DAY_BITS))
    assert ok and elapsed < 1
    assert schedule == {d: MON for d in DAY_BITS}


def test_read_missing_a_day_fails(monkeypatch):
    monkeypatch.setattr(z2m, "SCHEDULE_IDLE", 0.1)
    ok, _, schedule = read(list(DAY_BITS)[:-1])
    assert not ok and schedule is None


def test_read_without_log_lines_ends_when_quiet(monkeypatch):
    monkeypatch.setattr(z2m, "SCHEDULE_IDLE", 0.1)
    ok, elapsed, schedule = read(list(DAY_BITS), log=False)
    assert ok and elapsed >= 0.1
    assert schedule == {d: MON for d in DAY_BITS}


def test_read_response_ignored_when_two_thermostats_read_the_group():
    bridge = z2m.Z2M()
    a = bridge._captures["A"] = z2m._Capture("2")
    b = bridge._captures["B"] = z2m._Capture("2")
    bridge._handle_log({"level": "info", "message": "TP-WGZBA parsed scheduleGroup read response group=2 dayofweek=0x01"})
    assert a.days == b.days == 0


# --- event streams -------------------------------------------------------------------------

def test_close_subscribers_ends_streams_even_when_full():
    async def main():
        bridge: Any = z2m.Z2M()
        bridge._loop = asyncio.get_running_loop()
        q = bridge.subscribe()
        for _ in range(q.maxsize):
            bridge._notify({"type": "state"})
        bridge.close_subscribers()  # scheduled on the loop, like from a signal handler
        await asyncio.sleep(0)
        events = [q.get_nowait() for _ in range(q.qsize())]
        assert len(events) == q.maxsize and events[-1] is None

    asyncio.run(main())
