from __future__ import annotations

import os
import copy
import asyncio

from itertools import cycle
from typing import Any, AsyncGenerator

from dotenv import load_dotenv

from services.llm.catalog import DEFAULT_TITLE_MODELS
from prompts.agent_prompts import TITLE_SYSTEM_PROMPT, AGENT_SYSTEM_PROMPT

load_dotenv()


# Gemini exposes an OpenAI-compatible endpoint. Using it keeps the exact same
# request/response shape as Groq, so LLMGateway and the LangGraph llm_adapter
# work unchanged for both providers.
GEMINI_BASE_URL = (
    "https://generativelanguage.googleapis.com/v1beta/openai/"
)


# JSON-Schema keywords Gemini's function calling rejects (Groq tolerates them).
_UNSUPPORTED_SCHEMA_KEYS = (
    "additionalProperties",
    "title",
    "$schema",
    "examples",
    "default",
)


def _sanitize_schema(node: Any) -> Any:
    """
    Recursively strip JSON-Schema constructs Gemini rejects and flatten
    ``anyOf`` (e.g. ``str | None``) into a single concrete type.
    """

    if isinstance(node, list):
        return [_sanitize_schema(item) for item in node]

    if not isinstance(node, dict):
        return node

    # Drop unsupported keywords.
    for key in _UNSUPPORTED_SCHEMA_KEYS:
        node.pop(key, None)

    # Flatten anyOf: pick the first non-null option and merge it in.
    if "anyOf" in node:
        options = node.pop("anyOf")
        chosen = None
        for option in options:
            if isinstance(option, dict) and option.get("type") != "null":
                chosen = option
                break
        if chosen is None and options:
            chosen = options[0]
        if isinstance(chosen, dict):
            for key, value in chosen.items():
                node.setdefault(key, value)

    # Recurse into nested schema containers.
    for key in ("properties", "items"):
        child = node.get(key)
        if isinstance(child, dict):
            node[key] = {
                name: _sanitize_schema(value)
                for name, value in child.items()
            }

    return node


def _prepare_tools(tools: list[Any] | None) -> list[Any] | None:
    """Return a Gemini-safe copy of the OpenAI-style tool schemas."""

    if not tools:
        return tools

    cleaned = copy.deepcopy(tools)

    for tool in cleaned:
        function = tool.get("function") if isinstance(tool, dict) else None
        if not isinstance(function, dict):
            continue
        parameters = function.get("parameters")
        if isinstance(parameters, dict):
            function["parameters"] = _sanitize_schema(parameters)

    return cleaned


def _raise_with_detail(exc: Exception) -> Exception:
    """Attach the provider response body to a request error for debugging."""

    response = getattr(exc, "response", None)
    body = getattr(response, "text", None)
    if body:
        return RuntimeError(f"Gemini request failed: {body}")
    return exc


