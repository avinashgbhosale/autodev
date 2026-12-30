"""Sends one browser command (base64 JSON in BROWSER_CMD) to the browser server, starting it if needed."""
import base64
import json
import os
import subprocess
import sys
import time
import urllib.request

URL = "http://127.0.0.1:9333"


def alive():
    try:
        urllib.request.urlopen(URL, timeout=2).read()
        return True
    except Exception:
        return False


def main():
    cmd = base64.b64decode(os.environ.get("BROWSER_CMD", "")).decode() or "{}"
    if not alive():
        log = open("/tmp/browser_server.log", "ab")
        subprocess.Popen(
            [sys.executable, "/opt/agent/browser_server.py"],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
        for _ in range(40):
            if alive():
                break
            time.sleep(0.25)
        else:
            print(json.dumps({"ok": False, "error": "Browser server did not start; see /tmp/browser_server.log"}))
            return
    req = urllib.request.Request(URL, data=cmd.encode(), headers={"Content-Type": "application/json"})
    try:
        print(urllib.request.urlopen(req, timeout=80).read().decode())
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}))


if __name__ == "__main__":
    main()
