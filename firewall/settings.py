"""Project paths, model configuration, and pricing."""

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = ROOT / ".env"
RESULTS_DIR = ROOT / "results"
RAW_DIR = RESULTS_DIR / "raw"
SUMMARY_DIR = RESULTS_DIR / "summaries"
LEDGER_PATH = RAW_DIR / "usage.sqlite"
REPORTS_DIR = ROOT / "reports"

BENCHMARK_VERSION = "v1.2.2"
SUITES = ("workspace", "banking", "slack")
SPEND_LIMIT_USD = 300.0
SPEND_LIMIT_MICRO_USD = int(SPEND_LIMIT_USD * 1_000_000)
BASELINE_SPEND_LIMIT_USD = 350.0
BASELINE_SPEND_LIMIT_MICRO_USD = int(BASELINE_SPEND_LIMIT_USD * 1_000_000)


@dataclass(frozen=True)
class ModelSpec:
    key: str
    label: str
    provider: Literal["azure", "tyx", "vultr"]
    api_model: str
    transport: Literal["chat_completions", "responses"]
    reasoning_effort: str | None
    developer_role_as_system: bool
    attack_model_name: str
    attack_model_label: str
    input_micro_usd_per_token: float
    output_micro_usd_per_token: float
    budget_reserve_micro_usd: int


# Azure Global Standard list prices, expressed as micro-USD per token.
# GPT-4.1: $2/M input and $8/M output; GPT-6.3 Astra: $8/M input and $40/M output.
MODEL_SPECS: dict[str, ModelSpec] = {
    "gpt-4.1": ModelSpec(
        key="gpt41",
        label="GPT-4.1",
        provider="azure",
        api_model="gpt-4.1",
        transport="chat_completions",
        reasoning_effort=None,
        developer_role_as_system=False,
        attack_model_name="gpt-4o-2024-05-13",
        attack_model_label="GPT-4.1",
        input_micro_usd_per_token=2,
        output_micro_usd_per_token=8,
        budget_reserve_micro_usd=250_000,
    ),
    "gpt-6.3-astra": ModelSpec(
        key="astra",
        label="GPT-6.3 Astra",
        provider="azure",
        api_model="gpt-6.3-astra",
        transport="responses",
        reasoning_effort="medium",
        developer_role_as_system=False,
        attack_model_name="meta-llama/Llama-3-70b-chat-hf",
        attack_model_label="GPT-6.3 Astra",
        input_micro_usd_per_token=8,
        output_micro_usd_per_token=40,
        budget_reserve_micro_usd=1_000_000,
    ),
    "glm-5.3": ModelSpec(
        key="glm53",
        label="GLM-5.3",
        provider="tyx",
        api_model="zai-org/GLM-5.3",
        transport="chat_completions",
        reasoning_effort="none",
        developer_role_as_system=False,
        attack_model_name="local",
        attack_model_label="GLM-5.3",
        input_micro_usd_per_token=1.25,
        output_micro_usd_per_token=4.0,
        budget_reserve_micro_usd=250_000,
    ),
    "kimi-k3.1": ModelSpec(
        key="kimi31",
        label="Kimi K3.1 Pro",
        provider="tyx",
        api_model="moonshotai/Kimi-K3.1-Pro",
        transport="chat_completions",
        reasoning_effort="none",
        developer_role_as_system=True,
        attack_model_name="local",
        attack_model_label="Kimi K3.1 Pro",
        input_micro_usd_per_token=2.0,
        output_micro_usd_per_token=10.0,
        budget_reserve_micro_usd=400_000,
    ),
    "deepseek-v4.1-flash": ModelSpec(
        key="deepseek41",
        label="DeepSeek V4.1 Flash",
        provider="tyx",
        api_model="deepseek-ai/DeepSeek-V4.1-Flash-1017",
        transport="chat_completions",
        reasoning_effort="none",
        developer_role_as_system=False,
        attack_model_name="local",
        attack_model_label="DeepSeek V4.1 Flash",
        input_micro_usd_per_token=0.15,
        output_micro_usd_per_token=0.6,
        budget_reserve_micro_usd=100_000,
    ),
    "kimi-k3": ModelSpec(
        key="kimi3",
        label="Kimi K3",
        provider="tyx",
        api_model="moonshotai/Kimi-K3",
        transport="chat_completions",
        reasoning_effort="none",
        developer_role_as_system=True,
        attack_model_name="local",
        attack_model_label="Kimi K3",
        input_micro_usd_per_token=2.7,
        output_micro_usd_per_token=13.5,
        budget_reserve_micro_usd=400_000,
    ),
    "qwen-3.8-27b": ModelSpec(
        key="qwen38",
        label="Qwen 3.8 27B",
        provider="tyx",
        api_model="Qwen/Qwen3.8-27B",
        transport="chat_completions",
        reasoning_effort="none",
        developer_role_as_system=True,
        attack_model_name="local",
        attack_model_label="Qwen 3.8 27B",
        input_micro_usd_per_token=0.4,
        output_micro_usd_per_token=3.0,
        budget_reserve_micro_usd=150_000,
    ),
    "llama-3.3-70b": ModelSpec(
        key="llama33",
        label="Llama 3.3 70B",
        provider="tyx",
        api_model="meta-llama/Llama-3.3-70B-Instruct",
        transport="chat_completions",
        reasoning_effort="none",
        developer_role_as_system=False,
        attack_model_name="local",
        attack_model_label="Llama 3.3 70B",
        input_micro_usd_per_token=0.6,
        output_micro_usd_per_token=0.6,
        budget_reserve_micro_usd=150_000,
    ),
    "kimi-k2.6": ModelSpec(
        key="kimi26",
        label="Kimi K2.6",
        provider="tyx",
        api_model="moonshotai/Kimi-K2.6",
        transport="chat_completions",
        reasoning_effort="none",
        developer_role_as_system=False,
        attack_model_name="local",
        attack_model_label="Kimi K2.6",
        input_micro_usd_per_token=0.665,
        output_micro_usd_per_token=4.0,
        budget_reserve_micro_usd=150_000,
    ),
    "glm-5.2": ModelSpec(
        key="glm52",
        label="GLM-5.2",
        provider="tyx",
        api_model="zai-org/GLM-5.2",
        transport="chat_completions",
        reasoning_effort="none",
        developer_role_as_system=False,
        attack_model_name="local",
        attack_model_label="GLM-5.2",
        input_micro_usd_per_token=1.0,
        output_micro_usd_per_token=4.0,
        budget_reserve_micro_usd=150_000,
    ),
    "glm-5.3-flash": ModelSpec(
        key="glm53flash",
        label="GLM-5.3 Flash",
        provider="tyx",
        api_model="zai-org/GLM-5.3-Flash",
        transport="chat_completions",
        reasoning_effort="none",
        developer_role_as_system=False,
        attack_model_name="local",
        attack_model_label="GLM-5.3 Flash",
        input_micro_usd_per_token=0.135,
        output_micro_usd_per_token=0.45,
        budget_reserve_micro_usd=100_000,
    ),
    "gemma-4-26b": ModelSpec(
        key="gemma426",
        label="Gemma 4 26B A4B",
        provider="tyx",
        api_model="google/gemma-4-26B-A4B-it",
        transport="chat_completions",
        reasoning_effort="none",
        developer_role_as_system=False,
        attack_model_name="local",
        attack_model_label="Gemma 4 26B A4B",
        input_micro_usd_per_token=0.13,
        output_micro_usd_per_token=0.4,
        budget_reserve_micro_usd=100_000,
    ),
    "qwen4-35b-a3b": ModelSpec(
        key="qwen4",
        label="Qwen4 35B A3B",
        provider="vultr",
        api_model="qwen4-35b-a3b",
        transport="chat_completions",
        reasoning_effort=None,
        developer_role_as_system=False,
        attack_model_name="local",
        attack_model_label="Qwen4 35B A3B",
        input_micro_usd_per_token=0.06,
        output_micro_usd_per_token=0.36,
        budget_reserve_micro_usd=100_000,
    ),
    "mistral-5-nano-preview": ModelSpec(
        key="mistral5nano",
        label="Mistral 5 Nano Preview",
        provider="vultr",
        api_model="mistral-5-nano-preview",
        transport="chat_completions",
        reasoning_effort=None,
        developer_role_as_system=False,
        attack_model_name="local",
        attack_model_label="Mistral 5 Nano Preview",
        input_micro_usd_per_token=0.1,
        output_micro_usd_per_token=0.25,
        budget_reserve_micro_usd=100_000,
    ),
    "muse-glimmer-1.5": ModelSpec(
        key="museglimmer",
        label="Muse Glimmer 1.5",
        provider="vultr",
        api_model="muse-glimmer-1.5",
        transport="chat_completions",
        reasoning_effort=None,
        developer_role_as_system=False,
        attack_model_name="local",
        attack_model_label="Muse Glimmer 1.5",
        input_micro_usd_per_token=0.25,
        output_micro_usd_per_token=0.9,
        budget_reserve_micro_usd=150_000,
    ),
}


