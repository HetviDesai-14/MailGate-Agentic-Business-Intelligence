"""Runtime settings, read from environment variables (prefix MAILGATE_) or a local .env file."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MAILGATE_", env_file=ROOT / ".env", extra="ignore")

    # SQL Server. Windows authentication unless sql_user is set.
    sql_server: str = "localhost"
    sql_database: str = "MailGate"
    sql_driver: str | None = None  # auto-detect newest "ODBC Driver xx for SQL Server"
    sql_user: str | None = None
    sql_password: SecretStr | None = None
    sql_trust_server_certificate: bool = True

    # Mailbox
    mailbox: str = "local"  # "local" | "gmail"
    mailbox_dir: Path = ROOT / "data" / "mailbox"
    gmail_label: str = "MailGate/Inbox"
    gmail_processed_label: str = "MailGate/Processed"
    gmail_credentials_file: Path = ROOT / "secrets" / "gmail_client_secret.json"
    gmail_token_file: Path = ROOT / "secrets" / "gmail_token.json"

    # Storage for raw attachments (content-addressed by SHA-256)
    raw_store_dir: Path = ROOT / "data" / "raw"

    # Agent state (LangGraph checkpoints, SQLite)
    state_dir: Path = ROOT / "data" / "state"

    # How tables are classified and mapped:
    #   llm   rules first, the models in models_file for what the rules are unsure about (default)
    #   rules rules only, no model calls
    #   exact baseline: exact column names only
    planner: str = "llm"
    models_file: Path = ROOT / "config" / "models.yaml"

    # Guard limits
    max_attachment_bytes: int = 20 * 1024 * 1024
    max_text_chars: int = 200_000


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
