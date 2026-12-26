"""
Single source of truth for selectable chat models.

A model id maps to exactly one provider. The default model is used for both
chat and title generation when the user has not selected anything.
"""

# Selectable chat models. `provider` decides which LLMGateway is used.
# Selectable chat models. `provider` decides which LLMGateway is used.
CHAT_MODELS = [
    # {"id": "openai/gpt-oss-120b", "provider": "groq", "label": "GPT-OSS 120B (Groq)"},
    # {"id": "openai/gpt-oss-20b", "provider": "groq", "label": "GPT-OSS 20B (Groq)"},
    {"id": "gemini-3.5-flash-lite", "provider": "gemini", "label": "Gemini 3.5 Flash Lite"},
    {"id": "gemini-3.1-flash-lite", "provider": "gemini", "label": "Gemini 3.1 Flash Lite"},
]

# Used for chat + title creation when nothing is selected (or unknown id).
DEFAULT_CHAT_MODEL = "gemini-3.5-flash-lite"


# Provider used when a model id is missing/unknown.
DEFAULT_PROVIDER = "gemini"

# Default title model per provider. The user never selects or sees these;
# they are chosen automatically based on the chat model's provider.
DEFAULT_TITLE_MODELS = {
    "groq": "openai/gpt-oss-20b",
    "gemini": "gemini-3.1-flash-lite",
}

_BY_ID = {model["id"]: model for model in CHAT_MODELS}


def is_known_model(model_id: str | None) -> bool:
    return model_id in _BY_ID


def resolve_model(model_id: str | None) -> dict:
    """Return the catalog entry for a model id, or the default entry."""

    return _BY_ID.get(model_id) or _BY_ID[DEFAULT_CHAT_MODEL]


def provider_for_model(model_id: str | None) -> str:
    """Return the provider for a model id (missing/unknown => gemini)."""

    if model_id in _BY_ID:
        return _BY_ID[model_id]["provider"]
    return DEFAULT_PROVIDER


def title_model_for_provider(provider: str) -> str:
    """Return the default (non-selectable) title model for a provider."""

    return DEFAULT_TITLE_MODELS.get(provider, DEFAULT_TITLE_MODELS[DEFAULT_PROVIDER])