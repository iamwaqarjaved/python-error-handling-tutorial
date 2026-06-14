"""
parse_handlers.py — Safe parsing patterns for JSON, XML, and CSV.

Parse errors must be caught separately from I/O errors so that callers
can distinguish "file not found" from "file found but corrupted."

Every function has a matching test in tests/test_exceptions/test_parse_handlers.py.
"""

import csv
import io
import json
import logging
import xml.etree.ElementTree as ET
from typing import Any, Iterator, List, Optional

from src.exceptions.domain import ParseError

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Pattern 1: JSON — include position info in the error
# ---------------------------------------------------------------------------

def parse_json_payload(raw: str, source_label: str = "<unknown>") -> Any:
    """
    Parse a JSON string and return the decoded object.

    Args:
        raw:          The raw JSON string to parse.
        source_label: A label used only in log/error messages (e.g. "webhook",
                      "API response", "config file"). Never log `raw` itself —
                      it may contain PII or secrets.

    Returns:
        Parsed Python object (dict, list, str, int, etc.)

    Raises:
        ParseError: If `raw` is not valid JSON. Includes line/col position.
    """
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        logger.error(
            "JSON parse failed in %s at line %d col %d: %s",
            source_label, exc.lineno, exc.colno, exc.msg,
            # NOTE: do NOT log exc.doc — it is the raw input and may contain PII
        )
        raise ParseError(
            format_name="JSON",
            detail=f"[{source_label}] line {exc.lineno}, col {exc.colno}: {exc.msg}",
        ) from exc


def parse_json_strict(raw: str, expected_type: type, source_label: str = "<unknown>") -> Any:
    """
    Parse JSON and validate that the top-level type matches expectations.

    Many APIs claim to return a list but occasionally return an error object.
    This catches that mismatch before it silently propagates downstream.

    Args:
        raw:           Raw JSON string.
        expected_type: Python type to enforce (e.g. dict, list).
        source_label:  Label for log messages.

    Raises:
        ParseError: If the JSON is invalid or the root type is wrong.
    """
    result = parse_json_payload(raw, source_label)
    if not isinstance(result, expected_type):
        raise ParseError(
            format_name="JSON",
            detail=(
                f"[{source_label}] expected root type {expected_type.__name__}, "
                f"got {type(result).__name__}"
            ),
        )
    return result


# ---------------------------------------------------------------------------
# Pattern 2: XML — handle both parse and namespace issues
# ---------------------------------------------------------------------------

def parse_xml_document(xml_bytes: bytes, source_label: str = "<unknown>") -> ET.Element:
    """
    Parse an XML document and return the root element.

    Args:
        xml_bytes:    Raw bytes of the XML document.
        source_label: Label for log messages.

    Returns:
        Root ET.Element.

    Raises:
        ParseError: If the XML is malformed.
        ValueError: If xml_bytes is empty.
    """
    if not xml_bytes:
        raise ValueError("xml_bytes must not be empty")

    try:
        root = ET.fromstring(xml_bytes)
        return root
    except ET.ParseError as exc:
        logger.error(
            "XML parse failed in %s at position %s: %s",
            source_label, exc.position, exc,
        )
        raise ParseError(
            format_name="XML",
            detail=f"[{source_label}] {exc}",
        ) from exc


def extract_xml_field(element: ET.Element, xpath: str, required: bool = True) -> Optional[str]:
    """
    Extract a text value from an XML element by XPath.

    Args:
        element:  Root ET.Element to search within.
        xpath:    XPath expression (ET subset: tag, /, //, @attr, [n]).
        required: If True and the path is not found, raise ValueError.

    Returns:
        String text value, or None if not found and required=False.

    Raises:
        ValueError: If required=True and the path is not found.
    """
    node = element.find(xpath)
    if node is None:
        if required:
            raise ValueError(f"Required XML field not found: '{xpath}'")
        return None
    return node.text


# ---------------------------------------------------------------------------
# Pattern 3: CSV — errors occur during iteration, not construction
# ---------------------------------------------------------------------------

def parse_csv_rows(
    csv_text: str,
    required_columns: Optional[List[str]] = None,
    source_label: str = "<unknown>",
) -> List[dict]:
    """
    Parse a CSV string into a list of dicts (one per row).

    CSV errors can occur during row iteration — not at DictReader creation.
    This function eagerly reads all rows so that partial-read errors are
    caught here rather than surfacing later during consumption.

    Args:
        csv_text:         Raw CSV string including header row.
        required_columns: If provided, raises ParseError if any are missing.
        source_label:     Label for log messages.

    Returns:
        List of dicts, one per row.

    Raises:
        ParseError: If the CSV is malformed or required columns are missing.
    """
    reader = None
    try:
        f = io.StringIO(csv_text)
        reader = csv.DictReader(f)

        # Validate columns before reading rows
        if required_columns and reader.fieldnames:
            missing = set(required_columns) - set(reader.fieldnames)
            if missing:
                raise ParseError(
                    format_name="CSV",
                    detail=f"[{source_label}] missing required columns: {sorted(missing)}",
                )

        rows = list(reader)  # Eagerly read — errors surface here
        logger.debug("Parsed %d CSV rows from %s", len(rows), source_label)
        return rows

    except csv.Error as exc:
        line_num = reader.line_num if reader else "unknown"
        logger.error(
            "CSV parse error in %s at line %s: %s",
            source_label, line_num, exc,
        )
        raise ParseError(
            format_name="CSV",
            detail=f"[{source_label}] line {line_num}: {exc}",
        ) from exc


def parse_csv_streaming(csv_text: str, source_label: str = "<unknown>") -> Iterator[dict]:
    """
    Streaming CSV parser — yields one dict per row.

    Use this for large files where loading all rows into memory at once
    is not desirable. The caller is responsible for handling ParseError
    if it occurs mid-stream.

    Yields:
        Dict for each CSV row.

    Raises:
        ParseError: If a malformed row is encountered.
    """
    reader = None
    try:
        f = io.StringIO(csv_text)
        reader = csv.DictReader(f)
        for row in reader:
            yield row
    except csv.Error as exc:
        line_num = reader.line_num if reader else "unknown"
        logger.error("CSV streaming error in %s at line %s: %s", source_label, line_num, exc)
        raise ParseError(
            format_name="CSV",
            detail=f"[{source_label}] line {line_num}: {exc}",
        ) from exc


# ---------------------------------------------------------------------------
# Demo
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    logging.basicConfig(level=logging.DEBUG)

    print("\n=== JSON parsing ===")
    data = parse_json_payload('{"event": "signup", "user_id": 42}', source_label="webhook")
    print(f"Parsed: {data}")

    try:
        parse_json_payload("{bad json}", source_label="webhook")
    except ParseError as exc:
        print(f"✓ Bad JSON raised ParseError: {exc}")

    print("\n=== CSV parsing ===")
    csv_data = "name,score\nAlice,95\nBob,87"
    rows = parse_csv_rows(csv_data, required_columns=["name", "score"], source_label="results.csv")
    print(f"Parsed {len(rows)} rows: {rows}")

    try:
        parse_csv_rows(csv_data, required_columns=["name", "email"], source_label="results.csv")
    except ParseError as exc:
        print(f"✓ Missing column raised ParseError: {exc}")

    print("\n=== XML parsing ===")
    xml_data = b"<root><item id='1'>Hello</item></root>"
    root = parse_xml_document(xml_data, source_label="feed.xml")
    value = extract_xml_field(root, "item")
    print(f"Parsed XML item text: {value}")
