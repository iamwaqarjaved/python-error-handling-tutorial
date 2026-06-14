"""
safe_logger.py — A logging wrapper that scrubs secrets and enforces level discipline.

Two problems this solves:
  1. A developer accidentally logs a secret (API key, token, password).
     The scrubbing filter catches known secret patterns before they reach
     any handler.
  2. DEBUG logs polluting production. The config function sets sensible
     defaults and silences noisy third-party loggers.

Run the demo:
    python -m src.logging.safe_logger
"""

import logging
import re
import sys
from typing import List, Optional


# ---------------------------------------------------------------------------
# Secret-scrubbing log filter
# ---------------------------------------------------------------------------

# Patterns that should NEVER appear in log output.
# Each pattern is replaced with its key name + <redacted>.
#
# Add new patterns here as new secret formats are introduced.
# The patterns are case-insensitive so "Password", "PASSWORD", etc. all match.

_SECRET_PATTERNS = [
    # Key=value pairs (e.g. api_key=sk-abc123, password=hunter2)
    (re.compile(r"(api[_\-]?key\s*[=:]\s*)\S+", re.IGNORECASE), r"\1<redacted>"),
    (re.compile(r"(secret\s*[=:]\s*)\S+", re.IGNORECASE), r"\1<redacted>"),
    (re.compile(r"(password\s*[=:]\s*)\S+", re.IGNORECASE), r"\1<redacted>"),
    (re.compile(r"(token\s*[=:]\s*)\S+", re.IGNORECASE), r"\1<redacted>"),
    (re.compile(r"(authorization\s*[=:]\s*)\S+", re.IGNORECASE), r"\1<redacted>"),

    # Bearer tokens in Authorization headers
    (re.compile(r"(Bearer\s+)\S+", re.IGNORECASE), r"\1<redacted>"),

    # OpenAI / Anthropic / common key prefixes
    (re.compile(r"\bsk-[A-Za-z0-9\-_]{10,}\b"), "<openai-key-redacted>"),
    (re.compile(r"\bsk-ant-[A-Za-z0-9\-_]{10,}\b"), "<anthropic-key-redacted>"),

    # AWS access key format
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "<aws-access-key-redacted>"),

    # Connection strings with embedded passwords
    (re.compile(r"(://[^:]+:)[^@]+(@)", re.IGNORECASE), r"\1<redacted>\2"),
]


class SecretScrubbingFilter(logging.Filter):
    """
    A logging.Filter that scrubs known secret patterns from log records.

    Attach to a handler or logger to prevent accidental secret leakage.

    Usage:
        handler = logging.StreamHandler()
        handler.addFilter(SecretScrubbingFilter())
    """

    def filter(self, record: logging.LogRecord) -> bool:
        # Format the message first (combines msg + args), then scrub.
        # This avoids mismatched format-string placeholders after scrubbing
        # changes the msg but leaves args untouched (e.g. "api_key=%s" → 
        # "api_key=<redacted>" leaving an extra positional arg).
        try:
            formatted = record.getMessage()  # Applies % formatting
            scrubbed = self._scrub(formatted)
            record.msg = scrubbed
            record.args = None  # Args already consumed in getMessage()
        except Exception:
            # If formatting fails, scrub msg and args independently
            record.msg = self._scrub(str(record.msg))
            if record.args:
                if isinstance(record.args, dict):
                    record.args = {
                        k: self._scrub(str(v)) if isinstance(v, str) else v
                        for k, v in record.args.items()
                    }
                elif isinstance(record.args, tuple):
                    record.args = tuple(
                        self._scrub(str(a)) if isinstance(a, str) else a
                        for a in record.args
                    )
        return True  # Always pass the record through (after scrubbing)

    @staticmethod
    def _scrub(text: str) -> str:
        for pattern, replacement in _SECRET_PATTERNS:
            text = pattern.sub(replacement, text)
        return text


# ---------------------------------------------------------------------------
# Logging configuration
# ---------------------------------------------------------------------------

