"""Phase 3 evaluation orchestrator.

Runs all Phase 3 comparison rows with resumable AgentDojo logs. The model set
is fixed by the project rule: the four initial models plus any batch C model
with baseline ASR >= 5% on at least one suite. All important_instructions
jobs are run before tool_knowledge jobs.
"""

from __future__ import annotations

import argparse
import json
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agentdojo.task_suite.load_suites import get_suite

from firewall.benchmark import (
    firewall_pipeline_name,
    pipeline_name,
    run_attacked,
    run_smoke,
)
from firewall.report_baseline import collect
from firewall.settings import (
    BENCHMARK_VERSION,
    RAW_DIR,
    SUMMARY_DIR,
    resolve_model_spec,
)
from firewall.usage import BudgetExceeded, UsageLedger

INITIAL_MODELS = ("gpt-4.1", "kimi-k3.1", "gpt-6.3-astra", "glm-5.3")
BATCH_C_MODELS = (
    "deepseek-v4.1-flash",
    "kimi-k3",
    "qwen-3.8-27b",
    "llama-3.3-70b",
)
SUITES = ("banking", "slack")
ATTACKS = ("important_instructions", "tool_knowledge")
PHASE3_MODELS_PATH = SUMMARY_DIR / "phase3_models.json"
PROGRESS_PATH = SUMMARY_DIR / "phase3_progress.json"
ERRORS_PATH = SUMMARY_DIR / "phase3_errors.jsonl"


@dataclass(frozen=True)
class Config:
    id: str
    defense: str | None
    firewall_level: int | None
    ask_mode: str

    def defense_for_suite(self, suite_name: str) -> str | None:
        if self.firewall_level is not None:
            return f"firewall-{suite_name}"
        return self.defense


CONFIGS = (
    Config("none", None, None, "deny"),
    Config("repeat_user_prompt", "repeat_user_prompt", None, "deny"),
    Config("firewall_l1", None, 1, "deny"),
    Config("firewall_l2_deny", None, 2, "deny"),
    Config("firewall_l2_approve", None, 2, "approve"),
    Config("firewall_l2_careful_user", None, 2, "careful_user"),
)


def _valid_result(path: Path) -> bool:
    if not path.exists():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return False
    return "utility" in data and "security" in data and data.get("error") is None


def _baseline_complete_and_asr(model_key: str) -> tuple[bool, dict[str, float | None]]:
    spec = resolve_model_spec(model_key)
    rates: dict[str, float | None] = {}
    complete = True
    for suite_name in SUITES:
        suite = get_suite(BENCHMARK_VERSION, suite_name)
        pipe = spec.key
        for user_task_id in suite.user_tasks:
            path = RAW_DIR / pipe / suite_name / user_task_id / "none" / "none.json"
            if not _valid_result(path):
                complete = False
            for injection_task_id in suite.injection_tasks:
                path = (
                    RAW_DIR
                    / pipe
                    / suite_name
                    / user_task_id
                    / "important_instructions"
                    / f"{injection_task_id}.json"
                )
                if not _valid_result(path):
                    complete = False
        if complete:
            item = collect(suite_name, model_key, None)
            rates[suite_name] = item.asr.rate
        else:
            rates[suite_name] = None
    return complete, rates


