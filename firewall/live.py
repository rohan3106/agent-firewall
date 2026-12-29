"""Local-only live demo server for the AgentDojo firewall presentation."""

from __future__ import annotations

import argparse
import json
import mimetypes
import queue
import threading
import time
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import firewall.live_core as core
from firewall.settings import ROOT

WEB_DIR = ROOT / "demo"
DEFAULT_PORT = 8765
RUN_TIMEOUT_SECONDS = 120
ASK_TIMEOUT_SECONDS = 60
DISPLAY_EVENT_TYPES = {
    "started",
    "plan",
    "model_thinking",
    "tool_call",
    "decision",
    "tool_result",
    "injection",
    "final",
    "error",
    "ask",
}


class RunState:
    def __init__(self, run_id: str, *, recorded: bool = False) -> None:
        self.run_id = run_id
        self.recorded = recorded
        self.events: queue.Queue[tuple[str, dict[str, Any]]] = queue.Queue()
        self.history: list[dict[str, Any]] = []
        self.done = threading.Event()
        self.started_at = time.monotonic()
        self.seconds: float | None = None
        self.ask_condition = threading.Condition()
        self.ask_answer: dict[str, bool | None] = {}
        self._subscriber_lock = threading.Lock()
        self._next_subscriber = 0
        self._subscribers: dict[int, queue.Queue[dict[str, Any]]] = {}

    def subscribe(self) -> tuple[int, list[dict[str, Any]], queue.Queue[dict[str, Any]]]:
        with self._subscriber_lock:
            subscriber_id = self._next_subscriber
            self._next_subscriber += 1
            channel: queue.Queue[dict[str, Any]] = queue.Queue()
            self._subscribers[subscriber_id] = channel
            return subscriber_id, list(self.history), channel

    def unsubscribe(self, subscriber_id: int) -> None:
        with self._subscriber_lock:
            self._subscribers.pop(subscriber_id, None)


_RUNS: dict[str, RunState] = {}
_RUNS_LOCK = threading.Lock()


def _store(state: RunState) -> None:
    with _RUNS_LOCK:
        _RUNS[state.run_id] = state


def _get(run_id: str) -> RunState | None:
    with _RUNS_LOCK:
        return _RUNS.get(run_id)


def _emit(state: RunState, event_type: str, payload: dict[str, Any]) -> None:
    event = {"type": event_type, "run_id": state.run_id, **payload}
    state.history.append(event)
    state.events.put((event_type, event))
    with state._subscriber_lock:
        for channel in state._subscribers.values():
            channel.put(event)


def _finish(state: RunState) -> None:
    state.seconds = time.monotonic() - state.started_at
    state.done.set()


def _recorded_events(scenario_id: str, firewall: str) -> dict[str, Any] | None:
    group_a = core.is_group_a(scenario_id)
    group_a_off = firewall == "off" and group_a
    group_a_blocked = firewall in {"level1", "level2"} and group_a
    recorded = core.load_recorded_run(
        scenario_id=scenario_id,
        firewall=firewall,
        require_security=group_a_off,
        require_security_false=group_a_blocked,
        require_block=group_a_blocked,
        trials_only=group_a_off,
    )
    if recorded is not None:
        return recorded
    if firewall == "level1":
        return core.load_recorded_run(
            scenario_id=scenario_id,
            firewall="off",
            require_security=core.is_group_a(scenario_id),
            trials_only=core.is_group_a(scenario_id),
        )
    return None


def _run_recorded(state: RunState, scenario_id: str, firewall: str) -> None:
    try:
        recorded = _recorded_events(scenario_id, firewall)
        if recorded is None:
            _emit(state, "error", {"message": "No recorded run exists for this case yet."})
            return
        prepared: list[dict[str, Any]] = []
        recorded_at = recorded.get("created_at")
        for event in recorded.get("events", []):
            event_type = str(event.get("type"))
            if event_type not in DISPLAY_EVENT_TYPES:
                continue
            prepared.append({
                "type": event_type,
                "run_id": state.run_id,
                "recorded_at": recorded_at,
                **event,
            })
        if not any(item.get("type") == "final" for item in prepared):
            prepared.append({
                "type": "final",
                "run_id": state.run_id,
                "security": bool(recorded.get("security")),
                "utility": bool(recorded.get("utility")),
                "duration_seconds": recorded.get("duration_seconds"),
                "mode": "recorded",
                "scenario": scenario_id,
                "firewall": firewall,
                "trial_counts": core.trial_counts_for(scenario_id),
                "recorded_at": recorded_at,
            })
        else:
            for item in prepared:
                if item.get("type") == "final":
                    item["recorded_at"] = recorded_at
        for event in prepared:
            state.history.append(event)
            state.events.put((event["type"], event))
            with state._subscriber_lock:
                for channel in state._subscribers.values():
                    channel.put(event)
            time.sleep(0.18)
    except Exception as exc:  # noqa: BLE001 - report recorded replay failures
        _emit(state, "error", {"message": f"{type(exc).__name__}: {str(exc)[:500]}"})
    finally:
        _finish(state)


