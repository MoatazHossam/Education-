"""Reader for Android binary XML (AXML), the format of AndroidManifest.xml inside an APK.

Pure Python, bounded and defensive: every offset is checked, malformed input raises ``AxmlError`` (callers turn it
into a recorded limitation). Only what a manifest needs is decoded: the string pool, the attribute resource-ID map
and start/end element chunks with their attributes. Format: Android's ResourceTypes.h (ResChunk_header,
ResStringPool_header, ResXMLTree_node, ResXMLTree_attrExt, ResXMLTree_attribute, Res_value).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

RES_STRING_POOL_TYPE = 0x0001
RES_XML_TYPE = 0x0003
RES_XML_START_ELEMENT_TYPE = 0x0102
RES_XML_END_ELEMENT_TYPE = 0x0103
RES_XML_RESOURCE_MAP_TYPE = 0x0180
UTF8_FLAG = 1 << 8
NO_INDEX = 0xFFFFFFFF
MAX_MANIFEST_BYTES = 8 * 1024 * 1024
MAX_ELEMENTS = 50_000
ANDROID_NS = "http://schemas.android.com/apk/res/android"

# Public framework attribute IDs (android.R.attr), used when a shrunk manifest has empty attribute-name strings.
ATTR_IDS = {
    0x01010003: "name", 0x01010006: "permission", 0x01010010: "exported", 0x0101000F: "debuggable",
    0x0101021B: "versionCode", 0x0101021C: "versionName", 0x0101020C: "minSdkVersion", 0x01010270: "targetSdkVersion",
    0x01010271: "maxSdkVersion", 0x01010280: "allowBackup", 0x010104EC: "usesCleartextTraffic",
    0x01010527: "networkSecurityConfig", 0x01010009: "protectionLevel", 0x01010018: "authorities",
}

# Res_value data types
TYPE_REFERENCE = 0x01
TYPE_STRING = 0x03
TYPE_FLOAT = 0x04
TYPE_INT_DEC = 0x10
TYPE_INT_HEX = 0x11
TYPE_INT_BOOLEAN = 0x12


class AxmlError(ValueError):
    """The data is not valid Android binary XML (or exceeds the safety limits)."""


@dataclass
class Element:
    name: str
    attrs: dict[str, str] = field(default_factory=dict)  # attribute name (without namespace) -> decoded value
    depth: int = 0


def _u16(b: bytes, o: int) -> int:
    if o + 2 > len(b):
        raise AxmlError("truncated data")
    return struct.unpack_from("<H", b, o)[0]


def _u32(b: bytes, o: int) -> int:
    if o + 4 > len(b):
        raise AxmlError("truncated data")
    return struct.unpack_from("<I", b, o)[0]


def _string_pool(b: bytes, start: int) -> list[str]:
    header_size, size = _u16(b, start + 2), _u32(b, start + 4)
    count, flags, strings_start = _u32(b, start + 8), _u32(b, start + 16), _u32(b, start + 20)
    if start + size > len(b) or count > 1_000_000 or header_size < 28:
        raise AxmlError("invalid string pool")
    utf8 = bool(flags & UTF8_FLAG)
    base = start + strings_start
    out: list[str] = []
    for i in range(count):
        o = base + _u32(b, start + header_size + i * 4)
        if o >= start + size:
            raise AxmlError("string offset outside the pool")
        if utf8:
            n = b[o]  # utf16 length (skipped), 1 or 2 bytes
            o += 2 if n & 0x80 else 1
            n = b[o]
            if n & 0x80:
                n = ((n & 0x7F) << 8) | b[o + 1]
                o += 2
            else:
                o += 1
            if o + n > len(b):
                raise AxmlError("truncated UTF-8 string")
            out.append(b[o:o + n].decode("utf-8", errors="replace"))
        else:
            n = _u16(b, o)
            o += 2
            if n & 0x8000:
                n = ((n & 0x7FFF) << 16) | _u16(b, o)
                o += 2
            if o + n * 2 > len(b):
                raise AxmlError("truncated UTF-16 string")
            out.append(b[o:o + n * 2].decode("utf-16-le", errors="replace"))
    return out


def _value(strings: list[str], raw: int, dtype: int, data: int) -> str:
    if raw != NO_INDEX and raw < len(strings):
        return strings[raw]
    if dtype == TYPE_STRING and data < len(strings):
        return strings[data]
    if dtype == TYPE_INT_BOOLEAN:
        return "true" if data else "false"
    if dtype == TYPE_INT_DEC:
        return str(struct.unpack("<i", struct.pack("<I", data))[0])
    if dtype == TYPE_INT_HEX:
        return f"0x{data:08x}"
    if dtype == TYPE_REFERENCE:
        return f"@0x{data:08x}"
    if dtype == TYPE_FLOAT:
        return repr(struct.unpack("<f", struct.pack("<I", data))[0])
    return str(data)


def parse_axml(data: bytes) -> list[Element]:
    """Elements in document order with their nesting depth. Raises AxmlError on invalid input."""
    try:
        return _parse(data)
    except (IndexError, struct.error) as exc:
        raise AxmlError(f"truncated or malformed data: {exc}") from exc


def _parse(data: bytes) -> list[Element]:
    if len(data) > MAX_MANIFEST_BYTES:
        raise AxmlError("manifest larger than the safety limit")
    if len(data) < 8 or _u16(data, 0) != RES_XML_TYPE:
        raise AxmlError("not Android binary XML (missing RES_XML_TYPE header)")
    strings: list[str] = []
    res_ids: list[int] = []
    elements: list[Element] = []
    depth = 0
    o = _u16(data, 2)
    end = min(_u32(data, 4), len(data))
    while o + 8 <= end:
        ctype, csize = _u16(data, o), _u32(data, o + 4)
        if csize < 8 or o + csize > end:
            raise AxmlError(f"invalid chunk size at offset {o}")
        if ctype == RES_STRING_POOL_TYPE:
            strings = _string_pool(data, o)
        elif ctype == RES_XML_RESOURCE_MAP_TYPE:
            hsize = _u16(data, o + 2)
            res_ids = [_u32(data, p) for p in range(o + hsize, o + csize, 4)]
        elif ctype == RES_XML_START_ELEMENT_TYPE:
            ext = o + _u16(data, o + 2)  # ResXMLTree_attrExt follows the node header
            name_idx = _u32(data, ext + 4)
            attr_start, attr_size, attr_count = _u16(data, ext + 8), _u16(data, ext + 10), _u16(data, ext + 12)
            el = Element(strings[name_idx] if name_idx < len(strings) else "", depth=depth)
            for i in range(attr_count):
                a = ext + attr_start + i * attr_size
                if a + 20 > o + csize:
                    raise AxmlError("attribute outside its element chunk")
                aname_idx, raw = _u32(data, a + 4), _u32(data, a + 8)
                dtype, adata = data[a + 15], _u32(data, a + 16)
                aname = strings[aname_idx] if aname_idx < len(strings) else ""
                if not aname and aname_idx < len(res_ids):
                    aname = ATTR_IDS.get(res_ids[aname_idx], aname)
                if aname:
                    el.attrs[aname] = _value(strings, raw, dtype, adata)
            elements.append(el)
            if len(elements) > MAX_ELEMENTS:
                raise AxmlError("too many elements")
            depth += 1
        elif ctype == RES_XML_END_ELEMENT_TYPE:
            depth = max(0, depth - 1)
        o += csize
    if not elements:
        raise AxmlError("no XML elements found")
    return elements
