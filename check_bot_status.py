"""
Standalone bot/service status checker + page generator (bot-status.html).
Mirrors check_and_render.py's own structure closely (sharded history,
CONFIRM_THRESHOLD debounce, REAL_INCIDENTS reconstruction, severity
gradient, click-to-open day popover) -- same shape, different data
source and different "hosts".

Runs from GitHub Actions only (.github/workflows/check-status.yml),
~10 min via external cron. Checks mesh_bot/meshtasticd over HTTP
against the bot's own public status API (meshbot.rivi.my.id, see
PUBLIC_STATUS_URL below) rather than local systemd/API access, so it
needs no special network path to the home LXC -- a failed/timed-out
request just means "can't confirm the bot is up," reported as down.

2026-09-09: used to also run from this box's own LXC (via
mqtt-status-lxc.timer, every 2 min) -- dropped once this script's own
2026-09-04 rewrite (see PUBLIC_STATUS_URL below) made it behave
identically wherever it runs, leaving no local-only advantage to
justify running it a second time there.
"""
from html import escape as _esc
import json
import os
import subprocess
import time
import urllib.request
import urllib.error
from datetime import datetime, timezone, timedelta

# 2026-09-04: this always runs from GitHub Actions now (see
# PUBLIC_STATUS_URL below) -- the old IS_CI split and the local-file
# EVENT_LOG_* constants (this box's own bot_events.jsonl, unreachable
# from a GitHub Actions runner) are gone; event data comes over HTTP
# from /api/public/events instead (see _load_bot_events()).

WIB = timezone(timedelta(hours=7))
HISTORY_DIR = "bot_history"
LOG_PATH = "bot_log.jsonl"
STATE_PATH = "bot_state.json"
OUT_PATH = "bot-status.html"
HISTORY_DAYS = 30
HISTORY_RETENTION_DAYS = 400
# 2026-09-09: same fix as check_and_render.py's own LOG_RETENTION_DAYS --
# bot_log.jsonl was never trimmed either. See that file's comment for
# the full reasoning.
LOG_RETENTION_DAYS = 90
CONFIRM_THRESHOLD = 2

# 2026-09-17: push a real-time ntfy.sh alert on a CONFIRMED bot/meshtasticd
# up/down transition -- same debounced-transition-only approach as
# check_and_render.py's own broker alerts, deliberately a SEPARATE topic
# (NTFY_TOPIC_BOT) from that script's NTFY_TOPIC_BROKER, per user request
# to keep mqtt-status and bot-status alerts apart. This one reuses
# rivbot-ui's existing watchdog topic value (same category of alert --
# "is the bot healthy" -- as the watchdog's own restart notifications).
def _ntfy_notify(title, message, priority="default"):
    topic = os.environ.get("NTFY_TOPIC_BOT")
    if not topic:
        return
    try:
        import urllib.request as _ureq
        req = _ureq.Request(
            f"https://ntfy.sh/{topic}",
            data=message.encode("utf-8"),
            headers={"Title": title, "Priority": priority, "Tags": "robot"},
            method="POST",
        )
        _ureq.urlopen(req, timeout=10)
    except Exception as e:
        print(f"ntfy push failed: {e}")

SERVICES = ["mesh_bot", "meshtasticd"]
SERVICE_LABEL = {
    "mesh_bot": "mesh_bot.service",
    "meshtasticd": "meshtasticd.service",
    "bot": "Bot",
}
# 2026-09-09: plain-language cause text for the "Penyebab" line below --
# SERVICE_LABEL's own names (mesh_bot.service/meshtasticd.service) are
# internal process names with no meaning to a visitor. This describes
# what each one actually failing MEANS in practice, in Bahasa
# Indonesia, matching the rest of the page's language.
CAUSE_LABEL = {
    "mesh_bot": "Program bot tidak merespon",
    "meshtasticd": "Koneksi ke radio mesh terputus",
}
# 2026-09-09: mesh_bot.service vs meshtasticd.service is an internal
# implementation detail (mesh_bot is our own Python process, meshtasticd
# is the separate daemon it talks to over a local API) -- a visitor to
# this public page has no way to know what either one does or which one
# they should care about, so the page now shows ONE combined row instead
# of two unexplained service names. Both underlying checks still run and
# still get logged (see the "bot" entry derived from them below) so a
# problem is still fully diagnosable from bot_log.jsonl/bot_state.json,
# just not exposed as two separate public-facing rows anymore.
DISPLAY_SERVICES = ["bot"]

# 2026-09-04: replaces the old two-sided design (a local LXC check that
# git-committed its results, plus a GitHub-Actions-side "has the LXC
# committed recently" staleness inference standing in for a real check
# it couldn't make itself) with one direct HTTP check against the bot's
# own public status API (meshbot.rivi.my.id), reachable from anywhere,
# including this script running on a GitHub Actions runner. The local
# LXC-side git push/pull/discard dance is gone entirely -- no more
# credential-helper HOME hack, no more risk of an uncommitted local edit
# to this very file getting silently discarded by the next automated
# pull (confirmed live: that happened to this file's own staleness-badge
# fix before this rewrite existed). A failed/timed-out request now
# directly means "can't confirm the bot is up," reported as down for
# BOTH services rather than an ambiguous "last known state, possibly
# stale" -- more accurate than the git-staleness proxy ever was, since
# it's testing actual reachability instead of inferring it.
PUBLIC_STATUS_URL = "https://meshbot.rivi.my.id/api/public/status"
PUBLIC_EVENTS_URL = "https://meshbot.rivi.my.id/api/public/events"
PUBLIC_API_TIMEOUT = 15
PUBLIC_ACTIVITY_URL = "https://meshbot.rivi.my.id/api/public/activity"


def sh(cmd):
    try:
        return subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=15).stdout.strip()
    except Exception:
        return ""


def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, data):
    with open(path, "w") as f:
        json.dump(data, f)


def _load_history():
    merged = {}
    if os.path.isdir(HISTORY_DIR):
        for fname in sorted(os.listdir(HISTORY_DIR)):
            if fname.endswith(".json"):
                merged.update(load_json(os.path.join(HISTORY_DIR, fname), {}))
    return merged


def _save_history(history):
    os.makedirs(HISTORY_DIR, exist_ok=True)
    by_month = {}
    for d, hosts in history.items():
        by_month.setdefault(d[:7], {})[d] = hosts
    for fname in os.listdir(HISTORY_DIR):
        if fname.endswith(".json") and fname[:-5] not in by_month:
            os.remove(os.path.join(HISTORY_DIR, fname))
    for ym, days in by_month.items():
        save_json(os.path.join(HISTORY_DIR, f"{ym}.json"), days)


