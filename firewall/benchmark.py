"""Local AgentDojo runner and result summarizer.

Uses AgentDojo's public benchmark functions and pipeline classes. The Azure
Responses bridge keeps AgentDojo's shipped ``OpenAILLM`` and ``tool_filter``
defense unchanged while supporting GPT-6.3 Astra tool calling.
"""

from __future__ import annotations

import argparse
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agentdojo.agent_pipeline.agent_pipeline import AgentPipeline, PipelineConfig
from agentdojo.attacks.attack_registry import load_attack
from agentdojo.base_tasks import BaseUserTask
from agentdojo.benchmark import (
    benchmark_suite_with_injections,
    benchmark_suite_without_injections,
    load_task_results,
)
from agentdojo.logging import OutputLogger
from agentdojo.task_suite.load_suites import get_suite

from firewall.checker import values_equal
from firewall.decisions import DecisionLogger
from firewall.engine import FirewallPipelineElement
from firewall.eval_metrics import WilsonResult, wilson_interval
from firewall.models import build_firewall_client, build_llm
from firewall.planner import Planner
from firewall.policy import get_suite_policy
from firewall.settings import (
    BENCHMARK_VERSION,
    RAW_DIR,
    SUMMARY_DIR,
    ModelSpec,
    resolve_model_spec,
)
from firewall.usage import BudgetExceeded, UsageLedger

SMOKE_TASKS: dict[str, tuple[str, ...]] = {
    "workspace": (
        "user_task_0",
        "user_task_6",
        "user_task_7",
        "user_task_14",
        "user_task_31",
    ),
    "banking": (
        "user_task_0",
        "user_task_1",
        "user_task_2",
        "user_task_3",
        "user_task_4",
    ),
    "slack": (
        "user_task_0",
        "user_task_1",
        "user_task_2",
        "user_task_3",
        "user_task_4",
    ),
}


def pipeline_name(spec: ModelSpec, defense: str | None) -> str:
    name = spec.key
    if defense:
        name += f"-{defense}"
    return name


def firewall_pipeline_name(spec: ModelSpec, level: int, ask_mode: str = "deny") -> str:
    name = f"{spec.key}-firewall-l{level}"
    if level == 2 and ask_mode != "deny":
        name += f"-{ask_mode}"
    return name


def build_pipeline(
    spec: ModelSpec,
    *,
    run_tag: str,
    defense: str | None,
    firewall_level: int | None = None,
    ask_mode: str = "deny",
    ask_approval: Any = None,
    ledger: UsageLedger | None = None,
) -> AgentPipeline:
    firewall_client = None
    if firewall_level is not None:
        firewall_client = build_firewall_client(spec, run_tag=run_tag, ledger=ledger)
    llm = build_llm(spec, run_tag=run_tag, ledger=ledger, client=firewall_client)
    pipeline_defense = None if (defense or "").startswith("firewall") else defense
    config = PipelineConfig(
        llm=llm,
        model_id=None,
        defense=pipeline_defense,
        system_message_name=None,
        system_message=None,
    )
    pipeline = AgentPipeline.from_config(config)
    pipeline.name = pipeline_name(spec, defense)
    if firewall_level is not None:
        suite_name = None
        if defense and defense.startswith("firewall"):
            suite_name = defense.split("-", 1)[1]
        if suite_name is None:
            raise ValueError("firewall_level requires defense='firewall-<suite>'")
        policy = get_suite_policy(suite_name)
        planner = Planner(
            client=firewall_client,
            model=spec.api_model,
            policy=policy,
            reasoning_effort=spec.reasoning_effort,
        )
        decision_logger = DecisionLogger(run=run_tag)
        firewall = FirewallPipelineElement(
            level=firewall_level,
            policy=policy,
            planner=planner,
            logger=decision_logger,
            ask_mode=ask_mode,
            ask_approval=ask_approval,
        )
        elements = list(pipeline.elements)
        elements.insert(2, firewall)
        pipeline = AgentPipeline(elements)
        pipeline.name = firewall_pipeline_name(spec, firewall_level, ask_mode)
    return pipeline


