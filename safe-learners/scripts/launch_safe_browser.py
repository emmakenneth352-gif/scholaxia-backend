"""Launch the Safe Learners protected Chrome browser window.

Chrome 137+ no longer loads unpacked extensions with --load-extension, so this
launcher starts a dedicated Chrome profile with CDP enabled, loads the
Safe Learners Browser Guard extension through Extensions.loadUnpacked, and
then opens the requested URL (so the very first page is already filtered).

Usage:
    pythonw safe-learners/scripts/launch_safe_browser.py [url]
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

PORT = int(os.environ.get("SL_BROWSER_DEBUG_PORT", "9223"))
ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "extension"
PROFILE = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "SafeLearners" / "SafeBrowser"
CHROME_CANDIDATES = [
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
]
DEFAULT_URL = "chrome://newtab/"


def find_chrome() -> Path:
    for c in CHROME_CANDIDATES:
        if c.is_file():
            return c
    raise SystemExit("Google Chrome was not found.")


def cdp_version() -> dict | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/version", timeout=1.5) as r:
            return json.loads(r.read().decode())
    except Exception:
        return None


def ensure_chrome() -> None:
    if cdp_version() is not None:
        return
    chrome = find_chrome()
    PROFILE.mkdir(parents=True, exist_ok=True)
    args = [
        str(chrome),
        f"--user-data-dir={PROFILE}",
        "--no-first-run",
        "--no-default-browser-check",
        f"--remote-debugging-port={PORT}",
        "--enable-unsafe-extension-debugging",
        "about:blank",
    ]
    creation = 0
    if os.name == "nt":
        creation = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(args, creationflags=creation, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    deadline = time.time() + 25
    while time.time() < deadline:
        if cdp_version() is not None:
            return
        time.sleep(0.4)
    raise SystemExit("Chrome did not start its debug port.")


async def open_url(url: str) -> None:
    import websockets

    ver = cdp_version()
    if not ver:
        raise SystemExit("Chrome debug port is not reachable.")
    async with websockets.connect(ver["webSocketDebuggerUrl"], max_size=None) as ws:
        req_id = 1

        async def call(method: str, params: dict | None = None) -> dict:
            nonlocal req_id
            rid = req_id
            req_id += 1
            await ws.send(json.dumps({"id": rid, "method": method, "params": params or {}}))
            while True:
                msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=25))
                if msg.get("id") == rid:
                    return msg

        # Load (or confirm) the Safe Learners Browser Guard in this profile.
        res = await call("Extensions.loadUnpacked", {"path": str(EXT)})
        ext_id = (res.get("result") or {}).get("id")
        if not ext_id:
            # Already loaded on a previous call: look it up in the targets.
            res2 = await call("Target.getTargets")
            for t in (res2.get("result") or {}).get("targetInfos", []):
                if "chrome-extension://" in t.get("url", "") and "popup" in t.get("url", ""):
                    ext_id = t["url"].split("/")[2]
                    break
        if not ext_id:
            raise SystemExit("Could not load the Safe Learners extension: " + json.dumps(res))

        # Open the page only AFTER the guard is active, so the first request is filtered.
        created = await call("Target.createTarget", {"url": url})
        new_id = (created.get("result") or {}).get("targetId")
        if new_id:
            await ws.send(json.dumps({"id": 9999, "method": "Target.activateTarget",
                                      "params": {"targetId": new_id}}))
        # Close any leftover blank tab from an earlier launch.
        targets = (await call("Target.getTargets")).get("result", {}).get("targetInfos", [])
        for t in targets:
            if t.get("type") == "page" and t.get("url") in ("about:blank", "chrome://newtab/") and t.get("targetId") != new_id:
                await ws.send(json.dumps({"id": 9998, "method": "Target.closeTarget",
                                          "params": {"targetId": t["targetId"]}}))


def main() -> None:
    url = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1].strip() else DEFAULT_URL
    ensure_chrome()
    try:
        asyncio.run(open_url(url))
    except Exception as exc:  # never leave the user without a browser window
        print("Safe Learners launcher warning:", exc, file=sys.stderr)


if __name__ == "__main__":
    main()
