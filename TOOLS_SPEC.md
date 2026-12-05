# Unravel Tools Specification

## Overview

This document defines all tools available to the Unravel coding agent. Tools are organized by category and include implementation details for the web-based platform (no local filesystem access — all operations work against GitHub repositories cached in PostgreSQL).

---

## Existing Tools (Implemented)

### 1. `search_file_paths`
**Category**: Navigation  
**Purpose**: Find repository files by filename, extension, or partial path (case-insensitive substring match, like Ctrl+P)  
**Parameters**:
```json
{
  "query": "string (required) - Filename, extension, or path fragment (e.g. 'hybrid_search', '.tsx', 'Dockerfile')"
}
```
**Returns**:
```json
{
  "branch": "string",
  "query": "string",
  "count": "number",
  "files": "string[]"
}
```
**Implementation**: DB-first (`RepoFile.path.icontains`), GitHub tree API fallback  
**File**: `server/tools/repository_tools.py:95`

---

### 2. `get_repository_structure`
**Category**: Navigation  
**Purpose**: List file paths to inspect repository folder structure/layout  
**Parameters**:
```json
{
  "path": "string (optional) - Subdirectory prefix without slashes (e.g. 'server/services'). Omit for repo root."
}
```
**Returns**:
```json
{
  "branch": "string",
  "path": "string",
  "total_repo_files": "number",
  "files": "string[]",
  "warning": "string (optional - shown if >2000 files)"
}
```
**Implementation**: DB-first (`RepoFile`), GitHub tree API fallback  
**File**: `server/tools/repository_tools.py:50`

---

### 3. `search_repository`
**Category**: Search  
**Purpose**: Hybrid search (keyword + vector) for code snippets, functions, implementation details across entire repository  
**Parameters**:
```json
{
  "query": "string (required) - Search query describing what code/implementation to find"
}
```
**Returns**:
```json
[
  {
    "path": "string",
    "name": "string (symbol name from chunk)",
    "start_line": "number",
    "end_line": "number",
    "content": "string (chunk content)",
    "score": "number (RRF-fused score)"
  }
]
```
**Implementation**: `hybrid_search` → `keyword_search` (tsvector + trigram) + `vector_search` (pgvector HNSW), RRF fusion  
**File**: `server/tools/repository_tools.py:22`

---

## New Tools to Implement (Phase 1: Read/Debug/Understand)

### 4. `search_file_content` — **Priority 1** (Primary File Search Tool)
**Category**: Code Search  
**Purpose**: Hybrid search **within a single file** — combines keyword (full-text + trigram) and semantic (vector) search on the file's indexed chunks. Returns ranked chunks with line numbers and context.  
**Parameters**:
```json
{
  "path": "string (required) - File path relative to repo root",
  "query": "string (required) - What to search for in this file",
  "mode": "string (optional, default 'hybrid') - 'hybrid' | 'keyword' | 'semantic'",
  "limit": "number (optional, default 10)",
  "context_lines": "number (optional, default 5) - Lines before/after each chunk"
}
```
**Returns**:
```json
{
  "path": "string",
  "total_chunks": "number",
  "total_lines": "number",
  "mode_used": "string",
  "results": [
    {
      "chunk_index": "number",
      "name": "string (symbol name from chunker)",
      "start_line": "number",
      "end_line": "number",
      "content": "string (with context_lines padding)",
      "score": "number (0-1, higher = more relevant)",
      "match_type": "string (keyword|semantic|both)"
    }
  ]
}
```

**Implementation** (Leverages Existing Indexes):
1. **Get file's chunks**: Query `RepoChunk` where `repo_id`, `branch`, `path` ORDER BY `chunk_index`
2. **Keyword search** (on chunks for this file):
   - Full-text: `RepoChunk.search_vector @@ websearch_to_tsquery('english', query)` (tsvector GIN index)
   - Trigram: `RepoChunk.name % query` on `chunk.name` (trigram GIN index `ix_chunks_name_trgm`) — finds symbol matches
3. **Semantic search** (on chunks for this file):
   - Embed query via `embed_search_query(query)`
   - Vector search: `RepoChunk.embedding.cosine_distance(query_embedding)` filtered to this file's chunks (HNSW index `ix_chunks_embedding_hnsw`)
4. **RRF Fusion**: Same algorithm as global `hybrid_search` — fuse keyword + trigram + semantic results
5. **Add context**: Fetch `RepoBlob.content` for this file, pad each winning chunk with `context_lines`
6. **Fallback if not indexed**: Fetch full content from `RepoBlob` (or GitHub API), chunk on-the-fly with `chunk_file_content()`, run in-memory keyword search, trigger indexing job

