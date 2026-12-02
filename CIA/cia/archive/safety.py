"""Path safety for archive extraction.

Every archive member name is checked before anything is written. The rules protect against
Zip Slip (``../``), absolute paths, Windows drive/UNC paths, symbolic links, names that Windows
cannot represent and names designed to mislead (bidi overrides, double extensions).
"""

from __future__ import annotations

import os
import re
import stat
import unicodedata
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
WINDOWS_INVALID_CHARS = set('<>:"|?*')
BIDI_CHARS = {"‪", "‫", "‬", "‭", "‮", "⁦", "⁧", "⁨", "⁩", "‎", "‏"}
EXECUTABLE_EXTS = {".exe", ".scr", ".com", ".bat", ".cmd", ".pif", ".vbs", ".js", ".jse", ".wsf", ".ps1", ".msi", ".dll", ".lnk", ".hta", ".jar"}
DOCUMENT_EXTS = {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".txt", ".jpg", ".jpeg", ".png", ".gif", ".zip", ".mp3", ".mp4"}
_DRIVE_RE = re.compile(r"^[A-Za-z]:")

SUPPORTED_COMPRESSION = {
    zipfile.ZIP_STORED: "stored",
    zipfile.ZIP_DEFLATED: "deflated",
    zipfile.ZIP_BZIP2: "bzip2",
    zipfile.ZIP_LZMA: "lzma",
}
COMPRESSION_NAMES = {
    0: "stored",
    1: "shrunk",
    6: "imploded",
    8: "deflated",
    9: "deflate64",
    12: "bzip2",
    14: "lzma",
    93: "zstd",
    95: "xz",
    98: "ppmd",
    99: "aes-encrypted",
}


@dataclass
class NameCheck:
    original: str
    safe_parts: list[str] = field(default_factory=list)
    blocked: bool = False
    block_reason: str | None = None
    flags: list[str] = field(default_factory=list)  # suspicious-name / sanitisation notes

    @property
    def safe_path(self) -> str:
        return "/".join(self.safe_parts)


def check_member_name(name: str, max_depth: int = 64, max_length: int = 1024) -> NameCheck:
    """Validate and sanitise one archive member name (forward or back slashes)."""
    res = NameCheck(original=name)
    if not name or not name.strip("/\\"):
        res.blocked, res.block_reason = True, "empty entry name"
        return res
    if "\x00" in name:
        res.blocked, res.block_reason = True, "NUL character in entry name"
        return res
    # Absolute, UNC and drive-qualified paths are refused outright (not silently re-rooted).
    if name.startswith(("/", "\\")):
        res.blocked, res.block_reason = True, "absolute path in entry name"
        return res
    if _DRIVE_RE.match(name):
        res.blocked, res.block_reason = True, "Windows drive path in entry name"
        return res
    normalized = unicodedata.normalize("NFC", name)
    if normalized != name:
        res.flags.append("unicode name normalised to NFC")
    parts_raw = re.split(r"[\\/]+", normalized)
    if "\\" in name:
        res.flags.append("backslash path separators")
    parts: list[str] = []
    for raw in parts_raw:
        if raw in ("", "."):
            continue
        if raw == "..":
            res.blocked, res.block_reason = True, "path traversal ('..') in entry name"
            return res
        part = raw
        if any(ch in BIDI_CHARS for ch in part):
            res.flags.append("suspicious: bidirectional control character in name")
            part = "".join(ch for ch in part if ch not in BIDI_CHARS)
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in part):
            res.flags.append("control characters replaced")
            part = "".join("_" if (ord(ch) < 32 or ord(ch) == 127) else ch for ch in part)
        if any(ch in WINDOWS_INVALID_CHARS for ch in part):
            res.flags.append("characters invalid on Windows replaced")
            part = "".join("_" if ch in WINDOWS_INVALID_CHARS else ch for ch in part)
        stripped = part.rstrip(" .")
        if stripped != part:
            res.flags.append("trailing dots/spaces removed (invalid on Windows)")
            part = stripped or "_"
        if part.lstrip() != part:
            res.flags.append("suspicious: leading whitespace in name")
        stem = part.split(".")[0].upper()
        if stem in WINDOWS_RESERVED:
            res.flags.append(f"Windows reserved name '{stem}' renamed")
            part = "_" + part
        if part == "..":  # produced by sanitisation (e.g. '.. ' -> '..')
            res.blocked, res.block_reason = True, "path traversal ('..') after sanitisation"
            return res
        parts.append(part)
    if not parts:
        res.blocked, res.block_reason = True, "entry name resolves to the extraction root"
        return res
    if len(parts) > max_depth:
        res.blocked, res.block_reason = True, f"directory depth {len(parts)} exceeds limit {max_depth}"
        return res
    joined = "/".join(parts)
    if len(joined) > max_length:
        res.blocked, res.block_reason = True, f"path length {len(joined)} exceeds limit {max_length}"
        return res
    if any(len(p.encode("utf-8")) > 255 for p in parts):
        res.blocked, res.block_reason = True, "a path component is longer than 255 bytes"
        return res
    # Misleading double extensions such as invoice.pdf.exe
    leaf = parts[-1].lower()
    suffixes = [s for s in Path(leaf).suffixes if 1 < len(s) <= 6]
    if len(suffixes) >= 2 and suffixes[-1] in EXECUTABLE_EXTS and suffixes[-2] in DOCUMENT_EXTS:
        res.flags.append("suspicious: double extension disguising an executable")
    if leaf.endswith((".exe", ".dll", ".scr", ".msi", ".com")):
        res.flags.append("executable binary (never executed by CIA)")
    res.safe_parts = parts
    return res


