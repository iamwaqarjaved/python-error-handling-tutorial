"""
backoff.py — Exponential backoff with jitter.

Two implementations are provided:
  1. A hand-rolled decorator (zero dependencies beyond stdlib) — good for
     understanding the algorithm and for simple scripts.
  2. A tenacity-based decorator — recommended for production services where
     retry behaviour needs to be observable, configurable, and testable.

Run the demo:
    python -m src.retry.backoff
"""

import logging
import random
import time
from functools import wraps
from typing import Callable, Optional, Tuple, Type

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 1. Hand-rolled exponential backoff with full jitter
# ---------------------------------------------------------------------------
#
# Why full jitter?
#
#   Without jitter:  all clients that failed at the same moment retry
#                    in lockstep: 1s, 2s, 4s, 8s. The dependency sees
#                    a burst every 1s, 2s, 4s, 8s — still a thundering herd.
#
#   With full jitter: sleep = uniform(0, computed_delay)
#                    Clients spread across the [0, computed_delay] window.
#                    The expected total wait is the same, but the peak
#                    concurrency is dramatically lower.
#
# The formula:
#   computed_delay = min(base * factor^(attempt - 1), max_delay)
#   sleep_time     = uniform(0, computed_delay)   # full jitter
#
# Example with base=1, factor=2, max_delay=30:
#   Attempt 1: computed=1s,  sleep in [0.0, 1.0]
#   Attempt 2: computed=2s,  sleep in [0.0, 2.0]
#   Attempt 3: computed=4s,  sleep in [0.0, 4.0]
#   Attempt 4: computed=8s,  sleep in [0.0, 8.0]
#   Attempt 5: computed=16s, sleep in [0.0, 16.0]
#   Attempt 6: computed=30s, sleep in [0.0, 30.0]  ← capped

def retry_with_backoff(
    retryable_exceptions: Tuple[Type[Exception], ...],
    max_attempts: int = 4,
    base_delay: float = 1.0,
    max_delay: float = 60.0,
    backoff_factor: float = 2.0,
    jitter: bool = True,
) -> Callable:
    """
    Decorator: retry the wrapped function on retryable exceptions with
    exponential backoff and optional full jitter.

    Args:
        retryable_exceptions: Tuple of exception types that should trigger
                              a retry. All others propagate immediately.
        max_attempts:         Total call attempts (1 = no retries).
        base_delay:           Seconds to wait before the first retry.
        max_delay:            Maximum seconds between retries.
        backoff_factor:       Multiplier applied each attempt. Default 2
                              doubles the delay each time.
        jitter:               If True, apply full jitter (uniform random
                              sample in [0, computed_delay]).

    Usage:
        @retry_with_backoff(
            retryable_exceptions=(requests.exceptions.Timeout, ConnectionError),
            max_attempts=4,
            base_delay=1.0,
            max_delay=30.0,
        )
        def call_payment_api(payload: dict) -> dict:
            ...

    Notes:
        - Pass `max_attempts=1` to disable retries entirely (useful in tests).
        - The decorator preserves the wrapped function's __name__ and __doc__
          via functools.wraps.
        - Each retry is logged at WARNING. Final failure is logged at ERROR.
    """
    def decorator(func: Callable) -> Callable:
        @wraps(func)
        def wrapper(*args, **kwargs):
            last_exception: Optional[Exception] = None

            for attempt in range(1, max_attempts + 1):
                try:
                    return func(*args, **kwargs)

                except retryable_exceptions as exc:
                    last_exception = exc

                    if attempt == max_attempts:
                        func_name = getattr(func, "__name__", repr(func))
                        logger.error(
                            "%s failed permanently after %d attempt(s): %s",
                            func_name, max_attempts, exc,
                        )
                        raise

                    # --- Compute delay ---
                    computed_delay = min(
                        base_delay * (backoff_factor ** (attempt - 1)),
                        max_delay,
                    )
                    sleep_time = (
                        random.uniform(0.0, computed_delay) if jitter else computed_delay
                    )

                    func_name = getattr(func, "__name__", repr(func))
                    logger.warning(
                        "%s attempt %d/%d failed (%s: %s). Retrying in %.2fs.",
                        func_name,
                        attempt,
                        max_attempts,
                        type(exc).__name__,
                        exc,
                        sleep_time,
                    )
                    time.sleep(sleep_time)

            # Unreachable, but satisfies type checkers
            raise last_exception  # type: ignore[misc]

        return wrapper
    return decorator


