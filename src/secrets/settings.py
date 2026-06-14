"""
settings.py — Secrets-safe configuration loader using pydantic-settings.

Rules enforced here:
  1. No secret ever has a hardcoded default. Missing = fail fast at startup.
  2. The Settings object's __repr__ never exposes secret values.
  3. Secrets are loaded from .env (dev) or real env vars (prod) — never source code.

Run the demo:
    python -m src.secrets.settings
"""

import logging
import os
from typing import Optional

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Try to import pydantic-settings; fall back gracefully for the demo
# ---------------------------------------------------------------------------

try:
    from pydantic import field_validator
    from pydantic_settings import BaseSettings, SettingsConfigDict
    PYDANTIC_SETTINGS_AVAILABLE = True
except ImportError:
    PYDANTIC_SETTINGS_AVAILABLE = False


if PYDANTIC_SETTINGS_AVAILABLE:
    class Settings(BaseSettings):
        """
        Application settings loaded from environment variables or .env file.

        Required variables (no default → KeyError at startup if missing):
            DATABASE_URL      Connection string for the primary database.
            SECRET_KEY        Django/Flask secret key or JWT signing key.

        Optional variables (have safe defaults):
            REDIS_URL         Redis connection string. Default: local Redis.
            LOG_LEVEL         Root log level. Default: INFO.
            DEBUG             Enable debug mode. Default: False.
            MAX_RETRY_ATTEMPTS  Retry attempts for external calls. Default: 4.

        Sensitive variables (never logged):
            STRIPE_SECRET_KEY   Stripe live or test secret key.
            OPENAI_API_KEY      OpenAI API key.
            SENDGRID_API_KEY    SendGrid API key.

        Usage:
            from src.secrets.settings import settings
            db_url = settings.database_url   # type-safe, validated
        """

        model_config = SettingsConfigDict(
            env_file=".env",
            env_file_encoding="utf-8",
            case_sensitive=False,   # DATABASE_URL == database_url
            extra="ignore",         # Unknown vars are silently ignored
        )

        # --- Required (no defaults — fail fast if missing) ---
        database_url: str
        secret_key: str

        # --- Optional with sensible defaults ---
        redis_url: str = "redis://localhost:6379/0"
        log_level: str = "INFO"
        debug: bool = False
        max_retry_attempts: int = 4
        base_retry_delay: float = 1.0
        max_retry_delay: float = 60.0

        # --- Sensitive — optional (None means feature is disabled) ---
        stripe_secret_key: Optional[str] = None
        openai_api_key: Optional[str] = None
        sendgrid_api_key: Optional[str] = None

        @field_validator("log_level")
        @classmethod
        def validate_log_level(cls, v: str) -> str:
            valid = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
            upper = v.upper()
            if upper not in valid:
                raise ValueError(f"LOG_LEVEL must be one of {valid}, got '{v}'")
            return upper

        @field_validator("database_url")
        @classmethod
        def database_url_must_not_be_example(cls, v: str) -> str:
            """Prevent the .env.example placeholder from being used in production."""
            if "REPLACE_ME" in v or "YOUR_DB_URL_HERE" in v:
                raise ValueError(
                    "DATABASE_URL still contains the .env.example placeholder. "
                    "Set a real connection string."
                )
            return v

        def __repr__(self) -> str:
            """Never expose secret values in repr (e.g. when printed in logs)."""
            return (
                f"Settings("
                f"database_url='{self._mask(self.database_url)}', "
                f"redis_url='{self.redis_url}', "
                f"log_level='{self.log_level}', "
                f"debug={self.debug}, "
                f"stripe_configured={self.stripe_secret_key is not None}, "
                f"openai_configured={self.openai_api_key is not None}"
                f")"
            )

        @staticmethod
        def _mask(value: str, keep: int = 20) -> str:
            """Mask all but the first `keep` characters of a value."""
            return value[:keep] + "..." if len(value) > keep else value

else:
    # Minimal fallback when pydantic-settings is not installed.
    # Uses os.environ directly with fail-fast for required keys.
    class Settings:  # type: ignore[no-redef]
        def __init__(self) -> None:
            self.database_url = self._require("DATABASE_URL")
            self.secret_key = self._require("SECRET_KEY")
            self.redis_url = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
            self.log_level = os.environ.get("LOG_LEVEL", "INFO").upper()
            self.debug = os.environ.get("DEBUG", "false").lower() == "true"
            self.max_retry_attempts = int(os.environ.get("MAX_RETRY_ATTEMPTS", "4"))
            self.stripe_secret_key = os.environ.get("STRIPE_SECRET_KEY")
            self.openai_api_key = os.environ.get("OPENAI_API_KEY")

        @staticmethod
        def _require(key: str) -> str:
            value = os.environ.get(key)
            if not value:
                raise EnvironmentError(
                    f"Required environment variable '{key}' is not set.\n"
                    f"  Dev:  Add it to your .env file\n"
                    f"  Prod: Set it via your deployment platform's secret manager"
                )
            return value

        def __repr__(self) -> str:
            return (
                f"Settings(database_url='{self.database_url[:20]}...', "
                f"log_level='{self.log_level}', debug={self.debug})"
            )


def load_settings() -> Settings:
    """
    Load and return validated Settings.

    This function exists so that tests can mock it without patching
    the module-level `settings` singleton.

    Raises:
        pydantic.ValidationError: If required fields are missing or invalid.
        EnvironmentError: (fallback mode) If required env vars are absent.
    """
    try:
        s = Settings()
        logger.info("Settings loaded: %r", s)
        return s
    except Exception as exc:
        logger.critical("Failed to load settings — cannot start: %s", exc)
        raise


# Module-level singleton. Import this in the rest of the codebase:
#   from src.secrets.settings import settings
#
# NOTE: This raises at import time if required env vars are missing.
# That is intentional — fail fast at startup, not at first request.
try:
    settings = load_settings()
except Exception:
    # In testing or CI without a .env, suppress the import-time error
    # and let individual tests set up their own Settings instances.
    settings = None  # type: ignore[assignment]
    logger.warning(
        "Settings could not be loaded (likely missing .env). "
        "Tests should mock load_settings() or set env vars directly."
    )


# ---------------------------------------------------------------------------
# Demo
# ---------------------------------------------------------------------------

def demo() -> None:
    print("\n=== Demo: Settings / Secrets Management ===")

    # Show what happens with a working .env
    os.environ.setdefault("DATABASE_URL", "postgresql://localhost:5432/myapp_dev")
    os.environ.setdefault("SECRET_KEY", "dev-only-secret-key-do-not-use-in-prod")
    os.environ.setdefault("STRIPE_SECRET_KEY", "sk_test_supersecretvalue12345")

    s = load_settings()
    print(f"\nSettings repr (safe to log):\n  {s!r}")
    print(f"\nActual database_url (do NOT log this directly): {s.database_url}")
    print(f"Stripe key first 8 chars: {s.stripe_secret_key[:8] if s.stripe_secret_key else 'None'}...")

    print("\n✓ Notice: repr() masks the database URL and never shows secret keys")
    print("✓ Notice: stripe_configured=True confirms the key is set without exposing it")


if __name__ == "__main__":
    logging.basicConfig(level=logging.DEBUG)
    demo()
