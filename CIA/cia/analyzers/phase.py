"""Pipeline phase: static analysis of every eligible file.

* Bounded process pool (``analysis.workers``, spawn start method on every OS, like Windows).
* At most ``2 x workers`` batches in flight -> bounded memory.
* Content-addressed cache: a file whose content was analysed before (any run) is not re-parsed.
* Crash / hang isolation: a batch that kills or hangs a worker is retried file by file; the file
  that still fails is recorded as ``failed`` with the reason. Nothing is silently dropped.
"""

from __future__ import annotations

import json
import multiprocessing
import time
import zlib
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
from typing import Any, Iterable

from sqlalchemy import func, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from cia.analyzers import worker as W
from cia.analyzers.base import FileAnalysisResult, FileTask
from cia.core.constants import AnalysisStatus, Eligibility, Method
from cia.core.timeutil import utcnow
from cia.database.models import (
    AnalysisCache,
    Component,
    ContentSignature,
    FileRecord,
    ImportRecord,
    QualityFinding,
    SecurityFinding,
    Symbol,
)
from cia.services.context import PipelineContext


def _tasks_from_rows(ctx: PipelineContext, rows: Iterable[Any]) -> list[FileTask]:
    tasks = []
    for r in rows:
        tasks.append(
            FileTask(
                file_id=r.id,
                abs_path=str(ctx.abs_path(r.rel_path)),
                rel_path=r.rel_path,
                filename=r.filename,
                language=r.language,
                file_type=r.file_type,
                size=r.size_bytes or 0,
                sha256=r.sha256,
                encoding=r.encoding,
                line_count=r.line_count,
                is_test=bool(r.is_test),
            )
        )
    return tasks


def _fp(*parts: Any) -> str:
    import hashlib

    return hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8", "replace")).hexdigest()[:32]


def write_results(ctx: PipelineContext, results: list[FileAnalysisResult], meta: dict[int, dict[str, Any]],
                  cache_keys: dict[int, str | None]) -> None:
    """Persist analysis results for a batch in ONE transaction (file status + all extracted records)."""
    sym_rows, imp_rows, comp_rows, sec_rows, q_rows, sig_rows, cache_rows, file_upd = [], [], [], [], [], [], [], []
    now = utcnow()
    for r in results:
        m = meta[r.file_id]
        pid = m.get("project_id")
        path = m["rel_path"]
        lang = m.get("language")
        file_upd.append(
            {
                "id": r.file_id,
                "analysis_status": r.status,
                "analysis_method": r.method,
                "analyzer": r.analyzer[:64],
                "error": (r.error or ("; ".join(r.notes) if r.status in (AnalysisStatus.PARTIAL, AnalysisStatus.FAILED) else None)),
                "line_count": r.line_count if r.line_count is not None else m.get("line_count"),
                "code_lines": r.code_lines,
                "comment_lines": r.comment_lines,
                "blank_lines": r.blank_lines,
                "metrics_json": json.dumps(r.metrics) if r.metrics else None,
                "analyzed_at": now,
            }
        )
        for s in r.symbols:
            sym_rows.append(
                {
                    "run_id": ctx.run_id, "project_id": pid, "file_id": r.file_id, "kind": s.kind[:24], "name": s.name[:500],
                    "qualified_name": (s.qualified_name or None), "parent_name": s.parent, "line_start": s.line_start,
                    "line_end": s.line_end, "language": lang, "complexity": s.complexity, "length": s.length,
                    "nesting": s.nesting, "params": s.params, "method": r.method,
                    "metadata_json": json.dumps(s.metadata) if s.metadata else None,
                }
            )
        for i in r.imports:
            imp_rows.append(
                {
                    "run_id": ctx.run_id, "project_id": pid, "file_id": r.file_id, "module": i.module[:500],
                    "names_json": json.dumps(i.names[:50]) if i.names else None, "line": i.line, "kind": i.kind,
                    "is_relative": bool(i.is_relative),
                }
            )
        for c in r.components:
            comp_rows.append(
                {
                    "run_id": ctx.run_id, "project_id": pid, "file_id": r.file_id, "kind": c.kind[:32], "name": c.name[:500],
                    "detail": c.detail, "line": c.line, "language": lang, "method": r.method, "confidence": c.confidence,
                    "metadata_json": json.dumps(c.metadata) if c.metadata else None,
                }
            )
        for f in r.security:
            sec_rows.append(
                {
                    "run_id": ctx.run_id, "project_id": pid, "file_id": r.file_id, "path": path, "line": f.line,
                    "rule_id": f.rule_id, "category": f.category, "finding_class": f.finding_class, "severity": f.severity,
                    "confidence": f.confidence, "verification_status": f.verification, "title": f.title,
                    "description": f.description, "evidence": f.evidence, "remediation": f.remediation,
                    "scanner": f.scanner, "cwe": f.cwe, "secret_fingerprint": f.secret_fingerprint,
                    "fingerprint": _fp(f.rule_id, path, f.line, f.secret_fingerprint or f.title),
                    "metadata_json": json.dumps(f.metadata) if f.metadata else None, "created_at": now,
                }
            )
        for q in r.quality:
            q_rows.append(
                {
                    "run_id": ctx.run_id, "project_id": pid, "file_id": r.file_id, "path": path, "line": q.line,
                    "rule_id": q.rule_id, "category": q.category, "severity": q.severity, "message": q.message,
                    "symbol": q.symbol, "metric_name": q.metric_name, "metric_value": q.metric_value,
                    "threshold": q.threshold, "basis": q.basis, "tool": q.tool,
                    "fingerprint": _fp(q.rule_id, path, q.symbol or q.line),
                }
            )
        if r.signature and m.get("sha256"):
            sig_rows.append({"run_id": ctx.run_id, "sha256": m["sha256"], "language": lang, "shingles": r.shingles, "signature": r.signature})
        key = cache_keys.get(r.file_id)
        if key and not r.from_cache and r.status in (AnalysisStatus.ANALYZED, AnalysisStatus.PARTIAL):
            payload = zlib.compress(json.dumps(r.cache_payload(), separators=(",", ":")).encode("utf-8"), 6)
            cache_rows.append({"key": key, "sha256": m["sha256"], "analyzer_version": r.analyzer[:64], "payload": payload, "created_at": now, "hits": 0})
    with ctx.session() as s:
        groups: dict[tuple, list[dict]] = {}
        for u in file_upd:
            groups.setdefault(tuple(sorted(u)), []).append(u)
        for g in groups.values():
            s.execute(update(FileRecord), g)
        for model, rows in ((Symbol, sym_rows), (ImportRecord, imp_rows), (Component, comp_rows),
                            (SecurityFinding, sec_rows), (QualityFinding, q_rows)):
            for i in range(0, len(rows), 2000):
                ctx.bulk_insert(s, model, rows[i : i + 2000])
        if sig_rows:
            s.execute(sqlite_insert(ContentSignature).on_conflict_do_nothing(index_elements=["run_id", "sha256"]), sig_rows)
        if cache_rows and ctx.settings.analysis.use_analysis_cache:
            s.execute(sqlite_insert(AnalysisCache).on_conflict_do_nothing(index_elements=["key"]), cache_rows)


