"""
test_backoff.py — Failure injection tests for the retry/backoff decorator.

Key things to verify:
  1. Retries happen the right number of times (not more, not fewer).
  2. Non-retryable exceptions propagate immediately without retrying.
  3. The delay sequence is correct (exponential growth, capped at max_delay).
  4. Jitter randomises the sleep without exceeding the computed delay.
  5. Success on a middle attempt stops the retry loop.

Run:
    pytest tests/test_retry/test_backoff.py -v
"""

import time
from unittest.mock import MagicMock, call, patch

import pytest

from src.retry.backoff import compute_delay, retry_with_backoff


# ---------------------------------------------------------------------------
# Helper: a callable that fails N times then succeeds
# ---------------------------------------------------------------------------

class _FlakyCallable:
    def __init__(self, fail_times: int, fail_with: Exception = None):
        self.fail_times = fail_times
        self.fail_with = fail_with or ConnectionError("simulated failure")
        self.call_count = 0

    def __call__(self, *args, **kwargs):
        self.call_count += 1
        if self.call_count <= self.fail_times:
            raise self.fail_with
        return {"attempt": self.call_count}


# ---------------------------------------------------------------------------
# Basic retry behaviour
# ---------------------------------------------------------------------------

class TestRetryCount:

    def test_success_on_first_try_makes_one_call(self):
        fn = _FlakyCallable(fail_times=0)
        decorated = retry_with_backoff(
            retryable_exceptions=(ConnectionError,),
            max_attempts=4,
            base_delay=0,
        )(fn)
        result = decorated()
        assert fn.call_count == 1
        assert result == {"attempt": 1}

    def test_retries_until_success(self):
        fn = _FlakyCallable(fail_times=2)
        with patch("time.sleep"):
            decorated = retry_with_backoff(
                retryable_exceptions=(ConnectionError,),
                max_attempts=4,
                base_delay=0.01,
                jitter=False,
            )(fn)
            result = decorated()
        assert fn.call_count == 3  # 2 failures + 1 success
        assert result == {"attempt": 3}

    def test_raises_after_max_attempts(self):
        fn = _FlakyCallable(fail_times=10)  # Never succeeds within 4 attempts
        with patch("time.sleep"):
            decorated = retry_with_backoff(
                retryable_exceptions=(ConnectionError,),
                max_attempts=4,
                base_delay=0.01,
                jitter=False,
            )(fn)
            with pytest.raises(ConnectionError):
                decorated()
        assert fn.call_count == 4

    def test_max_attempts_1_means_no_retries(self):
        fn = _FlakyCallable(fail_times=1)
        decorated = retry_with_backoff(
            retryable_exceptions=(ConnectionError,),
            max_attempts=1,
        )(fn)
        with pytest.raises(ConnectionError):
            decorated()
        assert fn.call_count == 1


# ---------------------------------------------------------------------------
# Exception routing: only retry the right exceptions
# ---------------------------------------------------------------------------

class TestExceptionRouting:

    def test_non_retryable_exception_propagates_immediately(self):
        """ValueError is not in retryable_exceptions — must not retry."""
        call_count = 0

        def fn():
            nonlocal call_count
            call_count += 1
            raise ValueError("bad input — do not retry")

        decorated = retry_with_backoff(
            retryable_exceptions=(ConnectionError,),
            max_attempts=4,
        )(fn)
        with pytest.raises(ValueError):
            decorated()
        assert call_count == 1, "Non-retryable exception triggered a retry"

    def test_retryable_exception_triggers_retry(self):
        fn = _FlakyCallable(fail_times=1)
        with patch("time.sleep"):
            decorated = retry_with_backoff(
                retryable_exceptions=(ConnectionError,),
                max_attempts=3,
                base_delay=0.01,
                jitter=False,
            )(fn)
            result = decorated()
        assert fn.call_count == 2

    def test_multiple_retryable_exception_types(self):
        """Both TimeoutError and ConnectionError should trigger retries."""
        call_count = 0
        errors = [TimeoutError("timeout"), ConnectionError("refused")]

        def fn():
            nonlocal call_count
            if call_count < len(errors):
                exc = errors[call_count]
                call_count += 1
                raise exc
            call_count += 1
            return "ok"

        with patch("time.sleep"):
            decorated = retry_with_backoff(
                retryable_exceptions=(TimeoutError, ConnectionError),
                max_attempts=5,
                base_delay=0.01,
                jitter=False,
            )(fn)
            result = decorated()

        assert result == "ok"
        assert call_count == 3  # 2 failures + 1 success


