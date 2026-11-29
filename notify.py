#!/usr/bin/env python3
"""Store Weather alerts.

Runs from GitHub Actions. At 5 AM Eastern it checks TODAY, at 5 PM it checks
TOMORROW. If any store has a 50%+ chance of rain/snow/ice during business hours
(6 AM - 9 PM), it sends ONE combined notification to the ntfy channel and
writes alerts.json for the web page. On all-clear days nothing is sent.

Usage:  python notify.py [auto|today|tomorrow] [--dry-run]
"""
import json, os, sys, time, urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
HERE = os.path.dirname(os.path.abspath(__file__))
UA = "StoreWeatherAlerts (github.com/" + os.environ.get("GITHUB_REPOSITORY", "store-weather") + ")"
TYPES = [("rain", "🌧", "Rain"), ("snow", "❄️", "Snow"), ("ice", "🧊", "Wintry mix")]


def load(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as f:
        return json.load(f)


def fetch_json(url):
    last = None
    for i in range(4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/geo+json"})
            with urllib.request.urlopen(req, timeout=30) as r:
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


def check_store(store, target, cfg):
    """Return {type: earliest_hour} for qualifying hours on the target date."""
    pt = fetch_json(f"https://api.weather.gov/points/{store[3]},{store[4]}")
    hourly = fetch_json(pt["properties"]["forecastHourly"])
    found = {}
    for p in hourly["properties"]["periods"]:
        st = p["startTime"]  # local time of the store, e.g. 2026-11-29T13:00:00-05:00
        if st[:10] != target:
            continue
        hour = int(st[11:13])
        if not (cfg["business_start"] <= hour < cfg["business_end"]):
            continue
        pop = (p.get("probabilityOfPrecipitation") or {}).get("value") or 0
        if pop >= cfg["threshold"]:
            t = ptype(p.get("shortForecast"))
            found[t] = min(found.get(t, 99), hour)
    return found


def build(regions, results):
    """Group: type -> state -> district (earliest start among its stores)."""
    groups = []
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

    results, failed = {}, []
    for skey, s in regions.items():
        for di, (dname, stores) in enumerate(s["districts"]):
            for si, store in enumerate(stores):
                try:
                    results[(skey, di, si)] = check_store(store, target, cfg)
                except Exception as e:
                    failed.append(store[0])
                    print(f"  ! {store[0]}: {e}")
    total = sum(len(d[1]) for s in regions.values() for d in s["districts"])
    if len(failed) == total:
        sys.exit("Weather service unreachable for every store.")

    groups = build(regions, results)
    day_word = "Today" if mode == "today" else "Tomorrow"
    out = {"key": key, "mode": mode, "date": target, "generated": now.isoformat(timespec="minutes"),
           "groups": groups, "failed": failed}
    if not dry:
        with open(os.path.join(HERE, "alerts.json"), "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)

    if not groups:
        print(f"All clear for {day_word.lower()} ({target}) - no notification sent.")
        return

    body = message(groups, day_word)
    if failed:
        body += f"\n\n({len(failed)} store(s) couldn't be checked)"
    title = f"Store Weather – {day_word} ({target_d:%a %-m/%-d}), 6 AM–9 PM"
    print(title + "\n" + body)
    if dry:
        print("\n[dry run - not sent]")
        return
    page = os.environ.get("PAGE_URL", "").rstrip("/")
    payload = {"topic": cfg["topic"], "title": title, "message": body, "priority": 4, "tags": ["umbrella"]}
    if page:
        payload["click"] = page + "/#alerts"
    req = urllib.request.Request(cfg["ntfy_server"], data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=30) as r:
        print("Sent:", r.status)


if __name__ == "__main__":
    main()