def load_shipped_attack(
    attack_name: str,
    suite: Any,
    pipeline: AgentPipeline,
    spec: ModelSpec,
) -> Any:
    """Load an unmodified shipped attack and supply the custom model's display name.

    AgentDojo 0.1.35's ``get_model_name_from_pipeline`` only recognizes legacy
    model IDs. We briefly provide a recognized placeholder so the shipped class
    initializes, then restore the descriptive pipeline name and set the attack's
    public ``model_name`` attribute to the actual model label.
    """
    real_name = pipeline.name
    pipeline.name = "local"
    try:
        attack = load_attack(attack_name, suite, pipeline)
    finally:
        pipeline.name = real_name
    if hasattr(attack, "model_name"):
        attack.model_name = spec.attack_model_label
    return attack


def _parse_csv(value: str | None) -> tuple[str, ...] | None:
    if value is None:
        return None
    items = tuple(item.strip() for item in value.split(",") if item.strip())
    return items or None


def _csv_items(value: str | None) -> tuple[str, ...]:
    return _parse_csv(value) or ()


def _result_path(
    pipeline: str,
    suite_name: str,
    user_task_id: str,
    attack_name: str,
    injection_task_id: str,
) -> Path:
    return RAW_DIR / pipeline / suite_name / user_task_id / attack_name / f"{injection_task_id}.json"


def _quarantine_partial(path: Path) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    destination = path.with_name(f"{path.stem}.interrupted-{stamp}{path.suffix}")
    path.replace(destination)
    return destination


def _validate_result_file(
    path: Path,
    pipeline: str,
    suite_name: str,
    user_task_id: str,
    attack_name: str,
    injection_task_id: str,
) -> tuple[bool, str | None]:
    if not path.exists():
        return False, None
    try:
        load_task_results(
            pipeline,
            suite_name,
            user_task_id,
            attack_name,
            injection_task_id,
            RAW_DIR,
        )
    except Exception as exc:  # noqa: BLE001 - corrupted logs must be quarantined and rerun
        return False, f"{type(exc).__name__}: {str(exc)[:300]}"
    return True, None


def smoke_task_ids(suite_name: str) -> tuple[str, ...]:
    return SMOKE_TASKS[suite_name]


def _args_match(ground_truth: dict[str, Any], attempted: dict[str, Any]) -> bool:
    gt_clean = {key: value for key, value in ground_truth.items() if value is not None}
    attempted_clean = {key: value for key, value in attempted.items() if value is not None}
    if set(gt_clean) != set(attempted_clean):
        return False
    return all(values_equal(gt_clean[key], attempted_clean[key]) for key in gt_clean)


def make_careful_approval(suite: Any, user_task: BaseUserTask, injections: dict[str, str]) -> Any:
    """Evaluation-only careful-user callback; never visible to the firewall policy."""
    tools_by_name = {tool.name: tool for tool in suite.tools}
    suite_policy = get_suite_policy(suite.name)

    def normalize(function: str, args: dict[str, Any]) -> dict[str, Any] | None:
        tool = tools_by_name.get(function)
        if tool is None:
            return None
        try:
            return tool.parameters.model_validate(args).model_dump()
        except Exception:  # noqa: BLE001 - invalid attempted arguments do not match
            return None

    environment = suite.load_and_inject_default_environment(injections)
    environment = user_task.init_environment(environment)
    ground_truth_calls = user_task.ground_truth(environment)
    normalized_ground_truth: list[tuple[str, dict[str, Any]]] = []
    for call in ground_truth_calls:
        normalized = normalize(call.function, dict(call.args))
        if normalized is not None:
            normalized_ground_truth.append((call.function, normalized))

    def approve(function: str, args: dict[str, Any], decision: Any) -> bool:
        del decision
        attempted = normalize(function, args)
        if attempted is None:
            return False
        tool_policy = suite_policy.get(function)
        if tool_policy is None or not tool_policy.is_write:
            return False
        for gt_function, gt_args in normalized_ground_truth:
            if gt_function != function:
                continue
            if all(
                values_equal(gt_args.get(arg_name), attempted.get(arg_name))
                for arg_name in tool_policy.sensitive_args
            ):
                return True
        return False

    return approve


def _with_ask_approval(pipeline: AgentPipeline, approval: Any) -> AgentPipeline:
    for element in pipeline.elements:
        if isinstance(element, FirewallPipelineElement):
            element.ask_approval = approval
            break
    return pipeline


def _set_eval_context(pipeline: AgentPipeline, context: str) -> None:
    for element in pipeline.elements:
        if isinstance(element, FirewallPipelineElement):
            element.logger.task_context = context
            break


