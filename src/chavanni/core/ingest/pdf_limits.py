"""Check PDF limits while unpacking, before the PDF parser reads it (#168).

The uploaded file size says nothing about the memory a PDF can make a reader use: a small Flate
stream can expand to hundreds of megabytes, object streams can hide objects, and Form XObjects can
draw each other repeatedly. This module walks the PDF's objects without trusting its xref table,
unpacks every stream with hard output caps while unpacking (never unpacking first and measuring
after), and checks stream size, total unpacked size, page/object counts, nesting and Form expansion.
Encrypted files cannot be unpacked here before unlocking; those are parsed in a memory- and
time-limited child process instead.

Every refusal is one plain `IngestionError`.
"""

from __future__ import annotations

import re
import zlib
from dataclasses import dataclass
from typing import Any

MAX_PDF_STREAM_BYTES = 32 * 1024 * 1024
MAX_PDF_TOTAL_BYTES = 100 * 1024 * 1024
MAX_PDF_OBJECTS = 50_000
MAX_PDF_PAGES = 5_000
MAX_PDF_DICT_DEPTH = 64
MAX_PDF_FORM_DEPTH = 32
MAX_PDF_FORM_EXPANSION = 10_000
MAX_PDF_DRAW_OPERATIONS = 100_000
MAX_IMAGE_PIXELS = 200_000_000
MAX_IMAGE_DIMENSION = 30_000
MAX_IMAGE_BYTES = 200 * 1024 * 1024

PDF_REFUSAL = "This PDF is too large or too complex to open safely and was refused before reading."

_OBJ_RE = re.compile(rb"(?<![0-9])(\d{1,10})\s+(\d{1,5})\s+obj\b")
_DO_RE = re.compile(rb"/([^\s/<>\[\]()%]+)\s+Do\b")
_IMAGE_FILTERS = frozenset(
    {"DCTDecode", "DCT", "JPXDecode", "CCITTFaxDecode", "CCF", "JBIG2Decode"}
)
_FLATE = frozenset({"FlateDecode", "Fl"})
_ASCIIHEX = frozenset({"ASCIIHexDecode", "AHx"})
_ASCII85 = frozenset({"ASCII85Decode", "A85"})
_RUNLENGTH = frozenset({"RunLengthDecode", "RL"})
_LZW = frozenset({"LZWDecode", "LZW"})


class PdfLimitError(Exception):
    def __init__(self, reason: str = "") -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class _Ref:
    num: int
    gen: int = 0


class _Name(str):
    pass


@dataclass(slots=True)
class _PdfObject:
    num: int
    gen: int
    value: Any
    stream: tuple[int, int] | None = None
    decoded: bytes | None = None


def _refuse(reason: str = "") -> None:
    raise PdfLimitError(reason)


