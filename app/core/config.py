"""Application configuration loaded from environment variables / .env."""

from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8-sig",
        extra="ignore",
        case_sensitive=False,
    )

    database_url: str
    jwt_secret: str
    jwt_expires_in: str = "7d"
    node_env: str = "development"
    port: int = 4000

    public_api_base: str | None = None
    public_site_base: str | None = None
    email_logo_url: str | None = None

    resend_api_key: str | None = None
    email_from: str = "Impala News <news@impalanews.com>"
    contact_inbox: str = "impalanews1@gmail.com"

    tts_api_url: str | None = None
    tts_api_token: str | None = None
    cloudinary_cloud_name: str | None = None
    cloudinary_upload_preset: str | None = None

    # Groq (OpenAI-compatible) powers AI summaries + article Q&A.
    groq_api_key: str | None = None
    groq_model: str = "llama-3.3-70b-versatile"
    groq_api_url: str = "https://api.groq.com/openai/v1/chat/completions"

    # Testing safety switch: comma-separated email addresses. When set, every
    # newsletter broadcast/digest is redirected to these addresses only.
    broadcast_override_emails: str | None = None

    public_cache_refresh_enabled: bool = True

    base_dir: Path = BASE_DIR
    upload_dir: Path = BASE_DIR / "uploads"
    static_dir: Path = BASE_DIR / "public"

    @field_validator("database_url", "jwt_secret")
    @classmethod
    def _required_non_empty(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("must not be empty")
        return value.strip()

    @property
    def is_development(self) -> bool:
        return self.node_env == "development"

    @property
    def broadcast_overrides(self) -> list[str]:
        raw = self.broadcast_override_emails or ""
        return [part.strip().lower() for part in raw.split(",") if part.strip()]


settings = Settings()

__all__ = ["BASE_DIR", "Settings", "settings"]
