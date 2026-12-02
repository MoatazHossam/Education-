"""Pipeline phases: archive validation and streaming extraction (with nested archives)."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import time
import zipfile
import zlib
from datetime import datetime
from pathlib import Path

from sqlalchemy import func, select, update

from cia.archive.safety import ensure_within, long_path
from cia.archive.validator import EntryDecision, ValidationSummary, validate_zip
from cia.core.constants import AnalysisStatus, ExtractionStatus, InventoryStatus
from cia.core.errors import ArchiveValidationError, ExtractionTimeout
from cia.database.models import AnalysisRun, Archive, FileRecord
from cia.inventory.filetypes import split_ext
from cia.inventory.sniff import StreamSniffer
from cia.services.context import PipelineContext

NESTED_SUFFIX = ".extracted"


def sha256_file(path: Path, chunk: int = 4 * 1024 * 1024, cancel=None) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        n = 0
        while True:
            b = fh.read(chunk)
            if not b:
                break
            h.update(b)
            n += 1
            if cancel is not None and n % 16 == 0:
                cancel.check()
    return h.hexdigest()


def _dt(date_time: tuple[int, ...] | None) -> datetime | None:
    if not date_time:
        return None
    try:
        return datetime(*date_time[:6])
    except (TypeError, ValueError):
        return None


def _file_row(ctx: PipelineContext, archive_id: int, d: EntryDecision, rel_prefix: str, depth: int, container_id: int | None) -> dict:
    rel = (rel_prefix + d.safe_path) if d.safe_path else (rel_prefix + "[unsafe-name]/" + d.name.replace("\\", "/").replace("..", "__").lstrip("/")[:300])
    filename = rel.rsplit("/", 1)[-1]
    flags = list(d.flags)
    if d.nested_archive:
        flags.append(f"nested_archive:{d.nested_archive}")
    row = {
        "run_id": ctx.run_id,
        "archive_id": archive_id,
        "container_file_id": container_id,
        "entry_index": d.index,
        "rel_path": rel,
        "archive_path": d.name,
        "filename": filename,
        "extension": split_ext(filename),
        "size_bytes": d.size,
        "compressed_size": d.compressed_size,
        "crc32": d.crc,
        "mtime": _dt(d.date_time),
        "nested_depth": depth,
        "extraction_status": d.status,
        "extraction_reason": d.reason,
        "inventory_status": InventoryStatus.PENDING,
        "analysis_status": AnalysisStatus.PENDING,
        "flags_json": json.dumps(flags) if flags else None,
    }
    return row


def _record_validation(ctx: PipelineContext, summary: ValidationSummary, sha256: str | None, path: Path, depth: int,
                       parent_archive_id: int | None, container_file_id: int | None) -> int:
    with ctx.session() as s:
        arch = Archive(
            run_id=ctx.run_id,
            parent_archive_id=parent_archive_id,
            container_file_id=container_file_id,
            nested_depth=depth,
            path=str(path),
            filename=path.name,
            size_bytes=summary.size_bytes,
            sha256=sha256,
            mtime=datetime.fromtimestamp(path.stat().st_mtime) if path.exists() else None,
            entry_count=summary.entry_count,
            file_entry_count=summary.file_entries,
            dir_entry_count=summary.dir_entries,
            declared_uncompressed_bytes=summary.declared_uncompressed,
            is_zip64=summary.is_zip64,
            validation_status=summary.status,
            validation_json=json.dumps(summary.to_dict()),
        )
        s.add(arch)
        s.flush()
        return arch.id


def run_validation(ctx: PipelineContext) -> None:
    if ctx.source_kind != "zip":
        ctx.progress(message="directory input: no archive to validate", force=True)
        return
    path = ctx.source_path
    with ctx.session() as s:
        existing = s.execute(select(Archive).where(Archive.run_id == ctx.run_id, Archive.parent_archive_id.is_(None))).scalars().first()
        if existing is not None:
            # Interrupted after the archive row was written: start this phase again from scratch.
            s.execute(FileRecord.__table__.delete().where(FileRecord.run_id == ctx.run_id))
            s.delete(existing)
    ctx.progress(message="computing archive SHA-256", force=True)
    archive_sha = sha256_file(path, cancel=ctx.cancel)
    with ctx.session() as s:
        s.execute(
            update(AnalysisRun)
            .where(AnalysisRun.id == ctx.run_id)
            .values(source_sha256=archive_sha, source_size_bytes=path.stat().st_size, source_filename=path.name)
        )
    ctx.progress(message="reading central directory", force=True)
    ctx.extraction_root.mkdir(parents=True, exist_ok=True)
    summary, decisions = validate_zip(path, ctx.settings.limits, dest_dir=ctx.extraction_root)
    archive_id = _record_validation(ctx, summary, archive_sha, path, 0, None, None)
    for w in summary.warnings:
        ctx.event("warning", w, code="archive_warning")
    if summary.status == "invalid":
        for e in summary.errors:
            ctx.event("error", e, code="archive_invalid")
        raise ArchiveValidationError("archive validation failed: " + "; ".join(summary.errors))
    _insert_entries(ctx, archive_id, decisions, "", 0, None)
    ctx.progress(
        done=summary.entry_count,
        total=summary.entry_count,
        message=(
            f"{summary.file_entries} files, {summary.dir_entries} dirs, {summary.blocked} blocked, "
            f"{summary.encrypted} encrypted, {summary.duplicates} duplicate paths, zip64={summary.is_zip64}"
        ),
        force=True,
    )


def _insert_entries(ctx: PipelineContext, archive_id: int, decisions: list[EntryDecision], rel_prefix: str, depth: int,
                    container_id: int | None) -> None:
    batch: list[dict] = []
    events: list[dict] = []
    with ctx.session() as s:
        for d in decisions:
            if d.is_dir:
                if d.status == ExtractionStatus.BLOCKED:
                    events.append({"level": "warning", "code": "entry_blocked", "message": f"directory entry blocked: {d.reason}", "path": d.name[:500]})
                continue
            batch.append(_file_row(ctx, archive_id, d, rel_prefix, depth, container_id))
            if d.status in (ExtractionStatus.BLOCKED, ExtractionStatus.ENCRYPTED, ExtractionStatus.FAILED, ExtractionStatus.DUPLICATE_PATH):
                events.append({"level": "warning", "code": f"entry_{d.status}", "message": d.reason or d.status, "path": (rel_prefix + (d.safe_path or d.name))[:1000]})
            elif any(f.startswith("suspicious") for f in d.flags):
                events.append({"level": "warning", "code": "suspicious_name", "message": "; ".join(d.flags), "path": (rel_prefix + d.safe_path)[:1000]})
            if len(batch) >= ctx.settings.analysis.db_batch_size:
                ctx.bulk_insert(s, FileRecord, batch)
                batch = []
            if len(events) >= 2000:
                ctx.events_bulk(s, events)
                events = []
        ctx.bulk_insert(s, FileRecord, batch)
        ctx.events_bulk(s, events)


class _Budget:
    def __init__(self, ctx: PipelineContext) -> None:
        self.ctx = ctx
        self.start = time.monotonic()
        self.limit = ctx.settings.limits.max_extraction_seconds

    def check(self) -> None:
        self.ctx.cancel.check()
        if time.monotonic() - self.start > self.limit:
            raise ExtractionTimeout(f"extraction exceeded limits.max_extraction_seconds ({self.limit}s)")


def _extract_one(zf: zipfile.ZipFile, info: zipfile.ZipInfo, dest: Path | None, chunk_size: int, budget: _Budget,
                 max_bytes: int) -> tuple[dict, str | None]:
    """Stream one entry to ``dest`` (or only hash it when dest is None). Returns (update, error)."""
    sn = StreamSniffer()
    part = None
    written = 0
    try:
        with zf.open(info, "r") as src:
            fh = None
            if dest is not None:
                dest.parent.mkdir(parents=True, exist_ok=True)
                part = dest.with_name(dest.name + ".cia-part")
                fh = open(long_path(part), "wb")
            try:
                n = 0
                while True:
                    chunk = src.read(chunk_size)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > max_bytes or written > info.file_size:
                        raise ValueError(
                            f"entry produced more data ({written} bytes) than declared ({info.file_size}) or allowed ({max_bytes})"
                        )
                    sn.feed(chunk)
                    if fh is not None:
                        fh.write(chunk)
                    n += 1
                    if n % 64 == 0:
                        budget.check()
            finally:
                if fh is not None:
                    fh.close()
        if written != info.file_size:
            raise ValueError(f"size mismatch: wrote {written} bytes, header declares {info.file_size}")
        if dest is not None and part is not None:
            os.replace(long_path(part), long_path(dest))
            if info.date_time:
                try:
                    ts = time.mktime(tuple(info.date_time) + (0, 0, -1))
                    os.utime(long_path(dest), (ts, ts))
                except (OverflowError, ValueError, OSError):
                    pass
        r = sn.result()
        return {
            "sha256": r.sha256,
            "size_bytes": r.size,
            "is_binary": r.is_binary,
            "encoding": r.encoding,
            "line_count": r.line_count,
        }, None
    except OSError as exc:
        if part is not None and part.exists():
            try:
                part.unlink()
            except OSError:
                pass
        if exc.errno == errno.ENOSPC:
            raise
        return {}, f"I/O error: {exc}"
    except (zipfile.BadZipFile, zlib.error, EOFError, ValueError, NotImplementedError, RuntimeError) as exc:
        if part is not None and part.exists():
            try:
                part.unlink()
            except OSError:
                pass
        return {}, f"corrupt or unreadable entry: {exc}"


def _extract_archive(ctx: PipelineContext, archive_row: Archive, rel_prefix: str, budget: _Budget, progress_state: dict) -> None:
    chunk = ctx.settings.limits.chunk_size_bytes
    max_bytes = ctx.settings.limits.max_file_size_bytes
    path = Path(archive_row.path)
    with zipfile.ZipFile(path, "r", allowZip64=True) as zf:
        infos = zf.infolist()
        last_id = 0
        while True:
            with ctx.session() as s:
                rows = s.execute(
                    select(FileRecord.id, FileRecord.entry_index, FileRecord.rel_path, FileRecord.extraction_status)
                    .where(
                        FileRecord.run_id == ctx.run_id,
                        FileRecord.archive_id == archive_row.id,
                        FileRecord.id > last_id,
                        FileRecord.sha256.is_(None),
                        FileRecord.extraction_status.in_([ExtractionStatus.PENDING, ExtractionStatus.DUPLICATE_PATH]),
                    )
                    .order_by(FileRecord.id)
                    .limit(500)
                ).all()
            if not rows:
                break
            updates: list[dict] = []
            events: list[dict] = []
            flush_at = time.monotonic() + 2.0
            try:
                _extract_rows(ctx, zf, infos, rows, updates, events, chunk, budget, max_bytes, progress_state, flush_at)
            finally:
                # Persist what was extracted before a cancellation/time-out so a resume does not redo it.
                _flush(ctx, updates, events)
            ctx.progress(done=progress_state["done"], bytes_done=progress_state["bytes"])
            last_id = rows[-1][0]


def _extract_rows(ctx, zf, infos, rows, updates, events, chunk, budget, max_bytes, progress_state, flush_at) -> None:
    for fid, idx, rel, status in rows:
        budget.check()
        info = infos[idx]
        dest = None
        if status == ExtractionStatus.PENDING:
            dest = ctx.extraction_root / Path(*rel.split("/"))
            if not ensure_within(ctx.extraction_root, dest):
                updates.append({"id": fid, "extraction_status": ExtractionStatus.BLOCKED,
                                "extraction_reason": "resolved path escapes the extraction root"})
                events.append({"level": "warning", "code": "entry_blocked", "message": "resolved path escapes extraction root", "path": rel})
                continue
        upd, err = _extract_one(zf, info, dest, chunk, budget, max_bytes)
        row = {"id": fid}
        if err:
            row.update({"extraction_status": ExtractionStatus.FAILED, "extraction_reason": err})
            events.append({"level": "error", "code": "extraction_failed", "message": err, "path": rel})
        else:
            row.update(upd)
            if status == ExtractionStatus.PENDING:
                row["extraction_status"] = ExtractionStatus.EXTRACTED
        updates.append(row)
        progress_state["done"] += 1
        progress_state["bytes"] += info.file_size
        if time.monotonic() > flush_at:
            _flush(ctx, updates, events)
            updates.clear()
            events.clear()
            flush_at = time.monotonic() + 2.0
            ctx.progress(done=progress_state["done"], bytes_done=progress_state["bytes"])


def _flush(ctx: PipelineContext, updates: list[dict], events: list[dict]) -> None:
    if not updates and not events:
        return
    with ctx.session() as s:
        if updates:
            # Rows have heterogeneous keys; group by key set for executemany.
            groups: dict[tuple, list[dict]] = {}
            for u in updates:
                groups.setdefault(tuple(sorted(u)), []).append(u)
            for rows in groups.values():
                s.execute(update(FileRecord), rows)
        ctx.events_bulk(s, events)


def _cleanup_partials(root: Path) -> int:
    n = 0
    for dirpath, _dirs, files in os.walk(root):
        for f in files:
            if f.endswith(".cia-part"):
                try:
                    os.unlink(os.path.join(dirpath, f))
                    n += 1
                except OSError:
                    pass
    return n


def run_extraction(ctx: PipelineContext) -> None:
    if ctx.source_kind != "zip":
        ctx.progress(message="directory input: files are read in place (nothing extracted)", force=True)
        return
    removed = _cleanup_partials(ctx.extraction_root) if ctx.extraction_root.exists() else 0
    if removed:
        ctx.event("info", f"removed {removed} partially written files from an interrupted extraction", code="resume_cleanup")
    with ctx.session() as s:
        total_files, total_bytes = s.execute(
            select(func.count(FileRecord.id), func.coalesce(func.sum(FileRecord.size_bytes), 0)).where(
                FileRecord.run_id == ctx.run_id,
                FileRecord.extraction_status.in_([ExtractionStatus.PENDING, ExtractionStatus.EXTRACTED, ExtractionStatus.DUPLICATE_PATH]),
            )
        ).one()
        already, already_bytes = s.execute(
            select(func.count(FileRecord.id), func.coalesce(func.sum(FileRecord.size_bytes), 0)).where(
                FileRecord.run_id == ctx.run_id, FileRecord.sha256.is_not(None)
            )
        ).one()
        main_archive = s.execute(select(Archive).where(Archive.run_id == ctx.run_id, Archive.parent_archive_id.is_(None))).scalars().first()
    if main_archive is None:
        raise ArchiveValidationError("no validated archive recorded for this run")
    if already:
        ctx.event("info", f"resuming extraction: {already} entries already extracted and verified", code="resume")
    state = {"done": int(already), "bytes": int(already_bytes)}
    ctx.progress(done=state["done"], total=int(total_files), bytes_done=state["bytes"], bytes_total=int(total_bytes), force=True)
    budget = _Budget(ctx)
    _extract_archive(ctx, main_archive, "", budget, state)
    # Nested archives that were already expanded in an earlier (interrupted) attempt.
    with ctx.session() as s:
        nested = s.execute(select(Archive).where(Archive.run_id == ctx.run_id, Archive.parent_archive_id.is_not(None))).scalars().all()
    for arch in nested:
        cont = _container_rel(ctx, arch.container_file_id)
        if cont is not None:
            _extract_archive(ctx, arch, cont + NESTED_SUFFIX + "/", budget, state)
    if ctx.settings.limits.process_nested_archives:
        _expand_nested(ctx, budget, state)
    ctx.progress(done=state["done"], bytes_done=state["bytes"], message="extraction finished", force=True)


def _container_rel(ctx: PipelineContext, file_id: int | None) -> str | None:
    if file_id is None:
        return None
    with ctx.session() as s:
        return s.execute(select(FileRecord.rel_path).where(FileRecord.id == file_id)).scalar_one_or_none()


def _expand_nested(ctx: PipelineContext, budget: _Budget, state: dict) -> None:
    limits = ctx.settings.limits
    for depth in range(1, limits.max_nested_depth + 1):
        with ctx.session() as s:
            expanded = set(s.execute(select(Archive.container_file_id).where(Archive.run_id == ctx.run_id, Archive.container_file_id.is_not(None))).scalars())
            candidates = s.execute(
                select(FileRecord.id, FileRecord.rel_path, FileRecord.size_bytes, FileRecord.archive_id)
                .where(
                    FileRecord.run_id == ctx.run_id,
                    FileRecord.extraction_status == ExtractionStatus.EXTRACTED,
                    FileRecord.extension == ".zip",
                    FileRecord.nested_depth == depth - 1,
                )
            ).all()
            totals = s.execute(
                select(func.count(FileRecord.id), func.coalesce(func.sum(FileRecord.size_bytes), 0)).where(FileRecord.run_id == ctx.run_id)
            ).one()
        count_so_far, bytes_so_far = int(totals[0]), int(totals[1])
        todo = [c for c in candidates if c[0] not in expanded]
        if not todo:
            break
        for fid, rel, size, parent_archive_id in todo:
            budget.check()
            if size > limits.max_nested_archive_size_bytes:
                ctx.event("warning", f"nested archive not expanded: size {size} exceeds limits.max_nested_archive_size_bytes", code="nested_skipped", path=rel)
                _mark_nested(ctx, fid, "not expanded: exceeds limits.max_nested_archive_size_bytes")
                continue
            apath = ctx.abs_path(rel)
            sub_limits = limits.model_copy(
                update={
                    "max_file_count": max(0, limits.max_file_count - count_so_far),
                    "max_total_uncompressed_bytes": max(0, limits.max_total_uncompressed_bytes - bytes_so_far),
                }
            )
            summary, decisions = validate_zip(apath, sub_limits, dest_dir=ctx.extraction_root)
            sha = None
            with ctx.session() as s:
                sha = s.execute(select(FileRecord.sha256).where(FileRecord.id == fid)).scalar_one_or_none()
            arch_id = _record_validation(ctx, summary, sha, apath, depth, parent_archive_id, fid)
            if summary.status == "invalid":
                reason = "; ".join(summary.errors)
                ctx.event("warning", f"nested archive not expanded: {reason}", code="nested_invalid", path=rel)
                _mark_nested(ctx, fid, f"nested archive invalid or over limits: {reason}")
                continue
            prefix = rel + NESTED_SUFFIX + "/"
            _insert_entries(ctx, arch_id, decisions, prefix, depth, fid)
            _mark_nested(ctx, fid, f"nested archive expanded into {prefix}")
            new_files = sum(1 for d in decisions if not d.is_dir)
            count_so_far += new_files
            bytes_so_far += summary.declared_uncompressed
            with ctx.session() as s:
                arch = s.get(Archive, arch_id)
                new_total = s.execute(
                    select(func.count(FileRecord.id)).where(
                        FileRecord.run_id == ctx.run_id,
                        FileRecord.extraction_status.in_(
                            [ExtractionStatus.PENDING, ExtractionStatus.EXTRACTED, ExtractionStatus.DUPLICATE_PATH]
                        ),
                    )
                ).scalar_one()
            ctx.progress(total=int(new_total), message=f"expanding nested archive {rel}", force=True)
            _extract_archive(ctx, arch, prefix, budget, state)
    else:
        with ctx.session() as s:
            deeper = s.execute(
                select(func.count(FileRecord.id)).where(
                    FileRecord.run_id == ctx.run_id,
                    FileRecord.extraction_status == ExtractionStatus.EXTRACTED,
                    FileRecord.extension == ".zip",
                    FileRecord.nested_depth == limits.max_nested_depth,
                )
            ).scalar_one()
        if deeper:
            ctx.event("warning", f"{deeper} nested archives beyond limits.max_nested_depth ({limits.max_nested_depth}) were not expanded", code="nested_depth")


def _mark_nested(ctx: PipelineContext, file_id: int, note: str) -> None:
    with ctx.session() as s:
        cur = s.execute(select(FileRecord.flags_json).where(FileRecord.id == file_id)).scalar_one_or_none()
        flags = json.loads(cur) if cur else []
        flags = [f for f in flags if not f.startswith("nested:")]
        flags.append("nested: " + note)
        s.execute(update(FileRecord).where(FileRecord.id == file_id).values(flags_json=json.dumps(flags)))
