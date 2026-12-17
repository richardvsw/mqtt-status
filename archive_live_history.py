"""Archive the dashboard's per-minute broker samples into live_history/.

The dashboard (meshbot.rivi.my.id) samples every broker about once a minute
and keeps 48 hours. Each GitHub Actions run pulls whatever is newer than the
last archived sample and appends it to one plain-text file per day (WIB):

    live_history/YYYY-MM-DD.txt
    line 1:  # hosts: mqtt.meshnode.id mqtt1.meshnode.id ...
    other:   <unix ts> <s><ms> <s><ms> ...   (s: u up, a auth rejected, d down)

If the dashboard is offline the step does nothing; the 10-minute check from
check_and_render.py still records the status as before, so nothing breaks.
"""
import json, os, sys, urllib.request
from datetime import datetime, timedelta, timezone

URL = "https://meshbot.rivi.my.id/api/public/broker-samples"
DIR = "live_history"
WIB = timezone(timedelta(hours=7))
os.makedirs(DIR, exist_ok=True)
last_path = os.path.join(DIR, "_last")
try:
    last = int(open(last_path).read().strip())
except Exception:
    last = 0
try:
    with urllib.request.urlopen(f"{URL}?since={last}", timeout=20) as r:
        data = json.load(r)
except Exception as e:
    print(f"dashboard unreachable, nothing archived: {e}")
    sys.exit(0)
hosts, samples = data.get("hosts", []), data.get("samples", [])
if not samples:
    print("no new samples")
    sys.exit(0)
by_day = {}
for line in samples:
    ts = int(line.split(" ", 1)[0])
    by_day.setdefault(datetime.fromtimestamp(ts, WIB).strftime("%Y-%m-%d"), []).append(line)
    last = max(last, ts)
for day, lines in by_day.items():
    path = os.path.join(DIR, f"{day}.txt")
    new = not os.path.exists(path)
    with open(path, "a") as f:
        if new:
            f.write("# hosts: " + " ".join(hosts) + "\n")
        f.write("\n".join(lines) + "\n")
open(last_path, "w").write(str(last))
print(f"archived {len(samples)} samples into {len(by_day)} day file(s)")
