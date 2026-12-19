#!/usr/bin/env python3
import json
import os
import re
import subprocess
import sys
import time
import urllib.request


HA_URL = os.getenv("HA_URL", "http://homeassistant.local:8123").rstrip("/")


def load_token():
    token = os.environ.get("HA_TOKEN", "").strip()
    if token:
        return token
    try:
        return subprocess.check_output([
            "/usr/bin/security", "find-generic-password", "-w",
            "-s", "ai.openclaw.jarvis-voice-key",
            "-a", "home-assistant-token",
        ], text=True, stderr=subprocess.DEVNULL).strip()
    except (OSError, subprocess.CalledProcessError):
        raise RuntimeError("Home Assistant credential is unavailable.")


def request(path, token, payload=None):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(
        HA_URL + path,
        data=data,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="GET" if payload is None else "POST",
    )
    with urllib.request.urlopen(req, timeout=8) as response:
        return json.loads(response.read() or b"null")


def read_until_expected(entity_id, token, expected):
    state = None
    for attempt in range(7):
        state = request(f"/api/states/{entity_id}", token)
        if expected is None or state.get("state") == expected:
            break
        if attempt < 6:
            time.sleep(0.3)
    return state


def main():
    if len(sys.argv) not in (3, 4):
        raise RuntimeError("usage: fast_home.py <on|off|status> <entity_id> [brightness_pct]")
    action, entity_id = sys.argv[1:3]
    token = load_token()
    if action in ("on", "off"):
        payload = {"entity_id": entity_id}
        domain = entity_id.split(".", 1)[0]
        if domain not in ("light", "switch"):
            raise RuntimeError(f"Unsupported Home Assistant domain: {domain}")
        if action == "on" and len(sys.argv) == 4 and domain == "light":
            payload["brightness_pct"] = max(1, min(100, int(sys.argv[3])))
        request(f"/api/services/{domain}/turn_{action}", token, payload)
    expected = {"on": "on", "off": "off"}.get(action)
    state = read_until_expected(entity_id, token, expected)
    verified = expected is None or state.get("state") == expected
    print(json.dumps({"state": state.get("state"), "verified": verified}))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(json.dumps({"error": str(exc)}))
        sys.exit(1)
