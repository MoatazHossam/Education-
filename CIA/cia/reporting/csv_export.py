"""CSV exports (full file inventory; used when the Excel row limit is reached). Formula-injection safe."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any, Iterable

from sqlalchemy.orm import Session

from cia.core.ids import file_uid
from cia.reporting.common import excel_safe
from cia.reporting.context import iter_files

FILE_COLUMNS = [
    "File ID", "Project ID", "Relative path", "Archive path", "Filename", "Extension", "File type", "Language", "Size (bytes)",
    "Compressed size", "SHA-256", "Last modified", "Git status", "Binary", "Encoding", "Lines", "Code lines", "Comment lines",
    "Blank lines", "Generated", "Vendor", "Test", "Nested depth", "Extraction status", "Extraction reason", "Inventory status",
    "Analysis eligibility", "Analysis status", "Exclusion reason", "Analysis method", "Analyzer", "Error",
]


def file_row(f: Any, project_uid: str) -> list[Any]:
    return [
        file_uid(f.id), project_uid, f.rel_path, f.archive_path, f.filename, f.extension, f.file_type, f.language, f.size_bytes,
        f.compressed_size, f.sha256, f.mtime, f.git_status, f.is_binary, f.encoding, f.line_count, f.code_lines, f.comment_lines,
        f.blank_lines, f.is_generated, f.is_vendor, f.is_test, f.nested_depth, f.extraction_status, f.extraction_reason,
        f.inventory_status, f.analysis_eligibility, f.analysis_status, f.exclusion_reason, f.analysis_method, f.analyzer, f.error,
    ]


def write_csv(path: Path, header: list[str], rows: Iterable[list[Any]]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        for r in rows:
            w.writerow(["" if v is None else excel_safe(v) for v in r])
            n += 1
    return n


def write_files_csv(session: Session, run_id: str, path: Path, project_uids: dict[int, str]) -> int:
    rows = (file_row(f, project_uids.get(f.project_id, "") if f.project_id else "") for f in iter_files(session, run_id))
    return write_csv(path, FILE_COLUMNS, rows)