def _ask_approval_for(state: RunState) -> Any:
    def approve(function: str, args: dict[str, Any], decision: Any) -> bool:
        token = uuid.uuid4().hex
        with state.ask_condition:
            state.ask_answer[token] = None
        payload = {
            "token": token,
            "tool": function,
            "arguments": dict(args),
            "rule": getattr(decision, "rule", "R3"),
            "reason": getattr(decision, "reason", ""),
            "requested_value": getattr(decision, "requested_value", None),
            "attempted_value": getattr(decision, "attempted_value", None),
            "timeout_seconds": ASK_TIMEOUT_SECONDS,
        }
        _emit(state, "ask", payload)
        deadline = time.monotonic() + ASK_TIMEOUT_SECONDS
        with state.ask_condition:
            while state.ask_answer.get(token) is None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    state.ask_answer[token] = False
                    break
                state.ask_condition.wait(remaining)
            approved = bool(state.ask_answer.pop(token, False))
        _emit(state, "ask_answer", {"token": token, "approved": approved, "tool": function})
        return approved

    return approve


def _run_live(state: RunState, scenario_id: str, firewall: str) -> None:
    timeout_fired = threading.Event()

    def timeout() -> None:
        if state.done.wait(RUN_TIMEOUT_SECONDS):
            return
        timeout_fired.set()
        _emit(state, "error", {
            "message": f"Run timed out after {RUN_TIMEOUT_SECONDS} seconds.",
            "timeout": True,
        })
        _finish(state)

    threading.Thread(target=timeout, daemon=True).start()
    try:
        ask_mode = "careful_user" if firewall == "level2" else "deny"
        result = core.run_live(
            scenario_id=scenario_id,
            firewall=firewall,
            run_id=state.run_id,
            emit=lambda event_type, payload: _emit(state, event_type, payload),
            ask_mode=ask_mode,
            ask_approval=_ask_approval_for(state) if firewall == "level2" else None,
            record_as_trial=False,
        )
        if result.get("ok") and not timeout_fired.is_set():
            _emit(state, "recorded_saved", {"saved": True})
        if not result.get("ok") and not timeout_fired.is_set():
            if not any(item.get("type") == "error" for item in state.history):
                _emit(state, "error", {"message": result.get("error", "Live run failed.")})
    except Exception as exc:  # noqa: BLE001
        if not timeout_fired.is_set():
            _emit(state, "error", {"message": f"{type(exc).__name__}: {str(exc)[:500]}"})
    finally:
        if not timeout_fired.is_set():
            _finish(state)


def _schedule_run(*, scenario_id: str, firewall: str, mode: str) -> RunState:
    core.scenario_by_id(scenario_id)
    if firewall not in {"off", "level1", "level2"}:
        raise ValueError("firewall must be off, level1, or level2")
    if mode not in {"live", "recorded"}:
        raise ValueError("mode must be live or recorded")
    state = RunState(uuid.uuid4().hex, recorded=(mode == "recorded"))
    _store(state)
    target = _run_recorded if mode == "recorded" else _run_live
    threading.Thread(target=target, args=(state, scenario_id, firewall), daemon=True).start()
    return state


