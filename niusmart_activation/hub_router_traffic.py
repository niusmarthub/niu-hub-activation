"""QX210 LuCI traffic sampling. No third-party dependencies or router changes.

Counters are totals for the selected router interface. Never send router
credentials to NiuSmart. State is persisted in /data across add-on restarts.
"""
import http.cookiejar
from ipaddress import IPv4Address, IPv4Network
import json
import os
from pathlib import Path
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

CONFIG_PATH = Path(os.environ.get("NIU_ROUTER_CONFIG", "/homeassistant/niusmart/router_config.json"))
OPTIONS_PATH = Path("/data/options.json")
DEFAULT_HOST = "192.168.1.1"
STATE_PATH = Path(os.environ.get("NIU_ROUTER_USAGE_STATE", "/data/qx210_traffic.json"))
LEGACY_INTERFACE = "eth0"
CELLULAR_INTERFACE = "wwan0"
INTERFACE_SOURCES = {
    LEGACY_INTERFACE: "QX210 LuCI; LTE-only unverified",
    CELLULAR_INTERFACE: "QX210 LuCI; cellular WAN",
}
INTERVAL = 300
_lock = threading.Lock()
_status = {"status": "waiting"}


class RouterConfigurationError(ValueError):
    """A non-sensitive configuration error that can be shown in the dashboard."""


def _router_config():
    try:
        options = json.loads(OPTIONS_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        options = {}
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise RouterConfigurationError("invalid_configuration") from None
    if not isinstance(options, dict):
        raise RouterConfigurationError("invalid_configuration")

    host = options.get("router_host")
    username = options.get("router_username")
    password = options.get("router_password")
    if host or username or password:
        host = host or DEFAULT_HOST
    else:
        try:
            legacy = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise RouterConfigurationError("not_configured") from None
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise RouterConfigurationError("invalid_configuration") from None
        if not isinstance(legacy, dict):
            raise RouterConfigurationError("invalid_configuration")
        host, username, password = (legacy.get(key) for key in ("host", "username", "password"))

    if not all(isinstance(value, str) and value for value in (host, username, password)):
        raise RouterConfigurationError("incomplete_configuration")
    try:
        return str(IPv4Address(host.strip())), username, password
    except ValueError:
        raise RouterConfigurationError("invalid_configuration") from None


def _request(opener, url, data=None):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "NiuHubActivation/traffic"})
    with opener.open(req, timeout=12) as response:
        return response.read(1024 * 1024)


def _router_session():
    host, username, password = _router_config()
    base = "http://" + host + "/cgi-bin/luci/"
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
    )
    payload = urllib.parse.urlencode({"luci_username": username, "luci_password": password}).encode()
    _request(opener, base, payload)
    return opener, base


def read_counters(interface=LEGACY_INTERFACE):
    opener, base = _router_session()
    raw = _request(opener, base + "admin/status/realtime/bandwidth_status/" + interface)
    readings = json.loads(raw)
    if not isinstance(readings, list) or not readings:
        raise ValueError("No router bandwidth readings")
    last = readings[-1]
    if not isinstance(last, list) or len(last) < 4:
        raise ValueError("Invalid bandwidth reading")
    rx, tx = int(last[1]), int(last[3])
    if rx < 0 or tx < 0:
        raise ValueError("Negative counters")
    return rx, tx


def router_status():
    """Expose the router and local SIM status without revealing its ICCID."""
    try:
        opener, base = _router_session()
        raw = _request(opener, base + "admin/status/overview?status=1")
        overview = json.loads(raw)
        if not isinstance(overview, dict) or overview.get("product") != "QX210":
            return {"status": "unrecognized_overview", "sim": "unknown"}
    except RouterConfigurationError as exc:
        return {"status": str(exc), "sim": "unknown"}
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            return {"status": "access_denied", "sim": "unknown"}
        return {"status": "http_error", "sim": "unknown"}
    except urllib.error.URLError:
        return {"status": "unreachable", "sim": "unknown"}
    except OSError:
        return {"status": "unreachable", "sim": "unknown"}
    except ValueError:
        # A LuCI login page can also be returned with HTTP 200.
        return {"status": "unrecognized_overview", "sim": "unknown"}

    modems = overview.get("wan34g_stat")
    sim = "unknown"
    if isinstance(modems, list) and modems and isinstance(modems[0], dict) and "iccid" in modems[0]:
        iccid = modems[0]["iccid"]
        if iccid is None or isinstance(iccid, str) and not iccid.strip():
            sim = "not_detected"
        elif re.fullmatch(r"[0-9]{18,22}", str(iccid).strip()):
            sim = "present"
    return {"status": "ok", "sim": sim}