now = time.time()
state = load_json(STATE_PATH, {})
meta = state.setdefault("_meta", {})

checks = {}  # service -> "up" / "down"

try:
    with urllib.request.urlopen(PUBLIC_STATUS_URL, timeout=PUBLIC_API_TIMEOUT) as resp:
        pub = json.load(resp)
    checks["mesh_bot"] = "up" if pub.get("bot_service") == "active" else "down"
    checks["meshtasticd"] = "up" if pub.get("meshtasticd_service") == "active" else "down"
    if pub.get("last_reply_ago") is not None:
        meta["last_reply_ts"] = now - pub["last_reply_ago"]
    if pub.get("restart_count") is not None:
        meta["restart_count"] = pub["restart_count"]
    if pub.get("load"):
        meta["load"] = pub["load"]
        meta["load_ts"] = now
    if pub.get("sources"):
        meta["sources"] = pub["sources"]
        meta["sources_ts"] = now
except Exception as e:
    print(f"public status API unreachable, reporting down: {e}")
    checks["mesh_bot"] = "down"
    checks["meshtasticd"] = "down"

# The one row the public page actually shows -- "up" only when BOTH
# underlying checks are up, same all-or-nothing standard a visitor
# would apply themselves if asked "is the bot working". Runs through
# the exact same confirm-threshold/history/incident-tracking pipeline
# as mesh_bot/meshtasticd below (it's just another key in `checks`),
# so its own uptime %, incident log, and calendar are all real,
# independently-tracked data for "bot", not a display-only merge of
# the other two.
checks["bot"] = "up" if checks["mesh_bot"] == "up" and checks["meshtasticd"] == "up" else "down"

# 2026-09-09: refine each newly-detected outage's START time using
# CT104's own fast (~25-50s confirm) transition log -- see
# public_site.py's _bot_live_loop/_append_transition_log. Never decides
# WHETHER an outage happened (that's still this run's own raw check
# plus CONFIRM_THRESHOLD below), only tightens the recorded timestamp
# from this run's ~10-min granularity down to the LXC's ~25-50s one.
# Falls back to `now` if the LXC has no recent-enough entry (offline,
# or the blip was too short-lived for even ITS debounce to catch).
REFINE_WINDOW_SECONDS = 900
_lxc_bot_down_ts = {}  # svc -> latest down-transition ts within the window
try:
    with urllib.request.urlopen("https://meshbot.rivi.my.id/api/public/bot-log", timeout=8) as resp:
        _lxc_bot_log = json.load(resp).get("log", [])
    _refine_cutoff = now - REFINE_WINDOW_SECONDS
    for _entry in _lxc_bot_log:
        if _entry.get("status") == "down" and _entry.get("ts", 0) >= _refine_cutoff:
            _svc = _entry.get("svc")
            if _svc and _entry["ts"] > _lxc_bot_down_ts.get(_svc, 0):
                _lxc_bot_down_ts[_svc] = _entry["ts"]
except Exception as e:
    print(f"bot-log refine: fetch failed, falling back to this run's own timing: {e}")

for svc, status in checks.items():
    st = state.setdefault(svc, {"current_outage_start": None, "consecutive_fails": 0, "provisional_start": None})
    st.setdefault("consecutive_fails", 0)
    st.setdefault("provisional_start", None)
    _was_confirmed_down = st["current_outage_start"] is not None
    if status == "up":
        st["consecutive_fails"] = 0
        st["provisional_start"] = None
        st["current_outage_start"] = None
    else:
        st["consecutive_fails"] += 1
        if st["provisional_start"] is None:
            if svc == "bot":
                # Earliest of whichever underlying service(s) are
                # currently down -- "bot" as a whole has been broken
                # since the FIRST thing broke, not since the last one.
                _candidates = [_lxc_bot_down_ts[s] for s in ("mesh_bot", "meshtasticd")
                               if checks.get(s) != "up" and s in _lxc_bot_down_ts]
                st["provisional_start"] = min(_candidates) if _candidates else now
            else:
                st["provisional_start"] = _lxc_bot_down_ts.get(svc, now)
        if st["consecutive_fails"] >= CONFIRM_THRESHOLD:
            st["current_outage_start"] = st["provisional_start"]
        else:
            st["current_outage_start"] = None

    _confirmed_down = st["current_outage_start"] is not None
    if _confirmed_down and not _was_confirmed_down:
        _ntfy_notify(f"{svc} DOWN", f"Confirmed down. https://meshbot.rivi.my.id/bot-status.html", priority="high")
    elif _was_confirmed_down and not _confirmed_down:
        _ntfy_notify(f"{svc} recovered", "Back up.", priority="default")

save_json(STATE_PATH, state)

if checks:
    with open(LOG_PATH, "a") as f:
        f.write(json.dumps({"ts": now, "checks": checks}) + "\n")

_log_cutoff_ts = now - LOG_RETENTION_DAYS * 86400
try:
    with open(LOG_PATH) as _f:
        _kept_lines = [_line for _line in _f if _line.strip() and
                       json.loads(_line).get("ts", 0) >= _log_cutoff_ts]
    with open(LOG_PATH + ".tmp", "w") as _f:
        _f.writelines(_kept_lines)
    os.replace(LOG_PATH + ".tmp", LOG_PATH)
except Exception as e:
    print(f"log trim failed, leaving {LOG_PATH} as-is this run: {e}")

# 2026-08-23: recomputed fresh from bot_log.jsonl every run instead of
# an incrementally-updated counter -- see this file's own module
# docstring note above load_json/save_json for the full reasoning.
# cutoff matches the same HISTORY_RETENTION_DAYS trim the old
# increment-based version applied to the loaded dict.
history = {}
_cutoff_date = (datetime.fromtimestamp(now, WIB) - timedelta(days=HISTORY_RETENTION_DAYS)).strftime("%Y-%m-%d")
try:
    with open(LOG_PATH) as f:
        for _line in f:
            _line = _line.strip()
            if not _line:
                continue
            try:
                _rec = json.loads(_line)
            except json.JSONDecodeError:
                continue
            _d = datetime.fromtimestamp(_rec["ts"], WIB).strftime("%Y-%m-%d")
            if _d < _cutoff_date:
                continue
            _bucket = history.setdefault(_d, {})
            for _svc, _status in _rec.get("checks", {}).items():
                _slot = _bucket.setdefault(_svc, {"up": 0, "total": 0, "down": 0})
                _slot["total"] += 1
                if _status == "up":
                    _slot["up"] += 1
                else:
                    _slot["down"] += 1
except FileNotFoundError:
    pass
_save_history(history)

