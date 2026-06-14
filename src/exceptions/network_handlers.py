"""
network_handlers.py — HTTP exception patterns.

Demonstrates the full exception hierarchy for requests-based HTTP calls,
including timeout handling, status-code-based routing, and rate-limit
awareness.

Every function here has a matching test in
tests/test_exceptions/test_network_handlers.py.
"""

import logging
import time
from typing import Any, Optional
from urllib.parse import urljoin

import requests
from requests.exceptions import (
    ConnectionError,
    HTTPError,
    RequestException,
    Timeout,
    TooManyRedirects,
)

from src.exceptions.domain import RateLimitedError, ServiceUnavailableError

logger = logging.getLogger(__name__)

# Timeout tuple: (connect_timeout_seconds, read_timeout_seconds)
# Connect timeout: how long to wait for the TCP handshake.
# Read timeout:    how long to wait for the server to send a response.
# NEVER omit this — a missing timeout means the call can hang forever.
DEFAULT_TIMEOUT = (3.05, 30)


# ---------------------------------------------------------------------------
# Pattern 1: Basic GET with full exception hierarchy
# ---------------------------------------------------------------------------

def fetch_resource(url: str, timeout: tuple = DEFAULT_TIMEOUT) -> dict:
    """
    Fetch a JSON resource via GET.

    Exception routing:
      Timeout          → retryable; WARNING log
      ConnectionError  → retryable; WARNING log
      TooManyRedirects → not retryable; ERROR log
      HTTPError 429    → retryable; raises RateLimitedError
      HTTPError 4xx    → not retryable; ERROR log; re-raises
      HTTPError 5xx    → retryable; WARNING log; re-raises
      RequestException → catch-all; ERROR log

    Args:
        url:     Full URL to fetch.
        timeout: (connect_timeout, read_timeout) tuple in seconds.

    Returns:
        Parsed JSON dict from the response body.

    Raises:
        Timeout:              On connect or read timeout.
        ConnectionError:      On DNS failure or refused connection.
        RateLimitedError:     On HTTP 429.
        HTTPError:            On 4xx/5xx responses.
        TooManyRedirects:     On redirect loops.
        RequestException:     On any other requests failure.
    """
    try:
        response = requests.get(url, timeout=timeout)
        response.raise_for_status()
        return response.json()

    except Timeout:
        logger.warning("Request timed out: %s", url)
        raise

    except ConnectionError:
        logger.warning("Connection failed: %s", url)
        raise

    except TooManyRedirects:
        logger.error("Redirect loop detected: %s", url)
        raise

    except HTTPError as exc:
        status = exc.response.status_code

        if status == 429:
            retry_after = int(exc.response.headers.get("Retry-After", 60))
            logger.warning(
                "Rate limited by %s; retry after %ds", url, retry_after
            )
            raise RateLimitedError(service_name=url, retry_after=retry_after) from exc

        elif 400 <= status < 500:
            # Client errors: the request is wrong, not the server
            logger.error("Client error %d from %s — not retrying", status, url)
            raise  # Re-raise the original HTTPError

        elif 500 <= status < 600:
            # Server errors: the server is struggling, retry is appropriate
            logger.warning("Server error %d from %s — should retry", status, url)
            raise

        else:
            logger.error("Unexpected HTTP status %d from %s", status, url)
            raise

    except RequestException as exc:
        logger.error("Unexpected requests error for %s: %s", url, exc)
        raise


# ---------------------------------------------------------------------------
# Pattern 2: POST with idempotency key (safe to retry)
# ---------------------------------------------------------------------------

def create_order(
    base_url: str,
    payload: dict,
    idempotency_key: str,
    timeout: tuple = DEFAULT_TIMEOUT,
) -> dict:
    """
    POST to create an order with an idempotency key.

    Idempotency keys make non-idempotent POSTs safe to retry — if the
    same key is sent twice, the server returns the original response
    rather than creating a duplicate record.

    Args:
        base_url:         Base URL of the service (e.g. "https://api.example.com").
        payload:          Order data dict — must not contain secrets.
        idempotency_key:  Unique per-attempt key (e.g. UUID4 generated once
                          before the retry loop, reused across retries).
        timeout:          (connect, read) timeout tuple.

    Returns:
        Created order dict from the API response.
    """
    url = urljoin(base_url, "/orders")
    headers = {
        "Content-Type": "application/json",
        "Idempotency-Key": idempotency_key,
    }
    # Log the idempotency key (safe to log — not a secret) but NOT the full payload
    # (may contain PII or financial data)
    logger.info(
        "Creating order",
        # structlog-style — works with structlog or as a fallback dict
    )
    logger.debug("POST %s idempotency_key=%s", url, idempotency_key)

    try:
        response = requests.post(url, json=payload, headers=headers, timeout=timeout)
        response.raise_for_status()
        return response.json()

    except (Timeout, ConnectionError) as exc:
        # Safe to retry — idempotency key prevents duplicate orders
        logger.warning("Order creation request failed (will retry): %s", exc)
        raise

    except HTTPError as exc:
        status = exc.response.status_code
        if 400 <= status < 500:
            logger.error(
                "Order payload rejected by server (HTTP %d): idempotency_key=%s",
                status, idempotency_key
            )
            raise
        logger.warning("Server error %d creating order — will retry", status)
        raise


# ---------------------------------------------------------------------------
# Pattern 3: Checking whether an error is retryable (utility)
# ---------------------------------------------------------------------------

def is_retryable_http_error(exc: Exception) -> bool:
    """
    Return True if the exception represents a transient failure that
    warrants a retry.

    Use this in custom retry logic or when integrating with tenacity's
    `retry_if_exception` predicate.

    Examples:
        >>> is_retryable_http_error(requests.exceptions.Timeout())
        True
        >>> resp = requests.Response(); resp.status_code = 404
        >>> is_retryable_http_error(requests.exceptions.HTTPError(response=resp))
        False
    """
    if isinstance(exc, (Timeout, ConnectionError)):
        return True
    if isinstance(exc, HTTPError):
        status = exc.response.status_code if exc.response is not None else 0
        return status == 429 or status >= 500
    return False


# ---------------------------------------------------------------------------
# Demo
# ---------------------------------------------------------------------------

def demo_timeout() -> None:
    """Demo: what happens when a request times out (uses httpbin)."""
    print("\n=== Demo: Timeout ===")
    try:
        # httpbin /delay/5 waits 5 seconds; our read timeout is 2s
        fetch_resource("https://httpbin.org/delay/5", timeout=(3.05, 2))
    except Timeout:
        print("✓ Caught Timeout as expected — caller can retry with backoff")


def demo_404() -> None:
    """Demo: 404 is not retryable."""
    print("\n=== Demo: 404 Not Retryable ===")
    try:
        fetch_resource("https://httpbin.org/status/404")
    except HTTPError as exc:
        retryable = is_retryable_http_error(exc)
        print(f"✓ Caught HTTPError 404. is_retryable={retryable}")


def demo_500() -> None:
    """Demo: 500 is retryable."""
    print("\n=== Demo: 500 Retryable ===")
    try:
        fetch_resource("https://httpbin.org/status/500")
    except HTTPError as exc:
        retryable = is_retryable_http_error(exc)
        print(f"✓ Caught HTTPError 500. is_retryable={retryable}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.DEBUG)
    demo_timeout()
    demo_404()
    demo_500()
