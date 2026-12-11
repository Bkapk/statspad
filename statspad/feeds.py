# SPDX-License-Identifier: AGPL-3.0-or-later
"""Glance data: weather (Open-Meteo), markets (Yahoo chart + Frankfurter fallback), calendar (ICS),
Claude/Codex usage limits. Every fetch is free and keyless; each returns plain dicts for the page."""
import datetime as dt
import json
import os
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path

from . import __version__, net

UA = {"User-Agent": "Statspad/" + __version__}     # weather, calendar and markets requests name the app honestly


def get_json(url, timeout=10):
    req = urllib.request.Request(url, headers=UA)
    with net.urlopen(req, timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


# ---------- weather ----------
WMO = {0: "Clear", 1: "Mostly clear", 2: "Partly cloudy", 3: "Cloudy", 45: "Fog", 48: "Fog",
       51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle", 56: "Freezing drizzle", 57: "Freezing drizzle",
       61: "Light rain", 63: "Rain", 65: "Heavy rain", 66: "Freezing rain", 67: "Freezing rain",
       71: "Light snow", 73: "Snow", 75: "Heavy snow", 77: "Snow grains", 80: "Showers", 81: "Showers",
       82: "Heavy showers", 85: "Snow showers", 86: "Snow showers", 95: "Thunderstorm", 96: "Thunderstorm",
       99: "Thunderstorm"}


def weather_icon(code):
    """Icon key for the page: sun, cloud_sun, cloud, fog, rain, snow, storm."""
    if code in (0, 1):
        return "sun"
    if code == 2:
        return "cloud_sun"
    if code == 3:
        return "cloud"
    if code in (45, 48):
        return "fog"
    if code in (71, 73, 75, 77, 85, 86):
        return "snow"
    if code in (95, 96, 99):
        return "storm"
    return "rain"


def weather_url(loc):
    q = {"latitude": loc["lat"], "longitude": loc["lon"], "timezone": "auto", "timeformat": "unixtime",
         "forecast_days": 7,
         "current": "temperature_2m,apparent_temperature,weather_code,is_day,wind_speed_10m,relative_humidity_2m",
         "daily": "weather_code,temperature_2m_max,temperature_2m_min,sunrise,sunset,precipitation_probability_max,"
                  "uv_index_max,wind_speed_10m_max",
         "hourly": "temperature_2m,weather_code,precipitation_probability"}
    return "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(q)


def parse_weather(d, name, now=None):
    now = now or time.time()
    c, day, hr = d["current"], d["daily"], d["hourly"]
    days = []
    for i in range(len(day["time"])):
        days.append({"t": day["time"][i], "code": day["weather_code"][i], "icon": weather_icon(day["weather_code"][i]),
                     "hi": day["temperature_2m_max"][i], "lo": day["temperature_2m_min"][i],
                     "rain": (day.get("precipitation_probability_max") or [None] * 9)[i],
                     "rise": day["sunrise"][i], "set": day["sunset"][i],
                     "uv": (day.get("uv_index_max") or [None] * 9)[i], "wind": (day.get("wind_speed_10m_max") or [None] * 9)[i]})
    hours = []
    rain = hr.get("precipitation_probability") or []
    for i, t in enumerate(hr["time"]):
        if t >= now - 3600 and len(hours) < 12:
            hours.append({"t": t, "temp": hr["temperature_2m"][i], "icon": weather_icon(hr["weather_code"][i]),
                          "rain": rain[i] if i < len(rain) else None})
    return {"name": name, "temp": c["temperature_2m"], "feels": c.get("apparent_temperature"),
            "code": c["weather_code"], "text": WMO.get(c["weather_code"], ""), "icon": weather_icon(c["weather_code"]),
            "is_day": bool(c.get("is_day", 1)), "wind": c.get("wind_speed_10m"), "humidity": c.get("relative_humidity_2m"),
            "utc_offset": d.get("utc_offset_seconds", 0), "days": days, "hours": hours,
            "sun": [{"rise": x["rise"], "set": x["set"]} for x in days[:3]], "updated": now}


def fetch_weather(loc):
    return parse_weather(get_json(weather_url(loc)), loc.get("name", ""))


# ---------- markets ----------
def parse_chart(d, label=None):
    r = d["chart"]["result"][0]
    m = r["meta"]
    price = m.get("regularMarketPrice")
    prev = m.get("chartPreviousClose") or m.get("previousClose")
    closes = [x for x in (((r.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []) if x is not None]
    if len(closes) > 48:  # keep the sparkline light: about 48 points
        step = len(closes) / 48.0
        closes = [closes[int(i * step)] for i in range(48)] + [closes[-1]]
    period = (m.get("currentTradingPeriod") or {}).get("regular") or {}
    now = time.time()
    return {"symbol": m.get("symbol"), "label": label or m.get("symbol"), "price": price, "prev": prev,
            "change": (price - prev) if price is not None and prev else None,
            "pct": ((price - prev) / prev * 100) if price is not None and prev else None,
            "currency": m.get("currency"), "spark": [round(x, 4) for x in closes],
            "open": bool(period and period.get("start", 0) <= now < period.get("end", 0)),
            "time": m.get("regularMarketTime")}


def fetch_quote(sym, label=None):
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/%s?range=1d&interval=5m"
           % urllib.parse.quote(sym, safe="=^"))
    return parse_chart(get_json(url), label)


RANGES = {"1D": ("1d", "5m"), "5D": ("5d", "30m"), "1M": ("1mo", "1d"), "6M": ("6mo", "1d"), "1Y": ("1y", "1wk")}


def parse_series(d):
    """Full series for the detail chart: [[unix, close], ...] plus range high/low."""
    r = d["chart"]["result"][0]
    ts = r.get("timestamp") or []
    closes = ((r.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
    pts = [[t, round(c, 4)] for t, c in zip(ts, closes) if c is not None]
    if len(pts) > 160:
        step = len(pts) / 160.0
        pts = [pts[int(i * step)] for i in range(160)] + [pts[-1]]
    vals = [p[1] for p in pts]
    m = r["meta"]
    return {"symbol": m.get("symbol"), "points": pts, "hi": max(vals) if vals else None, "lo": min(vals) if vals else None,
            "first": vals[0] if vals else None, "last": vals[-1] if vals else None, "currency": m.get("currency"),
            "price": m.get("regularMarketPrice"), "day_hi": m.get("regularMarketDayHigh"),
            "day_lo": m.get("regularMarketDayLow"), "year_hi": m.get("fiftyTwoWeekHigh"), "year_lo": m.get("fiftyTwoWeekLow")}


def fetch_chart(sym, rng):
    span, interval = RANGES[rng]
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/%s?range=%s&interval=%s"
           % (urllib.parse.quote(sym, safe="=^"), span, interval))
    out = parse_series(get_json(url))
    out["range"] = rng
    return out


def parse_geocode(d):
    out = []
    for r in (d.get("results") or [])[:6]:
        place = ", ".join(x for x in (r.get("name"), r.get("admin1"), r.get("country")) if x)
        out.append({"name": r.get("name"), "place": place, "lat": round(r["latitude"], 4), "lon": round(r["longitude"], 4)})
    return out


def geocode(query):
    """Place search for Settings (Open-Meteo geocoding, free, no key)."""
    q = urllib.parse.urlencode({"name": query[:60], "count": 6, "language": "en", "format": "json"})
    return parse_geocode(get_json("https://geocoding-api.open-meteo.com/v1/search?" + q))


def fetch_fx_fallback(base, quote, label):
    """ECB daily rate via Frankfurter when Yahoo fails. No intraday line, so no sparkline."""
    d = get_json("https://api.frankfurter.dev/v1/latest?base=%s&symbols=%s" % (base, quote))
    return {"symbol": base + quote, "label": label, "price": d["rates"][quote], "prev": None, "change": None,
            "pct": None, "currency": quote, "spark": [], "open": False, "time": None, "note": "ECB daily"}


class MarketsProvider:
    """The seam for the Markets module (off by default; its data source is still to be decided, OPEN-QUESTIONS
    Q18). A provider has a name and two calls, both run in a worker thread and may raise:
      quotes(symbols) -> [{"symbol", "label", "price", "prev", "change", "pct", "currency", "spark", "open", "time"}]
      chart(symbol, range) -> {"symbol", "points": [[unix, close]], "hi", "lo", "first", "last", "range", ...}
    with range one of RANGES. A new source is a subclass plus an entry in MARKET_PROVIDERS."""
    name = None

    def quotes(self, symbols):
        raise NotImplementedError

    def chart(self, sym, rng):
        raise NotImplementedError


class YahooChart(MarketsProvider):
    """Today's source, carried over from v2: Yahoo's chart endpoint, Frankfurter (ECB) for currencies when it fails."""
    name = "yahoo"

    def quotes(self, symbols):
        return fetch_markets(symbols)

    def chart(self, sym, rng):
        return fetch_chart(sym, rng)


MARKET_PROVIDERS = {"yahoo": YahooChart()}


def markets_provider(cfg):
    """The provider config.json names ("markets_provider"), else the built-in one."""
    return MARKET_PROVIDERS.get((cfg or {}).get("markets_provider") or "yahoo") or MARKET_PROVIDERS["yahoo"]


def fetch_markets(symbols):
    out = []
    for s in symbols:
        sym, label = s.get("symbol"), s.get("label")
        try:
            q = fetch_quote(sym, label)
        except Exception:
            q = None
            fx = re.fullmatch(r"([A-Z]{3})([A-Z]{3})=X", sym or "") or re.fullmatch(r"([A-Z]{3})=X", sym or "")
            if fx:
                base, quote = (fx.group(1), fx.group(2)) if fx.lastindex == 2 else ("USD", fx.group(1))
                try:
                    q = fetch_fx_fallback(base, quote, label or sym)
                except Exception:
                    q = None
        out.append(q or {"symbol": sym, "label": label or sym, "price": None, "pct": None, "spark": []})
    return out


# ---------- calendar (private iCal link) ----------
def parse_ics(text, now=None, days=7, limit=20, tz=None):
    """Events from today to today+days, recurring ones expanded. Returns a list sorted by start."""
    import icalendar
    import recurring_ical_events
    tz = tz or dt.datetime.now().astimezone().tzinfo
    now = now or dt.datetime.now(tz)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + dt.timedelta(days=days)
    cal = icalendar.Calendar.from_ical(text)
    out = []
    for ev in recurring_ical_events.of(cal).between(start, end):
        s, e = ev.get("DTSTART").dt, ev.get("DTEND").dt if ev.get("DTEND") else None
        all_day = not isinstance(s, dt.datetime)
        if all_day:
            s = dt.datetime(s.year, s.month, s.day, tzinfo=tz)
            e = dt.datetime(e.year, e.month, e.day, tzinfo=tz) if e else s + dt.timedelta(days=1)
        else:
            s = s.astimezone(tz) if s.tzinfo else s.replace(tzinfo=tz)
            e = (e.astimezone(tz) if e.tzinfo else e.replace(tzinfo=tz)) if isinstance(e, dt.datetime) else s
        if e <= now and not all_day:
            continue
        out.append({"title": str(ev.get("SUMMARY") or "Busy"), "start": int(s.timestamp()), "end": int(e.timestamp()),
                    "all_day": all_day, "where": str(ev.get("LOCATION") or "")[:60],
                    "notes": " ".join(str(ev.get("DESCRIPTION") or "").split())[:400]})
    out.sort(key=lambda x: (x["start"], not x["all_day"]))
    return out[:limit]


CAL_DAYS = (7, 14, 30)   # calendar range presets (Settings)
CAL_AHEAD = 60           # how far "Up next" looks when the range is empty
CAL_MAX_BYTES = 5 * 1024 * 1024   # a bigger calendar file is refused, not read into memory


def calendar_view(text, days=7, now=None, tz=None):
    """{"events": events in the range (max 20), "next": the first event that hasn't started yet within
    CAL_AHEAD days (it may lie beyond the range), "days": days}."""
    tz = tz or dt.datetime.now().astimezone().tzinfo
    now = now or dt.datetime.now(tz)
    every = parse_ics(text, now=now, days=max(days, CAL_AHEAD), limit=400, tz=tz)
    end = (now.replace(hour=0, minute=0, second=0, microsecond=0) + dt.timedelta(days=days)).timestamp()
    t = now.timestamp()
    nxt = next((e for e in every if e["start"] >= t), None)
    return {"events": [e for e in every if e["start"] < end][:20], "next": nxt, "days": days}


def fetch_calendar(url, days=7):
    if url.startswith("webcal://"):
        url = "https://" + url[len("webcal://"):]
    if not url.lower().startswith("https://"):
        raise ValueError("not an https link")
    req = urllib.request.Request(url, headers=UA)
    with net.urlopen_https(req, 15) as r:
        data = r.read(CAL_MAX_BYTES + 1)
    if len(data) > CAL_MAX_BYTES:
        raise ValueError("calendar too large")
    return calendar_view(data, days)


# ---------- usage limits ----------
def claude_usage_from_event(ev, now=None):
    """From a Claude Code stream-json `rate_limit_event`: percent used of the 5-hour and weekly windows."""
    info = (ev or {}).get("rate_limit_info") or {}
    win = info.get("unifiedWindows") or {}
    out = {}
    for key, name in (("five_hour", "session"), ("seven_day", "week")):
        w = win.get(key)
        if w and w.get("utilization") is not None:
            out[name] = {"pct": round(float(w["utilization"]) * 100, 1), "resets": w.get("resetsAt")}
    models = []  # any other weekly window the CLI reports, e.g. seven_day_opus -> "Opus"
    for key in sorted(win):
        w = win[key]
        if key.startswith("seven_day_") and isinstance(w, dict) and w.get("utilization") is not None:
            label = key[len("seven_day_"):].replace("_", " ").strip().title()[:24]
            if label:
                models.append({"name": label, "pct": round(float(w["utilization"]) * 100, 1), "resets": w.get("resetsAt")})
    if not out:
        return None
    if models:
        out["models"] = models
    out["updated"] = now or time.time()
    return out


PLANS = {"claude_max": "Max", "claude_pro": "Pro", "claude_team": "Team", "claude_enterprise": "Enterprise"}


def claude_plan(home=None):
    """Plan name from Claude Code's own .claude.json (only oauthAccount.organizationType is read).

    Without `home`, $CLAUDE_CONFIG_DIR/.claude.json wins when it exists, else ~/.claude.json."""
    if home:
        paths = [Path(home) / ".claude.json"]
    else:
        paths = []
        cfg = os.environ.get("CLAUDE_CONFIG_DIR")
        if cfg:
            paths.append(Path(cfg) / ".claude.json")
        paths.append(Path.home() / ".claude.json")
    org = None
    for p in paths:
        try:
            org = (json.loads(p.read_text(encoding="utf-8")).get("oauthAccount") or {}).get("organizationType")
        except (OSError, ValueError, AttributeError):
            continue
        break
    if org is None:
        return None
    if not isinstance(org, str) or not org:
        return None
    return PLANS.get(org) or org.replace("claude_", "").replace("_", " ").title()[:20]


def codex_home():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def codex_usage(home=None, now=None, days=21):
    """Last `rate_limits` the Codex CLI logged in its own session files (~/.codex/sessions). Read-only.
    A window whose reset time has passed is reported as 0% (nothing used since), flagged `reset`."""
    now = now or time.time()
    base = Path(home or codex_home()) / "sessions"
    if not base.is_dir():
        return None
    files = []
    for i in range(days):
        d = dt.date.fromtimestamp(now) - dt.timedelta(days=i)
        day = base / ("%04d" % d.year) / ("%02d" % d.month) / ("%02d" % d.day)
        if day.is_dir():
            files.extend(day.glob("rollout-*.jsonl"))
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    for f in files[:8]:
        rl = None
        try:
            with open(f, "rb") as fh:
                fh.seek(0, 2)
                fh.seek(max(0, fh.tell() - 400000))
                tail = fh.read().decode("utf-8", "replace")
        except OSError:
            continue
        for line in reversed(tail.splitlines()):
            if '"rate_limits"' not in line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            rl = _find_key(obj, "rate_limits")
            if rl:
                break
        if not rl:
            continue
        out = {}
        for key, name in (("primary", "session"), ("secondary", "week")):
            w = rl.get(key)
            if not w or w.get("used_percent") is None:
                continue
            resets = w.get("resets_at")
            gone = bool(resets and resets <= now)
            out[name] = {"pct": 0.0 if gone else float(w["used_percent"]), "resets": None if gone else resets,
                         "reset": gone, "window_min": w.get("window_minutes")}
        if out:
            out["updated"] = f.stat().st_mtime
            out["plan"] = rl.get("plan_type")
            return out
    return None


def _find_key(o, key):
    if isinstance(o, dict):
        if key in o and isinstance(o[key], dict):
            return o[key]
        for v in o.values():
            r = _find_key(v, key)
            if r:
                return r
    elif isinstance(o, list):
        for v in o:
            r = _find_key(v, key)
            if r:
                return r
    return None
