"""Read measurement values from the site's existing private Smart Life session."""

import json
import math
import os
import signal
import sys
from pathlib import Path


def main():
    signal.alarm(18)
    site = int(sys.argv[1])
    if site < 1:
        raise ValueError("Invalid site")
    sys.path.insert(0, os.getcwd())
    import tuya_devices as tuya

    session_path = str(Path.home() / "niusmart_private" / "smartlife_sessions" / f"site_{site}.json")
    session = tuya.load_session(session_path)
    if not session:
        print("{}")
        return
    rows = {}
    for device in tuya.devices_from_session(session, session_path):
        status = getattr(device, "status", None)
        if getattr(device, "online", None) is not True or not isinstance(status, dict):
            continue
        rows[device.id] = {
            key: value for key, value in status.items()
            if isinstance(key, str) and (
                type(value) in (int, bool)
                or (isinstance(value, float) and math.isfinite(value))
                or (isinstance(value, str) and 0 < len(value) <= 127))
        }
    print(json.dumps(rows, allow_nan=False))


if __name__ == "__main__":
    main()
