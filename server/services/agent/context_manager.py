"""
Simple, token-efficient conversation context manager.

Strategy (combination of A + B):
- Previous user/agent messages are sent RAW by default.
- Summarization happens ONLY when the assembled request would exceed the
  configured input budget (summarize-then-retry).
- If summarization fails or returns empty, fall back to deterministic
  truncation (drop oldest messages, then trim oversized text).

Reuses the existing TokenCounter and ConversationSummarizer. Tool results are
never handled here (they are transient per query and never persisted).
"""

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
from services.llm.gateway import LLMGateway

logger = logging.getLogger(__name__)

SUMMARY_PREFIX = "SUMMARY OF EARLIER CONVERSATION:\n"
TRIM_RATIO = 0.75


@dataclass
class ContextResult:
    """Bounded context ready to hand to the agent graph."""

    messages: list[dict]
    input_tokens: int


class ContextManager:
    """Builds a bounded per-query context from recent conversation history."""

    def __init__(self, config: ContextConfig | None = None) -> None:
        self.config = config or ContextConfig.from_env()

        self.token_counter = TokenCounter(
            chars_per_token=self.config.chars_per_token,
            message_overhead=self.config.message_overhead,
        )

        self.summarizer = ConversationSummarizer(
            llm_gateway=LLMGateway(),
            config=self.config,
        )

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------
    async def build_query_context(
        self,
        db: AsyncSession,
        conversation_id: UUID,
        current_message_id: UUID,
        current_message: str,
        tools: list[dict] | None = None,
    ) -> ContextResult:
        """Assemble [system] + recent history + current query, within budget."""

        recent = await self._load_recent_messages(
            db=db,
            conversation_id=conversation_id,
            current_message_id=current_message_id,
        )

        messages = self._assemble(
            summary=None,
            raw_history=recent,
            current_message=current_message,
        )

        tokens = self._count(messages, tools)

        # Common case: everything fits, no summarization call needed.
        if tokens <= self.config.max_input_tokens:
            return ContextResult(messages=messages, input_tokens=tokens)

        # Over budget: summarize the previous messages once.
        summary = await self._summarize(recent)

        if summary:
            result = self._fit_summary(
                summary=summary,
                current_message=current_message,
                tools=tools,
            )
            if result is not None:
                return result

        # Fallback: deterministic truncation (drop oldest, then trim).
        return self._fit_without_summary(
            recent=recent,
            current_message=current_message,
            tools=tools,
        )

    # ------------------------------------------------------------------
    # 1. Recent history retrieval
    # ------------------------------------------------------------------
    async def _load_recent_messages(
        self,
        db: AsyncSession,
        conversation_id: UUID,
        current_message_id: UUID,
    ) -> list[dict]:
        """Load the most recent completed user/agent messages (chronological)."""

        result = await db.execute(
            select(Message)
            .where(
                Message.conversation_id == conversation_id,
                Message.id != current_message_id,
            )
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(self.config.summary_window_exchanges)
        )

        rows = list(reversed(result.scalars().all()))

        messages: list[dict] = []

        for row in rows:
            if not row.content:
                continue
            if row.role == "user":
                messages.append({"role": "user", "content": row.content})
            elif row.role == "agent":
                messages.append({"role": "assistant", "content": row.content})

        return messages

    # ------------------------------------------------------------------
    # 2. One-time summarization (never raises)
    # ------------------------------------------------------------------
    async def _summarize(self, recent: list[dict]) -> str | None:
        if not recent:
            return None

        try:
            summary = await self.summarizer.summarize(messages=recent)
        except Exception:
            logger.exception("ContextManager: summarization failed")
            return None

        if not summary or not summary.strip():
            logger.warning("ContextManager: summarizer returned empty output")
            return None

        return summary.strip()

    # ------------------------------------------------------------------
    # 3. Fit the summarized context (trim summary text if still too big)
    # ------------------------------------------------------------------
    def _fit_summary(
        self,
        summary: str,
        current_message: str,
        tools: list[dict] | None,
    ) -> ContextResult | None:
        text = summary

        while text:
            messages = self._assemble(
                summary=text,
                raw_history=[],
                current_message=current_message,
            )
            tokens = self._count(messages, tools)

            if tokens <= self.config.max_input_tokens:
                return ContextResult(messages=messages, input_tokens=tokens)

            shorter = self._trim_text(text, TRIM_RATIO)
            if len(shorter) >= len(text):
                break
            text = shorter

        return None

    # ------------------------------------------------------------------
    # 4. Fallback: drop oldest messages until it fits
    # ------------------------------------------------------------------
    def _fit_without_summary(
        self,
        recent: list[dict],
        current_message: str,
        tools: list[dict] | None,
    ) -> ContextResult:
        remaining = list(recent)

        while remaining:
            messages = self._assemble(
                summary=None,
                raw_history=remaining,
                current_message=current_message,
            )
            tokens = self._count(messages, tools)

            if tokens <= self.config.max_input_tokens:
                return ContextResult(messages=messages, input_tokens=tokens)

            remaining = remaining[1:]

        # Only the system prompt and current query remain.
        messages = self._assemble(
            summary=None,
            raw_history=[],
            current_message=current_message,
        )
        tokens = self._count(messages, tools)

        if tokens > self.config.max_input_tokens:
            logger.warning(
                "ContextManager: protected content alone is %s tokens "
                "(limit %s). Sending anyway.",
                tokens,
                self.config.max_input_tokens,
            )

        return ContextResult(messages=messages, input_tokens=tokens)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _assemble(
        self,
        summary: str | None,
        raw_history: list[dict],
        current_message: str,
    ) -> list[dict]:
        messages: list[dict] = [
            {"role": "system", "content": AGENT_SYSTEM_PROMPT}
        ]

        if summary:
            messages.append({
                "role": "system",
                "content": f"{SUMMARY_PREFIX}{summary}",
            })

        messages.extend(raw_history)
        messages.append({"role": "user", "content": current_message})

        return messages

    def _count(self, messages: list[dict], tools: list[dict] | None) -> int:
        return self.token_counter.count_request(messages=messages, tools=tools)

    @staticmethod
    def _trim_text(text: str, keep_ratio: float) -> str:
        keep = int(len(text) * keep_ratio)
        if keep < 1:
            return ""

        half = keep // 2
        return (
            text[:half].rstrip()
            + "\n...[trimmed]...\n"
            + (text[-half:].lstrip() if half else "")
        )


# Lazy singleton so the (key-using) gateway is only built on first use.
_manager: ContextManager | None = None


def get_context_manager() -> ContextManager:
    global _manager
    if _manager is None:
        _manager = ContextManager()
    return _manager


async def build_query_context(
    db: AsyncSession,
    conversation_id: UUID,
    current_message_id: UUID,
    current_message: str,
    tools: list[dict] | None = None,
) -> ContextResult:
    """Convenience wrapper around the shared ContextManager singleton."""

    return await get_context_manager().build_query_context(
        db=db,
        conversation_id=conversation_id,
        current_message_id=current_message_id,
        current_message=current_message,
        tools=tools,
    )