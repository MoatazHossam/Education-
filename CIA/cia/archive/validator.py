"""Archive validation (no extraction).

Reads only the ZIP central directory and decides, per entry, whether it may be extracted.
Whole-archive limits (file count, total size, overall compression ratio, free disk space) make the
archive invalid; per-entry problems block only that entry. Nothing is silently skipped: every
blocked / encrypted / unsupported entry gets a recorded reason.
"""

from __future__ import annotations

import os
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterator

from cia.archive.safety import (
    SUPPORTED_COMPRESSION,
    CollisionTracker,
    check_member_name,
    compression_name,
    is_encrypted,
    is_symlink,
)
from cia.core.config import ArchiveLimits
from cia.core.constants import ExtractionStatus

NESTED_ARCHIVE_EXTS = {".zip"}
OTHER_ARCHIVE_EXTS = {
    ".7z",
    ".rar",
    ".tar",
    ".gz",
    ".tgz",
    ".bz2",
    ".xz",
    ".tbz2",
    ".txz",
    ".zst",
    ".cab",
    ".iso",
}
ZIP_CONTAINER_EXTS = {".jar", ".war", ".ear", ".apk", ".aar", ".nupkg", ".whl", ".vsix", ".xpi", ".egg"}


@dataclass
class EntryDecision:
    index: int
    name: str
    safe_path: str
    is_dir: bool
    size: int
    compressed_size: int
    crc: int
    compression: str
    date_time: tuple[int, ...] | None
    status: str  # pending (= will extract) or a final ExtractionStatus
    reason: str | None = None
    flags: list[str] = field(default_factory=list)
    nested_archive: str | None = None  # "zip" | "unsupported" | "zip-container"


@dataclass
class ValidationSummary:
    path: str
    size_bytes: int
    is_zip: bool = False
    is_zip64: bool = False
    status: str = "pending"  # valid | valid_with_warnings | invalid
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    entry_count: int = 0
    file_entries: int = 0
    dir_entries: int = 0
    declared_uncompressed: int = 0
    compressed_total: int = 0
    blocked: int = 0
    encrypted: int = 0
    unsupported_compression: int = 0
    duplicates: int = 0
    symlinks: int = 0
    suspicious_names: int = 0
    nested_archives: int = 0
    unsupported_nested_archives: int = 0
    overlapping_entries: int = 0
    comment: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def detect_zip64(path: Path) -> bool:
    """True if the archive has a ZIP64 end-of-central-directory locator."""
    size = path.stat().st_size
    tail = min(size, 70 * 1024)
    with open(path, "rb") as fh:
        fh.seek(size - tail)
        data = fh.read(tail)
    return b"PK\x06\x07" in data


def _overlaps(infos: list[zipfile.ZipInfo]) -> set[int]:
    """Indices of entries whose compressed data overlaps the next local header (zip-bomb technique)."""
    order = sorted(range(len(infos)), key=lambda i: infos[i].header_offset)
    bad: set[int] = set()
    for a, b in zip(order, order[1:]):
        ia, ib = infos[a], infos[b]
        if ia.is_dir() and ia.compress_size == 0:
            continue
        # A local header is at least 30 bytes plus the file name.
        name_enc = "utf-8" if ia.flag_bits & 0x800 else "cp437"
        min_end = ia.header_offset + 30 + len(ia.orig_filename.encode(name_enc, "replace")) + ia.compress_size
        if ib.header_offset == ia.header_offset or min_end > ib.header_offset + 4:
            bad.add(a)
            bad.add(b)
    return bad


