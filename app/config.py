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


settings = Settings(database_url=_required("DATABASE_URL"))
