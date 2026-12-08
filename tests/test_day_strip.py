"""The approval slip's day picture: the busy blocks of that day and the asked-for time, from free/busy."""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from steward.policy import day_view

TZ = ZoneInfo("America/Los_Angeles")


def test_the_day_view_holds_that_days_busy_blocks_inside_working_hours(settings):
    start = datetime(2026, 12, 3, 11, 0, tzinfo=TZ)
    calls = []

    def busy(a, b):
        calls.append((a, b))
        return [(datetime(2026, 12, 3, 8, 0, tzinfo=TZ), datetime(2026, 12, 3, 9, 30, tzinfo=TZ)),
                (datetime(2026, 12, 3, 14, 0, tzinfo=TZ), datetime(2026, 12, 3, 14, 30, tzinfo=TZ))]

    day = day_view(busy, start, settings)
    assert calls == [(datetime(2026, 12, 3, 9, 0, tzinfo=TZ), datetime(2026, 12, 3, 17, 0, tzinfo=TZ))]
    assert day["busy"] == [["2026-12-03T09:00:00-08:00", "2026-12-03T09:30:00-08:00"],  # clipped to the day shown
                           ["2026-12-03T14:00:00-08:00", "2026-12-03T14:30:00-08:00"]]
    assert "title" not in str(day)  # times only


def test_an_evening_ask_widens_the_day_shown(settings):
    day = day_view(lambda a, b: [], datetime(2026, 12, 3, 18, 0, tzinfo=TZ), settings)
    assert day["start"].startswith("2026-12-03T09:00") and day["end"].startswith("2026-12-03T19:00")


def test_busy_blocks_in_utc_are_shown_in_the_owners_offset(settings):
    """A live calendar can answer in UTC: 18:00Z is 10:00 in Los Angeles in December."""
    def busy(a, b):
        return [(datetime(2026, 12, 3, 18, 0, tzinfo=timezone.utc), datetime(2026, 12, 3, 18, 30, tzinfo=timezone.utc)),
                (datetime(2026, 12, 3, 16, 0, tzinfo=timezone.utc), datetime(2026, 12, 3, 17, 30, tzinfo=timezone.utc))]

    day = day_view(busy, datetime(2026, 12, 3, 11, 0, tzinfo=TZ), settings)
    assert day["start"] == "2026-12-03T09:00:00-08:00" and day["end"] == "2026-12-03T17:00:00-08:00"
    assert day["busy"] == [["2026-12-03T09:00:00-08:00", "2026-12-03T09:30:00-08:00"],  # 08:00-09:30 clipped
                           ["2026-12-03T10:00:00-08:00", "2026-12-03T10:30:00-08:00"]]
