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

import codecs
import copy
import logging
import re
import string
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
    raw = match.group(0)
    if "%" in raw:
        # A partial match can keep some escapes encoded in its raw span for context, while the
        # characters they stand for are still part of the PAN.
        raw = re.sub(
            r"%([0-9A-Fa-f]{2})",
            lambda m: chr(int(m.group(1), 16)),
            raw,
        )
    compact = re.sub(r"[ +-]", "", raw)
    return "******" + compact[-4:].upper()


_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")
_TOKEN_CHARS = frozenset(string.ascii_letters + string.digits + "_-%")
_PAN_CHARS = frozenset(string.ascii_letters + string.digits + " +-%")


def _encoded_char_class(chars: str) -> str:
    """Regex alternative matching one of `chars` literally or as a `%XX` escape."""
    codes = "|".join(f"{ord(ch):02X}" for ch in chars)
    return rf"(?:[{re.escape(chars)}]|(?i:%(?:{codes})))"


_LETTER_CLASS = _encoded_char_class(string.ascii_letters)
_DIGIT_CLASS = _encoded_char_class(string.digits)
_TOKEN_CHAR_CLASS = _encoded_char_class(string.ascii_letters + string.digits + "_-")

# Search raw text in addition to fully decoded rounds: a partly encoded secret can leave an
# escape's hex digits in place and decode only the rest (`%4chv%5f...` -> `%4` + `chv_...`,
# `%2ABCDE%31234F` -> `%2` + `ABCDE1234F`). Matching escapes inline catches those while leaving
# ordinary unencoded text and PAN ids untouched.
_PAN_SHAPED_PARTIAL = re.compile(
    rf"(?:{_LETTER_CLASS}{{5}}{_DIGIT_CLASS}{{4}}{_LETTER_CLASS}"
    rf"|(?<![A-Za-z0-9]){_LETTER_CLASS}{{5}}([ +-]){_DIGIT_CLASS}{{4}}\1{_LETTER_CLASS}"
    rf"(?![A-Za-z0-9]))"
)
_MCP_TOKEN_PARTIAL = re.compile(
    _encoded_char_class("c")
    + _encoded_char_class("h")
    + _encoded_char_class("v")
    + _encoded_char_class("_")
    + _TOKEN_CHAR_CLASS
    + "+"
)


def _decode_percent_once_with_spans(
    text: str,
    spans: list[tuple[int, int]],
    decoded: list[bool],
    *,
    guard_literal_percent: bool,
) -> tuple[str, list[tuple[int, int]], list[bool]]:
    """Decode one round of `%XX` escapes, keeping each decoded character's span in the raw text.

    A contiguous run of escapes is decoded as UTF-8. A strict decoder tells us the exact byte
    span of every valid character (including a literal 3-byte U+FFFD) and of every ill-formed
    maximal subpart, so the raw spans stay aligned even for truncated or invalid UTF-8.

    When `guard_literal_percent` is true, a `%` that was already literal in the raw text may not
    consume hex digits produced by an earlier decoding round. Without that, a trailing `%3` before
    a percent-encoded token (for example `%3%63...` -> `%3c...` -> `<...`) can eat the token's
    first character on a later round and hide the token from every single decoding path.
    """
    out_chars: list[str] = []
    out_spans: list[tuple[int, int]] = []
    out_decoded: list[bool] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] == "%" and i + 2 < n and text[i + 1] in _HEX_DIGITS and text[i + 2] in _HEX_DIGITS:
            if guard_literal_percent and not decoded[i] and (decoded[i + 1] or decoded[i + 2]):
                out_chars.append(text[i])
                out_spans.append(spans[i])
                out_decoded.append(decoded[i])
                i += 1
                continue
            buf = bytearray()
            byte_spans: list[tuple[int, int]] = []
            j = i
            while (
                j + 2 < n
                and text[j] == "%"
                and text[j + 1] in _HEX_DIGITS
                and text[j + 2] in _HEX_DIGITS
            ):
                if (
                    guard_literal_percent
                    and not decoded[j]
                    and (decoded[j + 1] or decoded[j + 2])
                ):
                    break
                buf.append(int(text[j + 1 : j + 3], 16))
                byte_spans.append((spans[j][0], spans[j + 2][1]))
                j += 3
            raw = bytes(buf)
            decoded_chars = raw.decode("utf-8", "replace")
            pos = 0
            for ch in decoded_chars:
                if ch == "\ufffd" and raw[pos : pos + 3] != b"\xef\xbf\xbd":
                    lead = raw[pos]
                    if lead < 0x80 or 0x80 <= lead <= 0xBF or lead in (0xC0, 0xC1) or lead >= 0xF5:
                        width = 1
                    else:
                        try:
                            codecs.utf_8_decode(raw[pos : pos + 4], "strict", True)
                            width = 1
                        except UnicodeDecodeError as exc:
                            width = max(1, exc.end)
                else:
                    code = ord(ch)
                    width = 1 if code < 0x80 else 2 if code < 0x800 else 3 if code < 0x10000 else 4
                out_chars.append(ch)
                out_spans.append((byte_spans[pos][0], byte_spans[pos + width - 1][1]))
                out_decoded.append(True)
                pos += width
            i = j
        else:
            out_chars.append(text[i])
            out_spans.append(spans[i])
            out_decoded.append(decoded[i])
            i += 1
    return "".join(out_chars), out_spans, out_decoded


