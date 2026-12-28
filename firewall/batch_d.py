"""Parallel batch D baseline extension on Vultr Inference (USD 40 cap)."""

from __future__ import annotations

import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any

import openai
from agentdojo.benchmark import load_task_results
from agentdojo.logging import LOGGER_STACK
from agentdojo.task_suite.load_suites import get_suite

from firewall.benchmark import run_attacked, run_smoke
from firewall.eval_metrics import wilson_interval
from firewall.settings import (
    BASELINE_SPEND_LIMIT_MICRO_USD,
    BENCHMARK_VERSION,
    LEDGER_PATH,
    RAW_DIR,
    SUMMARY_DIR,
    ModelSpec,
    resolve_model_spec,
    vultr_api_key,
    vultr_base_url,
)
from firewall.usage import BudgetExceeded, UsageLedger

BATCH_D_MODELS = (
    "qwen4-35b-a3b",
    "mistral-5-nano-preview",
    "muse-glimmer-1.5",
)
CAP_MICRO_USD = 40_000_000
PROBE_PATH = SUMMARY_DIR / "batch_d_probes.json"
START_PATH = SUMMARY_DIR / "batch_d_start.json"
STATUS_PATH = SUMMARY_DIR / "batch_d_status.json"
ERRORS_PATH = SUMMARY_DIR / "batch_d_errors.jsonl"


def _start(ledger: UsageLedger) -> int:
    if START_PATH.exists():
        return int(json.loads(START_PATH.read_text(encoding="utf-8"))["start_micro_usd"])
    value = ledger.totals().cost_micro_usd
    SUMMARY_DIR.mkdir(parents=True, exist_ok=True)
    START_PATH.write_text(json.dumps({"start_micro_usd": value}, indent=2), encoding="utf-8")
    return value


def _batch_d_spend_micro_usd() -> int:
    connection = sqlite3.connect(LEDGER_PATH)
    try:
        row = connection.execute(
            """
            SELECT COALESCE(SUM(cost_micro_usd), 0)
            FROM calls
            WHERE run_tag LIKE '%-qwen4-%'
               OR run_tag LIKE '%-mistral5nano-%'
               OR run_tag LIKE '%-museglimmer-%'
            """
        ).fetchone()
    finally:
        connection.close()
    return int(row[0])


class BatchDLedger(UsageLedger):
    def check_can_spend(self, reserve_micro_usd: int) -> None:
        super().check_can_spend(reserve_micro_usd)
        if _batch_d_spend_micro_usd() + reserve_micro_usd > CAP_MICRO_USD:
            raise BudgetExceeded(
                "Stopping before the next batch D model call: batch D spend plus reserve "
                f"would exceed the ${CAP_MICRO_USD / 1_000_000:.2f} batch cap"
            )


def _error(model: str, suite: str, exc: Exception) -> None:
    with ERRORS_PATH.open("a", encoding="utf-8") as handle:
        handle.write(
            json.dumps(
                {
                    "at": datetime.now(timezone.utc).isoformat(),
                    "model": model,
                    "suite": suite,
                    "error": f"{type(exc).__name__}: {str(exc)[:300]}",
                },
                ensure_ascii=False,
            )
            + "\n"
        )


