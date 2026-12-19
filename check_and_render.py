"""
Standalone MQTT broker status checker + page generator. Runs from
GitHub Actions only (.github/workflows/check-status.yml), on a ~10 min
schedule.

2026-09-09: used to also run from this box's own LXC (deploy/systemd/,
via mqtt-status-lxc.timer) every 2 min, for lower-latency numbers and a
genuine homelab-offline fallback -- retired once the marginal value
(faster cadence, one extra per-row latency figure) stopped being worth
maintaining two independent publishers and the "did the LXC already
publish" guard that entailed. GitHub Actions is now the sole publisher.
"""
import copy, json
import os
import socket
import ssl
import time
import urllib.request
from datetime import datetime, timezone, timedelta

# 2026-08-22 incident: a raw TCP connect (the old check_broker) reports a
# broker "up" even when the account's credentials are being rejected at
# the MQTT layer -- confirmed live during a real outage where all 5
# brokers accepted the TCP handshake but every one replied "Connection
# Refused: not authorised" (mosquitto CONNACK rc=5) to the real
# idmeshnode login meshtasticd actually uses. This page showed "all
# operational" the entire time. Doing a real authenticated CONNECT here
# (paho-mqtt, connect+disconnect only, no subscribe) catches that
# specific failure mode and reports it as its own "Auth Error" state,
# distinct from a genuine network-level "Down" -- an auth rejection means
# the broker itself is fine and the problem is the shared account, which
# reads very differently to anyone watching this page than "broker is
# down".
#
# Credentials: on the LXC this comes from the systemd unit's own
# Environment= lines (deploy/systemd/mqtt-status-lxc.service) since this
# box already has them for meshtasticd's own config; on GitHub Actions it
# comes from the repo's Actions secrets (MQTT_CHECK_USER/MQTT_CHECK_PASS)
# -- never committed in plaintext either place. A missing/empty
# credential just skips the auth check and falls back to the old
# TCP-only result (still better than crashing the whole page).
import paho.mqtt.client as mqtt

MQTT_CHECK_USER = os.environ.get("MQTT_CHECK_USER", "")
MQTT_CHECK_PASS = os.environ.get("MQTT_CHECK_PASS", "")


def get_ci_location():
    """Best-effort geolocation of the CURRENT run's own egress IP.
    GitHub-hosted runners are ephemeral VMs spun up fresh per job and
    are NOT guaranteed to be in the same datacenter every time, so this
    is looked up fresh on every run rather than hardcoded, and simply
    reflects wherever this particular run actually landed. Never raises
    -- a lookup failure just means the location is omitted from the
    display, not a broken page."""
    try:
        import urllib.request
        with urllib.request.urlopen("https://ipinfo.io/json", timeout=5) as r:
            data = json.load(r)
        parts = [p for p in (data.get("city"), data.get("region"), data.get("country")) if p]
        return ", ".join(parts) if parts else None
    except Exception as e:
        print(f"CI geolocation lookup failed: {e}")
        return None

WIB = timezone(timedelta(hours=7))
MQTT_PORT = 1883
TLS_PORT = 8883  # 2026-12-17: every broker is now checked plain (1883) AND TLS (8883)

# 2026-09-27: /api/public/broker-status (see public_site.py) already
# exposes CT104's own live, ~25s-cadence, already-debounced broker
# checks from a home residential network -- a different network path
# than wherever this script happens to run (GitHub-hosted runners, a
# cloud/datacenter ASN). Confirmed live: mqtt1 failed 76 consecutive
# runs here (~12.7h) while a plain residential connection reached it
# instantly the whole time -- that pattern (one specific host,
# unreachable only from a cloud IP) fits a WAF/firewall blocking known
# cloud ASNs, not a real outage.
#
# When this data is fresh, it's used as the AUTHORITATIVE result for
# this run instead of this script's own check_broker() -- not just a
# corroboration hint -- since it's already real-time confirmed
# (2-consecutive-fail debounced at its own ~25s cadence) and immune to
# whatever's blocking GitHub Actions' own network path specifically.
# Stacking this script's OWN multi-run debounce on top would just add
# needless lag on top of an already-confirmed result.
#
# Falls back to this script's own check_broker() + CONFIRM_THRESHOLD
# debounce (exactly this script's original, pre-2026-09-27 behavior)
# whenever this data is missing, stale, or doesn't track a given host --
# so a home-network/endpoint outage never blocks this page from working
# off GitHub Actions alone, same as before this existed.
_HOME_STATUS_URL = "https://meshbot.rivi.my.id/api/public/broker-status"
_HOME_STATUS_TIMEOUT_SECONDS = 8
_HOME_STATUS_MAX_AGE_SECONDS = 300  # matches the existing live-compare freshness cutoff below


def fetch_home_broker_status():
    """{host: {"status":.., "reason":.., "latency_ms":..}} for whatever
    CT104's own checker currently tracks, or {} if that data is
    missing/stale/unreachable -- callers must treat an empty/missing
    entry as "no home data for this host", not as "down"."""
    try:
        req = urllib.request.Request(_HOME_STATUS_URL, headers={"User-Agent": "mqtt-status-checker"})
        with urllib.request.urlopen(req, timeout=_HOME_STATUS_TIMEOUT_SECONDS) as r:
            data = json.load(r)
        checked_at = data.get("checked_at")
        if not checked_at or (time.time() - checked_at) > _HOME_STATUS_MAX_AGE_SECONDS:
            return {}
        return data.get("brokers") or {}
    except Exception as e:
        print(f"Home broker-status fetch failed: {e}")
        return {}
# Everything you edit lives in config.json (brokers, notice, sites, bot_notice),
# re-read fresh on every run. If that file is missing or not valid JSON we say so
# in the log and carry on with safe defaults, so the page keeps updating.
_DEFAULT_BROKERS = ["mqtt.meshnode.my.id"] + [f"core{i}.meshnode.my.id" for i in range(1, 5)] + [f"mqtt{i}.meshnode.my.id" for i in range(1, 7)]
def load_config():
    try:
        with open("config.json", encoding="utf8") as _f:
            cfg = json.load(_f)
        if not isinstance(cfg, dict):
            raise ValueError("top level must be an object")
        return cfg
    except Exception as e:
        print(f"config.json problem, using defaults: {e}")
        return {}
CONFIG = load_config()
BROKERS = CONFIG.get("brokers") if isinstance(CONFIG.get("brokers"), list) and CONFIG.get("brokers") else _DEFAULT_BROKERS
# mqtt.meshnode.id is a DNS failover alias for the cluster, not a node
# of its own (see the down_reason comment below) -- it stays in
# BROKERS so it's still polled/tracked/history-logged like any other
# host, but it must not be counted as a 6th independent broker in the
# "X/N broker aktif" summary or the up/down banner, since that ratio
# is meant to describe the actual cluster's health. It gets its own
# separate section on the page instead (2026-09-09, direct feedback).
ALIAS_HOST = "mqtt.meshnode.my.id"   # 2026-12-19: was mqtt.meshnode.id (now an old name)
CLUSTER_BROKERS = [h for h in BROKERS if h != ALIAS_HOST]
# 2026-12-19: the community cluster moved to *.meshnode.my.id. The old names
# (config.json "legacy_brokers") keep being checked and drawn, in their own
# collapsed "Nama lama" group, never counted in the X/N total. "renamed" maps
# old name -> new name (same server, matched by IP) so the new name inherits
# the old name's uptime history instead of starting empty.
LEGACY_BROKERS = [h for h in (CONFIG.get("legacy_brokers") or []) if isinstance(h, str) and h not in BROKERS]
RENAMED = {k: v for k, v in (CONFIG.get("renamed") or {}).items() if isinstance(k, str) and isinstance(v, str)}
ALL_HOSTS = BROKERS + LEGACY_BROKERS

# 2026-08-22: was a single ever-growing history.json. Stayed genuinely
# tiny even at full 400-day retention (~150-200KB), so this isn't a
# size/perf fix -- it's for cleaner git diffs (a day's check only
# touches THAT month's file, not one file every host/day ever
# recorded lives in) and easier manual archiving/pruning of old
# months later if wanted. One file per calendar month, e.g.
# history/2026-08.json, each holding exactly the same per-day dict
# shape the old flat file did for just that month's dates.
HISTORY_DIR = "history"
LOG_PATH = "log.jsonl"  # append-only per-run detail log -- kept separate so index.html only ever holds the current rendered state, not accumulating history
STATE_PATH = "state.json"  # tracks current_outage_start per host, same purpose as mqtt_tap's own outage_state
OUT_PATH = "index.html"
# 2026-08-22: dropped from 90 -> 30 to match the reference layout
# (status.claude.com) -- at 90 days each bar was too thin on mobile to
# reliably tap; 30 keeps every bar wide enough for the new click-to-open
# popover below to feel deliberate rather than fiddly. This is ONLY the
# main page's display window now -- see HISTORY_RETENTION_DAYS below for
# how much history is actually kept (the calendar/uptime.html page reads
# the full retained range, not just this).
HISTORY_DAYS = 30
# 2026-08-22: was the SAME value as HISTORY_DAYS (history.json deleted
# anything older every run), which meant there was never more than 30
# days of data to show even once the status.claude.com-style calendar
# page (uptime.html) existed to show it. Decoupled so retention keeps
# accumulating (up to ~13 months) independent of the main page's
# display window. Per-day storage cost is trivial (a handful of int
# fields per host per day), so keeping over a year of it is cheap.
HISTORY_RETENTION_DAYS = 400
# 2026-09-09: log.jsonl (the raw per-check detail log REAL_INCIDENTS is
# reconstructed from) was NEVER trimmed -- unlike history/*.json above,
# every run just appended forever. Confirmed grown to 16MB/13k+ lines
# well within the first month. This caps it to a rolling 3-month
# window: old enough to keep exact incident start/end times for
# uptime.html's popover across a full quarter, short enough that the
# file (and the cost of re-reading it every run to rebuild
# REAL_INCIDENTS) stays bounded instead of growing without limit. A day
# older than this still shows its correct aggregate % on the calendar
# (that comes from history/*.json, untouched by this), it just loses
# the exact incident-by-incident popover detail for that day.
LOG_RETENTION_DAYS = 90
UPTIME_OUT_PATH = "uptime.html"

CHECK_RETRIES = 10
RETRY_DELAY_SECONDS = 1.5


def _classify_connect_error(exc):
    """Buckets a connect-time exception into a specific, displayable
    reason instead of the single generic "down" every failure used to
    collapse into -- confirmed 2026-09-09: a DNS-only outage (domain not
    resolving, broker itself fine) rendered identically to a genuinely
    dead broker, giving no hint which end actually needed fixing."""
    if isinstance(exc, socket.gaierror):
        return "dns_error"
    if isinstance(exc, ConnectionRefusedError):
        return "refused"
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return "timeout"
    if isinstance(exc, ssl.SSLCertVerificationError):
        # 2026-12-19: a valid certificate issued for ANOTHER name (e.g. the
        # shared mqtt.meshnode.my.id one) is a naming matter, not a fault.
        if "hostname" in str(getattr(exc, "verify_message", "") or exc).lower():
            return "tls_name"
        return "tls_error"
    if isinstance(exc, ssl.SSLError):
        return "tls_error"
    return "down"


def _mqtt_connect_attempt(host, timeout, port=MQTT_PORT, tls=False):
    """One real MQTT CONNECT (not just a TCP handshake). Returns "up",
    "auth_error", or "down". Falls back to a plain TCP check when no
    credentials are configured, so this degrades gracefully rather than
    reporting every broker as broken if the env vars are ever missing."""
    if not MQTT_CHECK_USER:
        try:
            with socket.create_connection((host, port), timeout=timeout) as _sock:
                if tls:
                    with ssl.create_default_context().wrap_socket(_sock, server_hostname=host):
                        pass
                return "up", None
        except Exception as e:
            return "down", _classify_connect_error(e)

    result = {"status": None, "reason": None}

    def on_connect(client, userdata, flags, rc, properties=None):
        code = rc.value if hasattr(rc, "value") else rc
        if code == 0:
            result["status"] = "up"
        elif code in (4, 5):  # bad username/password, not authorised
            result["status"] = "auth_error"
        else:
            # Broker itself answered the CONNECT and actively rejected the
            # session (bad protocol version, identifier rejected, server
            # unavailable) -- distinct from never reaching the broker at
            # all, so worth its own reason instead of folding into "down".
            result["status"] = "down"
            result["reason"] = "mqtt_rejected"
        client.disconnect()

    # paho-mqtt 2.x defaults to the VERSION2 callback API, whose
    # on_connect signature/rc type differs from what's used below -- left
    # implicit, the mismatch doesn't raise, it just means on_connect never
    # actually assigns result["status"], silently degrading every real
    # auth_error into a "down" (the timeout fallback) and defeating the
    # entire point of this check. Confirmed via a live test run right
    # after writing this, caught before it ever reached the public page.
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1,
                          client_id=f"mqtt-status-check-{os.getpid()}-{int(time.time()*1000)}",
                          protocol=mqtt.MQTTv311)
    client.username_pw_set(MQTT_CHECK_USER, MQTT_CHECK_PASS)
    client.on_connect = on_connect
    if tls:
        client.tls_set(cert_reqs=ssl.CERT_REQUIRED)  # checks certificate chain and host name
    try:
        client.connect(host, port, timeout)
        client.loop_start()
        waited = 0.0
        while result["status"] is None and waited < timeout:
            time.sleep(0.1)
            waited += 0.1
        client.loop_stop()
        try:
            client.disconnect()
        except Exception:
            pass
    except Exception as e:
        return "down", _classify_connect_error(e)
    return (result["status"] or "down"), result["reason"]


def get_cert_expiry(host, port=TLS_PORT, timeout=6):
    """Unix time the broker's TLS certificate expires (works for expired
    certs too, since it does not verify), or None if it can't be read."""
    try:
        import tempfile
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        with socket.create_connection((host, port), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as tls:
                der = tls.getpeercert(True)
        pem = ssl.DER_cert_to_PEM_cert(der)
        with tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False) as tmp:
            tmp.write(pem)
            path = tmp.name
        try:
            info = ssl._ssl._test_decode_cert(path)
        finally:
            os.unlink(path)
        return ssl.cert_time_to_seconds(info["notAfter"])
    except Exception as e:
        print(f"cert expiry read failed for {host}: {e}")
        return None


def check_http(url, timeout=8, retries=3):
    """Plain GET against a broker's EMQX /status URL (config.json
    "http_checks"). Up when it answers 200 within the timeout; retried
    a few times so one dropped request is not reported as an outage."""
    result = None
    for attempt in range(retries):
        result = _check_http_once(url, timeout)
        if result["status"] == "up":
            return result
        if attempt < retries - 1:
            time.sleep(2)
    return result


def _check_http_once(url, timeout):
    t0 = time.time()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "mqtt-status-checker"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            if r.status == 200:
                return {"status": "up", "latency_ms": round((time.time() - t0) * 1000), "reason": None}
            return {"status": "down", "latency_ms": None, "reason": "down"}
    except Exception as e:
        return {"status": "down", "latency_ms": None, "reason": _classify_connect_error(getattr(e, "reason", e))}


def check_broker(host, timeout=5, retries=CHECK_RETRIES, port=MQTT_PORT, tls=False):
    """A single bad moment on the GitHub Actions runner's own network/DNS
    used to be enough to mark a broker down -- confirmed 2026-08-18: all 5
    brokers failed in the same instant right after latencies had climbed
    unusually high, while this box's own live connection to the same
    brokers was working the entire time. Retries here so a transient
    runner-side blip doesn't get reported as a real outage on the public
    page; a genuinely down broker still fails every attempt and gets
    marked down same as before, just slower to confirm.

    Returns (status, latency_ms, reason) where status is "up",
    "auth_error", or "down", and reason is one of "dns_error", "refused",
    "timeout", "mqtt_rejected", "down" (unclassified) when status is
    "down", else None. auth_error does not retry through the full loop
    the way "down" does -- a rejected login is a deterministic result,
    not a transient network blip, so retrying it just burns time for the
    same answer. The reason kept across retries is from the LAST attempt
    -- if every attempt fails the same way that's just confirmation, but
    if it flips (e.g. dns_error then timeout) the most recent attempt is
    the more representative snapshot of what's currently wrong."""
    t0 = time.time()
    last_status = "down"
    last_reason = "down"
    for attempt in range(retries):
        status, reason = _mqtt_connect_attempt(host, timeout, port, tls)
        if status == "up":
            return "up", round((time.time() - t0) * 1000), None
        if status == "auth_error":
            return "auth_error", None, None
        last_status = status
        last_reason = reason or "down"
        if attempt < retries - 1:
            time.sleep(RETRY_DELAY_SECONDS)
    return last_status, None, last_reason


def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, data):
    with open(path, "w") as f:
        json.dump(data, f)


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


# Same principle real status pages (this one deliberately mirrors
# Anthropic's) use: don't let a single check run's result flip the public
# status. CHECK_RETRIES already rides out sub-minute blips within one
# run; this rides out anything that outlasts even that, by requiring the
# SAME broker to fail CONFIRM_THRESHOLD separate scheduled runs (~10-20
# min apart, not just retries seconds apart) before it's shown as Down.
# Confirmed 2026-08-18: without this, a brief GitHub Actions runner-side
# network/DNS blip reported all 5 brokers down simultaneously while this
# box's own live connection to the same brokers never dropped.
CONFIRM_THRESHOLD = 2

