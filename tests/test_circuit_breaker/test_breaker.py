"""
test_breaker.py — Failure injection tests for the circuit breaker.

Every state transition must be covered:
  CLOSED → OPEN        (failure threshold exceeded)
  OPEN   → rejects     (calls fast-failed without calling dependency)
  OPEN   → HALF-OPEN   (recovery timeout elapsed)
  HALF-OPEN → CLOSED   (probe succeeds)
  HALF-OPEN → OPEN     (probe fails, resets timeout)

Run:
    pytest tests/test_circuit_breaker/test_breaker.py -v
"""

import time
from unittest.mock import MagicMock

import pytest

from src.circuit_breaker.breaker import CircuitBreaker, CircuitState
from src.exceptions.domain import CircuitOpenError


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def cb():
    """A fresh circuit breaker with low threshold for fast tests."""
    return CircuitBreaker(
        name="test-service",
        failure_threshold=3,
        recovery_timeout=0.2,  # Short for test speed
    )


@pytest.fixture
def open_cb(cb):
    """A circuit breaker that has already been opened."""
    failing = MagicMock(side_effect=ConnectionError("down"))
    for _ in range(cb.failure_threshold):
        with pytest.raises(ConnectionError):
            cb.call(failing)
    assert cb.state == CircuitState.OPEN
    return cb


# ---------------------------------------------------------------------------
# CLOSED state
# ---------------------------------------------------------------------------

class TestClosedState:

    def test_initial_state_is_closed(self, cb):
        assert cb.state == CircuitState.CLOSED

    def test_successful_call_returns_result(self, cb):
        fn = MagicMock(return_value={"ok": True})
        result = cb.call(fn)
        assert result == {"ok": True}

    def test_failure_increments_count(self, cb):
        fn = MagicMock(side_effect=ConnectionError("err"))
        with pytest.raises(ConnectionError):
            cb.call(fn)
        assert cb.failure_count == 1

    def test_state_remains_closed_below_threshold(self, cb):
        fn = MagicMock(side_effect=ConnectionError("err"))
        for _ in range(cb.failure_threshold - 1):
            with pytest.raises(ConnectionError):
                cb.call(fn)
        assert cb.state == CircuitState.CLOSED

    def test_success_resets_failure_count(self, cb):
        failing = MagicMock(side_effect=ConnectionError("err"))
        succeeding = MagicMock(return_value="ok")

        # Accumulate some failures (but not enough to open)
        for _ in range(cb.failure_threshold - 1):
            with pytest.raises(ConnectionError):
                cb.call(failing)

        # One success resets the counter
        cb.call(succeeding)
        assert cb.failure_count == 0
        assert cb.state == CircuitState.CLOSED


# ---------------------------------------------------------------------------
# CLOSED → OPEN transition
# ---------------------------------------------------------------------------

class TestCircuitOpens:

    def test_circuit_opens_at_failure_threshold(self, cb):
        failing = MagicMock(side_effect=ConnectionError("down"))
        for _ in range(cb.failure_threshold):
            with pytest.raises(ConnectionError):
                cb.call(failing)
        assert cb.state == CircuitState.OPEN

    def test_circuit_opens_after_exactly_threshold_failures(self, cb, caplog):
        import logging
        failing = MagicMock(side_effect=ConnectionError("down"))
        with caplog.at_level(logging.ERROR):
            for _ in range(cb.failure_threshold):
                with pytest.raises(ConnectionError):
                    cb.call(failing)
        error_msgs = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
        assert any("OPEN" in m for m in error_msgs), "Expected OPEN log at ERROR level"


# ---------------------------------------------------------------------------
# OPEN state — fast fail
# ---------------------------------------------------------------------------

class TestOpenState:

    def test_open_circuit_raises_circuit_open_error(self, open_cb):
        fn = MagicMock(return_value="should not be called")
        with pytest.raises(CircuitOpenError):
            open_cb.call(fn)

    def test_open_circuit_does_not_call_dependency(self, open_cb):
        """The underlying function must not be called when circuit is open."""
        fn = MagicMock(return_value="ok")
        with pytest.raises(CircuitOpenError):
            open_cb.call(fn)
        fn.assert_not_called()

    def test_circuit_open_error_contains_circuit_name(self, open_cb):
        fn = MagicMock()
        with pytest.raises(CircuitOpenError) as exc_info:
            open_cb.call(fn)
        assert "test-service" in str(exc_info.value)


# ---------------------------------------------------------------------------
# OPEN → HALF-OPEN transition
# ---------------------------------------------------------------------------

class TestHalfOpenTransition:

    def test_state_becomes_half_open_after_timeout(self, open_cb):
        time.sleep(open_cb.recovery_timeout + 0.05)
        assert open_cb.state == CircuitState.HALF_OPEN

    def test_state_stays_open_before_timeout(self, open_cb):
        # Do NOT sleep — timeout has not elapsed
        assert open_cb.state == CircuitState.OPEN


# ---------------------------------------------------------------------------
# HALF-OPEN state — probe
# ---------------------------------------------------------------------------

class TestHalfOpenState:

    def test_successful_probe_closes_circuit(self, open_cb):
        time.sleep(open_cb.recovery_timeout + 0.05)
        assert open_cb.state == CircuitState.HALF_OPEN

        fn = MagicMock(return_value={"status": "ok"})
        result = open_cb.call(fn)

        assert result == {"status": "ok"}
        assert open_cb.state == CircuitState.CLOSED
        assert open_cb.failure_count == 0

    def test_failed_probe_reopens_circuit(self, open_cb):
        time.sleep(open_cb.recovery_timeout + 0.05)
        assert open_cb.state == CircuitState.HALF_OPEN

        failing = MagicMock(side_effect=ConnectionError("still down"))
        with pytest.raises(ConnectionError):
            open_cb.call(failing)

        assert open_cb.state == CircuitState.OPEN

    def test_only_one_probe_allowed_in_half_open(self, open_cb):
        """While a probe is in-flight, subsequent calls should be rejected."""
        # This is a single-threaded approximation of the concept.
        # In a real concurrent test, you'd use threading.
        time.sleep(open_cb.recovery_timeout + 0.05)
        assert open_cb.state == CircuitState.HALF_OPEN

        # Probe fails → back to OPEN
        failing = MagicMock(side_effect=ConnectionError("still down"))
        with pytest.raises(ConnectionError):
            open_cb.call(failing)

        # Next call is rejected without hitting dependency
        fn = MagicMock(return_value="ok")
        with pytest.raises(CircuitOpenError):
            open_cb.call(fn)
        fn.assert_not_called()


# ---------------------------------------------------------------------------
# Manual reset
# ---------------------------------------------------------------------------

class TestManualReset:

    def test_reset_closes_open_circuit(self, open_cb):
        assert open_cb.state == CircuitState.OPEN
        open_cb.reset()
        assert open_cb.state == CircuitState.CLOSED
        assert open_cb.failure_count == 0

    def test_calls_succeed_after_reset(self, open_cb):
        open_cb.reset()
        fn = MagicMock(return_value="ok")
        result = open_cb.call(fn)
        assert result == "ok"


# ---------------------------------------------------------------------------
# Repr
# ---------------------------------------------------------------------------

class TestRepr:

    def test_repr_shows_state_and_counts(self, cb):
        r = repr(cb)
        assert "test-service" in r
        assert "closed" in r
