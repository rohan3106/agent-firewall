# Deviations

## 2026-12-27 ? Phase 3 evaluation-only ask policy

Added before any Phase 3 attacked run.

- Phase 2 firewall behavior is unchanged: R1-R4, `tools.yaml`, and the planner prompt are frozen at `design-freeze` (`24e779f`).
- Phase 3 evaluates `ask` three ways:
  1. `deny` (strict): the requested canonical scoring.
  2. `approve`: approve every ask without a user check.
  3. `careful_user`: approve an ask only when that tool call with those sensitive values appears in the user task's ground-truth solution; otherwise deny.
- The careful-user decision lives exclusively in evaluation/runner code. The firewall still never reads ground truth, task IDs, injection definitions, or attacker goals. The evaluation runner injects a callback that compares the attempted call with the known task ground truth; the firewall only receives the callback result.
- This is a Phase 3 evaluation addition, not a change to the firewall's policy rules or planner.
