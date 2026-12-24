
import json
import logging
from typing import AsyncGenerator
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from utils.formatter import format_tool_result
from services.llm.gateway import LLMGateway
from tools.definitions import AVAILABLE_TOOLS
from tools.repository_tools import (
    search_repository,
    get_repository_structure,
    search_file_paths,
    search_file_content,
    read_file,
    read_file_range,
    read_multiple_files,
    find_references,
)
from prompts.agent_prompts import AGENT_SYSTEM_PROMPT

logger = logging.getLogger(__name__)

MAX_TOOL_ITERATIONS = 3

async def _call_tool(
    name: str,
    raw_args: str,
    db: AsyncSession,
    repo_id: UUID,
    branch: str,
) -> str:

    try:
        args = json.loads(raw_args or "{}")

        if not isinstance(args, dict):
            raise ValueError("Tool arguments must be a JSON object")

        if name == "get_repository_structure":
            unexpected = set(args) - {"path"}
            if unexpected:
                raise ValueError(
                    f"Unexpected tool arguments: {', '.join(sorted(unexpected))}"
                )

            path = args.get("path")
            if path is not None and not isinstance(path, str):
                raise ValueError("`path` must be a string")

            res = await get_repository_structure(
                db=db,
                repo_id=repo_id,
                branch=branch,
                path=path,
            )
            result = format_tool_result(res)
            

        elif name == "search_repository":
            query = args.get("query")
            
            if not isinstance(query, str) or not query.strip():
                raise ValueError("A non-empty query is required")
            
            if set(args) != {"query"}:
                raise ValueError("Unexpected tool arguments")

            search = await search_repository(
                db=db,
                repo_id=repo_id,
                branch=branch,
                query=query.strip(),
            )

          
            result = format_tool_result(search)


            logger.info("Tool response (%d results)", len(result))


        
        elif name == "search_file_paths":
            query = args.get("query")

            if not isinstance(query, str) or not query.strip():
                raise ValueError("A non-empty query is required")

            if set(args) != {"query"}:
                raise ValueError("Unexpected tool arguments")

            res = await search_file_paths(
                db=db,
                repo_id=repo_id,
                branch=branch,
                query=query,
            )
            result=format_tool_result(res)

        elif name == "search_file_content":
            path = args.get("path")
            query = args.get("query")

            if not isinstance(path, str) or not path.strip():
                raise ValueError("A non-empty path is required")
            if not isinstance(query, str) or not query.strip():
                raise ValueError("A non-empty query is required")

            allowed_args = {"path", "query", "mode", "limit", "context_lines"}
            unexpected = set(args) - allowed_args
            if unexpected:
                raise ValueError(f"Unexpected tool arguments: {', '.join(sorted(unexpected))}")

            mode = args.get("mode", "hybrid")
            if mode not in ("hybrid", "keyword", "semantic"):
                raise ValueError("mode must be 'hybrid', 'keyword', or 'semantic'")

            limit = args.get("limit", 10)
            if not isinstance(limit, int) or limit < 1 or limit > 50:
                raise ValueError("limit must be an integer between 1 and 50")

            context_lines = args.get("context_lines", 5)
            if not isinstance(context_lines, int) or context_lines < 0 or context_lines > 20:
                raise ValueError("context_lines must be an integer between 0 and 20")

            res = await search_file_content(
                db=db,
                repo_id=repo_id,
                branch=branch,
                path=path.strip(),
                query=query.strip(),
                mode=mode,
                limit=limit,
                context_lines=context_lines,
            )
            result = format_tool_result(res)

        elif name == "read_file":
            path = args.get("path")

            if not isinstance(path, str) or not path.strip():
                raise ValueError("A non-empty path is required")

            allowed_args = {"path", "offset_lines", "limit_lines"}
            unexpected = set(args) - allowed_args
            if unexpected:
                raise ValueError(f"Unexpected tool arguments: {', '.join(sorted(unexpected))}")

            offset_lines = args.get("offset_lines", 0)
            if not isinstance(offset_lines, int) or offset_lines < 0:
                raise ValueError("offset_lines must be a non-negative integer")

            limit_lines = args.get("limit_lines", 500)
            if not isinstance(limit_lines, int) or limit_lines < 1 or limit_lines > 2000:
                raise ValueError("limit_lines must be an integer between 1 and 2000")

            res = await read_file(
                db=db,
                repo_id=repo_id,
                branch=branch,
                path=path.strip(),
                offset_lines=offset_lines,
                limit_lines=limit_lines,
            )
            result = format_tool_result(res)

        elif name == "read_file_range":
            path = args.get("path")
            start_line = args.get("start_line")
            end_line = args.get("end_line")

            if not isinstance(path, str) or not path.strip():
                raise ValueError("A non-empty path is required")
            if not isinstance(start_line, int) or start_line < 1:
                raise ValueError("start_line must be an integer >= 1")
            if not isinstance(end_line, int) or end_line < start_line:
                raise ValueError("end_line must be an integer >= start_line")

            allowed_args = {"path", "start_line", "end_line"}
            unexpected = set(args) - allowed_args
            if unexpected:
                raise ValueError(f"Unexpected tool arguments: {', '.join(sorted(unexpected))}")

            res = await read_file_range(
                db=db,
                repo_id=repo_id,
                branch=branch,
                path=path.strip(),
                start_line=start_line,
                end_line=end_line,
            )
            result = format_tool_result(res)

        elif name == "read_multiple_files":
            paths = args.get("paths")
            mode = args.get("mode", "read")

            if not isinstance(paths, list) or not paths:
                raise ValueError("paths must be a non-empty array")
            if not all(isinstance(p, str) and p.strip() for p in paths):
                raise ValueError("All paths must be non-empty strings")
            if mode not in ("read", "read_range", "search"):
                raise ValueError("mode must be 'read', 'read_range', or 'search'")

            allowed_args = {
                "paths", "mode", "query", "offset_lines", "limit_lines",
                "start_line", "end_line", "context_lines", "limit"
            }
            unexpected = set(args) - allowed_args
            if unexpected:
                raise ValueError(f"Unexpected tool arguments: {', '.join(sorted(unexpected))}")

            if mode == "search":
                query = args.get("query")
                if not isinstance(query, str) or not query.strip():
                    raise ValueError("query is required for search mode")
            elif mode == "read_range":
                start_line = args.get("start_line")
                end_line = args.get("end_line")
                if not isinstance(start_line, int) or start_line < 1:
                    raise ValueError("start_line is required for read_range mode")
                if not isinstance(end_line, int) or end_line < start_line:
                    raise ValueError("end_line is required for read_range mode")

            offset_lines = args.get("offset_lines", 0)
            if not isinstance(offset_lines, int) or offset_lines < 0:
                raise ValueError("offset_lines must be a non-negative integer")

            limit_lines = args.get("limit_lines", 500)
            if not isinstance(limit_lines, int) or limit_lines < 1 or limit_lines > 2000:
                raise ValueError("limit_lines must be an integer between 1 and 2000")

            context_lines = args.get("context_lines", 5)
            if not isinstance(context_lines, int) or context_lines < 0 or context_lines > 20:
                raise ValueError("context_lines must be an integer between 0 and 20")

            limit = args.get("limit", 10)
            if not isinstance(limit, int) or limit < 1 or limit > 50:
                raise ValueError("limit must be an integer between 1 and 50")

            res = await read_multiple_files(
                db=db,
                repo_id=repo_id,
                branch=branch,
                paths=[p.strip() for p in paths],
                mode=mode,
                query=args.get("query", "").strip() if args.get("query") else None,
                offset_lines=offset_lines,
                limit_lines=limit_lines,
                start_line=args.get("start_line"),
                end_line=args.get("end_line"),
                context_lines=context_lines,
                limit=limit,
            )
            result = format_tool_result(res)

        elif name == "find_references":
            symbol = args.get("symbol")

            if not isinstance(symbol, str) or not symbol.strip():
                raise ValueError("A non-empty symbol is required")

            allowed_args = {"symbol", "path", "limit"}
            unexpected = set(args) - allowed_args
            if unexpected:
                raise ValueError(
                    f"Unexpected tool arguments: {', '.join(sorted(unexpected))}"
                )

            path = args.get("path")
            if path is not None and not isinstance(path, str):
                raise ValueError("`path` must be a string")

            limit = args.get("limit", 30)
            if not isinstance(limit, int) or limit < 1 or limit > 100:
                raise ValueError("limit must be an integer between 1 and 100")

            res = await find_references(
                db=db,
                repo_id=repo_id,
                branch=branch,
                symbol=symbol.strip(),
                path=path.strip() if path else None,
                limit=limit,
            )
            result = format_tool_result(res)

        else:
            return json.dumps({"error": f"Unknown tool: {name}"})

        logger.info("Tool response: %s", result)
        # return json.dumps(result, default=str)
        return result


    except (json.JSONDecodeError, ValueError) as exc:
        return json.dumps({"error": str(exc)})

    except Exception:
        logger.exception("Tool execution failed: %s", name)
        return json.dumps({"error": "Tool execution failed"})



