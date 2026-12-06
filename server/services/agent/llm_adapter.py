import json
from typing import Any, Sequence

from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)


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

                tool_calls = []

                for call in message.tool_calls:
                    tool_calls.append({
                        "id": call["id"],
                        "type": "function",
                        "function": {
                            "name": call["name"],
                            "arguments": json.dumps(call["args"]),
                        },
                    })

                assistant_message["tool_calls"] = tool_calls

            groq_messages.append(assistant_message)

        # Tool execution results
        elif isinstance(message, ToolMessage):

            tool_message = {
                "role": "tool",
                "content": message.content,
                "tool_call_id": message.tool_call_id,
            }

            if message.name:
                tool_message["name"] = message.name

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

        langchain_tool_calls.append({
            "name": function.name,
            "args": arguments,
            "id": call.id,
            "type": "tool_call",
        })

    return AIMessage(
        content=response.content or "",
        tool_calls=langchain_tool_calls,
    )