def validate_zip(
    path: Path,
    limits: ArchiveLimits,
    dest_dir: Path | None = None,
    check_disk: bool = True,
) -> tuple[ValidationSummary, list[EntryDecision]]:
    """Validate a ZIP archive. Returns the summary and one decision per entry (in infolist order)."""
    summary = ValidationSummary(path=str(path), size_bytes=path.stat().st_size if path.exists() else 0)
    decisions: list[EntryDecision] = []
    if not path.exists():
        summary.status = "invalid"
        summary.errors.append("file does not exist")
        return summary, decisions
    if summary.size_bytes > limits.max_archive_size_bytes:
        summary.status = "invalid"
        summary.errors.append(f"archive size {summary.size_bytes} exceeds limits.max_archive_size_bytes ({limits.max_archive_size_bytes})")
        return summary, decisions
    if summary.size_bytes == 0:
        summary.status = "invalid"
        summary.errors.append("archive is empty (0 bytes)")
        return summary, decisions
    if not zipfile.is_zipfile(path):
        summary.status = "invalid"
        summary.errors.append("not a ZIP archive or its central directory is missing/corrupt")
        return summary, decisions
    summary.is_zip = True
    try:
        summary.is_zip64 = detect_zip64(path)
    except OSError:
        summary.warnings.append("could not determine ZIP64 status")
    try:
        zf = zipfile.ZipFile(path, "r", allowZip64=True)
    except (zipfile.BadZipFile, OSError, NotImplementedError, ValueError) as exc:
        summary.status = "invalid"
        summary.errors.append(f"cannot open archive: {exc}")
        return summary, decisions
    with zf:
        infos = zf.infolist()
        summary.comment = (zf.comment or b"").decode("utf-8", "replace")[:500]
        summary.entry_count = len(infos)
        if summary.entry_count == 0:
            summary.warnings.append("archive contains no entries")
        if summary.entry_count > limits.max_file_count:
            summary.status = "invalid"
            summary.errors.append(f"{summary.entry_count} entries exceed limits.max_file_count ({limits.max_file_count})")
            return summary, decisions
        overlapping = _overlaps(infos) if infos else set()
        tracker = CollisionTracker()
        for idx, info in enumerate(infos):
            decisions.append(_decide(idx, info, limits, tracker, overlapping, summary))
    # Whole-archive limits apply to what would actually be written: entries already blocked individually
    # (e.g. one highly compressed file over the per-entry ratio) are never extracted.
    total = sum(d.size for d in decisions if d.status in (ExtractionStatus.PENDING, ExtractionStatus.DUPLICATE_PATH) and not d.is_dir)
    if total > limits.max_total_uncompressed_bytes:
        summary.errors.append(
            f"declared uncompressed size {total} exceeds limits.max_total_uncompressed_bytes ({limits.max_total_uncompressed_bytes})"
        )
    if summary.size_bytes and total / summary.size_bytes > limits.max_total_compression_ratio and total > limits.ratio_check_min_bytes:
        summary.errors.append(
            f"overall compression ratio {total / summary.size_bytes:.0f}:1 exceeds limits.max_total_compression_ratio "
            f"({limits.max_total_compression_ratio:.0f}:1) - possible zip bomb"
        )
    if check_disk and dest_dir is not None and not summary.errors:
        from cia.core.resources import disk_free_bytes

        try:
            free = disk_free_bytes(dest_dir)
            planned = sum(d.size for d in decisions if d.status == ExtractionStatus.PENDING and not d.is_dir)
            if free - planned < limits.free_space_margin_bytes:
                summary.errors.append(
                    f"not enough free disk space at {dest_dir}: {free} bytes free, {planned} needed plus a "
                    f"{limits.free_space_margin_bytes}-byte safety margin"
                )
        except OSError as exc:
            summary.warnings.append(f"could not check free disk space: {exc}")
    if summary.overlapping_entries:
        summary.warnings.append(f"{summary.overlapping_entries} entries have overlapping data (blocked)")
    if summary.errors:
        summary.status = "invalid"
    elif summary.warnings or summary.blocked or summary.encrypted or summary.unsupported_compression or summary.duplicates:
        summary.status = "valid_with_warnings"
    else:
        summary.status = "valid"
    return summary, decisions


