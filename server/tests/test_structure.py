import asyncio
import json
import os
import sys
from uuid import UUID

# Make the `server` directory importable regardless of the current working dir.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from models.conversation import Conversation
from models.github import RepoBlob, RepoFile, RepoChunk

from db.database import AsyncSessionLocal
from tools.repository_tools import( 
get_repository_structure, search_repository,
search_file_paths
)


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
        path_res = await search_file_paths(
            db=db,
            repo_id=repo_id,
            branch="main",
            query="docker",  # change to any filename or path fragment
        )
        print("=== File Path Search ===")
        print(json.dumps(path_res, indent=2))


if __name__ == "__main__":
    asyncio.run(main())