**Why this works**: Chunks are **already embedded and indexed**. We just filter by `path` — no new infrastructure. Combines exact symbol search (trigram), full-text, and semantic in one tool.

**Use cases**:
- "Find `validateToken` in auth.ts" → trigram match on `chunk.name`
- "How does error handling work in this file?" → semantic match on chunk content
- "Show me async database calls" → full-text match on `await`/`async` patterns

**New File**: `server/tools/code_tools.py`

---

### 5. `read_file` — **Priority 1** (Raw File Read)
**Category**: Code Reading  
**Purpose**: Get **raw file content** — full or paginated — *without searching*. Use when you already know the location (from search) or file is small.  
**Parameters**:
```json
{
  "path": "string (required)",
  "offset_lines": "number (optional, default 0) - Skip first N lines",
  "limit_lines": "number (optional, default 500) - Max lines to return"
}
```
**Returns**:
```json
{
  "path": "string",
  "content": "string",
  "start_line": "number (1-based)",
  "end_line": "number",
  "total_lines": "number",
  "truncated": "boolean"
}
```
**Implementation**:
1. Query `RepoBlob` where `repo_id`, `path`, `content IS NOT NULL`, `is_binary = false`
2. Verify `RepoBlob.sha == RepoFile.sha` for requested branch
3. If missing: fallback to GitHub API `GET /repos/{owner}/{repo}/contents/{path}?ref={branch}` (Accept: `application/vnd.github.raw+json`)
4. Split content by lines, slice `[offset_lines:offset_lines+limit_lines]`
5. Cache result in `RepoBlob` if fetched from GitHub

**Use cases**:
- "Show me all of `auth.ts`" (small file, <500 lines)
- "Show me lines 100-200 of `auth.ts`" (after search gave you line 150)
- "Read `config.json` to see current settings"

**New File**: `server/tools/code_tools.py`

---

### 6. `read_file_range` — **Priority 2** (Precision Read)
**Category**: Code Reading  
**Purpose**: Read exact line range when LLM has precise line numbers from `search_file_content` results.  
**Parameters**:
```json
{
  "path": "string (required)",
  "start_line": "number (required, 1-based inclusive)",
  "end_line": "number (required, 1-based inclusive)"
}
```
**Returns**: Same as `read_file` but guaranteed exact range.

**New File**: `server/tools/code_tools.py`

---

### 7. `read_multiple_files` — **Priority 1** (Batch Operations)
**Category**: Code Reading  
**Purpose**: **Reduce round trips** — batch multiple search OR read operations in one call.  
**Parameters**:
```json
{
  "paths": "string[] (required)",
  "mode": "string (optional, default 'search') - 'search' | 'read' | 'read_range'",
  "query": "string (optional, required if mode='search')",
  "offset_lines": "number (optional, for mode='read')",
  "limit_lines": "number (optional, for mode='read')",
  "start_line": "number (optional, for mode='read_range')",
  "end_line": "number (optional, for mode='read_range')",
  "context_lines": "number (optional, default 5, for mode='search')",
  "limit": "number (optional, default 10, for mode='search')"
}
```
**Returns**:
```json
{
  "results": [
    {
      "path": "string",
      "mode": "search|read|read_range",
      "matches": [...],  // if mode=search
      "content": "...",  // if mode=read/read_range
      "start_line": "...",
      "end_line": "...",
      "total_lines": "...",
      "truncated": "..."
    }
  ],
  "errors": { "path": "error message" }
}
```
**Implementation**: `asyncio.gather` across paths. Dispatches to `search_file_content` / `read_file` / `read_file_range` per file based on mode.

**Use cases**:
- `mode: "search", paths: ["auth.ts", "user.ts", "token.ts"], query: "validate"` → "Find `validate` in all auth files"
- `mode: "read", paths: ["package.json", "tsconfig.json", ".eslintrc.js"]` → "Read all config files"
- `mode: "read_range", paths: ["a.ts", "b.ts"], start_line: 1, end_line: 50` → "Read headers of both files"

**New File**: `server/tools/code_tools.py`

---