# 2026-09-17: push a real-time ntfy.sh alert on a CONFIRMED (not raw)
# up/down/auth-error transition -- same "only real outages, not routine
# noise" philosophy rivbot-ui's own ntfy.py already documents for
# watchdog alerts, applied here to the public broker page's own
# confirmed state instead of duplicating that module (this script runs
# from GitHub Actions only as of 2026-09-09's dual-publisher retirement,
# with no access to /opt/rivbot-ui at all, so it can't import that
# module -- a plain HTTP POST to ntfy.sh needs no SDK/dependency either
# way). NTFY_TOPIC is read from the environment (a GitHub Actions repo
# secret, see .github/workflows/check-status.yml) rather than
# hardcoded, since this repo is public -- reuses the SAME topic
# rivbot-ui's watchdog alerts already use, so there's one place to
# check instead of two. No-ops silently if the env var isn't set.
def _ntfy_notify(title, message, priority="default"):
    # 2026-09-17: own dedicated topic, deliberately separate from
    # rivbot-ui's watchdog topic and from check_bot_status.py's own
    # NTFY_TOPIC_BOT -- user asked for mqtt-status and bot-status
    # alerts to land in different places rather than all sharing one
    # feed.
    topic = os.environ.get("NTFY_TOPIC_BROKER")
    if not topic:
        return
    try:
        import urllib.request as _ureq
        req = _ureq.Request(
            f"https://ntfy.sh/{topic}",
            data=message.encode("utf-8"),
            headers={"Title": title, "Priority": priority, "Tags": "satellite"},
            method="POST",
        )
        _ureq.urlopen(req, timeout=10)
    except Exception as e:
        print(f"ntfy push failed: {e}")

now = time.time()
state = load_json(STATE_PATH, {})
def _load_history():
    """Merges every history/YYYY-MM.json into one {date: {host: {...}}}
    dict, same shape callers already expect from the old flat file --
    every existing reader (day_bar_html, host_uptime_pct,
    _months_with_data, _cal_day_cell, etc.) keeps working unchanged."""
    merged = {}
    if os.path.isdir(HISTORY_DIR):
        for fname in sorted(os.listdir(HISTORY_DIR)):
            if fname.endswith(".json"):
                merged.update(load_json(os.path.join(HISTORY_DIR, fname), {}))
    return merged


def _save_history(history):
    """Regroups by month and rewrites each month's file wholesale --
    simpler and safer than trying to patch individual files in place,
    and cheap given how small each month's slice is. A month that
    dropped out of `history` entirely (every day trimmed past
    HISTORY_RETENTION_DAYS) has its file deleted, not left stale."""
    os.makedirs(HISTORY_DIR, exist_ok=True)
    by_month = {}
    for d, hosts in history.items():
        by_month.setdefault(d[:7], {})[d] = hosts
    for fname in os.listdir(HISTORY_DIR):
        if fname.endswith(".json") and fname[:-5] not in by_month:
            os.remove(os.path.join(HISTORY_DIR, fname))
    for ym, days in by_month.items():
        save_json(os.path.join(HISTORY_DIR, f"{ym}.json"), days)


history = _load_history()
# 2026-12-19: a renamed server's new name inherits the old name's past days
# (only days where the new name has no entry yet, so nothing real is overwritten).
for _old, _new in RENAMED.items():
    for _day, _hosts in history.items():
        if _old in _hosts and _new not in _hosts:
            _hosts[_new] = copy.deepcopy(_hosts[_old])

# Where the ping is measured from -- looked up fresh every run since
# GitHub's runners aren't guaranteed to be in the same datacenter each
# time. Kept under a "_meta" key, distinct from the per-host entries
# state.json otherwise holds.
meta = state.setdefault("_meta", {})
loc = get_ci_location()
if loc:
    meta["actions_location"] = loc

# 2026-09-09: refine each newly-detected outage's START time using
# CT104's own fast (~25-50s confirm) transition log, pulled fresh every
# run -- see public_site.py's _broker_live_loop/_append_transition_log
# for how that log is built. This NEVER decides whether an outage
# happened -- that's still entirely this run's own raw_status plus the
# CONFIRM_THRESHOLD debounce below, unchanged -- it only tightens the
# recorded timestamp of a transition this run is ALREADY about to
# treat as newly-down, from this run's own ~10-min granularity down to
# the LXC's ~25-50s granularity. If the LXC has been offline (no log,
# or nothing recent enough), this silently falls back to `now`, same
# as if this feature didn't exist at all.
REFINE_WINDOW_SECONDS = 900  # generous vs GitHub Actions' own ~10-min cadence
_lxc_broker_down_ts = {}  # host -> latest down-transition ts within the window
# 2026-10-01: same idea as _lxc_broker_down_ts above, but for the OTHER
# end of an incident -- recovery. Before this, a closed incident's end
# timestamp was always whichever run's own ~10-min-cadence `ts` first
# saw the recovery (see _build_real_incidents() below), even though
# the START side had been refined to the LXC's ~25-50s granularity
# since 2026-09-09. Durations looked precise-ish on one side and
# rounded-to-10-min on the other. Same fallback guarantee: if the LXC
# log is unreachable or has nothing recent, this silently falls back
# to `now`, i.e. today's actual behavior, same as the down-side refine.
_lxc_broker_up_ts = {}  # host -> latest up-transition ts within the window
try:
    with urllib.request.urlopen("https://meshbot.rivi.my.id/api/public/broker-log", timeout=8) as resp:
        _lxc_log = json.load(resp).get("log", [])
    _refine_cutoff = now - REFINE_WINDOW_SECONDS
    for _entry in _lxc_log:
        if _entry.get("ts", 0) < _refine_cutoff:
            continue
        _host = _entry.get("host")
        if not _host:
            continue
        if _entry.get("status") != "up":
            if _entry["ts"] > _lxc_broker_down_ts.get(_host, 0):
                _lxc_broker_down_ts[_host] = _entry["ts"]
        else:
            if _entry["ts"] > _lxc_broker_up_ts.get(_host, 0):
                _lxc_broker_up_ts[_host] = _entry["ts"]
except Exception as e:
    print(f"broker-log refine: fetch failed, falling back to this run's own timing: {e}")

# 2026-09-09: EMQX's OWN cluster-membership snapshot (see public_site.py's
# _emqx_health_loop, polled every ~30s directly against the cluster's
# management API) -- catches a failure mode an external MQTT connect
# fundamentally can't: a node accepting connections fine while having
# fallen out of the cluster. Only used to REFINE the reason label on a
# host this run has already independently confirmed down (same
# never-create-only-refine rule as everything else here) -- never lets a
# desynced-but-reachable node get marked down on EMQX's say-so alone.
EMQX_HEALTH_STALE_SECONDS = 300  # ~10x the ~30s poll interval, generous slack
_emqx_nodes_not_running = set()
try:
    with urllib.request.urlopen("https://meshbot.rivi.my.id/api/public/emqx-health", timeout=8) as resp:
        _emqx = json.load(resp)
    if _emqx.get("checked_at") and (now - _emqx["checked_at"]) < EMQX_HEALTH_STALE_SECONDS:
        _emqx_nodes_not_running = {n["node"] for n in _emqx.get("nodes_not_running", [])}
except Exception as e:
    print(f"emqx-health: fetch failed, skipping node-desync enrichment: {e}")

brokers = {}
_home_status = fetch_home_broker_status()
for host in BROKERS:   # 2026-12-19: old names are no longer checked or logged (see lama.html)
    _home_entry = _home_status.get(host)
    home_driven = _home_entry is not None
    if home_driven:
        # Already a confirmed result from CT104's own ~25s-cadence,
        # 2-consecutive-fail-debounced checker -- used directly instead
        # of this script's own check_broker(), and confirmed immediately
        # below (see the consecutive_fails/consecutive_auth_fails
        # override) rather than stacking another multi-run wait on top
        # of an already-debounced result.
        raw_status = _home_entry.get("status")
        raw_reason = _home_entry.get("reason")
        latency_ms = _home_entry.get("latency_ms")
    else:
        raw_status, latency_ms, raw_reason = check_broker(host)  # "up" / "auth_error" / "down"
    # 2026-12-17: also check the TLS port (8883). A broker is up when EITHER
    # works (some nodes only offer TLS); both results are kept for display.
    _plain = {"status": raw_status, "latency_ms": latency_ms, "reason": raw_reason}
    if home_driven and isinstance(_home_entry.get("plain"), dict):
        # the live entry's own status may be the HTTP answer; the plain
        # MQTT login result is kept separately under "plain"
        _plain = {"status": _home_entry["plain"].get("status"),
                  "latency_ms": _home_entry["plain"].get("latency_ms"),
                  "reason": _home_entry["plain"].get("reason")}
    _t_status, _t_lat, _t_reason = check_broker(host, retries=3, port=TLS_PORT, tls=True)
    _tls = {"status": _t_status, "latency_ms": _t_lat, "reason": _t_reason}
    if _t_status == "up" or _t_reason in ("tls_error", "tls_name"):
        _tls["expires"] = get_cert_expiry(host)
    _http_url = (CONFIG.get("http_checks") or {}).get(host)
    _http = check_http(_http_url) if _http_url else None
    if _http is not None:
        # 2026-12-17: for hosts with an EMQX /status URL in config.json, that
        # HTTP answer is THE up/down signal ("node is started / emqx is
        # running"); the Plain and TLS MQTT results above stay as extra
        # information on the row. It is a direct, retried check, so it is
        # confirmed straight away like the home-network result.
        raw_status = "up" if _http["status"] == "up" else "down"
        latency_ms = _http["latency_ms"] if raw_status == "up" else None
        raw_reason = None if raw_status == "up" else _http["reason"]
        if raw_status == "up" and _plain["status"] != "up" and _t_status != "up" \
                and "auth_error" in (_plain["status"], _t_status):
            # EMQX answers, but nobody can log in on either port (login list
            # missing/out of sync): not usable, so not "Aktif".
            raw_status, latency_ms, raw_reason = "auth_error", None, None
        home_driven = True
    if _http is None and raw_status != "up":
        if _t_status == "up":
            raw_status, latency_ms, raw_reason = "up", _t_lat, None
        elif _t_status == "auth_error" and raw_status != "auth_error":
            raw_status, raw_reason = "auth_error", None
    raw_reachable = raw_status == "up"
    st = state.setdefault(host, {"current_outage_start": None, "consecutive_fails": 0, "provisional_start": None})
    st.setdefault("consecutive_fails", 0)
    st.setdefault("provisional_start", None)
    st.setdefault("down_reason", None)
    st.setdefault("corroboration_unavailable", False)
    _was_confirmed_down = st["current_outage_start"] is not None
    _was_confirmed_auth = st.get("current_auth_start") is not None
    # Auth-error tracking mirrors the down-tracking fields above exactly,
    # just under its own keys, so the two failure modes get independent
    # confirm-threshold debouncing and independent displayed durations
    # instead of one clobbering the other's state.
    st.setdefault("current_auth_start", None)
    st.setdefault("consecutive_auth_fails", 0)
    st.setdefault("provisional_auth_start", None)

    if raw_status == "up":
        st["consecutive_fails"] = 0
        st["provisional_start"] = None
        st["current_outage_start"] = None
        st["consecutive_auth_fails"] = 0
        st["provisional_auth_start"] = None
        st["current_auth_start"] = None
        st["down_reason"] = None
        st["corroboration_unavailable"] = False
    elif raw_status == "auth_error":
        # Not a network outage -- don't touch the down-tracking fields.
        st["consecutive_fails"] = 0
        st["provisional_start"] = None
        st["current_outage_start"] = None
        st["corroboration_unavailable"] = False
        st["consecutive_auth_fails"] += 1
        if home_driven:
            st["consecutive_auth_fails"] = CONFIRM_THRESHOLD
        if st["provisional_auth_start"] is None:
            st["provisional_auth_start"] = now
        if st["consecutive_auth_fails"] >= CONFIRM_THRESHOLD:
            st["current_auth_start"] = st["provisional_auth_start"]
        else:
            st["current_auth_start"] = None
    else:  # "down"
        st["consecutive_auth_fails"] = 0
        st["provisional_auth_start"] = None
        st["current_auth_start"] = None
        st["consecutive_fails"] += 1
        # Always the latest attempt's reason, even before the outage is
        # confirmed -- so the very first "Down" render already carries a
        # specific reason instead of a generic one for the first
        # CONFIRM_THRESHOLD runs. EMQX's own cluster-membership answer
        # (when fresh) overrides the connect-based guess -- it's a
        # direct answer from the cluster itself, strictly more precise
        # than inferring a reason from the outside. Only mqtt1-mqtt5 map
        # to a real cluster node this way; mqtt.meshnode.id is a DNS
        # failover alias, not a node of its own, so it always keeps its
        # connect-based reason.
        if f"emqx@{host}" in _emqx_nodes_not_running:
            st["down_reason"] = "node_desync"
        else:
            st["down_reason"] = raw_reason
        if home_driven:
            st["consecutive_fails"] = CONFIRM_THRESHOLD
        if st["provisional_start"] is None:
            # Prefer the LXC's own precise down-transition time for THIS
            # host if one exists within the window -- falls back to
            # `now` (this run's own coarser detection) otherwise, e.g.
            # if the LXC was offline or never saw this particular blip
            # (it has its own debounce too, so a genuinely transient
            # sub-minute flicker may never appear in its log at all).
            st["provisional_start"] = _lxc_broker_down_ts.get(host, now)
        if st["consecutive_fails"] >= CONFIRM_THRESHOLD:
            # Promote to a confirmed, publicly-displayed outage -- keep the
            # TRUE first-failure time, not the moment it got confirmed, so
            # the displayed duration reflects the real total downtime.
            st["current_outage_start"] = st["provisional_start"]
                # Flags whether this confirmation came from CT104's own home
            # network (home_driven -- the accurate, WAF-immune result)
            # or this script's own check_broker() because home data was
            # unavailable this run -- the render adds an honest caveat
            # in the latter case (see the rendering side for the exact
            # text) instead of looking identical to a home-confirmed
            # outage.
            st["corroboration_unavailable"] = not home_driven
        else:
            # Not yet confirmed -- current_outage_start MUST stay null here,
            # not just "untouched", or a stale value from before this
            # confirm-threshold logic existed (or from a prior confirmed
            # outage that only just recovered) would keep showing as a
            # false "Down" until a raw success happens to land. This is
            # also what self-heals the real repo's already-corrupted
            # state.json from the 2026-08-18 false-positive incident.
            st["current_outage_start"] = None
            st["corroboration_unavailable"] = False

    # Only shown as Down/Auth Error once confirmed -- a single run's raw
    # failure still shows Operational publicly, exactly so an unconfirmed
    # blip never produces a false reading.
    confirmed_down = st["current_outage_start"] is not None
    confirmed_auth = st["current_auth_start"] is not None

    recovered_this_run = (_was_confirmed_down and not confirmed_down) or (_was_confirmed_auth and not confirmed_auth)
    if confirmed_down and not _was_confirmed_down:
        reason_txt = st.get("down_reason") or "unknown"
        _ntfy_notify(f"MQTT broker DOWN: {host}", f"Confirmed down ({reason_txt}). https://meshbot.rivi.my.id/", priority="high")
    elif confirmed_auth and not _was_confirmed_auth:
        _ntfy_notify(f"MQTT broker auth error: {host}", "Confirmed auth rejection. https://meshbot.rivi.my.id/", priority="high")
    elif recovered_this_run:
        _ntfy_notify(f"MQTT broker recovered: {host}", "Back to Operational.", priority="default")

    brokers[host] = {
        "reachable": not confirmed_down and not confirmed_auth,
        "raw_reachable": raw_reachable,
        "auth_error": confirmed_auth,
        "latency_ms": latency_ms,
        "plain": _plain,
        "tls": _tls,
        "http": _http,
        "current_outage_start": st["current_outage_start"],
        "current_auth_start": st["current_auth_start"],
        "down_reason": st.get("down_reason") if confirmed_down else None,
        "corroboration_unavailable": st.get("corroboration_unavailable", False),
        # Refines this incident's END time the same way
        # current_outage_start already refines its START (see
        # _lxc_broker_up_ts's own comment above) -- only set on the
        # exact run that detects the recovery, so _build_real_incidents()
        # can use it instead of that run's own coarse `ts` when closing
        # the incident. None on every other run (nothing to refine).
        "recovery_refined_ts": _lxc_broker_up_ts.get(host, now) if recovered_this_run else None,
    }

save_json(STATE_PATH, state)


# 2026-09-09: informational-only comparison against CT104's own live
# broker-check loop (public_site.py's /api/public/broker-status,
# checking every ~25s directly from the homelab -- see that file's own
# docstring for why it's allowed to, unlike this repo's own checks
# which only ever run from GitHub Actions). This NEVER feeds back into
# `brokers`/`state` above -- this run's own check, just completed, stays
# the sole source of truth for the committed record. Purely a "does the
# fast homelab-side view roughly agree with what we just found" log
# line, useful for noticing if the two views drift apart (e.g. the
# homelab's fast check flags something this run's single sample missed,
# or vice versa) without letting an unverified external source ever
# override the debounced, git-committed status.
try:
    with urllib.request.urlopen("https://meshbot.rivi.my.id/api/public/broker-status", timeout=8) as resp:
        _live = json.load(resp)
    _live_age = time.time() - _live.get("checked_at", 0) if _live.get("checked_at") else None
    if _live_age is not None and _live_age < 300:
        for host, b in brokers.items():
            _lb = (_live.get("brokers") or {}).get(host)
            if not _lb:
                continue
            _live_up = _lb.get("status") == "up"
            if _live_up != b["raw_reachable"]:
                print(f"live-compare: {host} disagrees -- this run: "
                      f"{'up' if b['raw_reachable'] else 'down'}, CT104 live: "
                      f"{_lb.get('status')} ({_live_age:.0f}s old)")
    else:
        print("live-compare: CT104 live data missing or stale, skipping comparison")
