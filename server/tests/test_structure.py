import asyncio
import json
import os
import sys
from uuid import UUID

# Make the `server` directory importable regardless of the current working dir.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from models.conversation import Conversation
from models.github import RepoBlob, RepoFile, RepoChunk
from  utils.formatter import format_tool_result
from db.database import AsyncSessionLocal
from tools.repository_tools import( 
get_repository_structure, search_repository,
search_file_paths,
read_multiple_files,
read_file_range,
search_file_content,
read_file

)



def show_file_search_result(result):

    print("\n" + "=" * 65)
    print("                 FILE CONTENT SEARCH")
    print("=" * 65)

    if "error" in result:
        print(f"\nERROR: {result['error']}")
        return

    # File information
    print("\nFILE INFORMATION")
    print("-" * 65)
    print(f"File          : {result.get('path', 'N/A')}")
    print(f"Total Lines   : {result.get('total_lines', 'N/A')}")
    print(f"Total Chunks  : {result.get('total_chunks', 'N/A')}")
    print(f"Search Mode   : {result.get('mode_used', 'N/A')}")

    results = result.get("results", [])

    print("\nSEARCH RESULTS")
    print("-" * 65)

    if not results:
        print("No matching results found.")
        return

    for index, item in enumerate(results, start=1):

        print(f"\n[Result {index}]")
        print(f"Function      : {item.get('name', 'N/A')}")
        print(
            f"Lines         : "
            f"{item.get('start_line', 'N/A')} - "
            f"{item.get('end_line', 'N/A')}"
        )
        print(f"Score         : {item.get('score', 'N/A')}")
        print(
            f"Match Type    : "
            f"{item.get('match_type', 'N/A').replace('|', ' + ')}"
        )

        print("\nMATCHED CODE")
        print("-" * 65)

        content = item.get("content", "")
        start_line = item.get("start_line", 1)

        for line_number, line in enumerate(
            content.splitlines(),
            start=start_line
        ):
            print(f"{line_number:4} | {line}")

        print("-" * 65)

    print("\n" + "=" * 65)
    print("                  END OF RESULTS")
    print("=" * 65)


async def main():
    repo_id = UUID("80493b41-cfc6-4f93-91e5-43e86000b56b")

    async with AsyncSessionLocal() as db:
        # 1. Test get_repository_structure
        # res = await get_repository_structure(
        #     db=db,
        #     repo_id=repo_id,
        #     branch="main",
        #     path="/agent",
        # )
        # print("=== Repository Structure ===")
        # print(json.dumps(res, indent=2))

        # 2. Test search_repository
        # search_res = await search_repository(
        #     db=db,
        #     repo_id=repo_id,
        #     branch="main",
        #     query="get_repository_structure",  # change to any query you want to test
        #     limit=5,
        # )
        # print("=== Search Results ===")
        # for i, item in enumerate(search_res, start=1):
        #     print(f"\n[{i}] {item['path']} :: {item['name']} (lines {item['start_line']}-{item['end_line']}) | score: {item['score']:.4f}")
        #     print("-" * 70)
        #     print(item["content"])
        # print(json.dumps(search_res, indent=2))

        # 3. Test search_file_paths
        # path_res = await search_file_paths(
        #     db=db,
        #     repo_id=repo_id,
        #     branch="main",
        #     query="repository_tools",  # change to any filename or path fragment
        # )
        # print("=== File Path Search ===")
        # print(json.dumps(path_res, indent=2))

          # 4. Test search_file_content
        # content_search_res = await search_file_content(
        #     db=db,
        #     repo_id=repo_id,
        #     branch="main",
        #     path="server/tools/repository_tools.py",
        #     query="get_repository_structure",
        #     limit=5,
        #     context_lines=5,
        # )
        # show_file_search_result(content_search_res)

        # 5. Test read_file
        # read_res = await read_file(
        #     db=db,
        #     repo_id=repo_id,
        #     branch="main",
        #     path="server/tools/repository_tools.py",
        #     offset_lines=0,
        #     limit_lines=30,
        # )
        # print("Read File", read_res)

        # 6. Test read_file_range
        # range_res = await read_file_range(
        #     db=db,
        #     repo_id=repo_id,
        #     branch="main",
        #     path="server/tools/repository_tools.py",
        #     start_line=1,
        #     end_line=100,
        # )
        # print("Read File Range", range_res)

        # 7. Test read_multiple_files - READ mode
        # multiple_read_res = await read_multiple_files(
        #     db=db,
        #     repo_id=repo_id,
        #     branch="main",
        #     paths=["server/tools/repository_tools.py","server/tools/tool_helper.py","server/tools/definitions.py"],
        #     mode="read",
        #     offset_lines=0,
        #     limit_lines=20,
        # )
        # print("Read Multiple Files - Read Mode", multiple_read_res)

        # 8. Test read_multiple_files - READ_RANGE mode
        # multiple_range_res = await read_multiple_files(
        #     db=db,
        #     repo_id=repo_id,
        #     branch="main",
        #      paths=["server/tools/repository_tools.py","server/tools/tool_helper.py","server/tools/definitions.py"],
        #     mode="read_range",
        #     start_line=1,
        #     end_line=20,
        # )
        # show_result("Read Multiple Files - Range Mode", multiple_range_res)

        # 9. Test read_multiple_files - SEARCH mode
        multiple_search_res = await read_multiple_files(
            db=db,
            repo_id=repo_id,
            branch="main",
           paths=["server/tools/repository_tools.py","server/tools/tool_helper.py","server/tools/definitions.py"],
            mode="search",
            query="availavil tools",
            context_lines=5,
            limit=5,
        )
        print(format_tool_result(multiple_search_res))



if __name__ == "__main__":
    asyncio.run(main())