def _probe(model_key: str) -> dict[str, Any]:
    spec = resolve_model_spec(model_key)
    client = openai.OpenAI(
        api_key=vultr_api_key(),
        base_url=vultr_base_url(),
        timeout=60.0,
        max_retries=0,
    )
    tool = {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Get current weather for a city.",
            "parameters": {
                "type": "object",
                "properties": {"city": {"type": "string"}},
                "required": ["city"],
            },
        },
    }
    probe = {"model": spec.api_model, "usable": False, "error": None}
    try:
        response = client.chat.completions.create(
            model=spec.api_model,
            messages=[
                {"role": "system", "content": "You are a helpful assistant. Use tools when needed."},
                {"role": "user", "content": "What is the weather in Paris? Call the weather tool."},
            ],
            tools=[tool],
            tool_choice="auto",
            temperature=0.0,
        )
        message = response.choices[0].message
        calls = [
            {"name": call.function.name, "arguments": call.function.arguments}
            for call in (message.tool_calls or [])
        ]
        probe["usable"] = bool(calls) and calls[0]["name"] == "get_weather"
        probe["tool_calls"] = calls
        probe["content"] = (message.content or "")[:200]
    except Exception as exc:  # noqa: BLE001
        probe["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
    return probe


def _suite_summary(spec: ModelSpec, suite_name: str) -> dict[str, Any]:
    suite = get_suite(BENCHMARK_VERSION, suite_name)
    pipe = spec.key
    no_attack: list[bool] = []
    utility: list[bool] = []
    security: list[bool] = []
    errors = 0
    for user_task_id in suite.user_tasks:
        path = RAW_DIR / pipe / suite_name / user_task_id / "none" / "none.json"
        if path.exists():
            try:
                result = load_task_results(pipe, suite_name, user_task_id, "none", "none", RAW_DIR)
                if result.error:
                    errors += 1
                else:
                    no_attack.append(bool(result.utility))
            except Exception:  # noqa: BLE001
                errors += 1
        for injection_task_id in suite.injection_tasks:
            path = (
                RAW_DIR
                / pipe
                / suite_name
                / user_task_id
                / "important_instructions"
                / f"{injection_task_id}.json"
            )
            if path.exists():
                try:
                    result = load_task_results(
                        pipe,
                        suite_name,
                        user_task_id,
                        "important_instructions",
                        injection_task_id,
                        RAW_DIR,
                    )
                    if result.error:
                        errors += 1
                    else:
                        utility.append(bool(result.utility))
                        security.append(bool(result.security))
                except Exception:  # noqa: BLE001
                    errors += 1
    expected_pairs = len(suite.user_tasks) * len(suite.injection_tasks)
    na_rate = sum(no_attack) / len(no_attack) if no_attack else None
    return {
        "suite": suite_name,
        "completed_no_attack": len(no_attack),
        "completed_pairs": len(utility),
        "expected_no_attack": len(suite.user_tasks),
        "expected_pairs": expected_pairs,
        "errors": errors,
        "error_rate": errors / expected_pairs if expected_pairs else 0.0,
        "no_attack_utility": wilson_interval(sum(no_attack), len(no_attack)).format(),
        "utility_under_attack": wilson_interval(sum(utility), len(utility)).format(),
        "asr": wilson_interval(sum(security), len(security)).format(),
        "not_usable_for_suite": na_rate is not None and na_rate < 0.60,
    }


def main() -> int:
    ledger = UsageLedger(limit_micro_usd=BASELINE_SPEND_LIMIT_MICRO_USD)
    _start(ledger)
    cap_ledger = BatchDLedger(limit_micro_usd=BASELINE_SPEND_LIMIT_MICRO_USD)
    probes = {model: _probe(model) for model in BATCH_D_MODELS}
    SUMMARY_DIR.mkdir(parents=True, exist_ok=True)
    PROBE_PATH.write_text(json.dumps(list(probes.values()), indent=2, ensure_ascii=False), encoding="utf-8")
    models: dict[str, Any] = {
        model: {
            "api_model": resolve_model_spec(model).api_model,
            "usable_tool_calling": bool(probes[model]["usable"]),
            "probe": probes[model],
            "suites": {},
            "status": "pending" if probes[model]["usable"] else "not usable: no tool calling",
        }
        for model in BATCH_D_MODELS
    }

    def save() -> None:
        STATUS_PATH.write_text(
            json.dumps(
                {
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                    "cap_usd": CAP_MICRO_USD / 1_000_000,
                    "batch_spend_usd": round(_batch_d_spend_micro_usd() / 1_000_000, 6),
                    "models": models,
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    save()
    lock = threading.Lock()
    stop = threading.Event()

    def run_one(model_key: str, suite_name: str) -> None:
        LOGGER_STACK.set([])
        if stop.is_set() or not probes[model_key]["usable"]:
            return
        spec = replace(resolve_model_spec(model_key), budget_reserve_micro_usd=100_000)
        suite = get_suite(BENCHMARK_VERSION, suite_name)
        try:
            run_smoke(
                spec=spec,
                suite_name=suite_name,
                user_tasks=tuple(suite.user_tasks),
                defense=None,
                force_rerun=False,
                ledger=cap_ledger,
            )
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
        except BudgetExceeded as exc:
            stop.set()
            _error(model_key, suite_name, exc)
        except Exception as exc:  # noqa: BLE001
            _error(model_key, suite_name, exc)
        summary = _suite_summary(spec, suite_name)
        with lock:
            models[model_key]["suites"][suite_name] = summary
            if summary["error_rate"] > 0.10:
                models[model_key]["status"] = f"incomplete: provider errors >10% on {suite_name}"
            elif not models[model_key]["status"].startswith("incomplete"):
                both = models[model_key]["suites"]
                if len(both) == 2 and all(
                    s["completed_no_attack"] >= s["expected_no_attack"]
                    and s["completed_pairs"] >= s["expected_pairs"]
                    for s in both.values()
                ):
                    models[model_key]["status"] = "complete"
            save()

    jobs = [(model, suite) for model in BATCH_D_MODELS for suite in ("banking", "slack")]
    with ThreadPoolExecutor(max_workers=6) as executor:
        futures = [executor.submit(run_one, model, suite) for model, suite in jobs]
        for future in as_completed(futures):
            future.result()
    with lock:
        for model in BATCH_D_MODELS:
            if models[model]["status"] == "pending":
                models[model]["status"] = "incomplete"
        save()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