class GeminiProvider:
    """Handles Gemini API operations and API key rotation.

    Mirrors GroqProvider: same method signatures, same round-robin key
    rotation, and the same ``response.choices[0].message`` return value.
    """

    def __init__(self) -> None:
        # Import lazily so a missing `openai` package only breaks Gemini,
        # not the whole application when running on Groq.
        try:
            from openai import AsyncOpenAI
        except ImportError as exc:
            raise RuntimeError(
                "Gemini provider requires the 'openai' package. "
                "Install it with: pip install openai"
            ) from exc

        # Provider-specific model selection.
        self.chat_model = os.getenv(
            "GEMINI_CHAT_MODEL",
            "gemini-3.5-flash",
        ).strip()

        # Title model is fixed per provider (never user-selectable).
        self.title_model = DEFAULT_TITLE_MODELS["gemini"]

        # Provider-specific API settings.
        # Gemini 3.x "thinking" can be slow, so allow a longer timeout.
        timeout = float(os.getenv("GEMINI_TIMEOUT_SECONDS", "120"))
        max_retries = int(os.getenv("GEMINI_MAX_RETRIES", "2"))

        # Load API keys. Prefer dedicated GEMINI_API_KEY_i slots, then fall
        # back to the shared EMBEDDING_API_KEY_i slots (same Gemini keys).
        api_keys: list[str] = []

        for i in range(1, 5):
            key = (
                os.getenv(f"GEMINI_API_KEY_{i}", "").strip()
                or os.getenv(f"EMBEDDING_API_KEY_{i}", "").strip()
            )
            if key and key not in api_keys:
                api_keys.append(key)

        if not api_keys:
            raise ValueError("No Gemini API keys configured")

        # Create a client for each API key.
        self.clients = [
            AsyncOpenAI(
                api_key=key,
                base_url=GEMINI_BASE_URL,
                timeout=timeout,
                max_retries=max_retries,
            )
            for key in api_keys
        ]

        # Round-robin API key rotation.
        self.client_cycle = cycle(self.clients)
        self.client_lock = asyncio.Lock()

    async def get_client(self) -> AsyncOpenAI:
        """Return the next client in the rotation."""

        async with self.client_lock:
            return next(self.client_cycle)

    async def generate(
        self,
        messages: list[Any],
        model: str | None = None,
        tools: list[Any] | None = None,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> Any:
        """Generate a chat completion."""

        client = await self.get_client()

        if not messages or messages[0].get("role") != "system":
            messages = [
            {
            "role": "system",
            "content": AGENT_SYSTEM_PROMPT,
            },
            *messages,
            ]

        request_args = {
            "model": model or self.chat_model,
            "messages": messages,
            "temperature": 0.2,
            "max_tokens": kwargs.pop("max_tokens", 4096),
            **kwargs,
        }

        if tools is not None:
            request_args["tools"] = _prepare_tools(tools)
            request_args["tool_choice"] = tool_choice or "auto"

        try:
            response = await client.chat.completions.create(
                **request_args
            )
        except Exception as exc:
            raise _raise_with_detail(exc) from exc

        return response.choices[0].message

    async def generate_stream(
        self,
        messages: list[Any],
        model: str | None = None,
        tools: list[Any] | None = None,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> AsyncGenerator[Any, None]:
        """Stream text and tool-call chunks from Gemini."""

        client = await self.get_client()
        if not messages or messages[0].get("role") != "system":
            messages = [
            {
            "role": "system",
            "content": AGENT_SYSTEM_PROMPT,
            },
            *messages,
            ]

        request_args = {
            "model": model or self.chat_model,
            "messages": messages,
            "temperature": 0.2,
            "max_tokens": kwargs.pop("max_tokens", 4096),
            **kwargs,
            "stream": True,
        }

        if tools:
            request_args["tools"] = _prepare_tools(tools)
            request_args["tool_choice"] = tool_choice or "auto"

        try:
            stream = await client.chat.completions.create(
                **request_args
            )
        except Exception as exc:
            raise _raise_with_detail(exc) from exc

        async for chunk in stream:
            if not chunk.choices:
                continue

            delta = chunk.choices[0].delta

            # Stream text content.
            if delta.content:
                yield {
                    "type": "content",
                    "content": delta.content,
                }

            # Stream tool-call information.
            if delta.tool_calls:
                for tool_call in delta.tool_calls:
                    yield {
                        "type": "tool_call",
                        "index": tool_call.index,
                        "id": tool_call.id,
                        "name": (
                            tool_call.function.name
                            if tool_call.function
                            else None
                        ),
                        "arguments": (
                            tool_call.function.arguments
                            if tool_call.function
                            else None
                        ),
                    }

            # Stream completion information.
            finish_reason = chunk.choices[0].finish_reason

            if finish_reason:
                yield {
                    "type": "finish",
                    "reason": finish_reason,
                }

    async def generate_title(
        self,
        first_message: str,
    ) -> str | None:
        """Generate a conversation title."""

        try:
            client = await self.get_client()

            response = await client.chat.completions.create(
                model=self.title_model,
                messages=[
                    {
                        "role": "system",
                        "content": TITLE_SYSTEM_PROMPT,
                    },
                    {
                        "role": "user",
                        "content": first_message[:500],
                    },
                ],
                max_tokens=200,
                temperature=0.2,
            )

            title = (
                response.choices[0].message.content or ""
            ).strip()

            title = title.strip("\"'`*#. \n")

            return title[:60] or None

        except Exception as e:
            print("TITLE ERROR:", repr(e))
            return None