# ---------------------------------------------------------------------------
# 2. tenacity-based decorator (production-recommended)
# ---------------------------------------------------------------------------
# tenacity gives you:
#   - Structured logging hooks (before_sleep_log, after_log)
#   - Predicate-based retry conditions (retry_if_exception, retry_if_result)
#   - Statistics via .statistics attribute
#   - Clean integration with asyncio via AsyncRetrying

try:
    from tenacity import (
        after_log,
        before_sleep_log,
        retry,
        retry_if_exception_type,
        stop_after_attempt,
        wait_exponential_jitter,
    )
    TENACITY_AVAILABLE = True
except ImportError:
    TENACITY_AVAILABLE = False


def make_tenacity_retry(
    retryable_exceptions: Tuple[Type[Exception], ...],
    max_attempts: int = 4,
    initial_wait: float = 1.0,
    max_wait: float = 30.0,
    jitter: float = 1.0,
) -> Callable:
    """
    Factory: return a tenacity @retry decorator configured with exponential
    backoff and jitter.

    Args:
        retryable_exceptions: Tuple of exception types to retry on.
        max_attempts:         Total attempts (not retries).
        initial_wait:         Seconds before first retry.
        max_wait:             Upper bound on wait time.
        jitter:               Random jitter in seconds added to each wait.

    Returns:
        A configured tenacity @retry decorator.

    Raises:
        ImportError: If tenacity is not installed.

    Usage:
        my_retry = make_tenacity_retry(
            retryable_exceptions=(Timeout, ConnectionError),
        )

        @my_retry
        def call_api():
            ...
    """
    if not TENACITY_AVAILABLE:
        raise ImportError(
            "tenacity is not installed. Run: pip install tenacity\n"
            "Or use retry_with_backoff() instead."
        )

    return retry(
        reraise=True,
        stop=stop_after_attempt(max_attempts),
        wait=wait_exponential_jitter(
            initial=initial_wait,
            max=max_wait,
            exp_base=2,
            jitter=jitter,
        ),
        retry=retry_if_exception_type(retryable_exceptions),
        before_sleep=before_sleep_log(logger, logging.WARNING),
        after=after_log(logger, logging.ERROR),
    )


# ---------------------------------------------------------------------------
# Utility: compute_delay (exposed for testing and documentation)
# ---------------------------------------------------------------------------

def compute_delay(
    attempt: int,
    base_delay: float = 1.0,
    backoff_factor: float = 2.0,
    max_delay: float = 60.0,
) -> float:
    """
    Return the computed delay (before jitter) for a given attempt number.

    Attempt numbering starts at 1 (the first call is attempt 1; the first
    retry is attempt 2).

    This function is exposed separately so it can be unit-tested and
    so the delay schedule can be documented or graphed.

    Examples:
        >>> compute_delay(1)   # Before first retry (after attempt 1 fails)
        1.0
        >>> compute_delay(2)
        2.0
        >>> compute_delay(3)
        4.0
        >>> compute_delay(10, max_delay=30.0)
        30.0
    """
    return min(base_delay * (backoff_factor ** (attempt - 1)), max_delay)


# ---------------------------------------------------------------------------
# Demo
# ---------------------------------------------------------------------------

class _FlakyService:
    """Simulates a service that fails N times before succeeding."""

    def __init__(self, fail_times: int) -> None:
        self._fail_times = fail_times
        self._call_count = 0

    def call(self) -> str:
        self._call_count += 1
        if self._call_count <= self._fail_times:
            raise ConnectionError(f"Simulated failure #{self._call_count}")
        return f"Success on attempt {self._call_count}"


def demo_retry() -> None:
    print("\n=== Demo: retry_with_backoff ===")

    service = _FlakyService(fail_times=2)

    @retry_with_backoff(
        retryable_exceptions=(ConnectionError,),
        max_attempts=4,
        base_delay=0.1,   # Fast for demo purposes
        jitter=False,
    )
    def call_flaky():
        return service.call()

    result = call_flaky()
    print(f"✓ Got result after retries: {result}")
    print(f"  Total calls made: {service._call_count}")


def demo_delay_schedule() -> None:
    print("\n=== Delay Schedule (base=1, factor=2, max=30) ===")
    print(f"{'Attempt':>8}  {'Computed Delay':>15}  {'Jitter Range':>20}")
    print("-" * 50)
    for attempt in range(1, 8):
        d = compute_delay(attempt)
        print(f"{attempt:>8}  {d:>14.1f}s  {'[0.0 – ' + f'{d:.1f}' + 's]':>20}")


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.DEBUG,
        format="%(asctime)s %(levelname)-8s %(name)s — %(message)s",
    )
    demo_delay_schedule()
    demo_retry()