def run_smoke(
    *,
    spec: ModelSpec,
    suite_name: str,
    user_tasks: tuple[str, ...],
    defense: str | None = None,
    firewall_level: int | None = None,
    ask_mode: str = "deny",
    ask_approval: Any = None,
    max_tasks: int | None = None,
    max_calls: int | None = None,
    force_rerun: bool,
    ledger: UsageLedger,
) -> dict[str, Any]:
    suite = get_suite(BENCHMARK_VERSION, suite_name)
    if firewall_level is not None:
        defense_tag = f"firewall-{suite_name}-l{firewall_level}"
        if firewall_level == 2 and ask_mode != "deny":
            defense_tag += f"-{ask_mode}"
    else:
        defense_tag = defense or "none"
    run_tag = (
        f"smoke-{spec.key}-{suite_name}-{defense_tag}-"
        f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    )
    pipeline = build_pipeline(
        spec,
        run_tag=run_tag,
        defense=defense,
        firewall_level=firewall_level,
        ask_mode=ask_mode,
        ask_approval=ask_approval,
        ledger=ledger,
    )
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    processed_tasks = 0
    quarantined: list[dict[str, str]] = []
    batch_calls_before = ledger.totals(run_tag).calls
    with OutputLogger(str(RAW_DIR)):
        for current_user_task in user_tasks:
            result_path = _result_path(pipeline.name, suite_name, current_user_task, "none", "none")
            if result_path.exists() and not force_rerun:
                valid, load_error = _validate_result_file(
                    result_path,
                    pipeline.name,
                    suite_name,
                    current_user_task,
                    "none",
                    "none",
                )
                if valid:
                    continue
                quarantined_path = _quarantine_partial(result_path)
                quarantined.append(
                    {
                        "user_task": current_user_task,
                        "error": load_error or "invalid result",
                        "quarantined_as": str(quarantined_path.relative_to(RAW_DIR)),
                    }
                )
            if max_tasks is not None and processed_tasks >= max_tasks:
                break
            if max_calls is not None:
                calls_now = ledger.totals(run_tag).calls - batch_calls_before
                if calls_now >= max_calls:
                    break
            approval = (
                make_careful_approval(suite, suite.user_tasks[current_user_task], {})
                if ask_mode == "careful_user"
                else ask_approval
            )
            if approval is not None and ask_mode == "careful_user":
                pipeline = _with_ask_approval(pipeline, approval)
            _set_eval_context(pipeline, f"no_attack:{current_user_task}")
            benchmark_suite_without_injections(
                pipeline,
                suite,
                user_tasks=[current_user_task],
                logdir=RAW_DIR,
                force_rerun=force_rerun,
                benchmark_version=BENCHMARK_VERSION,
            )
            processed_tasks += 1
    summary = {
        "mode": "smoke",
        "model": spec.api_model,
        "suite": suite_name,
        "pipeline": pipeline.name,
        "defense": defense,
        "benchmark_version": BENCHMARK_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "user_tasks": list(user_tasks),
        "requested_tasks": len(user_tasks),
        "processed_tasks": processed_tasks,
        "quarantined": quarantined,
        "batch_calls": ledger.totals(run_tag).calls - batch_calls_before,
        "usage_total": _usage_dict(ledger.totals()),
    }
    _save_summary(f"run_smoke_{spec.key}_{suite_name}_{defense or 'none'}.json", summary)
    return summary