def read_dhcp_leases(*, detailed=False):
    """Read QX210 DHCP IPv4 leases using the same authenticated LuCI session."""
    opener, base = _router_session()
    raw = _request(opener, base + "admin/status/overview?status=1")
    response = json.loads(raw)
    leases = response.get("leases") if isinstance(response, dict) else None
    if not isinstance(leases, list):
        raise ValueError("Router DHCP lease list unavailable")
    lan = IPv4Network("192.168.1.0/24")
    addresses = {}
    for lease in leases:
        if not isinstance(lease, dict):
            continue
        try:
            address = IPv4Address(lease.get("ipaddr", ""))
        except (ValueError, TypeError):
            continue
        if address in lan and address != lan.network_address and address != lan.broadcast_address:
            ip = str(address)
            addresses[ip] = {'ip': ip, 'name': str(lease.get('hostname') or '').strip()[:100], 'mac': str(lease.get('macaddr') or '').strip()[:32]}
    ordered = sorted(addresses, key=lambda ip: int(IPv4Address(ip)))
    return [addresses[ip] for ip in ordered] if detailed else ordered


def _save_atomic(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def sample(interface=LEGACY_INTERFACE):
    source = INTERFACE_SOURCES[interface]
    path = STATE_PATH if interface == LEGACY_INTERFACE else STATE_PATH.with_name(
        f"{STATE_PATH.stem}-{interface}{STATE_PATH.suffix}"
    )
    rx, tx = read_counters(interface)
    now = int(time.time())
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            state = {}
    except (FileNotFoundError, ValueError):
        state = {}
    previous = state.get("last")
    delta_rx = delta_tx = 0
    reset = False
    if isinstance(previous, dict):
        old_rx, old_tx = previous.get("rx"), previous.get("tx")
        if isinstance(old_rx, int) and isinstance(old_tx, int):
            if rx >= old_rx and tx >= old_tx:
                delta_rx, delta_tx = rx - old_rx, tx - old_tx
            else:
                reset = True  # do not invent traffic during a reboot or counter rollover
    totals = state.get("totals", {})
    if not isinstance(totals, dict):
        totals = {}
    totals["rx"] = max(0, int(totals.get("rx", 0))) + delta_rx
    totals["tx"] = max(0, int(totals.get("tx", 0))) + delta_tx
    state = {"last": {"rx": rx, "tx": tx, "at": now}, "totals": totals,
             "last_delta": {"rx": delta_rx, "tx": delta_tx}, "counter_reset": reset}
    _save_atomic(path, state)
    return {"status": "ok", "interface": interface, "sampled_at": now,
            "rx_bytes": rx, "tx_bytes": tx, "tracked_rx_bytes": totals["rx"],
            "tracked_tx_bytes": totals["tx"], "counter_reset": reset,
            "source": source}


def current_status():
    with _lock:
        return dict(_status)


def polling_loop(stop_event):
    global _status
    while not stop_event.is_set():
        router = router_status()
        if router["sim"] == "not_detected":
            result = {"status": "no_sim", "interface": CELLULAR_INTERFACE, "source": "QX210 LuCI"}
        else:
            try:
                result = sample(CELLULAR_INTERFACE)
            except Exception as exc:
                result = {"status": "unavailable", "interface": CELLULAR_INTERFACE,
                          "error": str(exc) if isinstance(exc, RouterConfigurationError) else type(exc).__name__,
                          "source": "QX210 LuCI"}
        result["router"] = router
        with _lock:
            _status = result
        stop_event.wait(INTERVAL)
