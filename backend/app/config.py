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
    llm_fallbacks: tuple[str, ...]  # tried in order when llm_model fails
    # Where notify.email sends. The defaults point at Mailpit from compose.yaml; set a user to log in over STARTTLS.
    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_password: str
    smtp_from: str
    notify_email: str
    searxng_url: str  # the agents' web search (compose.yaml)


settings = Settings(
    database_url=_required("DATABASE_URL"),
    llm_model=os.environ.get("LLM_MODEL", "").strip() or "ollama:qwen3.5:9b",
    llm_fallbacks=tuple(m.strip() for m in os.environ.get("LLM_FALLBACKS", "").split(",") if m.strip()),
    smtp_host=os.environ.get("SMTP_HOST", "").strip() or "127.0.0.1",
    smtp_port=int(os.environ.get("SMTP_PORT", "").strip() or 1025),
    smtp_user=os.environ.get("SMTP_USER", "").strip(),
    smtp_password=os.environ.get("SMTP_PASSWORD", "").strip(),
    smtp_from=os.environ.get("SMTP_FROM", "").strip() or "orchestrator@localhost",
    notify_email=os.environ.get("NOTIFY_EMAIL", "").strip() or "me@localhost",
    searxng_url=os.environ.get("SEARXNG_URL", "").strip() or "http://127.0.0.1:8888",
)