except Exception as e:
    print(f"live-compare: fetch failed, skipping comparison: {e}")

today_str = datetime.fromtimestamp(now, WIB).strftime("%Y-%m-%d")
today_bucket = history.setdefault(today_str, {})
for host, b in brokers.items():
    # "down"/"auth_error" keys added 2026-08-22 alongside the tri-state
    # check itself -- lets the per-day bar's tooltip say WHICH kind of
    # failure a day had (see day_bar_html below) instead of just a bare
    # percentage. Older days recorded before this existed simply lack
    # these keys; day_bar_html treats that as "breakdown unknown" rather
    # than assuming either value, since a plain TCP check genuinely
    # can't tell them apart after the fact.
    slot = today_bucket.setdefault(host, {"up": 0, "total": 0, "down": 0, "auth_error": 0})
    slot.setdefault("down", 0)
    slot.setdefault("auth_error", 0)
    slot["total"] += 1
    # Raw result, not the confirmed/public one -- the 90-day bar strip
    # already has a "warn" (partial) tier for exactly this kind of noise,
    # so a lone transient blip shows as a slightly-off day rather than
    # either full green (hiding it) or full red (the false alarm this
    # whole change exists to avoid on the CURRENT-status banner/rows).
    if b["raw_reachable"]:
        slot["up"] += 1
    elif b["auth_error"]:
        slot["auth_error"] += 1
    else:
        slot["down"] += 1
cutoff_date = (datetime.fromtimestamp(now, WIB) - timedelta(days=HISTORY_RETENTION_DAYS)).strftime("%Y-%m-%d")
for d in [d for d in history if d < cutoff_date]:
    del history[d]
_save_history(history)

# append this run's raw result to the detail log -- one line per check
# (unlike history.json/state.json which hold only the current
# rolled-up state), then trim anything past LOG_RETENTION_DAYS so the
# file stays a bounded rolling window instead of growing forever.
def _slim(line):
    """Drop the empty fields of a log record (they were most of the file).
    Everything that reads the log uses .get(), so a missing field reads the same."""
    rec = json.loads(line)
    for b in rec.get("brokers", {}).values():
        for k in [k for k, v in b.items() if k != "reachable" and (v is None or v is False)]:
            del b[k]
    return json.dumps(rec, separators=(",", ":")) + "\n"


with open(LOG_PATH, "a") as f:
    f.write(_slim(json.dumps({"ts": now, "brokers": brokers})))

_log_cutoff_ts = now - LOG_RETENTION_DAYS * 86400
try:
    with open(LOG_PATH) as _f:
        _kept_lines = [_slim(_line) for _line in _f if _line.strip() and
                       json.loads(_line).get("ts", 0) >= _log_cutoff_ts]
    with open(LOG_PATH + ".tmp", "w") as _f:
        _f.writelines(_kept_lines)
    os.replace(LOG_PATH + ".tmp", LOG_PATH)
except Exception as e:
    print(f"log trim failed, leaving {LOG_PATH} as-is this run: {e}")

day_labels = [(datetime.fromtimestamp(now, WIB) - timedelta(days=i)).strftime("%Y-%m-%d")
              for i in range(HISTORY_DAYS - 1, -1, -1)]


def _fmt_clock_duration(seconds):
    """"3 jam 25 menit" style -- distinct from fmt_duration() above (which
    favors compact "3j 25m" for the current-outage banner/rows): the
    popover has room to spell it out, matching the reference layout's
    "3 hrs 25 mins" framing."""
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds} detik"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} menit"
    hours = minutes // 60
    rem_minutes = minutes % 60
    if rem_minutes == 0:
        return f"{hours} jam"
    return f"{hours} jam {rem_minutes} menit"


MIN_INCIDENT_SECONDS = 120  # shorter than this -> not a real tracked incident, just noise


def _build_real_incidents():
    """Reconstructs REAL per-incident start/end epoch timestamps per host
    by replaying log.jsonl's append-only per-check history -- a much
    better source than history.json's aggregate day counts, which can
    only give a proportional-elapsed-time ESTIMATE of duration, not real
    clock times. Every log.jsonl line already carries current_outage_start
    (every entry) / current_auth_start (entries since the 2026-08-22
    tri-state fix) -- the confirmed start timestamp of whatever incident
    was active at that check, persisted unchanged across checks until it
    clears. Watching each field flip null -> timestamp -> null across the
    log gives exact incident boundaries.

    Adjacent same-kind incidents separated by a short gap get merged --
    confirmed via a live run: the CONFIRM_THRESHOLD debounce (and having
    two independent writers, the LXC timer and GitHub Actions, racing
    commits) can momentarily reset current_*_start even mid-outage,
    fragmenting one real incident into several 1-9 minute ones. A gap
    under 10 minutes is treated as the same incident continuing, not a
    real recovery-then-fail.
    """
    MERGE_GAP_SECONDS = 600
    incidents = {}
    open_incident = {}
    open_reason = {}  # (host, "down") -> most recent down_reason seen while this incident is open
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
                for host, b in rec.get("brokers", {}).items():
                    incidents.setdefault(host, [])
                    for kind, field in (("down", "current_outage_start"), ("autherr", "current_auth_start")):
                        val = b.get(field)
                        key = (host, kind)
                        if val:
                            if key not in open_incident:
                                open_incident[key] = val
                            if kind == "down":
                                # Log lines from before down_reason existed carry no
                                # key at all -- get() leaves the prior value (or
                                # None) in place rather than clobbering a real
                                # reason with a missing one.
                                open_reason[key] = b.get("down_reason", open_reason.get(key))
                        elif key in open_incident:
                            start = open_incident.pop(key)
                            reason = open_reason.pop(key, None) if kind == "down" else None
                            # 2026-10-01: prefer this run's own refined
                            # recovery timestamp (see recovery_refined_ts'
                            # own comment above) over `ts`, the coarse
                            # ~10-min-cadence time this run itself
                            # happened to land at -- same precision
                            # upgrade `start` already got in 2026-09-09.
                            # Only "down" carries this field (auth-error
                            # recovery was never refined; same scope as
                            # the down-refine feature it mirrors).
                            end = (b.get("recovery_refined_ts") if kind == "down" else None) or ts
                            lst = incidents[host]
                            if lst and lst[-1]["kind"] == kind and (start - lst[-1]["end"]) <= MERGE_GAP_SECONDS:
                                lst[-1]["end"] = end
                                if reason:
                                    lst[-1]["reason"] = reason
                            else:
                                entry = {"kind": kind, "start": start, "end": end}
                                if reason:
                                    entry["reason"] = reason
                                lst.append(entry)
    except FileNotFoundError:
        pass
    for (host, kind), start in open_incident.items():
        lst = incidents.setdefault(host, [])
        reason = open_reason.get((host, kind)) if kind == "down" else None
        if lst and lst[-1]["kind"] == kind and (start - lst[-1]["end"]) <= MERGE_GAP_SECONDS:
            lst[-1]["end"] = None
            if reason:
                lst[-1]["reason"] = reason
        else:
            entry = {"kind": kind, "start": start, "end": None}
            if reason:
                entry["reason"] = reason
            lst.append(entry)
    # 2026-08-23: drop anything under MIN_INCIDENT_SECONDS -- a blip
    # that happened to straddle exactly CONFIRM_THRESHOLD checks isn't
    # a meaningful incident on its own (raw single-check blips already
    # get their own clearly-labeled "(sesaat)" popover entry instead).
    for host in incidents:
        incidents[host] = [
            inc for inc in incidents[host]
            if (inc["end"] if inc["end"] is not None else time.time()) - inc["start"] >= MIN_INCIDENT_SECONDS
        ]
    return incidents


REAL_INCIDENTS = _build_real_incidents()

# 2026-08-23: lookup of each host's CURRENTLY-OPEN merged incident start
# time (kind -> start), so the live "Down · Xm"/"Autentikasi Ditolak ·
# Xm" badge can agree with the incident popover's duration instead of
# the two disagreeing whenever a brief recovery-then-fail blip resets
# state.json's current_outage_start mid-outage (confirmed live: mqtt5
# flickered reachable for ~2 checks mid-outage on 2026-08-23, resetting
# the badge to "2m" while the popover correctly still showed the whole
# ~28min merged span). Falls back to state.json's own current_*_start
# when there's no matching open REAL_INCIDENTS entry yet -- a fresh
# outage under MIN_INCIDENT_SECONDS hasn't been promoted into
# REAL_INCIDENTS yet, so the simple calculation is still correct there.
_OPEN_INCIDENT_START = {}
for _host, _incs in REAL_INCIDENTS.items():
    if _incs and _incs[-1]["end"] is None:
        _OPEN_INCIDENT_START[(_host, _incs[-1]["kind"])] = _incs[-1]["start"]
KIND_LABEL = {"down": "Down", "autherr": "Autentikasi Ditolak"}

# Specific down-family reasons -- see _classify_connect_error(). "down"
# itself is the unclassified fallback, kept generic on purpose since it
# covers whatever exception shape wasn't worth a dedicated bucket.
DOWN_REASON_LABEL = {
    "dns_error": "DNS Gagal Resolve",
    "refused": "Koneksi Ditolak",
    "timeout": "Timeout",
    "mqtt_rejected": "Ditolak Broker",
    "tls_error": "Sertifikat TLS Bermasalah",
    "tls_name": "Sertifikat untuk nama lain",
    "down": "Down",
    "node_desync": "Node Tidak Sinkron",
}


BOT_ENTITIES = ["mesh_bot", "meshtasticd", "lxc-monitor"]
BOT_ENTITY_LABEL = {
    "mesh_bot": "mesh_bot.service",
    "meshtasticd": "meshtasticd.service",
    "lxc-monitor": "Server (Cikarang)",
}


def _build_bot_incidents():
    """Same reconstruction approach as _build_real_incidents() above,
    just against bot_log.jsonl's simpler {"checks": {svc: "up"/"down"}}
    shape (written by check_bot_status.py) instead of log.jsonl's
    per-broker down/auth_error tri-state. Only ever "down" as a kind --
    a systemd service doesn't have an auth-rejected equivalent."""
    MERGE_GAP_SECONDS = 600
    incidents = {}
    open_incident = {}
    try:
        with open("bot_log.jsonl") as f:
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
                    if status == "down":
                        if svc not in open_incident:
                            open_incident[svc] = ts
                    elif svc in open_incident:
                        start = open_incident.pop(svc)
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
    for svc in incidents:
        incidents[svc] = [
            inc for inc in incidents[svc]
            if (inc["end"] if inc["end"] is not None else time.time()) - inc["start"] >= MIN_INCIDENT_SECONDS
        ]
    return incidents


BOT_REAL_INCIDENTS = _build_bot_incidents()


def _clip_incidents_to_day(host, d):
    """Real incidents clipped to day `d`'s [00:00, 24:00) WIB window,
    each carrying real clock start/end (or day boundaries for whatever
    portion of a multi-day incident falls on this particular day)."""
    day_start = datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=WIB).timestamp()
    day_end = day_start + 86400
    out = []
    is_bot = host in BOT_ENTITIES
    source = BOT_REAL_INCIDENTS if is_bot else REAL_INCIDENTS
    for inc in source.get(host, []):
        seg_start = max(inc["start"], day_start)
        seg_end_raw = inc["end"] if inc["end"] is not None else now
        seg_end = min(seg_end_raw, day_end)
        if seg_end <= seg_start:
            continue
        # An incident that continues past this day's boundary clips to
        # exactly midnight-of-the-NEXT-day -- strftime on that instant
        # reads "00:00", which looks like it ended at the START of this
        # day, not that it was still running at the end of it. "24:00" is
        # the correct end-of-day reading; confirmed live against the real
        # 2026-08-15 outage (19:09 -> continues into the 16th), which
        # rendered as "19:09-00:00" before this fix -- looked like a
        # 9-hour gap-then-restart instead of one continuous outage.
        if inc["end"] is None and seg_end_raw <= day_end:
            end_clock = "sekarang"
        elif seg_end >= day_end:
            end_clock = "24:00"
        else:
            end_clock = datetime.fromtimestamp(seg_end, WIB).strftime("%H:%M")
        if is_bot:
            label = "Down"
        elif inc["kind"] == "down":
            label = DOWN_REASON_LABEL.get(inc.get("reason"), "Down")
        else:
            label = KIND_LABEL[inc["kind"]]
        out.append({
            "kind": "down" if is_bot else inc["kind"],
            "label": label,
            "seconds": seg_end - seg_start,
            "start_clock": datetime.fromtimestamp(seg_start, WIB).strftime("%H:%M"),
            "end_clock": end_clock,
        })
    return out


def host_uptime_pct(host):
    """Overall uptime % across the whole HISTORY_DAYS window for one
    host -- same "99.22% uptime" figure status.claude.com shows under
    each service's own bar strip. Summed from raw per-check counts
    (not a simple average of daily percentages), so a day with more
    checks recorded naturally carries more weight than a day with only
    a handful -- matches how the bars themselves are colored."""
    up_sum, total_sum = 0, 0
    for d in day_labels:
        slot = history.get(d, {}).get(host)
        if slot:
            up_sum += slot.get("up", 0)
            total_sum += slot.get("total", 0)
    if total_sum == 0:
        return None
    return up_sum / total_sum * 100


# 2026-08-22: status.claude.com's own calendar uses a continuous
# green->yellow->orange->red gradient keyed to that day's real uptime %,
# not a fixed 3-bucket scheme -- confirmed live against the reference
# (a 4-hour outage day and a 5-minute blip both used to render as the
# exact same flat red here, losing the severity signal a color gradient
# is supposed to carry). Piecewise-linear interpolation between a few
# named stops, closely matching the reference's own observed hues
# (100% green #76ad2a through 0% red #e04343). Used by both day_bar_html
# (main page) and _cal_day_cell (uptime.html) -- defined here, ahead of
# day_bar_html's own definition below, since it's called from inside
# that function and Python resolves module-level names at call time
# against whatever has ALREADY executed, not definition order alone.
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


def day_bar_html(host):
    bars = []
    for d in day_labels:
        slot = history.get(d, {}).get(host)
        if not slot or slot["total"] == 0:
            bars.append(f'<div class="bar nodata" data-date="{d}" data-status="nodata"></div>')
            continue
        total = slot["total"]
        pct = slot["up"] / total * 100
        # cls kept for data-status only (drives the popover's no-
        # incident-data fallback icon/label) -- the VISIBLE color is
        # the same continuous severity gradient uptime.html's calendar
        # uses (_severity_color, defined further down but resolved at
        # call time same as any Python name), applied here too so a
        # 5-minute blip and a 4-hour outage don't render as the exact
        # same flat red on the main page either.
        incidents = _clip_incidents_to_day(host, d)
        if incidents:
            cls = "up" if pct >= 99.5 else ("warn" if pct >= 90 else "down")
            color = _severity_color(pct)
        else:
            # No confirmed incident (>= MIN_INCIDENT_SECONDS) touched
            # this day -- render it fully green like a clean day, even
            # if raw pct dipped from sub-2-min blips that no longer
            # count as real incidents (matches the popover's own
            # unconditional "Beroperasi Normal" fallback).
            cls = "up"
            color = _severity_color(100.0)
        import html as _html
        incidents_attr = _html.escape(json.dumps(incidents), quote=True)
        # is_today marks the one bar whose percentage is against
        # ELAPsed time so far, not a completed 24h -- the popover needs
        # this to word the % line honestly ("so far today" vs "that
        # day") instead of implying a finished day's stats for a day
        # that's still in progress.
        is_today = "1" if d == day_labels[-1] else "0"
        bars.append(
            f'<div class="bar" style="background:{color}" data-date="{d}" data-status="{cls}" '
            f'data-pct="{pct:.0f}" data-today="{is_today}" data-incidents="{incidents_attr}"></div>')
    return "".join(bars)


# Just the city, not the full "RiV-meshBot server"/"GitHub Actions"
# phrase on every single row -- keeps rows to one line instead of
# wrapping, full explanation lives once in the footnote instead of
# repeated 5x on the page.
actions_city = (meta.get("actions_location") or "").split(",")[0]

rows = []
_MONTHS_ID = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]


def _fmt_date_id(ts):
    d = datetime.fromtimestamp(ts, WIB)
    return f"{d.day} {_MONTHS_ID[d.month - 1]} {d.year}"


def _proto_chip(name, r):
    """One small pill: 'Plain 120ms' / 'TLS 140ms' / 'TLS ✗ Koneksi Ditolak'."""
    if not r:
        return ""
    exp = r.get("expires")
    if r.get("status") == "up":
        lat = f" {r['latency_ms']}ms" if r.get("latency_ms") is not None else ""
        cls, extra = "p-up", ""
        if exp:
            days = (exp - time.time()) / 86400
            if days < 14:
                cls = "p-warn"
                extra = f" · sisa {int(days)} hari"
        return f'<span class="proto {cls}">{name}{lat}{extra}</span>'
    if r.get("status") == "auth_error":
        return f'<span class="proto p-down">{name} ✗ Autentikasi</span>'
    why = DOWN_REASON_LABEL.get(r.get("reason"), "Down")
    if r.get("reason") == "tls_name":
        return f'<span class="proto p-warn">{name} ⚠ Sertifikat untuk nama lain</span>'
    if r.get("reason") == "tls_error" and exp:
        why = "Sertifikat kedaluwarsa" if exp < time.time() else "Sertifikat bermasalah"
    return f'<span class="proto p-down">{name} ✗ {why}</span>'


