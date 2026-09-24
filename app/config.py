import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str = os.getenv("DATABASE_URL", "sqlite:///./orchestrator.db")
    embedded_worker: bool = os.getenv("EMBEDDED_WORKER", "true").lower() == "true"
    delivery_mode: str = os.getenv("DELIVERY_MODE", "demo").lower()
    allowed_recipients: tuple[str, ...] = tuple(
        item.strip().lower()
        for item in os.getenv("ALLOWED_RECIPIENTS", "").split(",")
        if item.strip()
    )
    allowed_source_domains: tuple[str, ...] = tuple(
        item.strip().lower()
        for item in os.getenv("ALLOWED_SOURCE_DOMAINS", "").split(",")
        if item.strip()
    )
    smtp_host: str = os.getenv("SMTP_HOST", "")
    smtp_port: int = int(os.getenv("SMTP_PORT", "587"))
    smtp_username: str = os.getenv("SMTP_USERNAME", "")
    smtp_password: str = os.getenv("SMTP_PASSWORD", "")
    smtp_from: str = os.getenv("SMTP_FROM", "")
    smtp_starttls: bool = os.getenv("SMTP_STARTTLS", "true").lower() == "true"


settings = Settings()
