"""Single-pass content sniffing: SHA-256, size, binary/text, encoding and line count.

Used while extracting (the bytes are hashed as they are written) and when inventorying a directory.
Memory use is bounded: only the first 64 KiB are kept for encoding detection.
"""

from __future__ import annotations

import codecs
import hashlib
from dataclasses import dataclass
from pathlib import Path

SNIFF_BYTES = 64 * 1024
_TEXT_CONTROL_OK = {7, 8, 9, 10, 11, 12, 13, 27}

BOMS = [
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
]


@dataclass
class SniffResult:
    sha256: str
    size: int
    is_binary: bool
    encoding: str | None
    line_count: int | None


class StreamSniffer:
    def __init__(self) -> None:
        self._sha = hashlib.sha256()
        self._size = 0
        self._head = bytearray()
        self._newlines = 0
        self._last_byte: int | None = None
        self._tail = b""
        self._utf8 = codecs.getincrementaldecoder("utf-8")()
        self._utf8_ok = True
        self._ascii_only = True

    def feed(self, chunk: bytes) -> None:
        if not chunk:
            return
        self._sha.update(chunk)
        self._size += len(chunk)
        if len(self._head) < SNIFF_BYTES:
            self._head += chunk[: SNIFF_BYTES - len(self._head)]
        self._newlines += chunk.count(b"\n")
        self._last_byte = chunk[-1]
        self._tail = (self._tail + chunk[-4:])[-4:]
        if self._utf8_ok:
            if self._ascii_only and not chunk.isascii():
                self._ascii_only = False
            if not self._ascii_only:
                try:
                    self._utf8.decode(chunk)
                except UnicodeDecodeError:
                    self._utf8_ok = False

    def result(self) -> SniffResult:
        head = bytes(self._head)
        encoding: str | None = None
        bom_enc = next((enc for bom, enc in BOMS if head.startswith(bom)), None)
        if self._size == 0:
            return SniffResult(self._sha.hexdigest(), 0, False, "empty", 0)
        if bom_enc:
            is_binary = False
            encoding = bom_enc
        else:
            is_binary = _looks_binary(head)
            if not is_binary:
                if self._utf8_ok:
                    try:
                        self._utf8.decode(b"", final=True)
                    except UnicodeDecodeError:
                        self._utf8_ok = False
                if self._ascii_only and self._utf8_ok:
                    encoding = "ascii"
                elif self._utf8_ok:
                    encoding = "utf-8"
                else:
                    encoding = _guess_legacy_encoding(head)
        lines: int | None = None
        if not is_binary:
            if encoding in ("utf-16", "utf-32"):
                ends_nl = self._tail.endswith((b"\n\x00", b"\x00\n", b"\n\x00\x00\x00", b"\x00\x00\x00\n"))
            else:
                ends_nl = self._last_byte == 10
            lines = self._newlines + (0 if ends_nl else 1)
        return SniffResult(self._sha.hexdigest(), self._size, is_binary, encoding, lines)


def _looks_binary(head: bytes) -> bool:
    if not head:
        return False
    sample = head[:8192]
    if b"\x00" in sample:
        return True
    ctrl = sum(1 for b in sample if b < 32 and b not in _TEXT_CONTROL_OK)
    return ctrl / max(1, len(sample)) > 0.10


def _guess_legacy_encoding(head: bytes) -> str:
    try:
        from charset_normalizer import from_bytes

        best = from_bytes(head).best()
        if best is not None and best.encoding:
            return best.encoding
    except Exception:  # pragma: no cover - library failure falls back below
        pass
    return "cp1252"


def sniff_file(path: Path, chunk_size: int = 1024 * 1024) -> SniffResult:
    sn = StreamSniffer()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            sn.feed(chunk)
    return sn.result()


def read_text(path: Path, encoding: str | None, max_bytes: int) -> tuple[str, bool]:
    """Read a text file for analysis. Returns (text, truncated)."""
    with open(path, "rb") as fh:
        data = fh.read(max_bytes + 1)
    truncated = len(data) > max_bytes
    if truncated:
        data = data[:max_bytes]
    enc = encoding if encoding and encoding not in ("ascii", "empty") else "utf-8"
    try:
        text = data.decode(enc, errors="replace")
    except LookupError:
        text = data.decode("utf-8", errors="replace")
    if text.startswith("﻿"):
        text = text[1:]
    return text, truncated
