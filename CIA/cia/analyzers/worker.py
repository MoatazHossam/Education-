"""Per-file analysis executed inside worker processes.

For one file: read (size-capped) -> language analyzer -> line metrics -> security text scan ->
file-level quality rules -> similarity signature. Every stage is isolated: a failure in one stage
marks the file *partially* analysed (with the reason) instead of losing the other results.
"""

from __future__ import annotations

import hashlib
import json
import time
import traceback
from typing import Any

from cia import __version__
from cia.analyzers.base import FileAnalysisResult, FileTask, LanguageResult
from cia.analyzers.linecount import count_lines
from cia.analyzers.registry import get_analyzer
from cia.core.config import CIASettings
from cia.core.constants import AnalysisStatus, Method
from cia.inventory.sniff import read_text
from cia.similarity import signature as sigmod

_SETTINGS: CIASettings | None = None


def init_worker(settings_dict: dict[str, Any]) -> None:
    """ProcessPool initializer: rebuild settings once per worker process."""
    global _SETTINGS
    _SETTINGS = CIASettings.model_validate(settings_dict)


def _settings() -> CIASettings:
    global _SETTINGS
    if _SETTINGS is None:
        _SETTINGS = CIASettings()
    return _SETTINGS


def _security_module():
    try:
        from cia.security import scanner

        return scanner
    except ImportError:
        return None


def _quality_module():
    try:
        from cia.quality import file_rules

        return file_rules
    except ImportError:
        return None


def pipeline_version(language: str | None) -> str:
    """Version string of everything that influences a cached result for this language."""
    an, fallback = get_analyzer(language)
    sec = _security_module()
    q = _quality_module()
    s = _settings().analysis
    thresholds = json.dumps(
        [s.long_function_lines, s.high_complexity, s.very_high_complexity, s.deep_nesting, s.long_file_lines,
         s.max_function_params, s.min_shingles_for_similarity, s.max_line_length_for_patterns],
    )
    parts = [
        f"cia:{__version__}",
        f"{an.name}:{an.version}{'(fallback)' if fallback else ''}",
        f"sec:{getattr(sec, 'SCANNER_VERSION', 'none')}",
        f"q:{getattr(q, 'RULES_VERSION', 'none')}",
        f"sig:{sigmod.VERSION}",
        hashlib.sha1(thresholds.encode()).hexdigest()[:8],
    ]
    return "|".join(parts)


def cache_key(task: FileTask) -> str | None:
    if not task.sha256:
        return None
    ver = hashlib.sha1(pipeline_version(task.language).encode()).hexdigest()[:16]
    name = task.filename.lower()
    return f"{task.sha256}:{task.language}:{hashlib.sha1(name.encode('utf-8', 'replace')).hexdigest()[:10]}:{int(task.is_test)}:{ver}"


def analyze_file(task: FileTask) -> FileAnalysisResult:
    settings = _settings()
    t0 = time.perf_counter()
    an, is_fallback = get_analyzer(task.language)
    res = FileAnalysisResult(file_id=task.file_id, status=AnalysisStatus.ANALYZED, method=Method.PARSER, analyzer=f"{an.name}@{an.version}")
    try:
        text, truncated = read_text_for(task, settings)
    except OSError as exc:
        res.status = AnalysisStatus.FAILED
        res.method = Method.NONE
        res.error = f"cannot read file: {exc}"
        return res
    if truncated:
        res.notes.append(f"content truncated at analysis.max_source_file_bytes ({settings.analysis.max_source_file_bytes})")
    if is_fallback:
        res.notes.append(f"dedicated analyzer for {task.language} unavailable; generic analyzer used")
    partial = truncated or is_fallback
    lang: LanguageResult | None = None
    try:
        lang = an.analyze(text, task, settings)
    except (RecursionError, MemoryError) as exc:
        partial = True
        res.notes.append(f"{an.name} analyzer aborted ({type(exc).__name__}); generic fallback used")
    except Exception as exc:  # analyzer bug or unparseable input: keep going with the generic analyzer
        partial = True
        res.notes.append(f"{an.name} analyzer error: {type(exc).__name__}: {str(exc)[:200]}")
    if lang is None:
        try:
            generic, _ = get_analyzer(None)
            lang = generic.analyze(text, task, settings)
            lang.method = Method.PATTERN
        except Exception as exc:  # pragma: no cover - generic analyzer is defensive
            lang = LanguageResult(method=Method.NONE, partial=True, notes=[f"generic analyzer error: {exc}"])
    res.method = lang.method
    res.notes.extend(lang.notes)
    if lang.partial:
        partial = True
    res.symbols, res.imports, res.components, res.quality = lang.symbols, lang.imports, lang.components, list(lang.quality)
    res.metrics = dict(lang.metrics)
    total, code, comment, blank = count_lines(text, task.language)
    res.line_count = total
    res.code_lines = lang.code_lines if lang.code_lines is not None else code
    res.comment_lines = lang.comment_lines if lang.comment_lines is not None else comment
    res.blank_lines = lang.blank_lines if lang.blank_lines is not None else blank
    lines = text.splitlines()
    sec = _security_module()
    if sec is not None:
        try:
            if hasattr(sec, "scan_text_with_notes"):
                res.security, sec_notes = sec.scan_text_with_notes(text, lines, task, settings)
                if sec_notes:
                    # e.g. time budget reached or over-long lines only partly scanned: never claim a full scan
                    partial = True
                    res.notes.extend(sec_notes)
            else:
                res.security = sec.scan_text(text, lines, task, settings)
        except Exception as exc:
            partial = True
            res.notes.append(f"security scan error: {type(exc).__name__}: {str(exc)[:200]}")
    else:
        partial = True
        res.notes.append("security scanner module unavailable")
    q = _quality_module()
    if q is not None:
        try:
            res.quality.extend(
                q.evaluate(task, lang, {"total": total, "code": res.code_lines, "comment": res.comment_lines, "blank": blank}, settings)
            )
        except Exception as exc:
            partial = True
            res.notes.append(f"quality rules error: {type(exc).__name__}: {str(exc)[:200]}")
    if settings.analysis.similarity_enabled and task.file_type in ("source", "script", "database", "markup"):
        try:
            res.signature, res.shingles = sigmod.compute_signature(text, settings.analysis.min_shingles_for_similarity)
        except Exception as exc:  # pragma: no cover
            res.notes.append(f"signature error: {exc}")
    if partial:
        res.status = AnalysisStatus.PARTIAL
    res.elapsed_ms = (time.perf_counter() - t0) * 1000
    return res


def read_text_for(task: FileTask, settings: CIASettings) -> tuple[str, bool]:
    return read_text(__import__("pathlib").Path(task.abs_path), task.encoding, settings.analysis.max_source_file_bytes)


def analyze_batch(tasks: list[FileTask]) -> list[FileAnalysisResult]:
    out: list[FileAnalysisResult] = []
    for t in tasks:
        try:
            out.append(analyze_file(t))
        except Exception as exc:  # last-resort guard: one file never kills the batch
            out.append(
                FileAnalysisResult(
                    file_id=t.file_id,
                    status=AnalysisStatus.FAILED,
                    method=Method.NONE,
                    analyzer="worker",
                    error=f"unexpected error: {type(exc).__name__}: {exc}; {traceback.format_exc(limit=2)[-300:]}",
                )
            )
    return out
