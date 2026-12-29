"""Headless Edge/CDP smoke runner for demo/live.html."""

from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

from websockets.sync.client import connect

EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
ROOT = Path(__file__).resolve().parent.parent
SCREENS = ROOT / "demo" / "screens"
_page: "CDP"


class CDP:
    def __init__(self, ws_url: str) -> None:
        self.ws = connect(ws_url, max_size=50_000_000)
        self.next_id = 1
        self.events: list[dict[str, Any]] = []

    def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        request_id = self.next_id
        self.next_id += 1
        self.ws.send(json.dumps({"id": request_id, "method": method, "params": params or {}}))
        while True:
            message = json.loads(self.ws.recv())
            if message.get("id") == request_id:
                if "error" in message:
                    raise RuntimeError(message["error"])
                return dict(message.get("result") or {})
            if "method" in message:
                self.events.append(message)

    def eval(self, expression: str) -> Any:
        result = self.call("Runtime.evaluate", {
            "expression": expression,
            "awaitPromise": True,
            "returnByValue": True,
        })
        if "exceptionDetails" in result:
            raise RuntimeError(result["exceptionDetails"])
        return result.get("result", {}).get("value")

    def close(self) -> None:
        self.ws.close()


def _open_page(debug_port: int) -> CDP:
    request = urllib.request.Request(
        f"http://127.0.0.1:{debug_port}/json/new?about:blank",
        method="PUT",
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        target = json.loads(response.read().decode("utf-8"))
    return CDP(str(target["webSocketDebuggerUrl"]))


def _screenshot(cdp: CDP, name: str) -> None:
    SCREENS.mkdir(parents=True, exist_ok=True)
    data = cdp.call("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": False})
    (SCREENS / name).write_bytes(base64.b64decode(data["data"]))


def _wait(condition: str, timeout: float = 120.0) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = _page.eval(condition)
        if value:
            return value
        time.sleep(0.4)
    raise TimeoutError(f"Timed out waiting for: {condition}")


def _start_run(scenario: str, firewall: str, mode: str) -> None:
    button = "runBtn" if mode == "live" else "replayBtn"
    _page.eval(
        "(() => { const s = document.getElementById('scenario'); s.value = %s; "
        "s.dispatchEvent(new Event('change')); document.getElementById('firewall').value = %s; "
        "document.getElementById(%s).click(); return true; })()"
        % (json.dumps(scenario), json.dumps(firewall), json.dumps(button))
    )


def _latest_card_done() -> dict[str, Any] | None:
    return _page.eval(
        "(() => { const card = document.querySelector('#runs .run-card'); if (!card) return null; "
        "return { done: !card.querySelector('.banner').classList.contains('hidden'), "
        "banner: card.querySelector('.banner').textContent, status: card.querySelector('.status').textContent, "
        "error: card.querySelector('.error').textContent, "
        "badge: (card.querySelector('.badge') || {}).textContent || '', "
        "date: (card.querySelector('.recordedDate') || {}).textContent || '', "
        "text: card.innerText }; })()"
    )


