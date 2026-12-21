import json
from datetime import datetime, timedelta, timezone

import pytest
import weather_push as w

CFG = {"lat": 10, "lon": 20, "tz": "America/Chicago", "months": [1, 3, 11], "threshold_in": 1.0, "deadline_hour": 10,
       "evening": ["eve", "{fallen} {coming}"], "morning": ["morn", "{fallen} {coming}"], "unsure": ["unsure", "x"]}
H = w.HOUR
EVE = datetime(2030, 1, 6, 1, 20, tzinfo=timezone.utc)     # 7:20 PM local
MORN = datetime(2030, 1, 6, 12, 5, tzinfo=timezone.utc)    # 6:05 AM local


def rows(now, snow=None, back=100, ahead=40):
    """Hourly rows around now; snow maps an hour offset to inches."""
    base = now.replace(minute=0)
    return [(base + i * H, base + (i + 1) * H, (snow or {}).get(i, 0)) for i in range(-back, ahead)]


def ask(main, now, extra=None):
    m = w.decide(main, extra, now, CFG)
    return m and m[0]


def test_dry_and_complete_is_silent():
    assert ask(rows(EVE), EVE) is None and ask(rows(MORN), MORN) is None


def test_overnight_daytime_and_long_storms():
    assert ask(rows(EVE, {5: .6, 6: .6}), EVE) == "eve"
    assert ask(rows(EVE, {-8: .6, -7: .6}), EVE) == "eve"
    assert ask(rows(MORN, {-65: .6, -64: .6}), MORN) == "morn"


def test_threshold():
    assert ask(rows(EVE, {5: .9}), EVE) is None
    assert ask(rows(EVE, {i: .1 for i in range(1, 11)}), EVE) == "eve"   # ten tenths make one inch


def test_snow_after_deadline_is_ignored():
    assert ask(rows(MORN, {5: 3}), MORN) is None


def test_missing_or_patchy_main_source_is_never_silent():
    assert ask(None, EVE) == "unsure" and ask(None, EVE, rows(EVE)) == "unsure" and ask([], EVE) == "unsure"
    assert ask([r for r in rows(EVE) if r[0] != EVE.replace(minute=0) - 5 * H], EVE) == "unsure"
    assert ask(rows(EVE, ahead=3), EVE) == "unsure"


def test_second_source_can_raise_the_alarm_and_a_long_period_counts_in_full():
    extra = [(EVE + 13 * H, EVE + 19 * H, 1.8)]
    assert ask(rows(EVE), EVE, extra) == "eve"


def test_open_meteo_value_belongs_to_the_hour_before():
    r = w.parse_open_meteo({"hourly": {"time": ["2030-01-06T16:00", "2030-01-06T17:00"], "snowfall": [2.54, None]}})
    assert len(r) == 1 and r[0][1].hour == 16 and r[0][0].hour == 15 and round(r[0][2], 6) == 1
    with pytest.raises(ValueError):
        w.parse_open_meteo({"hourly": {"time": ["2030-01-06T16:00"], "snowfall": []}})


def test_nws_durations():
    def one(d):
        return w.parse_nws({"properties": {"snowfallAmount": {"values": [{"validTime": "2030-01-06T12:00:00+00:00/" + d, "value": 25.4}]}}})
    assert (one("P1DT6H")[0][1] - one("P1DT6H")[0][0]) == 30 * H and one("PT1H")[0][2] == 1
    for bad in ("PT90M", "P", ""):
        with pytest.raises(ValueError):
            one(bad)


@pytest.mark.parametrize("now", [datetime(2030, 3, 10, 0, 20, tzinfo=timezone.utc), datetime(2030, 3, 10, 12, 5, tzinfo=timezone.utc),
                                 datetime(2030, 11, 3, 0, 20, tzinfo=timezone.utc), datetime(2030, 11, 3, 12, 5, tzinfo=timezone.utc)])
def test_clock_changes(now):
    assert ask(rows(now), now) is None
    assert ask(rows(now, {1: 2}), now) in ("eve", "morn")


def test_push_retries_and_needs_keys(monkeypatch):
    monkeypatch.setattr(w.time, "sleep", lambda s: None)
    monkeypatch.delenv("PUSHOVER_TOKEN", raising=False)
    with pytest.raises(RuntimeError):
        w.push("a", "b")
    monkeypatch.setenv("PUSHOVER_TOKEN", "t"); monkeypatch.setenv("PUSHOVER_USER", "u")
    calls = []
    def flaky(url, data=None):
        calls.append(1)
        if len(calls) < 3:
            raise OSError
        return {"status": 1}
    monkeypatch.setattr(w, "fetch", flaky)
    w.push("a", "b")
    assert len(calls) == 3


def test_empty_or_bad_config_stops(monkeypatch):
    for bad in ("", "{}", json.dumps({**CFG, "lat": 999}), json.dumps({**CFG, "months": ["1"]}), json.dumps({**CFG, "months": []})):
        monkeypatch.setenv("WEATHER_CONFIG", bad)
        with pytest.raises(Exception):
            w.load_config()


def test_off_season_is_silent():
    july = datetime(2030, 7, 6, 12, 5, tzinfo=timezone.utc)
    assert ask(None, july) is None