class _Parser:
    def __init__(self, data: bytes | memoryview, pos: int = 0) -> None:
        self.data = data
        self.pos = pos
        self.n = len(data)

    def skip_ws(self) -> None:
        while self.pos < self.n:
            c = self.data[self.pos]
            if c in b"\x00\t\n\f\r ":
                self.pos += 1
            elif c == 0x25:  # % comment
                end = self.pos + 1
                while end < self.n and self.data[end] not in b"\r\n":
                    end += 1
                self.pos = end
            else:
                break

    def token(self) -> bytes:
        self.skip_ws()
        start = self.pos
        while self.pos < self.n and self.data[self.pos] not in b"\x00\t\n\f\r ()<>[]{}/%":
            self.pos += 1
        return bytes(self.data[start:self.pos])

    def parse_value(self, depth: int = 0) -> Any:
        if depth > MAX_PDF_DICT_DEPTH:
            _refuse("nesting")
        self.skip_ws()
        if self.pos >= self.n:
            return None
        c = self.data[self.pos]
        if c == 0x2F:  # /
            return self._parse_name()
        if c == 0x28:  # (
            return self._parse_string()
        if c == 0x3C:  # <
            if self.pos + 1 < self.n and self.data[self.pos + 1] == 0x3C:
                return self._parse_dict(depth)
            return self._parse_hex_string()
        if c == 0x5B:  # [
            self.pos += 1
            out: list[Any] = []
            while True:
                self.skip_ws()
                if self.pos >= self.n:
                    return out
                if self.data[self.pos] == 0x5D:
                    self.pos += 1
                    return out
                out.append(self.parse_value(depth + 1))
        if c == 0x5D or c == 0x3E:
            self.pos += 1
            return None
        tok = self.token()
        if tok == b"":
            self.pos += 1
            return None
        if tok == b"true":
            return True
        if tok == b"false":
            return False
        if tok == b"null":
            return None
        if tok in (b"R",):
            return tok
        try:
            if b"." in tok:
                return float(tok)
            num = int(tok)
        except ValueError:
            return tok.decode("latin1", "replace")
        # Look ahead for "gen R" to make an indirect reference.
        save = self.pos
        self.skip_ws()
        gen_start = self.pos
        while self.pos < self.n and self.data[self.pos] in b"0123456789":
            self.pos += 1
        if self.pos > gen_start:
            try:
                gen = int(bytes(self.data[gen_start:self.pos]))
            except ValueError:
                gen = None
            if gen is not None:
                self.skip_ws()
                if self.data[self.pos:self.pos + 1] == b"R" and (
                    self.pos + 1 >= self.n
                    or self.data[self.pos + 1] in b"\x00\t\n\f\r <>[]/%"
                ):
                    self.pos += 1
                    return _Ref(num, gen)
        self.pos = save
        return num

    def _parse_name(self) -> _Name:
        self.pos += 1
        out = bytearray()
        while self.pos < self.n:
            c = self.data[self.pos]
            if c in b"\x00\t\n\f\r ()<>[]{}/%":
                break
            if c == 0x23 and self.pos + 2 < self.n:  # #xx
                try:
                    out.append(int(bytes(self.data[self.pos + 1:self.pos + 3]), 16))
                    self.pos += 3
                    continue
                except ValueError:
                    pass
            out.append(c)
            self.pos += 1
        return _Name(out.decode("latin1", "replace"))

    def _parse_string(self) -> bytes:
        self.pos += 1
        depth = 1
        out = bytearray()
        while self.pos < self.n:
            c = self.data[self.pos]
            self.pos += 1
            if c == 0x5C:  # backslash
                if self.pos < self.n:
                    out.append(self.data[self.pos])
                    self.pos += 1
            elif c == 0x28:
                depth += 1
                out.append(c)
            elif c == 0x29:
                depth -= 1
                if depth == 0:
                    break
                out.append(c)
            else:
                out.append(c)
        return bytes(out)

    def _parse_hex_string(self) -> bytes:
        self.pos += 1
        end = bytes(self.data[self.pos:self.pos + 4096]).find(b">")
        if end < 0:
            self.pos = min(self.n, self.pos + 4096)
            return b""
        raw = bytes(self.data[self.pos:self.pos + end])
        self.pos += end + 1
        clean = re.sub(rb"[^0-9A-Fa-f]", b"", raw)
        if len(clean) % 2:
            clean += b"0"
        try:
            return bytes.fromhex(clean.decode("ascii"))
        except ValueError:
            return b""

    def _parse_dict(self, depth: int) -> dict[str, Any]:
        self.pos += 2
        out: dict[str, Any] = {}
        while True:
            self.skip_ws()
            if self.pos >= self.n:
                return out
            if self.data[self.pos:self.pos + 2] == b">>":
                self.pos += 2
                return out
            if self.data[self.pos] != 0x2F:
                # Skip unexpected token to avoid an infinite loop on damaged input.
                self.pos += 1
                continue
            key = str(self._parse_name())
            val = self.parse_value(depth + 1)
            if val == b"R":
                val = None
            out[key] = val


def _resolve(value: Any, objects: dict[int, _PdfObject]) -> Any:
    seen: set[int] = set()
    while isinstance(value, _Ref) and value.num not in seen:
        seen.add(value.num)
        obj = objects.get(value.num)
        if obj is None:
            return None
        value = obj.value
    return value


def _resolve_dict(value: Any, objects: dict[int, _PdfObject]) -> dict[str, Any]:
    value = _resolve(value, objects)
    return value if isinstance(value, dict) else {}


