"""
domain.py — Custom domain exceptions for this service.

Design rules:
  1. Every custom exception inherits from a base class so callers can
     catch the whole family with one clause if needed.
  2. Exceptions carry context as attributes, not just a string message.
  3. All exceptions are documented with: when they're raised, who should
     catch them, and whether they are retryable.
"""


class AppError(Exception):
    """Base class for all application-level exceptions."""


# ---------------------------------------------------------------------------
# External dependency errors
# ---------------------------------------------------------------------------

class ServiceUnavailableError(AppError):
    """
    Raised when an external service is temporarily unreachable.

    Retryable: YES — with exponential backoff.
    Who catches: API layer (returns 503), worker loop (retries then DLQ).
    """

    def __init__(self, service_name: str, reason: str = "") -> None:
        self.service_name = service_name
        self.reason = reason
        super().__init__(f"Service '{service_name}' unavailable: {reason}")


class RateLimitedError(AppError):
    """
    Raised when an upstream API returns HTTP 429.

    Retryable: YES — after retry_after seconds.
    Who catches: retry decorator (respects Retry-After header).
    """

    def __init__(self, service_name: str, retry_after: int = 60) -> None:
        self.service_name = service_name
        self.retry_after = retry_after
        super().__init__(
            f"Rate limited by '{service_name}'. Retry after {retry_after}s."
        )


class CircuitOpenError(AppError):
    """
    Raised by the circuit breaker when calls are being fast-failed.

    Retryable: NO — the circuit is open; caller should return a degraded
    response rather than queuing more retries.
    """

    def __init__(self, circuit_name: str) -> None:
        self.circuit_name = circuit_name
        super().__init__(f"Circuit '{circuit_name}' is OPEN — call rejected.")


# ---------------------------------------------------------------------------
# Data / validation errors
# ---------------------------------------------------------------------------

class ValidationError(AppError):
    """
    Raised when incoming data fails schema or business-rule validation.

    Retryable: NO — the data must be fixed before retrying.
    """

    def __init__(self, field: str, reason: str) -> None:
        self.field = field
        self.reason = reason
        super().__init__(f"Validation failed on '{field}': {reason}")


class ParseError(AppError):
    """
    Raised when a payload cannot be parsed (malformed JSON, XML, CSV).

    Retryable: NO — the upstream must send valid data.
    """

    def __init__(self, format_name: str, detail: str) -> None:
        self.format_name = format_name
        self.detail = detail
        super().__init__(f"Failed to parse {format_name}: {detail}")


# ---------------------------------------------------------------------------
# Configuration / secrets errors
# ---------------------------------------------------------------------------

class MissingConfigError(AppError):
    """
    Raised at startup when a required environment variable is absent.

    Retryable: NO — this is a deployment error, not a runtime one.
    The process should exit immediately (fail fast).
    """

    def __init__(self, variable_name: str) -> None:
        self.variable_name = variable_name
        super().__init__(
            f"Required environment variable '{variable_name}' is not set. "
            "Check .env (dev) or your deployment secrets (prod)."
        )
