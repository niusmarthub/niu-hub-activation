#!/usr/bin/env python3
"""NiuSmart: conserve les horaires localement et retourne les transitions à exécuter.

Commandes: pull, due, ack ENTITY_ID EVENT_ID. N'envoie jamais une commande au
relais lui-même: l'automatisation Home Assistant exécute et accuse réception.
"""
import hashlib
import http.cookiejar
import urllib.parse
import json
import os
import re
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, timedelta, time as clock_time, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parent
ENTITY = re.compile(r"^switch\.[a-z0-9_]+$")
VERSION = re.compile(r"^[a-f0-9]{64}$")
UTC = timezone.utc


def read_json(path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def save_json(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".niusmart-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def config(endpoint_key="hub_sync_endpoint", default_endpoint="/hub_sync_api.php"):
    data = read_json(BASE / "hub_config.json")
    if not isinstance(data, dict):
        raise ValueError("hub_config.json invalide")
    hub = data.get("hub", {})
    niu = data.get("niusmart", {})
    if not isinstance(hub, dict) or not isinstance(niu, dict):
        raise ValueError("Configuration Hub ou NiuSmart invalide")
    base = str(niu.get("server_url", "")).rstrip("/")
    parsed = urllib.parse.urlsplit(base)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.path or parsed.query or parsed.fragment):
        raise ValueError("URL NiuSmart invalide")
    endpoint = niu.get(endpoint_key) or default_endpoint
    if endpoint != default_endpoint:
        raise ValueError("Point d’accès NiuSmart invalide")
    url = base + endpoint
    value = {
        "server_url": url,
        "api_key": niu.get("api_key"),
        "site_id": hub.get("site_id"),
        "hub_id": hub.get("device_code")
    }
    if not value["api_key"] or not isinstance(value["site_id"], int) or value["site_id"] <= 0:
        raise ValueError("api_key et site_id valide requis")
    return value

def api(url, key, data=None):
    body = None if data is None else json.dumps(data, separators=(",", ":")).encode("utf-8")
    request = urllib.request.Request(
        url, data=body,
        headers={"Accept": "application/json",
                 **({"Content-Type": "application/json"} if body is not None else {})},
        method="POST" if body is not None else "GET",
    )
    request.add_unredirected_header("X-API-Key", key)
    with urllib.request.urlopen(request, timeout=8) as response:
        result = json.load(response)
    if not isinstance(result, dict) or result.get("success") is not True:
        raise ValueError("Réponse NiuSmart invalide")
    return result


def validate(snapshot, expected_site, expected_hub=None):
    if snapshot.get("site_id") != expected_site:
        raise ValueError("Le site reçu ne correspond pas à ce Hub")
    if expected_hub and snapshot.get("hub_id") != expected_hub:
        raise ValueError("L'identifiant du Hub ne correspond pas")
    if not VERSION.fullmatch(str(snapshot.get("version", ""))):
        raise ValueError("Version d'horaire invalide")
    ZoneInfo(str(snapshot.get("timezone", "")))
    events = snapshot.get("events")
    if not isinstance(events, list) or len(events) > 10000:
        raise ValueError("Liste d'horaires invalide")
    for row in events:
        if not isinstance(row, dict):
            raise ValueError("Règle invalide")
        if not ENTITY.fullmatch(str(row.get("entity_id", ""))):
            raise ValueError("Relais invalide")
        if row.get("function_type") not in ("block_control", "exterior_lighting"):
            raise ValueError("Fonction d'horaire invalide")
        day = int(row.get("weekday", 0))
        if not 1 <= day <= 7:
            raise ValueError("Jour invalide")
        for field in ("on_at", "off_at"):
            clock_time.fromisoformat(str(row.get(field, "")))
        if row["on_at"] == row["off_at"]:
            raise ValueError("Les heures ON et OFF doivent différer")
        if row["function_type"] == "block_control" and row["on_at"] <= row["off_at"]:
            raise ValueError("La fermeture doit suivre l'ouverture")
    return snapshot


def cpu_percent():
    def sample():
        fields = Path("/proc/stat").read_text().splitlines()[0].split()[1:]
        numbers = [int(field) for field in fields]
        return sum(numbers), numbers[3] + numbers[4]
    first_total, first_idle = sample()
    time.sleep(0.12)
    last_total, last_idle = sample()
    elapsed = last_total - first_total
    return round(100 * (1 - (last_idle - first_idle) / elapsed), 1) if elapsed > 0 else None


def memory_mb():
    info = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        key, _, value = line.partition(":")
        info[key] = int(value.strip().split()[0])
    total = info["MemTotal"] // 1024
    used = (info["MemTotal"] - info["MemAvailable"]) // 1024
    return used, total


def router_telemetry():
    """Lit le statut du QX210 sur le réseau local, après connexion LuCI."""
    settings = read_json(BASE / "router_config.json", {})
    if not isinstance(settings, dict) or not settings.get("username") or not settings.get("password"):
        return {}
    host = str(settings.get("host", "192.168.1.1"))
    if not re.fullmatch(r"(?:[0-9]{1,3}\.){3}[0-9]{1,3}", host):
        raise ValueError("Adresse IP du routeur invalide")
    root = "http://" + host + "/cgi-bin/luci/"
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    payload = urllib.parse.urlencode({"luci_username": settings["username"],
                                      "luci_password": settings["password"]}).encode("utf-8")
    opener.open(urllib.request.Request(root, data=payload), timeout=6).close()
    with opener.open(root + "admin/status/overview?status=1", timeout=6) as response:
        if "application/json" not in response.headers.get("Content-Type", ""):
            raise ValueError("Connexion au routeur refusée")
        result = json.load(response)
    if result.get("product") != "QX210":
        raise ValueError("Réponse du routeur invalide")
    modem = (result.get("wan34g_stat") or [{}])[0]
    cell = (result.get("wan34g_cell") or [{}])[0]
    data = {}
    if modem.get("opera"):
        data["cell_operator"] = str(modem["opera"])
    if re.fullmatch(r"[0-9]{18,22}", str(modem.get("iccid", ""))):
        data["sim_iccid"] = str(modem["iccid"])
    signal = cell.get("rsrp")
    if signal is not None and -150 <= int(signal) <= 0:
        data["signal_dbm"] = int(signal)
    return data


def telemetry(settings):
    try:
        used, total = memory_mb()
        result = {"cpu_percent": cpu_percent(), "memory_used_mb": used,
                  "memory_total_mb": total}
    except (OSError, KeyError, ValueError):
        result = {}
    try:
        result.update(router_telemetry())
    except (OSError, ValueError, TypeError, IndexError, KeyError) as exc:
        print("Télémétrie cellulaire indisponible: " + str(exc), file=sys.stderr)
    return result


def pull():
    settings = config()
    remote = validate(api(settings["server_url"], settings["api_key"]),
                      settings["site_id"], settings.get("hub_id"))
    current = read_json(BASE / "../www/niusmart/schedules.json", {})
    if current.get("version") != remote["version"]:
        save_json(BASE / "../www/niusmart/schedules.json", remote)
    try:
        api(settings["server_url"], settings["api_key"],
            {"applied_version": remote["version"], "telemetry": telemetry(settings)})
    except Exception as exc:
        # La copie locale reste valide même si l'accusé de réception échoue.
        print("Accusé de réception reporté: " + str(exc), file=sys.stderr)
    print(json.dumps({"version": remote["version"], "rules": len(remote["events"])}))


def transitions(snapshot, now):
    zone = ZoneInfo(snapshot["timezone"])
    local_now = now.astimezone(zone)
    latest = {}
    for row in snapshot["events"]:
        entity = row["entity_id"]
        day = int(row["weekday"])
        on_at = clock_time.fromisoformat(row["on_at"])
        off_at = clock_time.fromisoformat(row["off_at"])
        for days_ago in range(9):
            date = local_now.date() - timedelta(days=days_ago)
            if date.isoweekday() != day:
                continue
            on_day = datetime.combine(date, on_at, zone)
            off_day = datetime.combine(date, off_at, zone)
            if row["function_type"] == "exterior_lighting" and off_at <= on_at:
                off_day += timedelta(days=1)
            for instant, command in ((on_day, "on"), (off_day, "off")):
                if instant > local_now:
                    continue
                utc_instant = instant.astimezone(UTC)
                previous = latest.get(entity)
                if previous and utc_instant <= previous["instant"]:
                    continue
                event_id = hashlib.sha256(
                    (entity + "|" + utc_instant.isoformat() + "|" + command).encode("utf-8")
                ).hexdigest()
                latest[entity] = {"entity_id": entity, "command": command,
                                  "event_id": event_id, "instant": utc_instant}
    return [{key: item[key] for key in ("entity_id", "command", "event_id")}
            for item in sorted(latest.values(), key=lambda item: item["entity_id"])]


def due(now=None):
    snapshot = read_json(BASE / "../www/niusmart/schedules.json")
    if not snapshot or snapshot == {"events": []}:
        return []
    settings = config()
    validate(snapshot, settings["site_id"], settings.get("hub_id"))
    latest = transitions(snapshot, now or datetime.now(UTC))
    acknowledged = read_json(BASE / "schedule_state.json", {}) or {}
    done = acknowledged.get("acked", {})
    return [event for event in latest if done.get(event["entity_id"]) != event["event_id"]]


def ack(entity, event_id):
    if not ENTITY.fullmatch(entity) or not VERSION.fullmatch(event_id):
        raise ValueError("Accusé de réception invalide")
    candidates = due()
    if not any(item["entity_id"] == entity and item["event_id"] == event_id for item in candidates):
        raise ValueError("Transition inconnue ou déjà traitée")
    state = read_json(BASE / "schedule_state.json", {}) or {}
    state.setdefault("acked", {})[entity] = event_id
    save_json(BASE / "schedule_state.json", state)
    print(json.dumps({"acknowledged": entity}))


def main(argv):
    if len(argv) == 2 and argv[1] == "pull":
        pull()
    elif len(argv) == 2 and argv[1] == "due":
        print(json.dumps(due(), separators=(",", ":")))
    elif len(argv) == 4 and argv[1] == "ack":
        ack(argv[2], argv[3])
    else:
        raise ValueError("Usage: schedule_agent.py pull|due|ack ENTITY_ID EVENT_ID")


if __name__ == "__main__":
    try:
        main(sys.argv)
    except Exception as exc:
        print("NiuSmart horaires: " + str(exc), file=sys.stderr)
        sys.exit(1)