def _proto_line(b, host=""):
    # 2026-12-19: Plain / TLS pills are shown ONLY on the shared address (user's call);
    # individual servers just show up/down and ping.
    if host != ALIAS_HOST:
        return ""
    chips = _proto_chip("Plain", b.get("plain")) + _proto_chip("TLS", b.get("tls"))
    return f'<div class="proto-line" data-proto-host="{host}">{chips}</div>' if chips else ""


alias_row = ""
legacy_rows = []
up_count = 0
down_hosts = []
auth_hosts = []
core_rows, repl_rows = [], []
for host in BROKERS:
    b = brokers[host]
    is_legacy = False
    is_alias = host == ALIAS_HOST or is_legacy  # neither is counted in the X/N total
    down_caveat_title = ""
    if b["reachable"]:
        if not is_alias:
            up_count += 1
        status_class = "up"
        # Color-coded instead of repeating "(GitHub Actions)" text on
        # every row -- legend explaining what each color means lives
        # once, below the panel (see .ping-legend). Brought back
        # 2026-09-09 after a brief stint of hiding all ping values --
        # now that there's genuinely two distinct, independently
        # meaningful vantage points again (this row's own GitHub
        # Actions check here, plus the separate real-time local ping in
        # .live-status below), showing both with their own color is
        # useful again instead of ambiguous.
        status_label = "Aktif"
        actions_ping_html = (f' · <span class="ping ping-ci">{b["latency_ms"]}ms</span>'
                              if b.get("latency_ms") is not None else "")
    elif b["auth_error"]:
        _start = _OPEN_INCIDENT_START.get((host, "autherr"), b["current_auth_start"])
        dur = fmt_duration(now - _start) if _start else "?"
        status_label, status_class = f"Autentikasi Ditolak · {dur}", "autherr"
        actions_ping_html = ""
        if not is_alias:
            auth_hosts.append(host)
    else:
        _start = _OPEN_INCIDENT_START.get((host, "down"), b["current_outage_start"])
        dur = fmt_duration(now - _start) if _start else "?"
        reason_label = DOWN_REASON_LABEL.get(b["down_reason"], "Down")
        status_label, status_class = f"{reason_label} · {dur}", "down"
        actions_ping_html = ""
        if b.get("corroboration_unavailable"):
            # Couldn't reach our own home-network corroboration source
            # for this confirmation (see home_network_corroborates_up()'s
            # docstring) -- still a confirmed Down (can't unconfirm a
            # real outage just for losing a second opinion), but this is
            # honestly a single-source result right now, not the usual
            # two-source-agree confirmation, so say so instead of
            # rendering identically to a fully-corroborated outage.
            down_caveat_title = ("title='Cek jaringan rumah tidak tersedia saat ini -- status "
                                "ini hanya berdasarkan GitHub Actions. Kemungkinan diblokir "
                                "WAF juga belum bisa disingkirkan.'")
        if not is_alias:
            down_hosts.append(host)
    uptime_pct = host_uptime_pct(host)
    uptime_label = f"{uptime_pct:.2f} % uptime" if uptime_pct is not None else "belum ada data"
    proto_html = _proto_line(b, host)
    _role = "legacy" if is_legacy else "" if host == ALIAS_HOST else "core" if host.startswith("core") else "replicant"
    _hist_link = f'<div class="hist-link"><a href="uptime.html#{host}">Riwayat lengkap {host} →</a></div>' if is_legacy else ""
    row_html = f'''
        <div class="row">
          <div class="row-top">
            <div class="row-left"><span class="dot {status_class}"></span><span class="host">{host}</span></div>
            <div class="status {status_class}" {down_caveat_title}>{status_label}<span class="live-status" data-live-host="{host}" data-role="{_role}" data-confirmed="{status_class}"></span>{actions_ping_html}</div>
          </div>
          {proto_html}
          <div class="bars">{day_bar_html(host)}</div>
          <div class="bars-caption row-caption">
            <span>{HISTORY_DAYS} hari lalu</span>
            <span class="caption-line"></span>
            <span>{uptime_label}</span>
            <span class="caption-line"></span>
            <span>Hari ini</span>
          </div>{_hist_link}
        </div>'''
    if is_alias:
        alias_row = row_html
    else:
        rows.append(row_html)
        (core_rows if _role == "core" else repl_rows).append(row_html)

# "Past Incidents" -- same spirit as status.claude.com's own past-
# incidents log: a chronological, per-day list of what actually broke,
# not just the bar-strip summary. Reuses REAL_INCIDENTS (already built
# for the day-popovers) rather than a separate data source, and reuses
# _clip_incidents_to_day so a single multi-day outage still splits at
# midnight the same way it does in the popovers.
#
# 2026-09-09: briefly listed every day here, including clean ones (like
# status.claude.com's own history page) -- reverted per direct feedback
# after seeing it live: with 6 brokers over 30 days, most days ARE
# clean, and a "Tidak ada insiden dilaporkan" line for each one added a
# lot of low-value length to the MAIN page specifically. Skipping clean
# days here again; the exhaustive every-day view (matching
# status.claude.com) now lives ONLY on incidents.html, linked from the
# bottom of this page, covering the full 3-month retention window
# instead of just this page's own 30-day one.
incident_days = []
for d in reversed(day_labels):
    day_entries = []
    for host in CLUSTER_BROKERS:
        for inc in _clip_incidents_to_day(host, d):
            day_entries.append({"host": host, **inc})
    if day_entries:
        day_entries.sort(key=lambda e: e["start_clock"])
        incident_days.append((d, day_entries))

incident_kind_icon = {"down": "✕", "autherr": "⚠"}


def _render_incident_day_block(d, entries):
    """Renders one day's block for the incident log -- shared between
    index.html's 30-day view and incidents.html's full-history view
    (2026-09-09) so the two pages can't drift apart in how a day looks.
    A clean day is a plain non-expandable line (nothing to expand); a
    day with real incidents is a collapsible <details> block, grouped
    by host (2026-08-24: a bad day flapping across 6 brokers interleaved
    rows so tightly it was hard to follow any ONE broker's own story --
    groups ordered by each host's first incident that day, so the day
    still roughly reads left-to-right chronologically at the group
    level; each group's own rows stay chronological)."""
    if not entries:
        return f'''
        <div class="incident-day incident-day-empty">
          <span class="incident-date">{d}</span>
          <span class="incident-count">Tidak ada insiden dilaporkan.</span>
        </div>'''
    by_host = {}
    host_order = []
    for e in entries:
        if e["host"] not in by_host:
            by_host[e["host"]] = []
            host_order.append(e["host"])
        by_host[e["host"]].append(e)
    group_blocks = []
    for host in host_order:
        host_entries = by_host[host]
        host_rows = "".join(
            f'''<div class="incident-row">
              <span class="incident-icon {e["kind"]}">{incident_kind_icon.get(e["kind"], "✕")}</span>
              <span class="incident-label">{e["label"]}</span>
              <span class="incident-time">{e["start_clock"]}–{e["end_clock"]} WIB</span>
            </div>'''
            for e in host_entries
        )
        n_down = sum(1 for e in host_entries if e["kind"] == "down")
        n_auth = sum(1 for e in host_entries if e["kind"] == "autherr")
        parts = []
        if n_down:
            parts.append(f"{n_down} down")
        if n_auth:
            parts.append(f"{n_auth} auth ditolak")
        dot_kind = "down" if n_down else "autherr"
        group_blocks.append(f'''
            <div class="incident-host-group">
              <div class="incident-host-header">
                <span class="dot {dot_kind}"></span>
                <span class="incident-host">{host}</span>
                <span class="incident-host-count">{" · ".join(parts)}</span>
              </div>
              {host_rows}
            </div>''')
    rows_html = "".join(group_blocks)
    n_hosts = len(host_order)
    summary_text = f"{len(entries)} insiden · {n_hosts} broker terdampak"
    return f'''
        <details class="incident-day">
          <summary class="incident-summary">
            <span class="incident-chevron">▸</span>
            <span class="incident-date">{d}</span>
            <span class="incident-count">{summary_text}</span>
          </summary>
          <div class="incident-rows">{rows_html}</div>
        </details>'''


def _incident_log_html():
    # 2026-08-22: a genuinely bad day (today, mid-outage: 20+ rows across
    # 6 flapping brokers) made the page extremely long -- native <details>/
    # <summary> collapses each day to one line by default (no JS needed,
    # keyboard-accessible for free), showing just a count + which brokers
    # were affected. Clicking a day expands the full row list, same as
    # before.
    if not incident_days:
        return '<p class="note">Tidak ada insiden tercatat dalam 30 hari terakhir.</p>'
    return "".join(_render_incident_day_block(d, entries) for d, entries in incident_days)


total = len(CLUSTER_BROKERS)
if up_count == total:
    banner_class, banner_text, banner_icon = "ok", "Semua Broker Beroperasi Normal", "✓"
elif up_count == 0 and len(auth_hosts) == total:
    # Every broker reachable but rejecting the shared login -- a very
    # different (and differently actionable) situation than the network
    # actually being down, so it gets its own banner wording entirely
    # rather than folding into "Semua Broker Down".
    banner_class, banner_text, banner_icon = "crit", "Semua Broker Menolak Autentikasi", "✕"
elif up_count == 0:
    banner_class, banner_text, banner_icon = "crit", "Semua Broker Down", "✕"
else:
    parts = []
    if down_hosts:
        parts.append(f"{', '.join(down_hosts)} Down")
    if auth_hosts:
        parts.append(f"{', '.join(auth_hosts)} Autentikasi Ditolak")
    banner_class, banner_text, banner_icon = "warn", f"Gangguan Sebagian — {', '.join(parts)}", "!"

_upd_dt, _upd_abbr, _ = _id_strftime_dmy(now, WIB)
updated_str = _upd_dt.strftime(f"%d {_upd_abbr} %Y, %H:%M:%S WIB")
# The notice text comes from config.json ("notice") -- edit the JSON,
# no code change needed, re-read fresh every run. Missing file or a
# blank/absent "text" both mean no banner, so removing the notice
# once meshnode.id's migration settles is a one-line JSON edit, not a
# code change. Built OUTSIDE the big html f-string below, not inlined
# as a nested conditional expression there -- a nested triple-quoted
# string would prematurely close the outer f'''...''' literal.
notice_text = str(CONFIG.get("notice") or "").strip()
maintenance_banner_html = (
    f'<div class="banner info"><span class="banner-icon">\u2139</span>{notice_text}</div>'
    if notice_text else ""
)
# Sites come from config.json ("sites") -- edit the JSON, no code
# change needed, re-read fresh every run. A list of {"name","url","desc"}
# community websites shown in their own section; missing file or an empty
# list just means the section is omitted. Built OUTSIDE the big html
# f-string for the same reason as maintenance_banner_html above.
import html as _html
def _build_sites_html():
    sites = CONFIG.get("sites", [])
    if not isinstance(sites, list):
        return ""
    items = []
    for site in sites:
        if not isinstance(site, dict):
            continue
        url = str(site.get("url", "")).strip()
        if not url.startswith(("https://", "http://")):
            continue  # never render javascript:/data: or malformed links
        name = _html.escape(str(site.get("name") or url))
        desc = _html.escape(str(site.get("desc", "")))
        host = _html.escape(url.split("//", 1)[1].split("/", 1)[0])
        items.append(
            f'<a class="site-row" href="{_html.escape(url, quote=True)}" target="_blank" rel="noopener">'
            f'<span class="site-main"><span class="site-name">{name}</span>'
            + (f'<span class="site-desc">{desc}</span>' if desc else "")
            + f'</span><span class="site-host">{host} ↗</span></a>'
        )
    if not items:
        return ""
    return ('<h2 class="section-title">Situs Komunitas</h2>'
            '<details class="panel sites" id="sites"><summary><span class="site-main">'
            f'<b>{len(items)} situs</b> \u00b7 peta, monitor, dan statistik jaringan Meshtastic Indonesia'
            '</span><span class="src-arrow">\u25be</span></summary>' + "".join(items) + '</details>')

sites_html = _build_sites_html()


commit_sha = os.environ.get("GITHUB_SHA", "")[:7] or "local"