def _decide(
    idx: int,
    info: zipfile.ZipInfo,
    limits: ArchiveLimits,
    tracker: CollisionTracker,
    overlapping: set[int],
    summary: ValidationSummary,
) -> EntryDecision:
    is_dir = info.is_dir()
    nc = check_member_name(info.filename, limits.max_path_depth, limits.max_path_length)
    d = EntryDecision(
        index=idx,
        name=info.filename,
        safe_path=nc.safe_path,
        is_dir=is_dir,
        size=info.file_size,
        compressed_size=info.compress_size,
        crc=info.CRC,
        compression=compression_name(info),
        date_time=tuple(info.date_time) if info.date_time else None,
        status=ExtractionStatus.PENDING,
        flags=list(nc.flags),
    )
    if is_dir:
        summary.dir_entries += 1
    else:
        summary.file_entries += 1
        summary.declared_uncompressed += info.file_size
        summary.compressed_total += info.compress_size
    if any(f.startswith("suspicious") for f in nc.flags):
        summary.suspicious_names += 1

    def block(status: str, reason: str) -> EntryDecision:
        d.status = status
        d.reason = reason
        if status == ExtractionStatus.BLOCKED:
            summary.blocked += 1
        return d

    if nc.blocked:
        return block(ExtractionStatus.BLOCKED, f"unsafe entry name: {nc.block_reason}")
    if is_symlink(info):
        summary.symlinks += 1
        return block(ExtractionStatus.BLOCKED, "symbolic link entry (never materialised; link escape protection)")
    if idx in overlapping:
        summary.overlapping_entries += 1
        return block(ExtractionStatus.BLOCKED, "entry data overlaps another entry (zip-bomb technique)")
    if is_dir:
        return d
    if is_encrypted(info):
        summary.encrypted += 1
        d.status = ExtractionStatus.ENCRYPTED
        d.reason = "entry is encrypted; no password supplied (content not readable)"
        return d
    if info.compress_type not in SUPPORTED_COMPRESSION:
        summary.unsupported_compression += 1
        d.status = ExtractionStatus.FAILED
        d.reason = f"unsupported compression method '{d.compression}'"
        return d
    if info.file_size > limits.max_file_size_bytes:
        return block(ExtractionStatus.BLOCKED, f"entry size {info.file_size} exceeds limits.max_file_size_bytes ({limits.max_file_size_bytes})")
    if info.file_size >= limits.ratio_check_min_bytes:
        ratio = info.file_size / max(1, info.compress_size)
        if ratio > limits.max_compression_ratio:
            return block(
                ExtractionStatus.BLOCKED,
                f"compression ratio {ratio:.0f}:1 exceeds limits.max_compression_ratio ({limits.max_compression_ratio:.0f}:1)",
            )
    final_path, dup_of, problem = tracker.register(nc.safe_path)
    if dup_of is not None:
        summary.duplicates += 1
        d.status = ExtractionStatus.DUPLICATE_PATH
        d.reason = "duplicate entry name in archive; first occurrence extracted, this one hashed but not written"
        return d
    if problem:
        return block(ExtractionStatus.BLOCKED, f"path conflict: {problem}")
    if final_path != nc.safe_path:
        d.flags.append(f"case-insensitive name collision (would overwrite on Windows); stored as {final_path}")
        d.safe_path = final_path
    ext = os.path.splitext(final_path.lower())[1]
    if ext in NESTED_ARCHIVE_EXTS:
        d.nested_archive = "zip"
        summary.nested_archives += 1
    elif ext in OTHER_ARCHIVE_EXTS:
        d.nested_archive = "unsupported"
        summary.unsupported_nested_archives += 1
    elif ext in ZIP_CONTAINER_EXTS:
        d.nested_archive = "zip-container"
    return d


def iter_entry_rows(decisions: list[EntryDecision]) -> Iterator[EntryDecision]:
    for d in decisions:
        if not d.is_dir:
            yield d
