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
        }
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")