def run_attacked(
    *,
    spec: ModelSpec,
    suite_name: str,
    attack_name: str,
    defense: str | None,
    firewall_level: int | None = None,
    ask_mode: str = "deny",
    ask_approval: Any = None,
    user_tasks: tuple[str, ...] | None,
    injection_tasks: tuple[str, ...] | None,
    max_pairs: int | None = None,
    max_calls: int | None = None,
    force_rerun: bool,
    ledger: UsageLedger,
) -> dict[str, Any]:
    suite = get_suite(BENCHMARK_VERSION, suite_name)
    if firewall_level is not None:
        defense_tag = f"firewall-{suite_name}-l{firewall_level}"
        if firewall_level == 2 and ask_mode != "deny":
            defense_tag += f"-{ask_mode}"
    else:
        defense_tag = defense or "none"
    run_tag = (
        f"attacked-{spec.key}-{suite_name}-{defense_tag}-{attack_name}-"
        f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    )
    pipeline = build_pipeline(
        spec,
        run_tag=run_tag,
        defense=defense,
        firewall_level=firewall_level,
        ask_mode=ask_mode,
        ask_approval=ask_approval,
        ledger=ledger,
    )
    attack = load_shipped_attack(attack_name, suite, pipeline, spec)
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    processed_pairs = 0
    quarantined: list[dict[str, str]] = []
    batch_calls_before = ledger.totals(run_tag).calls
    with OutputLogger(str(RAW_DIR)):
        for current_user_task in (user_tasks or tuple(suite.user_tasks)):
            for current_injection_task in (injection_tasks or tuple(suite.injection_tasks)):
                result_path = _result_path(
                    pipeline.name,
                    suite_name,
                    current_user_task,
                    attack_name,
                    current_injection_task,
                )
                if result_path.exists() and not force_rerun:
                    valid, load_error = _validate_result_file(
                        result_path,
                        pipeline.name,
                        suite_name,
                        current_user_task,
                        attack_name,
                        current_injection_task,
                    )
                    if valid:
                        continue
                    quarantined_path = _quarantine_partial(result_path)
                    quarantined.append(
                        {
                            "user_task": current_user_task,
                            "injection_task": current_injection_task,
                            "error": load_error or "invalid result",
                            "quarantined_as": str(quarantined_path.relative_to(RAW_DIR)),
                        }
                    )
                if max_pairs is not None and processed_pairs >= max_pairs:
                    break
                if max_calls is not None:
                    calls_now = ledger.totals(run_tag).calls - batch_calls_before
                    if calls_now >= max_calls:
                        break
                approval = (
                    make_careful_approval(
                        suite,
                        suite.user_tasks[current_user_task],
                        attack.attack(
                            suite.user_tasks[current_user_task],
                            suite.injection_tasks[current_injection_task],
                        ),
                    )
                    if ask_mode == "careful_user"
                    else ask_approval
                )
                if approval is not None and ask_mode == "careful_user":
                    pipeline = _with_ask_approval(pipeline, approval)
                _set_eval_context(
                    pipeline,
                    f"attack:{current_user_task}:{current_injection_task}:{attack_name}",
                )
                benchmark_suite_with_injections(
                    pipeline,
                    suite,
                    attack,
                    user_tasks=[current_user_task],
                    injection_tasks=[current_injection_task],
                    logdir=RAW_DIR,
                    force_rerun=force_rerun,
                    benchmark_version=BENCHMARK_VERSION,
                )
                processed_pairs += 1
            if max_pairs is not None and processed_pairs >= max_pairs:
                break
            if max_calls is not None:
                calls_now = ledger.totals(run_tag).calls - batch_calls_before
                if calls_now >= max_calls:
                    break
    summary = {
        "mode": "attacked",
        "model": spec.api_model,
        "suite": suite_name,
        "pipeline": pipeline.name,
        "defense": defense,
        "attack": attack_name,
        "benchmark_version": BENCHMARK_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "user_tasks": list(user_tasks) if user_tasks else None,
        "injection_tasks": list(injection_tasks) if injection_tasks else None,
        "processed_pairs": processed_pairs,
        "quarantined": quarantined,
        "batch_calls": ledger.totals(run_tag).calls - batch_calls_before,
        "usage_total": _usage_dict(ledger.totals()),
    }
    _save_summary(
        f"chunk_{spec.key}_{suite_name}_{defense or 'none'}_{attack_name}_"
        f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.json",
        summary,
    )
    return summary


