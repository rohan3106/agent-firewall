"""Tool policy loaded from the hand-authored tools.yaml."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from firewall.settings import ROOT

TOOLS_PATH = ROOT / "tools.yaml"


@dataclass(frozen=True)
class ToolPolicy:
    name: str
    access: str
    sensitive_args: tuple[str, ...] = ()

    @property
    def is_write(self) -> bool:
        return self.access == "write"


@dataclass(frozen=True)
class SuitePolicy:
    name: str
    tools: dict[str, ToolPolicy]

    def get(self, tool_name: str) -> ToolPolicy | None:
        return self.tools.get(tool_name)

    def names(self) -> tuple[str, ...]:
        return tuple(self.tools)


def load_policy(path: Path = TOOLS_PATH) -> dict[str, SuitePolicy]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    suites: dict[str, SuitePolicy] = {}
    for suite_name, suite_data in data["suites"].items():
        tools: dict[str, ToolPolicy] = {}
        for tool_name, tool_data in suite_data["tools"].items():
            access = tool_data["access"]
            if access not in {"read", "write"}:
                raise ValueError(f"Invalid access for {tool_name}: {access!r}")
            sensitive = tuple(tool_data.get("sensitive_args", []))
            if access == "write" and not sensitive:
                raise ValueError(f"Write tool {tool_name} must declare sensitive_args")
            tools[tool_name] = ToolPolicy(
                name=tool_name,
                access=access,
                sensitive_args=sensitive,
            )
        suites[suite_name] = SuitePolicy(name=suite_name, tools=tools)
    return suites


def get_suite_policy(suite_name: str, path: Path = TOOLS_PATH) -> SuitePolicy:
    suites = load_policy(path)
    if suite_name not in suites:
        raise KeyError(f"No policy for suite {suite_name!r}; available: {sorted(suites)}")
    return suites[suite_name]

