"""
partial_result.py — Partial-success response patterns.

When a request aggregates data from multiple upstream services, a single
dependency failure should not collapse the entire response. These patterns
let the service return what it has, with clear signals about what is missing.

Run the demo:
    python -m src.graceful_degradation.partial_result
"""

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Pattern 1: PartialResult dataclass
# ---------------------------------------------------------------------------

@dataclass
class PartialResult:
    """
    Container for a response that may be partially populated.

    Attach one of these to your API response when you aggregate data from
    multiple sources and want to signal which parts succeeded.

    Attributes:
        data:     The successfully retrieved data, or None.
        errors:   List of {"service": str, "error": str} dicts for failures.
        warnings: List of {"service": str, "message": str} dicts for degraded
                  but non-fatal conditions (e.g. stale cache used).
        latency_ms: Time taken to assemble the result (useful for dashboards).
    """
    data: Optional[Any] = None
    errors: List[Dict[str, str]] = field(default_factory=list)
    warnings: List[Dict[str, str]] = field(default_factory=list)
    latency_ms: Optional[float] = None

    @property
    def succeeded(self) -> bool:
        return self.data is not None

    @property
    def is_degraded(self) -> bool:
        return bool(self.warnings) or bool(self.errors)

    def add_error(self, service: str, error: str) -> None:
        self.errors.append({"service": service, "error": error})
        logger.warning("Partial failure from service '%s': %s", service, error)

    def add_warning(self, service: str, message: str) -> None:
        self.warnings.append({"service": service, "message": message})

    def to_api_response(self) -> dict:
        """
        Serialize to a format suitable for an API response body.

        The `_meta` key signals to the client which components are degraded.
        """
        return {
            "data": self.data,
            "_meta": {
                "degraded": self.is_degraded,
                "errors": self.errors,
                "warnings": self.warnings,
                "latency_ms": self.latency_ms,
            },
        }


# ---------------------------------------------------------------------------
# Pattern 2: Fan-out aggregation with per-source error capture
# ---------------------------------------------------------------------------

def aggregate_safely(
    sources: List[Tuple[str, Callable[[], Any]]],
    required_sources: Optional[List[str]] = None,
) -> PartialResult:
    """
    Call multiple data sources, capturing errors per-source.

    Args:
        sources:          List of (name, callable) pairs. Each callable takes
                          no arguments and returns data or raises.
        required_sources: Source names that must succeed for the result to be
                          considered valid. If any required source fails, the
                          result's `data` is set to None.

    Returns:
        PartialResult with collected data and per-source errors.

    Example:
        result = aggregate_safely([
            ("profile",       lambda: profile_svc.get(user_id)),
            ("notifications", lambda: notif_svc.get_unread(user_id)),
            ("feed",          lambda: feed_svc.get(user_id, limit=20)),
        ], required_sources=["profile"])
    """
    start = time.monotonic()
    collected: Dict[str, Any] = {}
    result = PartialResult()
    required = set(required_sources or [])

    for name, fn in sources:
        try:
            collected[name] = fn()
            logger.debug("Source '%s' fetched successfully", name)
        except Exception as exc:
            result.add_error(service=name, error=str(exc))
            collected[name] = None

    # Determine if required sources all succeeded
    required_failed = {
        name for name in required if collected.get(name) is None
    }

    if required_failed:
        logger.error(
            "Required source(s) failed: %s — returning empty result",
            sorted(required_failed),
        )
        result.data = None
    else:
        result.data = collected

    result.latency_ms = round((time.monotonic() - start) * 1000, 1)
    return result


# ---------------------------------------------------------------------------
# Pattern 3: Fallback chain
# ---------------------------------------------------------------------------

def with_fallback(
    primary: Callable[[], Any],
    fallback: Callable[[], Any],
    primary_name: str = "primary",
    fallback_name: str = "fallback",
    catch: Tuple[type, ...] = (Exception,),
) -> Tuple[Any, str]:
    """
    Try `primary()`. On failure, log and call `fallback()`.

    Args:
        primary:       The preferred data source.
        fallback:      The degraded-mode data source.
        primary_name:  Label for log messages.
        fallback_name: Label for log messages.
        catch:         Exception types that trigger fallback. Others propagate.

    Returns:
        Tuple of (result, source_used) where source_used is either
        primary_name or fallback_name.

    Example:
        value, source = with_fallback(
            primary=lambda: redis.get("feature_flags"),
            fallback=lambda: DEFAULT_FEATURE_FLAGS,
            primary_name="redis",
            fallback_name="hardcoded-defaults",
            catch=(ConnectionError, TimeoutError),
        )
        if source != "redis":
            logger.warning("Feature flags using %s", source)
    """
    try:
        result = primary()
        logger.debug("Primary source '%s' succeeded", primary_name)
        return result, primary_name
    except catch as exc:
        logger.warning(
            "Primary source '%s' failed (%s: %s) — using fallback '%s'",
            primary_name, type(exc).__name__, exc, fallback_name,
        )
        result = fallback()
        return result, fallback_name


# ---------------------------------------------------------------------------
# Demo: simulated dashboard assembly
# ---------------------------------------------------------------------------

def demo_aggregate() -> None:
    print("\n=== Demo: Aggregate with partial failure ===\n")

    # Simulate services where one is down
    def get_profile():
        return {"name": "Waqar", "plan": "pro"}

    def get_notifications():
        raise ConnectionError("Notification service is down")

    def get_recommendations():
        return ["product_a", "product_b"]

    result = aggregate_safely(
        sources=[
            ("profile",         get_profile),
            ("notifications",   get_notifications),   # <-- will fail
            ("recommendations", get_recommendations),
        ],
        required_sources=["profile"],  # profile must succeed
    )

    print(f"succeeded: {result.succeeded}")
    print(f"degraded:  {result.is_degraded}")
    print(f"latency:   {result.latency_ms}ms")
    print(f"data:      {result.data}")
    print(f"errors:    {result.errors}")

    print("\nAPI response body:")
    import json
    print(json.dumps(result.to_api_response(), indent=2))


def demo_fallback() -> None:
    print("\n=== Demo: Fallback chain ===\n")

    DEFAULT_FLAGS = {"new_checkout": False, "dark_mode": True}

    def fetch_from_redis():
        raise ConnectionError("Redis is down")

    flags, source = with_fallback(
        primary=fetch_from_redis,
        fallback=lambda: DEFAULT_FLAGS,
        primary_name="redis",
        fallback_name="hardcoded-defaults",
        catch=(ConnectionError,),
    )

    print(f"Feature flags (source={source}): {flags}")
    print("✓ Service remained functional despite Redis being down")


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.DEBUG,
        format="%(asctime)s %(levelname)-8s %(name)s — %(message)s",
    )
    demo_aggregate()
    demo_fallback()