def _cache_lookup(ctx: PipelineContext, keys: dict[int, str | None]) -> dict[int, FileAnalysisResult]:
    if not ctx.settings.analysis.use_analysis_cache:
        return {}
    wanted = {k: fid for fid, k in keys.items() if k}
    if not wanted:
        return {}
    out: dict[int, FileAnalysisResult] = {}
    by_key: dict[str, list[int]] = {}
    for fid, k in keys.items():
        if k:
            by_key.setdefault(k, []).append(fid)
    with ctx.session() as s:
        rows = s.execute(select(AnalysisCache.key, AnalysisCache.payload).where(AnalysisCache.key.in_(list(by_key)))).all()
        for key, payload in rows:
            try:
                data = json.loads(zlib.decompress(payload))
            except (zlib.error, ValueError):
                continue
            for fid in by_key[key]:
                out[fid] = FileAnalysisResult.from_cache_payload(fid, data)
        if rows:
            s.execute(update(AnalysisCache).where(AnalysisCache.key.in_([r[0] for r in rows])).values(hits=AnalysisCache.hits + 1))
    return out


def _new_pool(ctx: PipelineContext) -> ProcessPoolExecutor:
    mp = multiprocessing.get_context("spawn")
    return ProcessPoolExecutor(
        max_workers=ctx.settings.analysis.workers,
        mp_context=mp,
        initializer=W.init_worker,
        initargs=(ctx.settings.model_dump(),),
    )


def _kill_pool(pool: ProcessPoolExecutor) -> None:
    procs = list(getattr(pool, "_processes", {}).values())
    for p in procs:
        try:
            p.terminate()
        except Exception:
            pass
    try:
        pool.shutdown(wait=False, cancel_futures=True)
    except Exception:
        pass
    for p in procs:
        try:
            p.join(timeout=5)
        except Exception:
            pass


def _failed(task: FileTask, reason: str) -> FileAnalysisResult:
    return FileAnalysisResult(file_id=task.file_id, status=AnalysisStatus.FAILED, method=Method.NONE, analyzer="worker", error=reason)


