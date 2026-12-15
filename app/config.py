"""Settings for the service.

Values come from environment variables. For local work they can also sit in a `.env` file in the
directory the service starts from; a real environment variable always wins over the file, so a
deployment can override anything without editing files.
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = Field(description="PostgreSQL URL of the database the service uses")
    tenants_file: Path = Field(
        default=Path("seed/tenants.json"),
        description="JSON file mapping each API key to its school group",
    )
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    build_workers: int = Field(default=2, ge=1, le=16, description="Background threads that run builds")
    statement_timeout_seconds: int = Field(
        default=30, ge=1, description="Longest a single SQL statement may run for an API request"
    )
    max_body_bytes: int = Field(default=1024 * 1024, ge=1024, description="Largest request body accepted")
    db_pool_size: int = Field(default=10, ge=1, le=100, description="Database connections for API requests")


@lru_cache
def get_settings() -> Settings:
    """The settings for this process, read once."""
    return Settings()
