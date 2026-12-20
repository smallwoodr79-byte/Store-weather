#!/usr/bin/env python3
"""Store Weather alerts.

Runs from GitHub Actions. At 5 AM Eastern it checks TODAY, at 5 PM it checks
TOMORROW. If any store has a 50%+ chance of rain/snow/ice during business hours
(6 AM - 9 PM), it sends ONE combined notification to the ntfy channel and
writes alerts.json for the web page. On all-clear days nothing is sent.

Freeze check (protects pipes): from the time of the run until 10 AM the morning
after the day being checked, around the clock (overnight included), it flags a
store if the hourly forecast drops to freeze_temp (config.json) or colder, or if
the National Weather Service has a freeze / hard freeze / extreme cold / wind
chill warning, watch or advisory out for that store's location.

Usage:  python notify.py [auto|today|tomorrow] [--dry-run]
"""
import json, os, sys, time, urllib.error, urllib.request
from datetime import datetime, timedelta, time as dtime
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
HERE = os.path.dirname(os.path.abspath(__file__))
UA = "StoreWeatherAlerts (github.com/" + os.environ.get("GITHUB_REPOSITORY", "store-weather") + ")"
TYPES = [("rain", "🌧", "Rain"), ("snow", "❄️", "Snow"), ("ice", "🧊", "Wintry mix")]
# NWS cold products that mean "protect the pipes". Extreme Cold / Cold Weather
# Advisory replaced the old Wind Chill names in 2024; both are listed.
COLD_EVENTS = ["Hard Freeze Warning", "Freeze Warning", "Extreme Cold Warning", "Wind Chill Warning",
               "Hard Freeze Watch", "Freeze Watch", "Extreme Cold Watch", "Wind Chill Watch",
               "Cold Weather Advisory", "Wind Chill Advisory"]


def load(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as f:
        return json.load(f)


def fetch_json(url, tries=4, timeout=30):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/geo+json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)
        except Exception as e:  # NWS has occasional 500s; retry
            last = e
            time.sleep(2 * (i + 1))
    raise last


def ptype(text):
    t = (text or "").lower()
    if any(k in t for k in ("sleet", "freezing", "ice", "wintry", "rain and snow", "snow and rain")):
        return "ice"
    if "snow" in t or "flurr" in t:
        return "snow"
    return "rain"


def hfmt(h):
    return "12 AM" if h == 0 else f"{h} AM" if h < 12 else "12 PM" if h == 12 else f"{h - 12} PM"


def dayhr(at):
    """'2026-12-17T06:00' -> 'Thu ~6 AM'."""
    d = datetime.fromisoformat(at[:16])
    return f"{d:%a} ~{hfmt(d.hour)}"


def cold_alerts(store):
    """Active NWS freeze/cold products for the store's location (most serious first)."""
    # Fewer retries than the forecast so a slow alerts service can't stall the run.
    data = fetch_json(f"https://api.weather.gov/alerts/active?point={store[3]},{store[4]}", tries=2, timeout=20)
    events = {(f.get("properties") or {}).get("event") for f in data.get("features", [])}
    return [e for e in COLD_EVENTS if e in events]