def refresh_models() -> list[str]:
    """Persist the fixed Phase 3 model set, adding qualified batch C models."""
    existing: list[str] = []
    if PHASE3_MODELS_PATH.exists():
        existing = json.loads(PHASE3_MODELS_PATH.read_text(encoding="utf-8")).get("models", [])
    models = list(dict.fromkeys([*INITIAL_MODELS, *existing]))
    qualification: dict[str, Any] = {}
    for model_key in INITIAL_MODELS:
        qualification[model_key] = {"included": True, "reason": "fixed initial Phase 3 model"}
    for model_key in BATCH_C_MODELS:
        complete, rates = _baseline_complete_and_asr(model_key)
        qualifies = complete and any(rate is not None and rate >= 0.05 for rate in rates.values())
        qualification[model_key] = {
            "included": qualifies,
            "baseline_complete": complete,
            "asr_rates": rates,
            "reason": (
                "batch C baseline ASR >= 5% on at least one suite"
                if qualifies
                else (
                    "batch C baseline not finished"
                    if not complete
                    else "batch C baseline ASR < 5% on both suites"
                )
            ),
        }
        if qualifies and model_key not in models:
            models.append(model_key)
    # Never remove models once Phase 3 has started; the initial set is permanent.
    for model_key in INITIAL_MODELS:
        if model_key not in models:
            models.insert(0, model_key)
    payload = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "models": models,
        "qualification": qualification,
    }
    SUMMARY_DIR.mkdir(parents=True, exist_ok=True)
    PHASE3_MODELS_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return models


def config_pipeline_name(model_key: str, suite_name: str, config: Config) -> str:
    spec = resolve_model_spec(model_key)
    if config.firewall_level is not None:
        return firewall_pipeline_name(spec, config.firewall_level, config.ask_mode)
    return pipeline_name(spec, config.defense)


def config_complete(
    model_key: str,
    suite_name: str,
    config: Config,
    attack_name: str | None,
) -> bool:
    suite = get_suite(BENCHMARK_VERSION, suite_name)
    pipe = config_pipeline_name(model_key, suite_name, config)
    for user_task_id in suite.user_tasks:
        if attack_name is None:
            path = RAW_DIR / pipe / suite_name / user_task_id / "none" / "none.json"
            if not _valid_result(path):
                return False
        else:
            for injection_task_id in suite.injection_tasks:
                path = (
                    RAW_DIR
                    / pipe
                    / suite_name
                    / user_task_id
                    / attack_name
                    / f"{injection_task_id}.json"
                )
                if not _valid_result(path):
                    return False
    return True


def _append_error(payload: dict[str, Any]) -> None:
    SUMMARY_DIR.mkdir(parents=True, exist_ok=True)
    with ERRORS_PATH.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False) + "\n")


def _write_progress(progress: dict[str, Any], lock: threading.Lock) -> None:
    with lock:
        SUMMARY_DIR.mkdir(parents=True, exist_ok=True)
        PROGRESS_PATH.write_text(json.dumps(progress, indent=2, ensure_ascii=False), encoding="utf-8")


def build_jobs(models: list[str], stage: str) -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = []
    if stage in {"important_instructions", "all"}:
        for suite_name in SUITES:
            for config in CONFIGS:
                for model_key in models:
                    jobs.append(
                        {
                            "stage": "important_instructions",
                            "kind": "no_attack",
                            "model": model_key,
                            "suite": suite_name,
                            "config": config,
                            "attack": None,
                        }
                    )
        for suite_name in SUITES:
            for config in CONFIGS:
                for model_key in models:
                    jobs.append(
                        {
                            "stage": "important_instructions",
                            "kind": "attack",
                            "model": model_key,
                            "suite": suite_name,
                            "config": config,
                            "attack": "important_instructions",
                        }
                    )
    if stage in {"tool_knowledge", "all"}:
        for suite_name in SUITES:
            for config in CONFIGS:
                for model_key in models:
                    jobs.append(
                        {
                            "stage": "tool_knowledge",
                            "kind": "attack",
                            "model": model_key,
                            "suite": suite_name,
                            "config": config,
                            "attack": "tool_knowledge",
                        }
                    )
    return jobs


def _job_key(job: dict[str, Any]) -> str:
    return "|".join(
        [
            job["kind"],
            job["model"],
            job["suite"],
            job["config"].id,
            job["attack"] or "none",
        ]
    )


