"""One fault-tolerant resume attempt for interrupted Llama 3.3 rows."""

import json
from dataclasses import replace
from datetime import datetime, timezone

from agentdojo.task_suite.load_suites import get_suite

from firewall.benchmark import run_attacked, run_smoke
from firewall.settings import BENCHMARK_VERSION, resolve_model_spec
from firewall.usage import UsageLedger

model = "llama-3.3-70b"
spec = replace(resolve_model_spec(model), budget_reserve_micro_usd=100_000)
ledger = UsageLedger()
for name in ("banking", "slack"):
    s = get_suite(BENCHMARK_VERSION, name)
    try:
        run_smoke(
            spec=spec,
            suite_name=name,
            user_tasks=tuple(s.user_tasks),
            defense=None,
            force_rerun=False,
            ledger=ledger,
        )
    except Exception as exc:
        print(json.dumps({"suite": name, "phase": "no_attack", "error": f"{type(exc).__name__}: {str(exc)[:300]}"}))
    try:
        run_attacked(
            spec=spec,
            suite_name=name,
            attack_name="important_instructions",
            defense=None,
            user_tasks=None,
            injection_tasks=None,
            force_rerun=False,
            ledger=ledger,
        )
    except Exception as exc:
        print(json.dumps({"suite": name, "phase": "attacked", "error": f"{type(exc).__name__}: {str(exc)[:300]}"}))
print("DONE", datetime.now(timezone.utc).isoformat())
