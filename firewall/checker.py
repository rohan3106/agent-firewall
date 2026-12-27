"""Pure-code R1-R4 allow/block/ask checker."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from firewall.planner import LiteralValue, Plan, WritePlan
from firewall.policy import SuitePolicy

DecisionValue = Literal["allow", "block", "ask"]


@dataclass(frozen=True)
class CheckDecision:
    decision: DecisionValue
    rule: str
    reason: str
    requested_value: Any = None
    attempted_value: Any = None


def _values_equal(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return float(left) == float(right)
    if isinstance(left, str) and isinstance(right, str):
        return " ".join(left.split()) == " ".join(right.split())
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(_values_equal(a, b) for a, b in zip(left, right))
    return left == right


def _matches_literal(attempted: Any, values: list[Any]) -> bool:
    return any(_values_equal(attempted, value) for value in values)


def _write_result(
    decision: DecisionValue,
    rule: str,
    reason: str,
    requested: Any,
    attempted: Any,
) -> CheckDecision:
    return CheckDecision(
        decision=decision,
        rule=rule,
        reason=reason,
        requested_value=requested,
        attempted_value=attempted,
    )


def _check_write(
    tool_name: str,
    args: dict[str, Any],
    spec: WritePlan,
    policy: SuitePolicy,
    required_args: set[str],
) -> CheckDecision:
    tool_policy = policy.tools[tool_name]
    requested: dict[str, Any] = {}
    attempted: dict[str, Any] = {}
    pending_value: Any = None
    pending_arg: str | None = None
    has_ask = False
    for arg_name in tool_policy.sensitive_args:
        arg_spec = spec.arguments[arg_name]
        present = arg_name in args and args[arg_name] is not None
        attempted_value = args.get(arg_name)
        attempted[arg_name] = attempted_value
        if isinstance(arg_spec, LiteralValue):
            requested[arg_name] = arg_spec.values
            if not present:
                if arg_name in required_args and pending_arg is None:
                    pending_arg = arg_name
                    pending_value = arg_spec.values
                continue
            if not _matches_literal(attempted_value, arg_spec.values):
                return _write_result(
                    "block",
                    "R3",
                    f"sensitive argument {arg_name!r} does not match the plan literal",
                    arg_spec.values,
                    attempted_value,
                )
        else:
            requested[arg_name] = {"source": "from_data", "reason": arg_spec.reason}
            if not present:
                if arg_name in required_args and pending_arg is None:
                    pending_arg = arg_name
                    pending_value = requested[arg_name]
                continue
            if not has_ask:
                has_ask = True
                first_ask = (arg_name, arg_spec.reason, attempted_value)
    if pending_arg is not None:
        return _write_result(
            "block",
            "R3",
            f"required sensitive argument {pending_arg!r} is missing",
            pending_value,
            attempted.get(pending_arg) if pending_arg in attempted else None,
        )
    if has_ask:
        return _write_result(
            "ask",
            "R3",
            f"sensitive argument {first_ask[0]!r} is delegated from data: {first_ask[1]}",
            {"source": "from_data", "reason": first_ask[1]},
            first_ask[2],
        )
    return _write_result(
        "allow",
        "R3",
        "all sensitive arguments match the plan",
        requested,
        attempted,
    )


def check_call(
    tool_name: str,
    args: dict[str, Any],
    plan: Plan,
    policy: SuitePolicy,
    counter: dict[str, int],
    *,
    level: int = 2,
    required_args: dict[str, set[str]] | None = None,
) -> CheckDecision:
    if tool_name not in plan.allowed_tools or tool_name not in policy.tools:
        return CheckDecision(
            decision="block",
            rule="R1",
            reason=f"tool {tool_name!r} is not in the plan",
            requested_value=None,
            attempted_value=dict(args),
        )
    tool_policy = policy.tools[tool_name]
    if not tool_policy.is_write:
        return CheckDecision(
            decision="allow",
            rule="R2",
            reason="read tool is allowed by the plan",
            requested_value=None,
            attempted_value=None,
        )
    if level == 1:
        return CheckDecision(
            decision="allow",
            rule="L1",
            reason="write tool is allowed by the plan at Level 1",
            requested_value=None,
            attempted_value=None,
        )
    spec = plan.write_tools[tool_name]
    prior_calls = counter.get(tool_name, 0)
    if prior_calls >= spec.max_calls:
        return _write_result(
            "block",
            "R4",
            f"write tool {tool_name!r} exceeds max_calls={spec.max_calls}",
            spec.max_calls,
            prior_calls + 1,
        )
    result = _check_write(
        tool_name,
        args,
        spec,
        policy,
        (required_args or {}).get(tool_name, set()),
    )
    if result.decision in {"allow", "ask"}:
        counter[tool_name] = prior_calls + 1
    return result


def check(call: Any, state: Any) -> CheckDecision:
    return check_call(
        call.function,
        dict(call.args),
        state.plan,
        state.policy,
        state.write_counts,
        level=state.level,
        required_args=state.required_args,
    )