# ---------------------------------------------------------------------------
# Delay computation
# ---------------------------------------------------------------------------

class TestDelayComputation:

    def test_delay_doubles_each_attempt(self):
        assert compute_delay(1, base_delay=1.0, backoff_factor=2.0) == 1.0
        assert compute_delay(2, base_delay=1.0, backoff_factor=2.0) == 2.0
        assert compute_delay(3, base_delay=1.0, backoff_factor=2.0) == 4.0
        assert compute_delay(4, base_delay=1.0, backoff_factor=2.0) == 8.0

    def test_delay_capped_at_max_delay(self):
        # After several doublings, delay should never exceed max_delay
        assert compute_delay(10, base_delay=1.0, max_delay=30.0) == 30.0
        assert compute_delay(20, base_delay=1.0, max_delay=30.0) == 30.0

    def test_sleep_is_called_with_correct_delay_no_jitter(self):
        """Verify time.sleep is called with the computed delay (jitter=False)."""
        fn = _FlakyCallable(fail_times=2)
        sleep_calls = []

        def mock_sleep(seconds):
            sleep_calls.append(seconds)

        with patch("time.sleep", side_effect=mock_sleep):
            decorated = retry_with_backoff(
                retryable_exceptions=(ConnectionError,),
                max_attempts=4,
                base_delay=1.0,
                backoff_factor=2.0,
                max_delay=60.0,
                jitter=False,
            )(fn)
            decorated()

        # After attempt 1: sleep 1.0s (base_delay * 2^0)
        # After attempt 2: sleep 2.0s (base_delay * 2^1)
        assert sleep_calls == [1.0, 2.0]

    def test_sleep_with_jitter_does_not_exceed_computed_delay(self):
        """Sleep time with jitter must be in [0, computed_delay]."""
        fn = _FlakyCallable(fail_times=99)  # Always fails — drives all retry slots
        sleep_calls = []

        def mock_sleep(seconds):
            sleep_calls.append(seconds)

        with patch("time.sleep", side_effect=mock_sleep):
            decorated = retry_with_backoff(
                retryable_exceptions=(ConnectionError,),
                max_attempts=4,
                base_delay=4.0,
                backoff_factor=2.0,
                max_delay=60.0,
                jitter=True,
            )(fn)
            with pytest.raises(ConnectionError):
                decorated()

        # 3 sleeps: after attempt 1, 2, and 3 (attempt 4 raises without sleep)
        assert len(sleep_calls) == 3
        computed = [compute_delay(i + 1, base_delay=4.0) for i in range(3)]
        for actual_sleep, computed_delay in zip(sleep_calls, computed):
            assert 0.0 <= actual_sleep <= computed_delay, (
                f"Jitter sleep {actual_sleep:.3f}s exceeded computed delay {computed_delay:.1f}s"
            )


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

class TestRetryLogging:

    def test_warning_logged_on_each_retry(self, caplog):
        import logging
        fn = _FlakyCallable(fail_times=2)
        with patch("time.sleep"):
            decorated = retry_with_backoff(
                retryable_exceptions=(ConnectionError,),
                max_attempts=4,
                base_delay=0.01,
                jitter=False,
            )(fn)
            with caplog.at_level(logging.WARNING):
                decorated()

        warning_records = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warning_records) == 2, (
            f"Expected 2 retry WARNING logs, got {len(warning_records)}"
        )

    def test_error_logged_on_final_failure(self, caplog):
        import logging
        fn = _FlakyCallable(fail_times=10)
        with patch("time.sleep"):
            decorated = retry_with_backoff(
                retryable_exceptions=(ConnectionError,),
                max_attempts=3,
                base_delay=0.01,
                jitter=False,
            )(fn)
            with caplog.at_level(logging.ERROR):
                with pytest.raises(ConnectionError):
                    decorated()

        error_records = [r for r in caplog.records if r.levelno == logging.ERROR]
        assert error_records, "Expected an ERROR log on final retry failure"

    def test_no_log_on_first_try_success(self, caplog):
        import logging
        fn = _FlakyCallable(fail_times=0)
        decorated = retry_with_backoff(
            retryable_exceptions=(ConnectionError,),
            max_attempts=4,
        )(fn)
        with caplog.at_level(logging.DEBUG):
            decorated()

        retry_logs = [r for r in caplog.records if "Retrying" in r.getMessage()]
        assert not retry_logs, "No retry log expected on first-try success"
