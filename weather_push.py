"""Private weather push. Every setting and all message text come from the WEATHER_CONFIG secret (JSON).

Two free forecasts, higher total wins. No news is only ever sent as silence when the data is complete:
a missing or patchy main source sends the "unsure" text instead. Logs say the same thing either way.
Config keys: lat, lon, tz, months, threshold_in, deadline_hour, evening, morning, unsure (each text is [title, body];
{fallen} and {coming} are filled in).
"""
import json, math, os, re, sys, time, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

HOUR = timedelta(hours=1)
LOOKBACK = {"evening": 36, "morning": 72}   # hours


def retry(fn, tries=4, wait=5):
    for i in range(tries):
        try:
            return fn()
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(wait * 2 ** i)


def fetch(url, data=None):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "weather-push"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())


def parse_open_meteo(j):
    """[(start, end, inches)]. Each value covers the hour BEFORE its time stamp. Nulls are left out."""
    h = j["hourly"]
    if len(h["time"]) != len(h["snowfall"]):
        raise ValueError("mismatched data")
    ends = [datetime.fromisoformat(t).replace(tzinfo=timezone.utc) for t in h["time"]]
    return [(e - HOUR, e, v / 2.54) for e, v in zip(ends, h["snowfall"]) if v is not None]


def parse_nws(j):
    out = []
    for v in j["properties"]["snowfallAmount"]["values"]:
        start, dur = v["validTime"].split("/")
        m = re.fullmatch(r"P(?:(\d+)D)?(?:T(\d+)H)?", dur)
        n = int(m.group(1) or 0) * 24 + int(m.group(2) or 0) if m else 0
        if not n:
            raise ValueError("bad duration")
        if v["value"] is not None:
            s = datetime.fromisoformat(start)
            out.append((s, s + n * HOUR, v["value"] / 25.4))
    return out


def total(rows, start, end):
    """Counts the whole amount of any period that overlaps the window, so it leans high."""
    return math.fsum(v for s, e, v in rows if s < end and e > start)


def covers(rows, start, end):
    """True when the periods leave no gap between start and end."""
    at = start
    for s, e, _ in sorted(rows):
        if s <= at < e:
            at = e
    return at >= end


def decide(main, extra, now, cfg):
    """(title, body) or None. main has past and future hours; extra (or None) is a second forecast. now is UTC."""
    local = now.astimezone(ZoneInfo(cfg["tz"]))
    if local.month not in cfg["months"]:
        return None
    kind = "morning" if local.hour < 12 else "evening"
    deadline = local.replace(hour=cfg["deadline_hour"], minute=0, second=0, microsecond=0)
    if kind == "evening":
        deadline += timedelta(days=1)
    deadline = deadline.astimezone(timezone.utc)
    since = now - LOOKBACK[kind] * HOUR
    if main is None or not covers(main, since, max(deadline, now)):
        return tuple(cfg["unsure"])
    fallen = total(main, since, now)
    coming = max(total(rows, now, deadline) for rows in (main, extra or []))
    if fallen + coming < cfg["threshold_in"] - 1e-6:
        return None
    fill = {"fallen": "%.1f" % fallen, "coming": "%.1f" % coming}
    return tuple(t.format(**fill) for t in cfg[kind])


def load_config():
    cfg = json.loads(os.environ["WEATHER_CONFIG"])
    if not (-90 <= float(cfg["lat"]) <= 90 and -180 <= float(cfg["lon"]) <= 180):
        raise ValueError("config")
    ZoneInfo(cfg["tz"])
    for k in ("evening", "morning", "unsure"):
        t, b = cfg[k]
        t.format(fallen="0", coming="0"), b.format(fallen="0", coming="0")
    float(cfg["threshold_in"]), int(cfg["deadline_hour"])
    if not cfg["months"] or any(type(m) is not int or not 1 <= m <= 12 for m in cfg["months"]):
        raise ValueError("config")
    return cfg


def push(title, body):
    token, user = os.environ.get("PUSHOVER_TOKEN"), os.environ.get("PUSHOVER_USER")
    if not token or not user:
        raise RuntimeError("no push keys")
    data = urllib.parse.urlencode({"token": token, "user": user, "title": title, "message": body, "priority": 1}).encode()

    def send():
        if fetch("https://api.pushover.net/1/messages.json", data).get("status") != 1:
            raise RuntimeError("refused")
    retry(send)


def main_source(cfg):
    return parse_open_meteo(fetch("https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode({
        "latitude": cfg["lat"], "longitude": cfg["lon"], "hourly": "snowfall", "past_days": 4,
        "forecast_days": 3, "timezone": "UTC"})))


def extra_source(cfg):
    grid = fetch("https://api.weather.gov/points/%s,%s" % (cfg["lat"], cfg["lon"]))["properties"]["forecastGridData"]
    return parse_nws(fetch(grid))


def quietly(fn, cfg):
    try:
        return retry(lambda: fn(cfg))
    except Exception:
        return None


def run(argv):
    cfg = load_config()
    if "--test" in argv:
        push("Weather push test", "This is only a test. Nothing to do.")
    else:
        msg = decide(quietly(main_source, cfg), quietly(extra_source, cfg), datetime.now(timezone.utc), cfg)
        if msg:
            push(*msg)


if __name__ == "__main__":
    try:
        run(sys.argv)
    except Exception as e:
        sys.exit("check failed: " + type(e).__name__)   # no details: this log is public
    print("check complete")
