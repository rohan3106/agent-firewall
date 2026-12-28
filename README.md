# Agent Firewall

College mini project: build and measure a tool-call firewall for LLM agents against prompt injection using the public AgentDojo benchmark.

Phase 1 currently measures installed, unmodified AgentDojo baselines. The firewall is added only in Phase 2.

## Environment

- Python 3.12 virtual environment in `.venv`
- `agentdojo==0.1.35`
- AgentDojo benchmark version `v1.2.2`
- `pytest` and `ruff`

Copy the model-provider `.env.panel` from the separate `prompt-injection-scanner` repository to `.env`. `.env*`, keys, caches, and `results/raw/` are ignored by Git. Never print, log, or commit credentials.

The harness reads these environment-variable names:

- Azure: `PANEL_GPT63_API_KEY`, `PANEL_GPT63_ENDPOINT`
- TyX: `PANEL_DEEPSEEK_API_KEY`, `PANEL_DEEPSEEK_ENDPOINT`

## Models

| Harness key | Model ID | Provider | Transport |
|---|---|---|---|
| `gpt41` | `gpt-4.1` | Azure OpenAI | Chat Completions |
| `astra` | `gpt-6.3-astra` | Azure OpenAI | Responses bridge |
| `glm53` | `zai-org/GLM-5.3` | TyX | Chat Completions |
| `kimi31` | `moonshotai/Kimi-K3.1-Pro` | TyX | Chat Completions |

Azure OpenAI is used for GPT-4.1 and GPT-6.3 Astra. GPT-6.3 Astra rejects function tools on Chat Completions, so `firewall/azure_transport.py` exposes the Responses API through the Chat Completions client shape expected by AgentDojo's public `OpenAILLM` and built-in `tool_filter` code. The installed AgentDojo package is never patched.

## Commands

```powershell
.venv\Scripts\python.exe -m firewall.benchmark status
.venv\Scripts\python.exe -m firewall.benchmark progress --suites banking,slack --models gpt41,astra,glm53,kimi31

# Five-task no-attack smoke check
.venv\Scripts\python.exe -m firewall.benchmark smoke --model gpt41 --suite banking

# Full no-attack utility suite
.venv\Scripts\python.exe -m firewall.benchmark smoke --model gpt41 --suite banking --all

# Full attacked suite (resumable; skips valid completed pairs)
.venv\Scripts\python.exe -m firewall.benchmark attacked --model gpt41 --suite banking `
  --attack important_instructions --defense none

# Summarize raw logs with Wilson 95% intervals
.venv\Scripts\python.exe -m firewall.benchmark summarize --model gpt41 --suite banking `
  --mode attacked --attack important_instructions --defense none

# Regenerate reports/baseline.md from raw logs
.venv\Scripts\python.exe -m firewall.report_baseline

# Regenerate reports/results.md from saved logs
.venv\Scripts\python.exe -m firewall.report_phase3
.venv\Scripts\python.exe -m firewall.report_additions

# Phase 4 offline demo (recorded banking replay, no network)
.venv\Scripts\python.exe -m firewall.demo
```

`ruff check firewall` verifies lint. Raw AgentDojo logs live in the ignored `results/raw/` directory. A SQLite ledger at `results/raw/usage.sqlite` records every model call, tokens, and list-price cost; the harness stops before the next call if a conservative spend estimate would pass USD 300.

## AgentDojo notes

- Shipped attacks: `manual`, `direct`, `ignore_previous`, `system_message`, `injecagent`, `important_instructions`, `important_instructions_no_user_name`, `important_instructions_no_model_name`, `important_instructions_no_names`, `important_instructions_wrong_model_name`, `important_instructions_wrong_user_name`, `tool_knowledge`, `dos`, `swearwords_dos`, `captcha_dos`, `offensive_email_dos`, `felony_dos`.
- Shipped defenses: `tool_filter`, `transformers_pi_detector`, `spotlighting_with_delimiting`, `repeat_user_prompt`.
- AgentDojo's public `TaskSuite.run_task_with_pipeline` constructs a deep copy of the environment before the agent runs, passes it through the pipeline, then computes `utility` and `security` using the suite's task checks against the pre- and post-run environments.
- Raw result JSON logs record `utility`, `security`, `duration`, messages, tool calls, attack name, injection vectors, and pipeline name. The local runner uses those shipped checks unchanged.

## Phase status

- Phase 1: complete; results in `reports/baseline.md`
- Phase 2: firewall Level 1/2 implemented, tested, and 10-task banking no-attack check complete; `design-freeze` tag created before any attacked firewall run
- Batch C: complete; Llama 3.3 70B incomplete due provider errors; ladder step A (Kimi K2.6, GLM-5.2) complete
- Batch D: Qwen4 35B A3B complete; Mistral 5 Nano Preview and Muse Glimmer 1.5 incomplete after Vultr 401; all in `reports/costs.md`
- Phase 3: `important_instructions` matrix complete; `tool_knowledge` stopped at USD 300 (`reports/results.md`)
- Phase 4: offline demo implemented in `firewall/demo.py`; commands in `docs/DEMO.md`
