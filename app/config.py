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
    ollama_base_url: str
    ollama_model: str
    inbox_url: str

    @property
    def llm_model(self) -> str:
        return f"ollama:{self.ollama_model}"


settings = Settings(
    database_url=_required("DATABASE_URL"),
    ollama_base_url=os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/"),
    ollama_model=os.environ.get("OLLAMA_MODEL", "qwen3.5:4b"),
    inbox_url=os.environ.get("INBOX_URL", "http://127.0.0.1:8001").rstrip("/"),
)
