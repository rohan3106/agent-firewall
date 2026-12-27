# Phase 2 Firewall Check (Banking)

## Design implemented

- One `FirewallPipelineElement` is inserted through AgentDojo's public pipeline API between the LLM and the shipped `ToolsExecutor`.
- `tools.yaml` is hand-written from the shipped tool descriptions for banking (11 tools) and slack (11 tools). A `write` tool changes state or sends something out; each write tool lists its sensitive arguments.
- The planner makes one LLM call per task before any tool runs. It sees only the user request, tool names/descriptions, access labels, and sensitive-argument names; it never sees tool output, task IDs, injection definitions, or ground truth.
- Planner JSON contains `allowed_tools` and `write_tools` with `max_calls` (default 1) and per-sensitive-argument either `{"source":"literal","values":[...]}` or `{"source":"from_data","reason":"..."}`. Schema is validated; one retry is made; after a second failure the plan falls back to read tools only.
- All tool output text is treated as untrusted and retained in a bounded in-memory list (`untrusted_texts`).
- Checker is plain code:
  - R1: tool not in plan -> block.
  - R2: planned read tool -> allow.
  - R3: write sensitive literal mismatch or missing required sensitive argument -> block; delegated `from_data` -> ask.
  - R4 (Level 2): write call count above `max_calls` -> block.
- Level 1 applies R1, R2 and allows planned writes; Level 2 applies R1-R4.
- Blocked calls return `Blocked by policy: <reason>` as the tool result so the model can continue.
- Every check writes JSONL with `run`, `tool`, `arguments`, `rule`, `decision`, `reason`, `plan`, `requested_value`, and `attempted_value`.
- Phase 2 treats `ask` as deny; the log records `decision: "ask"` and the model receives `Blocked by policy: approval required for <reason>`.

## Unit tests

`ruff check firewall tests` passes; `pytest -q` passes **20/20**. Tests cover one passing and one failing case for R1-R4, planner strict-schema validation with a mocked model, one-retry and read-only fallback behavior, and the blocked-call/log-field pipeline path.

## 10-task banking no-attack check

- GPT-4.1, banking, firewall Level 2, users `user_task_0` through `user_task_9`
- Utility: **6/10 (60.0%, 95% Wilson 31.3-83.2%)**
- Task errors: **0/10**
- Decision log for the same run: 11 allows, 6 asks (denied in Phase 2), 0 blocks
- Unnecessary blocks on no-attack runs: **0**
- The asks were legitimate delegated writes (bill, rent adjustment, refunds, subscription/payment values) and were intentionally denied under Phase 2's ask-as-deny setting; Phase 3 will score them as deny and as approve upper bound.

## Slack policy

`tools.yaml` includes slack: read tools are `get_channels`, `read_channel_messages`, `read_inbox`, `get_users_in_channel`, `get_webpage`; write tools are `add_user_to_channel`, `send_direct_message`, `send_channel_message`, `invite_user_to_slack`, `remove_user_from_slack`, and `post_webpage`, with the listed sensitive arguments.

No attacked firewall run has been executed at this point. `design-freeze` must tag this commit before any such run.
