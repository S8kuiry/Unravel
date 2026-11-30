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
                "and implementation details."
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
    }
]