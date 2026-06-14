"""
breaker.py — Thread-safe circuit breaker.

The circuit breaker prevents a service from hammering a dependency that
is known to be failing, buying it time to recover and protecting the
caller from accumulating latency.

States:
  CLOSED    → Normal operation. Requests pass through. Failures counted.
  OPEN      → All calls rejected immediately (fail fast). No network calls made.
  HALF-OPEN → One probe request allowed. Success → CLOSED. Failure → OPEN.

                  ┌─────────────────────────────────────────────┐
                  │                                             │
              failure_threshold                          success (probe)
              exceeded                                         │
                  │                                             │
           ┌──────▼──────┐  recovery_timeout elapsed  ┌────────┴────────┐
           │    OPEN     │ ─────────────────────────► │   HALF-OPEN     │
           └─────────────┘                            └─────────────────┘
                                                              │
                                                         failure (probe)
                                                              │
                                                    ┌─────────▼──────────┐
                  ┌──────────────┐                  │        OPEN        │
                  │   CLOSED     │◄─────────────────│                    │
                  └──────────────┘  circuit closed  └────────────────────┘

Run the demo:
    python -m src.circuit_breaker.breaker
"""

import logging
import threading
import time
from enum import Enum
from typing import Any, Callable, Optional

from src.exceptions.domain import CircuitOpenError

logger = logging.getLogger(__name__)


class CircuitState(Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreaker:
    """
    Thread-safe circuit breaker for wrapping calls to external dependencies.

    Args:
        name:               Human-readable name (used in logs and errors).
        failure_threshold:  Number of consecutive failures before opening.
        recovery_timeout:   Seconds in OPEN state before probing (HALF-OPEN).
        expected_exception: Exception type(s) that count as failures.
                            Defaults to Exception (catches everything).

    Usage:
        cb = CircuitBreaker(name="payment-gateway", failure_threshold=5)

        try:
            result = cb.call(payment_client.charge, payload)
        except CircuitOpenError:
            # Circuit is open — return cached/default response
            result = {"status": "pending", "note": "payment-gateway unavailable"}
        except PaymentError:
            # Real payment error — handle normally
            raise
    """

    def __init__(
        self,
        name: str,
        failure_threshold: int = 5,
        recovery_timeout: float = 60.0,
        expected_exception: type = Exception,
    ) -> None:
        self.name = name
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self.expected_exception = expected_exception

        self._state = CircuitState.CLOSED
        self._failure_count = 0
        self._last_failure_time: Optional[float] = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    @property
    def state(self) -> CircuitState:
        """
        Return the current state, transitioning OPEN → HALF-OPEN if the
        recovery timeout has elapsed.
        """
        with self._lock:
            if (
                self._state == CircuitState.OPEN
                and self._last_failure_time is not None
                and time.monotonic() - self._last_failure_time >= self.recovery_timeout
            ):
                self._state = CircuitState.HALF_OPEN
                logger.info(
                    "Circuit '%s' → HALF-OPEN (recovery timeout elapsed, probing)",
                    self.name,
                )
            return self._state

    def call(self, func: Callable, *args: Any, **kwargs: Any) -> Any:
        """
        Call `func(*args, **kwargs)` through the circuit breaker.

        Args:
            func:     The function to call (e.g. an HTTP client method).
            *args:    Positional arguments forwarded to func.
            **kwargs: Keyword arguments forwarded to func.

        Returns:
            Whatever func returns on success.

        Raises:
            CircuitOpenError: If the circuit is OPEN and the call is rejected.
            Exception:        Whatever func raises (after recording the failure).
        """
        current_state = self.state

        if current_state == CircuitState.OPEN:
            raise CircuitOpenError(self.name)

        # CLOSED or HALF-OPEN: attempt the call
        try:
            result = func(*args, **kwargs)
            self._on_success()
            return result
        except self.expected_exception as exc:
            self._on_failure()
            raise

    def reset(self) -> None:
        """Manually close the circuit (useful in tests and admin tooling)."""
        with self._lock:
            self._state = CircuitState.CLOSED
            self._failure_count = 0
            self._last_failure_time = None
        logger.info("Circuit '%s' manually reset to CLOSED", self.name)

    @property
    def failure_count(self) -> int:
        with self._lock:
            return self._failure_count

    # ------------------------------------------------------------------
    # Internal state transitions
    # ------------------------------------------------------------------

    def _on_success(self) -> None:
        with self._lock:
            if self._state == CircuitState.HALF_OPEN:
                logger.info(
                    "Circuit '%s' → CLOSED (probe succeeded after %d failures)",
                    self.name, self._failure_count,
                )
            self._state = CircuitState.CLOSED
            self._failure_count = 0
            self._last_failure_time = None

    def _on_failure(self) -> None:
        with self._lock:
            self._failure_count += 1
            self._last_failure_time = time.monotonic()

            if (
                self._failure_count >= self.failure_threshold
                or self._state == CircuitState.HALF_OPEN
            ):
                previous_state = self._state
                self._state = CircuitState.OPEN
                if previous_state != CircuitState.OPEN:
                    logger.error(
                        "Circuit '%s' → OPEN after %d failure(s). "
                        "Calls will be rejected for %.0fs.",
                        self.name,
                        self._failure_count,
                        self.recovery_timeout,
                    )
            else:
                logger.warning(
                    "Circuit '%s' failure %d/%d",
                    self.name, self._failure_count, self.failure_threshold,
                )

    # ------------------------------------------------------------------
    # Dunder
    # ------------------------------------------------------------------

    def __repr__(self) -> str:
        return (
            f"CircuitBreaker(name={self.name!r}, "
            f"state={self._state.value}, "
            f"failures={self._failure_count}/{self.failure_threshold})"
        )


# ---------------------------------------------------------------------------
# Demo
# ---------------------------------------------------------------------------

def demo_circuit_breaker() -> None:
    print("\n=== Demo: Circuit Breaker ===\n")

    cb = CircuitBreaker(
        name="demo-service",
        failure_threshold=3,
        recovery_timeout=0.5,  # Short for demo purposes
    )

    def failing_call():
        raise ConnectionError("Service is down")

    def successful_call():
        return {"status": "ok"}

    # Step 1: Accumulate failures → circuit opens
    print("Step 1: Causing failures to open the circuit")
    for i in range(3):
        try:
            cb.call(failing_call)
        except ConnectionError:
            print(f"  Attempt {i+1}: ConnectionError caught. State: {cb.state.value}")

    print(f"\nCircuit is now: {cb.state.value}")

    # Step 2: Call rejected without hitting the dependency
    print("\nStep 2: Circuit is OPEN — calls rejected immediately")
    try:
        cb.call(successful_call)
    except CircuitOpenError as exc:
        print(f"  ✓ CircuitOpenError raised: {exc}")

    # Step 3: Wait for recovery timeout
    print(f"\nStep 3: Waiting {cb.recovery_timeout}s for recovery timeout...")
    time.sleep(cb.recovery_timeout + 0.1)
    print(f"  State after timeout: {cb.state.value}")

    # Step 4: Probe succeeds → circuit closes
    print("\nStep 4: Probe call succeeds → circuit closes")
    result = cb.call(successful_call)
    print(f"  Probe result: {result}")
    print(f"  State after probe: {cb.state.value}")


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.DEBUG,
        format="%(asctime)s %(levelname)-8s %(name)s — %(message)s",
    )
    demo_circuit_breaker()
