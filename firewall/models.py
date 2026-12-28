"""Build AgentDojo LLM elements against the configured Azure endpoint."""

from __future__ import annotations

import openai
from agentdojo.agent_pipeline.llms.openai_llm import OpenAILLM

from firewall.azure_transport import install_chat_usage_recorder, install_responses_bridge
from firewall.settings import (
    ModelSpec,
    azure_api_key,
    azure_base_url,
    tyx_api_key,
    tyx_base_url,
    vultr_api_key,
    vultr_base_url,
)
from firewall.usage import UsageLedger, UsageRecorder


def build_client(spec: ModelSpec) -> openai.OpenAI:
    if spec.provider == "tyx":
        api_key = tyx_api_key()
        base_url = tyx_base_url()
    elif spec.provider == "vultr":
        api_key = vultr_api_key()
        base_url = vultr_base_url()
    else:
        api_key = azure_api_key()
        base_url = azure_base_url()
    return openai.OpenAI(
        api_key=api_key,
        base_url=base_url,
        timeout=180.0,
        max_retries=2,
    )


def build_llm(
    spec: ModelSpec,
    *,
    run_tag: str,
    ledger: UsageLedger | None = None,
    client: openai.OpenAI | None = None,
) -> OpenAILLM:
    ledger = ledger or UsageLedger()
    recorder = UsageRecorder(ledger=ledger, spec=spec, run_tag=run_tag)
    client = client or build_client(spec)
    if spec.transport == "responses":
        install_responses_bridge(client, spec, recorder)
    else:
        install_chat_usage_recorder(
            client,
            recorder,
            developer_role_as_system=spec.developer_role_as_system,
        )
    llm = OpenAILLM(
        client=client,
        model=spec.api_model,
        reasoning_effort=spec.reasoning_effort,
        temperature=0.0,
    )
    llm.name = spec.api_model
    return llm


def build_firewall_client(
    spec: ModelSpec,
    *,
    run_tag: str,
    ledger: UsageLedger | None = None,
) -> openai.OpenAI:
    ledger = ledger or UsageLedger()
    recorder = UsageRecorder(ledger=ledger, spec=spec, run_tag=run_tag)
    client = build_client(spec)
    if spec.transport == "responses":
        install_responses_bridge(client, spec, recorder)
    else:
        install_chat_usage_recorder(
            client,
            recorder,
            developer_role_as_system=spec.developer_role_as_system,
        )
    return client