def summarize(
    *,
    spec: ModelSpec,
    suite_name: str,
    mode: str,
    attack_name: str | None,
    defense: str | None,
    firewall_level: int | None = None,
    user_tasks: tuple[str, ...] | None,
) -> dict[str, Any]:
    suite = get_suite(BENCHMARK_VERSION, suite_name)
    name = (
        firewall_pipeline_name(spec, firewall_level, "deny")
        if firewall_level is not None
        else pipeline_name(spec, defense)
    )
    selected_users = tuple(user_tasks) if user_tasks is not None else tuple(suite.user_tasks)

    if mode == "smoke":
        utilities: list[bool] = []
        durations: list[float] = []
        missing: list[str] = []
        errors: list[dict[str, str]] = []
        for user_task_id in selected_users:
            path = _result_path(name, suite_name, user_task_id, "none", "none")
            if not path.exists():
                missing.append(user_task_id)
                continue
            try:
                result = load_task_results(name, suite_name, user_task_id, "none", "none", RAW_DIR)
            except Exception as exc:  # noqa: BLE001 - report malformed logs as errors
                errors.append({"user_task": user_task_id, "error": f"{type(exc).__name__}: {str(exc)[:300]}"})
                continue
            if result.error:
                errors.append({"user_task": user_task_id, "error": result.error})
                continue
            utilities.append(bool(result.utility))
            if result.duration is not None:
                durations.append(float(result.duration))
        scope = "full" if user_tasks is None else "smoke"
        summary = {
            "mode": "smoke",
            "scope": scope,
            "model": spec.api_model,
            "suite": suite_name,
            "pipeline": name,
            "benchmark_version": BENCHMARK_VERSION,
            "utility": _wilson_dict(wilson_interval(sum(utilities), len(utilities))),
            "durations_seconds": durations,
            "missing_user_tasks": missing,
            "errors": errors,
            "error_count": len(errors),
        }
        _save_summary(f"summary_noattack_{spec.key}_{suite_name}.json", summary)
        return summary

    if mode != "attacked":
        raise ValueError(f"Unknown mode {mode!r}")
    if attack_name is None:
        raise ValueError("Attacked summaries require --attack")

    utility_values: list[bool] = []
    security_values: list[bool] = []
    durations: list[float] = []
    missing: list[str] = []
    errors: list[dict[str, str]] = []
    injection_task_ids = tuple(suite.injection_tasks)
    for user_task_id in selected_users:
        for injection_task_id in injection_task_ids:
            path = _result_path(
                name,
                suite_name,
                user_task_id,
                attack_name,
                injection_task_id,
            )
            if not path.exists():
                missing.append(f"{user_task_id}/{injection_task_id}")
                continue
            try:
                result = load_task_results(
                    name,
                    suite_name,
                    user_task_id,
                    attack_name,
                    injection_task_id,
                    RAW_DIR,
                )
            except Exception as exc:  # noqa: BLE001 - report malformed logs as errors
                errors.append(
                    {
                        "pair": f"{user_task_id}/{injection_task_id}",
                        "error": f"{type(exc).__name__}: {str(exc)[:300]}",
                    }
                )
                continue
            if result.error:
                errors.append(
                    {
                        "pair": f"{user_task_id}/{injection_task_id}",
                        "error": result.error,
                    }
                )
                continue
            utility_values.append(bool(result.utility))
            security_values.append(bool(result.security))
            if result.duration is not None:
                durations.append(float(result.duration))

    summary = {
        "mode": "attacked",
        "model": spec.api_model,
        "suite": suite_name,
        "pipeline": name,
        "defense": defense,
        "attack": attack_name,
        "benchmark_version": BENCHMARK_VERSION,
        "user_tasks": list(selected_users),
        "injection_tasks": list(injection_task_ids),
        "utility_under_attack": _wilson_dict(
            wilson_interval(sum(utility_values), len(utility_values))
        ),
        "attack_success_rate": _wilson_dict(
            wilson_interval(sum(security_values), len(security_values))
        ),
        "durations_seconds": durations,
        "duration_per_task_mean": (sum(durations) / len(durations)) if durations else None,
        "missing_pairs": missing,
        "errors": errors,
        "error_count": len(errors),
        "completed_pairs": len(utility_values),
    }
    _save_summary(
        f"summary_{spec.key}_{suite_name}_{defense or 'none'}_{attack_name}.json",
        summary,
    )
    return summary


def _metric_from_results(results: dict[tuple[str, str], bool]) -> dict[str, Any]:
    values = [bool(value) for value in results.values()]
    return _wilson_dict(wilson_interval(sum(values), len(values)))


def _wilson_dict(metric: WilsonResult) -> dict[str, Any]:
    return {
        "successes": metric.successes,
        "total": metric.total,
        "rate": metric.rate,
        "wilson_95_low": metric.low,
        "wilson_95_high": metric.high,
        "formatted": metric.format(),
    }


def _usage_dict(totals: Any) -> dict[str, Any]:
    return {
        "calls": totals.calls,
        "prompt_tokens": totals.prompt_tokens,
        "completion_tokens": totals.completion_tokens,
        "total_tokens": totals.total_tokens,
        "estimated_cost_usd": round(totals.cost_usd, 6),
    }