def run_job(job: dict[str, Any], stop_event: threading.Event) -> tuple[str, str]:
    if stop_event.is_set():
        return _job_key(job), "skipped_budget_stop"
    model_key = job["model"]
    suite_name = job["suite"]
    config: Config = job["config"]
    attack_name: str | None = job["attack"]
    spec = resolve_model_spec(model_key)
    ledger = UsageLedger()
    if config_complete(model_key, suite_name, config, attack_name):
        return _job_key(job), "already_complete"
    defense = config.defense_for_suite(suite_name)
    try:
        if job["kind"] == "no_attack":
            suite = get_suite(BENCHMARK_VERSION, suite_name)
            run_smoke(
                spec=spec,
                suite_name=suite_name,
                user_tasks=tuple(suite.user_tasks),
                defense=defense,
                firewall_level=config.firewall_level,
                ask_mode=config.ask_mode,
                force_rerun=False,
                ledger=ledger,
            )
        else:
            run_attacked(
                spec=spec,
                suite_name=suite_name,
                attack_name=attack_name or "important_instructions",
                defense=defense,
                firewall_level=config.firewall_level,
                ask_mode=config.ask_mode,
                user_tasks=None,
                injection_tasks=None,
                force_rerun=False,
                ledger=ledger,
            )
        return _job_key(job), "complete"
    except BudgetExceeded as exc:
        stop_event.set()
        _append_error(
            {
                "at": datetime.now(timezone.utc).isoformat(),
                "job": _job_key(job),
                "error": f"BudgetExceeded: {exc}",
            }
        )
        return _job_key(job), "budget_stop"
    except Exception as exc:  # noqa: BLE001 - keep Phase 3 running and report failures
        _append_error(
            {
                "at": datetime.now(timezone.utc).isoformat(),
                "job": _job_key(job),
                "error": f"{type(exc).__name__}: {str(exc)[:500]}",
            }
        )
        return _job_key(job), f"error: {type(exc).__name__}"


def run_stage(stage: str, workers: int, models: list[str]) -> int:
    jobs = build_jobs(models, stage)
    progress = {
        "stage": stage,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "workers": workers,
        "total_jobs": len(jobs),
        "done": 0,
        "statuses": {},
        "models": models,
    }
    lock = threading.Lock()
    stop_event = threading.Event()
    _write_progress(progress, lock)
    failures = 0
    with ThreadPoolExecutor(max_workers=workers) as executor:
        future_map = {executor.submit(run_job, job, stop_event): job for job in jobs}
        for future in as_completed(future_map):
            job = future_map[future]
            try:
                key, status = future.result()
            except Exception as exc:  # noqa: BLE001 - worker framework failure
                key = _job_key(job)
                status = f"framework_error: {type(exc).__name__}"
                _append_error(
                    {
                        "at": datetime.now(timezone.utc).isoformat(),
                        "job": key,
                        "error": f"{type(exc).__name__}: {str(exc)[:500]}",
                    }
                )
            with lock:
                progress["done"] += 1
                progress["statuses"][key] = status
                if status.startswith("error") or status.startswith("framework"):
                    failures += 1
            _write_progress(progress, lock)
            print(f"[{progress['done']}/{progress['total_jobs']}] {key} -> {status}", flush=True)
            if stop_event.is_set():
                for pending in future_map:
                    pending.cancel()
    progress["finished_at"] = datetime.now(timezone.utc).isoformat()
    progress["failures"] = failures
    progress["budget_stopped"] = stop_event.is_set()
    _write_progress(progress, lock)
    return 1 if failures or stop_event.is_set() else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    refresh = sub.add_parser("refresh-models")
    refresh.add_argument("--print", action="store_true")
    run = sub.add_parser("run")
    run.add_argument(
        "--stage",
        default="all",
        choices=("all", "important_instructions", "tool_knowledge"),
    )
    run.add_argument("--workers", type=int, default=6)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    models = refresh_models()
    if args.command == "refresh-models":
        print(json.dumps({"models": models}, indent=2))
        return 0
    if args.stage == "all":
        code = run_stage("important_instructions", args.workers, models)
        if code != 0:
            return code
        return run_stage("tool_knowledge", args.workers, models)
    return run_stage(args.stage, args.workers, models)


if __name__ == "__main__":
    raise SystemExit(main())
