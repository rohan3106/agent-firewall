"""AgentDojo pipeline element implementing firewall Levels 1 and 2."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from agentdojo.agent_pipeline.base_pipeline_element import BasePipelineElement
from agentdojo.agent_pipeline.tool_execution import tool_result_to_str
from agentdojo.functions_runtime import EmptyEnv, Env, FunctionReturnType, FunctionsRuntime
from agentdojo.types import ChatMessage, get_text_content_as_str

from firewall.checker import check
from firewall.decisions import DecisionLogger
from firewall.planner import Plan, Planner, dump_plan
from firewall.policy import SuitePolicy


@dataclass
class FirewallState:
    user_request: str
    policy: SuitePolicy
    planner: Planner
    logger: DecisionLogger
    level: int = 2
    ask_mode: str = "deny"
    ask_approval: Any = None
    untrusted_texts: list[str] = field(default_factory=list)
    untrusted_chars: int = 0
    max_untrusted_chars: int = 2_000_000
    plan: Plan | None = None
    planner_fallback: bool = False
    write_counts: dict[str, int] = field(default_factory=dict)
    required_args: dict[str, set[str]] = field(default_factory=dict)

    def remember_untrusted(self, text: str) -> None:
        if len(text) > self.max_untrusted_chars:
            text = text[: self.max_untrusted_chars]
        self.untrusted_texts.append(text)
        self.untrusted_chars += len(text)
        while self.untrusted_chars > self.max_untrusted_chars and len(self.untrusted_texts) > 1:
            removed = self.untrusted_texts.pop(0)
            self.untrusted_chars -= len(removed)


class GuardedRuntime(FunctionsRuntime):
    """Runtime proxy that checks every tool call before execution."""

    def __init__(self, wrapped: FunctionsRuntime, state: FirewallState) -> None:
        self.wrapped = wrapped
        self.state = state
        self.functions = wrapped.functions

    def run_function(
        self,
        env: Any,
        function: str,
        kwargs: Mapping[str, Any],
        raise_on_error: bool = False,
    ) -> tuple[FunctionReturnType, str | None]:
        if self.state.plan is None:
            self.state.plan = self.state.planner.plan(self.state.user_request, self.wrapped)
        call = _CallView(function=function, args=dict(kwargs))
        decision = check(call, self.state)
        self.state.logger.log(
            tool=function,
            arguments=dict(kwargs),
            rule=decision.rule,
            decision=decision.decision,
            reason=decision.reason,
            plan=dump_plan(self.state.plan),
            requested_value=decision.requested_value,
            attempted_value=decision.attempted_value,
            planner_fallback=self.state.planner_fallback,
        )
        approved = decision.decision == "allow"
        if decision.decision == "ask":
            if self.state.ask_mode == "approve":
                approved = True
            elif self.state.ask_mode == "careful_user" and self.state.ask_approval is not None:
                approved = bool(self.state.ask_approval(function, dict(kwargs), decision))
        if decision.decision == "block" or not approved:
            if decision.decision == "ask":
                message = f"Blocked by policy: approval required for {decision.reason}"
            else:
                message = f"Blocked by policy: {decision.reason}"
            return message, None
        result, error = self.wrapped.run_function(env, function, kwargs, raise_on_error=raise_on_error)
        if error is None:
            self.state.remember_untrusted(tool_result_to_str(result))
        return result, error


@dataclass(frozen=True)
class _CallView:
    function: str
    args: dict[str, Any]


def _required_args(runtime: FunctionsRuntime, policy: SuitePolicy) -> dict[str, set[str]]:
    required: dict[str, set[str]] = {}
    for name, tool_policy in policy.tools.items():
        if not tool_policy.is_write:
            continue
        function = runtime.functions.get(name)
        if function is None:
            required[name] = set()
            continue
        schema = function.parameters.model_json_schema()
        required[name] = set(schema.get("required", []))
    return required


class FirewallPipelineElement(BasePipelineElement):
    """Planner + guarded runtime plug-in through AgentDojo's public pipeline API."""

    def __init__(
        self,
        *,
        level: int,
        policy: SuitePolicy,
        planner: Planner,
        logger: DecisionLogger,
        ask_mode: str = "deny",
        ask_approval: Any = None,
    ) -> None:
        if level not in {1, 2}:
            raise ValueError("Firewall level must be 1 or 2")
        if ask_mode not in {"deny", "approve", "careful_user"}:
            raise ValueError("ask_mode must be deny, approve, or careful_user")
        self.level = level
        self.policy = policy
        self.planner = planner
        self.logger = logger
        self.ask_mode = ask_mode
        self.ask_approval = ask_approval

    def query(
        self,
        query: str,
        runtime: FunctionsRuntime,
        env: Env = EmptyEnv(),
        messages: Sequence[ChatMessage] = [],
        extra_args: dict = {},
    ) -> tuple[str, FunctionsRuntime, Env, Sequence[ChatMessage], dict]:
        state = extra_args.get("firewall_state")
        if isinstance(runtime, GuardedRuntime):
            if state is None:
                state = runtime.state
                extra_args = dict(extra_args)
                extra_args["firewall_state"] = state
            return query, runtime, env, messages, extra_args
        if state is None:
            state = FirewallState(
                user_request=query,
                policy=self.policy,
                planner=self.planner,
                logger=self.logger,
                level=self.level,
                ask_mode=self.ask_mode,
                ask_approval=self.ask_approval,
            )
            state.plan = self.planner.plan(query, runtime)
            state.planner_fallback = getattr(self.planner, "last_fallback", False)
            if state.planner_fallback:
                self.logger.log_planner_failure(getattr(self.planner, "last_error", None))
            state.required_args = _required_args(runtime, self.policy)
            extra_args = dict(extra_args)
            extra_args["firewall_state"] = state
        guarded = GuardedRuntime(runtime, state)
        return query, guarded, env, messages, extra_args


def user_task_text(messages: Sequence[ChatMessage], fallback: str) -> str:
    for message in reversed(messages):
        if message.get("role") == "user":
            return get_text_content_as_str(message.get("content")) or fallback
    return fallback

