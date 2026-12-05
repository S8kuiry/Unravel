import json
from typing import Any


def format_tool_result(result: Any, title: str | None = None) -> str:
    """
    Universal formatter for repository tool responses.

    Returns a human/LLM-friendly string representation of any tool result.
    Intended to be called before passing results to an LLM.

    Formats whatever is passed to it with no truncation or limits.

    Handles:
        - Single file reads (read_file / read_file_range)
        - Multi-file reads (read_multiple_files)
        - Code search (search_file_content)
        - File path search (search_file_paths)
        - Repository structure (get_repository_structure)
        - Hybrid repository search (search_repository)
        - Errors and partial failures
    """
    out: list[str] = []

    WIDTH = 78
    separator = "=" * WIDTH
    thin = "-" * WIDTH

    def write(text: str = "") -> None:
        out.append(text)

    def header(text: str) -> None:
        write("")
        write(separator)
        if text:
            write(f"  {text.upper()}")
        write(separator)

    def section(text: str) -> None:
        write("")
        write(thin)
        write(text)
        write(thin)

    def kv(label: str, value: Any, indent: str = "") -> None:
        write(f"{indent}{str(label):<22}: {value}")

    def render_code(
        content: str,
        start_line: int | None = None,
        indent: str = "",
    ) -> None:
        if not isinstance(content, str):
            content = str(content)
        content_lines = content.splitlines()
        if not content_lines:
            out.append(f"{indent}(empty content)")
            return
        first = start_line if isinstance(start_line, int) and start_line >= 1 else 1
        last = first + len(content_lines) - 1
        width = max(4, len(str(last)))
        for offset, line in enumerate(content_lines):
            out.append(
                f"{indent}{first + offset:>{width}} | {line}"
            )

    # Title block.
    if title:
        header(title)

    # --- Normalize input ---------------------------------------------------

    if result is None:
        write("\nNo response received.")
        write(separator)
        write("END OF RESULTS")
        write(separator)
        return "\n".join(out)

    if isinstance(result, str):
        write(result)
        write(separator)
        write("END OF RESULTS")
        write(separator)
        return "\n".join(out)

    if isinstance(result, list):
        response: dict[str, Any] = {"results": result}
    elif isinstance(result, dict):
        response = dict(result)
    else:
        write(str(result))
        write(separator)
        write("END OF RESULTS")
        write(separator)
        return "\n".join(out)

    # --- Top-level error --------------------------------------------------

    if response.get("error"):
        write("\nERROR")
        write(thin)
        write(str(response["error"]))
        write(separator)
        write("END OF RESULTS")
        write(separator)
        return "\n".join(out)

    # --- Summary metadata -------------------------------------------------

    excluded_top = {
        "results", "content", "files", "paths", "errors",
        "structure", "tree", "directories", "warning",
    }

    section("SUMMARY")

    for key, value in response.items():
        if key in excluded_top or value is None:
            continue
        if isinstance(value, (dict, list)):
            continue
        kv(key.replace("_", " ").title(), value)

    if response.get("warning"):
        write(f"{'Warning':<22}: {response['warning']}")

    # --- Normalize result collections -------------------------------------

    items = response.get("results", [])
    if not isinstance(items, list):
        items = [items] if items else []

    # Single file read response (top-level content + path).
    if "content" in response and "path" in response:
        items = [response]

    # --- Results ----------------------------------------------------------

    if items:
        write("")
        write(f"RESULTS ({len(items)})")
        write(thin)

        for index, item in enumerate(items, start=1):
            if not isinstance(item, dict):
                write(f"\n[{index}] {item}")
                continue

            write(f"\n[{index}]")

            # File identification.
            if item.get("path"):
                kv("File", item["path"])
            if item.get("name"):
                kv("Name", item["name"])
            if item.get("mode"):
                kv("Mode", item["mode"])
            if item.get("query"):
                kv("Query", item["query"])

            # Search / read metadata.
            meta_keys = [
                "search_type", "start_line", "end_line", "total_lines",
                "total_chunks", "score", "match_type", "truncated",
                "fallback", "chunk_index",
            ]
            for key in meta_keys:
                if key in item and item[key] is not None:
                    kv(key.replace("_", " ").title(), item[key])

            # Content block: top-level content first.
            content = item.get("content")
            if content is not None and content != "":
                write("\nCODE")
                write(thin)
                render_code(content, item.get("start_line"))
                write(thin)

            # Nested results (e.g. search_file_content inside read_multiple_files).
            nested = item.get("results")
            if isinstance(nested, list) and nested:
                write("\nMATCHED CHUNKS")
                write(thin)
                for n_idx, chunk in enumerate(nested, start=1):
                    if not isinstance(chunk, dict):
                        write(f"\n  [{n_idx}] {chunk}")
                        continue
                    write(f"\n  [{n_idx}]")
                    if chunk.get("name"):
                        kv("Name", chunk["name"], indent="    ")
                    if chunk.get("start_line") is not None:
                        kv("Start Line", chunk["start_line"], indent="    ")
                    if chunk.get("end_line") is not None:
                        kv("End Line", chunk["end_line"], indent="    ")
                    if chunk.get("score") is not None:
                        kv("Score", chunk["score"], indent="    ")
                    if chunk.get("match_type"):
                        kv("Match Type", chunk["match_type"], indent="    ")
                    if chunk.get("chunk_index") is not None:
                        kv("Chunk Index", chunk["chunk_index"], indent="    ")
                    chunk_content = chunk.get("content")
                    if chunk_content is not None and chunk_content != "":
                        write("\n  CODE")
                        write("  " + thin)
                        render_code(
                            chunk_content,
                            chunk.get("start_line"),
                            indent="    ",
                        )
                        write("  " + thin)
                write(thin)

    # --- File paths -------------------------------------------------------

    for key in ("files", "paths"):
        paths = response.get(key)
        if paths is not None:
            write("")
            write(f"{key.upper()}")
            write(thin)
            if not paths:
                write("No files found.")
            else:
                for idx, path in enumerate(paths, start=1):
                    write(f"{idx:4}. {path}")

    # --- Repository structure ---------------------------------------------

    for key in ("structure", "tree", "directories"):
        structure = response.get(key)
        if structure is not None:
            write("")
            write(f"{key.upper()}")
            write(thin)
            if isinstance(structure, str):
                write(structure)
            else:
                write(json.dumps(structure, indent=2, default=str))

    # --- Partial failures -------------------------------------------------

    errors = response.get("errors")
    if errors:
        write("")
        write("ERRORS")
        write(thin)
        if isinstance(errors, dict):
            for path, error in errors.items():
                write(f"\nFile  : {path}")
                write(f"Error : {error}")
        else:
            write(str(errors))

    # --- Unrecognized nested structures -----------------------------------

    recognized = excluded_top | {"error", "warning"}
    for key, value in response.items():
        if key in recognized:
            continue
        if isinstance(value, (dict, list)):
            write("")
            write(f"{key.replace('_', ' ').upper()}")
            write(thin)
            write(json.dumps(value, indent=2, default=str))

    if (
        not items
        and not response.get("files")
        and not response.get("paths")
        and not response.get("error")
    ):
        write("\nNo results available.")

    write("")
    write(separator)
    write("                  END OF RESULTS")
    write(separator)

    return "\n".join(out)
