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
