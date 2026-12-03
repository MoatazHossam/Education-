"""Content signatures for near-duplicate detection.

One-permutation MinHash (OPH) over token 5-shingles with rotation densification:
* one CRC32 per shingle (fast, deterministic across processes and platforms),
* NUM_BINS minimum values -> 128-byte signature,
* the fraction of equal bins estimates the Jaccard similarity of the shingle sets.
Comments/whitespace differences are reduced by tokenising identifiers, numbers and operators.
"""

from __future__ import annotations

import re
import struct
import zlib

VERSION = "oph-1"
NUM_BINS = 32
SHINGLE = 5
_EMPTY = 0xFFFFFFFF
_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|\d+|[^\sA-Za-z0-9_]")
_LINE_COMMENT_RE = re.compile(r"(?m)^\s*(#|//|--).*$")


def tokens(text: str) -> list[str]:
    text = _LINE_COMMENT_RE.sub("", text)
    return _TOKEN_RE.findall(text)


def compute_signature(text: str, min_shingles: int = 30) -> tuple[bytes | None, int]:
    toks = tokens(text)
    n = len(toks) - SHINGLE + 1
    if n < min_shingles:
        return None, max(n, 0)
    bins = [_EMPTY] * NUM_BINS
    seen = 0
    for i in range(n):
        h = zlib.crc32("\x1f".join(toks[i : i + SHINGLE]).encode("utf-8", "surrogatepass"))
        b = h % NUM_BINS
        v = h // NUM_BINS
        if v < bins[b]:
            bins[b] = v
        seen += 1
    # Rotation densification: empty bins borrow from the next non-empty bin (with an offset).
    if _EMPTY in bins:
        filled = [i for i, v in enumerate(bins) if v != _EMPTY]
        if not filled:
            return None, seen
        for i in range(NUM_BINS):
            if bins[i] == _EMPTY:
                j = next((k for k in filled if k > i), filled[0])
                bins[i] = (bins[j] + (j - i) % NUM_BINS * 0x9E3779B1) & 0x7FFFFFFF
    return struct.pack(f">{NUM_BINS}I", *bins), seen


def unpack(sig: bytes) -> tuple[int, ...]:
    return struct.unpack(f">{NUM_BINS}I", sig)


def estimate_jaccard(a: bytes, b: bytes) -> float:
    ua, ub = unpack(a), unpack(b)
    return sum(1 for x, y in zip(ua, ub) if x == y) / NUM_BINS


def lsh_bands(sig: bytes, bands: int = 8) -> list[bytes]:
    rows = NUM_BINS // bands
    size = rows * 4
    return [bytes([i]) + sig[i * size : (i + 1) * size] for i in range(bands)]