def check_store(store, target, cfg, fz_start, fz_end):
    """Return {type: earliest_hour} for qualifying hours on the target date,
    plus "freeze": {low, at, nws} when a freeze is expected in the freeze window."""
    pt = fetch_json(f"https://api.weather.gov/points/{store[3]},{store[4]}")
    hourly = fetch_json(pt["properties"]["forecastHourly"])
    found = {}
    low = None
    for p in hourly["properties"]["periods"]:
        st = p["startTime"]  # local time of the store, e.g. 2026-11-29T13:00:00-05:00
        temp = p.get("temperature")
        if temp is not None and fz_start <= datetime.fromisoformat(st) < fz_end:
            if p.get("temperatureUnit") == "C":
                temp = round(temp * 9 / 5 + 32)
            if low is None or temp < low[0]:
                low = (temp, st[:16])
        if st[:10] != target:
            continue
        hour = int(st[11:13])
        if not (cfg["business_start"] <= hour < cfg["business_end"]):
            continue
        pop = (p.get("probabilityOfPrecipitation") or {}).get("value") or 0
        if pop >= cfg["threshold"]:
            t = ptype(p.get("shortForecast"))
            found[t] = min(found.get(t, 99), hour)
    try:
        nws = cold_alerts(store)
    except Exception as e:  # don't lose the temperature check if alerts fail
        nws = []
        print(f"  ! {store[0]} (NWS alerts): {e}")
    if nws or (low and low[0] <= cfg.get("freeze_temp", 28)):
        found["freeze"] = {"low": low[0] if low else None, "at": low[1] if low else None, "nws": nws}
    return found


def build_freeze(regions, results, cfg, fz_end):
    """Freeze group: state -> district (coldest store's low and NWS products)."""
    states = []
    for skey, s in regions.items():
        dists = []
        for di, (dname, stores) in enumerate(s["districts"]):
            hits = [results[(skey, di, si)]["freeze"] for si in range(len(stores))
                    if "freeze" in results.get((skey, di, si), {})]
            if not hits:
                continue
            d = {"name": dname, "index": di, "stores": len(hits), "of": len(stores),
                 "nws": [e for e in COLD_EVENTS if any(e in h["nws"] for h in hits)]}
            temps = [h for h in hits if h["low"] is not None]
            if temps:
                c = min(temps, key=lambda h: (h["low"], h["at"]))
                d.update(low=c["low"], at=c["at"], start=int(c["at"][11:13]))
            dists.append(d)
        if dists:
            states.append({"state": skey, "name": s["name"], "districts": dists})
    if not states:
        return []
    return [{"type": "freeze", "icon": "🥶", "label": "Freeze risk", "temp": cfg.get("freeze_temp", 28),
             "until": fz_end.isoformat(timespec="minutes"), "states": states}]


def build(regions, results, cfg, fz_end):
    """Group: type -> state -> district (earliest start among its stores). Freeze first."""
    groups = build_freeze(regions, results, cfg, fz_end)
    for tkey, icon, label in TYPES:
        states = []
        for skey, s in regions.items():
            dists = []
            for di, (dname, stores) in enumerate(s["districts"]):
                hits = [results[(skey, di, si)][tkey] for si in range(len(stores))
                        if tkey in results.get((skey, di, si), {})]
                if hits:
                    dists.append({"name": dname, "index": di, "start": min(hits), "stores": len(hits), "of": len(stores)})
            if dists:
                states.append({"state": skey, "name": s["name"], "districts": dists})
        if states:
            groups.append({"type": tkey, "icon": icon, "label": label, "states": states})
    return groups