def is_symlink(info: zipfile.ZipInfo) -> bool:
    mode = (info.external_attr >> 16) & 0xFFFF
    return info.create_system == 3 and stat.S_ISLNK(mode)


def is_encrypted(info: zipfile.ZipInfo) -> bool:
    return bool(info.flag_bits & 0x1)


def compression_name(info: zipfile.ZipInfo) -> str:
    return COMPRESSION_NAMES.get(info.compress_type, f"method-{info.compress_type}")


def ensure_within(root: Path, target: Path) -> bool:
    """Defence in depth: the resolved target must stay inside the resolved root."""
    root_r = os.path.realpath(root)
    tgt_r = os.path.realpath(target)
    try:
        return os.path.commonpath([root_r, tgt_r]) == root_r
    except ValueError:  # different drives on Windows
        return False


def long_path(p: Path) -> str:
    """On Windows, use the extended-length prefix so paths longer than 260 chars work."""
    s = str(p)
    if os.name == "nt":
        s = os.path.abspath(s)
        if not s.startswith("\\\\?\\"):
            if s.startswith("\\\\"):
                return "\\\\?\\UNC\\" + s[2:]
            return "\\\\?\\" + s
    return s


class CollisionTracker:
    """Detects duplicate names, case-insensitive collisions (fatal on Windows) and file/dir clashes."""

    def __init__(self) -> None:
        self._files: dict[str, str] = {}  # casefolded path -> path as written
        self._dirs: set[str] = set()  # casefolded directory paths
        self._case_counter: dict[str, int] = {}

    def register(self, path: str) -> tuple[str, str | None, str | None]:
        """Return (final_path, duplicate_of, problem).

        * ``duplicate_of`` is set when the exact same name was already registered.
        * ``problem`` describes a non-recoverable clash (file vs. directory).
        * Case-only collisions are resolved by renaming the later entry.
        """
        key = path.casefold()
        if key in self._files:
            existing = self._files[key]
            if existing == path:
                return path, existing, None
            n = self._case_counter.get(key, 1) + 1
            self._case_counter[key] = n
            p = Path(path)
            new_path = str(p.with_name(f"{p.stem}~cia-case{n}{p.suffix}")).replace("\\", "/")
            self._files[new_path.casefold()] = new_path
            self._add_dirs(new_path)
            return new_path, None, None
        if key in self._dirs:
            return path, None, "a directory with the same name already exists"
        parts = key.split("/")
        for i in range(1, len(parts)):
            if "/".join(parts[:i]) in self._files:
                return path, None, "a parent path component is a file in this archive"
        self._files[key] = path
        self._add_dirs(path)
        return path, None, None

    def _add_dirs(self, path: str) -> None:
        parts = path.casefold().split("/")
        for i in range(1, len(parts)):
            self._dirs.add("/".join(parts[:i]))