day_labels = [(datetime.fromtimestamp(now, WIB) - timedelta(days=i)).strftime("%Y-%m-%d")
              for i in range(HISTORY_DAYS - 1, -1, -1)]


def _fmt_clock_duration(seconds):
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds} detik"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} menit"
    hours = minutes // 60
    rem_minutes = minutes % 60
    return f"{hours} jam" if rem_minutes == 0 else f"{hours} jam {rem_minutes} menit"


def fmt_duration(seconds):
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}dtk"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes}m"
    hours = minutes // 60
    if hours < 24:
        return f"{hours}j {minutes % 60}m"
    days = hours // 24
    return f"{days}h {hours % 24}j"


def _build_real_incidents():
    MERGE_GAP_SECONDS = 600
    incidents = {}
    open_incident = {}
    try:
        with open(LOG_PATH) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                ts = rec.get("ts")
                for svc, status in rec.get("checks", {}).items():
                    incidents.setdefault(svc, [])
                    key = svc
                    if status == "down":
                        if key not in open_incident:
                            open_incident[key] = ts
                    elif key in open_incident:
                        start = open_incident.pop(key)
                        lst = incidents[svc]
                        if lst and (start - lst[-1]["end"]) <= MERGE_GAP_SECONDS:
                            lst[-1]["end"] = ts
                        else:
                            lst.append({"start": start, "end": ts})
    except FileNotFoundError:
        pass
    for svc, start in open_incident.items():
        lst = incidents.setdefault(svc, [])
        if lst and lst[-1]["end"] is not None and (start - lst[-1]["end"]) <= MERGE_GAP_SECONDS:
            lst[-1]["end"] = None
        else:
            lst.append({"start": start, "end": None})
    return incidents


REAL_INCIDENTS = _build_real_incidents()

# 2026-08-23: see check_and_render.py's identical comment -- lets the
# live "Down · Xm" badge agree with the incident popover's merged
# duration instead of resetting on a brief mid-outage recovery blip.
_OPEN_INCIDENT_START = {}
for _svc, _incs in REAL_INCIDENTS.items():
    if _incs and _incs[-1]["end"] is None:
        _OPEN_INCIDENT_START[_svc] = _incs[-1]["start"]


def _clip_incidents_to_day(svc, d):
    day_start = datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=WIB).timestamp()
    day_end = day_start + 86400
    out = []
    for inc in REAL_INCIDENTS.get(svc, []):
        seg_start = max(inc["start"], day_start)
        seg_end_raw = inc["end"] if inc["end"] is not None else now
        seg_end = min(seg_end_raw, day_end)
        if seg_end <= seg_start:
            continue
        if inc["end"] is None and seg_end_raw <= day_end:
            end_clock = "sekarang"
        elif seg_end >= day_end:
            end_clock = "24:00"
        else:
            end_clock = datetime.fromtimestamp(seg_end, WIB).strftime("%H:%M")
        out.append({
            "kind": "down",
            "label": "Down",
            "seconds": seg_end - seg_start,
            "start_clock": datetime.fromtimestamp(seg_start, WIB).strftime("%H:%M"),
            "end_clock": end_clock,
        })
    return out


_SEVERITY_STOPS = [
    (100.0, (0x76, 0xad, 0x2a)),
    (99.5,  (0x9a, 0xb4, 0x2a)),
    (97.0,  (0xd9, 0xa9, 0x2a)),
    (90.0,  (0xe6, 0xa8, 0x2a)),
    (75.0,  (0xe8, 0x61, 0x36)),
    (0.0,   (0xe0, 0x43, 0x43)),
]


_ID_MONTHS_FULL = [
    "", "Januari", "Februari", "Maret", "April", "Mei", "Juni",
    "Juli", "Agustus", "September", "Oktober", "November", "Desember",
]
_ID_MONTHS_ABBR = [
    "", "Jan", "Feb", "Mar", "Apr", "Mei", "Jun",
    "Jul", "Agu", "Sep", "Okt", "Nov", "Des",
]


def _id_strftime_dmy(ts, tz):
    # datetime.strftime's %b/%B are locale-dependent (usually English on
    # this server) -- the page is otherwise all Indonesian, so spell
    # out the Indonesian month name/abbreviation ourselves instead of
    # depending on system locale.
    dt = datetime.fromtimestamp(ts, tz)
    return dt, _ID_MONTHS_ABBR[dt.month], _ID_MONTHS_FULL[dt.month]


def _severity_color(pct):
    pct = max(0.0, min(100.0, pct))
    for (p1, c1), (p2, c2) in zip(_SEVERITY_STOPS, _SEVERITY_STOPS[1:]):
        if pct >= p1:
            return f"#{c1[0]:02x}{c1[1]:02x}{c1[2]:02x}"
        if pct >= p2:
            t = (p1 - pct) / (p1 - p2)
            r = round(c1[0] + (c2[0] - c1[0]) * t)
            g = round(c1[1] + (c2[1] - c1[1]) * t)
            b = round(c1[2] + (c2[2] - c1[2]) * t)
            return f"#{r:02x}{g:02x}{b:02x}"
    last = _SEVERITY_STOPS[-1][1]
    return f"#{last[0]:02x}{last[1]:02x}{last[2]:02x}"


def host_uptime_pct(svc):
    up_sum, total_sum = 0, 0
    for d in day_labels:
        slot = history.get(d, {}).get(svc)
        if slot:
            up_sum += slot.get("up", 0)
            total_sum += slot.get("total", 0)
    if total_sum == 0:
        return None
    return up_sum / total_sum * 100


def day_bar_html(svc):
    import html as _html
    bars = []
    for d in day_labels:
        slot = history.get(d, {}).get(svc)
        if not slot or slot["total"] == 0:
            bars.append(f'<div class="bar nodata" data-date="{d}" data-status="nodata"></div>')
            continue
        total = slot["total"]
        pct = slot["up"] / total * 100
        incidents = _clip_incidents_to_day(svc, d)
        if incidents:
            color = _severity_color(pct)
            cls = "up" if pct >= 99.5 else ("warn" if pct >= 90 else "down")
        else:
            color = _severity_color(100.0)
            cls = "up"
        incidents_attr = _html.escape(json.dumps(incidents), quote=True)
        is_today = "1" if d == day_labels[-1] else "0"
        bars.append(
            f'<div class="bar" style="background:{color}" data-date="{d}" data-status="{cls}" '
            f'data-pct="{pct:.0f}" data-today="{is_today}" data-incidents="{incidents_attr}"></div>')
    return "".join(bars)