def message(groups, day_word):
    lines = []
    for g in groups:
        if g["type"] == "freeze":
            until = dayhr(g["until"]).replace("~", "")
            lines.append(f"🥶 Freeze risk (low of {g['temp']}°F or colder) through {until}:")
            for s in g["states"]:
                parts = []
                for d in s["districts"]:
                    bits = [f"low {d['low']}°F {dayhr(d['at'])}"] if d.get("low") is not None else []
                    parts.append(f"{d['name']} ({', '.join(bits + d['nws'])})")
                lines.append(f"{s['name']} → " + "; ".join(parts))
            lines.append("Protect the pipes before closing.")
            lines.append("")
            continue
        lines.append(f"{g['icon']} {g['label']} expected in:")
        for s in g["states"]:
            names = ", ".join(f"{d['name']} (~{hfmt(d['start'])})" for d in s["districts"])
            lines.append(f"{s['name']} → {names}")
        lines.append("")
    return "\n".join(lines).strip()


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    dry = "--dry-run" in sys.argv
    mode = args[0] if args else "auto"
    now = datetime.now(ET)
    if mode == "auto":
        # Cron runs at both possible UTC hours (daylight saving); only the one
        # that lands in the 5 AM or 5 PM Eastern hour does anything.
        if now.hour == 5:
            mode = "today"
        elif now.hour == 17:
            mode = "tomorrow"
        else:
            print(f"Not a send hour ({now:%H:%M} ET) - nothing to do.")
            return
    target_d = now.date() + (timedelta(days=1) if mode == "tomorrow" else timedelta(0))
    target = target_d.isoformat()
    key = f"{target}-{mode}"

    cfg, regions = load("config.json"), load("stores.json")
    prev = load("alerts.json")
    if prev.get("key") == key and not dry and "--force" not in sys.argv:
        print(f"Already handled {key} - skipping duplicate run.")
        return

    # Freeze window: from now, around the clock, until 10 AM the morning after
    # the day being checked (5 AM run: today + tonight; 5 PM run: tonight,
    # tomorrow and tomorrow night).
    fz_start = now
    fz_end = datetime.combine(target_d + timedelta(days=1), dtime(cfg.get("freeze_until", 10)), ET)

    results, failed = {}, []
    for skey, s in regions.items():
        for di, (dname, stores) in enumerate(s["districts"]):
            for si, store in enumerate(stores):
                try:
                    results[(skey, di, si)] = check_store(store, target, cfg, fz_start, fz_end)
                except Exception as e:
                    failed.append(store[0])
                    print(f"  ! {store[0]}: {e}")
    total = sum(len(d[1]) for s in regions.values() for d in s["districts"])
    if len(failed) == total:
        sys.exit("Weather service unreachable for every store.")

    groups = build(regions, results, cfg, fz_end)
    day_word = "Today" if mode == "today" else "Tomorrow"
    out = {"key": key, "mode": mode, "date": target, "generated": now.isoformat(timespec="minutes"),
           "groups": groups, "failed": failed}
    if not dry:
        with open(os.path.join(HERE, "alerts.json"), "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)

    if not groups:
        print(f"All clear for {day_word.lower()} ({target}), no freeze through {fz_end:%a %-I %p} - no notification sent.")
        return

    body = message(groups, day_word)
    if failed:
        body += f"\n\n({len(failed)} store(s) couldn't be checked)"
    has_fz = any(g["type"] == "freeze" for g in groups)
    has_wx = any(g["type"] != "freeze" for g in groups)
    title = f"Store Weather – {day_word} ({target_d:%a %-m/%-d}), 6 AM–9 PM"
    if has_fz and not has_wx:
        title = f"Store Weather – Freeze risk through {fz_end:%a} {hfmt(fz_end.hour)}"
    elif has_fz:
        title = title + " + freeze risk"
    print(title + "\n" + body)
    if dry:
        print("\n[dry run - not sent]")
        return
    page = os.environ.get("PAGE_URL", "").rstrip("/")
    payload = {"topic": cfg["topic"], "title": title, "message": body, "priority": 4,
               "tags": (["cold_face"] if has_fz else []) + (["umbrella"] if has_wx else [])}
    if page:
        payload["click"] = page + "/#alerts"
    # The send is the one network call that isn't retried elsewhere, so try it
    # up to 3 times and print the server's own reason if it still fails.
    data = json.dumps(payload).encode("utf-8")
    for i in range(3):
        try:
            req = urllib.request.Request(cfg["ntfy_server"], data=data,
                                         headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=30) as r:
                print("Sent:", r.status)
                return
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300]
            print(f"  ! ntfy send failed (try {i + 1} of 3): HTTP {e.code} {detail}")
        except Exception as e:
            print(f"  ! ntfy send failed (try {i + 1} of 3): {e}")
        time.sleep(10 * (i + 1))
    sys.exit("Couldn't send the notification to ntfy after 3 tries (see the lines above).")


if __name__ == "__main__":
    main()