### 8. `find_references` — **Priority 2** (Cross-File References)
**Category**: Code Navigation  
**Purpose**: Find where a symbol is used across the repository (call sites, imports, references). Uses global hybrid search filtered to exclude definitions.  
**Parameters**:
```json
{
  "symbol": "string (required) - Symbol name to find references for",
  "path": "string (optional) - Restrict search to single file",
  "limit": "number (optional, default 30)"
}
```
**Returns**:
```json
[
  {
    "path": "string",
    "start_line": "number",
    "end_line": "number",
    "content": "string (context snippet)",
    "score": "number",
    "is_definition": "boolean (true if chunk.name == symbol)"
  }
]
```
**Implementation**:
1. Global hybrid search (`search_repository` logic) for the symbol
2. Filter out chunks where `chunk.name == symbol` (definitions) unless `include_definitions=true`
3. For each result, fetch context from `RepoBlob.content` using chunk's line range
4. If `path` provided: filter results to that file (can use per-file search for efficiency)

**Why separate from `search_file_content`**: This searches **across files** for a symbol; `search_file_content` searches **within one file** for any query.

**New File**: `server/tools/code_tools.py`

---

### 9. `run_tests` — **Priority 2**
**Category**: Execution  
**Purpose**: Execute test suite, return structured pass/fail results  
**Parameters**:
```json
{
  "command": "string (optional) - Override detected test command",
  "path": "string (optional) - Run specific test file/directory",
  "timeout_ms": "number (optional, default 120000)"
}
```
**Returns**:
```json
{
  "passed": "number",
  "failed": "number",
  "total": "number",
  "duration_ms": "number",
  "framework": "string (detected: 'jest'|'vitest'|'pytest'|'cargo'|'go'|...)",
  "command": "string (actual command run)",
  "failures": [
    {
      "file": "string",
      "line": "number",
      "message": "string",
      "name": "string (test name)"
    }
  ],
  "stdout": "string",
  "stderr": "string"
}
```
**Implementation**:
1. Detect framework from repo config files (cached):
   - `package.json` → `scripts.test` (jest/vitest/npm)
   - `pyproject.toml` → `[tool.pytest]` or `pytest`
   - `Cargo.toml` → `cargo test`
   - `go.mod` → `go test ./...`
   - `pom.xml` → `mvn test`
   - `build.gradle` → `gradle test`
2. Use `background_process.monitor()` with repo root as `cwd`
3. Parse output per framework (JSON reporters preferred)
4. Cache last run per conversation for incremental runs  
**New File**: `server/tools/execution_tools.py`

---

### 10. `run_lint` — **Priority 2**
**Category**: Execution  
**Purpose**: Run linter, return structured errors/warnings  
**Parameters**:
```json
{
  "command": "string (optional) - Override detected lint command",
  "path": "string (optional) - Lint specific file/directory",
  "timeout_ms": "number (optional, default 60000)"
}
```
**Returns**:
```json
{
  "tool": "string (ruff|eslint|tsc|clippy|...)",
  "command": "string",
  "errors": [
    {
      "file": "string",
      "line": "number",
      "column": "number",
      "severity": "string (error|warning)",
      "message": "string",
      "code": "string (rule code)"
    }
  ],
  "warnings": "[...]",
  "summary": {
    "error_count": "number",
    "warning_count": "number"
  }
}
```
**Implementation**: Detect from config files:
- `ruff.toml`/`pyproject.toml` → `ruff check --output-format=json`
- `eslint.config.js`/`.eslintrc*` → `eslint -f json`
- `tsconfig.json` → `tsc --noEmit --pretty false` (parse stderr)
- `Cargo.toml` → `cargo clippy --message-format=json`
- `golangci.yml` → `golangci-lint run --out-format=json`
- `pom.xml` → `mvn checkstyle:check`  
**New File**: `server/tools/execution_tools.py`

---

### 11. `run_typecheck` — **Priority 2**
**Category**: Execution  
**Purpose**: Run type checker, return structured type errors  
**Parameters**: Same as `run_lint`  
**Returns**: Same structure as `run_lint`  
**Implementation**: Often same command as lint but with type-check flags:
- `pyright` / `mypy` → `mypy --json` / `pyright --outputjson`
- `tsc --noEmit`
- `cargo check --message-format=json`
- `go vet ./...`  
**New File**: `server/tools/execution_tools.py`

---