def _names(value: Any) -> list[str]:
    if isinstance(value, _Name):
        return [str(value)]
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [str(v) for v in value if isinstance(v, (str, _Name))]
    return []


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _decode_flate(data: bytes | memoryview, cap: int) -> bytes:
    out = bytearray()
    dec = zlib.decompressobj()
    chunks = [data] if isinstance(data, (bytes, memoryview)) else [bytes(data)]
    try:
        for chunk in chunks:
            piece = dec.decompress(chunk, cap + 1 - len(out))
            out.extend(piece)
            if len(out) > cap:
                _refuse("stream")
            tail = dec.unconsumed_tail
            while tail:
                piece = dec.decompress(tail, cap + 1 - len(out))
                out.extend(piece)
                if len(out) > cap:
                    _refuse("stream")
                tail = dec.unconsumed_tail
        piece = dec.flush(cap + 1 - len(out))
        out.extend(piece)
        if len(out) > cap:
            _refuse("stream")
    except zlib.error as exc:
        raise PdfLimitError("damaged") from exc
    return bytes(out)


def _decode_asciihex(data: bytes | memoryview, cap: int) -> bytes:
    out = bytearray()
    high: int | None = None
    for b in data:
        if b in b"\x00\t\n\f\r ":
            continue
        if b == 0x3E:  # >
            break
        try:
            v = int(chr(b), 16)
        except ValueError as exc:
            raise PdfLimitError("damaged") from exc
        if high is None:
            high = v
        else:
            out.append((high << 4) | v)
            high = None
            if len(out) > cap:
                _refuse("stream")
    if high is not None:
        out.append(high << 4)
        if len(out) > cap:
            _refuse("stream")
    return bytes(out)


def _decode_ascii85(data: bytes | memoryview, cap: int) -> bytes:
    out = bytearray()
    group: list[int] = []
    for b in data:
        if b in b"\x00\t\n\f\r ":
            continue
        if b == 0x7E:  # ~> terminator
            break
        if b == 0x7A and not group:  # z
            out.extend(b"\x00\x00\x00\x00")
            if len(out) > cap:
                _refuse("stream")
            continue
        if b < 0x21 or b > 0x75:
            raise PdfLimitError("damaged")
        group.append(b - 33)
        if len(group) == 5:
            val = 0
            for g in group:
                val = val * 85 + g
            out.extend(val.to_bytes(4, "big"))
            group.clear()
            if len(out) > cap:
                _refuse("stream")
    if group:
        count = len(group)
        group += [84] * (5 - count)
        val = 0
        for g in group:
            val = val * 85 + g
        decoded = val.to_bytes(4, "big")
        out.extend(decoded[: count - 1])
    if len(out) > cap:
        _refuse("stream")
    return bytes(out)


def _decode_runlength(data: bytes | memoryview, cap: int) -> bytes:
    out = bytearray()
    i = 0
    n = len(data)
    while i < n:
        length = data[i]
        i += 1
        if length == 128:
            break
        if length < 128:
            count = length + 1
            out.extend(data[i:i + count])
            i += count
        elif i < n:
            out.extend(bytes([data[i]]) * (257 - length))
            i += 1
        if len(out) > cap:
            _refuse("stream")
    return bytes(out)


def _decode_lzw(data: bytes | memoryview, cap: int, early_change: int = 1) -> bytes:
    out = bytearray()
    bitpos = 0
    nbytes = len(data)
    code_size = 9
    table: list[bytes] = [bytes([i]) for i in range(256)] + [b"", b""]
    next_code = 258
    prev: bytes | None = None

    def read_code(width: int) -> int | None:
        nonlocal bitpos
        if (bitpos + width) > nbytes * 8:
            return None
        value = 0
        for _ in range(width):
            byte = data[bitpos >> 3]
            bit = (byte >> (7 - (bitpos & 7))) & 1
            value = (value << 1) | bit
            bitpos += 1
        return value

    while True:
        code = read_code(code_size)
        if code is None or code == 257:
            break
        if code == 256:
            table = [bytes([i]) for i in range(256)] + [b"", b""]
            next_code = 258
            code_size = 9
            prev = None
            continue
        if code < len(table):
            entry = table[code]
        elif code == next_code and prev is not None:
            entry = prev + prev[:1]
        else:
            raise PdfLimitError("damaged")
        out.extend(entry)
        if len(out) > cap:
            _refuse("stream")
        if prev is not None and next_code < 4096:
            table.append(prev + entry[:1])
            next_code += 1
            if next_code + early_change >= (1 << code_size) and code_size < 12:
                code_size += 1
        prev = entry
    return bytes(out)