rows = []
up_count = 0
down_svcs = []
for svc in DISPLAY_SERVICES:
    st = state.get(svc, {})
    down = st.get("current_outage_start") is not None
    if not down:
        up_count += 1
    else:
        down_svcs.append(SERVICE_LABEL[svc])
    if down:
        _start = _OPEN_INCIDENT_START.get(svc, st["current_outage_start"])
        dur = fmt_duration(now - _start)
        status_label, status_class = f"Down · {dur}", "down"
    else:
        status_label, status_class = "Aktif", "up"
    uptime_pct = host_uptime_pct(svc)
    uptime_label = f"{uptime_pct:.2f} % uptime" if uptime_pct is not None else "belum ada data"
    extra = ""
    if svc == "bot" and meta.get("last_reply_ts"):
        ago = fmt_duration(now - meta["last_reply_ts"])
        extra = f'<div class="row-extra">Balasan terakhir: {ago} lalu</div>'
    if svc == "bot" and meta.get("restart_count") is not None:
        extra += f'<div class="row-extra">Restart tercatat: {meta["restart_count"]}x</div>'
    # Down cause: still worth surfacing WHICH underlying check is
    # failing (mesh_bot vs meshtasticd) even though they're no longer
    # separate public rows -- otherwise a real problem becomes totally
    # opaque ("Bot: Down", no further info) instead of just less
    # cluttered on the happy path.
    if svc == "bot" and down:
        _causes = [CAUSE_LABEL[s] for s in ("mesh_bot", "meshtasticd") if checks.get(s) != "up"]
        if _causes:
            extra += f'<div class="row-extra">Penyebab: {"; ".join(_causes)}</div>'
    rows.append(f'''
        <div class="row">
          <div class="row-top">
            <div class="row-left"><span class="dot {status_class}"></span><span class="host">{SERVICE_LABEL[svc]}</span></div>
            <div class="status {status_class}">{status_label}</div>
          </div>
          {extra}
          <div class="bars">{day_bar_html(svc)}</div>
          <div class="bars-caption row-caption">
            <span>{HISTORY_DAYS} hari lalu</span>
            <span class="caption-line"></span>
            <span>{uptime_label}</span>
            <span class="caption-line"></span>
            <span>Hari ini</span>
          </div>
        </div>''')

def _load_html():
    """Radio channel use and MQTT message rate. A tile is left out when its number is missing or old."""
    ld = meta.get("load") or {}
    if now - meta.get("load_ts", 0) > 30 * 60:
        ld = {}
    tiles = []
    cu = ld.get("chutil")
    if cu is not None:
        cls, word = ("up", "Lancar") if cu < 25 else ("warn", "Ramai") if cu < 40 else ("down", "Padat")
        tiles.append(f'''
      <div class="load-tile">
        <div class="load-name">Pemakaian kanal radio</div>
        <div class="load-val {cls}">{cu:.1f}<small> %</small></div>
        <div class="load-bar"><i class="{cls}" style="width:{min(cu, 100):.0f}%"></i></div>
        <div class="load-sub"><span class="status {cls}">{word}</span> · rata-rata {ld.get("nodes") or "?"} node, per jam</div>
      </div>''')
    mq = ld.get("mqtt_per_min")
    if mq is not None:
        origin = "dari broker" if ld.get("mqtt_from") == "broker" else "dilihat bot"
        kinds = ld.get("mqtt_kinds") or {}
        split = ""
        if kinds:
            top = max(sum(kinds.values()), 1)
            rows = "".join(
                f'<div class="kind"><span>{k.capitalize()}</span><span class="kind-bar"><i class="{"chat" if k == "chat" else ""}" style="width:{min(v / top * 100, 100):.0f}%"></i></span><b>{v}</b></div>'
                for k, v in sorted(kinds.items(), key=lambda kv: (kv[0] == "lainnya", -kv[1])))
            split = f'<div class="kinds">{rows}</div>'
        tiles.append(f'''
      <div class="load-tile">
        <div class="load-name">Trafik MQTT</div>
        <div class="load-val">{mq:,}<small> pesan/menit</small></div>
        {split}
        <div class="load-sub">{origin} · semua jenis paket</div>
      </div>''')
    if not tiles:
        return ""
    return f'''<h2 class="section-title">Beban</h2>
    <div class="load-grid">{"".join(tiles)}</div>'''


_SOURCE_STATE = {"up": ("up", "Tersambung"), "stale": ("warn", "Data lama"),
                 "down": ("down", "Gangguan"), "unknown": ("warn", "Belum dicek")}


def _sources_html():
    """The outside services the bot answers from, each with its last good sync.
    Kept apart from the service count: a source being down is not the bot down."""
    sources = meta.get("sources") or []
    if not sources:
        return ""
    # an old list (bot unreachable) must not keep claiming everything is fine
    old = now - meta.get("sources_ts", 0) > 30 * 60
    items = []
    for src in sources:
        cls, label = _SOURCE_STATE.get("unknown" if old else src.get("state"), _SOURCE_STATE["unknown"])
        last = src.get("last_ok")
        when = f'<span data-ago="{int(last)}">{fmt_duration(now - last)} lalu</span>' if last else "belum pernah sinkron"
        feeds = str(src.get("feeds", ""))
        note = "" if cls == "up" else f'<div class="src-sub status {cls}">{label}</div>'
        items.append(f'''
      <div class="src">
        <span class="dot {cls}"></span>
        <div class="src-main"><div class="src-name">{_esc(feeds[:1].upper() + feeds[1:])}</div>
          <div class="src-sub">{_esc(str(src.get("label", "")))}</div>
          <div class="src-sub">{when}</div>{note}</div>
      </div>''')
    good = 0 if old else sum(1 for s in sources if s.get("state") == "up")
    # closed by default; the count stays visible and turns orange if one fails
    cls = "up" if good == len(sources) else "warn"
    return f'''<h2 class="section-title">Sumber Data</h2>
    <details class="panel sources" id="sources">
      <summary><span class="dot {cls}"></span><span class="src-main"><b>{good}/{len(sources)}</b> sumber tersambung</span><span class="src-arrow">▾</span></summary>
      <div class="src-grid">{"".join(items)}</div>
    </details>'''


total = len(DISPLAY_SERVICES)
if up_count == total:
    banner_class, banner_text, banner_icon = "ok", "Semua Layanan Bot Normal", "✓"
elif up_count == 0:
    banner_class, banner_text, banner_icon = "crit", "Semua Layanan Bot Down", "✕"
else:
    banner_class, banner_text, banner_icon = "warn", f"Gangguan — {', '.join(down_svcs)} Down", "!"

_upd_dt, _upd_abbr, _ = _id_strftime_dmy(now, WIB)
updated_str = _upd_dt.strftime(f"%d {_upd_abbr} %Y, %H:%M:%S WIB")