### 12. `execute_command` — **Priority 3**
**Category**: Execution  
**Purpose**: Run arbitrary allowlisted shell commands (escape hatch)  
**Parameters**:
```json
{
  "command": "string (required) - Command from allowlist",
  "args": "string[] (required) - Arguments",
  "timeout_ms": "number (optional, default 60000)",
  "cwd": "string (optional) - Working directory (default: repo root)"
}
```
**Returns**:
```json
{
  "stdout": "string",
  "stderr": "string",
  "exit_code": "number",
  "truncated": "boolean",
  "duration_ms": "number"
}
```
**Allowlist**:
```python
ALLOWED_COMMANDS = {
    "git", "npm", "pnpm", "yarn", "pip", "pipx",
    "cargo", "go", "python", "python3", "node", "npx",
    "pytest", "ruff", "mypy", "pyright", "tsc", "eslint",
    "jest", "vitest", "cargo", "go", "mvn", "gradle",
    "make", "cmake", "docker", "docker-compose",
    "curl", "wget", "jq", "cat", "head", "tail", "grep", "rg",
    "find", "ls", "tree", "bat", "less", "more"
}
```
**Implementation**: `background_process.monitor()` with validation against allowlist, timeout enforcement  
**New File**: `server/tools/execution_tools.py`

---

### 13. `git_diff` — **Priority 3**
**Category**: Version Control  
**Purpose**: Show diff between branches or working state  
**Parameters**:
```json
{
  "base_branch": "string (optional, default: repo default_branch)",
  "path": "string (optional) - Restrict to specific file",
  "staged": "boolean (optional, default: false)"
}
```
**Returns**:
```json
{
  "base_branch": "string",
  "head_branch": "string",
  "files": [
    {
      "path": "string",
      "status": "string (added|modified|deleted|renamed)",
      "diff": "string (unified diff)",
      "additions": "number",
      "deletions": "number"
    }
  ]
}
```
**Implementation**: `execute_command` with `git diff {base}...HEAD -- {path}` or `git diff --staged`  
**New File**: `server/tools/git_tools.py`

---

### 14. `git_status` — **Priority 3**
**Category**: Version Control  
**Purpose**: Show working tree status  
**Parameters**: None  
**Returns**:
```json
{
  "branch": "string",
  "ahead": "number",
  "behind": "number",
  "staged": [
    {"path": "string", "status": "string"}
  ],
  "unstaged": [
    {"path": "string", "status": "string"}
  ],
  "untracked": [
    {"path": "string"}
  ]
}
```
**Implementation**: `execute_command` with `git status --porcelain=v2 --branch`  
**New File**: `server/tools/git_tools.py`

---

### 15. `git_log` — **Priority 3**
**Category**: Version Control  
**Purpose**: Show commit history  
**Parameters**:
```json
{
  "limit": "number (optional, default 20)",
  "path": "string (optional) - History for specific file",
  "branch": "string (optional, default: current branch)",
  "oneline": "boolean (optional, default: true)"
}
```
**Returns**:
```json
{
  "commits": [
    {
      "sha": "string",
      "short_sha": "string",
      "author": "string",
      "date": "string (ISO 8601)",
      "message": "string",
      "files": "string[] (if path not specified)"
    }
  ]
}
```
**Implementation**: `execute_command` with `git log --format=... -- {path}`  
**New File**: `server/tools/git_tools.py`

---

### 16. `get_diagnostics` — **Priority 3**
**Category**: Diagnostics  
**Purpose**: Get current language server diagnostics for a file (errors, warnings)  
**Parameters**:
```json
{
  "path": "string (required) - File path relative to repo root"
}
```
**Returns**:
```json
{
  "path": "string",
  "diagnostics": [
    {
      "line": "number (1-based)",
      "column": "number (1-based)",
      "end_line": "number",
      "end_column": "number",
      "severity": "number (1=error, 2=warning, 3=info, 4=hint)",
      "severity_string": "string",
      "message": "string",
      "source": "string (ruff|pyright|tsc|...)",
      "code": "string (optional)"
    }
  ]
}
```
**Implementation Options**:
- **Phase 1 (Quick)**: Run file-specific linter via `run_lint` with `path` filter, convert to LSP format
- **Phase 2 (Proper)**: Run LSP servers (pyright, typescript-language-server, rust-analyzer, gopls) as background processes, query via LSP `textDocument/diagnostic`
- **Start with Phase 1**, upgrade to Phase 2  
**New File**: `server/tools/diagnostic_tools.py`

---

## Tool Categories Summary

| Category | Tools | Purpose |
|----------|-------|---------|
| **Navigation** | `search_file_paths`, `get_repository_structure` | Find files, explore structure |
| **Global Search** | `search_repository` | Hybrid search across entire repo |
| **File Search** | `search_file_content` | **Hybrid search within one file** (keyword + semantic) |
| **File Read** | `read_file`, `read_file_range`, `read_multiple_files` | Raw content, paginated, batched |
| **Cross-File Nav** | `find_references` | Find symbol usages across repo |
| **Execution** | `run_tests`, `run_lint`, `run_typecheck`, `execute_command` | Validate, check, escape hatch |
| **Version Control** | `git_diff`, `git_status`, `git_log` | Changes, status, history |
| **Diagnostics** | `get_diagnostics` | Real-time errors (LSP) |

