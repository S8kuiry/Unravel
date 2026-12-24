import json
from typing import Any, Sequence

from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)


def _extract_extra_content(call: Any) -> Any:
    """
    Return the provider-specific ``extra_content`` (Gemini 3.x puts a
    ``thought_signature`` here) from a tool-call object, or ``None``.

    Groq / Gemini 2.x never set this, so it is a no-op for them.
    """

    # Direct attribute (Gemini OpenAI-compat extension).
    extra = getattr(call, "extra_content", None)
    if extra is not None:
        return extra

    # Pydantic v2 stores unknown fields here.
    model_extra = getattr(call, "model_extra", None)
    if isinstance(model_extra, dict):
        return model_extra.get("extra_content")

    # Plain dict fallback.
    if isinstance(call, dict):
        return call.get("extra_content")

    return None


def langchain_messages_to_groq(
    messages: Sequence[AnyMessage],
) -> list[dict[str, Any]]:
    """
    Convert LangGraph messages into Groq-compatible
    OpenAI chat completion messages.
    """

    groq_messages = []

    for message in messages:

        # System instructions
        if isinstance(message, SystemMessage):
            groq_messages.append({
                "role": "system",
                "content": message.content,
            })

        # User messages
        elif isinstance(message, HumanMessage):
            groq_messages.append({
                "role": "user",
                "content": message.content,
            })

        # Assistant messages, including tool-call requests
        elif isinstance(message, AIMessage):

            assistant_message = {
                "role": "assistant",
                "content": message.content,
            }

            if message.tool_calls:

                # Gemini 3.x thought signatures stashed by id (no-op elsewhere).
                extra_by_id = (
                    message.additional_kwargs.get("gemini_extra_content", {})
                    if message.additional_kwargs
                    else {}
                )

                tool_calls = []

                for call in message.tool_calls:
                    tool_call = {
                        "id": call["id"],
                        "type": "function",
                        "function": {
                            "name": call["name"],
                            "arguments": json.dumps(call["args"]),
                        },
                    }

                    # Preserve Gemini 3.x thought signatures (no-op elsewhere).
                    extra_content = extra_by_id.get(call["id"])
                    if extra_content is not None:
                        tool_call["extra_content"] = extra_content

                    tool_calls.append(tool_call)

                assistant_message["tool_calls"] = tool_calls

            groq_messages.append(assistant_message)

        # Tool execution results
        elif isinstance(message, ToolMessage):

            tool_message = {
                "role": "tool",
                "content": message.content,
                "tool_call_id": message.tool_call_id,
                # Gemini requires function_response.name to be non-empty.
                "name": message.name or "tool",
            }

            groq_messages.append(tool_message)

        else:
            raise TypeError(
                f"Unsupported message type: {type(message).__name__}"
            )

    return groq_messages


def groq_response_to_ai_message(response: Any) -> AIMessage:
    """
    Convert a Groq ChatCompletionMessage into a LangGraph AIMessage.
    """

    langchain_tool_calls = []
    extra_by_id: dict[str, Any] = {}

    for call in response.tool_calls or []:

        function = call.function

        raw_arguments = function.arguments or "{}"

        # Groq returns arguments as a JSON string.
        if isinstance(raw_arguments, str):
            arguments = json.loads(raw_arguments)
        else:
            arguments = raw_arguments

        if not isinstance(arguments, dict):
            raise ValueError(
                f"Tool arguments must be a JSON object: {function.name}"
            )

        if not call.id:
            raise ValueError("Groq returned a tool call without an ID")

        if not function.name:
            raise ValueError("Groq returned a tool call without a name")

        langchain_tool_call = {
            "name": function.name,
            "args": arguments,
            "id": call.id,
            "type": "tool_call",
        }

        langchain_tool_calls.append(langchain_tool_call)

        # Preserve Gemini 3.x thought signatures so the next turn is accepted.
        extra_content = _extract_extra_content(call)
        if extra_content is not None:
            extra_by_id[call.id] = extra_content

    additional_kwargs: dict[str, Any] = {}
    if extra_by_id:
        additional_kwargs["gemini_extra_content"] = extra_by_id

    return AIMessage(
        content=response.content or "",
        tool_calls=langchain_tool_calls,
        additional_kwargs=additional_kwargs,
    )