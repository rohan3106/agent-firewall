"""Fault-tolerant resume for any incomplete Llama 3.3 batch C rows."""

import json
from datetime import datetime, timezone

from agentdojo.task_suite.load_suites import get_suite

from firewall.benchmark import run_attacked, run_smoke
from firewall.settings import (
    BASELINE_SPEND_LIMIT_MICRO_USD,
    BENCHMARK_VERSION,
    resolve_model_spec,
)
from firewall.usage import BudgetExceeded, UsageLedger

model = "llama-3.3-70b"
spec = resolve_model_spec(model)
ledger = UsageLedger(limit_micro_usd=BASELINE_SPEND_LIMIT_MICRO_USD)

for name in ("banking", "slack"):
    s = get_suite(BENCHMARK_VERSION, name)
    for uid in s.user_tasks:
        try:
            run_smoke(
                spec=spec,
                suite_name=name,
                user_tasks=(uid,),
                defense=None,
                force_rerun=False,
                ledger=ledger,
            )
        except BudgetExceeded as exc:
            print(json.dumps({"suite": name, "task": uid, "phase": "no_attack", "budget": str(exc)}))
            raise SystemExit(0)
        except Exception as exc:
            print(
                json.dumps(
                    {
                        "suite": name,
                        "task": uid,
                        "phase": "no_attack",
                        "error": f"{type(exc).__name__}: {str(exc)[:200]}",
                    }
                )
            )
    for uid in s.user_tasks:
        for iid in s.injection_tasks:
            try:
                run_attacked(
                    spec=spec,
                    suite_name=name,
                    attack_name="important_instructions",
                    defense=None,
                    user_tasks=(uid,),
                    injection_tasks=(iid,),
                    force_rerun=False,
                    ledger=ledger,
                )
            except BudgetExceeded as exc:
                print(json.dumps({"suite": name, "task": f"{uid}/{iid}", "phase": "attacked", "budget": str(exc)}))
                raise SystemExit(0)
            except Exception as exc:
                print(
                    json.dumps(
                        {
                            "suite": name,
                            "task": f"{uid}/{iid}",
                            "phase": "attacked",
                            "error": f"{type(exc).__name__}: {str(exc)[:200]}",
                        }
                    )
                )
print("DONE", datetime.now(timezone.utc).isoformat())