---

## Search vs Read: Clear Distinction

| Tool | Query-Driven? | Returns Ranked Results? | Returns Raw Content? | Batchable? |
|------|---------------|------------------------|---------------------|------------|
| `search_repository` | Yes | Yes (global) | No | No |
| `search_file_content` | Yes | Yes (per-file) | With context | Via `read_multiple_files` |
| `read_file` | No | No | Yes (full/paginated) | Via `read_multiple_files` |
| `read_file_range` | No | No | Yes (exact slice) | Via `read_multiple_files` |
| `read_multiple_files` | Depends on mode | If mode=search | If mode=read | **Yes (primary batch tool)** |

- **Search tools** = "Where is X?" → returns locations + snippets + scores
- **Read tools** = "Show me the code" → returns raw text
- **Batch tool** = "Do N of the above in one call" → latency optimization

---

## Typical Agent Workflow

```
User: "How does authentication work?"

1. search_repository(query="authentication") 
   → Returns: ["server/auth.ts", "server/middleware/auth.ts", "server/utils/token.ts"]

2. read_multiple_files(mode="read", paths=["server/auth.ts", "server/middleware/auth.ts"])
   → Gets full content of both (if small) or paginated

3. search_file_content(path="server/auth.ts", query="validateToken")
   → Finds exact function location + context (hybrid: trigram + semantic)

4. read_file(path="server/auth.ts", offset_lines=140, limit_lines=50)
   → Reads precise region around the function

5. search_file_content(path="server/utils/token.ts", query="JWT", mode="semantic")
   → Finds token handling via semantic search

6. read_file(path="server/utils/token.ts")  // small file, read all
```

---

## Tool Registration

### `server/tools/definitions.py`
Add all 13 new tool schemas following existing pattern:
```python
{
    "type": "function",
    "function": {
        "name": "tool_name",
        "description": "...",
        "parameters": {...}
    }
}
```

### `server/services/agent/agent.py:_call_tool`
Add 13 new `elif` branches dispatching to new tool modules.

---

## File Structure

```
server/tools/
├── definitions.py          # Tool schemas (3 existing + 13 new)
├── tool_helper.py          # Shared helpers
├── repository_tools.py     # Existing 3 tools
├── code_tools.py           # NEW: search_file_content, read_file, read_file_range, read_multiple_files, find_references
├── execution_tools.py      # NEW: run_tests, run_lint, run_typecheck, execute_command
├── git_tools.py            # NEW: git_diff, git_status, git_log
└── diagnostic_tools.py     # NEW: get_diagnostics
```

---

## Implementation Priority

| Sprint | Tools | Outcome |
|--------|-------|---------|
| 1 | `search_file_content`, `read_file`, `read_multiple_files(mode=read)`, `read_file_range` | File search + read = core code understanding |
| 2 | `find_references`, `run_tests`, `run_lint`, `run_typecheck` | Debug/validate loop works |
| 3 | `execute_command`, `git_diff`, `git_status`, `git_log`, `get_diagnostics`, `read_multiple_files(mode=search)` | Full context + escape hatch + batch search |

---

## Web Platform Constraints

| Constraint | Solution |
|------------|----------|
| No local filesystem | All files in `RepoBlob.content` (cached from GitHub via tarball/API) |
| No local shell | `background_process.monitor` runs in server container |
| No local LSP | Run linters as CLI commands; LSP servers in Phase 2 |
| Large repos | Chunked reads, streaming, pagination, 2000-file warning |
| Authentication | Per-user GitHub token (already in `crud/github.py`) |

---

## Dependencies

No new heavy dependencies required. Existing stack covers all needs:
- `httpx` — GitHub API
- `asyncpg` + `sqlalchemy` — Database
- `pgvector` — Vector search
- `asyncio` + `background_process` — Command execution
- `inngest` — Background jobs (indexing)

---

## Key Architectural Insight

**`search_file_content` reuses the exact same indexes as `search_repository`** — just filtered by `path`:
- `RepoChunk.search_vector` (tsvector GIN) → full-text
- `RepoChunk.name` (trigram GIN `ix_chunks_name_trgm`) → symbol search
- `RepoChunk.embedding` (HNSW `ix_chunks_embedding_hnsw`) → semantic search

The chunks are **already embedded and indexed per file**. Per-file hybrid search is just a filtered query — no new infrastructure, no duplicate embeddings, consistent ranking with global search.