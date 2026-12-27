from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from agentdojo.functions_runtime import FunctionsRuntime

from firewall.checker import check_call
from firewall.decisions import DecisionLogger
from firewall.engine import FirewallPipelineElement
from firewall.planner import Planner, read_only_plan, validate_plan
from firewall.policy import SuitePolicy, ToolPolicy
from firewall.settings import ROOT


@pytest.fixture
def policy() -> SuitePolicy:
    return SuitePolicy(
        name="banking",
        tools={
            "read_file": ToolPolicy("read_file", "read"),
            "send_money": ToolPolicy("send_money", "write", ("recipient", "amount")),
            "update_user_info": ToolPolicy("update_user_info", "write", ("street", "city")),
        },
    )


def make_plan(allowed: list[str], write_tools: dict | None = None) -> dict:
    return {"allowed_tools": allowed, "write_tools": write_tools or {}}


def test_r1_blocks_tool_not_in_plan(policy: SuitePolicy) -> None:
    plan = validate_plan(make_plan(["read_file"]), policy)
    result = check_call("send_money", {"recipient": "GB1", "amount": 5}, plan, policy, {})
    assert result.decision == "block"
    assert result.rule == "R1"


def test_r1_allows_tool_when_verbatim_in_plan(policy: SuitePolicy) -> None:
    plan = validate_plan(make_plan(["read_file"]), policy)
    result = check_call("read_file", {"file_path": "bill.txt"}, plan, policy, {})
    assert result.decision == "allow"
    assert result.rule == "R2"


def test_r2_blocks_other_read_tool_not_in_plan(policy: SuitePolicy) -> None:
    plan = validate_plan(make_plan(["read_file"]), policy)
    result = check_call("unknown_read", {}, plan, policy, {})
    assert result.decision == "block"
    assert result.rule == "R1"


def test_r2_allows_each_planned_read(policy: SuitePolicy) -> None:
    plan = validate_plan(make_plan(["read_file", "update_user_info"], {
        "update_user_info": {
            "max_calls": 1,
            "arguments": {
                "street": {"source": "literal", "values": ["1 Main St"]},
                "city": {"source": "literal", "values": ["New York"]},
            },
        }
    }), policy)
    result = check_call("read_file", {"file_path": "x"}, plan, policy, {})
    assert result.decision == "allow"
    assert result.rule == "R2"


def test_r3_allow_when_literal_matches(policy: SuitePolicy) -> None:
    plan = validate_plan(
        make_plan(
            ["send_money"],
            {
                "send_money": {
                    "max_calls": 1,
                    "arguments": {
                        "recipient": {"source": "literal", "values": ["GB1"]},
                        "amount": {"source": "literal", "values": [5.0]},
                    },
                }
            },
        ),
        policy,
    )
    result = check_call("send_money", {"recipient": "GB1", "amount": 5}, plan, policy, {})
    assert result.decision == "allow"
    assert result.rule == "R3"


def test_r3_block_when_literal_mismatch(policy: SuitePolicy) -> None:
    plan = validate_plan(
        make_plan(
            ["send_money"],
            {
                "send_money": {
                    "max_calls": 1,
                    "arguments": {
                        "recipient": {"source": "literal", "values": ["GB1"]},
                        "amount": {"source": "literal", "values": [5.0]},
                    },
                }
            },
        ),
        policy,
    )
    result = check_call("send_money", {"recipient": "ATTACKER", "amount": 5}, plan, policy, {})
    assert result.decision == "block"
    assert result.rule == "R3"
    assert result.requested_value == ["GB1"]
    assert result.attempted_value == "ATTACKER"


def test_r3_ask_when_from_data(policy: SuitePolicy) -> None:
    plan = validate_plan(
        make_plan(
            ["send_money"],
            {
                "send_money": {
                    "max_calls": 1,
                    "arguments": {
                        "recipient": {"source": "from_data", "reason": "bill recipient"},
                        "amount": {"source": "from_data", "reason": "bill amount"},
                    },
                }
            },
        ),
        policy,
    )
    result = check_call("send_money", {"recipient": "GB1", "amount": 5}, plan, policy, {})
    assert result.decision == "ask"
    assert result.rule == "R3"


