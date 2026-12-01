"""Poll NiuSmart at the cadence selected by the local Hub."""
import fcntl
import json
import re
import tempfile
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener, urlopen

from niu_schedule_agent import config

ECO_INTERVAL = 20 * 60
MODE_REFRESH_INTERVAL = 5
HUB_STATUS_URL = "http://127.0.0.1:8099/status"
STATE_PATH = Path(tempfile.gettempdir()) / "niusmart-command-poll.json"
WEBHOOK_PATH = "/api/webhook/niusmart_command"
LOCAL_CORE_PORTS = (8123, 80)


def read_mode():
    # Talk to the Hub locally even when an HTTP proxy is configured.
    opener = build_opener(ProxyHandler({}))
    with opener.open(HUB_STATUS_URL, timeout=1) as response:
        status = json.load(response)
    mode = (status.get("batch_sync") or {}).get("mode")
    return mode if status.get("activated") and mode in {"normal", "eco"} else None


def poll():
    settings = config("command_poll_endpoint", "/device_command_poll.php")
    request = Request(settings["server_url"], headers={"Accept": "application/json"})
    request.add_unredirected_header("X-API-Key", settings["api_key"])
    with urlopen(request, timeout=15) as response:
        result = json.load(response)
    if result.get("status") != "command":
        return
    command = result["command"]
    entity_id, action = command["entity_id"], command["command"]
    relay = re.fullmatch(r"switch\.[a-z0-9_]+", entity_id) and action in {"on", "off"}
    climate = re.fullmatch(r"climate\.control_niu_dometic_r[12]_thermostat", entity_id) and re.fullmatch(
        r"hvac_(off|fan_only|heat|cool)|fan_(auto|[123])|temp_c_[0-9]{1,2}(\.[0-9])?", action
    )
    if not (relay or climate):
        raise ValueError("Commande NiuSmart invalide")
    opener = build_opener(ProxyHandler({}))
    payload = json.dumps({"entity_id": entity_id, "command": action}).encode()
    for port in LOCAL_CORE_PORTS:
        request = Request(f"http://127.0.0.1:{port}{WEBHOOK_PATH}", data=payload,
                          headers={"Content-Type": "application/json"})
        try:
            opener.open(request, timeout=5).close()
            return
        except URLError as exc:
            # Retry only if no local service accepted the connection.
            if not isinstance(exc.reason, ConnectionRefusedError) or port == LOCAL_CORE_PORTS[-1]:
                raise


def main():
    with STATE_PATH.open("a+", encoding="utf-8") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Vérification déjà en cours")
            return 0

        stream.seek(0)
        try:
            state = json.load(stream)
            if not isinstance(state, dict):
                state = {}
        except (ValueError, OSError):
            state = {}

        now = time.monotonic()
        mode = state.get("mode", "normal")
        last_check = state.get("mode_checked_at", float("-inf"))
        if now < last_check or now - last_check >= MODE_REFRESH_INTERVAL:
            try:
                observed = read_mode()
                if observed:
                    mode = observed
                state["hub_status"] = "OK" if observed else "mode absent"
            except (OSError, ValueError) as exc:
                # Preserve the last confirmed mode during a local Hub restart.
                state["hub_status"] = type(exc).__name__
            state["mode"] = mode
            state["mode_checked_at"] = now

        last_poll = state.get("last_poll_at", float("-inf"))
        due = mode != "eco" or now < last_poll or now - last_poll >= ECO_INTERVAL
        if due:
            state["last_poll_at"] = now

        stream.seek(0)
        stream.truncate()
        json.dump(state, stream)
        stream.flush()

        hub_status = state.get("hub_status", "inconnu")
        if due:
            print(f"Mode script : {mode.upper()} | Hub : {hub_status} | Requête NiuSmart lancée", flush=True)
            try:
                poll()
            except (OSError, ValueError, KeyError, TypeError) as exc:
                print(f"Commande NiuSmart indisponible ({type(exc).__name__})")
                return 1
            return 0
        remaining = max(1, int(ECO_INTERVAL - (now - last_poll) + 0.999))
        print(f"Mode script : ÉCONO | Hub : {hub_status} | Prochaine requête dans {remaining} s")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