async def run_agent(
    message: str,
    db: AsyncSession,
    repo_id: UUID,
    branch: str,
    conversation_id: UUID,
    user_message_id: UUID,
    model: str | None = None,
) -> AsyncGenerator[dict, None]:

    gateway = LLMGateway.for_model(model)

    messages = [
        {"role": "system", "content": AGENT_SYSTEM_PROMPT},
        {"role": "user", "content": message},
    ]

    yield {"type": "agent_status", "status": "thinking"}

    for _ in range(MAX_TOOL_ITERATIONS):

        response = await gateway.generate(
            messages=messages,
            model=model,
            tools=AVAILABLE_TOOLS,
            tool_choice="auto",
        )
        logger.info("LLM response: %s", response)

        tool_calls = response.tool_calls or []

        # Model has finished answering.
        if not tool_calls:
            answer = (response.content or "").strip()
            break

        # Preserve the assistant's tool-call request.
        messages.append({
            "role": "assistant",
            "content": response.content,
            "tool_calls": [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {
                        "name": call.function.name,
                        "arguments": call.function.arguments,
                    },
                }
                for call in tool_calls
            ],
        })

        # Execute requested tools.
        for call in tool_calls:

            name = call.function.name

            yield {
                "type": "agent_status",
                "status": "executing_tool",
                "tool": name,
            }

            output = await _call_tool(
                name=name,
                raw_args=call.function.arguments,
                db=db,
                repo_id=repo_id,
                branch=branch,
            )

            messages.append({
                "role": "tool",
                "tool_call_id": call.id,
                "name": name,
                "content": output,
            })

        yield {"type": "agent_status", "status": "thinking"}

    else:
        # Iteration limit reached. Get a final answer without tools.
        messages.append({
            "role": "user",
            "content": (
                "Stop searching. Answer using the repository "
                "evidence already available. State clearly if "
                "the evidence is insufficient."
            ),
        })

        response = await gateway.generate(
            messages=messages,
            model=model,
        )
        answer = (response.content or "").strip()

    if not answer:
        raise RuntimeError("Agent produced an empty answer")

    yield {"type": "agent_token", "content": answer}
    yield {"type": "agent_done", "answer": answer}
