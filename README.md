# Store Weather

Live weather for LUV Car Wash stores (FL, GA, PA) with rain/snow and freeze alerts.

- `index.html` – the web page (live NWS weather, State → District → Store)
- `stores.json` – store list and districts (edit here to add/rename stores)
- `config.json` – ntfy channel name, business hours (6–21), rain threshold (50%), freeze temperature (`freeze_temp`, 28°F) and how far the freeze check looks (`freeze_until`, 10 AM the morning after the day checked)
- `notify.py` – the alert check
- `.github/workflows/weather-alerts.yml` – runs the check at 5 AM and 5 PM Eastern
- `alerts.json` – written by the alert job; the page shows it as the red alert box

## One-time setup
1. Create a **public** repository named `store-weather` and upload every file in this folder (including the `.github` folder).
2. **Settings → Pages**: Source = *Deploy from a branch*, Branch = `main`, folder `/ (root)` → Save.
3. **Settings → Actions → General → Workflow permissions**: choose *Read and write permissions* → Save.
4. **Actions** tab → *Store weather alerts* → *Run workflow* (when = today, dry run on) to test.

Notes: GitHub may start scheduled runs 5–20 minutes late. If the repository has no activity for 60 days GitHub pauses schedules; the alert job's own saves to `alerts.json` normally keep it active.

## Freeze alerts
The freeze check runs around the clock, not just business hours. A store is flagged when the hourly forecast reaches `freeze_temp` or colder, or when the National Weather Service has a freeze, hard freeze, extreme cold or wind chill warning, watch or advisory for it. The 5 AM run covers today and tonight; the 5 PM run covers tonight, tomorrow and tomorrow night.
