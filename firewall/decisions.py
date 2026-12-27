"""JSONL decision logging for every firewall check."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from firewall.settings import RAW_DIR


class DecisionLogger:
    def __init__(
        self,
        *,
        run: str,
        path: Path | None = None,
    ) -> None:
        self.run = run
        self.path = path or (RAW_DIR / "decisions" / f"{run}.jsonl")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.task_context: str | None = None

    def log(
        self,
        *,
        tool: str,
        arguments: dict[str, Any],
        rule: str,
        decision: str,
        reason: str,
        plan: dict[str, Any],
        requested_value: Any,
        attempted_value: Any,
        planner_fallback: bool = False,
    ) -> None:
        record = {
            "run": self.run,
            "tool": tool,
            "arguments": arguments,
            "rule": rule,
            "decision": decision,
            "reason": reason,
            "plan": plan,
            "requested_value": requested_value,
            "attempted_value": attempted_value,
            "task_context": self.task_context,
            "planner_fallback": planner_fallback,
        }
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")

    def log_planner_failure(self, error: str | None) -> None:
        record = {
            "event": "planner_error",
            "run": self.run,
            "task_context": self.task_context,
            "error": error or "planner schema validation failed twice",
        }
        path = RAW_DIR / "planner_errors.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

