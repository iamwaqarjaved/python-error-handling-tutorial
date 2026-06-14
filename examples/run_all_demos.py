"""
run_all_demos.py — Run every demo in sequence.

This script is the fastest way to see all the patterns in action.
Each demo prints annotated output showing what the pattern does and
why it behaves that way.

Usage:
    python examples/run_all_demos.py
"""

import logging
import sys
import os

# Ensure the repo root is on the path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.logging.safe_logger import configure_logging

configure_logging(level="WARNING", scrub_secrets=True)

SEPARATOR = "\n" + "=" * 60


def section(title: str) -> None:
    print(f"{SEPARATOR}\n  {title}\n{'=' * 60}")


def main():
    print("\n🛡️  Python Error-Handling Tutorial — Live Demos")
    print("=" * 60)

    # 1. I/O handlers
    section("1. File I/O Exception Patterns")
    from src.exceptions.io_handlers import demo_all as io_demo
    io_demo()

    # 2. Parse handlers
    section("2. Parsing Exception Patterns (JSON, XML, CSV)")
    from src.exceptions.parse_handlers import __name__ as _  # trigger module load
    import src.exceptions.parse_handlers as ph
    logging.basicConfig(level=logging.ERROR)  # quiet during parse demo

    import json, tempfile, os as _os
    print("\n--- JSON ---")
    result = ph.parse_json_payload('{"user_id": 42, "plan": "pro"}', "api-response")
    print(f"✓ Valid JSON: {result}")
    try:
        ph.parse_json_payload("{invalid", "webhook")
    except ph.ParseError as exc:
        print(f"✓ Invalid JSON → ParseError: {exc}")

    print("\n--- CSV ---")
    rows = ph.parse_csv_rows(
        "name,score\nAlice,95\nBob,87",
        required_columns=["name", "score"],
        source_label="scores.csv",
    )
    print(f"✓ Parsed {len(rows)} rows")

    # 3. Retry backoff
    section("3. Retry with Exponential Backoff")
    from src.retry.backoff import demo_delay_schedule, demo_retry
    demo_delay_schedule()
    demo_retry()

    # 4. Secret scrubbing
    section("4. Secret Scrubbing in Logs")
    configure_logging(level="DEBUG", scrub_secrets=True)
    from src.logging.safe_logger import demo_scrubbing
    demo_scrubbing()

    # 5. Circuit breaker
    section("5. Circuit Breaker")
    configure_logging(level="INFO", scrub_secrets=False)
    from src.circuit_breaker.breaker import demo_circuit_breaker
    demo_circuit_breaker()

    # 6. Graceful degradation
    section("6. Graceful Degradation — Partial Success")
    from src.graceful_degradation.partial_result import demo_aggregate, demo_fallback
    demo_aggregate()
    demo_fallback()

    print(f"\n{'=' * 60}")
    print("✅  All demos complete. Run 'pytest' to execute the full test suite.")
    print("=" * 60 + "\n")


if __name__ == "__main__":
    main()