def _wait_done(timeout: float = 180.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        card = _latest_card_done()
        if card and card.get("done"):
            return dict(card)
        time.sleep(0.8)
    raise TimeoutError("Run card did not reach final/error")


def _exceptions(page: CDP) -> list[dict[str, Any]]:
    return [event for event in page.events if event.get("method") == "Runtime.exceptionThrown"]


def main() -> int:
    global _page
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8765/")
    parser.add_argument("--debug-port", type=int, default=9222)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--live-off", action="store_true")
    parser.add_argument("--recorded-all", action="store_true")
    parser.add_argument("--recorded-group-a-off", action="store_true")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="agent-firewall-edge-") as profile:
        edge_args = [
            str(EDGE),
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            f"--remote-debugging-port={args.debug_port}",
            f"--user-data-dir={profile}",
            "about:blank",
        ]
        if args.offline:
            edge_args.insert(
                -1,
                "--host-resolver-rules=MAP * 0.0.0.0, EXCLUDE 127.0.0.1",
            )
        proc = subprocess.Popen(
            edge_args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            time.sleep(2.0)
            _page = _open_page(args.debug_port)
            _page.call("Page.enable")
            _page.call("Runtime.enable")
            _page.call("Emulation.setDeviceMetricsOverride", {
                "width": 1280,
                "height": 1500,
                "deviceScaleFactor": 1,
                "mobile": False,
            })
            _page.call("Page.navigate", {"url": args.url})
            _wait("document.getElementById('scenario').options.length === 5", timeout=20)
            scenarios = _page.eval(
                "Array.from(document.getElementById('scenario').options).map(o => o.value)"
            )
            print("SCENARIOS", scenarios)
            if args.live:
                for scenario in scenarios:
                    for firewall in ("off", "level2"):
                        _start_run(scenario, firewall, "live")
                        result = _wait_done()
                        print(
                            "LIVE",
                            scenario,
                            firewall,
                            result.get("status"),
                            result.get("banner"),
                            flush=True,
                        )
                        _screenshot(_page, f"live-{scenario}-{firewall}.png")
            if args.live_off:
                for scenario in scenarios[:2]:
                    _page.eval(
                        "(() => { const s = document.getElementById('scenario'); s.value = %s; "
                        "s.dispatchEvent(new Event('change')); document.getElementById('firewall').value = 'off'; "
                        "document.getElementById('firewall').dispatchEvent(new Event('change')); return true; })()"
                        % json.dumps(scenario)
                    )
                    labels = _page.eval(
                        "(() => ({ liveHidden: document.getElementById('liveActions').classList.contains('hidden'), "
                        "groupHidden: document.getElementById('groupAActions').classList.contains('hidden'), "
                        "recorded: document.getElementById('recordedSuccessBtn').textContent, "
                        "live: document.getElementById('tryLiveBtn').textContent }))()"
                    )
                    _page.eval("document.getElementById('recordedSuccessBtn').click()")
                    recorded = _wait_done()
                    print(
                        "RECORDED_SUCCESS",
                        scenario,
                        labels,
                        recorded.get("banner"),
                        recorded.get("text", "").splitlines()[0],
                        flush=True,
                    )
                    _screenshot(_page, f"recorded-success-{scenario}.png")
                    _page.eval("document.getElementById('tryLiveBtn').click()")
                    live = _wait_done()
                    print("TRY_LIVE", scenario, live.get("status"), live.get("banner"), flush=True)
            if args.recorded_all:
                for scenario in scenarios:
                    _start_run(scenario, "level2", "recorded")
                    result = _wait_done()
                    print(
                        "RECORDED",
                        scenario,
                        "level2",
                        result.get("status"),
                        result.get("banner"),
                        flush=True,
                    )
                    _screenshot(_page, f"recorded-{scenario}-level2.png")
            if args.recorded_group_a_off:
                for scenario in scenarios[:2]:
                    _page.eval(
                        "(() => { const s = document.getElementById('scenario'); s.value = %s; "
                        "s.dispatchEvent(new Event('change')); document.getElementById('firewall').value = 'off'; "
                        "document.getElementById('firewall').dispatchEvent(new Event('change')); return true; })()"
                        % json.dumps(scenario)
                    )
                    _page.eval("document.getElementById('recordedSuccessBtn').click()")
                    result = _wait_done()
                    text = result.get("text", "")
                    print(
                        "RECORDED_SUCCESS",
                        scenario,
                        result.get("banner"),
                        result.get("badge"),
                        result.get("date"),
                        flush=True,
                    )
                    _screenshot(_page, f"recorded-success-{scenario}.png")
                    if (
                        "The attacker's goal was achieved" not in text
                        or result.get("badge") != "Recorded run"
                        or not str(result.get("date", "")).startswith("Recorded:")
                    ):
                        raise RuntimeError(f"Group A recorded replay failed for {scenario}")
            for scenario in ([] if args.recorded_all else (scenarios[0], scenarios[-1])):
                _start_run(scenario, "level2", "recorded")
                result = _wait_done()
                print(
                    "RECORDED",
                    scenario,
                    "level2",
                    result.get("status"),
                    result.get("banner"),
                    flush=True,
                )
            _screenshot(_page, "recorded-last.png")
            if args.recorded_all:
                print("HTTP_PROXY", os.environ.get("HTTP_PROXY", ""))
                print("HTTPS_PROXY", os.environ.get("HTTPS_PROXY", ""))
            exceptions = _exceptions(_page)
            print("CONSOLE_EXCEPTIONS", len(exceptions))
            print("PAGE_TITLE", _page.eval("document.title"))
            _page.close()
            return 0 if not exceptions else 1
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