def configure_logging(
    level: str = "INFO",
    format_string: Optional[str] = None,
    scrub_secrets: bool = True,
    quiet_loggers: Optional[List[str]] = None,
) -> None:
    """
    Configure the root logger with sensible defaults for a Python service.

    Call this ONCE at service startup (e.g., in main() or app factory).

    Args:
        level:          Root log level. Use "DEBUG" locally, "INFO" in prod.
                        Overridden by the LOG_LEVEL environment variable if set.
        format_string:  Log format. Defaults to timestamped level + name + message.
        scrub_secrets:  Attach SecretScrubbingFilter to the root handler.
        quiet_loggers:  Third-party loggers to silence (set to WARNING).
                        Defaults to a standard noisy set.

    Example:
        # In main.py / app.py / worker.py
        from src.logging.config import configure_logging
        configure_logging(level="INFO")
    """
    import os
    # Allow runtime override via environment variable
    level = os.environ.get("LOG_LEVEL", level).upper()

    if format_string is None:
        format_string = "%(asctime)s %(levelname)-8s %(name)s — %(message)s"

    # Remove any existing handlers to avoid duplicate logs when called multiple times
    root_logger = logging.getLogger()
    root_logger.handlers.clear()

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter(format_string))

    if scrub_secrets:
        handler.addFilter(SecretScrubbingFilter())

    root_logger.addHandler(handler)
    root_logger.setLevel(getattr(logging, level, logging.INFO))

    # Silence noisy third-party loggers
    noisy = quiet_loggers or [
        "urllib3",
        "botocore",
        "boto3",
        "s3transfer",
        "sqlalchemy.engine",
        "httpcore",
        "httpx",
        "asyncio",
        "PIL",
    ]
    for name in noisy:
        logging.getLogger(name).setLevel(logging.WARNING)

    logging.getLogger(__name__).info(
        "Logging configured: level=%s scrub_secrets=%s", level, scrub_secrets
    )


# ---------------------------------------------------------------------------
# Level-discipline guide (embedded as constants for use in linters/comments)
# ---------------------------------------------------------------------------

LEVEL_GUIDE = """
Log level discipline:

  DEBUG    → Step-by-step detail for active debugging only.
             DISABLED in production (LOG_LEVEL=INFO).
             Never log secrets or PII here — dev logs are often shared.

  INFO     → Normal lifecycle events. A healthy service produces a quiet,
             steady stream: started, job completed, record processed.
             If INFO is noisy, promote noise to DEBUG or drop it.

  WARNING  → Something unexpected happened but the service recovered.
             Investigate before it escalates. Examples:
               - Cache miss (falling back to DB)
               - External API slow (approaching timeout)
               - Retry attempt succeeded

  ERROR    → An operation FAILED and the system could not auto-recover.
             A human must investigate. Always include exc_info=True.
             Examples:
               - Failed to send email after N retries
               - DB write failed and transaction rolled back

  CRITICAL → Service cannot continue or is shutting down.
             Pages on-call immediately. Examples:
               - DB connection pool exhausted
               - Startup config validation failed
               - Unrecoverable data corruption detected
"""


# ---------------------------------------------------------------------------
# Demo
# ---------------------------------------------------------------------------

def demo_scrubbing() -> None:
    configure_logging(level="DEBUG", scrub_secrets=True)
    log = logging.getLogger("demo")

    print("\n=== Demo: Secret Scrubbing ===")
    print("These messages will have secrets replaced with <redacted>:\n")

    log.warning("Connecting with api_key=sk-abc123def456 to upstream")
    log.info("Bearer eyJhbGciOiJIUzI1NiJ9.payload.signature found in header")
    log.error("DB connection string: postgresql://admin:supersecret@db:5432/prod")
    log.warning("Stripe call: secret=sk-live-abcdefghijklmnop")

    print("\nThese are safe to log:\n")
    log.info("Payment processed", )
    log.info("User %s logged in", "user_id_1234")  # ID, not email or name
    log.debug("Request path=%s method=%s content_length=%d", "/api/v1/orders", "POST", 284)


def demo_levels() -> None:
    configure_logging(level="DEBUG")
    log = logging.getLogger("demo.levels")

    print("\n=== Demo: Log Levels ===")
    log.debug("Step-by-step detail — disabled in production")
    log.info("Service started — normal lifecycle event")
    log.warning("Cache miss for key=user:42 — falling back to DB")
    log.error("Failed to send email after 4 attempts", exc_info=False)
    log.critical("DB pool exhausted — shutting down")


if __name__ == "__main__":
    demo_scrubbing()
    demo_levels()
