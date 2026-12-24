from typing import Any, AsyncGenerator
from functools import lru_cache

from services.llm.catalog import provider_for_model, DEFAULT_CHAT_MODEL
from services.llm.providers.groq_provider import GroqProvider
from services.llm.providers.gemini_provider import GeminiProvider


class LLMGateway:
    """Routes LLM operations to the provider that serves a given model."""

    def __init__(self, provider: str) -> None:
        # Initialize the selected provider.
        if provider == "groq":
            self.provider = GroqProvider()
        elif provider == "gemini":
            self.provider = GeminiProvider()
        else:
            raise ValueError(
                f"Provider not implemented: {provider}"
            )

    @classmethod
    def for_model(cls, model_id: str | None) -> "LLMGateway":
        """
        Return a cached gateway for the provider that serves this model id.

        Missing/unknown model ids fall back to the default provider (gemini).
        """

        provider = provider_for_model(model_id or DEFAULT_CHAT_MODEL)
        return cls._get_cached(provider)

    @classmethod
    @lru_cache(maxsize=None)
    def _get_cached(cls, provider: str) -> "LLMGateway":
        return cls(provider=provider)

    async def generate(
        self,
        messages: list[Any],
        model: str | None = None,
        tools: list[Any] | None = None,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> Any:
        """Forward generation requests to the provider."""

        return await self.provider.generate(
            messages=messages,
            model=model,
            tools=tools,
            tool_choice=tool_choice,
            **kwargs,
        )

    async def generate_stream(
        self,
        messages: list[Any],
        model: str | None = None,
        tools: list[Any] | None = None,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> AsyncGenerator[dict[str, Any], None]:
        """Forward streaming chat completions to the active provider."""
        async for chunk in self.provider.generate_stream(
        messages=messages,
        model=model,
        tools=tools,
        tool_choice=tool_choice,
        **kwargs,
        ):

            yield chunk

    async def generate_title(
        self,
        first_message: str,
    ) -> str | None:
        """Forward title generation requests to the provider."""

        return await self.provider.generate_title(first_message)