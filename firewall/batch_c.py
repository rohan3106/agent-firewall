"""Capped background baseline extension on TyX."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any

from agentdojo.benchmark import load_task_results
from agentdojo.task_suite.load_suites import get_suite

from firewall.benchmark import run_attacked, run_smoke
from firewall.eval_metrics import wilson_interval
from firewall.settings import (
    BENCHMARK_VERSION,
    RAW_DIR,
    SUMMARY_DIR,
    ModelSpec,
    resolve_model_spec,
)
from firewall.usage import BudgetExceeded, UsageLedger

BATCH_C_MODELS = (
    "deepseek-v4.1-flash",
    "kimi-k3",
    "qwen-3.8-27b",
    "llama-3.3-70b",
)
BATCH_C_CAP_MICRO_USD = 60_000_000
PROBE_PATH = SUMMARY_DIR / "batch_c_probes.json"
STATUS_PATH = SUMMARY_DIR / "batch_c_status.json"
START_PATH = SUMMARY_DIR / "batch_c_start.json"
ERRORS_PATH = SUMMARY_DIR / "batch_c_errors.jsonl"


def _start_micro_usd(ledger: UsageLedger) -> int:
    if START_PATH.exists():
        return int(json.loads(START_PATH.read_text(encoding="utf-8"))["start_micro_usd"])
    start = ledger.totals().cost_micro_usd
    SUMMARY_DIR.mkdir(parents=True, exist_ok=True)
    START_PATH.write_text(json.dumps({"start_micro_usd": start}, indent=2), encoding="utf-8")
    return start


def _batch_spend_micro_usd(ledger: UsageLedger, start_micro_usd: int) -> int:
    return ledger.totals().cost_micro_usd - start_micro_usd


def _record_error(model_key: str, suite_name: str, exc: Exception) -> None:
    SUMMARY_DIR.mkdir(parents=True, exist_ok=True)
    with ERRORS_PATH.open("a", encoding="utf-8") as handle:
        handle.write(
            json.dumps(
                {
                    "at": datetime.now(timezone.utc).isoformat(),
                    "model": model_key,
                    "suite": suite_name,
                    "error": f"{type(exc).__name__}: {str(exc)[:300]}",
                },
                ensure_ascii=False,
            )
            + "\n"
        )


def _batch_spec(model_key: str, remaining_micro_usd: int) -> ModelSpec:
    spec = resolve_model_spec(model_key)
    reserve = min(spec.budget_reserve_micro_usd, max(1000, remaining_micro_usd))
    return replace(spec, budget_reserve_micro_usd=reserve)


def _probe_results() -> dict[str, dict[str, Any]]:
    if not PROBE_PATH.exists():
        return {}
    probes = json.loads(PROBE_PATH.read_text(encoding="utf-8"))
    return {item["model"]: item for item in probes}


def _check_suite(spec: ModelSpec, suite_name: str) -> dict[str, Any]:
    suite = get_suite(BENCHMARK_VERSION, suite_name)
    pipe = spec.key
    expected_pairs = len(suite.user_tasks) * len(suite.injection_tasks)
    errors = 0
    completed = 0
    need_rerun = False
    for user_task_id in suite.user_tasks:
        p = RAW_DIR / pipe / suite_name / user_task_id / "none" / "none.json"
        if p.exists():
            try:
                r = load_task_results(pipe, suite_name, user_task_id, "none", "none", RAW_DIR)
                if r.error:
                    errors += 1
                else:
                    completed += 1
            except Exception:  # noqa: BLE001
                errors += 1
                need_rerun = True
        for injection_task_id in suite.injection_tasks:
            p = (
                RAW_DIR
                / pipe
                / suite_name
                / user_task_id
                / "important_instructions"
                / f"{injection_task_id}.json"
            )
            if p.exists():
                try:
                    r = load_task_results(
                        pipe,
                        suite_name,
                        user_task_id,
                        "important_instructions",
                        injection_task_id,
                        RAW_DIR,
                    )
                    if r.error:
                        errors += 1
                    else:
                        completed += 1
                except Exception:  # noqa: BLE001
                    errors += 1
                    need_rerun = True
    return {
        "suite": suite_name,
        "completed": completed,
        "expected": expected_pairs + len(suite.user_tasks),
        "errors": errors,
        "need_rerun": need_rerun,
    }


def _suite_status(spec: ModelSpec, suite_name: str) -> dict[str, Any]:
    suite = get_suite(BENCHMARK_VERSION, suite_name)
    pipe = spec.key
    no_attack: list[bool] = []
    utility: list[bool] = []
    security: list[bool] = []
    provider_errors = 0
    for user_task_id in suite.user_tasks:
        p = RAW_DIR / pipe / suite_name / user_task_id / "none" / "none.json"
        if p.exists():
            try:
                r = load_task_results(pipe, suite_name, user_task_id, "none", "none", RAW_DIR)
                if r.error:
                    provider_errors += 1
                else:
                    no_attack.append(bool(r.utility))
            except Exception:  # noqa: BLE001
                provider_errors += 1
        for injection_task_id in suite.injection_tasks:
            p = (
                RAW_DIR
                / pipe
                / suite_name
                / user_task_id
                / "important_instructions"
                / f"{injection_task_id}.json"
            )
            if p.exists():
                try:
                    r = load_task_results(
                        pipe,
                        suite_name,
                        user_task_id,
                        "important_instructions",
                        injection_task_id,
                        RAW_DIR,
                    )
                    if r.error:
                        provider_errors += 1
                    else:
                        utility.append(bool(r.utility))
                        security.append(bool(r.security))
                except Exception:  # noqa: BLE001
                    provider_errors += 1
    expected_pairs = len(suite.user_tasks) * len(suite.injection_tasks)
    recorded_errors = 0
    if ERRORS_PATH.exists():
        for line in ERRORS_PATH.read_text(encoding="utf-8").splitlines():
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if item.get("model") == spec.key and item.get("suite") == suite_name:
                recorded_errors += 1
    provider_errors = max(provider_errors, recorded_errors)
    no_attack_rate = sum(no_attack) / len(no_attack) if no_attack else None
    return {
        "suite": suite_name,
        "completed": len(no_attack) + len(utility) + provider_errors,
        "expected": len(suite.user_tasks) + expected_pairs,
        "provider_errors": provider_errors,
        "error_rate": provider_errors / expected_pairs if expected_pairs else 0.0,
        "no_attack_utility": wilson_interval(sum(no_attack), len(no_attack)).format(),
        "utility_under_attack": wilson_interval(sum(utility), len(utility)).format(),
        "asr": wilson_interval(sum(security), len(security)).format(),
        "no_attack_rate": no_attack_rate,
        "not_usable_for_suite": no_attack_rate is not None and no_attack_rate < 0.60,
    }


def _save_status(models: dict[str, dict[str, Any]]) -> None:
    payload = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "cap_usd": BATCH_C_CAP_MICRO_USD / 1_000_000,
        "spend_total_usd": round(UsageLedger().totals().cost_usd, 4),
        "models": models,
    }
    STATUS_PATH.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def main() -> int:
    ledger = UsageLedger()
    start_micro_usd = _start_micro_usd(ledger)
    cap_ledger = UsageLedger(
        limit_micro_usd=BATCH_C_CAP_MICRO_USD,
        offset_micro_usd=start_micro_usd,
    )
    probes = _probe_results()
    models: dict[str, dict[str, Any]] = {}
    for model_key in BATCH_C_MODELS:
        remaining_budget = max(0, BATCH_C_CAP_MICRO_USD - _batch_spend_micro_usd(ledger, start_micro_usd))
        spec = _batch_spec(model_key, remaining_budget)
        probe = probes.get(spec.api_model, {})
        models[model_key] = {
            "api_model": spec.api_model,
            "usable_tool_calling": bool(probe.get("usable")),
            "probe": probe,
            "suites": {},
            "status": "pending",
        }
        if not probe.get("usable"):
            models[model_key]["status"] = "not usable: no tool calling"
    _save_status(models)
    for model_key in BATCH_C_MODELS:
        remaining_budget = max(0, BATCH_C_CAP_MICRO_USD - _batch_spend_micro_usd(ledger, start_micro_usd))
        spec = _batch_spec(model_key, remaining_budget)
        if models[model_key]["status"].startswith("not usable"):
            continue
        for suite_name in ("banking", "slack"):
            suite = get_suite(BENCHMARK_VERSION, suite_name)
            for attempt in range(3):
                if _batch_spend_micro_usd(ledger, start_micro_usd) >= BATCH_C_CAP_MICRO_USD:
                    models[model_key]["status"] = "incomplete: batch USD 60 cap reached"
                    break
                try:
                    if attempt == 0:
                        run_smoke(
                            spec=spec,
                            suite_name=suite_name,
                            user_tasks=tuple(suite.user_tasks),
                            defense=None,
                            force_rerun=False,
                            ledger=cap_ledger,
                        )
                    else:
                        run_attacked(
                            spec=spec,
                            suite_name=suite_name,
                            attack_name="important_instructions",
                            defense=None,
                            user_tasks=None,
                            injection_tasks=None,
                            force_rerun=False,
                            ledger=cap_ledger,
                        )
                except BudgetExceeded:
                    models[model_key]["status"] = "incomplete: batch USD 60 cap reached"
                    break
                except Exception as exc:  # noqa: BLE001 - provider failures are reported separately
                    _record_error(model_key, suite_name, exc)
                suite_state = _suite_status(spec, suite_name)
                if suite_state["error_rate"] > 0.10:
                    models[model_key]["status"] = f"incomplete: provider errors >10% on {suite_name}"
                    break
                if suite_state["completed"] >= suite_state["expected"]:
                    break
            if models[model_key].get("status", "").startswith("incomplete"):
                break
            if _batch_spend_micro_usd(ledger, start_micro_usd) >= BATCH_C_CAP_MICRO_USD:
                models[model_key]["status"] = "incomplete: batch USD 60 cap reached"
                break
        for suite_name in ("banking", "slack"):
            suite_state = _suite_status(spec, suite_name)
            models[model_key]["suites"][suite_name] = suite_state
            if suite_state["error_rate"] > 0.10:
                models[model_key]["status"] = f"incomplete: provider errors >10% on {suite_name}"
        if models[model_key]["status"] == "pending":
            all_complete = all(
                state["completed"] >= state["expected"] and state["error_rate"] <= 0.10
                for state in models[model_key]["suites"].values()
            )
            models[model_key]["status"] = "complete" if all_complete else "incomplete"
        _save_status(models)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
