import pytest

from z2m_config import schedule
from z2m_config.schedule import ScheduleError


def test_parse_sorts_and_formats():
    s = "07:00/23 00:00/20.0  22:00/20 16:30/22.25"
    assert schedule.parse(s) == [(0, 20.0), (420, 23.0), (990, 22.25), (1320, 20.0)]
    assert schedule.normalize(s) == "00:00/20 07:00/23 16:30/22.25 22:00/20"


@pytest.mark.parametrize("value, error", [
    ("", "empty"),
    ("07:00/20", "00:00"),
    ("00:00/20 7:00/21", "invalid transition"),
    ("00:00/20 24:00/21", "invalid transition"),
    ("00:00/20.125", "invalid transition"),
    ("00:00/4.5", "outside"),
    ("00:00/30.5", "outside"),
    ("00:00/20 06:00/21 06:00/22", "duplicate"),
    ("00:00/20 06:00/20 06:00/20.0 " + " ".join(f"{h:02d}:30/20" for h in range(11)), "at most 12"),
    (" ".join(f"{h:02d}:00/20" for h in range(13)), "at most 12"),
])
def test_parse_rejects(value, error):
    with pytest.raises(ScheduleError, match=error):
        schedule.parse(value)


def test_device_padding_is_dropped():
    padded = "00:00/20 07:00/22 09:00/20 16:00/22 " + " ".join(["22:00/20"] * 8)
    assert schedule.normalize(padded) == "00:00/20 07:00/22 09:00/20 16:00/22 22:00/20"
    assert schedule.equal(padded, "00:00/20 07:00/22 09:00/20 16:00/22 22:00/20")


def test_limits_accepted():
    assert len(schedule.parse(" ".join(f"{h:02d}:00/{5 + h}" for h in range(12)))) == 12
    assert schedule.parse("00:00/30") == [(0, 30.0)]


def test_equal():
    assert schedule.equal("00:00/20 07:00/23.50", "07:00/23.5 00:00/20")
    assert not schedule.equal("00:00/20", "00:00/21")
    assert not schedule.equal("00:00/20", None)
    assert schedule.equal(None, None)