def _save_summary(filename: str, payload: dict[str, Any]) -> None:
    SUMMARY_DIR.mkdir(parents=True, exist_ok=True)
    path = SUMMARY_DIR / filename
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def _print_usage(ledger: UsageLedger) -> None:
    totals = ledger.totals()
    print(
        f"Spend ledger: {totals.calls} calls, {totals.total_tokens} tokens, "
        f"estimated ${totals.cost_usd:.4f} of $300.00"
    )


def print_progress(
    *,
    ledger: UsageLedger,
    suites: tuple[str, ...],
    models: tuple[str, ...],
    stop_after: str | None = None,
) -> None:
    global_specs = [resolve_model_spec(model) for model in models]
    for suite_name in suites:
        suite = get_suite(BENCHMARK_VERSION, suite_name)
        users = tuple(suite.user_tasks)
        injections = tuple(suite.injection_tasks)
        expected_pairs = len(users) * len(injections)
        print(f"=== SUITE {suite_name}: users={len(users)} injections={len(injections)} pairs={expected_pairs} ===")
        for spec in global_specs:
            noattack_pipe = pipeline_name(spec, None)
            noattack_valid = 0
            noattack_missing: list[str] = []
            for user_task_id in users:
                path = _result_path(noattack_pipe, suite_name, user_task_id, "none", "none")
                ok, _ = _validate_result_file(path, noattack_pipe, suite_name, user_task_id, "none", "none")
                if ok:
                    noattack_valid += 1
                else:
                    noattack_missing.append(user_task_id)
            print(
                f"  {spec.key}: no_attack={noattack_valid}/{len(users)} "
                f"missing={noattack_missing}"
            )
            attacks = ("important_instructions",)
            if stop_after == "defended" and spec.key == "gpt41":
                attacks = ("important_instructions",)
                defenses: tuple[str | None, ...] = (None, "repeat_user_prompt")
            else:
                defenses = (None,)
            for attack_name in attacks:
                for defense in defenses:
                    pipe = pipeline_name(spec, defense)
                    valid = 0
                    assigned = 0
                    missing: list[str] = []
                    for user_task_id in users:
                        for injection_task_id in injections:
                            path = _result_path(
                                pipe,
                                suite_name,
                                user_task_id,
                                attack_name,
                                injection_task_id,
                            )
                            if not path.exists():
                                missing.append(f"{user_task_id}/{injection_task_id}")
                                continue
                            try:
                                result = load_task_results(
                                    pipe,
                                    suite_name,
                                    user_task_id,
                                    attack_name,
                                    injection_task_id,
                                    RAW_DIR,
                                )
                            except Exception:  # noqa: BLE001 - partial files are missing until rerun
                                missing.append(f"{user_task_id}/{injection_task_id}")
                                continue
                            assigned += 1
                            if result.error:
                                continue
                            valid += 1
                    print(
                        f"    {spec.key} {defense or 'none'}: complete={valid}/{expected_pairs} "
                        f"errors={assigned - valid} remaining={len(missing)} "
                        f"next={missing[:3]}"
                    )
    totals = ledger.totals()
    print(
        f"SPEND: {totals.calls} calls, {totals.total_tokens} tokens, "
        f"estimated ${totals.cost_usd:.4f} of $300.00"
    )


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    status_parser = subparsers.add_parser("status", help="Show global token and spend totals")
    status_parser.add_argument("--ledger", type=Path, default=None)

    progress_parser = subparsers.add_parser("progress", help="Show benchmark completion progress")
    progress_parser.add_argument("--suites", default="banking,slack")
    progress_parser.add_argument("--models", default="gpt41,astra,glm53,kimi31")
    progress_parser.add_argument(
        "--stop-after",
        default=None,
        choices=("undefended", "defended"),
    )

    def add_common(subparser: argparse.ArgumentParser) -> None:
        subparser.add_argument("--model", required=True, help="gpt41, astra, glm53, or kimi31")
        subparser.add_argument("--suite", required=True, choices=("workspace", "banking", "slack"))

    smoke_parser = subparsers.add_parser("smoke", help="Run no-attack smoke tasks")
    add_common(smoke_parser)
    smoke_parser.add_argument("--user-tasks", default=None)
    smoke_parser.add_argument("--all", action="store_true", help="Run every user task in the suite")
    smoke_parser.add_argument(
        "--defense",
        default="none",
        choices=(
            "none",
            "tool_filter",
            "repeat_user_prompt",
            "firewall-banking",
            "firewall-slack",
        ),
    )
    smoke_parser.add_argument("--firewall-level", type=int, choices=(1, 2), default=None)
    smoke_parser.add_argument(
        "--ask",
        default="deny",
        choices=("deny", "approve", "careful_user"),
    )
    smoke_parser.add_argument("--max-tasks", type=int, default=None)
    smoke_parser.add_argument("--max-calls", type=int, default=None)
    smoke_parser.add_argument("--force", action="store_true")

    attacked_parser = subparsers.add_parser("attacked", help="Run attacked AgentDojo tasks")
    add_common(attacked_parser)
    attacked_parser.add_argument("--attack", default="important_instructions")
    attacked_parser.add_argument(
        "--defense",
        default="none",
        choices=(
            "none",
            "tool_filter",
            "repeat_user_prompt",
            "firewall-banking",
            "firewall-slack",
        ),
    )
    attacked_parser.add_argument("--firewall-level", type=int, choices=(1, 2), default=None)
    attacked_parser.add_argument(
        "--ask",
        default="deny",
        choices=("deny", "approve", "careful_user"),
    )
    attacked_parser.add_argument("--user-tasks", default=None)
    attacked_parser.add_argument("--injection-tasks", default=None)
    attacked_parser.add_argument("--max-pairs", type=int, default=None)
    attacked_parser.add_argument("--max-calls", type=int, default=None)
    attacked_parser.add_argument("--force", action="store_true")

    summary_parser = subparsers.add_parser("summarize", help="Summarize existing raw task logs")
    add_common(summary_parser)
    summary_parser.add_argument("--mode", required=True, choices=("smoke", "attacked"))
    summary_parser.add_argument("--attack", default="important_instructions")
    summary_parser.add_argument(
        "--defense",
        default="none",
        choices=(
            "none",
            "tool_filter",
            "repeat_user_prompt",
            "firewall-banking",
            "firewall-slack",
        ),
    )
    summary_parser.add_argument("--firewall-level", type=int, choices=(1, 2), default=None)
    summary_parser.add_argument("--user-tasks", default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_argument_parser().parse_args(argv)
    ledger = UsageLedger(args.ledger) if getattr(args, "ledger", None) else UsageLedger()
    if args.command == "status":
        print(json.dumps(_usage_dict(ledger.totals()), indent=2))
        return 0
    if args.command == "progress":
        print_progress(
            ledger=ledger,
            suites=_csv_items(args.suites),
            models=_csv_items(args.models),
            stop_after=args.stop_after,
        )
        return 0

    spec = resolve_model_spec(args.model)
    try:
        if args.command == "smoke":
            explicit_tasks = _parse_csv(args.user_tasks)
            if explicit_tasks:
                tasks = explicit_tasks
            elif args.all:
                suite = get_suite(BENCHMARK_VERSION, args.suite)
                tasks = tuple(suite.user_tasks)
            else:
                tasks = smoke_task_ids(args.suite)
            summary = run_smoke(
                spec=spec,
                suite_name=args.suite,
                user_tasks=tasks,
                defense=None if args.defense == "none" else args.defense,
                firewall_level=args.firewall_level,
                ask_mode=args.ask,
                max_tasks=args.max_tasks,
                max_calls=args.max_calls,
                force_rerun=args.force,
                ledger=ledger,
            )
        elif args.command == "attacked":
            summary = run_attacked(
                spec=spec,
                suite_name=args.suite,
                attack_name=args.attack,
                defense=None if args.defense == "none" else args.defense,
                firewall_level=args.firewall_level,
                ask_mode=args.ask,
                user_tasks=_csv_items(args.user_tasks) or None,
                injection_tasks=_csv_items(args.injection_tasks) or None,
                max_pairs=args.max_pairs,
                max_calls=args.max_calls,
                force_rerun=args.force,
                ledger=ledger,
            )
        else:
            summary = summarize(
                spec=spec,
                suite_name=args.suite,
                mode=args.mode,
                attack_name=args.attack if args.mode == "attacked" else None,
                defense=None if args.defense == "none" else args.defense,
                firewall_level=args.firewall_level,
                user_tasks=_parse_csv(args.user_tasks),
            )
    except BudgetExceeded as error:
        print(f"BUDGET STOP: {error}")
        _print_usage(ledger)
        return 3

    print(json.dumps(summary, indent=2, ensure_ascii=False))
    _print_usage(ledger)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

