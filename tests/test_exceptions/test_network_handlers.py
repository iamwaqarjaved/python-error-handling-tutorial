"""
test_network_handlers.py — Failure injection tests for HTTP exception patterns.

Every test here exercises an error-handling branch in network_handlers.py.
The pattern: mock the dependency, inject the failure, assert the right
exception propagates AND the right log message is emitted.

Run:
    pytest tests/test_exceptions/test_network_handlers.py -v
"""

import logging
from unittest.mock import MagicMock, patch

import pytest
import requests

from src.exceptions.domain import RateLimitedError
from src.exceptions.network_handlers import fetch_resource, is_retryable_http_error


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_http_error(status_code: int, headers: dict = None) -> requests.exceptions.HTTPError:
    """Build a realistic HTTPError with a response attached."""
    response = MagicMock(spec=requests.Response)
    response.status_code = status_code
    response.headers = headers or {}
    exc = requests.exceptions.HTTPError(response=response)
    exc.response = response
    return exc


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------

class TestFetchResourceSuccess:
    def test_returns_parsed_json(self, requests_mock):
        requests_mock.get(
            "https://api.example.com/users/1",
            json={"id": 1, "name": "Test User"},
        )
        result = fetch_resource("https://api.example.com/users/1")
        assert result == {"id": 1, "name": "Test User"}


# ---------------------------------------------------------------------------
# Transient failures (retryable)
# ---------------------------------------------------------------------------

class TestTransientFailures:

    def test_timeout_is_raised(self, caplog):
        """Timeout must propagate and be logged at WARNING."""
        with patch("requests.get", side_effect=requests.exceptions.Timeout("timed out")):
            with pytest.raises(requests.exceptions.Timeout):
                fetch_resource("https://api.example.com/data")

        warning_messages = [r.message for r in caplog.records if r.levelno == logging.WARNING]
        assert any("timed out" in m for m in warning_messages)

    def test_connection_error_is_raised(self, caplog):
        """ConnectionError must propagate and be logged at WARNING."""
        with patch("requests.get", side_effect=requests.exceptions.ConnectionError("refused")):
            with pytest.raises(requests.exceptions.ConnectionError):
                fetch_resource("https://api.example.com/data")

        assert any(r.levelno == logging.WARNING for r in caplog.records)

    def test_http_500_is_raised_at_warning(self, caplog):
        """HTTP 500 is retryable — logged at WARNING, not ERROR."""
        exc = _make_http_error(500)
        with patch("requests.get") as mock_get:
            mock_get.return_value.raise_for_status.side_effect = exc
            with pytest.raises(requests.exceptions.HTTPError):
                fetch_resource("https://api.example.com/data")

        warning_messages = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert warning_messages, "Expected a WARNING log for HTTP 500"

    def test_http_503_is_retryable(self):
        exc = _make_http_error(503)
        assert is_retryable_http_error(exc) is True

    def test_http_429_raises_rate_limited_error(self, caplog):
        """HTTP 429 must raise RateLimitedError with retry_after populated."""
        exc = _make_http_error(429, headers={"Retry-After": "45"})
        with patch("requests.get") as mock_get:
            mock_get.return_value.raise_for_status.side_effect = exc
            with pytest.raises(RateLimitedError) as exc_info:
                fetch_resource("https://api.example.com/data")

        assert exc_info.value.retry_after == 45

    def test_http_429_defaults_retry_after_to_60(self):
        """If Retry-After header is absent, retry_after defaults to 60."""
        exc = _make_http_error(429, headers={})  # No Retry-After header
        with patch("requests.get") as mock_get:
            mock_get.return_value.raise_for_status.side_effect = exc
            with pytest.raises(RateLimitedError) as exc_info:
                fetch_resource("https://api.example.com/data")

        assert exc_info.value.retry_after == 60


# ---------------------------------------------------------------------------
# Permanent failures (NOT retryable)
# ---------------------------------------------------------------------------

class TestPermanentFailures:

    def test_http_404_is_not_retryable(self):
        exc = _make_http_error(404)
        assert is_retryable_http_error(exc) is False

    def test_http_400_is_not_retryable(self):
        assert is_retryable_http_error(_make_http_error(400)) is False

    def test_http_401_is_not_retryable(self):
        assert is_retryable_http_error(_make_http_error(401)) is False

    def test_http_404_logged_at_error(self, caplog):
        """Client errors (4xx) must be logged at ERROR, not WARNING."""
        exc = _make_http_error(404)
        with patch("requests.get") as mock_get:
            mock_get.return_value.raise_for_status.side_effect = exc
            with pytest.raises(requests.exceptions.HTTPError):
                fetch_resource("https://api.example.com/data")

        error_records = [r for r in caplog.records if r.levelno == logging.ERROR]
        assert error_records, "Expected an ERROR log for HTTP 404"

    def test_too_many_redirects_is_not_retryable(self, caplog):
        """Redirect loops are configuration errors — not retryable."""
        with patch(
            "requests.get",
            side_effect=requests.exceptions.TooManyRedirects,
        ):
            with pytest.raises(requests.exceptions.TooManyRedirects):
                fetch_resource("https://api.example.com/data")

        error_records = [r for r in caplog.records if r.levelno == logging.ERROR]
        assert error_records


# ---------------------------------------------------------------------------
# Security: verify no secrets appear in logs
# ---------------------------------------------------------------------------

class TestNoSecretsInLogs:

    def test_api_key_not_logged_on_timeout(self, caplog, monkeypatch):
        """Simulate a request that carries an API key — confirm it never appears in logs."""
        fake_api_key = "sk-test-supersecretkey12345"
        monkeypatch.setenv("OPENAI_API_KEY", fake_api_key)

        with patch("requests.get", side_effect=requests.exceptions.Timeout):
            with pytest.raises(requests.exceptions.Timeout):
                # The key is in the env — make sure it doesn't leak into logs
                fetch_resource("https://api.openai.com/v1/models")

        all_log_text = " ".join(r.getMessage() for r in caplog.records)
        assert fake_api_key not in all_log_text, (
            "API key appeared in log output — check log statements in network_handlers.py"
        )