html = f'''<!doctype html>
<html lang="id">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MQTT Status</title>
<meta name="description" content="Status langsung broker MQTT publik meshnode.id">
<script>
  // 2026-08-22: was a plain <meta http-equiv="refresh" content="60">.
  // GitHub Pages serves this page with Cache-Control: max-age=600 (a
  // platform default we can't override, no custom-headers support) --
  // a bare meta-refresh just re-navigates to the SAME URL, which a
  // normal reload is allowed to satisfy straight from the browser's
  // HTTP cache without ever hitting the network. Confirmed live: a
  // real viewer kept seeing the identical incident data (down to the
  // exact same durations) across several manual refreshes minutes
  // apart, up to 10 minutes stale, silently contradicting the "tiap 2
  // menit" text on this same page. Appending a cache-busting query
  // param forces a genuinely new URL each cycle, so the disk cache
  // can never satisfy it -- location.replace (not .href) so this
  // doesn't pile up in browser history on every cycle.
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
  /* 2026-09-09: locked to a single light palette -- the dark/light
     toggle and its localStorage persistence are gone (see git history
     if a dark mode is ever wanted back), per explicit direction to
     stick to white only. */
  :root {{
    --bg: #f9fafb; --surf: #ffffff; --surf2: #ffffff; --border: #e5e7eb; --border-soft: #eef0f2;
    --text: #1f2937; --muted: #67748c; --faint: #94a3b8;
    --ok: #2fb344; --ok-dim: #bfe8c8; --ok-bg: #eafbee;
    --warn: #f76707; --warn-dim: #ffd8ad; --warn-bg: #fff2e6;
    --crit: #d63939; --crit-dim: #f5b8b8; --crit-bg: #fdecec;
    --accent: #066fd1; --accent-bg: #e8f2fd;
    --tooltip-bg: #ffffff;
    --shadow: 0 1px 2px rgba(0,0,0,.05), 0 8px 24px -8px rgba(0,0,0,.12);
  }}
  * {{ box-sizing: border-box; }}
  html {{ color-scheme: light; }}
  body {{
    margin: 0; min-height: 100vh; color: var(--text);
    background: var(--bg);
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
  .cluster-line {{ display: none; text-align: center; padding: .4rem 1rem; font-size: .82rem; color: var(--muted); background: var(--accent-bg); border-bottom: 1px solid var(--border-soft); }}
  .cluster-line.show {{ display: block; }}
  .cluster-line b {{ font-weight: 600; color: var(--text); }}
  .cluster-line .cl-bad {{ color: var(--crit); font-weight: 600; }}
  .banner.info {{ background: var(--accent-bg); color: var(--accent); border-bottom: 1px solid var(--border-soft); }}
  .banner.info .banner-icon {{ background: var(--accent); color: #eef6ff; }}

  .wrap {{ max-width: 680px; margin: 0 auto; padding: 2.4rem 1.25rem 2rem; }}
  .titlebar {{ display: flex; align-items: center; gap: .55rem; margin-bottom: .35rem; }}
  .titlebar h1 {{ flex: 1; }}
  .titlebar .glyph {{ width: 28px; height: 28px; border-radius: 50%; flex-shrink: 0; }}
  .live-clock {{
    font-variant-numeric: tabular-nums; font-size: .82rem; color: var(--muted);
    font-family: ui-monospace, "SF Mono", Menlo, monospace; flex-shrink: 0; margin-right: .3rem;
  }}
  .titlebar h1 {{ font-size: 1.2rem; font-weight: 650; margin: 0; letter-spacing: -.2px; }}
  .sub {{ color: var(--muted); font-size: .86rem; margin-bottom: 1.8rem; }}
  .sites summary {{ display: flex; align-items: center; gap: .7rem; padding: .8rem 1rem; cursor: pointer; list-style: none; font-size: .86rem; }}
  .sites summary::-webkit-details-marker {{ display: none; }}
  .sites summary .site-main {{ flex: 1; min-width: 0; display: block; }}
  .sites .src-arrow {{ color: var(--muted); transition: transform .2s; }}
  .sites[open] .src-arrow {{ transform: rotate(180deg); }}
  .sites summary {{ border-bottom: 1px solid var(--border-soft); }}
  .sites:not([open]) summary {{ border-bottom: none; }}
  .sub b {{ color: var(--text); font-weight: 600; }}

  /* No overflow:hidden here either -- same reason as .bars below: it
     would clip the first row's tooltip, which sits close to the panel's
     own top edge. .row handles its own corner rounding on first/last
     instead of relying on the parent to clip square corners into shape. */
  .panel {{
    background: var(--surf); border: 1px solid var(--border); border-radius: 6px;
    box-shadow: var(--shadow);
  }}
  .row {{
    position: relative; padding: 1rem 1.25rem 1.1rem; border-top: 1px solid var(--border-soft);
    font-size: .92rem; transition: background .12s;
  }}
  .row:first-child {{ border-top: none; border-top-left-radius: 14px; border-top-right-radius: 14px; }}
  .row:last-child {{ border-bottom-left-radius: 14px; border-bottom-right-radius: 14px; }}
  .row:hover {{ background: var(--surf2); }}
  .row-top {{ display: flex; justify-content: space-between; align-items: center; gap: .8rem; margin-bottom: .65rem; }}
  .row-left {{ display: flex; align-items: center; gap: .7rem; flex-shrink: 0; }}
  .dot {{ position: relative; width: 8px; height: 8px; border-radius: 50%; flex-shrink: 0; }}
  .dot.up {{ background: var(--ok); box-shadow: 0 0 0 3px var(--ok-dim); }}
  .dot.up::after {{
    content: ""; position: absolute; inset: -3px; border-radius: 50%; border: 1px solid var(--ok);
    animation: pulse 2.2s ease-out infinite;
  }}
  .dot.down {{ background: var(--crit); box-shadow: 0 0 0 3px var(--crit-dim); }}
  .dot.autherr {{ background: var(--warn); box-shadow: 0 0 0 3px var(--warn-dim); }}
  @keyframes pulse {{
    0% {{ transform: scale(.6); opacity: .8; }}
    100% {{ transform: scale(2.1); opacity: 0; }}
  }}
  .host {{ font-family: ui-monospace, "SF Mono", Menlo, monospace; font-size: .88rem; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
  /* Now potentially "Operational · 5ms (RiV-meshBot server) · 650ms
     (GitHub Actions)" instead of just "Operational · 5ms" -- stack below
     the host name on narrow screens rather than squeezing both onto one
     row and truncating the host. */
  .status {{ font-weight: 600; font-variant-numeric: tabular-nums; font-size: .84rem; text-align: right; min-width: 0; }}
  @media (max-width: 480px) {{
    .row-top {{ flex-wrap: wrap; }}
    .status {{ flex-basis: 100%; font-size: .78rem; }}
  }}
  /* Live-ping freshness line under the confirmed status -- see the
     poll loop near the end of this file. First two designs (a second
     dot, then a text line restating up/down) both just duplicated the
     confirmed status above with no clear reason why -- confirmed
     confusing live 2026-09-09. This version only says something NEW:
     silent/empty until the first poll lands (no "belum ada data"
     alarm), a quiet freshness timestamp when the live check agrees
     with the confirmed status (the normal case), and only turns
     amber/visible-as-a-warning when the live check just disagrees
     with the confirmed status -- the one case that's actually useful
     to flag (an early signal, not yet confirmed through the debounce
     above). Falls back to empty again if the last push from GitHub
     Actions is older than LIVE_STALE_SECONDS. */
  /* Inline right after "Aktif" -- 2026-09-09, moved off its own line so
     the two ping sources sit side by side (local first, then GitHub
     Actions) instead of stacked. Its own " · " separator is set in the
     JS/Python that fill this in (not CSS margin), so an empty span (no
     live data yet) takes up no visual space at all. Only the mismatch
     warning (a full sentence, doesn't fit inline) drops to its own
     line below. */
  .live-status {{ font-size: .72rem; color: var(--faint); }}
  .live-status.live-mismatch {{
    display: block; margin-left: 0; margin-top: .3rem; color: var(--warn); font-weight: 600;
  }}
  .status.up {{ color: var(--ok); }}
  .status.down {{ color: var(--crit); }}
  .status.autherr {{ color: var(--warn); }}
  /* Ping values color-coded by source -- GitHub Actions' own confirmed
     check (accent) vs the real-time local check (ok/green) -- see
     .ping-legend in the footer for what each color means. */
  .ping {{ font-variant-numeric: tabular-nums; font-weight: 600; }}
  .ping-lxc {{ color: var(--ok); }}
  .ping-ci {{ color: var(--accent); }}
  .proto-line {{ display: flex; gap: 6px; flex-wrap: wrap; margin: 8px 0 8px 0; font-size: 12px; line-height: 1.4; }}
  .proto {{ white-space: nowrap; padding: 1px 8px; border-radius: 999px; border: 1px solid var(--border); color: var(--muted); background: var(--surf); }}
  .proto.p-up {{ color: var(--ok); border-color: var(--ok-dim); background: var(--ok-bg); }}
  .proto.p-warn {{ color: var(--warn); border-color: var(--warn-dim); background: var(--warn-bg); }}
  .sec-n {{ font-size: .72rem; font-weight: 500; color: var(--muted); margin-left: .4rem; }}
  .hist-link {{ font-size: 12px; margin: 6px 0 2px; }}
  .hist-link a {{ color: var(--accent); text-decoration: none; }}
  .mv-list {{ padding: 4px 16px 10px; font-size: 13px; line-height: 1.9; }}
  .mv {{ display: flex; gap: 8px; align-items: baseline; flex-wrap: wrap; }}
  .mv-old {{ color: var(--muted); }} .mv-arrow {{ color: var(--muted); }} .mv-new {{ font-weight: 600; }}
  .proto.p-down {{ color: var(--crit); border-color: var(--crit-dim); background: var(--crit-bg); }}
  /* Ticking freshness ("diperbarui X lalu") lives inline in the footer
     legend below, right next to what each color means -- 2026-09-09,
     moved off its own line at the top (confirmed cluttered/overlapping
     the nav links) and consolidated from a per-row repeat down to
     once, ticking every second client-side like #live-clock. */
  .ping-legend {{ display: flex; flex-wrap: wrap; justify-content: center; gap: .5rem 1.2rem; margin-bottom: .6rem; font-size: .74rem; color: var(--faint); }}
  .ping-legend span {{ display: inline-flex; flex-wrap: wrap; justify-content: center; align-items: center; gap: .35rem; }}
  .ping-legend i {{ width: 8px; height: 8px; border-radius: 50%; display: inline-block; }}
  .ping-legend .lg-lxc {{ background: var(--ok); }}
  .ping-legend .lg-ci {{ background: var(--accent); }}

  /* No overflow:hidden here -- that would also clip the tooltip
     pseudo-elements below, which sit above each .bar's own box and are
     positioned relative to it, not to .bars. Rounding is done on the
     first/last .bar directly instead, so the strip still reads as one
     rounded pill without needing to clip anything. */
  .bars {{ display: flex; gap: 3px; height: 34px; }}
  .bar {{ flex: 1 1 0; min-width: 0; position: relative; cursor: pointer; }}
  .bar:first-child {{ border-top-left-radius: 4px; border-bottom-left-radius: 4px; }}
  .bar:last-child {{ border-top-right-radius: 4px; border-bottom-right-radius: 4px; }}
  .bar.up {{ background: var(--ok); opacity: .9; }}
  .bar.warn {{ background: var(--warn); }}
  .bar.down {{ background: var(--crit); }}
  .bar.nodata {{ background: var(--border); }}
  .bar:hover, .bar.active {{ opacity: 1; transform: scaleY(1.06); }}

  /* 2026-08-22: replaced the old CSS-only ::after tooltip (a single line
     of text) with a JS-built popover card -- mirrors status.claude.com's
     "click a day, see a card with the incident type + duration" pattern,
     which a one-line tooltip can't express once a day has more than one
     kind of incident (e.g. both a real outage AND an auth rejection).
     Open-close logic lives in the <script> block below; this is just
     the card's visual shell.
     2026-09-09: was a position:fixed floating overlay anchored near
     the clicked bar -- went through three rounds of positioning bugs
     (arrow misalignment, stretch-to-fill-gap, anchored to the wrong
     edge) and still cut off content on some phones/viewports. Briefly
     rebuilt as a plain in-flow block (pushing the page down instead of
     overlapping), which fixed all of that, but read as visually
     disconnected from status.claude.com's own reference design -- its
     popover overlaps the rows below instead of pushing them, and is a
     narrower centered card rather than full row width. Landed here
     instead: position:absolute anchored to .row (not the viewport),
     so it moves with the page automatically (no scroll listener
     needed) and only ever needs repositioning relative to its own
     row's box, not the whole viewport -- a much smaller, safer surface
     than the original position:fixed version. */
  .daypop {{
    display: none; position: absolute; z-index: 5;
    width: min(320px, calc(100% - 1rem));
    background: var(--surf2); border: 1px solid var(--border); border-radius: 6px;
    box-shadow: var(--shadow); padding: 0;
    max-height: 360px; overflow-y: auto;
  }}
  .daypop.open {{ display: block; }}
  /* Pulled out of .daypop itself (rather than a ::before pseudo-
     element) for the same reason as the old floating version: overflow-
     y:auto on .daypop would clip a pseudo-element positioned outside
     its own box the moment the card is tall enough to scroll.
     Painted IN FRONT of .daypop (z-index above) and straddling its
     top border -- JS centers this box vertically ON that border line,
     so the diamond's own matching background covers just the small
     stretch of border directly beneath it, letting the border show
     normally everywhere else along the top edge instead of vanishing
     across its full width. */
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
  .daypop-close {{
    background: none; border: none; color: var(--muted); cursor: pointer; font-size: 1rem;
    line-height: 1; padding: .15rem; border-radius: 5px;
  }}
  .daypop-close:hover {{ color: var(--text); background: var(--border-soft); }}
  .daypop-row {{
    display: flex; align-items: center; gap: .5rem; padding: .5rem .6rem; border-radius: 8px;
    font-size: .82rem; margin-bottom: .4rem;
  }}
  .daypop-row:last-child {{ margin-bottom: 0; }}
  .daypop-row.down {{ background: var(--crit-bg); color: var(--crit); }}
  .daypop-row.autherr {{ background: var(--warn-bg); color: var(--warn); }}
  /* 2026-09-09: a clean day no longer gets the colored pill treatment
     the incident rows above use -- confirmed the green box + checkmark
     read as trying too hard for what is genuinely just "there was
     nothing here," where status.claude.com own reference simply
     states that in plain text on the card own normal background. */
  .daypop-empty {{ padding: .3rem .1rem .5rem; color: var(--muted); font-size: .84rem; }}
  .daypop-row-icon {{ flex-shrink: 0; }}
  .daypop-row-main {{ flex: 1; min-width: 0; }}
  .daypop-row-label {{ font-weight: 600; }}
  .daypop-row-time {{
    font-variant-numeric: tabular-nums; font-size: .74rem; opacity: .8; margin-top: .1rem;
  }}
  .daypop-row-dur {{ font-variant-numeric: tabular-nums; color: var(--text); font-weight: 600; flex-shrink: 0; }}
  .daypop-pct {{ color: var(--faint); font-size: .74rem; margin-top: .5rem; }}

  .bars-caption {{ display: flex; justify-content: space-between; align-items: center; color: var(--faint); font-size: .72rem; margin-top: 1.1rem; }}
  /* Per-row variant (status.claude.com's own "30 days ago —— 99.22%
     uptime —— Today" line, one under each service's bar strip) --
     tighter than the page-level .bars-caption since there's now one of
     these per broker, not just one at the very bottom. */
  .row-caption {{ margin-top: .5rem; font-size: .68rem; gap: .5rem; }}
  .caption-line {{ flex: 1; height: 1px; background: var(--border); min-width: 1.2rem; }}

  .note {{ color: var(--faint); font-size: .76rem; text-align: center; margin-top: 1.6rem; line-height: 1.5; max-width: 34rem; margin-left: auto; margin-right: auto; }}
  .uptime-link {{ text-align: center; margin: -1.2rem 0 1.8rem; font-size: .8rem; }}
  .uptime-link.full-history-link {{ margin: 1.1rem 0 0; }}
  .uptime-link a {{ color: var(--accent); text-decoration: none; }}
  .uptime-link a:hover {{ text-decoration: underline; }}

  .section-title {{ font-size: .95rem; font-weight: 650; margin: 2rem 0 .8rem; letter-spacing: -.1px; }}

  .site-row {{ display: flex; align-items: center; justify-content: space-between; gap: .8rem; padding: .8rem 1.1rem; text-decoration: none; color: var(--text); border-bottom: 1px solid var(--border-soft); }}
  .site-row:last-child {{ border-bottom: none; }}
  .site-row:hover {{ background: var(--surf2); }}
  .site-main {{ display: flex; flex-direction: column; min-width: 0; }}
  .site-name {{ font-weight: 600; font-size: .9rem; }}
  .site-desc {{ color: var(--faint); font-size: .76rem; margin-top: .1rem; }}
  .site-host {{ color: var(--accent); font-size: .78rem; font-family: ui-monospace, "SF Mono", Menlo, monospace; flex-shrink: 0; }}
  @media (max-width: 640px) {{
    .site-row {{ flex-direction: column; align-items: flex-start; gap: .5rem; }}
    .site-main {{ width: 100%; }}
    .site-desc {{ font-size: .78rem; line-height: 1.4; margin-top: .2rem; }}
    .site-host {{ display: inline-flex; align-items: center; gap: .3rem; padding: .28rem .7rem; border-radius: 99px; background: var(--surf2); box-shadow: inset 0 0 0 1px var(--border-soft); font-size: .76rem; max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
  }}
  .incident-log {{
    background: var(--surf); border: 1px solid var(--border); border-radius: 6px;
    box-shadow: var(--shadow); overflow: hidden;
  }}
  .incident-day {{ border-bottom: 1px solid var(--border-soft); }}
  .incident-day:last-child {{ border-bottom: none; }}
  .incident-day[open] > .incident-summary .incident-chevron {{ transform: rotate(90deg); }}
  /* Plain line for a clean day -- no <details>, so no chevron/click
     affordance/hover state; same padding as .incident-summary so it
     lines up with the expandable rows above/below it. */
  .incident-day-empty {{
    display: flex; align-items: center; justify-content: space-between;
    padding: .9rem 1.1rem; color: var(--faint);
  }}
  .incident-day-empty .incident-date {{ color: var(--faint); font-weight: 600; }}
  .incident-day-empty .incident-count {{ font-size: .76rem; }}
  .incident-summary {{
    display: flex; align-items: center; gap: .55rem; padding: .9rem 1.1rem;
    cursor: pointer; list-style: none; user-select: none;
  }}
  .incident-summary::-webkit-details-marker {{ display: none; }}
  .incident-summary:hover {{ background: var(--border-soft); }}
  .incident-chevron {{ color: var(--faint); font-size: .7rem; transition: transform .12s; flex-shrink: 0; }}
  .incident-date {{ font-weight: 600; font-size: .82rem; }}
  .incident-count {{ color: var(--faint); font-size: .76rem; margin-left: auto; }}
  .incident-rows {{ padding: 0 1.1rem 1rem; }}
  .incident-host-group {{ border-top: 1px solid var(--border-soft); padding-top: .55rem; margin-top: .55rem; }}
  .incident-host-group:first-child {{ border-top: none; padding-top: 0; margin-top: 0; }}
  .incident-host-header {{ display: flex; align-items: baseline; gap: .5rem; margin-bottom: .1rem; }}
  .incident-host-count {{ color: var(--faint); font-size: .68rem; margin-left: auto; }}
  .incident-row {{
    display: flex; align-items: baseline; gap: .5rem; font-size: .78rem;
    padding: .4rem 0 .4rem 1.3rem; flex-wrap: wrap;
    border-bottom: 1px solid var(--border-soft);
  }}
  .incident-row:last-child {{ border-bottom: none; }}
  .incident-icon {{ flex-shrink: 0; font-size: .7rem; }}
  .incident-icon.down {{ color: var(--crit); }}
  .incident-icon.autherr {{ color: var(--warn); }}
  .incident-host {{ font-family: ui-monospace, "SF Mono", Menlo, monospace; color: var(--muted); font-weight: 650; font-size: .76rem; flex-shrink: 0; }}
  .incident-label {{ font-weight: 600; }}
  .incident-time {{ color: var(--faint); font-variant-numeric: tabular-nums; margin-left: auto; }}

  footer {{ color: var(--faint); font-size: .78rem; text-align: center; margin-top: .8rem; }}
  .powered {{ display: flex; align-items: center; justify-content: center; gap: .5rem; color: var(--faint); font-size: .76rem; margin: .8rem 0 1.4rem; }}
  .powered img {{ border-radius: 10px; display: block; }}
  footer a {{ color: var(--muted); text-decoration: none; border-bottom: 1px solid var(--border); }}
  footer a:hover {{ color: var(--text); border-color: var(--muted); }}
</style>
<script data-goatcounter="https://richardvsw.goatcounter.com/count"
        async src="//gc.zgo.at/count.js"></script>
</head>
<body>
  <div class="banner {banner_class}" id="main-banner"><span class="banner-icon">{banner_icon}</span><span id="main-banner-text">{banner_text}</span></div>
  <div class="cluster-line" id="cluster-line"></div>
  {maintenance_banner_html}
  <div class="wrap">
    <div class="titlebar">
      <a href="https://meshnode.id/wp-content/uploads/2026/06/meshnodeid.png" target="_blank" rel="noopener"><img class="glyph" src="https://meshnode.id/wp-content/uploads/2026/06/meshnodeid.png" alt="meshnode.id"></a>
      <h1>MQTT Status</h1>
      <span class="live-clock" id="live-clock" title="Waktu sekarang (WIB)"></span>
    </div>
    <div class="sub"><b id="up-count">{up_count}/{total}</b> broker aktif</div>
    <div class="uptime-link"><a href="uptime.html">Lihat riwayat uptime lengkap →</a> · <a href="lama.html">Status server lama →</a> · <a href="bot-status.html">Status bot →</a></div>
    <h2 class="section-title cluster-head">Core <span class="sec-n">{len(core_rows)} server</span></h2>
    <div class="panel">{"".join(core_rows)}</div>
    <h2 class="section-title">Replikan <span class="sec-n">{len(repl_rows)} server</span></h2>
    <div class="panel">{"".join(repl_rows)}</div>
    <h2 class="section-title">Alamat Bersama</h2>
    <div class="panel">{alias_row}</div>
    {sites_html}
    <h2 class="section-title">Riwayat Insiden</h2>
    <div class="incident-log">{_incident_log_html()}</div>
    <div class="uptime-link full-history-link"><a href="incidents.html">Lihat riwayat insiden lengkap (3 bulan) →</a></div>
    <footer>
      <div class="ping-legend">
        <span><i class="lg-lxc"></i>Ping lokal (Cikarang) • <span id="local-ping-summary">memuat...</span></span>
        <span><i class="lg-ci"></i>Ping GitHub Actions{f" ({actions_city})" if actions_city else ""} • <span id="actions-ping-summary">memuat...</span></span>
      </div>
      Commit {commit_sha} · Diperbarui {updated_str} · <a href="https://github.com/richardvsw/mqtt-status">Sumber di GitHub</a>
    </footer>
    <div class="powered">Powered by <img src="assets/powered-by.jpg" alt="Meshtastic Indonesia" title="Meshtastic Indonesia" width="40" height="40"></div>
  </div>
  <div class="daypop-caret" id="daypop-caret"></div>
  <div class="daypop" id="daypop">
    <div class="daypop-head">
      <span class="daypop-date" id="daypop-date"></span>
      <button class="daypop-close" id="daypop-close" aria-label="Tutup">✕</button>
    </div>
    <div id="daypop-body"></div>
  </div>
  <script>
    // Click-to-open day popover -- same interaction status.claude.com
    // uses (click a day cell, get a card with incident type + duration),
    // chosen over the old CSS ::after tooltip because a day can have more
    // than one kind of incident (a real Down AND a separate Auth Ditolak
    // period) that a single tooltip line can't represent cleanly.
    var pop = document.getElementById("daypop");
    var popCaret = document.getElementById("daypop-caret");
    var popDate = document.getElementById("daypop-date");
    var popBody = document.getElementById("daypop-body");
    var popClose = document.getElementById("daypop-close");
    var activeBar = null;

    function closePop() {{
      pop.classList.remove("open");
      popCaret.classList.remove("open");
      if (activeBar) activeBar.classList.remove("active");
      activeBar = null;
    }}

    function rowHtml(kind, label, seconds, startClock, endClock) {{
      var icon = kind === "down" ? "\u2715" : (kind === "autherr" ? "\u26A0" : "\u2713");
      var mins = Math.round(seconds / 60);
      var dur;
      if (seconds < 30) {{
        dur = "sesaat";
      }} else if (mins < 60) {{
        dur = mins + " menit";
      }} else {{
        var h = Math.floor(mins / 60), m = mins % 60;
        dur = m === 0 ? (h + " jam") : (h + " jam " + m + " menit");
      }}
      var timeRange = (startClock && endClock)
        ? '<div class="daypop-row-time">' + startClock + '\u2013' + endClock + ' WIB</div>' : '';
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
        if (status === "nodata") return;  // nothing to show yet for that day

        bar.classList.add("active");
        activeBar = bar;
        popDate.textContent = bar.dataset.date;

        var incidents = [];
        try {{ incidents = JSON.parse(bar.dataset.incidents || "[]"); }}
        catch (err) {{ incidents = []; }}

        var body = "";
        if (incidents.length === 0) {{
          // 2026-09-09: plain neutral text instead of a green
          // checkmark pill -- also fixes the 2026-08-22 case this used
          // to special-case (mqtt5's very first check failing, 0% that
          // day, but not yet a CONFIRMED outage so REAL_INCIDENTS had
          // nothing to show): "no downtime recorded" is accurate either
          // way without needing to imply "healthy," so the color-match
          // workaround that fix required isn't needed anymore either.
          body = '<div class="daypop-empty">Tidak ada downtime tercatat pada hari ini.</div>';
        }} else {{
          incidents.forEach(function (inc) {{
            body += rowHtml(inc.kind, inc.label, inc.seconds, inc.start_clock, inc.end_clock);
          }});
        }}
        if (bar.dataset.pct) {{
          var pctLabel = bar.dataset.today === "1"
            ? 'Aktif ' + bar.dataset.pct + '% dari waktu berjalan hari ini'
            : 'Aktif ' + bar.dataset.pct + '%';
          body += '<div class="daypop-pct">' + pctLabel + '</div>';
        }}
        popBody.innerHTML = body;

        // 2026-09-09: moves the single shared popover element into
        // THIS bar's own .row, right after its bars strip, instead of
        // floating it as a position:fixed overlay near the bar -- see
        // .daypop's own CSS comment for why (three rounds of
        // positioning bugs). Plain in-flow content needs no viewport
        // math and can't get cut off by an edge it was never told
        // about; scrollIntoView just makes sure the newly-opened card
        // is actually visible after the page reflows under it.
        var row = bar.closest(".row");
        row.appendChild(popCaret);
        row.appendChild(pop);
        popCaret.classList.add("open");
        pop.classList.add("open");
        // .daypop/.daypop-caret are position:absolute against .row
        // (position:relative) -- coordinates only ever need to be
        // relative to THIS row's own box, not the viewport, so this
        // never needs a resize/scroll listener the way the old
        // position:fixed version did: the row itself moves with the
        // page, and the popover moves with its row for free.
        var barRect = bar.getBoundingClientRect();
        var rowRect = row.getBoundingClientRect();
        var barsRect = bar.closest(".bars").getBoundingClientRect();
        // The caret sits IN FRONT of (z-index above) the card and
        // straddles its top edge, half tucked behind it -- see
        // .daypop-caret's own CSS comment. popTop leaves enough room
        // above for the caret's own tip (which renders ~8.5px above
        // its 12px box due to the 45deg rotation); caretTop then just
        // centers that box vertically ON popTop.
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
    document.addEventListener("click", function (e) {{
      if (pop.classList.contains("open") && !pop.contains(e.target)) closePop();
    }});

    // 2026-08-22: live-ticking clock -- WIB is a fixed UTC+7 offset
    // (no DST, no historical changes to account for), so computing it
    // by hand from the visitor's own UTC clock is simpler and more
    // portable than fighting Intl.DateTimeFormat timezone-name
    // support across older mobile browsers. Ticks independently of
    // the page's own 60s data refresh -- this is just wall-clock
    // time, not tied to when the data was last checked.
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
  <script>
    // Best-effort LIVE layer -- separate from and never overrides the
    // confirmed status text above (that one only ever comes from this
    // page's own git-committed record, deliberately debounced against
    // false-positive blips). Polls a small endpoint on the homelab box
    // for faster-than-10-min pings checked directly there (see
    // public_site.py's broker-status self-check loop).
    //
    // 2026-09-09: the "diperbarui X lalu" freshness line used to repeat
    // on all 6 rows -- confirmed redundant, since it's the same two
    // clocks (this page's own generation time, and the local loop's
    // last check) six times over. Now shown ONCE, ticking every second
    // like #live-clock, inline in the footer legend
    // (#actions-ping-summary/#local-ping-summary) -- a separate block
    // near the top was tried first and confirmed to overlap/clutter the
    // nav links, so it moved down next to the legend it already
    // explains. Each row's own inline .live-status span is now reserved
    // for two things: the local ping ms sitting right next to the
    // confirmed "Aktif · Xms" (side by side, not stacked), and an amber
    // warning (its own line, doesn't fit inline) when that broker's
    // live check disagrees with its confirmed status.
    (function () {{
      var LIVE_URL = "https://meshbot.rivi.my.id/api/public/broker-status";
      var POLL_MS = 20000;
      var LIVE_STALE_SECONDS = 150; // ~25s check interval + slack; older than this = fall back to the cron copy
      var PAGE_GENERATED_AT = {int(now)};
      var REASON_LABEL = {{
        dns_error: "DNS gagal resolve", refused: "Koneksi ditolak",
        timeout: "Timeout", mqtt_rejected: "Ditolak broker", tls_error: "Sertifikat TLS bermasalah", tls_name: "Sertifikat untuk nama lain", down: "Down"
      }};

      var localCheckedAt = null;
      var localHasData = false;

      function fmtAge(seconds) {{
        seconds = Math.max(0, Math.round(seconds));
        if (seconds < 60) return seconds + "dtk lalu";
        var minutes = Math.round(seconds / 60);
        if (minutes < 60) return minutes + "m lalu";
        var hours = Math.floor(minutes / 60);
        return hours + "j " + (minutes % 60) + "m lalu";
      }}

      function tickSummaries() {{
        var actionsEl = document.getElementById("actions-ping-summary");
        if (actionsEl) {{
          actionsEl.textContent = "diperbarui " + fmtAge(Date.now() / 1000 - PAGE_GENERATED_AT);
        }}
        var localEl = document.getElementById("local-ping-summary");
        if (localEl) {{
          localEl.textContent = localHasData
            ? "diperbarui " + fmtAge(Date.now() / 1000 - localCheckedAt)
            : "server tidak terjangkau";
        }}
      }}

      var MONTHS = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"];
      function fmtDate(ts) {{ var d = new Date(ts * 1000 + 7 * 3600 * 1000); return d.getUTCDate() + " " + MONTHS[d.getUTCMonth()] + " " + d.getUTCFullYear(); }}
      function chip(name, r) {{
        if (!r) return "";
        var exp = r.expires, why;
        if (r.status === "up") {{
          var cls = "p-up", extra = "", lat = r.latency_ms != null ? " " + r.latency_ms + "ms" : "";
          if (exp) {{
            var days = (exp - Date.now() / 1000) / 86400;
            if (days < 14) {{ cls = "p-warn"; extra = " \u00b7 sisa " + Math.floor(days) + " hari"; }}
          }}
          return '<span class="proto ' + cls + '">' + name + lat + extra + '</span>';
        }}
        if (r.status === "auth_error") return '<span class="proto p-down">' + name + ' \u2717 Autentikasi</span>';
        why = REASON_LABEL[r.reason] || "Down";
        if (r.reason === "tls_name") return '<span class="proto p-warn">' + name + ' \u26a0 ' + why + '</span>';
        if (r.reason === "tls_error" && exp) why = exp < Date.now() / 1000 ? "Sertifikat kedaluwarsa" : "Sertifikat bermasalah";
        return '<span class="proto p-down">' + name + ' \u2717 ' + why + '</span>';
      }}

      var ORIG = null; // snapshot of the cron-rendered page, restored if the live feed goes away

      function snapshot() {{
        if (ORIG) return;
        var banner = document.getElementById("main-banner");
        ORIG = {{
          bannerCls: banner.className,
          bannerIcon: banner.querySelector(".banner-icon").textContent,
          bannerText: document.getElementById("main-banner-text").innerHTML,
          count: document.getElementById("up-count").textContent
        }};
        document.querySelectorAll(".proto-line").forEach(function (pl) {{ pl.dataset.origHtml = pl.innerHTML; }});
        document.querySelectorAll(".live-status").forEach(function (el) {{
          var st = el.parentNode, row = st.closest(".row");
          st.dataset.origHtml = st.innerHTML;
          st.dataset.origCls = st.className;
          st.dataset.origLabel = st.firstChild ? st.firstChild.textContent : "";
          var dot = row && row.querySelector(".dot");
          if (dot) dot.dataset.origCls = dot.className;
        }});
      }}

      function restore() {{
        if (!ORIG) return;
        document.querySelectorAll(".proto-line").forEach(function (pl) {{ if (pl.dataset.origHtml != null) pl.innerHTML = pl.dataset.origHtml; }});
        document.querySelectorAll(".live-status").forEach(function (el) {{
          var st = el.parentNode, row = st.closest(".row");
          if (st.dataset.origHtml != null) {{ st.innerHTML = st.dataset.origHtml; st.className = st.dataset.origCls; }}
          var dot = row && row.querySelector(".dot");
          if (dot && dot.dataset.origCls) dot.className = dot.dataset.origCls;
        }});
        var banner = document.getElementById("main-banner");
        banner.className = ORIG.bannerCls;
        banner.querySelector(".banner-icon").textContent = ORIG.bannerIcon;
        document.getElementById("main-banner-text").innerHTML = ORIG.bannerText;
        document.getElementById("up-count").textContent = ORIG.count;
      }}

      function clearAll() {{
        localHasData = false;
        restore();
        document.querySelectorAll(".live-status").forEach(function (el) {{
          if (el.dataset.confirmed != null) {{ el.className = "live-status"; }}
        }});
      }}

      // 2026-12-17: the server's live check is the primary source now;
      // the GitHub Actions copy rendered into this page is the fallback
      // (used whenever the live feed is stale or unreachable).
      function applyLive(data, age) {{
        snapshot();
        var cluster = document.querySelectorAll('[data-live-host][data-role="core"], [data-live-host][data-role="replicant"]');
        var downNames = [], authNames = [], upN = 0;
        cluster.forEach(function (el) {{
          var host = el.dataset.liveHost;
          var b = (data.brokers || {{}})[host];
          var st = el.parentNode, row = st.closest(".row"), dot = row.querySelector(".dot");
          if (!b) {{
            // no live info for this host: keep the cron result
            if (st.dataset.origHtml != null) {{ st.innerHTML = st.dataset.origHtml; st.className = st.dataset.origCls; }}
            if (dot && dot.dataset.origCls) dot.className = dot.dataset.origCls;
            if (st.dataset.origCls && st.dataset.origCls.indexOf("up") > -1) upN++;
            return;
          }}
          var pl = row.querySelector(".proto-line");
          if (pl && (b.plain || b.tls)) {{
            var tlsR = (b.tls && b.tls.reason === "tls_name" && host !== "{ALIAS_HOST}") ? null : b.tls;
            pl.innerHTML = chip("Plain", b.plain) + chip("TLS", tlsR);
          }}
          var cls, label;
          if (b.status === "up") {{ cls = "up"; label = "Aktif"; upN++; }}
          else if (b.status === "auth_error") {{ cls = "autherr"; label = "Autentikasi Ditolak"; authNames.push(host); }}
          else {{ cls = "down"; label = REASON_LABEL[b.reason] || "Down"; downNames.push(host); }}
          var origCls = (st.dataset.origCls || "").replace("status", "").trim();
          if (cls !== "up" && origCls === cls && st.dataset.origLabel) label = st.dataset.origLabel; // keeps the cron "· 1j 53m" duration
          var ping = (cls === "up" && b.latency_ms != null) ? ' · <span class="ping ping-lxc">' + b.latency_ms + 'ms</span>' : "";
          st.className = "status " + cls;
          st.innerHTML = label + '<span class="live-status" data-live-host="' + host + '" data-confirmed="' + cls + '">' + ping + '</span>';
          if (dot) dot.className = "dot " + cls;
        }});
        var total = cluster.length;
        document.getElementById("up-count").textContent = upN + "/" + total;
        var banner = document.getElementById("main-banner");
        var icon = banner.querySelector(".banner-icon"), text = document.getElementById("main-banner-text");
        if (upN === total) {{ banner.className = "banner ok"; icon.textContent = "\u2713"; text.textContent = "Semua Broker Beroperasi Normal"; }}
        else if (upN === 0 && authNames.length === total) {{ banner.className = "banner crit"; icon.textContent = "\u2715"; text.textContent = "Semua Broker Menolak Autentikasi"; }}
        else if (upN === 0) {{ banner.className = "banner crit"; icon.textContent = "\u2715"; text.textContent = "Semua Broker Down"; }}
        else {{
          var parts = [];
          if (downNames.length) parts.push(downNames.join(", ") + " Down");
          if (authNames.length) parts.push(authNames.join(", ") + " Autentikasi Ditolak");
          banner.className = "banner warn"; icon.textContent = "!"; text.textContent = "Gangguan Sebagian \u2014 " + parts.join(", ");
        }}
      }}

      function poll() {{
        fetch(LIVE_URL, {{ cache: "no-store" }})
          .then(function (r) {{ return r.ok ? r.json() : Promise.reject(r.status); }})
          .then(function (data) {{
            var age = data.checked_at ? (Date.now() / 1000 - data.checked_at) : Infinity;
            if (age > LIVE_STALE_SECONDS) {{ clearAll(); return; }}
            localCheckedAt = data.checked_at;
            localHasData = true;
            applyLive(data, age);
          }})
          .catch(clearAll);
      }}

      tickSummaries();
      setInterval(tickSummaries, 1000);

      var CLUSTER_URL = "https://meshbot.rivi.my.id/api/public/emqx-health";
      function pollCluster() {{
        var el = document.getElementById("cluster-line");
        if (!el) return;
        fetch(CLUSTER_URL, {{ cache: "no-store" }})
          .then(function (r) {{ return r.ok ? r.json() : Promise.reject(r.status); }})
          .then(function (d) {{
            var age = d.checked_at ? (Date.now() / 1000 - d.checked_at) : Infinity;
            if (age > 180 || d.nodes_running == null) {{ el.className = "cluster-line"; return; }}
            var bad = (d.nodes_not_running || []).map(function (n) {{ return String(n.node).replace(/^emqx@/, "").replace(".meshnode.my.id", ""); }});
            var txt = "Anggota cluster: <b>" + d.nodes_running + "/" + d.nodes_expected + "</b>";
            if (bad.length) txt += ' \u00b7 <span class="cl-bad">' + bad.join(", ") + " keluar dari cluster</span>";
            else txt += " \u00b7 semua node tergabung";
            if (d.sessions != null) txt += " \u00b7 " + d.sessions + " sesi";
            txt += " \u00b7 " + fmtAge(age);
            el.innerHTML = txt;
            el.className = "cluster-line show";
          }})
          .catch(function () {{ el.className = "cluster-line"; }});
      }}
      pollCluster();
      setInterval(pollCluster, 30000);

      poll();
      setInterval(poll, POLL_MS);
    }})();
  </script>
<script type="module" src="assets/bg3d.js?v=4"></script>
<script type="module" src="assets/status3d.js?v=18"></script>
</body>
</html>
'''

