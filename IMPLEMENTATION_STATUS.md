# Unravel — Features & Capabilities

Unravel is a GitHub repository intelligence app: connect GitHub, index selected repositories/branches, then chat with an agent that searches, reads, and explains the codebase. Next.js frontend, FastAPI backend, PostgreSQL + pgvector, Inngest indexing worker.

## What you can do

- Connect a GitHub account and browse owned, shared, and organization repositories (paginated, refreshable, last-opened sorted).
- Open a repo and switch branches; browse a collapsible file tree, read files in a code viewer, copy content, refresh/re-hydrate, and see truncation/file counts.
- Watch indexing progress live (per-file queued/processing/completed/failed/skipped) over SSE.
- Ask the assistant questions about a repo: where something is implemented, how it works, what calls a symbol, which files relate to a change, and to read/explain specific code.
- Manage per-repo conversations: new/open/rename/delete, auto-generated titles, per-conversation model choice, streaming answers with tool/progress status.
- Read-only mode: no edit/commit/write tools — the assistant can only inspect and answer.

## Backend capabilities

### GitHub sync, files, and hydration
- List repositories (paginated), branches, file trees (with truncation), file contents (up to 100 paths per request), repo profile, opened repositories, and delete a repo.
- `RepoBlob` content cache keyed by repo/path with the Git blob SHA; `RepoFile` maps branch/path to the current SHA.
- `/hydrate` fills missing blobs from a GitHub tarball in batches, updates cache rows, and enqueues indexing for newly fetched files; a no-op hydrate re-queues `failed`/`skipped` jobs whose current content is cached.
- Binary files and missing/unverifiable content are skipped rather than indexed.

### Indexing pipeline
- Enqueue jobs for non-binary files whose cached content matches the current branch SHA; `ON CONFLICT` resets `failed`/`skipped` jobs to `pending` (self-heal).
- Worker claims jobs with leases and heartbeats, recovers expired leases, and processes batches of 5.
- Chunks files, embeds them with the embedding service (multi-key/fallback), verifies file/blob SHA before and after, replaces stale chunks, and saves embeddings per chunk.
- Completes when all chunks for the exact SHA are embedded; skips missing/binary/SHA-mismatched content; failed jobs retry with exponential backoff up to 5 attempts (max ~30 min delay).
- Inngest triggers indexing on event and every minute, retries twice, and continues the queue while work remains.

### Search
- Hybrid retrieval: keyword (Postgres websearch/tsvector, trigram, exact/normalized symbol names, identifier regex) fused with vector similarity (pgvector HNSW, cosine, min similarity 0.30) using Reciprocal Rank Fusion.
- Repo-wide search and file-scoped search with `hybrid`/`keyword`/`semantic` modes, result limits, and context lines.
- File-scoped search falls back to GitHub keyword matching when a file has no indexed chunks; semantic search requires embeddings.
- Freshness filtering: chunks are matched to the current `RepoFile.sha`/blob SHA, so stale versions are excluded.
- `POST /search` returns ownership-checked ranked chunks with path, symbol, lines, content, and score.

### Agent and chat
- LangGraph `StateGraph`: `check_index` → `call_model` → tools → budget increment → loop; `finalize` when done, `synthesize` when the 6-round tool budget is exhausted.
- `check_index` checks file/chunk/embedding readiness for the current SHA and returns status hints (`no_files`, `files_without_chunks`, `chunks_without_embeddings`, `partially_embedded`, `embeddings_ready`) plus an index hint.
- Model calls go through an LLM gateway with configurable models; messages are bounded/summarized with a protected recent tail; synthesis answers from existing evidence when tools run out and explains insufficiency; `finalize` rejects empty answers or pending tool calls.
- Streaming via SSE (`agent_status`, `agent_token`, `agent_done`) and a WebSocket endpoint; user/assistant messages persist, titles are LLM-generated, and the selected model is stored per conversation.
- Context budget/config drives input bounding and summarization; tool execution is counted per round, not per call.

### Tools exposed to the agent (8)
1. `search_file_paths` — find files by filename/extension/path fragment (DB-first, GitHub tree fallback).
2. `get_repository_structure` — list paths under an optional prefix; warns above 2000 files.
3. `search_repository` — repo-wide hybrid search returning ranked chunks with lines/content/score.
4. `search_file_content` — search inside one file in hybrid/keyword/semantic modes with limit/context.
5. `read_file` — paginated read (offset/limit, max 2000 lines).
6. `read_file_range` — read an exact line range.
7. `read_multiple_files` — batch read/read-range/search across multiple paths.
8. `find_references` — find symbol references repo-wide (optional path filter, up to 100 results).

Tools use the content cache first and fall back to GitHub; binary/missing/unverifiable files return errors rather than stale content.

### API surface (summary)
- Auth/user: sync, account, GitHub disconnect/approve.
- GitHub: profile, repositories, branches, files, contents, hydrate, opened repositories, delete repo.
- Ingestion: chunking helper, repo index-progress SSE.
- Search: hybrid search.
- Conversations: create/list/get/rename/delete, send message (SSE), generate title, WebSocket.
- Inngest: `/api/inngest` function registration/step endpoint.

## Current verified state

- Hydrate returns `{"status":"success","data":{"status":"complete","stored":11,"missing":0}}`; logs show 11 files indexed and 10 jobs queued.
- DB counts via Neon HTTPS SQL endpoint: 207 jobs, 147 files, 147 blobs; all 207 jobs `completed`.
- Changed backend modules byte-compile.

## Limits / notes

- Read-only: no write/edit tools; UI is explicitly read-only.
- Only text files with cached content are indexed; binary/skipped files are not searchable, and missing content requires hydration.
- Search depends on indexed chunks; semantic search needs embeddings, while file-scoped keyword can fall back to GitHub.
- Agent tool budget is 6 rounds; synthesis answers with available evidence.
- In this sandbox, new direct 5432 connections to Neon are blocked; counts used Neon's HTTPS SQL endpoint on 443. The backend relies on pre-established pooled connections (a full restart may not open new 5432 connections here).
- Hydrate no-op response includes an optional `queued` count; the frontend type declares only `stored`/`missing` (runtime-compatible).