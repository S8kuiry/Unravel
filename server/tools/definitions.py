AVAILABLE_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "search_file_paths",
            "description": (
                "Find repository files by filename, extension, or partial path "
                "(case-insensitive substring match, like Ctrl+P). Use when "
                "looking for where a specific file lives without reading code "
                "or dumping the whole folder tree."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": (
                            "Filename, extension, or path fragment to match "
                            "(e.g. 'hybrid_search', '.tsx', 'Dockerfile')."
                        ),
                    }
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_repository_structure",
            "description": (
                "List file paths to inspect repository folder structure, "
                "layout, or what files exist in a directory. Use for "
                "structure questions—not for reading code or searching "
                "functions (use `search_repository` for that)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": (
                            "Subdirectory prefix without slashes "
                            "(e.g. 'server/services'). Omit for repo root."
                        ),
                    }
                },
                "required": [],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_repository",
            "description": (
                "Search the selected GitHub repository "
                "for relevant code, files, functions, "
                "and implementation details across the entire codebase. "
                "Use for broad searches when you don't know which file contains the answer."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": (
                            "The search query describing "
                            "what code or implementation to find."
                        ),
                    }
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_file_content",
            "description": (
                "Search within a specific file for code, symbols, or patterns using hybrid search "
                "(keyword full-text + trigram symbol matching + semantic vector similarity). "
                "Returns ranked chunks with line numbers and surrounding context. "
                "Use when you know the file path but need to find specific code inside it. "
                "Supports modes: 'hybrid' (default, combines keyword + semantic), 'keyword' (exact/fuzzy text), 'semantic' (meaning-based)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "File path relative to repository root (e.g. 'server/auth.ts', 'src/utils/helpers.py')."
                    },
                    "query": {
                        "type": "string",
                        "description": "What to search for in this file (e.g. 'validateToken', 'async.*await', 'error handling')."
                    },
                    "mode": {
                        "type": "string",
                        "description": "Search mode: 'hybrid' (default, keyword + semantic), 'keyword' (text/symbol), 'semantic' (meaning).",
                        "enum": ["hybrid", "keyword", "semantic"]
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Maximum number of results to return (default 10).",
                        "default": 10
                    },
                    "context_lines": {
                        "type": "integer",
                        "description": "Lines of context to include before/after each match (default 5).",
                        "default": 5
                    }
                },
                "required": ["path", "query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": (
                "Read a file with pagination (offset/limit). Returns raw file content with line numbers. "
                "Use for reading entire small files (<500 lines) or paging through large files. "
                "Does NOT search — use search_file_content first to find relevant sections, then read_file for full context."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "File path relative to repository root (e.g. 'server/auth.ts')."
                    },
                    "offset_lines": {
                        "type": "integer",
                        "description": "Number of lines to skip from start (default 0).",
                        "default": 0
                    },
                    "limit_lines": {
                        "type": "integer",
                        "description": "Maximum lines to return (default 500, max 2000).",
                        "default": 500
                    }
                },
                "required": ["path"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file_range",
            "description": (
                "Read an exact line range from a file. Use when you have precise line numbers "
                "(e.g., from search_file_content results). Returns exactly the lines requested."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "File path relative to repository root."
                    },
                    "start_line": {
                        "type": "integer",
                        "description": "Starting line number (1-based, inclusive, required)."
                    },
                    "end_line": {
                        "type": "integer",
                        "description": "Ending line number (1-based, inclusive, required)."
                    }
                },
                "required": ["path", "start_line", "end_line"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_multiple_files",
            "description": (
                "Batch read or search multiple files in one call to reduce round trips. "
                "Modes: 'read' (paginated, uses offset/limit), 'read_range' (exact lines, uses start/end), "
                "'search' (hybrid search each file for query, uses search_file_content). "
                "Use 'read' for config files, 'read_range' for precise sections, 'search' for finding patterns across files."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Array of file paths relative to repo root."
                    },
                    "mode": {
                        "type": "string",
                        "description": "Operation mode: 'read' (default), 'read_range', or 'search'.",
                        "enum": ["read", "read_range", "search"],
                        "default": "read"
                    },
                    "query": {
                        "type": "string",
                        "description": "Search query (required for search mode)."
                    },
                    "offset_lines": {
                        "type": "integer",
                        "description": "Lines to skip (read mode).",
                        "default": 0
                    },
                    "limit_lines": {
                        "type": "integer",
                        "description": "Max lines per file (read mode).",
                        "default": 500
                    },
                    "start_line": {
                        "type": "integer",
                        "description": "Start line (read_range mode, required)."
                    },
                    "end_line": {
                        "type": "integer",
                        "description": "End line (read_range mode, required)."
                    },
                    "context_lines": {
                        "type": "integer",
                        "description": "Context lines for search mode.",
                        "default": 5
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Max results per file (search mode).",
                        "default": 10
                    }
                },
                "required": ["paths"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_references",
            "description": (
                "Find where a symbol is used across the repository "
                "(call sites, imports, references). Uses global hybrid search "
                "for the symbol and returns matches with line context. "
                "Use for cross-file impact analysis and refactoring."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "symbol": {
                        "type": "string",
                        "description": (
                            "Symbol name to find references for "
                            "(e.g. 'validateToken')."
                        ),
                    },
                    "path": {
                        "type": "string",
                        "description": (
                            "Optional file path to restrict the search "
                            "to a single file."
                        ),
                    },
                    "limit": {
                        "type": "integer",
                        "description": (
                            "Maximum number of references to return "
                            "(default 30, max 100)."
                        ),
                        "default": 30,
                    },
                },
                "required": ["symbol"],
                "additionalProperties": False,
            },
        },
    }
]