with open(OUT_PATH, "w") as f:
    f.write(html)
print(f"wrote {OUT_PATH} ({up_count}/{total} brokers up)")


# 2026-12-19: archive page for the old meshnode.id names. They are NOT checked or
# logged any more; this only draws their stored history (last 30 days) and an
# animation of the old topology (the shared address plus mqtt1-8).
LEGACY_OLD_NODES = [h for h in LEGACY_BROKERS if h != "mqtt.meshnode.id"]
LEGACY_HUB = "mqtt.meshnode.id"
_legacy_since = _html.escape(str(CONFIG.get("legacy_since") or "19 Des 2026"))
def _legacy_row(host, role=""):
    up = host_uptime_pct(host)
    ul = f"{up:.2f} % uptime" if up is not None else "belum ada data"
    return f"""
        <div class="row">
          <div class="row-top">
            <div class="row-left"><span class="dot archive"></span><span class="host">{host}</span></div>
            <div class="status archive">Arsip<span class="live-status" data-live-host="{host}" data-role="{role}" data-confirmed="archive"></span></div>
          </div>
          <div class="bars">{day_bar_html(host)}</div>
          <div class="bars-caption row-caption">
            <span>{HISTORY_DAYS} hari lalu</span>
            <span class="caption-line"></span>
            <span>{ul}</span>
            <span class="caption-line"></span>
            <span>Dipantau sampai {_legacy_since}</span>
          </div>
          <div class="hist-link"><a href="uptime.html#{host}">Riwayat lengkap {host} →</a></div>
        </div>"""