def _apply_predictor(data: bytes, parms: dict[str, Any]) -> bytes:
    predictor = _as_int(parms.get("Predictor")) or 1
    if len(data) > 4 * 1024 * 1024:
        # Size caps already counted the unpacked bytes; predictor rows only shrink them.
        return data
    if predictor == 1:
        return data
    colors = _as_int(parms.get("Colors")) or 1
    bits = _as_int(parms.get("BitsPerComponent")) or 8
    columns = _as_int(parms.get("Columns")) or 1
    if predictor == 2:  # TIFF predictor 2: we only need a size check, size is unchanged
        return data
    if predictor < 10 or predictor > 15:
        return data
    bpp = max(1, (colors * bits + 7) // 8)
    row_bytes = (columns * colors * bits + 7) // 8
    stride = row_bytes + 1
    if row_bytes <= 0 or stride <= 0 or len(data) <= row_bytes:
        return data
    rows = len(data) // stride
    if rows <= 0:
        return data
    # Undo PNG row filters only when the result size is bounded (same as data minus filter bytes).
    out = bytearray()
    prev = bytearray(row_bytes)
    for r in range(rows):
        off = r * stride
        ftype = data[off]
        row = bytearray(data[off + 1:off + 1 + row_bytes])
        if len(row) < row_bytes:
            row.extend(b"\x00" * (row_bytes - len(row)))
        if ftype == 0:
            pass
        elif ftype == 1:
            for i in range(bpp, row_bytes):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif ftype == 2:
            for i in range(row_bytes):
                row[i] = (row[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(row_bytes):
                left = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(row_bytes):
                a = row[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                row[i] = (row[i] + pr) & 0xFF
        else:
            return data
        out.extend(row)
        prev = row
        if len(out) > MAX_PDF_STREAM_BYTES:
            _refuse("stream")
    return bytes(out)


def _decode_filters(
    raw: bytes | memoryview,
    filters: list[str],
    parms_list: list[dict[str, Any]],
    cap: int,
    *,
    image_dims: tuple[int, int, int] | None = None,
) -> bytes:
    data: bytes | memoryview = raw
    is_image = False
    if any(filt in _IMAGE_FILTERS for filt in filters):
        is_image = True
    if not filters:
        if len(raw) > cap:
            _refuse("stream")
        return bytes(raw)
    if len(filters) == 1 and is_image:
        # Encoded image data is not expanded by the text extractor; count its bytes.
        if image_dims is not None:
            w, h, components = image_dims
            if (
                w <= 0
                or h <= 0
                or w > MAX_IMAGE_DIMENSION
                or h > MAX_IMAGE_DIMENSION
                or w * h > MAX_IMAGE_PIXELS
                or w * h * max(1, components) > MAX_IMAGE_BYTES
            ):
                _refuse("image")
        if len(raw) > cap:
            _refuse("stream")
        return bytes(raw)
    for index, filt in enumerate(filters):
        parms = parms_list[index] if index < len(parms_list) else {}
        if not isinstance(parms, dict):
            parms = {}
        if filt in _IMAGE_FILTERS:
            is_image = True
            if image_dims is not None:
                w, h, components = image_dims
                if (
                    w <= 0
                    or h <= 0
                    or w > MAX_IMAGE_DIMENSION
                    or h > MAX_IMAGE_DIMENSION
                    or w * h > MAX_IMAGE_PIXELS
                    or w * h * max(1, components) > MAX_IMAGE_BYTES
                ):
                    _refuse("image")
            # Encoded image data is not expanded in memory by the text extractor; count its bytes.
            if isinstance(data, memoryview):
                size = len(data)
            else:
                size = len(data)
            if size > cap:
                _refuse("stream")
            return bytes(data) if not isinstance(data, bytes) else data
        if filt in _FLATE:
            out = _decode_flate(data, cap)
            out = _apply_predictor(out, parms)
        elif filt in _ASCIIHEX:
            out = _decode_asciihex(data, cap)
        elif filt in _ASCII85:
            out = _decode_ascii85(data, cap)
        elif filt in _RUNLENGTH:
            out = _decode_runlength(data, cap)
        elif filt in _LZW:
            early = _as_int(parms.get("EarlyChange"))
            out = _decode_lzw(data, cap, 1 if early is None else early)
            out = _apply_predictor(out, parms)
        else:
            _refuse(f"filter:{filt}")
        if len(out) > cap:
            _refuse("stream")
        data = out
    if is_image:
        return bytes(data) if not isinstance(data, bytes) else data
    return bytes(data) if not isinstance(data, bytes) else data


def _extract_stream_span(
    data: bytes, pos: int, length: Any, objects: dict[int, _PdfObject]
) -> tuple[int, int] | None:
    p = _Parser(data, pos)
    p.skip_ws()
    if not bytes(data[p.pos:p.pos + 6]) == b"stream":
        return None
    start = p.pos + 6
    if data[start:start + 2] == b"\r\n":
        start += 2
    elif data[start:start + 1] in (b"\n", b"\r"):
        start += 1
    declared = _as_int(length)
    if isinstance(length, _Ref):
        obj = objects.get(length.num)
        if obj is not None:
            declared = _as_int(obj.value)
    if declared is not None and 0 <= declared <= len(data) - start:
        end = start + declared
        after = data[end:end + 32].lstrip(b"\x00\t\n\f\r ")
        if after.startswith(b"endstream"):
            return start, end
    found = data.find(b"endstream", start)
    if found < 0:
        return None
    end = found
    while end > start and data[end - 1] in b"\r\n":
        end -= 1
    return start, end


def _parse_trailer_dict(data: bytes, objects: dict[int, _PdfObject]) -> dict[str, Any] | None:
    idx = data.rfind(b"trailer")
    if idx < 0:
        return None
    p = _Parser(data, idx + 7)
    try:
        val = p.parse_value()
    except Exception:  # noqa: BLE001
        return None
    return val if isinstance(val, dict) else None


def pdf_is_encrypted(data: bytes) -> bool:
    """True when the PDF carries an encryption dictionary (checked by a child parser instead)."""
    if b"/Encrypt" not in data:
        return False
    # Avoid matching text inside a compressed stream: look outside all stream bodies.
    pos = 0
    pieces = []
    while True:
        idx = data.find(b"stream", pos)
        if idx < 0:
            pieces.append(data[pos:])
            break
        pieces.append(data[pos:idx])
        end = data.find(b"endstream", idx)
        if end < 0:
            break
        pos = end + 9
    head = b"\n".join(pieces)
    return b"/Encrypt" in head


def _resolve_stream_decode(
    data: bytes,
    objects: dict[int, _PdfObject],
    obj: _PdfObject,
    remaining: int,
) -> bytes:
    assert obj.stream is not None
    d = obj.value if isinstance(obj.value, dict) else {}
    filters = _names(d.get("Filter") or d.get("F"))
    raw_parms = _resolve(d.get("DecodeParms") or d.get("DP"), objects)
    if isinstance(raw_parms, list):
        parms_list = [
            _resolve_dict(p, objects) if p is not None else {} for p in raw_parms
        ]
    elif isinstance(raw_parms, dict):
        parms_list = [raw_parms]
    else:
        parms_list = []
    cap = min(MAX_PDF_STREAM_BYTES, remaining)
    if cap <= 0:
        _refuse("total")
    raw = memoryview(data)[obj.stream[0]:obj.stream[1]]
    image_dims = None
    if d.get("Subtype") == _Name("Image"):
        width = _as_int(_resolve(d.get("Width"), objects)) or 0
        height = _as_int(_resolve(d.get("Height"), objects)) or 0
        bpc = _as_int(_resolve(d.get("BitsPerComponent"), objects)) or 8
        cs = _resolve(d.get("ColorSpace"), objects)
        components = 1
        if isinstance(cs, _Name) and str(cs) in ("DeviceRGB", "RGB", "CalRGB"):
            components = 3
        elif isinstance(cs, _Name) and str(cs) in ("DeviceCMYK", "CMYK"):
            components = 4
        elif isinstance(cs, _Name) and str(cs) == "DeviceGray":
            components = 1
        elif isinstance(cs, list) and cs:
            if str(cs[0]) in ("DeviceRGB", "CalRGB"):
                components = 3
            elif str(cs[0]) in ("DeviceCMYK",):
                components = 4
            elif str(cs[0]) == "Indexed" and len(cs) >= 2:
                components = 1
        image_dims = (width, height, max(1, (bpc * components + 7) // 8))
    decoded = _decode_filters(raw, filters, parms_list, cap, image_dims=image_dims)
    if len(decoded) > cap:
        _refuse("stream")
    return decoded


def _resource_xobjects(
    resources: Any, objects: dict[int, _PdfObject]
) -> dict[str, _Ref]:
    res = _resolve_dict(resources, objects)
    xobj = _resolve_dict(res.get("XObject"), objects)
    out: dict[str, _Ref] = {}
    for name, value in xobj.items():
        if isinstance(value, _Ref):
            out[str(name)] = value
    return out


def _form_expansion(
    form_id: int,
    forms: dict[int, tuple[bytes, dict[str, _Ref]]],
    memo: dict[int, int],
    visiting: set[int],
) -> int:
    if form_id in memo:
        return memo[form_id]
    if form_id in visiting:
        _refuse("form-cycle")
    if len(visiting) > MAX_PDF_FORM_DEPTH:
        _refuse("form-depth")
    visiting.add(form_id)
    content, xobjects = forms.get(form_id, (b"", {}))
    total = 1
    for match in _DO_RE.finditer(content):
        name = match.group(1).decode("latin1", "replace")
        ref = xobjects.get(name)
        if ref is not None and ref.num in forms:
            total += _form_expansion(ref.num, forms, memo, visiting)
        else:
            total += 1
        if total > MAX_PDF_FORM_EXPANSION:
            _refuse("form-expansion")
    visiting.discard(form_id)
    memo[form_id] = total
    return total


def _page_tree_depth(
    conn: Any,
    objects: dict[int, _PdfObject],
) -> int:
    root = _resolve_dict(conn.get("Root"), objects) if isinstance(conn, dict) else {}
    if not root:
        for obj in objects.values():
            if isinstance(obj.value, dict) and obj.value.get("Type") == _Name("Catalog"):
                root = obj.value
                break
    pages = root.get("Pages")
    if not isinstance(pages, _Ref):
        return 0
    seen: set[int] = set()

    def walk(ref: _Ref, depth: int) -> int:
        if depth > MAX_PDF_DICT_DEPTH:
            _refuse("page-depth")
        if ref.num in seen:
            _refuse("page-cycle")
        seen.add(ref.num)
        node = _resolve_dict(ref, objects)
        kids = _resolve(node.get("Kids"), objects)
        best = depth
        if isinstance(kids, list):
            for kid in kids:
                if isinstance(kid, _Ref):
                    best = max(best, walk(kid, depth + 1))
        return best

    return walk(pages, 1)


def check_pdf_limits(data: bytes) -> None:
    """Refuse a hostile or over-limit PDF with one plain ingestion error, before parsing it."""
    if not data:
        return
    objects: dict[int, _PdfObject] = {}
    top_count = 0
    pos = 0
    n = len(data)
    while pos < n:
        match = _OBJ_RE.search(data, pos)
        if match is None:
            break
        num = int(match.group(1))
        gen = int(match.group(2))
        top_count += 1
        if top_count + len(objects) > MAX_PDF_OBJECTS:
            _refuse("objects")
        parser = _Parser(data, match.end())
        try:
            value = parser.parse_value()
        except PdfLimitError:
            raise
        except Exception:  # noqa: BLE001 - damaged object; keep looking for obvious bombs
            value = None
        stream = None
        if isinstance(value, dict):
            stream = _extract_stream_span(data, parser.pos, value.get("Length"), objects)
        if num not in objects:
            objects[num] = _PdfObject(num=num, gen=gen, value=value, stream=stream)
        if stream is not None:
            end = data.find(b"endstream", stream[1])
            pos = end + 9 if end >= 0 else n
        else:
            obj_end = data.find(b"endobj", parser.pos)
            pos = obj_end + 6 if obj_end >= 0 else max(parser.pos, match.end())

    trailer = _parse_trailer_dict(data, objects)
    total_unpacked = 0
    forms: dict[int, tuple[bytes, dict[str, _Ref]]] = {}
    form_memo: dict[int, int] = {}
    draw_operations = 0
    page_count = 0

    # Object streams may hold page/resource dictionaries; decode them first (within the same
    # unpacked budget), then parse the objects inside them.
    for obj in list(objects.values()):
        if not isinstance(obj.value, dict):
            continue
        if obj.stream is None:
            continue
        if obj.value.get("Type") != _Name("ObjStm"):
            continue
        decoded = _resolve_stream_decode(data, objects, obj, MAX_PDF_TOTAL_BYTES - total_unpacked)
        total_unpacked += len(decoded)
        if total_unpacked > MAX_PDF_TOTAL_BYTES:
            _refuse("total")
        obj.decoded = decoded
        n_objs = _as_int(_resolve(obj.value.get("N"), objects)) or 0
        first = _as_int(_resolve(obj.value.get("First"), objects)) or 0
        if n_objs < 0 or n_objs > MAX_PDF_OBJECTS or first < 0 or first > len(decoded):
            _refuse("objects")
        header = _Parser(decoded[:first])
        pairs: list[tuple[int, int]] = []
        for _ in range(n_objs):
            num_val = header.parse_value()
            off_val = header.parse_value()
            if isinstance(num_val, int) and isinstance(off_val, int):
                pairs.append((num_val, off_val))
        for idx, (num, offset) in enumerate(pairs):
            if len(objects) >= MAX_PDF_OBJECTS:
                _refuse("objects")
            start = first + offset
            end = first + pairs[idx + 1][1] if idx + 1 < len(pairs) else len(decoded)
            if start < first or start >= len(decoded):
                continue
            parser = _Parser(decoded[:max(start, end)], start)
            try:
                value = parser.parse_value()
            except Exception:  # noqa: BLE001
                continue
            if num not in objects:
                objects[num] = _PdfObject(num=num, gen=0, value=value)
    for obj in list(objects.values()):
        if obj.stream is not None and obj.decoded is not None and isinstance(obj.value, dict):
            if obj.value.get("Type") == _Name("ObjStm"):
                continue
        d = obj.value if isinstance(obj.value, dict) else {}
        if d.get("Type") == _Name("Page"):
            page_count += 1
            if page_count > MAX_PDF_PAGES:
                _refuse("pages")
        if obj.stream is None:
            continue
        remaining = MAX_PDF_TOTAL_BYTES - total_unpacked
        decoded = _resolve_stream_decode(data, objects, obj, remaining)
        total_unpacked += len(decoded)
        if total_unpacked > MAX_PDF_TOTAL_BYTES:
            _refuse("total")
        if d.get("Type") == _Name("XRef"):
            obj.decoded = decoded
            continue
        if d.get("Subtype") == _Name("Form"):
            forms[obj.num] = (decoded, _resource_xobjects(d.get("Resources"), objects))
            obj.decoded = decoded
        elif obj.decoded is None or len(decoded) <= 4 * 1024 * 1024:
            # Count form draws in content streams without keeping large decoded content in memory.
            draw_operations += len(_DO_RE.findall(decoded))
            if draw_operations > MAX_PDF_DRAW_OPERATIONS:
                _refuse("draws")
    if trailer is not None or objects:
        _page_tree_depth(trailer or {}, objects)
    for form_id in list(forms):
        _form_expansion(form_id, forms, form_memo, set())


__all__ = ["PDF_REFUSAL", "check_pdf_limits", "pdf_is_encrypted"]
