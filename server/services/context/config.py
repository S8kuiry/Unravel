import os
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field

load_dotenv()


class ContextConfig(BaseModel):
    model_config = ConfigDict(frozen=True)

    # Maximum input tokens allowed before the context pipeline activates.
    # This is the only limit we enforce. Output is never capped.
    max_input_tokens: int = Field(default=8000, gt=0)

    # Number of recent turns kept raw outside the summarised history window.
    # A "turn" = one user query + all assistant/tool messages until the next user query.
    recent_turns: int = Field(default=6, gt=0)

    # Number of recent exchanges kept raw outside the summarised history window.
    # (Legacy field — retained for backward compatibility.)
    summary_window_exchanges: int = Field(default=4, gt=0)

    # Model used for summarisation when input exceeds max_input_tokens.
    summary_model: str = "openai/gpt-oss-20b"

    # Fallback token-estimation parameters (used when tiktoken is not available).
    chars_per_token: float = Field(default=3.0, gt=0)
    message_overhead: int = Field(default=4, ge=0)

    @classmethod
    def from_env(cls):
        """Load context settings from environment variables."""
        return cls(
            max_input_tokens=int(
                os.getenv("CONTEXT_INPUT_BUDGET", "6000")
            ),
            recent_turns=int(
                os.getenv("CONTEXT_RECENT_TURNS", "6")
            ),
            summary_window_exchanges=int(
                os.getenv("CONTEXT_RECENT_LIMIT", "6")
            ),
            summary_model=os.getenv(
                "CONTEXT_SUMMARY_MODEL", "openai/gpt-oss-20b"
            ),
            chars_per_token=float(
                os.getenv("TOKEN_CHARS_PER_TOKEN", "3.0")
            ),
            message_overhead=int(
                os.getenv("TOKEN_MESSAGE_OVERHEAD", "4")
            ),
        )