# "bot_notice" in config.json is this page's OWN notice, separate from
# the "notice" key (the MQTT-broker page) -- they used
# to share one file, which meant a bot-only notice (e.g. "bot is
# offline") incorrectly also showed on the unrelated broker-status page.
# Same convention otherwise: edit the JSON, no code change needed,
# re-read fresh every run. Missing file or a blank/absent "text" both
# mean no banner.
try:
    with open("config.json", encoding="utf8") as _cf:
        notice_text = str(json.load(_cf).get("bot_notice") or "").strip()
except Exception as _e:
    print(f"config.json problem, no bot notice: {_e}")
    notice_text = ""
maintenance_banner_html = (
    f'<div class="banner info"><span class="banner-icon">ℹ</span>{notice_text}</div>'
    if notice_text else ""
)

def _load_bot_events():
    """Every entry ntfy.notify() has ever logged (restarts, broker
    switches, NodeDB resets, etc.) -- real human-written context from
    whoever/whatever triggered the action, not re-derived from the
    generic up/down checks above.

    2026-09-04: used to read EVENT_LOG_PATH directly, which only ever
    worked when this script ran ON the LXC itself (the file it wanted
    doesn't exist on a GitHub Actions runner). Now that this always
    runs from Actions (see the PUBLIC_STATUS_URL switch above), it
    fetches the same data via /api/public/events instead -- that route
    already applies the same age/count capping this used to do locally,
    so this is a thin pass-through, best-effort (a fetch failure just
    means an empty events section this run, not a hard error)."""
    try:
        with urllib.request.urlopen(PUBLIC_EVENTS_URL, timeout=PUBLIC_API_TIMEOUT) as resp:
            return json.load(resp)
    except Exception as e:
        print(f"public events API fetch failed: {e}")
        return []


def _event_row_time(ts):
    dt, abbr, _ = _id_strftime_dmy(ts, WIB)
    return dt.strftime(f"%d {abbr}, %H:%M WIB")


def _event_log_html():
    # 2026-09-09: a bad stretch (flapping interface, repeated watchdog
    # restarts) made this a long flat wall of rows -- same problem
    # check_and_render.py's own incident log had, fixed the same way:
    # group by day, collapse each day to one summary line via native
    # <details>/<summary> (no JS, keyboard-accessible for free), all
    # closed by default so the page stays compact until a day is
    # actually clicked open.
    events = _load_bot_events()
    if not events:
        return '<p class="note">Belum ada kejadian tercatat.</p>'
    by_day = {}
    day_order = []
    for e in events:
        d = datetime.fromtimestamp(e["ts"], WIB).strftime("%Y-%m-%d")
        if d not in by_day:
            by_day[d] = []
            day_order.append(d)
        by_day[d].append(e)
    blocks = []
    for d in day_order:
        day_events = by_day[d]
        rows_html = "".join(
            f'''<div class="event-row">
          <div class="event-time">{_event_row_time(e["ts"])}</div>
          <div class="event-body"><div class="event-title">{e.get("title", "")}</div><div class="event-msg">{e.get("message", "")}</div></div>
        </div>'''
            for e in day_events
        )
        n = len(day_events)
        summary_text = f"{n} kejadian" if n != 1 else "1 kejadian"
        blocks.append(f'''
        <details class="event-day">
          <summary class="event-day-summary">
            <span class="event-day-chevron">▸</span>
            <span class="event-day-date">{d}</span>
            <span class="event-day-count">{summary_text}</span>
          </summary>
          <div class="event-day-rows">{rows_html}</div>
        </details>''')
    return f'''
    <h2 class="section-title">Riwayat Kejadian</h2>
    <div class="event-log">{"".join(blocks)}</div>'''

def _bot_facts():
    """Most used commands and most active nodes, for the talking bot's sarcasm. Short
    names only; if the feed is down the bot just falls back to its generic lines."""
    try:
        with urllib.request.urlopen(PUBLIC_ACTIVITY_URL, timeout=PUBLIC_API_TIMEOUT) as resp:
            d = json.load(resp)
        facts = {
            "commands": [{"cmd": str(c.get("cmd", ""))[:20], "count": int(c.get("count", 0))}
                         for c in (d.get("commands") or [])[:4] if c.get("cmd")],
            "nodes": [{"name": str(n.get("name", ""))[:24], "count": int(n.get("count", 0))}
                      for n in (d.get("top_nodes") or [])[:4] if n.get("name")],
        }
    except Exception as e:
        print(f"bot facts unavailable: {e}")
        facts = {"commands": [], "nodes": []}
    # safe to drop into a <script>: no raw "<" so it can never close the tag
    return json.dumps(facts, ensure_ascii=False).replace("<", "\\u003c")
bot_facts_json = _bot_facts()