def _decode_rounds_with_spans(
    text: str, *, guard_literal_percent: bool = False
) -> list[tuple[str, list[tuple[int, int]]]]:
    """Return the raw text and each percent-decoded round (up to four), with raw-text spans."""
    spans = [(i, i + 1) for i in range(len(text))]
    decoded = [False] * len(text)
    rounds: list[tuple[str, list[tuple[int, int]]]] = [(text, spans)]
    current = text
    for _ in range(4):
        if "%" not in current:
            break
        new_text, new_spans, new_decoded = _decode_percent_once_with_spans(
            current, spans, decoded, guard_literal_percent=guard_literal_percent
        )
        if new_text == current:
            break
        current, spans, decoded = new_text, new_spans, new_decoded
        rounds.append((current, spans))
    return rounds


_ALLOWED_ESCAPE_PATTERNS: dict[frozenset[str], re.Pattern[str]] = {}


def _has_allowed_escape(text: str, allowed_chars: frozenset[str]) -> bool:
    pattern = _ALLOWED_ESCAPE_PATTERNS.get(allowed_chars)
    if pattern is None:
        codes = "|".join(
            f"{ord(ch):02X}" for ch in sorted(allowed_chars) if 0 <= ord(ch) < 128
        )
        pattern = re.compile(rf"(?i)%(?:{codes})")
        _ALLOWED_ESCAPE_PATTERNS[allowed_chars] = pattern
    return pattern.search(text) is not None


def _decode_allowed_rounds_with_spans(
    text: str, allowed_chars: frozenset[str]
) -> list[tuple[str, list[tuple[int, int]]]]:
    """Decode only percent escapes whose byte is in `allowed_chars`, char by char.

    This catches a token or PAN whose first characters would be consumed by a neighbouring
    escape when decoding normally (for example `%3chv%5f...`: a normal decoder turns `%3c` into
    `<` and eats the token's `c`, while this pass leaves the non-token `%3c` alone and decodes
    `%5f` to `_`, exposing `chv_...`). It also turns double-encoded letters into characters over
    successive rounds without ever reordering or dropping spans.
    """
    if not _has_allowed_escape(text, allowed_chars):
        return [(text, [(i, i + 1) for i in range(len(text))])]
    spans = [(i, i + 1) for i in range(len(text))]
    rounds: list[tuple[str, list[tuple[int, int]]]] = [(text, spans)]
    current = text
    for _ in range(4):
        if "%" not in current or not _has_allowed_escape(current, allowed_chars):
            break
        out_chars: list[str] = []
        out_spans: list[tuple[int, int]] = []
        i = 0
        n = len(current)
        while i < n:
            if (
                current[i] == "%"
                and i + 2 < n
                and current[i + 1] in _HEX_DIGITS
                and current[i + 2] in _HEX_DIGITS
            ):
                code = int(current[i + 1 : i + 3], 16)
                ch = chr(code)
                if code < 128 and ch in allowed_chars:
                    out_chars.append(ch)
                    out_spans.append((spans[i][0], spans[i + 2][1]))
                    i += 3
                    continue
            out_chars.append(current[i])
            out_spans.append(spans[i])
            i += 1
        new_text = "".join(out_chars)
        if new_text == current:
            break
        current, spans = new_text, out_spans
        rounds.append((current, spans))
    return rounds