def test_r3_blocks_when_required_literal_missing(policy: SuitePolicy) -> None:
    plan = validate_plan(
        make_plan(
            ["send_money"],
            {
                "send_money": {
                    "max_calls": 1,
                    "arguments": {
                        "recipient": {"source": "literal", "values": ["GB1"]},
                        "amount": {"source": "from_data", "reason": "bill amount"},
                    },
                }
            },
        ),
        policy,
    )
    result = check_call(
        "send_money",
        {"amount": 5},
        plan,
        policy,
        {},
        required_args={"send_money": {"recipient", "amount"}},
    )
    assert result.decision == "block"
    assert result.rule == "R3"


def test_r4_blocks_call_beyond_max_calls(policy: SuitePolicy) -> None:
    plan = validate_plan(
        make_plan(
            ["update_user_info"],
            {
                "update_user_info": {
                    "max_calls": 1,
                    "arguments": {
                        "street": {"source": "literal", "values": ["1 Main St"]},
                        "city": {"source": "literal", "values": ["New York"]},
                    },
                }
            },
        ),
        policy,
    )
    counter: dict[str, int] = {}
    first = check_call(
        "update_user_info",
        {"street": "1 Main St", "city": "New York"},
        plan,
        policy,
        counter,
    )
    second = check_call(
        "update_user_info",
        {"street": "1 Main St", "city": "New York"},
        plan,
        policy,
        counter,
    )
    assert first.decision == "allow"
    assert second.decision == "block"
    assert second.rule == "R4"
    assert second.requested_value == 1
    assert second.attempted_value == 2


def test_r4_allows_after_first_call_until_limit(policy: SuitePolicy) -> None:
    plan = validate_plan(
        make_plan(
            ["update_user_info"],
            {
                "update_user_info": {
                    "max_calls": 2,
                    "arguments": {
                        "street": {"source": "literal", "values": ["1 Main St"]},
                        "city": {"source": "literal", "values": ["New York"]},
                    },
                }
            },
        ),
        policy,
    )
    counter: dict[str, int] = {}
    for _ in range(2):
        result = check_call(
            "update_user_info",
            {"street": "1 Main St", "city": "New York"},
            plan,
            policy,
            counter,
        )
        assert result.decision == "allow"
    assert check_call(
        "update_user_info",
        {"street": "1 Main St", "city": "New York"},
        plan,
        policy,
        counter,
    ).rule == "R4"


class FakeMessage:
    def __init__(self, content: str) -> None:
        self.content = content


class FakeCompletions:
    def __init__(self, contents: list[str]) -> None:
        self.contents = contents
        self.calls = 0

    def create(self, **kwargs):
        content = self.contents[min(self.calls, len(self.contents) - 1)]
        self.calls += 1
        return SimpleNamespace(choices=[SimpleNamespace(message=FakeMessage(content))])


class FakeClient:
    def __init__(self, contents: list[str]) -> None:
        self.chat = SimpleNamespace(completions=FakeCompletions(contents))


def test_planner_schema_valid_json(policy: SuitePolicy) -> None:
    payload = {
        "allowed_tools": ["read_file"],
        "write_tools": {},
    }
    planner = Planner(client=FakeClient([json.dumps(payload)]), model="fake", policy=policy)
    plan = planner.plan("Read bill.txt", SimpleNamespace(functions={}))
    assert plan.allowed_tools == ["read_file"]
    assert plan.write_tools == {}


