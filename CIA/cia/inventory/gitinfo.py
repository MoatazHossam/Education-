"""Read-only Git metadata without running ``git``.

Running git inside an untrusted repository can execute code (``core.fsmonitor``, hooks, filters), so
CIA parses the on-disk format directly:

* ``.git/index`` (versions 2, 3 and 4) -> set of tracked paths,
* ``HEAD``, ``refs/``, ``packed-refs`` -> current branch and commit id,
* ``config`` -> remote URLs (credentials embedded in URLs are masked),
* ``logs/HEAD`` (reflog) -> timestamp of the most recent recorded activity.
"""

from __future__ import annotations

import configparser
import re
import struct
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from cia.core.masking import redact_line


@dataclass
class GitRepoInfo:
    root: str  # rel path of the work tree root ("" = extraction root)
    git_dir: str
    branch: str | None = None
    head_commit: str | None = None
    remotes: dict[str, str] = field(default_factory=dict)
    last_activity: datetime | None = None
    reflog_entries: int = 0
    index_version: int | None = None
    tracked_count: int = 0
    tracked: set[str] = field(default_factory=set)
    errors: list[str] = field(default_factory=list)
    is_bare: bool = False

    def to_json(self) -> dict:
        return {
            "root": self.root,
            "branch": self.branch,
            "head_commit": self.head_commit,
            "remotes": self.remotes,
            "last_activity": self.last_activity.isoformat() if self.last_activity else None,
            "reflog_entries": self.reflog_entries,
            "index_version": self.index_version,
            "tracked_count": self.tracked_count,
            "errors": self.errors,
        }


def parse_index(data: bytes) -> tuple[int, list[str]]:
    """Parse a Git index file and return (version, paths)."""
    if len(data) < 12 or data[:4] != b"DIRC":
        raise ValueError("not a git index (missing DIRC signature)")
    version, count = struct.unpack(">II", data[4:12])
    if version not in (2, 3, 4):
        raise ValueError(f"unsupported git index version {version}")
    pos = 12
    paths: list[str] = []
    prev = b""
    for _ in range(count):
        start = pos
        if pos + 62 > len(data):
            raise ValueError("truncated git index entry")
        flags = struct.unpack(">H", data[pos + 60 : pos + 62])[0]
        pos += 62
        if version >= 3 and flags & 0x4000:
            pos += 2  # extended flags
        if version == 4:
            # variable-length integer: number of bytes to strip from the previous path
            strip = 0
            byte = data[pos]
            pos += 1
            strip = byte & 0x7F
            while byte & 0x80:
                byte = data[pos]
                pos += 1
                strip = ((strip + 1) << 7) | (byte & 0x7F)
            end = data.index(b"\x00", pos)
            name = (prev[: len(prev) - strip] if strip else prev) + data[pos:end]
            pos = end + 1
        else:
            end = data.index(b"\x00", pos)
            name = data[pos:end]
            entry_len = end - start + 1
            pos = start + ((entry_len + 7) // 8) * 8 if version != 4 else end + 1
            # entries are NUL-padded to a multiple of 8 bytes
        prev = name
        paths.append(name.decode("utf-8", "replace"))
    return version, paths


def _read_text(p: Path, limit: int = 1_000_000) -> str | None:
    try:
        with open(p, "rb") as fh:
            return fh.read(limit).decode("utf-8", "replace")
    except OSError:
        return None


def _resolve_ref(git_dir: Path, ref: str) -> str | None:
    loose = git_dir / Path(*ref.split("/"))
    txt = _read_text(loose, 200)
    if txt and re.fullmatch(r"[0-9a-f]{40,64}\s*", txt):
        return txt.strip()
    packed = _read_text(git_dir / "packed-refs")
    if packed:
        for line in packed.splitlines():
            parts = line.strip().split(" ", 1)
            if len(parts) == 2 and parts[1] == ref and re.fullmatch(r"[0-9a-f]{40,64}", parts[0]):
                return parts[0]
    return None


def mask_url(url: str) -> str:
    return redact_line(url)


def read_repo(extraction_root: Path, worktree_rel: str, git_dir_rel: str) -> GitRepoInfo:
    info = GitRepoInfo(root=worktree_rel, git_dir=git_dir_rel)
    git_dir = extraction_root / Path(*git_dir_rel.split("/")) if git_dir_rel else extraction_root
    head = _read_text(git_dir / "HEAD", 500)
    if head:
        head = head.strip()
        if head.startswith("ref:"):
            ref = head[4:].strip()
            info.branch = ref.removeprefix("refs/heads/")
            info.head_commit = _resolve_ref(git_dir, ref)
        elif re.fullmatch(r"[0-9a-f]{40,64}", head):
            info.head_commit = head
            info.branch = "(detached HEAD)"
    cfg_txt = _read_text(git_dir / "config", 200_000)
    if cfg_txt:
        cp = configparser.RawConfigParser(strict=False)
        try:
            cp.read_string(cfg_txt)
            for section in cp.sections():
                m = re.match(r'remote\s+"(.+)"', section)
                if m and cp.has_option(section, "url"):
                    info.remotes[m.group(1)] = mask_url(cp.get(section, "url"))
                if section == "core" and cp.has_option(section, "bare"):
                    info.is_bare = cp.get(section, "bare").strip().lower() == "true"
        except (configparser.Error, ValueError) as exc:
            info.errors.append(f"config unreadable: {exc}")
    reflog = _read_text(git_dir / "logs" / "HEAD", 50_000_000)
    if reflog:
        lines = [ln for ln in reflog.splitlines() if ln.strip()]
        info.reflog_entries = len(lines)
        for ln in reversed(lines):
            m = re.search(r">\s+(\d{9,11})\s+[+-]\d{4}", ln)
            if m:
                info.last_activity = datetime.fromtimestamp(int(m.group(1)), tz=timezone.utc).replace(tzinfo=None)
                break
    idx = git_dir / "index"
    if idx.exists():
        try:
            with open(idx, "rb") as fh:
                data = fh.read()
            info.index_version, paths = parse_index(data)
            info.tracked = set(paths)
            info.tracked_count = len(paths)
        except (OSError, ValueError, IndexError, struct.error) as exc:
            info.errors.append(f"index unreadable: {exc}")
    else:
        info.errors.append("no index file (bare repository or nothing staged)")
    return info


def find_git_dirs(rel_paths: list[str]) -> list[tuple[str, str]]:
    """Return (worktree_rel, git_dir_rel) for every ``.git`` directory containing a HEAD file."""
    found: dict[str, str] = {}
    for p in rel_paths:
        if p.endswith("/.git/HEAD") or p == ".git/HEAD":
            git_dir = p[: -len("/HEAD")]
            worktree = git_dir[: -len("/.git")] if git_dir.endswith("/.git") else ""
            if git_dir == ".git":
                worktree = ""
            found[git_dir] = worktree
    return sorted(((wt, gd) for gd, wt in found.items()), key=lambda x: (x[0].count("/"), x[0]))
