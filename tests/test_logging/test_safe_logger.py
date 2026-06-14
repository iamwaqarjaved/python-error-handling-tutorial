"""
test_safe_logger.py — Tests for the secret-scrubbing log filter.

These tests verify that secrets are NEVER written to log output,
regardless of how they are passed to the logger.

Run:
    pytest tests/test_logging/test_safe_logger.py -v
"""

import logging

import pytest

from src.logging.safe_logger import SecretScrubbingFilter, configure_logging


# ---------------------------------------------------------------------------
# Fixture: logger with scrubbing filter attached to a test handler
# ---------------------------------------------------------------------------

@pytest.fixture
def scrubbing_logger(caplog):
    """Returns a logger with SecretScrubbingFilter installed."""
    logger = logging.getLogger("test.scrubbing")
    logger.handlers.clear()

    handler = logging.StreamHandler()
    handler.addFilter(SecretScrubbingFilter())
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    logger.propagate = False  # Don't double-log through root

    yield logger

    logger.handlers.clear()


def get_log_output(caplog) -> str:
    return " ".join(r.getMessage() for r in caplog.records)


# ---------------------------------------------------------------------------
# Key=value secret patterns
# ---------------------------------------------------------------------------

class TestSecretPatternScrubbing:

    def test_api_key_value_is_redacted(self, scrubbing_logger, caplog):
        with caplog.at_level(logging.DEBUG, logger="test.scrubbing"):
            scrubbing_logger.warning("Calling service with api_key=sk-abc123def456")
        output = get_log_output(caplog)
        assert "sk-abc123def456" not in output
        assert "<redacted>" in output

    def test_password_value_is_redacted(self, scrubbing_logger, caplog):
        with caplog.at_level(logging.DEBUG, logger="test.scrubbing"):
            scrubbing_logger.error("Auth failed: password=hunter2")
        output = get_log_output(caplog)
        assert "hunter2" not in output
        assert "<redacted>" in output

    def test_token_value_is_redacted(self, scrubbing_logger, caplog):
        with caplog.at_level(logging.DEBUG, logger="test.scrubbing"):
            scrubbing_logger.info("Using token=eyJhbGciOiJIUzI1NiJ9.payload.sig")
        output = get_log_output(caplog)
        assert "eyJhbGciOiJIUzI1NiJ9" not in output

    def test_bearer_token_is_redacted(self, scrubbing_logger, caplog):
        with caplog.at_level(logging.DEBUG, logger="test.scrubbing"):
            scrubbing_logger.debug("Header: Authorization Bearer eyJhbGciOiJSUzI1NiJ9.abc.def")
        output = get_log_output(caplog)
        assert "eyJhbGciOiJSUzI1NiJ9" not in output

    def test_openai_key_prefix_is_redacted(self, scrubbing_logger, caplog):
        with caplog.at_level(logging.DEBUG, logger="test.scrubbing"):
            scrubbing_logger.info("Connecting with key sk-abcdefghijklmnopqrstuvwxyz123")
        output = get_log_output(caplog)
        assert "sk-abcdefghijklmnopqrstuvwxyz123" not in output

    def test_anthropic_key_prefix_is_redacted(self, scrubbing_logger, caplog):
        with caplog.at_level(logging.DEBUG, logger="test.scrubbing"):
            scrubbing_logger.info("Using sk-ant-api03-longkeyvalue12345678")
        output = get_log_output(caplog)
        assert "longkeyvalue12345678" not in output

    def test_connection_string_password_is_redacted(self, scrubbing_logger, caplog):
        with caplog.at_level(logging.DEBUG, logger="test.scrubbing"):
            scrubbing_logger.error(
                "DB error: postgresql://admin:supersecretpassword@prod-db:5432/myapp"
            )
        output = get_log_output(caplog)
        assert "supersecretpassword" not in output

    def test_aws_access_key_is_redacted(self, scrubbing_logger, caplog):
        with caplog.at_level(logging.DEBUG, logger="test.scrubbing"):
            scrubbing_logger.warning("Using AKIAIOSFODNN7EXAMPLE for S3 access")
        output = get_log_output(caplog)
        assert "AKIAIOSFODNN7EXAMPLE" not in output


# ---------------------------------------------------------------------------
# Safe values are NOT scrubbed
# ---------------------------------------------------------------------------

class TestSafeValuesPassThrough:

    def test_user_id_not_scrubbed(self, scrubbing_logger, caplog):
        with caplog.at_level(logging.DEBUG, logger="test.scrubbing"):
            scrubbing_logger.info("Processing user_id=42")
        output = get_log_output(caplog)
        assert "user_id=42" in output

    def test_request_path_not_scrubbed(self, scrubbing_logger, caplog):
        with caplog.at_level(logging.DEBUG, logger="test.scrubbing"):
            scrubbing_logger.debug("Request path=/api/v1/orders method=POST")
        output = get_log_output(caplog)
        assert "/api/v1/orders" in output

    def test_status_code_not_scrubbed(self, scrubbing_logger, caplog):
        with caplog.at_level(logging.DEBUG, logger="test.scrubbing"):
            scrubbing_logger.info("Response status=200 duration_ms=42")
        output = get_log_output(caplog)
        assert "status=200" in output


# ---------------------------------------------------------------------------
# Scrubbing works on %-style format args
# ---------------------------------------------------------------------------

class TestArgScrubbing:

    def test_secret_in_positional_args_is_scrubbed(self, scrubbing_logger, caplog):
        secret = "sk-test-secretvalue1234567890"
        with caplog.at_level(logging.DEBUG, logger="test.scrubbing"):
            scrubbing_logger.warning("Using api_key=%s", secret)
        output = get_log_output(caplog)
        assert secret not in output

    def test_secret_in_dict_args_is_scrubbed(self, scrubbing_logger, caplog):
        with caplog.at_level(logging.DEBUG, logger="test.scrubbing"):
            scrubbing_logger.warning(
                "Config: %(api_key)s",
                {"api_key": "sk-supersecret12345678"},
            )
        output = get_log_output(caplog)
        assert "sk-supersecret12345678" not in output


# ---------------------------------------------------------------------------
# configure_logging function
# ---------------------------------------------------------------------------

class TestConfigureLogging:

    def test_configure_sets_root_level(self):
        configure_logging(level="WARNING")
        assert logging.getLogger().level == logging.WARNING
        configure_logging(level="INFO")  # reset

    def test_configure_accepts_lowercase_level(self):
        configure_logging(level="debug")
        assert logging.getLogger().level == logging.DEBUG
        configure_logging(level="INFO")  # reset

    def test_configure_installs_scrubbing_filter(self, caplog):
        configure_logging(level="DEBUG", scrub_secrets=True)
        root_logger = logging.getLogger()
        filters = [f for h in root_logger.handlers for f in h.filters]
        assert any(isinstance(f, SecretScrubbingFilter) for f in filters)