_head = html[:html.index("<body>")].replace("<title>MQTT Status</title>", "<title>Server Lama — MQTT Status</title>")
_head = _head.replace("</style>", "  .dot.archive {{ background: var(--faint); box-shadow: none; }}\n  .status.archive {{ color: var(--muted); }}\n</style>", 1) if "{{" not in _head else _head.replace("</style>", "  .dot.archive { background: var(--faint); box-shadow: none; }\n  .status.archive { color: var(--muted); }\n</style>", 1)
lama_html = _head + f"""<body>
  <div class="banner info" id="main-banner"><span class="banner-icon">\u2139</span><span id="main-banner-text">Arsip: server lama (meshnode.id) tidak dipantau lagi sejak {_legacy_since}. Yang tampil adalah catatan terakhir.</span></div>
  <div class="wrap">
    <div class="titlebar">
      <a href="https://meshnode.id/wp-content/uploads/2026/06/meshnodeid.png" target="_blank" rel="noopener"><img class="glyph" src="https://meshnode.id/wp-content/uploads/2026/06/meshnodeid.png" alt="meshnode.id"></a>
      <h1>Server Lama</h1>
    </div>
    <div class="sub"><b>{len(LEGACY_OLD_NODES)}</b> server · tidak dipantau lagi</div>
    <div class="uptime-link"><a href="index.html">← Status terkini</a> · <a href="uptime.html#{LEGACY_OLD_NODES[0] if LEGACY_OLD_NODES else ''}">Riwayat uptime →</a></div>
    <h2 class="section-title cluster-head">Server</h2>
    <div class="panel">{"".join(_legacy_row(h) for h in LEGACY_OLD_NODES)}</div>
    <h2 class="section-title">Alamat Bersama (lama)</h2>
    <div class="panel">{_legacy_row(LEGACY_HUB, "")}</div>
    <footer>Commit {commit_sha} · Diperbarui {updated_str} · <a href="https://github.com/richardvsw/mqtt-status">Sumber di GitHub</a></footer>
    <div class="powered">Powered by <img src="assets/powered-by.jpg" alt="Meshtastic Indonesia" title="Meshtastic Indonesia" width="40" height="40"></div>
  </div>
<script type="module" src="assets/bg3d.js?v=4"></script>
<script type="module" src="assets/old3d.js?v=1"></script>
</body>
</html>
"""
if LEGACY_BROKERS:
    with open("lama.html", "w") as f:
        f.write(lama_html)
    print("wrote lama.html")

# 2026-08-22: everything from here on (uptime.html) reads a MERGED
# history that also includes mesh_bot/meshtasticd/lxc-monitor, written
# by check_bot_status.py (same repo, same LXC run) -- reassigning the
# `history` name rather than threading a second dict through every
# function below, since day_bar_html/host_uptime_pct for index.html's
# own rows have ALL already run and finished by this point.
_bot_history = {}
if os.path.isdir("bot_history"):
    for _fname in sorted(os.listdir("bot_history")):
        if _fname.endswith(".json"):
            _bot_history.update(load_json(os.path.join("bot_history", _fname), {}))
_merged_history = {d: dict(hosts) for d, hosts in history.items()}
for _d, _entities in _bot_history.items():
    _merged_history.setdefault(_d, {}).update(_entities)

# 2026-08-22: was 3 separate dropdown entries (mesh_bot, meshtasticd,
# lxc-monitor) -- collapsed into one "Bot & Server" combined entry so
# the dropdown reads as MQTT brokers + one bot row, not 6+3=9 items
# where 3 of them are really facets of the same thing. The 3 underlying
# per-service rows/history are completely untouched -- bot-status.html
# still shows them individually; this combined slot is synthesized
# ADDITIONALLY, summed across all 3 services' up/total for that day, so
# a day where any one service degraded shows as partially degraded here
# rather than needing its own separate row.
BOT_COMBINED_KEY = "bot-combined"
BOT_COMBINED_LABEL = "Bot & Server (RiV-meshBot)"
for _d, _entities in _bot_history.items():
    _up_sum = sum(e.get("up", 0) for e in _entities.values())
    _total_sum = sum(e.get("total", 0) for e in _entities.values())
    if _total_sum:
        _merged_history.setdefault(_d, {})[BOT_COMBINED_KEY] = {
            "up": _up_sum, "total": _total_sum, "down": _total_sum - _up_sum,
        }
# Overall MQTT performance: every broker's day summed into one entry, so
# the dropdown can show how the whole service did, not just one broker.
MQTT_OVERALL_KEY = "mqtt-overall"
MQTT_OVERALL_LABEL = "Keseluruhan MQTT (semua broker)"
for _d, _hosts in _merged_history.items():
    _up_sum = sum(_hosts[b].get("up", 0) for b in CLUSTER_BROKERS if b in _hosts)
    _total_sum = sum(_hosts[b].get("total", 0) for b in CLUSTER_BROKERS if b in _hosts)
    if _total_sum:
        _hosts[MQTT_OVERALL_KEY] = {"up": _up_sum, "total": _total_sum, "down": _total_sum - _up_sum}
history = _merged_history


# ── Historical uptime calendar page (uptime.html) ──────────────────────────
# Mirrors status.claude.com's own /uptime page (confirmed live against the
# real site, 2026-08-22): ONE broker's calendar visible at a time (picked
# via dropdown, not all six stacked), a 3-month sliding window with
# prev/next arrows, and clicking a day opens the SAME incident popover the
# main page already uses (reuses _clip_incidents_to_day -- real clock
# start/end per incident, not just a color) rather than a plain tooltip.
import calendar as _calendar_mod
import html as _html_mod

_today_str_cal = datetime.fromtimestamp(now, WIB).strftime("%Y-%m-%d")


def _combined_bot_incidents(d):
    out = []
    for _svc in BOT_ENTITIES:
        for inc in _clip_incidents_to_day(_svc, d):
            inc = dict(inc)
            inc["label"] = f"{BOT_ENTITY_LABEL[_svc]} Down"
            out.append(inc)
    out.sort(key=lambda x: x["start_clock"])
    return out


def _combined_mqtt_incidents(d):
    out = []
    for _b in CLUSTER_BROKERS:
        for inc in _clip_incidents_to_day(_b, d):
            inc = dict(inc)
            inc["label"] = f"{_b}: {inc['label']}"
            out.append(inc)
    out.sort(key=lambda x: x["start_clock"])
    return out


def _cal_day_cell(host, d):
    slot = history.get(d, {}).get(host)
    if not slot or slot.get("total", 0) == 0:
        return f'<div class="cal-day nodata" data-date="{d}" data-status="nodata"></div>'
    total = slot["total"]
    pct = slot["up"] / total * 100
    # cls kept for data-status (drives the popover's no-incident-data
    # fallback icon/label -- see the click handler's noDataStyle map) --
    # the VISIBLE color comes from the gradient below, not this bucket.
    if host == BOT_COMBINED_KEY:
        incidents = _combined_bot_incidents(d)
    elif host == MQTT_OVERALL_KEY:
        incidents = _combined_mqtt_incidents(d)
    else:
        incidents = _clip_incidents_to_day(host, d)
    if incidents:
        cls = "up" if pct >= 99.5 else ("warn" if pct >= 90 else "down")
        color = _severity_color(pct)
    else:
        cls = "up"
        color = _severity_color(100.0)
    incidents_attr = _html_mod.escape(json.dumps(incidents), quote=True)
    is_today = "1" if d == _today_str_cal else "0"
    return (
        f'<div class="cal-day" style="background:{color}" data-date="{d}" data-status="{cls}" '
        f'data-pct="{pct:.0f}" data-today="{is_today}" data-incidents="{incidents_attr}"></div>'
    )


def _month_uptime_pct(host, year, month):
    up_sum, total_sum = 0, 0
    _, days_in_month = _calendar_mod.monthrange(year, month)
    for day in range(1, days_in_month + 1):
        slot = history.get(f"{year:04d}-{month:02d}-{day:02d}", {}).get(host)
        if slot:
            up_sum += slot.get("up", 0)
            total_sum += slot.get("total", 0)
    return (up_sum / total_sum * 100) if total_sum else None


def _months_with_data(host, max_months=13):
    """(year, month) tuples ascending, from the earliest month this host
    has ANY recorded data through the current month -- capped at
    max_months so a broker never accumulates an unbounded month list."""
    host_days = sorted(d for d, hosts in history.items() if host in hosts)
    if not host_days:
        return []
    start_y, start_m = (int(x) for x in host_days[0].split("-")[:2])
    end_dt = datetime.fromtimestamp(now, WIB)
    months = []
    y, m = start_y, start_m
    while (y, m) <= (end_dt.year, end_dt.month):
        months.append((y, m))
        m += 1
        if m > 12:
            m = 1
            y += 1
    return months[-max_months:]


def _month_block_html(host, year, month):
    first_weekday, days_in_month = _calendar_mod.monthrange(year, month)
    cell_parts = ['<div class="cal-day empty"></div>'] * first_weekday
    for day in range(1, days_in_month + 1):
        d = f"{year:04d}-{month:02d}-{day:02d}"
        if d > _today_str_cal:
            break  # don't render future days at all, not even as nodata
        cell_parts.append(_cal_day_cell(host, d))
    cells_html = "".join(cell_parts)
    pct = _month_uptime_pct(host, year, month)
    pct_label = f"{pct:.2f}%" if pct is not None else "-"
    month_name = _ID_MONTHS_FULL[month]
    return (
        f'\n      <div class="cal-month" data-ym="{year:04d}-{month:02d}" data-label="{month_name} {year}">\n'
        f'        <div class="cal-month-head"><span>{month_name} {year}</span><span class="cal-month-pct">{pct_label}</span></div>\n'
        f'        <div class="cal-grid">{cells_html}</div>\n'
        '      </div>'
    )


def _broker_section_html(host, is_first):
    months = _months_with_data(host)
    display = "" if is_first else "display:none"
    if not months:
        return f'<div class="cal-broker" data-host="{host}" style="{display}"><p class="note">Belum ada data.</p></div>'
    blocks = "".join(_month_block_html(host, y, m) for y, m in months)
    return f'<div class="cal-broker" data-host="{host}" style="{display}">{blocks}</div>'


_upd_dt2, _upd_abbr2, _ = _id_strftime_dmy(now, WIB)
uptime_updated_str = _upd_dt2.strftime(f"%d {_upd_abbr2} %Y, %H:%M:%S WIB")
_UPTIME_HOSTS = [MQTT_OVERALL_KEY] + ALL_HOSTS + [BOT_COMBINED_KEY]
_UPTIME_LABELS = {h: h for h in ALL_HOSTS}
_UPTIME_LABELS[MQTT_OVERALL_KEY] = MQTT_OVERALL_LABEL
_UPTIME_LABELS[BOT_COMBINED_KEY] = BOT_COMBINED_LABEL
_broker_sections = "".join(_broker_section_html(h, h == _UPTIME_HOSTS[0]) for h in _UPTIME_HOSTS)
_broker_options = "".join(f'<option value="{h}">{_UPTIME_LABELS[h]}</option>' for h in _UPTIME_HOSTS if h not in LEGACY_BROKERS)
if LEGACY_BROKERS:  # 2026-12-19: the old names' own history, kept reachable under a separate group
    _broker_options += '<optgroup label="Server lama (nama lama)">' + "".join(
        f'<option value="{h}">{_UPTIME_LABELS[h]}</option>' for h in LEGACY_BROKERS) + '</optgroup>'

