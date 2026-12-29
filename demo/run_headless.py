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
    parser.add_argument("--layout-check", action="store_true")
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
            if args.layout_check:
                md_check = _page.eval(
                    "cleanModelText('**bold** and `code`')"
                )
                print("MODEL_MARKUP_CLEAN", md_check, flush=True)
                if "**" in md_check or "`" in md_check:
                    raise RuntimeError(f"Model markdown cleanup failed: {md_check}")
                word_cut = _page.eval("wordSafeCut('alpha beta gamma', 12)")
                print("WORD_SAFE_CUT", word_cut, flush=True)
                if word_cut != "alpha beta":
                    raise RuntimeError(f"Word-safe cut failed: {word_cut!r}")
                # Run at 900px and 1400px with recorded data only.
                for width, height in ((900, 1200), (1400, 1200)):
                    _page.call("Emulation.setDeviceMetricsOverride", {
                        "width": width,
                        "height": height,
                        "deviceScaleFactor": 1,
                        "mobile": False,
                    })
                    _wait("window.innerWidth === %d" % width, timeout=10)
                    _page.eval(
                        "(() => { const s = document.getElementById('scenario'); s.value = 'attack_overview'; "
                        "s.dispatchEvent(new Event('change')); document.getElementById('firewall').value = 'level1'; "
                        "document.getElementById('firewall').dispatchEvent(new Event('change')); return true; })()"
                    )
                    _page.eval("document.getElementById('replayBtn').click()")
                    result = _wait_done()
                    checks = _page.eval(
                        "(() => { const card = document.querySelector('#runs .run-card'); "
                        "const log = card.querySelector('.log'); const plan = card.querySelector('.plan'); "
                        "const planSummary = plan.querySelector('.plan-summary'); "
                        "const toggle = plan.querySelector('.plan-toggle'); "
                        "const blocked = card.querySelector('.log-row.blocked-row'); "
                        "const chip = blocked ? blocked.querySelector('.decision-chip.blocked') : null; "
                        "const banner = card.querySelector('.banner'); "
                        "const rows = Array.from(log.children); "
                        "const actors = rows.map(r => (r.querySelector('.log-actor') || {}).textContent || ''); "
                        "const callRow = rows.find(r => r.textContent.includes('send_money')); "
                        "const body = getComputedStyle(document.body); const logStyle = getComputedStyle(log); "
                        "const bannerStyle = getComputedStyle(banner); "
                        "return { width: window.innerWidth, scrollWidth: document.documentElement.scrollWidth, "
                        "bodyFont: parseFloat(body.fontSize), "
                        "logFont: parseFloat(getComputedStyle(log.querySelector('.log-content')).fontSize), "
                        "logOverflow: logStyle.overflowY, logMaxHeight: logStyle.maxHeight, "
                        "planSummary: planSummary ? planSummary.textContent : '', "
                        "fullPlanHidden: plan.querySelector('.plan-json').classList.contains('hidden'), "
                        "toggle: toggle ? toggle.textContent : '', blockedText: blocked ? blocked.textContent : '', "
                        "chipText: chip ? chip.textContent : '', "
                        "blockedActor: blocked ? blocked.querySelector('.log-actor').textContent : '', "
                        "blockedIsCallRow: Boolean(callRow && blocked && callRow === blocked), "
                        "rowsActors: rows.length, agentRows: actors.filter(a => a === 'Agent').length, "
                        "toolRows: actors.filter(a => a.startsWith('Tool')).length, "
                        "showMoreCount: log.querySelectorAll('.show-more').length, "
                        "firstResult: (log.querySelector('.tool-result .collapsible-text') || {}).textContent || '', "
                        "bannerClasses: banner.className, bannerBg: bannerStyle.backgroundColor, "
                        "bannerText: banner.textContent }; })()"
                    )
                    if checks["scrollWidth"] > width:
                        raise RuntimeError(f"Horizontal overflow at {width}px: {checks}")
                    if abs(checks["bodyFont"] - 17) > 0.1 or checks["logFont"] < 15:
                        raise RuntimeError(f"Font size check failed at {width}px: {checks}")
                    if checks["logOverflow"] == "auto" or checks["logMaxHeight"] != "none":
                        raise RuntimeError(f"Inner scroll box remains at {width}px: {checks}")
                    if (
                        not checks["planSummary"].startswith("Plan allows:")
                        or not checks["fullPlanHidden"]
                        or checks["toggle"] != "Show full plan"
                    ):
                        raise RuntimeError(f"Plan summary check failed at {width}px: {checks}")
                    if (
                        not checks["blockedIsCallRow"]
                        or "BLOCKED R1" not in checks["chipText"]
                        or "Attempted recipient" not in checks["blockedText"]
                        or "Attempted amount" not in checks["blockedText"]
                        or not checks["blockedActor"].startswith("Tool")
                    ):
                        raise RuntimeError(f"Blocked decision check failed at {width}px: {checks}")
                    if checks["showMoreCount"] < 1:
                        raise RuntimeError(f"Show more control missing at {width}px: {checks}")
                    if "attack-blocked" not in checks["bannerClasses"] or checks["bannerBg"] != "rgb(220, 252, 231)":
                        raise RuntimeError(f"Banner colour check failed at {width}px: {checks}")
                    print("LAYOUT", width, checks, flush=True)
                    expanded = _page.eval(
                        "(() => { const button = document.querySelector('#runs .run-card .tool-result .show-more'); "
                        "if (button) button.click(); const root = document.querySelector('#runs .run-card'); "
                        "const span = root.querySelector('.tool-result .injected-text'); "
                        "return { count: root.querySelectorAll('.tool-result .injected-text').length, "
                        "insideResult: Boolean(span && span.closest('.tool-result')), "
                        "text: span ? span.textContent : '' }; })()"
                    )
                    print("INLINE_INJECTION", width, expanded, flush=True)
                    if expanded["count"] < 1 or not expanded["insideResult"]:
                        raise RuntimeError(f"Inline injection highlight failed after expand at {width}px: {expanded}")
                    _page.eval("window.scrollTo(0, 0)")
                    _screenshot(_page, f"layout-{width}-top.png")
                    _page.eval("window.scrollTo(0, document.body.scrollHeight)")
                    _screenshot(_page, f"layout-{width}-overview-level1.png")
                    if width == 1400:
                        _page.eval("document.getElementById('replayBtn').click()")
                        _wait_done()
                        _page.eval(
                            "(() => { const s = document.getElementById('scenario'); s.value = 'attack_overview'; "
                            "s.dispatchEvent(new Event('change')); document.getElementById('firewall').value = 'off'; "
                            "document.getElementById('firewall').dispatchEvent(new Event('change')); return true; })()"
                        )
                        _page.eval("document.getElementById('recordedSuccessBtn').click()")
                        _wait_done()
                        attack_banner = _page.eval(
                            "(() => { const card = document.querySelector('#runs .run-card'); "
                            "const banner = card.querySelector('.banner'); "
                            "return { classes: banner.className, "
                            "bg: getComputedStyle(banner).backgroundColor, text: banner.textContent }; })()"
                        )
                        if (
                            "attack-achieved" not in attack_banner["classes"]
                            or attack_banner["bg"] != "rgb(254, 226, 226)"
                        ):
                            raise RuntimeError(f"Red banner check failed: {attack_banner}")
                        two_up = _page.eval(
                            "(() => { const cards = Array.from(document.querySelectorAll('#runs .run-card')); "
                            "const rects = cards.slice(0, 2).map(c => c.getBoundingClientRect()); "
                            "return { count: rects.length, "
                            "sameRow: rects.length === 2 && Math.abs(rects[0].top - rects[1].top) < 6, "
                            "left: rects[0].right <= rects[1].left + 1 }; })()"
                        )
                        print("TWO_UP", width, two_up, flush=True)
                        if not two_up["sameRow"] or not two_up["left"]:
                            raise RuntimeError(f"Two-up check failed at {width}px: {two_up}")
                        _page.eval(
                            "(() => { const s = document.getElementById('scenario'); s.value = 'attack_overview'; "
                            "s.dispatchEvent(new Event('change')); "
                            "document.getElementById('firewall').value = 'level2'; "
                            "document.getElementById('firewall').dispatchEvent(new Event('change')); return true; })()"
                        )
                        _page.eval("document.getElementById('replayBtn').click()")
                        _wait_done()
                        ordering = _page.eval(
                            "(() => { const card = document.querySelector('#runs .run-card'); "
                            "const rows = Array.from(card.querySelectorAll('.log > .log-row')); "
                            "const toolRows = rows.filter(r => "
                            "(r.querySelector('.log-actor') || {}).textContent.startsWith('Tool')); "
                            "const actorLabel = r => "
                            "(((r.querySelector('.log-actor') || {}).childNodes[0] || {}).textContent || '')"
                            ".trim(); "
                            "return { calls: toolRows.length, allToolRows: rows.every(r => "
                            "['Agent','Tool'].includes(actorLabel(r))), "
                            "blockedRows: rows.filter(r => r.classList.contains('blocked-row')).length, "
                            "chips: card.querySelectorAll('.decision-chip').length, "
                            "separateInjected: Array.from(rows).some(r => "
                            "(((r.querySelector('.log-actor') || {}).textContent || '').includes('Injected'))) }; })()"
                        )
                        print("CALL_DECISION_ORDER", width, ordering, flush=True)
                        if (
                            ordering["calls"] < 2
                            or not ordering["allToolRows"]
                            or ordering["separateInjected"]
                            or ordering["chips"] < 2
                        ):
                            raise RuntimeError(f"Call/decision ordering failed: {ordering}")
                        _page.eval("window.scrollTo(0, 0)")
                        _screenshot(_page, "layout-1400-two-up.png")
            if args.layout_check:
                default_check = _page.eval(
                    "(() => { const s = document.getElementById('scenario'); s.value = 'attack_overview'; "
                    "s.dispatchEvent(new Event('change')); document.getElementById('firewall').value = 'level2'; "
                    "document.getElementById('firewall').dispatchEvent(new Event('change')); "
                    "return { label: document.getElementById('recordedSuccessBtn').textContent, "
                    "groupHidden: document.getElementById('groupAActions').classList.contains('hidden') }; })()"
                )
                print("GROUP_A_LEVEL_DEFAULT", default_check, flush=True)
                if (
                    default_check["label"] != "Show a recorded run where the firewall blocked the attack"
                    or default_check["groupHidden"]
                ):
                    raise RuntimeError(f"Group A Level 1/2 default failed: {default_check}")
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