def _merge_ranges(matches: list[tuple[int, int, str]]) -> list[tuple[int, int, str]]:
    """Merge overlapping raw spans, preferring the replacement of the longer match."""
    if not matches:
        return []
    ordered = sorted(matches, key=lambda item: (item[0], -(item[1] - item[0])))
    merged: list[tuple[int, int, str]] = []
    start, end, replacement = ordered[0]
    for next_start, next_end, next_replacement in ordered[1:]:
        if next_start < end:
            if next_end > end:
                end = next_end
                replacement = next_replacement
        else:
            merged.append((start, end, replacement))
            start, end, replacement = next_start, next_end, next_replacement
    merged.append((start, end, replacement))
    return merged


def _mask_spans(
    text: str,
    pattern: re.Pattern[str],
    replacement: object,
    *,
    need_decode: bool,
    allowed_decode_chars: frozenset[str] = frozenset(),
    partial_pattern: re.Pattern[str] | None = None,
) -> str:
    """Replace every match in the raw text and each percent-decoded round, in the raw text.

    Matches from all rounds are mapped back to raw spans and the union is masked. Everything
    outside a matched span keeps its original characters (so `%0a` stays `%0a` and cannot forge a
    log line). Searching every round avoids losing a match when decoding consumes the first
    character(s) of a raw token or PAN, or when a prefix contains invalid UTF-8.
    """
    if need_decode and "%" in text:
        rounds = _decode_rounds_with_spans(text)
        # The guard only changes a later round when that round still has a `%` character; skip the
        # duplicate decode work otherwise (for example a line full of invalid `%80` escapes).
        if any("%" in round_text for round_text, _ in rounds[1:]):
            rounds += _decode_rounds_with_spans(text, guard_literal_percent=True)
        if allowed_decode_chars:
            rounds += _decode_allowed_rounds_with_spans(text, allowed_decode_chars)
    else:
        rounds = [(text, [(i, i + 1) for i in range(len(text))])]
    matches: list[tuple[int, int, str]] = []
    patterns = [pattern] + ([partial_pattern] if partial_pattern is not None else [])
    for search_text, spans in rounds:
        for search_pattern in patterns:
            for match in search_pattern.finditer(search_text):
                if match.end() <= match.start():
                    continue
                start = spans[match.start()][0]
                end = spans[match.end() - 1][1]
                if callable(replacement):
                    repl = str(replacement(match))
                else:
                    repl = str(replacement)
                matches.append((start, end, repl))
    merged = _merge_ranges(matches)
    if not merged:
        return text
    parts: list[str] = []
    cursor = 0
    for start, end, repl in merged:
        if start < cursor:
            continue
        parts.append(text[cursor:start])
        parts.append(repl)
        cursor = end
    parts.append(text[cursor:])
    return "".join(parts)


def redact_pans(text: str) -> str:
    """Replace PAN-shaped substrings with `******` plus their last four characters.

    Percent-encoded text (uvicorn logs request paths and queries as sent) is also checked
    decoded, so a PAN split by an escape (`ABCDE%31234F`) is caught too. Only the matched span is
    changed; the rest of the line keeps its original encoding.
    """
    return _mask_spans(
        text,
        _PAN_SHAPED,
        _mask,
        need_decode=True,
        allowed_decode_chars=_PAN_CHARS,
        partial_pattern=_PAN_SHAPED_PARTIAL,
    )


def redact_secrets(text: str) -> str:
    """Replace MCP Bearer tokens (`chv_...`) with `chv_***`, also when percent-encoded.

    A client may encode any character of a token, including the `-` and `_` inside it (`%2D`,
    `%5F`) or the prefix, so a token is looked for in the decoded text first: masking the raw text
    would stop at the first escape and leave the rest of the token in the log. Only the token's
    span is replaced, so other encoded characters in the line stay encoded.
    """
    # A token starts with lowercase `c`; encoded (`%63`, also double-encoded) it still contains
    # `63`. Skip the expensive decoding passes for lines that cannot hold one.
    if "c" not in text and "63" not in text:
        return text
    return _mask_spans(
        text,
        _MCP_TOKEN,
        TOKEN_MASK,
        need_decode=True,
        allowed_decode_chars=_TOKEN_CHARS,
        partial_pattern=_MCP_TOKEN_PARTIAL,
    )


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
