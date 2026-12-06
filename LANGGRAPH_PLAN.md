# Unravel → LangGraph Agent Implementation Plan

Replace the hand-rolled agent loop with a budget-aware, index-aware LangGraph `StateGraph`.

## Current State (being replaced)
- `server/services/agent/agent.py:308` `run_agent` = `for _ in range(MAX_TOOL_ITERATIONS)` (line 26, =3).
- `_call_tool` (line 28) = 260-line if/elif dispatcher; serial tool exec (line 358).
- `db` passed as function arg; no serializable state; no index check; no memory.
- Callers: `crud/conversation.py:251` (SSE) and `routers/websocket.py:104` (WS, extra `context` arg).

## Target
`StateGraph` with: clean serializable `AgentState`; `db` via runtime context; `check_index` entry node; budget router → synthesis; parallel `ToolNode`; Postgres checkpointer memory; `astream_events` streaming; `interrupt()` ready.

## Dependencies (server/requirements.txt)
- langgraph>=0.2.0
- langgraph-checkpoint-postgres>=0.1.0
- langchain-core>=0.3.0

## New layout (server/services/agent/)
- state.py       — AgentState TypedDict + RuntimeContext dataclass
- tools.py       — @tool wrappers with InjectedToolArg (db/repo_id/branch)
- nodes.py       — check_index, call_model, synthesize, budget router
- checkpointer.py— AsyncPostgresSaver lifecycle
- agent.py       — build/compile graph + run_agent shim (same external signature)

## Steps
1. state.py: AgentState(messages[add_messages], repo_id:str, branch, is_indexed:bool, tool_steps:int); RuntimeContext(db, repo_id:UUID, max_steps=8). No db in state.
2. tools.py: wrap 8 repository_tools with InjectedToolArg; port _call_tool validation verbatim.
3. check_index node: one EXISTS query on RepoChunk/RepoFile; set is_indexed + inject system hint when not indexed.
4. call_model + route: route→synthesize if no tool_calls OR tool_steps>=max_steps; else tools.
5. ToolNode(tools) parallel + after_tools increments tool_steps. CAVEAT: AsyncSession not concurrency-safe → session-per-call or max_concurrency=1 first.
6. compile with AsyncPostgresSaver; thread_id=conversation_id; db in context/configurable.
7. run_agent shim backed by astream_events; map node transitions to existing agent_status/agent_token/agent_done events. Keep both callers' signatures.
8. interrupt() scaffold for future write tools.

## Rollout
state+tools → check_index → call_model+router+synthesize → ToolNode → checkpointer → astream shim → interrupt.

## Risks
- AsyncSession concurrency (parallel ToolNode) → session-per-call / max_concurrency=1.
- Two caller signatures → keep shim, fold context into RuntimeContext.
- Checkpointer setup cost → run once at app boot.
- Validation drift → copy _call_tool checks verbatim.