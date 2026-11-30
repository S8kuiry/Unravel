import logging
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.conversation import Message
from prompts.agent_prompts import AGENT_SYSTEM_PROMPT
from services.context.config import ContextConfig
from services.context.token_counter import TokenCounter
from services.context.summarizer import ConversationSummarizer


logger = logging.getLogger(__name__)

SUMMARY_PREFIX = "SUMMARY OF EARLIER CONVERSATION:\n"

# Rough size of your summarizer prompt, reserved inside the summarizer cap.
SUMMARIZER_PROMPT_OVERHEAD = 700

# Each trim step keeps this fraction of the text.
TRIM_RATIO = 0.75


@dataclass
class ContextResult:
    messages: list[dict]
    input_tokens: int


class ContextBuilder:

    def __init__(
        self,
        token_counter: TokenCounter,
        summarizer: ConversationSummarizer,
        config: ContextConfig,
    ):
        self.token_counter = token_counter
        self.summarizer = summarizer
        self.config = config

    # ------------------------------------------------------------------
    # 1. Entry point: load history and build the normal context
    # ------------------------------------------------------------------
    async def build_initial_context(
        self,
        db: AsyncSession,
        conversation_id: UUID,
        current_message_id: UUID,
        current_message: str,
        tools: list[dict] | None = None,
    ) -> ContextResult:

        result = await db.execute(
            select(Message)
            .where(
                Message.conversation_id == conversation_id,
                Message.id != current_message_id,
            )
            .order_by(Message.created_at.asc(), Message.id.asc())
        )
        rows = list(result.scalars().all())

        messages = [{"role": "system", "content": AGENT_SYSTEM_PROMPT}]

        for row in rows:
            if not row.content:
                continue
            if row.role == "user":
                messages.append({"role": "user", "content": row.content})
            elif row.role == "agent":
                messages.append({"role": "assistant", "content": row.content})

        messages.append({"role": "user", "content": current_message})

        return await self.fit_context(messages=messages, tools=tools)

    # ------------------------------------------------------------------
    # 2. Orchestrator: fits -> send as is, else summarize and shrink
    # ------------------------------------------------------------------
    async def fit_context(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
    ) -> ContextResult:

        max_tokens = self.config.max_input_tokens

        tokens = self._count(messages, tools)
        logger.info("ContextBuilder: input tokens = %s, limit = %s", tokens, max_tokens)

        if tokens <= max_tokens:
            return ContextResult(messages=messages, input_tokens=tokens)

        head, history, query, tool_block = self._split_messages(messages)
        exchanges = self._group_exchanges(history)
        raw_window = exchanges[-self.config.summary_window_exchanges:]

        summary = None
        if raw_window:
            window = self._select_window(raw_window)
            summary = await self._summarize(window)

        return self._shrink_loop(
            head=head,
            summary=summary,
            raw_window=raw_window,
            query=query,
            tool_block=tool_block,
            tools=tools,
        )

    # ------------------------------------------------------------------
    # 3. Split messages into the 4 protected/unprotected zones
    # ------------------------------------------------------------------
    def _split_messages(self, messages: list[dict]):
        query_index = None
        for i in range(len(messages) - 1, -1, -1):
            if messages[i].get("role") == "user":
                query_index = i
                break

        if query_index is None:
            raise ValueError("No current user question found.")

        head_end = 0
        while head_end < len(messages) and messages[head_end].get("role") == "system":
            head_end += 1

        head = messages[:head_end]
        history = [
            m for m in messages[head_end:query_index]
            if m.get("role") in ("user", "assistant")
            and not m.get("tool_calls")
            and isinstance(m.get("content"), str)
            and m["content"]
        ]
        query = messages[query_index]
        tool_block = messages[query_index + 1:]

        return head, history, query, tool_block

    # ------------------------------------------------------------------
    # 4. Pair user + assistant messages into exchanges (1 exchange = 1 unit)
    # ------------------------------------------------------------------
    def _group_exchanges(self, history: list[dict]) -> list[list[dict]]:
        exchanges: list[list[dict]] = []

        for msg in history:
            if msg["role"] == "user":
                exchanges.append([msg])
            elif exchanges and len(exchanges[-1]) == 1 and exchanges[-1][0]["role"] == "user":
                exchanges[-1].append(msg)
            else:
                exchanges.append([msg])

        return exchanges

    # ------------------------------------------------------------------
    # 5. Make the window fit the summarizer's own input limit
    # ------------------------------------------------------------------
    def _select_window(self, exchanges: list[list[dict]]) -> list[list[dict]]:
        cap = self.config.summarizer_max_input_tokens - SUMMARIZER_PROMPT_OVERHEAD
        window = [list(ex) for ex in exchanges]

        while window:
            if self._count(self._flatten(window), None) <= cap:
                return window

            # Too big: drop the oldest whole exchange.
            if len(window) > 1:
                window = window[1:]
                continue

            # One exchange alone is too big: cut the middle of its messages.
            changed = False
            trimmed = []
            for msg in window[0]:
                new_content = self._trim_text(msg["content"], TRIM_RATIO, middle=True)
                if len(new_content) < len(msg["content"]):
                    changed = True
                    msg = {**msg, "content": new_content}
                trimmed.append(msg)

            window = [trimmed]
            if not changed:
                return window  # cannot shrink further; summarizer may fail -> fallback

        return window

    # ------------------------------------------------------------------
    # 6. One fresh summary call, never raises
    # ------------------------------------------------------------------
    async def _summarize(self, window: list[list[dict]]) -> str | None:
        try:
            summary = await self.summarizer.summarize(
                messages=self._flatten(window),
            )
        except Exception:
            logger.exception("ContextBuilder: summarization failed")
            return None

        if not summary or not summary.strip():
            logger.warning("ContextBuilder: summarizer returned empty output")
            return None

        return summary.strip()

    # ------------------------------------------------------------------
    # 7. The shrink ladder: never raises, never touches query/tool block
    # ------------------------------------------------------------------
    def _shrink_loop(
        self,
        head: list[dict],
        summary: str | None,
        raw_window: list[list[dict]],
        query: dict,
        tool_block: list[dict],
        tools: list[dict] | None,
    ) -> ContextResult:

        max_tokens = self.config.max_input_tokens

        if summary:
            # Summary path: keep trimming the summary text until it fits.
            text = summary
            while text:
                rebuilt = self._assemble(head, text, [], query, tool_block)
                tokens = self._count(rebuilt, tools)
                if tokens <= max_tokens:
                    return ContextResult(messages=rebuilt, input_tokens=tokens)

                shorter = self._trim_text(text, TRIM_RATIO)
                if len(shorter) >= len(text):
                    break
                text = shorter
        else:
            # Fallback path (summarizer failed): raw exchanges, drop oldest whole one.
            remaining = list(raw_window)
            while remaining:
                rebuilt = self._assemble(
                    head, None, self._flatten(remaining), query, tool_block
                )
                tokens = self._count(rebuilt, tools)
                if tokens <= max_tokens:
                    return ContextResult(messages=rebuilt, input_tokens=tokens)
                remaining = remaining[1:]

        # Nothing left to remove except protected content.
        rebuilt = self._assemble(head, None, [], query, tool_block)
        tokens = self._count(rebuilt, tools)

        if tokens > max_tokens:
            logger.warning(
                "ContextBuilder: protected content alone is %s tokens (limit %s). "
                "Sending anyway; the provider may reject it.",
                tokens,
                max_tokens,
            )

        return ContextResult(messages=rebuilt, input_tokens=tokens)

    # ------------------------------------------------------------------
    # 8. Build the final message order
    # ------------------------------------------------------------------
    def _assemble(
        self,
        head: list[dict],
        summary: str | None,
        raw_history: list[dict],
        query: dict,
        tool_block: list[dict],
    ) -> list[dict]:

        messages = list(head)

        if summary:
            messages.append({
                "role": "system",
                "content": f"{SUMMARY_PREFIX}{summary}",
            })

        messages.extend(raw_history)
        messages.append(query)
        messages.extend(tool_block)

        return messages

    # ------------------------------------------------------------------
    # 9. Cut text by a ratio, on word boundaries
    # ------------------------------------------------------------------
    @staticmethod
    def _trim_text(text: str, keep_ratio: float, middle: bool = False) -> str:
        keep = int(len(text) * keep_ratio)
        if keep < 1:
            return ""

        if not middle:
            cut = text[:keep]
            if len(cut) < len(text) and any(c.isspace() for c in cut):
                cut = cut.rsplit(None, 1)[0]
            return cut.rstrip()

        half = keep // 2
        return (
            text[:half].rstrip()
            + "\n...[trimmed]...\n"
            + (text[-half:].lstrip() if half else "")
        )

    # ------------------------------------------------------------------
    # 10-11. Tiny helpers
    # ------------------------------------------------------------------
    def _count(self, messages: list[dict], tools: list[dict] | None) -> int:
        return self.token_counter.count_request(messages=messages, tools=tools)

    @staticmethod
    def _flatten(exchanges: list[list[dict]]) -> list[dict]:
        return [msg for exchange in exchanges for msg in exchange]