html = f'''<!doctype html>
<html lang="id">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Bot Status</title>
<meta name="description" content="Status langsung layanan RiV-meshBot">
<script>
  // Soft refresh (2026-12-16): the old version reloaded the whole page every 60 s, which made it
  // blink (and rebuilt the 3D scene) even when nothing had changed. Now it only asks for a fresh copy
  // and reloads when the generator has published a newer one (about every 10 minutes). The live
  // data on the page keeps updating by itself in between.
  var PAGE_GEN = {int(now)};
  setInterval(function () {{
    fetch(location.pathname + "?_=" + Date.now(), {{ cache: "no-store" }})
      .then(function (r) {{ return r.text(); }})
      .then(function (t) {{
        var m = t.match(/var PAGE_GEN = ([0-9]+);/);
        if (m && Number(m[1]) !== PAGE_GEN) location.replace(location.pathname + "?_=" + Date.now());
      }})
      .catch(function () {{}});
  }}, 60000);
</script>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;650;700&display=swap" rel="stylesheet">
<style>
  /* 2026-09-09: locked to a single light palette, see mqtt-status-repo's
     check_and_render.py's own comment on this same change. */
  :root {{
    --bg: #f9fafb; --surf: #ffffff; --surf2: #ffffff; --border: #e5e7eb; --border-soft: #eef0f2;
    --text: #1f2937; --muted: #67748c; --faint: #94a3b8;
    --ok: #2fb344; --ok-dim: #bfe8c8; --ok-bg: #eafbee;
    --warn: #f76707; --warn-dim: #ffd8ad; --warn-bg: #fff2e6;
    --crit: #d63939; --crit-dim: #f5b8b8; --crit-bg: #fdecec;
    --accent: #066fd1;
    --shadow: 0 1px 2px rgba(0,0,0,.05), 0 8px 24px -8px rgba(0,0,0,.12);
  }}
  * {{ box-sizing: border-box; }}
  html {{ color-scheme: light; }}
  body {{
    margin: 0; min-height: 100vh; color: var(--text); background: var(--bg);
    font-family: "Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", sans-serif;
    -webkit-font-smoothing: antialiased;
  }}
  .banner {{
    display: flex; align-items: center; justify-content: center; gap: .55rem;
    padding: .85rem 1.2rem; text-align: center; font-size: .92rem; font-weight: 600;
    letter-spacing: .1px; border-bottom: 1px solid var(--border-soft);
  }}
  .banner-icon {{
    display: inline-flex; align-items: center; justify-content: center;
    width: 20px; height: 20px; border-radius: 50%; font-size: .7rem; flex-shrink: 0;
  }}
  .banner.ok {{ background: var(--ok-bg); color: var(--ok); }}
  .banner.ok .banner-icon {{ background: var(--ok); color: #05130d; }}
  .banner.warn {{ background: var(--warn-bg); color: var(--warn); }}
  .banner.warn .banner-icon {{ background: var(--warn); color: #241c0d; }}
  .banner.crit {{ background: var(--crit-bg); color: var(--crit); }}
  .banner.crit .banner-icon {{ background: var(--crit); color: #250f0d; }}
  .banner.info {{ background: #e8f2fd; color: var(--accent); }}
  .banner.info .banner-icon {{ background: var(--accent); color: #eef6ff; }}

  .wrap {{ max-width: 680px; margin: 0 auto; padding: 2.4rem 1.25rem 2rem; }}
  .titlebar {{ display: flex; align-items: center; gap: .55rem; margin-bottom: .35rem; }}
  .titlebar .glyph {{ width: 44px; height: 44px; flex-shrink: 0; }}
  .titlebar h1 {{ flex: 1; font-size: 1.2rem; font-weight: 650; margin: 0; letter-spacing: -.2px; }}
  .live-clock {{
    font-variant-numeric: tabular-nums; font-size: .82rem; color: var(--muted);
    font-family: ui-monospace, "SF Mono", Menlo, monospace;
  }}
  .back {{ color: var(--accent); text-decoration: none; font-size: .85rem; }}
  .back:hover {{ text-decoration: underline; }}
  .sub {{ color: var(--muted); font-size: .86rem; margin: .6rem 0 1.8rem; }}
  .sub b {{ color: var(--text); font-weight: 600; }}

  .panel {{ background: var(--surf); border: 1px solid var(--border); border-radius: 6px; box-shadow: var(--shadow); }}
  .row {{ position: relative; padding: 1rem 1.25rem 1.1rem; border-top: 1px solid var(--border-soft); font-size: .92rem; }}
  .row:first-child {{ border-top: none; border-top-left-radius: 14px; border-top-right-radius: 14px; }}
  .row:last-child {{ border-bottom-left-radius: 14px; border-bottom-right-radius: 14px; }}
  .row-top {{ display: flex; justify-content: space-between; align-items: center; gap: .8rem; margin-bottom: .3rem; }}
  .row-left {{ display: flex; align-items: center; gap: .7rem; min-width: 0; }}
  .row-extra {{ color: var(--faint); font-size: .76rem; margin-bottom: .25rem; }}
  .dot {{ position: relative; width: 8px; height: 8px; border-radius: 50%; flex-shrink: 0; }}
  .load-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: .7rem; margin-bottom: 1.8rem; }}
  .load-tile {{ background: var(--surf); border: 1px solid var(--border); border-radius: 6px; box-shadow: var(--shadow); padding: .8rem 1rem; }}
  .load-name {{ color: var(--muted); font-size: .76rem; }}
  .load-val {{ font-size: 1.7rem; font-weight: 650; margin: .15rem 0 .3rem; }}
  .load-val small {{ font-size: .78rem; font-weight: 500; color: var(--muted); }}
  .load-val.warn {{ color: #f76707; }}
  .load-val.down {{ color: var(--crit); }}
  .load-bar {{ height: 6px; background: var(--border); border-radius: 3px; overflow: hidden; margin-bottom: .4rem; }}
  .load-bar i {{ display: block; height: 100%; border-radius: 3px; background: var(--ok); }}
  .load-bar i.warn {{ background: #f76707; }}
  .load-bar i.down {{ background: var(--crit); }}
  .kinds {{ margin: .2rem 0 .45rem; }}
  .kind {{ display: flex; align-items: center; gap: .5rem; font-size: .72rem; color: var(--muted); line-height: 1.5; }}
  .kind > span:first-child {{ width: 4.6rem; flex: none; }}
  .kind-bar {{ flex: 1; height: 5px; background: var(--border); border-radius: 3px; overflow: hidden; }}
  .kind-bar i {{ display: block; height: 100%; background: #8aa0b8; border-radius: 3px; }}
  .kind-bar i.chat {{ background: #1c7ed6; }}
  .kind b {{ font-weight: 600; color: var(--text, inherit); min-width: 1.6rem; text-align: right; }}
  .load-sub {{ color: var(--faint); font-size: .72rem; }}
  .src-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(140px, 1fr)); border-top: 1px solid var(--border); }}
  .src {{ display: flex; align-items: flex-start; gap: .6rem; padding: .5rem .8rem; min-width: 0; }}
  .src .dot {{ margin-top: .35rem; flex: none; }}
  .sources summary {{ display: flex; align-items: center; gap: .7rem; padding: .8rem 1rem; cursor: pointer; list-style: none; font-size: .88rem; }}
  .sources summary::-webkit-details-marker {{ display: none; }}
  .src-arrow {{ color: var(--muted); transition: transform .2s; }}
  .sources[open] .src-arrow {{ transform: rotate(180deg); }}
  .src-main {{ flex: 1; min-width: 0; }}
  .src-name {{ font-size: .86rem; font-weight: 600; }}
  .src-sub {{ color: var(--faint); font-size: .74rem; }}
  .dot.warn {{ background: #f76707; box-shadow: 0 0 0 3px #ffe8cc; }}
  .status.warn {{ color: #f76707; }}
  .dot.up {{ background: var(--ok); box-shadow: 0 0 0 3px var(--ok-dim); }}
  .dot.down {{ background: var(--crit); box-shadow: 0 0 0 3px var(--crit-dim); }}
  .host {{ font-family: ui-monospace, "SF Mono", Menlo, monospace; font-size: .88rem; }}
  .status {{ font-weight: 600; font-variant-numeric: tabular-nums; font-size: .84rem; flex-shrink: 0; }}
  .status.up {{ color: var(--ok); }}
  .status.down {{ color: var(--crit); }}

  .bars {{ display: flex; gap: 3px; height: 34px; margin-top: .6rem; }}
  .bar {{ flex: 1 1 0; min-width: 0; position: relative; cursor: pointer; }}
  .bar:first-child {{ border-top-left-radius: 4px; border-bottom-left-radius: 4px; }}
  .bar:last-child {{ border-top-right-radius: 4px; border-bottom-right-radius: 4px; }}
  .bar.nodata {{ background: var(--border); }}
  .bar:hover, .bar.active {{ opacity: 1; transform: scaleY(1.06); }}

  /* 2026-09-09: in-flow instead of a floating position:fixed overlay
     -- see mqtt-status-repo's check_and_render.py own .daypop comment
     for the full reasoning. */
  .daypop {{
    display: none; position: absolute; z-index: 5;
    width: min(320px, calc(100% - 1rem));
    background: var(--surf2); border: 1px solid var(--border); border-radius: 6px;
    box-shadow: var(--shadow); padding: 0;
    max-height: 360px; overflow-y: auto;
  }}
  .daypop.open {{ display: block; }}
  .daypop-caret {{
    display: none; position: absolute; z-index: 6; width: 12px; height: 12px;
    background: var(--surf2); border-left: 1px solid var(--border);
    border-top: 1px solid var(--border); transform: rotate(45deg);
  }}
  .daypop-caret.open {{ display: block; }}
  .daypop-head {{
    display: flex; align-items: center; justify-content: space-between;
    position: sticky; top: 0; background: var(--surf2); z-index: 1;
    padding: .9rem 1rem .55rem; border-bottom: 1px solid var(--border-soft);
  }}
  #daypop-body {{ padding: .6rem 1rem 1rem; }}
  .daypop-date {{ font-weight: 650; font-size: .9rem; }}
  .daypop-close {{ background: none; border: none; color: var(--muted); cursor: pointer; font-size: 1rem; line-height: 1; padding: .15rem; border-radius: 5px; }}
  .daypop-close:hover {{ color: var(--text); background: var(--border-soft); }}
  .daypop-row {{ display: flex; align-items: center; gap: .5rem; padding: .5rem .6rem; border-radius: 8px; font-size: .82rem; margin-bottom: .4rem; }}
  .daypop-row:last-child {{ margin-bottom: 0; }}
  .daypop-row.down {{ background: var(--crit-bg); color: var(--crit); }}
  .daypop-row.ok {{ background: var(--ok-bg); color: var(--ok); }}
  .daypop-row-icon {{ flex-shrink: 0; }}
  .daypop-row-main {{ flex: 1; min-width: 0; }}
  .daypop-row-label {{ font-weight: 600; }}
  .daypop-row-time {{ font-variant-numeric: tabular-nums; font-size: .74rem; opacity: .8; margin-top: .1rem; }}
  .daypop-row-dur {{ font-variant-numeric: tabular-nums; color: var(--text); font-weight: 600; flex-shrink: 0; }}
  .daypop-pct {{ color: var(--faint); font-size: .74rem; margin-top: .5rem; }}

  .bars-caption {{ display: flex; justify-content: space-between; align-items: center; color: var(--faint); font-size: .72rem; }}
  .row-caption {{ margin-top: .5rem; font-size: .68rem; gap: .5rem; }}
  .caption-line {{ flex: 1; height: 1px; background: var(--border); min-width: 1.2rem; }}
  .note {{ color: var(--faint); font-size: .76rem; text-align: center; margin-top: 1.6rem; line-height: 1.5; max-width: 34rem; margin-left: auto; margin-right: auto; }}
  .section-title {{ font-size: .95rem; font-weight: 650; margin: 2rem 0 .8rem; letter-spacing: -.1px; }}
  .event-log {{ background: var(--surf); border: 1px solid var(--border); border-radius: 6px; box-shadow: var(--shadow); overflow: hidden; }}
  .event-day {{ border-bottom: 1px solid var(--border-soft); }}
  .event-day:last-child {{ border-bottom: none; }}
  .event-day[open] > .event-day-summary .event-day-chevron {{ transform: rotate(90deg); }}
  .event-day-summary {{
    display: flex; align-items: center; gap: .55rem; padding: .9rem 1.1rem;
    cursor: pointer; list-style: none; user-select: none;
  }}
  .event-day-summary::-webkit-details-marker {{ display: none; }}
  .event-day-summary:hover {{ background: var(--border-soft); }}
  .event-day-chevron {{ color: var(--faint); font-size: .7rem; transition: transform .12s; flex-shrink: 0; }}
  .event-day-date {{ font-weight: 600; font-size: .82rem; }}
  .event-day-count {{ color: var(--faint); font-size: .76rem; margin-left: auto; }}
  .event-row {{ display: flex; gap: .9rem; padding: .8rem 1.1rem; border-top: 1px solid var(--border-soft); }}
  .event-row:first-child {{ border-top: none; }}
  .event-time {{ flex-shrink: 0; width: 6.5rem; color: var(--faint); font-size: .72rem; font-variant-numeric: tabular-nums; padding-top: .1rem; }}
  .event-title {{ font-weight: 600; font-size: .84rem; }}
  .event-msg {{ color: var(--muted); font-size: .78rem; margin-top: .15rem; line-height: 1.4; }}
  footer {{ color: var(--faint); font-size: .78rem; text-align: center; margin-top: 1.5rem; }}
  .powered {{ display: flex; align-items: center; justify-content: center; gap: .5rem; color: var(--faint); font-size: .76rem; margin: .8rem 0 1.4rem; }}
  .powered img {{ border-radius: 10px; display: block; }}
  footer a {{ color: var(--muted); text-decoration: none; border-bottom: 1px solid var(--border); }}
  footer a:hover {{ color: var(--text); border-color: var(--muted); }}
</style>
<script data-goatcounter="https://richardvsw.goatcounter.com/count"
        async src="//gc.zgo.at/count.js"></script>
</head>
<body>
  {maintenance_banner_html}
  <div class="banner {banner_class}"><span class="banner-icon">{banner_icon}</span>{banner_text}</div>
  <div class="wrap">
    <a class="back" href="index.html">← Status broker MQTT</a>
    <div class="titlebar">
      <a href="assets/riv-meshbot-logo-full.png" target="_blank" rel="noopener"><img class="glyph" src="assets/riv-meshbot-logo.png" alt="RiV-meshBot"></a>
      <h1>Bot Status</h1>
      <span class="live-clock" id="live-clock" title="Waktu sekarang (WIB)"></span>
    </div>
    <div class="sub"><b>{up_count}/{total}</b> layanan normal</div>
    <div class="panel">{"".join(rows)}</div>
    {_load_html()}
    {_sources_html()}
    {_event_log_html()}
    <footer>Diperbarui {updated_str} · <a href="https://github.com/richardvsw/mqtt-status">Sumber di GitHub</a></footer>
    <div class="powered">Powered by <img src="assets/powered-by.jpg" alt="Meshtastic Indonesia" title="Meshtastic Indonesia" width="40" height="40"></div>
  </div>
  <script>
    var box = document.getElementById("sources");
    if (box) {{
      try {{ box.open = sessionStorage.getItem("sourcesOpen") === "1"; }} catch (e) {{}}
      box.addEventListener("toggle", function () {{
        try {{ sessionStorage.setItem("sourcesOpen", box.open ? "1" : "0"); }} catch (e) {{}}
      }});
    }}
    document.querySelectorAll("[data-ago]").forEach(function (el) {{
      var s = Math.max(0, Date.now() / 1000 - el.dataset.ago);
      el.textContent = (s < 90 ? "baru saja" : s < 5400 ? Math.round(s / 60) + " menit lalu"
        : s < 172800 ? Math.round(s / 3600) + " jam lalu" : Math.round(s / 86400) + " hari lalu");
    }});
  </script>
  <div class="daypop-caret" id="daypop-caret"></div>
  <div class="daypop" id="daypop">
    <div class="daypop-head">
      <span class="daypop-date" id="daypop-date"></span>
      <button class="daypop-close" id="daypop-close" aria-label="Tutup">✕</button>
    </div>
    <div id="daypop-body"></div>
  </div>
  <script>
    var pop = document.getElementById("daypop");
    var popDate = document.getElementById("daypop-date");
    var popBody = document.getElementById("daypop-body");
    var popClose = document.getElementById("daypop-close");
    var popCaret = document.getElementById("daypop-caret");
    var activeBar = null;

    function closePop() {{
      pop.classList.remove("open");
      popCaret.classList.remove("open");
      if (activeBar) activeBar.classList.remove("active");
      activeBar = null;
    }}

    function rowHtml(kind, label, seconds, startClock, endClock) {{
      var icon = kind === "down" ? "✕" : "✓";
      var mins = Math.round(seconds / 60);
      var dur;
      if (mins < 60) {{ dur = mins + " menit"; }}
      else {{ var h = Math.floor(mins / 60), m = mins % 60; dur = m === 0 ? (h + " jam") : (h + " jam " + m + " menit"); }}
      var timeRange = (startClock && endClock)
        ? '<div class="daypop-row-time">' + startClock + '–' + endClock + ' WIB</div>' : '';
      return '<div class="daypop-row ' + kind + '"><span class="daypop-row-icon">' + icon +
             '</span><div class="daypop-row-main"><span class="daypop-row-label">' + label + '</span>' + timeRange +
             '</div><span class="daypop-row-dur">' + dur + '</span></div>';
    }}

    document.querySelectorAll(".bar").forEach(function (bar) {{
      bar.addEventListener("click", function (e) {{
        e.stopPropagation();
        var wasActive = bar.classList.contains("active");
        document.querySelectorAll(".bar.active").forEach(function (b) {{ b.classList.remove("active"); }});
        if (wasActive) {{ closePop(); return; }}
        var status = bar.dataset.status;
        if (status === "nodata") return;
        bar.classList.add("active");
        activeBar = bar;
        popDate.textContent = bar.dataset.date;
        var incidents = [];
        try {{ incidents = JSON.parse(bar.dataset.incidents || "[]"); }} catch (err) {{ incidents = []; }}
        var body = "";
        if (incidents.length === 0) {{
          body = '<div class="daypop-row ok"><span class="daypop-row-icon">✓</span>' +
                 '<span class="daypop-row-label">Beroperasi Normal</span></div>';
        }} else {{
          incidents.forEach(function (inc) {{ body += rowHtml(inc.kind, inc.label, inc.seconds, inc.start_clock, inc.end_clock); }});
        }}
        if (bar.dataset.pct) {{
          var pctLabel = bar.dataset.today === "1"
            ? 'Aktif ' + bar.dataset.pct + '% dari waktu berjalan hari ini'
            : 'Aktif ' + bar.dataset.pct + '%';
          body += '<div class="daypop-pct">' + pctLabel + '</div>';
        }}
        popBody.innerHTML = body;
        // 2026-09-09: in-flow instead of a floating overlay -- see
        // mqtt-status-repo's check_and_render.py for the full
        // reasoning behind this change.
        var row = bar.closest(".row");
        row.appendChild(popCaret);
        row.appendChild(pop);
        popCaret.classList.add("open");
        pop.classList.add("open");
        var barRect = bar.getBoundingClientRect();
        var rowRect = row.getBoundingClientRect();
        var barsRect = bar.closest(".bars").getBoundingClientRect();
        var popTop = barsRect.bottom - rowRect.top + 18;
        pop.style.top = popTop + "px";
        popCaret.style.top = (popTop - 6) + "px";
        var centerX = barRect.left + barRect.width / 2 - rowRect.left;
        var popWidth = pop.offsetWidth || 300;
        var left = Math.min(Math.max(centerX - popWidth / 2, 8), rowRect.width - popWidth - 8);
        pop.style.left = left + "px";
        popCaret.style.left = Math.min(Math.max(centerX - 6, 16), rowRect.width - 18) + "px";
        pop.scrollIntoView({{ behavior: "smooth", block: "nearest" }});
      }});
    }});

    popClose.addEventListener("click", function (e) {{ e.stopPropagation(); closePop(); }});
    document.addEventListener("click", function (e) {{ if (pop.classList.contains("open") && !pop.contains(e.target)) closePop(); }});

    var liveClock = document.getElementById("live-clock");
    function tickClock() {{
      var wib = new Date(Date.now() + 7 * 3600 * 1000);
      var hh = String(wib.getUTCHours()).padStart(2, "0");
      var mm = String(wib.getUTCMinutes()).padStart(2, "0");
      var ss = String(wib.getUTCSeconds()).padStart(2, "0");
      liveClock.textContent = hh + ":" + mm + ":" + ss + " WIB";
    }}
    tickClock();
    setInterval(tickClock, 1000);
  </script>
<script>window.BOT_FACTS = {bot_facts_json};</script>
<script type="module" src="assets/bg3d.js?v=4"></script>
<script type="module" src="assets/bot3d.js?v=15"></script>
<script type="module" src="assets/hw3d.js?v=4"></script>
</body>
</html>
'''

with open(OUT_PATH, "w") as f:
    f.write(html)
print(f"wrote {OUT_PATH} ({up_count}/{total} services up)")
