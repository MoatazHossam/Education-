"""Analysis eligibility policy.

Decides, for every inventoried file, whether its *content* should be analysed and, if not, why.
Inventory (existence, size, hash) is recorded for every file regardless of this decision.
"""

from __future__ import annotations

from dataclasses import dataclass

from cia.core.config import AnalysisSettings
from cia.core.constants import AnalysisStatus, Eligibility, ExtractionStatus
from cia.inventory.filetypes import ANALYZABLE_LANGUAGES, TypeInfo, is_test_path, matches_any


@dataclass
class PolicyDecision:
    eligibility: str
    status: str
    reason: str | None
    is_vendor: bool
    is_generated: bool
    is_test: bool


def vendor_component(rel_path: str, excluded_names: set[str], venv_roots: set[str] | None = None) -> str | None:
    parts = rel_path.split("/")[:-1]
    for i, part in enumerate(parts):
        if part.lower() in excluded_names:
            return part
        if venv_roots and "/".join(parts[: i + 1]) in venv_roots:
            return part + " (virtual environment)"
    return None


def decide(
    rel_path: str,
    tinfo: TypeInfo,
    size: int,
    is_binary: bool | None,
    line_count: int | None,
    extraction_status: str,
    settings: AnalysisSettings,
    excluded_names: set[str],
    venv_roots: set[str] | None = None,
) -> PolicyDecision:
    filename = rel_path.rsplit("/", 1)[-1]
    is_test = is_test_path(rel_path)
    vendor = vendor_component(rel_path, excluded_names, venv_roots)
    generated = matches_any(filename, settings.generated_file_patterns)

    def out(elig: str, status: str, reason: str | None) -> PolicyDecision:
        return PolicyDecision(elig, status, reason, vendor is not None, generated, is_test)

    if extraction_status == ExtractionStatus.BLOCKED:
        return out(Eligibility.INELIGIBLE, AnalysisStatus.EXCLUDED, "extraction blocked by safety policy")
    if extraction_status == ExtractionStatus.ENCRYPTED:
        return out(Eligibility.INELIGIBLE, AnalysisStatus.METADATA_ONLY, "encrypted archive entry; only header metadata available")
    if extraction_status == ExtractionStatus.FAILED:
        return out(Eligibility.INELIGIBLE, AnalysisStatus.FAILED, "extraction failed")
    if extraction_status == ExtractionStatus.DUPLICATE_PATH:
        return out(Eligibility.INELIGIBLE, AnalysisStatus.EXCLUDED, "duplicate archive path (first occurrence analysed)")
    if vendor is not None and not settings.analyze_excluded_dirs:
        return out(
            Eligibility.INELIGIBLE,
            AnalysisStatus.EXCLUDED,
            f"inside excluded directory '{vendor}' (analysis.excluded_dir_names); inventoried only",
        )
    if generated and not settings.analyze_generated_files:
        return out(Eligibility.INELIGIBLE, AnalysisStatus.EXCLUDED, "generated/lock file pattern (analysis.generated_file_patterns)")
    if is_binary:
        return out(Eligibility.INELIGIBLE, AnalysisStatus.METADATA_ONLY, f"binary content ({tinfo.file_type}); no content analyzer applies")
    if tinfo.language is None or tinfo.language not in ANALYZABLE_LANGUAGES:
        what = f"file type '{tinfo.extension or filename}'"
        return out(Eligibility.INELIGIBLE, AnalysisStatus.METADATA_ONLY, f"no content analyzer for {what}")
    if size > settings.max_source_file_bytes:
        return out(
            Eligibility.INELIGIBLE,
            AnalysisStatus.EXCLUDED,
            f"size {size} bytes exceeds analysis.max_source_file_bytes ({settings.max_source_file_bytes})",
        )
    if line_count is not None and line_count > settings.max_source_file_lines:
        return out(
            Eligibility.INELIGIBLE,
            AnalysisStatus.EXCLUDED,
            f"{line_count} lines exceed analysis.max_source_file_lines ({settings.max_source_file_lines})",
        )
    return out(Eligibility.ELIGIBLE, AnalysisStatus.PENDING, None)
