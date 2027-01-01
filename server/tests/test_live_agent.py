import asyncio, os, sys
from uuid import UUID
SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)
from langchain_core.messages import AIMessage, ToolMessage
from sqlalchemy import select
from dotenv import load_dotenv
from sqlalchemy import desc, select
from models.github import Repository
from models.conversation import Conversation, Message
load_dotenv()
PROVIDER = os.getenv('CHAT_PROVIDER')
MODEL = "openai/gpt-oss-20b" if PROVIDER == "groq" else "gemini-3.1-flash-lite"

from db.database import AsyncSessionLocal
from models.github import Repository
from prompts.agent_prompts import AGENT_SYSTEM_PROMPT
from services.agent.graph import build_graph
from services.agent.state import RuntimeContext


QUERY = """This repository is the source code of the Hono library.
A user reports: "In my app, server-sent events get stuck when I
have some middleware turned on. The messages should reach the
client as soon as they are sent."

Which files inside this library should be changed to fix this,
and why?"""

async def main():
    # 1. Grab one repo from DB

    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(Repository.id).where(
                Repository.id == UUID("d34a2fb2-c3b0-4ce0-b276-45fb13ebbef7")
            )
        )
        repository = result.one_or_none()
    if repository is None:
        print("No repository found. Sync a repository first.")
        return

    repo_id = repository.id
    branch = "eval-1"
        

    # async with AsyncSessionLocal() as db:
    #     stmt = (
    #     select(Repository)
    #     .order_by(desc(Repository.created_at))  # or Repository.id.desc()
    #     .limit(1)
    # )
    # repo = (await db.execute(stmt)).scalar_one_or_none()
    # if not repo:
    #     return print("No repo found")


    # 2. Build state + runtime context
    state = {
        "messages": [
            {"role": "system", "content": AGENT_SYSTEM_PROMPT},
            {"role": "user", "content": QUERY},
        ],
        "repo_id": str(repo_id),
        "branch": branch,
        "is_indexed": False,
        "index_status": "",
        "index_hint": "",
        "tool_steps": 0,
        "max_steps": 6,
    }

    ctx = RuntimeContext(
        session_factory=AsyncSessionLocal, 
        max_steps=6, 
        model=MODEL)

    print("Testing:", state["repo_id"], state["branch"])

    # 3. Run the graph
    result = await build_graph().ainvoke(state, context=ctx)

    # 4. Print tool count & final answer
    tools_used = [m.name for m in result["messages"] if isinstance(m, ToolMessage)]
    print("Tools:", tools_used)
    print("\nAnswer:\n", result["messages"][-1].content)

asyncio.run(main())