uptime_html = f"""<!doctype html>
<html lang="id">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Riwayat Uptime — MQTT Status</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;650;700&display=swap" rel="stylesheet">
<style>
  /* 2026-09-09: locked to a single light palette, see index.html's own
     comment on this same change. */
  :root {{
    --bg: #f9fafb; --surf: #ffffff; --surf2: #ffffff; --border: #e5e7eb; --border-soft: #eef0f2;
    --text: #1f2937; --muted: #67748c; --faint: #94a3b8;
    --ok: #2fb344; --ok-dim: #bfe8c8; --ok-bg: #eafbee;
    --warn: #f76707; --warn-dim: #ffd8ad; --warn-bg: #fff2e6;
    --crit: #d63939; --crit-dim: #f5b8b8; --crit-bg: #fdecec;
    --accent: #066fd1; --shadow: 0 1px 2px rgba(0,0,0,.05), 0 8px 24px -8px rgba(0,0,0,.12);
  }}
  html {{ color-scheme: light; }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; min-height: 100vh; color: var(--text); background: var(--bg);
    font-family: "Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    -webkit-font-smoothing: antialiased;
  }}
  .wrap {{ max-width: 680px; margin: 0 auto; padding: 2.4rem 1.25rem 2rem; }}
  h1 {{ font-size: 1.15rem; font-weight: 650; margin: .8rem 0 .3rem; }}
  .back {{ color: var(--accent); text-decoration: none; font-size: .85rem; }}
  .back:hover {{ text-decoration: underline; }}
  select {{
    width: 100%; margin-top: 1.2rem; padding: .65rem .8rem; border-radius: 6px;
    border: 1px solid var(--border); background: var(--surf); color: var(--text);
    font-family: inherit; font-size: .88rem; font-weight: 600;
  }}
  .cal-nav {{
    display: flex; align-items: center; justify-content: space-between;
    margin-top: 1.4rem; margin-bottom: .6rem;
  }}
  .cal-nav button {{
    width: 32px; height: 32px; border-radius: 6px; border: 1px solid var(--border);
    background: var(--surf); color: var(--text); cursor: pointer; font-size: .9rem;
  }}
  .cal-nav button:disabled {{ opacity: .35; cursor: default; }}
  .cal-nav button:not(:disabled):hover {{ background: var(--surf2); }}
  .cal-range {{ font-size: .85rem; color: var(--muted); font-weight: 600; }}
  .cal-months {{ display: flex; flex-wrap: wrap; gap: 1.4rem; }}
  /* 2026-08-22: was min(220px, 100%), left over from the old design
     where multiple brokers' month blocks sat side-by-side in a
     wrapping row -- now only one broker/month shows at a time (see
     the dropdown + 3-month-window rework), so capping width just
     wasted most of the screen on mobile for no reason. */
  .cal-month {{ position: relative; width: 100%; max-width: 420px; margin: 0 auto; }}
  .cal-month-head {{
    display: flex; justify-content: space-between; font-size: .78rem; font-weight: 600;
    color: var(--muted); margin-bottom: .4rem;
  }}
  .cal-month-pct {{ font-variant-numeric: tabular-nums; color: var(--text); }}
  .cal-grid {{ display: grid; grid-template-columns: repeat(7, 1fr); gap: 3px; width: 100%; }}
  .cal-day {{ aspect-ratio: 1; border-radius: 3px; background: var(--border); cursor: pointer; }}
  .cal-day.empty {{ background: transparent; cursor: default; }}
  .cal-day.up {{ background: var(--ok); }}
  .cal-day.warn {{ background: var(--warn); }}
  .cal-day.down {{ background: var(--crit); }}
  .cal-day.nodata {{ background: var(--border); cursor: default; }}
  .cal-day:hover:not(.empty):not(.nodata) {{ opacity: .85; transform: scale(1.08); }}
  .note {{ color: var(--faint); font-size: .82rem; }}
  footer {{ color: var(--faint); font-size: .78rem; text-align: center; margin-top: 1.5rem; }}
  .powered {{ display: flex; align-items: center; justify-content: center; gap: .5rem; color: var(--faint); font-size: .76rem; margin: .8rem 0 1.4rem; }}
  .powered img {{ border-radius: 10px; display: block; }}

  /* Anchored to .cal-month (position:relative) rather than the
     viewport -- see index.html's own .daypop comment for the full
     reasoning. */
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
  .daypop-close {{
    background: none; border: none; color: var(--muted); cursor: pointer; font-size: 1rem;
    line-height: 1; padding: .15rem; border-radius: 5px;
  }}
  .daypop-close:hover {{ color: var(--text); background: var(--border-soft); }}
  .daypop-row {{
    display: flex; align-items: center; gap: .5rem; padding: .5rem .6rem; border-radius: 8px;
    font-size: .82rem; margin-bottom: .4rem;
  }}
  .daypop-row:last-child {{ margin-bottom: 0; }}
  .daypop-row.down {{ background: var(--crit-bg); color: var(--crit); }}
  .daypop-row.autherr {{ background: var(--warn-bg); color: var(--warn); }}
  /* 2026-09-09: a clean day no longer gets the colored pill treatment
     the incident rows above use -- confirmed the green box + checkmark
     read as trying too hard for what is genuinely just "there was
     nothing here," where status.claude.com own reference simply
     states that in plain text on the card own normal background. */
  .daypop-empty {{ padding: .3rem .1rem .5rem; color: var(--muted); font-size: .84rem; }}
  .daypop-row-icon {{ flex-shrink: 0; }}
  .daypop-row-main {{ flex: 1; min-width: 0; }}
  .daypop-row-label {{ font-weight: 600; }}
  .daypop-row-time {{ font-variant-numeric: tabular-nums; font-size: .74rem; opacity: .8; margin-top: .1rem; }}
  .daypop-row-dur {{ font-variant-numeric: tabular-nums; color: var(--text); font-weight: 600; flex-shrink: 0; }}
  .daypop-pct {{ color: var(--faint); font-size: .74rem; margin-top: .5rem; }}
</style>
<script data-goatcounter="https://richardvsw.goatcounter.com/count"
        async src="//gc.zgo.at/count.js"></script>
</head>
<body>
  <div class="wrap">
    <a class="back" href="index.html">← Kembali ke status</a>
    <h1>Riwayat Uptime</h1>
    <select id="broker-select">{_broker_options}</select>
    <div class="cal-nav">
      <button id="cal-prev" aria-label="Bulan sebelumnya">‹</button>
      <span class="cal-range" id="cal-range"></span>
      <button id="cal-next" aria-label="Bulan berikutnya">›</button>
    </div>
    <div id="cal-container">{_broker_sections}</div>
    <footer>Diperbarui {uptime_updated_str}</footer>
    <div class="powered">Powered by <img src="assets/powered-by.jpg" alt="Meshtastic Indonesia" title="Meshtastic Indonesia" width="40" height="40"></div>
  </div>
  <div class="daypop-caret" id="daypop-caret"></div>
  <div class="daypop" id="daypop">
    <div class="daypop-head">
      <span class="daypop-date" id="daypop-date"></span>
      <button class="daypop-close" id="daypop-close" aria-label="Tutup">✕</button>
    </div>
    <div id="daypop-body"></div>
  </div>
  <script>
    // ── day popover -- identical interaction to the main status page's
    // (see check_and_render.py's own comments there); only the trigger
    // selector (.cal-day instead of .bar) and the container it's
    // appended into (.cal-month instead of .row) differ.
    var pop = document.getElementById("daypop");
    var popCaret = document.getElementById("daypop-caret");
    var popDate = document.getElementById("daypop-date");
    var popBody = document.getElementById("daypop-body");
    var popClose = document.getElementById("daypop-close");
    var activeCell = null;

    function closePop() {{
      pop.classList.remove("open");
      popCaret.classList.remove("open");
      if (activeCell) activeCell.classList.remove("active");
      activeCell = null;
    }}

    function rowHtml(kind, label, seconds, startClock, endClock) {{
      var icon = kind === "down" ? "✕" : (kind === "autherr" ? "⚠" : "✓");
      var mins = Math.round(seconds / 60);
      var dur;
      if (seconds < 30) {{ dur = "sesaat"; }}
      else if (mins < 60) {{ dur = mins + " menit"; }}
      else {{ var h = Math.floor(mins / 60), m = mins % 60; dur = m === 0 ? (h + " jam") : (h + " jam " + m + " menit"); }}
      var timeRange = (startClock && endClock)
        ? '<div class="daypop-row-time">' + startClock + '–' + endClock + ' WIB</div>' : '';
      return '<div class="daypop-row ' + kind + '"><span class="daypop-row-icon">' + icon +
             '</span><div class="daypop-row-main"><span class="daypop-row-label">' + label + '</span>' + timeRange +
             '</div><span class="daypop-row-dur">' + dur + '</span></div>';
    }}

    function openDayCell(cell) {{
      var wasActive = cell.classList.contains("active");
      document.querySelectorAll(".cal-day.active").forEach(function (c) {{ c.classList.remove("active"); }});
      if (wasActive) {{ closePop(); return; }}
      var status = cell.dataset.status;
      if (!status || status === "nodata") return;
      cell.classList.add("active");
      activeCell = cell;
      popDate.textContent = cell.dataset.date;
      var incidents = [];
      try {{ incidents = JSON.parse(cell.dataset.incidents || "[]"); }} catch (err) {{ incidents = []; }}
      var body = "";
      if (incidents.length === 0) {{
        body = '<div class="daypop-empty">Tidak ada downtime tercatat pada hari ini.</div>';
      }} else {{
        incidents.forEach(function (inc) {{ body += rowHtml(inc.kind, inc.label, inc.seconds, inc.start_clock, inc.end_clock); }});
      }}
      if (cell.dataset.pct) {{
        body += '<div class="daypop-pct">Aktif ' + cell.dataset.pct + '%</div>';
      }}
      popBody.innerHTML = body;
      // 2026-09-09: in-flow instead of a floating overlay, see
      // index.html's own version of this handler for the full
      // reasoning. Appended into the clicked cell's own .cal-month
      // (right after its grid) rather than into the grid itself,
      // since .cal-grid is a CSS grid container and appending a
      // full-width card as one more grid item would fight the
      // 7-column layout.
      var month = cell.closest(".cal-month");
      month.appendChild(popCaret);
      month.appendChild(pop);
      popCaret.classList.add("open");
      pop.classList.add("open");
      // See index.html's own click handler for the reasoning -- same
      // row-relative absolute positioning, just against .cal-month and
      // .cal-grid instead of .row and .bars.
      var cellRect = cell.getBoundingClientRect();
      var monthRect = month.getBoundingClientRect();
      var gridRect = cell.closest(".cal-grid").getBoundingClientRect();
      // See index.html's own click handler for the reasoning -- the
      // caret straddles pop's top edge rather than sitting in a gap
      // above it.
      var popTop = gridRect.bottom - monthRect.top + 18;
      pop.style.top = popTop + "px";
      popCaret.style.top = (popTop - 6) + "px";
      var centerX = cellRect.left + cellRect.width / 2 - monthRect.left;
      var popWidth = pop.offsetWidth || 300;
      var left = Math.min(Math.max(centerX - popWidth / 2, 8), monthRect.width - popWidth - 8);
      pop.style.left = left + "px";
      popCaret.style.left = Math.min(Math.max(centerX - 6, 16), monthRect.width - 18) + "px";
      pop.scrollIntoView({{ behavior: "smooth", block: "nearest" }});
    }}

    document.getElementById("cal-container").addEventListener("click", function (e) {{
      var cell = e.target.closest(".cal-day");
      if (cell) {{ e.stopPropagation(); openDayCell(cell); }}
    }});

    popClose.addEventListener("click", function (e) {{ e.stopPropagation(); closePop(); }});
    document.addEventListener("click", function (e) {{ if (pop.classList.contains("open") && !pop.contains(e.target)) closePop(); }});

    // ── broker dropdown + 3-month sliding window ────────────────────────
    var brokerSelect = document.getElementById("broker-select");
    var prevBtn = document.getElementById("cal-prev");
    var nextBtn = document.getElementById("cal-next");
    var rangeLabel = document.getElementById("cal-range");
    var WINDOW_SIZE = 3;
    var windowStart = 0;

    function activeBrokerEl() {{
      return document.querySelector('.cal-broker[data-host="' + brokerSelect.value + '"]');
    }}

    function renderWindow() {{
      closePop();
      var broker = activeBrokerEl();
      if (!broker) return;
      var months = Array.from(broker.querySelectorAll(".cal-month"));
      if (months.length === 0) {{ rangeLabel.textContent = ""; prevBtn.disabled = nextBtn.disabled = true; return; }}
      windowStart = Math.max(0, Math.min(windowStart, months.length - 1));
      var visible = months.slice(windowStart, windowStart + WINDOW_SIZE);
      months.forEach(function (m) {{ m.style.display = visible.includes(m) ? "" : "none"; }});
      var first = visible[0], last = visible[visible.length - 1];
      rangeLabel.textContent = visible.length > 1
        ? (first.dataset.label + " to " + last.dataset.label)
        : first.dataset.label;
      prevBtn.disabled = windowStart <= 0;
      nextBtn.disabled = windowStart + WINDOW_SIZE >= months.length;
    }}

    brokerSelect.addEventListener("change", function () {{
      document.querySelectorAll(".cal-broker").forEach(function (b) {{ b.style.display = "none"; }});
      var broker = activeBrokerEl();
      if (broker) broker.style.display = "";
      var months = broker ? broker.querySelectorAll(".cal-month").length : 0;
      windowStart = Math.max(0, months - WINDOW_SIZE);
      renderWindow();
    }});
    prevBtn.addEventListener("click", function () {{ windowStart -= WINDOW_SIZE; renderWindow(); }});
    nextBtn.addEventListener("click", function () {{ windowStart += WINDOW_SIZE; renderWindow(); }});

    (function pickFromLink() {{
      var h = decodeURIComponent((location.hash || "").slice(1));
      if (h && brokerSelect.querySelector('option[value="' + h.replace(/"/g, "") + '"]')) {{
        brokerSelect.value = h;
        document.querySelectorAll(".cal-broker").forEach(function (b) {{ b.style.display = "none"; }});
        var b2 = activeBrokerEl(); if (b2) b2.style.display = "";
      }}
    }})();
    (function initWindow() {{
      var broker = activeBrokerEl();
      var months = broker ? broker.querySelectorAll(".cal-month").length : 0;
      windowStart = Math.max(0, months - WINDOW_SIZE);
      renderWindow();
    }})();
  </script>
<script type="module" src="assets/bg3d.js?v=4"></script>
<script type="module" src="assets/uptime3d.js?v=3"></script>
</body>
</html>
"""

with open(UPTIME_OUT_PATH, "w") as f:
    f.write(uptime_html)
print(f"wrote {UPTIME_OUT_PATH}")

# 2026-09-09: full incident history, one page, per direct request to
# match status.claude.com's own /history page -- every day over the
# full LOG_RETENTION_DAYS window (not just the main page's 30-day
# view), grouped by month. No prev/next pagination needed the way
# uptime.html's calendar has it -- at 90 days that's only ~3 months
# stacked, nowhere near the ~13 months of calendar data that page has
# to window through.
INCIDENTS_OUT_PATH = "incidents.html"
_full_day_labels = [(datetime.fromtimestamp(now, WIB) - timedelta(days=i)).strftime("%Y-%m-%d")
                     for i in range(LOG_RETENTION_DAYS - 1, -1, -1)]
_full_incident_days = []
for d in reversed(_full_day_labels):
    _entries = []
    for host in CLUSTER_BROKERS:
        for inc in _clip_incidents_to_day(host, d):
            _entries.append({"host": host, **inc})
    if not _entries:
        continue
    _entries.sort(key=lambda e: e["start_clock"])
    _full_incident_days.append((d, _entries))

_INDO_MONTH = ["", "Januari", "Februari", "Maret", "April", "Mei", "Juni",
               "Juli", "Agustus", "September", "Oktober", "November", "Desember"]
_months_html = []
_cur_month_key = None
_cur_month_days = []


def _flush_month():
    if _cur_month_key is None:
        return
    yy, mm = _cur_month_key.split("-")
    heading = f"{_INDO_MONTH[int(mm)]} {yy}"
    days_html = "".join(_render_incident_day_block(d, e) for d, e in _cur_month_days)
    _months_html.append(f'''
    <h2 class="section-title">{heading}</h2>
    <div class="incident-log">{days_html}</div>''')


for _d, _entries in _full_incident_days:
    _month_key = _d[:7]
    if _month_key != _cur_month_key:
        _flush_month()
        _cur_month_key = _month_key
        _cur_month_days = []
    _cur_month_days.append((_d, _entries))
_flush_month()

incidents_html = f"""<!doctype html>
<html lang="id">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Riwayat Insiden — MQTT Status</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;650;700&display=swap" rel="stylesheet">
<style>
  :root {{
    --bg: #f9fafb; --surf: #ffffff; --surf2: #ffffff; --border: #e5e7eb; --border-soft: #eef0f2;
    --text: #1f2937; --muted: #67748c; --faint: #94a3b8;
    --ok: #2fb344; --ok-dim: #bfe8c8; --ok-bg: #eafbee;
    --warn: #f76707; --warn-dim: #ffd8ad; --warn-bg: #fff2e6;
    --crit: #d63939; --crit-dim: #f5b8b8; --crit-bg: #fdecec;
    --accent: #066fd1; --shadow: 0 1px 2px rgba(0,0,0,.05), 0 8px 24px -8px rgba(0,0,0,.12);
  }}
  html {{ color-scheme: light; }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; min-height: 100vh; color: var(--text); background: var(--bg);
    font-family: "Inter", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    -webkit-font-smoothing: antialiased;
  }}
  .wrap {{ max-width: 680px; margin: 0 auto; padding: 2.4rem 1.25rem 2rem; }}
  h1 {{ font-size: 1.15rem; font-weight: 650; margin: .8rem 0 .3rem; }}
  .back {{ color: var(--accent); text-decoration: none; font-size: .85rem; }}
  .back:hover {{ text-decoration: underline; }}
  .note {{ color: var(--faint); font-size: .82rem; margin-top: 1.5rem; }}
  .dot {{ position: relative; width: 8px; height: 8px; border-radius: 50%; flex-shrink: 0; }}
  .dot.down {{ background: var(--crit); box-shadow: 0 0 0 3px var(--crit-dim); }}
  .dot.autherr {{ background: var(--warn); box-shadow: 0 0 0 3px var(--warn-dim); }}
  .section-title {{ font-size: .95rem; font-weight: 650; margin: 2rem 0 .8rem; letter-spacing: -.1px; }}
  .incident-log {{
    background: var(--surf); border: 1px solid var(--border); border-radius: 6px;
    box-shadow: var(--shadow); overflow: hidden;
  }}
  .incident-day {{ border-bottom: 1px solid var(--border-soft); }}
  .incident-day:last-child {{ border-bottom: none; }}
  .incident-day[open] > .incident-summary .incident-chevron {{ transform: rotate(90deg); }}
  .incident-day-empty {{
    display: flex; align-items: center; justify-content: space-between;
    padding: .9rem 1.1rem; color: var(--faint);
  }}
  .incident-day-empty .incident-date {{ color: var(--faint); font-weight: 600; }}
  .incident-day-empty .incident-count {{ font-size: .76rem; }}
  .incident-summary {{
    display: flex; align-items: center; gap: .55rem; padding: .9rem 1.1rem;
    cursor: pointer; list-style: none; user-select: none;
  }}
  .incident-summary::-webkit-details-marker {{ display: none; }}
  .incident-summary:hover {{ background: var(--border-soft); }}
  .incident-chevron {{ color: var(--faint); font-size: .7rem; transition: transform .12s; flex-shrink: 0; }}
  .incident-date {{ font-weight: 600; font-size: .82rem; }}
  .incident-count {{ color: var(--faint); font-size: .76rem; margin-left: auto; }}
  .incident-rows {{ padding: 0 1.1rem 1rem; }}
  .incident-host-group {{ border-top: 1px solid var(--border-soft); padding-top: .55rem; margin-top: .55rem; }}
  .incident-host-group:first-child {{ border-top: none; padding-top: 0; margin-top: 0; }}
  .incident-host-header {{ display: flex; align-items: baseline; gap: .5rem; margin-bottom: .1rem; }}
  .incident-host-count {{ color: var(--faint); font-size: .68rem; margin-left: auto; }}
  .incident-row {{
    display: flex; align-items: baseline; gap: .5rem; font-size: .78rem;
    padding: .4rem 0 .4rem 1.3rem; flex-wrap: wrap;
    border-bottom: 1px solid var(--border-soft);
  }}
  .incident-row:last-child {{ border-bottom: none; }}
  .incident-icon {{ flex-shrink: 0; font-size: .7rem; }}
  .incident-icon.down {{ color: var(--crit); }}
  .incident-icon.autherr {{ color: var(--warn); }}
  .incident-host {{ font-family: ui-monospace, "SF Mono", Menlo, monospace; color: var(--muted); font-weight: 650; font-size: .76rem; flex-shrink: 0; }}
  .incident-label {{ font-weight: 600; }}
  .incident-time {{ color: var(--faint); font-variant-numeric: tabular-nums; margin-left: auto; }}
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
  <div class="wrap">
    <a class="back" href="index.html">← Status broker MQTT</a>
    <h1>Riwayat Insiden</h1>
    {"".join(_months_html) if _months_html else '<p class="note">Tidak ada insiden tercatat dalam 90 hari terakhir.</p>'}
    <footer>Menampilkan {LOG_RETENTION_DAYS} hari terakhir · <a href="https://github.com/richardvsw/mqtt-status">Sumber di GitHub</a></footer>
    <div class="powered">Powered by <img src="assets/powered-by.jpg" alt="Meshtastic Indonesia" title="Meshtastic Indonesia" width="40" height="40"></div>
  </div>
</body>
</html>
"""

with open(INCIDENTS_OUT_PATH, "w") as f:
    f.write(incidents_html)
print(f"wrote {INCIDENTS_OUT_PATH}")
