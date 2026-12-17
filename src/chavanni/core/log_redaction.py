"""Mask PAN-shaped text and MCP Bearer tokens in log records (issues #30 and #31).

The web API no longer puts PANs in URLs, but an old bookmark, a hand-typed URL or an error message
can still carry one. `PanRedactingFilter` rewrites anything shaped like a PAN (five letters, four
digits, one letter, in any case) to `******XXXX` before a handler writes the record. It is attached
to every handler in the uvicorn log config that `chavanni web` and `chavanni mcp --http` use, and to
the root handler, so application loggers are covered as well.

The same filter masks MCP tokens (`chv_...`) to `chv_***`: uvicorn's access log writes the query
string, so a client that sends `?access_token=chv_...` would otherwise put a working credential in
the log.
"""

from __future__ import annotations

import copy
import logging
import re
from typing import Any

# A PAN in any case. The compact form is matched anywhere, also glued to other letters or digits
# (`idABCDE1234F2026`, a PAN+DOB CAS password) and next to a percent escape (`%3AABCDE1234F%3A`).
# The spaced, dashed or plus-joined form (`ABCDE 1234 F`, `ABCDE-1234-F`, `ABCDE+1234+F` as a
# form-encoded query writes a space) only as a separate word, so ordinary
# text such as "upserted 1234 rows" is left alone.
_PAN_SHAPED = re.compile(
    r"[A-Za-z]{5}[0-9]{4}[A-Za-z]"
    r"|(?<![A-Za-z0-9])[A-Za-z]{5}([ +-])[0-9]{4}\1[A-Za-z](?![A-Za-z0-9])"
)


# An MCP Bearer token: `chv_` plus URL-safe base64 characters.
_MCP_TOKEN = re.compile(r"chv_[A-Za-z0-9_-]+")
TOKEN_MASK = "chv_***"


def _mask(match: re.Match[str]) -> str:
    compact = re.sub(r"[ +-]", "", match.group(0))
    return "******" + compact[-4:].upper()


_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


def _decode_percent_once_with_spans(
    text: str, spans: list[tuple[int, int]]
) -> tuple[str, list[tuple[int, int]]]:
    """Decode one round of `%XX` escapes, keeping each decoded character's span in the raw text."""
    out_chars: list[str] = []
    out_spans: list[tuple[int, int]] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] == "%" and i + 2 < n and text[i + 1] in _HEX_DIGITS and text[i + 2] in _HEX_DIGITS:
            buf = bytearray()
            byte_spans: list[tuple[int, int]] = []
            j = i
            while (
                j + 2 < n
                and text[j] == "%"
                and text[j + 1] in _HEX_DIGITS
                and text[j + 2] in _HEX_DIGITS
            ):
                buf.append(int(text[j + 1 : j + 3], 16))
                byte_spans.append((spans[j][0], spans[j + 2][1]))
                j += 3
            decoded = bytes(buf).decode("utf-8", errors="replace")
            byte_pos = 0
            for dch in decoded:
                width = 1 if dch == "\ufffd" else len(dch.encode("utf-8"))
                end = min(byte_pos + width, len(byte_spans)) - 1
                out_chars.append(dch)
                out_spans.append((byte_spans[byte_pos][0], byte_spans[end][1]))
                byte_pos += width
            i = j
        else:
            out_chars.append(text[i])
            out_spans.append(spans[i])
            i += 1
    return "".join(out_chars), out_spans


def _decode_with_spans(text: str) -> tuple[str, list[tuple[int, int]]]:
    """Percent-decode up to four rounds (for double encoding) with raw-text span mapping."""
    spans = [(i, i + 1) for i in range(len(text))]
    current = text
    for _ in range(4):
        if "%" not in current:
            break
        decoded, decoded_spans = _decode_percent_once_with_spans(current, spans)
        if decoded == current:
            break
        current, spans = decoded, decoded_spans
    return current, spans


def _mask_spans(
    text: str, pattern: re.Pattern[str], replacement: object, *, need_decode: bool
) -> str:
    """Replace regex matches found in decoded text, but edit only their spans in the original text.

    The decoded text is used only to find what must be masked. Everything outside a matched span
    keeps its original characters (so `%0a` stays `%0a` and cannot forge a log line).
    """
    if need_decode and "%" in text:
        search_text, spans = _decode_with_spans(text)
    else:
        search_text, spans = text, [(i, i + 1) for i in range(len(text))]
    matches = list(pattern.finditer(search_text))
    if not matches:
        return text
    parts: list[str] = []
    cursor = 0
    for match in matches:
        start = spans[match.start()][0]
        end = spans[match.end() - 1][1]
        if start < cursor:
            continue
        parts.append(text[cursor:start])
        if callable(replacement):
            parts.append(str(replacement(match)))
        else:
            parts.append(str(replacement))
        cursor = end
    parts.append(text[cursor:])
    return "".join(parts)


def redact_pans(text: str) -> str:
    """Replace PAN-shaped substrings with `******` plus their last four characters.

    Percent-encoded text (uvicorn logs request paths and queries as sent) is also checked
    decoded, so a PAN split by an escape (`ABCDE%31234F`) is caught too. Only the matched span is
    changed; the rest of the line keeps its original encoding.
    """
    return _mask_spans(text, _PAN_SHAPED, _mask, need_decode=True)


def redact_secrets(text: str) -> str:
    """Replace MCP Bearer tokens (`chv_...`) with `chv_***`, also when percent-encoded.

    A client may encode any character of a token, including the `-` and `_` inside it (`%2D`,
    `%5F`) or the prefix, so a token is looked for in the decoded text first: masking the raw text
    would stop at the first escape and leave the rest of the token in the log. Only the token's
    span is replaced, so other encoded characters in the line stay encoded.
    """
    return _mask_spans(text, _MCP_TOKEN, TOKEN_MASK, need_decode=True)


def redact_text(text: str) -> str:
    """Everything the log filter hides: MCP tokens first, then PAN-shaped text."""
    return redact_pans(redact_secrets(text))


def _redact_value(value: Any) -> Any:
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, bytes):
        try:
            return redact_text(value.decode("utf-8")).encode("utf-8")
        except UnicodeDecodeError:
            return value
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    # Anything else (exceptions, URLs, paths …) is formatted with %s; redact its text form.
    text = str(value)
    redacted = redact_text(text)
    return value if redacted == text else redacted


class PanRedactingFilter(logging.Filter):
    """Mask PAN-shaped text and MCP tokens in a record's message, arguments and exception text."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_text(record.msg)
        elif record.msg is not None:
            text = str(record.msg)
            redacted = redact_text(text)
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
            record.exc_text = redact_text(record.exc_text)
        if record.stack_info:
            record.stack_info = redact_text(record.stack_info)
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
