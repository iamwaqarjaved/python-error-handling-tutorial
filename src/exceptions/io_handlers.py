"""
io_handlers.py — File I/O exception patterns.

Every function here demonstrates the CORRECT way to handle file-system
operations. Each one has a matching test in tests/test_exceptions/test_io_handlers.py.

Run the demos:
    python -c "from src.exceptions.io_handlers import demo_all; demo_all()"
"""

import errno
import json
import logging
import os
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Pattern 1: Reading a config file with safe fallback
# ---------------------------------------------------------------------------

def read_json_config(config_path: str, default: Optional[dict] = None) -> dict:
    """
    Read a JSON config file.

    Demonstrates:
      - FileNotFoundError  → return default (non-critical file)
      - PermissionError    → re-raise (we can't fix this at runtime)
      - json.JSONDecodeError → convert to ValueError with chaining
      - OSError with errno → differentiate disk-full from I/O error

    Args:
        config_path: Absolute or relative path to the JSON file.
        default:     Value to return if the file does not exist.

    Returns:
        Parsed config dict, or `default` if the file is missing.

    Raises:
        PermissionError: If the process lacks read access.
        ValueError: If the file exists but contains invalid JSON.
        OSError: For disk or I/O errors that aren't access-related.
    """
    if default is None:
        default = {}

    try:
        with open(config_path, "r", encoding="utf-8") as f:
            content = f.read()
    except FileNotFoundError:
        logger.warning("Config file not found: %s — using default", config_path)
        return default
    except PermissionError:
        logger.error("Permission denied reading config: %s", config_path)
        raise  # Cannot recover; caller must address permissions
    except IsADirectoryError:
        logger.error("Expected a file, got a directory: %s", config_path)
        raise
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            logger.critical("Disk full — cannot read: %s", config_path)
        else:
            logger.error("OS error reading %s (errno %d): %s", config_path, exc.errno, exc)
        raise

    # File was read — now parse it separately so parse errors are distinct from I/O errors
    try:
        return json.loads(content)
    except json.JSONDecodeError as exc:
        logger.error(
            "Invalid JSON in config %s at line %d col %d: %s",
            config_path, exc.lineno, exc.colno, exc.msg,
        )
        # Chain the original so the traceback is preserved
        raise ValueError(f"Config file contains invalid JSON: {config_path}") from exc


# ---------------------------------------------------------------------------
# Pattern 2: Atomic write (write-then-rename to prevent partial files)
# ---------------------------------------------------------------------------

def write_json_atomic(output_path: str, data: dict) -> None:
    """
    Write JSON to a file atomically using a temp file + rename.

    If the process is killed mid-write, the destination is untouched.
    The rename is atomic on POSIX systems when src and dst are on the
    same filesystem.

    Demonstrates:
      - OSError on write (disk full, permissions)
      - Cleanup of temp file in finally block
    """
    path = Path(output_path)
    tmp_path = path.with_suffix(".tmp")

    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp_path, path)  # Atomic on POSIX
        logger.info("Wrote config atomically: %s", output_path)
    except OSError as exc:
        logger.error("Failed to write %s: %s", output_path, exc)
        raise
    finally:
        # Clean up temp file if rename failed (e.g., different filesystem)
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass  # Best-effort cleanup — don't mask the original error


# ---------------------------------------------------------------------------
# Pattern 3: Processing a directory of files (partial success)
# ---------------------------------------------------------------------------

def process_data_directory(directory: str) -> dict:
    """
    Process all .json files in a directory.

    Returns a partial-success dict rather than failing entirely if some
    files are unreadable. Each file's result or error is recorded.

    Demonstrates:
      - Per-item exception handling in a loop
      - Accumulating errors without stopping on the first failure
    """
    results = {"processed": [], "errors": []}

    try:
        entries = list(Path(directory).iterdir())
    except FileNotFoundError:
        logger.error("Directory not found: %s", directory)
        raise
    except PermissionError:
        logger.error("Permission denied listing directory: %s", directory)
        raise

    for entry in entries:
        if entry.suffix != ".json":
            continue
        try:
            data = read_json_config(str(entry))
            results["processed"].append({"file": entry.name, "data": data})
            logger.debug("Processed: %s", entry.name)
        except (ValueError, PermissionError, OSError) as exc:
            # Log the failure but continue processing remaining files
            logger.warning("Skipping %s due to error: %s", entry.name, exc)
            results["errors"].append({"file": entry.name, "error": str(exc)})

    logger.info(
        "Directory processing complete: %d ok, %d errors",
        len(results["processed"]), len(results["errors"])
    )
    return results


# ---------------------------------------------------------------------------
# Demo runner (not for production — illustrates each pattern)
# ---------------------------------------------------------------------------

def demo_all() -> None:
    import tempfile, os

    print("\n=== Demo: read_json_config ===")

    # 1a. Missing file → returns default
    result = read_json_config("/nonexistent/path/config.json", default={"mode": "safe"})
    print(f"Missing file returned default: {result}")

    # 1b. Valid file → returns parsed data
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        json.dump({"debug": True, "workers": 4}, f)
        tmp = f.name
    result = read_json_config(tmp)
    print(f"Valid file returned: {result}")
    os.unlink(tmp)

    # 1c. Invalid JSON → raises ValueError
    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        f.write("{not valid json}")
        bad_tmp = f.name
    try:
        read_json_config(bad_tmp)
    except ValueError as exc:
        print(f"Bad JSON raised ValueError: {exc}")
    finally:
        os.unlink(bad_tmp)

    print("\n=== Demo: write_json_atomic ===")
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, "output.json")
        write_json_atomic(out, {"status": "ok", "count": 42})
        print(f"Atomic write succeeded. Contents: {open(out).read()}")

    print("\nAll IO demos passed ✓")


if __name__ == "__main__":
    logging.basicConfig(level=logging.DEBUG)
    demo_all()
