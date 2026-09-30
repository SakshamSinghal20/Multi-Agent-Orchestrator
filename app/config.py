import os
from dataclasses import dataclass

from dotenv import load_dotenv

# Real environment variables win over .env, so tests and containers can override.
load_dotenv()


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required setting {name}. See .env.example.")
    return value


@dataclass(frozen=True)
class Settings:
    database_url: str
    llm_model: str  # "provider:model" for langchain's init_chat_model
    inbox_url: str


settings = Settings(
    database_url=_required("DATABASE_URL"),
    llm_model=os.environ.get("LLM_MODEL", "").strip() or "ollama:qwen3.5:9b",
    inbox_url=os.environ.get("INBOX_URL", "http://127.0.0.1:8001").rstrip("/"),
)
