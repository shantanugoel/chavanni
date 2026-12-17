"""Mask PAN-shaped text in log records (a safety net behind opaque PAN ids; issue #30).

The web API no longer puts PANs in URLs, but an old bookmark, a hand-typed URL or an error message
can still carry one. `PanRedactingFilter` rewrites anything shaped like a PAN (five letters, four
digits, one letter, in any case) to `******XXXX` before a handler writes the record. It is attached
to every handler in the uvicorn log config that `chavanni web` and `chavanni mcp --http` use, and to
the root handler, so application loggers are covered as well.
"""

from __future__ import annotations

import copy
import logging
import re
from typing import Any

_PAN_SHAPED = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{5}[0-9]{4}[A-Za-z](?![A-Za-z0-9])")


def redact_pans(text: str) -> str:
    """Replace PAN-shaped substrings with `******` plus their last four characters."""
    return _PAN_SHAPED.sub(lambda m: "******" + m.group(0)[-4:].upper(), text)


def _redact_value(value: Any) -> Any:
    if isinstance(value, str):
        return redact_pans(value)
    if isinstance(value, bytes):
        try:
            return redact_pans(value.decode("utf-8")).encode("utf-8")
        except UnicodeDecodeError:
            return value
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    # Anything else (exceptions, URLs, paths …) is formatted with %s; redact its text form.
    text = str(value)
    redacted = redact_pans(text)
    return value if redacted == text else redacted


class PanRedactingFilter(logging.Filter):
    """Mask PAN-shaped text in a record's message, arguments and exception text."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_pans(record.msg)
        elif record.msg is not None:
            text = str(record.msg)
            redacted = redact_pans(text)
            if redacted != text:
                record.msg = redacted
        args = record.args
        if isinstance(args, tuple):
            # Keep the tuple shape: uvicorn's access formatter unpacks exactly five arguments.
            record.args = tuple(_redact_value(a) for a in args)
        elif isinstance(args, dict):
            record.args = {k: _redact_value(v) for k, v in args.items()}
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact_pans(record.exc_text)
        if record.stack_info:
            record.stack_info = redact_pans(record.stack_info)
        return True


_FILTER_NAME = "chavanni_pan_redact"


def uvicorn_log_config() -> dict[str, Any]:
    """uvicorn's default log config with the PAN filter on every handler, plus a root handler."""
    from uvicorn.config import LOGGING_CONFIG

    config = copy.deepcopy(LOGGING_CONFIG)
    config.setdefault("filters", {})[_FILTER_NAME] = {
        "()": "chavanni.core.log_redaction.PanRedactingFilter"
    }
    handlers = config.setdefault("handlers", {})
    handlers.setdefault(
        "chavanni_root",
        {"formatter": "default", "class": "logging.StreamHandler", "stream": "ext://sys.stderr"},
    )
    for handler in handlers.values():
        names = list(handler.get("filters", []))
        if _FILTER_NAME not in names:
            names.append(_FILTER_NAME)
        handler["filters"] = names
    # Application loggers (`chavanni.*`, `httpx`, …) propagate to root; send warnings and above
    # through the same filter instead of Python's unfiltered last-resort handler.
    config["root"] = {"handlers": ["chavanni_root"], "level": "WARNING"}
    return config