def run_static_analysis(ctx: PipelineContext) -> None:
    W.init_worker(ctx.settings.model_dump())  # main-process copy for cache keys
    st = ctx.settings.analysis
    with ctx.session() as s:
        eligible = s.execute(
            select(func.count(FileRecord.id)).where(FileRecord.run_id == ctx.run_id, FileRecord.analysis_eligibility == Eligibility.ELIGIBLE)
        ).scalar_one()
        pending = s.execute(
            select(func.count(FileRecord.id)).where(
                FileRecord.run_id == ctx.run_id,
                FileRecord.analysis_eligibility == Eligibility.ELIGIBLE,
                FileRecord.analysis_status == AnalysisStatus.PENDING,
            )
        ).scalar_one()
    done = eligible - pending
    ctx.progress(done=done, total=eligible, message=f"{pending} files to analyse with {st.workers} workers", force=True)
    if pending == 0:
        return
    cached_hits = 0
    pool = _new_pool(ctx)
    in_flight: dict[Future, tuple[list[FileTask], float, bool]] = {}
    meta: dict[int, dict[str, Any]] = {}
    keys: dict[int, str | None] = {}
    queue: list[tuple[list[FileTask], bool]] = []  # (tasks, isolated)
    last_id = 0
    exhausted = False
    max_in_flight = max(2, st.workers * 2)
    timeout = st.batch_timeout_seconds
    try:
        while True:
            ctx.cancel.check()
            # Refill the queue from the database.
            while not exhausted and len(queue) + len(in_flight) < max_in_flight:
                with ctx.session() as s:
                    rows = s.execute(
                        select(
                            FileRecord.id, FileRecord.rel_path, FileRecord.filename, FileRecord.language, FileRecord.file_type,
                            FileRecord.size_bytes, FileRecord.sha256, FileRecord.encoding, FileRecord.line_count,
                            FileRecord.is_test, FileRecord.project_id,
                        )
                        .where(
                            FileRecord.run_id == ctx.run_id,
                            FileRecord.analysis_eligibility == Eligibility.ELIGIBLE,
                            FileRecord.analysis_status == AnalysisStatus.PENDING,
                            FileRecord.id > last_id,
                        )
                        .order_by(FileRecord.id)
                        .limit(st.batch_size)
                    ).all()
                if not rows:
                    exhausted = True
                    break
                last_id = rows[-1].id
                tasks = _tasks_from_rows(ctx, rows)
                for r in rows:
                    meta[r.id] = {"project_id": r.project_id, "rel_path": r.rel_path, "language": r.language,
                                  "sha256": r.sha256, "line_count": r.line_count}
                batch_keys = {t.file_id: W.cache_key(t) for t in tasks}
                keys.update(batch_keys)
                hits = _cache_lookup(ctx, batch_keys)
                if hits:
                    cached_hits += len(hits)
                    write_results(ctx, list(hits.values()), meta, keys)
                    done += len(hits)
                    ctx.progress(done=done, message=f"{cached_hits} results reused from cache")
                    for fid in hits:
                        meta.pop(fid, None)
                        keys.pop(fid, None)
                    tasks = [t for t in tasks if t.file_id not in hits]
                if tasks:
                    queue.append((tasks, False))
            # Submit queued batches.
            while queue and len(in_flight) < max_in_flight:
                tasks, isolated = queue.pop(0)
                try:
                    fut = pool.submit(W.analyze_batch, tasks)
                except BrokenProcessPool:
                    pool = _new_pool(ctx)
                    fut = pool.submit(W.analyze_batch, tasks)
                in_flight[fut] = (tasks, time.monotonic() + timeout * (1 if not isolated else 0.5), isolated)
            if not in_flight:
                if exhausted and not queue:
                    break
                continue
            nearest = min(dl for _, dl, _ in in_flight.values())
            finished, _ = wait(list(in_flight), timeout=max(0.5, min(5.0, nearest - time.monotonic())), return_when=FIRST_COMPLETED)
            broken = False
            for fut in finished:
                tasks, _dl, isolated = in_flight.pop(fut)
                try:
                    results = fut.result()
                except BrokenProcessPool:
                    broken = True
                    if isolated or len(tasks) == 1:
                        results = [_failed(t, "analyzer process crashed on this file (isolated retry)") for t in tasks]
                    else:
                        queue.extend(([t], True) for t in tasks)
                        continue
                except Exception as exc:  # pickling or unexpected worker error
                    if len(tasks) == 1:
                        results = [_failed(tasks[0], f"worker error: {type(exc).__name__}: {exc}")]
                    else:
                        queue.extend(([t], True) for t in tasks)
                        continue
                write_results(ctx, results, meta, keys)
                for r in results:
                    meta.pop(r.file_id, None)
                    keys.pop(r.file_id, None)
                done += len(results)
                ctx.progress(done=done)
            # Hung batches: kill the pool, retry hung batches file by file, resubmit the others.
            now = time.monotonic()
            expired = [f for f, (_t, dl, _i) in in_flight.items() if dl < now]
            if broken or expired:
                for fut in list(in_flight):
                    tasks, _dl, isolated = in_flight.pop(fut)
                    if fut in expired:
                        if isolated or len(tasks) == 1:
                            results = [_failed(t, f"analysis timed out (> {timeout}s batch budget)") for t in tasks]
                            write_results(ctx, results, meta, keys)
                            done += len(results)
                            ctx.event("warning", "analysis timed out; file marked failed", code="analysis_timeout", path=tasks[0].rel_path)
                        else:
                            queue.extend(([t], True) for t in tasks)
                    else:
                        queue.insert(0, (tasks, isolated))
                _kill_pool(pool)
                pool = _new_pool(ctx)
                if broken:
                    ctx.event("warning", "an analyzer worker process crashed; affected batch retried file by file", code="worker_crash")
    finally:
        _kill_pool(pool) if ctx.cancel.cancelled else pool.shutdown(wait=True, cancel_futures=True)
    ctx.progress(done=done, total=eligible, message=f"static analysis complete ({cached_hits} cache hits)", force=True)