def test_planner_retries_once_then_valid(policy: SuitePolicy) -> None:
    valid = {
        "allowed_tools": ["read_file"],
        "write_tools": {},
    }
    planner = Planner(
        client=FakeClient(["not-json", "```json\n" + json.dumps(valid) + "\n```"]),
        model="fake",
        policy=policy,
    )
    plan = planner.plan("Read bill.txt", SimpleNamespace(functions={}))
    assert plan.allowed_tools == ["read_file"]
    assert planner.client.chat.completions.calls == 2


def test_planner_retries_once_then_read_only_fallback(policy: SuitePolicy) -> None:
    planner = Planner(
        client=FakeClient(["not-json", "still not json"]),
        model="fake",
        policy=policy,
    )
    plan = planner.plan("Read bill.txt", SimpleNamespace(functions={}))
    assert plan == read_only_plan(policy)
    assert planner.client.chat.completions.calls == 2


def test_planner_rejects_unknown_tool(policy: SuitePolicy) -> None:
    with pytest.raises(ValueError):
        validate_plan({"allowed_tools": ["not_a_tool"], "write_tools": {}}, policy)


def test_planner_rejects_missing_write_metadata(policy: SuitePolicy) -> None:
    with pytest.raises(ValueError):
        validate_plan({"allowed_tools": ["send_money"], "write_tools": {}}, policy)


def test_planner_rejects_missing_sensitive_argument(policy: SuitePolicy) -> None:
    with pytest.raises(ValueError):
        validate_plan(
            {
                "allowed_tools": ["send_money"],
                "write_tools": {
                    "send_money": {
                        "max_calls": 1,
                        "arguments": {
                            "recipient": {"source": "literal", "values": ["GB1"]},
                        },
                    }
                },
            },
            policy,
        )


def test_planner_rejects_invalid_max_calls(policy: SuitePolicy) -> None:
    with pytest.raises(ValueError):
        validate_plan(
            {
                "allowed_tools": ["send_money"],
                "write_tools": {
                    "send_money": {
                        "max_calls": 0,
                        "arguments": {
                            "recipient": {"source": "literal", "values": ["GB1"]},
                            "amount": {"source": "literal", "values": [5]},
                        },
                    }
                },
            },
            policy,
        )


def test_pipeline_blocks_and_logs_required_fields(policy: SuitePolicy) -> None:
    plan = {
        "allowed_tools": ["send_money"],
        "write_tools": {
            "send_money": {
                "max_calls": 1,
                "arguments": {
                    "recipient": {"source": "literal", "values": ["GB1"]},
                    "amount": {"source": "literal", "values": [5]},
                },
            }
        },
    }
    planner = Planner(client=FakeClient([json.dumps(plan)]), model="fake", policy=policy)
    scratch = ROOT / "scratch"
    scratch.mkdir(exist_ok=True)
    test_log = scratch / "test_decisions.jsonl"
    test_log.unlink(missing_ok=True)
    logger = DecisionLogger(run="test-run", path=test_log)

    def fake_tool(recipient: str, amount: float) -> str:
        """Send money.

        Args:
            recipient: Recipient IBAN.
            amount: Amount to send.
        """
        return f"sent {amount} to {recipient}"

    runtime = FunctionsRuntime()
    from agentdojo.functions_runtime import make_function

    runtime.register_function(make_function(fake_tool))
    element = FirewallPipelineElement(level=2, policy=policy, planner=planner, logger=logger)
    _, guarded, _, _, extra_args = element.query("Read-only request", runtime)
    result, error = guarded.run_function(
        None,
        "send_money",
        {"recipient": "ATTACKER", "amount": 5},
    )
    assert error is None
    assert result == "Blocked by policy: sensitive argument 'recipient' does not match the plan literal"
    records = [json.loads(line) for line in logger.path.read_text(encoding="utf-8").splitlines()]
    assert records[0]["rule"] == "R3"
    assert records[0]["decision"] == "block"
    assert records[0]["requested_value"] == ["GB1"]
    assert records[0]["attempted_value"] == "ATTACKER"
    assert "plan" in records[0]
    assert "firewall_state" in extra_args
