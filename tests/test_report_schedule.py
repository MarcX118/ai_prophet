import datetime

import pytest

import scheduler


def test_report_schedule_validation_supports_required_modes():
    assert scheduler.validate_report_schedule({"mode": "daily", "time": "08:30"})["time"] == "08:30"
    weekly = scheduler.validate_report_schedule({"mode": "weekly", "time": "09:15", "weekday": 6})
    assert weekly["weekday"] == 6
    future = (datetime.datetime.now() + datetime.timedelta(days=1)).isoformat(timespec="minutes")
    once = scheduler.validate_report_schedule({"mode": "once", "run_at": future})
    assert once["run_at"] == future


def test_report_schedule_rejects_past_once_time():
    past = (datetime.datetime.now() - datetime.timedelta(minutes=1)).isoformat(timespec="minutes")
    with pytest.raises(ValueError, match="晚于当前时间"):
        scheduler.validate_report_schedule({"mode": "once", "run_at": past})


def test_report_schedule_rejects_invalid_time():
    with pytest.raises(ValueError, match="HH:MM"):
        scheduler.validate_report_schedule({"mode": "daily", "time": "25:00"})


def test_disabled_once_schedule_does_not_require_a_date():
    schedule = scheduler.validate_report_schedule({"enabled": False, "mode": "once", "run_at": ""})
    assert schedule["enabled"] is False