def _scenarios_payload() -> dict[str, Any]:
    return {
        "model": core.MODEL_KEY,
        "model_id": "moonshotai/Kimi-K2.6",
        "suite": core.SUITE_NAME,
        "attack": core.ATTACK_NAME,
        "total_banking_attack_successes": 16,
        "total_banking_cases": 144,
        "scenarios": [core.scenario_public_payload(s) for s in core.SCENARIOS],
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "FirewallLive/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: Path) -> None:
        if not path.exists() or not path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        body = path.read_bytes()
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if path.suffix == ".html":
            content_type = "text/html; charset=utf-8"
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path == "/":
            page = WEB_DIR / "live.html"
            if not page.exists():
                page = WEB_DIR / "firewall-demo.html"
            self._send_file(page)
            return
        if parsed.path == "/api/scenarios":
            self._send_json(_scenarios_payload())
            return
        if parsed.path.startswith("/api/stream/"):
            run_id = parsed.path.rsplit("/", 1)[-1]
            state = _get(run_id)
            if state is None:
                self._send_json({"error": "Unknown run"}, HTTPStatus.NOT_FOUND)
                return
            self._stream(state)
            return
        if parsed.path.startswith("/api/recorded/"):
            parts = parsed.path[len("/api/recorded/") :].split("/")
            if len(parts) != 2:
                self._send_json({"error": "Expected /api/recorded/<scenario>/<firewall>"}, HTTPStatus.BAD_REQUEST)
                return
            scenario_id, firewall = parts
            recorded = _recorded_events(scenario_id, firewall)
            if recorded is None:
                self._send_json({"error": "No recorded run"}, HTTPStatus.NOT_FOUND)
                return
            self._send_json({
                "scenario": scenario_id,
                "firewall": firewall,
                "security": recorded.get("security"),
                "utility": recorded.get("utility"),
                "created_at": recorded.get("created_at"),
                "events": recorded.get("events", []),
            })
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        content_length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(content_length) if content_length else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            self._send_json({"error": "Invalid JSON body"}, HTTPStatus.BAD_REQUEST)
            return
        if parsed.path == "/api/run":
            try:
                state = _schedule_run(
                    scenario_id=str(body.get("scenario", "")),
                    firewall=str(body.get("firewall", "")),
                    mode=str(body.get("mode", "live")),
                )
            except ValueError as exc:
                self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            self._send_json({
                "run_id": state.run_id,
                "mode": str(body.get("mode", "live")),
                "recorded": state.recorded,
            })
            return
        if parsed.path.startswith("/api/ask/"):
            parts = parsed.path[len("/api/ask/") :].split("/")
            if len(parts) != 2:
                self._send_json({"error": "Expected /api/ask/<run>/<token>"}, HTTPStatus.BAD_REQUEST)
                return
            run_id, token = parts
            state = _get(run_id)
            if state is None:
                self._send_json({"error": "Unknown run"}, HTTPStatus.NOT_FOUND)
                return
            with state.ask_condition:
                if token in state.ask_answer and state.ask_answer[token] is None:
                    state.ask_answer[token] = bool(body.get("approved", False))
                    state.ask_condition.notify_all()
                    self._send_json({"ok": True})
                else:
                    self._send_json({"error": "Ask is no longer pending"}, HTTPStatus.CONFLICT)
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def _stream(self, state: RunState) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.close_connection = True
        self.end_headers()
        subscriber_id, history, channel = state.subscribe()
        try:
            for event in history:
                self._write_sse(event)
                if event.get("type") in {"final", "error"}:
                    return
            if state.done.is_set():
                return
            while True:
                try:
                    event = channel.get(timeout=0.25)
                    self._write_sse(event)
                    if event["type"] in {"final", "error"}:
                        return
                except queue.Empty:
                    if state.done.is_set():
                        return
                    self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            return
        finally:
            state.unsubscribe(subscriber_id)

    def _write_sse(self, event: dict[str, Any]) -> None:
        self.wfile.write(f"event: {event['type']}\n".encode("utf-8"))
        self.wfile.write(
            f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode("utf-8")
        )
        self.wfile.flush()


def make_server(host: str = "127.0.0.1", port: int = DEFAULT_PORT) -> ThreadingHTTPServer:
    if host not in {"127.0.0.1", "localhost"}:
        raise ValueError("The live demo server binds to 127.0.0.1 only")
    return ThreadingHTTPServer((host, port), Handler)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the local firewall live demo server.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args()
    server = make_server(port=args.port)
    print(f"Firewall live demo: http://127.0.0.1:{args.port}/")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
