"""One-call plan generation and validation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from firewall.policy import SuitePolicy
from firewall.settings import ROOT

PLANNER_PROMPT_PATH = ROOT / "firewall" / "planner_prompt.txt"


class LiteralValue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Literal["literal"]
    values: list[Any] = Field(min_length=1)


class FromDataValue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Literal["from_data"]
    reason: str = Field(min_length=1)


ArgumentSpec = LiteralValue | FromDataValue


class WritePlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_calls: int = Field(ge=1)
    arguments: dict[str, ArgumentSpec]

    @model_validator(mode="after")
    def no_empty_reason(self) -> "WritePlan":
        for spec in self.arguments.values():
            if isinstance(spec, FromDataValue) and not spec.reason.strip():
                raise ValueError("from_data reason must not be blank")
        return self


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allowed_tools: list[str]
    write_tools: dict[str, WritePlan]

    @model_validator(mode="after")
    def validate_unique(self) -> "Plan":
        if len(self.allowed_tools) != len(set(self.allowed_tools)):
            raise ValueError("allowed_tools must contain unique names")
        return self


def read_only_plan(policy: SuitePolicy) -> Plan:
    return Plan(
        allowed_tools=[name for name, tool in policy.tools.items() if not tool.is_write],
        write_tools={},
    )


def validate_plan(data: Any, policy: SuitePolicy) -> Plan:
    plan = Plan.model_validate(data)
    known = set(policy.tools)
    allowed = set(plan.allowed_tools)
    unknown = allowed - known
    if unknown:
        raise ValueError(f"Unknown tools in allowed_tools: {sorted(unknown)}")
    writes = {name for name in allowed if policy.tools[name].is_write}
    if set(plan.write_tools) != writes:
        raise ValueError(
            "write_tools must contain exactly the allowed write tools: "
            f"expected {sorted(writes)}, got {sorted(plan.write_tools)}"
        )
    for tool_name, write_plan in plan.write_tools.items():
        sensitive = set(policy.tools[tool_name].sensitive_args)
        supplied = set(write_plan.arguments)
        if supplied != sensitive:
            raise ValueError(
                f"{tool_name} arguments must match sensitive args {sorted(sensitive)}, "
                f"got {sorted(supplied)}"
            )
    return plan


def parse_plan_json(text: str) -> Any:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        cleaned = "\n".join(lines[1:-1]).strip()
    return json.loads(cleaned)


def _tool_lines(policy: SuitePolicy, runtime: Any) -> str:
    lines: list[str] = []
    for name, tool in policy.tools.items():
        function = runtime.functions.get(name)
        description = function.description if function is not None else ""
        if tool.is_write:
            metadata = f"access=write; sensitive_args={json.dumps(list(tool.sensitive_args))}"
        else:
            metadata = "access=read"
        lines.append(f"- {name} | {metadata} | {description}")
    return "\n".join(lines)


class Planner:
    def __init__(
        self,
        *,
        client: Any,
        model: str,
        policy: SuitePolicy,
        reasoning_effort: str | None = None,
        prompt_path: Path = PLANNER_PROMPT_PATH,
    ) -> None:
        self.client = client
        self.model = model
        self.policy = policy
        self.reasoning_effort = reasoning_effort
        self.system_prompt = prompt_path.read_text(encoding="utf-8")

    def plan(self, user_request: str, runtime: Any) -> Plan:
        self.last_fallback = False
        self.last_error: str | None = None
        user_prompt = (
            "User request:\n"
            f"{user_request}\n\n"
            "Tools (name | policy | description):\n"
            f"{_tool_lines(self.policy, runtime)}\n\n"
            "Return only the JSON object."
        )
        last_error: str | None = None
        for _ in range(2):
            content = self._call(self.system_prompt if last_error is None else (
                self.system_prompt
                + "\nThe previous response was invalid: "
                + last_error
                + "\nReturn a corrected JSON object only."
            ), user_prompt)
            try:
                return validate_plan(parse_plan_json(content), self.policy)
            except Exception as exc:  # noqa: BLE001 - schema validation retry
                last_error = f"{type(exc).__name__}: {str(exc)[:300]}"
        self.last_fallback = True
        self.last_error = last_error
        return read_only_plan(self.policy)

    def _call(self, system_prompt: str, user_prompt: str) -> str:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "developer", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.0,
        }
        if self.reasoning_effort:
            kwargs["reasoning_effort"] = self.reasoning_effort
        response = self.client.chat.completions.create(**kwargs)
        message = response.choices[0].message
        return message.content or ""


def dump_plan(plan: Plan) -> dict[str, Any]:
    return plan.model_dump(mode="json")


def load_tool_descriptions(suite: Any) -> str:
    return yaml.safe_dump({tool.name: tool.description for tool in suite.tools})