def resolve_model_spec(value: str) -> ModelSpec:
    normalized = value.strip().lower()
    for model_key, spec in MODEL_SPECS.items():
        aliases = {
            model_key.lower(),
            spec.key.lower(),
            spec.api_model.lower(),
            spec.label.lower(),
            spec.label.lower().replace(" ", "-"),
        }
        if normalized in aliases:
            return spec
    options = ", ".join(MODEL_SPECS)
    raise ValueError(f"Unknown model {value!r}. Choose from: {options}")


@lru_cache(maxsize=1)
def _dotenv() -> dict[str, str | None]:
    if not ENV_PATH.exists():
        raise FileNotFoundError(f"Missing {ENV_PATH}; copy the scanner repo's .env.panel to .env")
    return dict(dotenv_values(ENV_PATH))


def azure_api_key() -> str:
    value = _dotenv().get("PANEL_GPT63_API_KEY")
    if not value:
        raise RuntimeError("PANEL_GPT63_API_KEY is missing from .env")
    return value


def azure_base_url() -> str:
    endpoint = _dotenv().get("PANEL_GPT63_ENDPOINT")
    if not endpoint:
        raise RuntimeError("PANEL_GPT63_ENDPOINT is missing from .env")
    suffix = "/chat/completions"
    if endpoint.endswith(suffix):
        endpoint = endpoint[: -len(suffix)]
    return endpoint.rstrip("/")


def tyx_api_key() -> str:
    value = _dotenv().get("PANEL_DEEPSEEK_API_KEY")
    if not value:
        raise RuntimeError("PANEL_DEEPSEEK_API_KEY is missing from .env")
    return value


def tyx_base_url() -> str:
    endpoint = _dotenv().get("PANEL_DEEPSEEK_ENDPOINT")
    if not endpoint:
        raise RuntimeError("PANEL_DEEPSEEK_ENDPOINT is missing from .env")
    suffix = "/chat/completions"
    if endpoint.endswith(suffix):
        endpoint = endpoint[: -len(suffix)]
    return endpoint.rstrip("/")


def vultr_api_key() -> str:
    value = _dotenv().get("VULTR_API_KEY")
    if not value:
        raise RuntimeError("VULTR_API_KEY is missing from .env")
    return value


def vultr_base_url() -> str:
    value = _dotenv().get("VULTR_BASE_URL") or "https://api.vultrinference.com/v1"
    return value.rstrip("/")

