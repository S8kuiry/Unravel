
import logging

from prompts.agent_prompts import (
    CONVERSATION_SUMMARY_PROMPT,
    RESULT_SUMMARY_PROMPT,
    PROGRESS_SUMMARY_PROMPT
)
logger = logging.getLogger(__name__)


class ConversationSummarizer:

    def __init__(self, llm_gateway, config):
        self.llm = llm_gateway
        self.config = config

    async def summarize(
        self,
        messages: list[dict],
        model: str | None = None,
    ) -> str:

        if not messages:
            return ""

        conversation_text = self._format_messages(messages)

        prompt_messages = [
            {
                "role": "system",
                "content": CONVERSATION_SUMMARY_PROMPT,
            },
            {
                "role": "user",
                "content": conversation_text,
            },
        ]

        response = await self.llm.generate(
            messages=prompt_messages,
            model=model or self.config.summary_model,
            max_tokens=500,
        )

        summary = getattr(response, "content", None)

        if isinstance(summary, str) and summary.strip():
            return summary.strip()

        return ""

    
    async def result_summarizer(
        self,
        content: str,
        target_tokens: int,
        content_type: str = "general",
    ) -> str:

        if not content:
            return content

        prompt_messages = [
            {
                "role": "system",
                "content": RESULT_SUMMARY_PROMPT,
            },
            {
                "role": "user",
                "content": (
                    f"CONTENT TYPE: {content_type}\n"
                    f"TARGET TOKENS: {target_tokens}\n\n"
                    f"CONTENT:\n{content}"
                ),
            },
        ]

        response = await self.llm.generate(
            messages=prompt_messages,
            model=self.config.summary_model,
            max_tokens=target_tokens,
        )

        summary = getattr(response, "content", None)

        if isinstance(summary, str) and summary.strip():
            return summary.strip()

        return content

    

    
    async def progress_summarizer(
        self,
        question: str,
        partial_answer: str,
    ) -> str:

        prompt_messages = [
            {"role": "system", "content": PROGRESS_SUMMARY_PROMPT},
            {
                "role": "user",
                "content": (
                    f"USER QUESTION:\n{question}\n\n"
                    f"ANSWER SO FAR:\n{partial_answer}"
                ),
            },
        ]

        response = await self.llm.generate(
            messages=prompt_messages,
            model=self.config.summary_model,
            max_tokens=800,
        )
        summary = getattr(response, "content", None)
        if isinstance(summary, str) and summary.strip():
            return summary.strip()

        return ""

    @staticmethod
    def _format_messages(messages: list[dict]) -> str:

        formatted = []

        for message in messages:
            role = message.get("role", "unknown")
            content = message.get("content", "")

            if content:
                formatted.append(
                    f"{role.upper()}: {content}"
                )

        return "\n\n".join(formatted)


