"""Pipeline phase: complete file inventory.

* Directory input: walks the tree (symbolic links are recorded, never followed) and registers files.
* For every file: type/language detection, SHA-256 (already computed during extraction for ZIP input),
  binary/text, encoding, line count, Git tracking status and the analysis-eligibility decision.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

from sqlalchemy import delete, func, select, update

from cia.core.constants import AnalysisStatus, ExtractionStatus, InventoryStatus
from cia.core.timeutil import utcnow
from cia.database.models import FileRecord
from cia.inventory import policy
from cia.inventory.filetypes import detect_type, split_ext
from cia.inventory.gitinfo import GitRepoInfo, find_git_dirs, read_repo
from cia.inventory.sniff import sniff_file
from cia.services.context import PipelineContext


def _walk_directory(ctx: PipelineContext) -> None:
    root = ctx.extraction_root
    # A marker written only after the whole walk has committed distinguishes "walk finished" from
    # "walk interrupted part-way". Each file batch is committed in its own short transaction (below) so
    # the write lock is released between batches; without this marker a partial walk left by a crashed
    # attempt would look "already registered" and be skipped, truncating the inventory on resume.
    marker = ctx.outputs_dir / "inventory_walk_complete"
    with ctx.session() as s:
        have = s.execute(select(func.count(FileRecord.id)).where(FileRecord.run_id == ctx.run_id)).scalar_one()
    if have:
        if marker.exists():
            return  # fully registered by an earlier attempt
        # An earlier attempt was interrupted mid-walk: discard its partial rows and walk again cleanly.
        with ctx.session() as s:
            s.execute(delete(FileRecord).where(FileRecord.run_id == ctx.run_id))
    batch: list[dict] = []
    events: list[dict] = []
    count = 0
    limit = ctx.settings.limits.max_file_count
    stack = [root]
    while stack:
        ctx.cancel.check()
        d = stack.pop()
        try:
            entries = list(os.scandir(d))
        except OSError as exc:
            rel_d = Path(d).relative_to(root).as_posix() if Path(d) != root else ""
            events.append({"level": "error", "code": "walk_failed", "message": f"cannot list directory: {exc}", "path": rel_d})
            continue
        for e in sorted(entries, key=lambda x: x.name):
            rel = Path(e.path).relative_to(root).as_posix()
            try:
                if e.is_symlink():
                    batch.append(_dir_row(ctx, rel, 0, None, ExtractionStatus.BLOCKED, "symbolic link not followed (link escape protection)"))
                    events.append({"level": "warning", "code": "symlink", "message": "symbolic link not followed", "path": rel})
                    continue
                if e.is_dir(follow_symlinks=False):
                    stack.append(e.path)
                    continue
                st = e.stat(follow_symlinks=False)
                batch.append(_dir_row(ctx, rel, st.st_size, datetime.fromtimestamp(st.st_mtime), ExtractionStatus.NOT_APPLICABLE, None))
            except OSError as exc:
                batch.append(_dir_row(ctx, rel, 0, None, ExtractionStatus.FAILED, f"cannot stat: {exc}"))
                events.append({"level": "error", "code": "stat_failed", "message": str(exc), "path": rel})
            count += 1
            if count > limit:
                from cia.core.errors import ArchiveValidationError

                raise ArchiveValidationError(f"directory contains more than limits.max_file_count ({limit}) files")
            if len(batch) >= ctx.settings.analysis.db_batch_size:
                # Commit each batch in its own short transaction so the write lock is not held across
                # the whole walk; otherwise the progress/heartbeat write below (a separate connection)
                # blocks on it and fails with "database is locked" on large trees.
                with ctx.session() as s:
                    ctx.bulk_insert(s, FileRecord, batch)
                batch = []
                ctx.progress(message=f"registered {count} files", done=0)
    with ctx.session() as s:
        ctx.bulk_insert(s, FileRecord, batch)
        ctx.events_bulk(s, events)
    marker.write_text(utcnow().isoformat(), encoding="utf-8")


def _dir_row(ctx: PipelineContext, rel: str, size: int, mtime: datetime | None, status: str, reason: str | None) -> dict:
    filename = rel.rsplit("/", 1)[-1]
    return {
        "run_id": ctx.run_id,
        "rel_path": rel,
        "archive_path": None,
        "filename": filename,
        "extension": split_ext(filename),
        "size_bytes": size,
        "mtime": mtime,
        "extraction_status": status,
        "extraction_reason": reason,
        "inventory_status": InventoryStatus.PENDING,
        "analysis_status": AnalysisStatus.PENDING,
    }


def _load_git(ctx: PipelineContext) -> list[GitRepoInfo]:
    with ctx.session() as s:
        heads = s.execute(
            select(FileRecord.rel_path).where(
                FileRecord.run_id == ctx.run_id,
                FileRecord.filename == "HEAD",
                FileRecord.rel_path.like("%.git/HEAD"),
            )
        ).scalars().all()
    repos = []
    for worktree, git_dir in find_git_dirs(list(heads)):
        try:
            info = read_repo(ctx.extraction_root, worktree, git_dir)
        except Exception as exc:  # defensive: malformed repository metadata
            info = GitRepoInfo(root=worktree, git_dir=git_dir, errors=[f"unreadable: {exc}"])
        repos.append(info)
        for err in info.errors:
            ctx.event("info", f"git metadata: {err}", code="git_info", path=git_dir)
    # Persist per-run git metadata for discovery (projects read it later).
    out = ctx.outputs_dir / "git_repos.json"
    out.write_text(json.dumps([r.to_json() | {"git_dir": r.git_dir} for r in repos], indent=2), encoding="utf-8")
    return repos


def _git_status(rel: str, repos: list[GitRepoInfo]) -> tuple[str, str | None]:
    best: GitRepoInfo | None = None
    for r in repos:
        if r.root == "" or rel == r.root or rel.startswith(r.root + "/"):
            if best is None or len(r.root) > len(best.root):
                best = r
    if best is None:
        return "not_in_repo", None
    inner = rel[len(best.root) + 1 :] if best.root else rel
    if inner == ".git" or inner.startswith(".git/"):
        return "git_internal", best.root
    if best.index_version is None:
        return "unknown", best.root
    return ("tracked" if inner in best.tracked else "untracked"), best.root


def _venv_roots(ctx: PipelineContext) -> set[str]:
    """Vendor roots recognised by content markers: Python virtualenvs (pyvenv.cfg) and legacy NuGet
    ``packages/`` folders (packages/<Id>.<Version>/<Id>.<Version>.nupkg)."""
    with ctx.session() as s:
        cfgs = s.execute(
            select(FileRecord.rel_path).where(FileRecord.run_id == ctx.run_id, FileRecord.filename == "pyvenv.cfg")
        ).scalars().all()
        nupkgs = s.execute(
            select(FileRecord.rel_path).where(FileRecord.run_id == ctx.run_id, FileRecord.extension == ".nupkg")
        ).scalars().all()
    roots = {p.rsplit("/", 1)[0] if "/" in p else "" for p in cfgs}
    for p in nupkgs:
        parts = p.split("/")
        if len(parts) >= 3 and parts[-3].lower() == "packages":
            roots.add("/".join(parts[:-2]))
    return roots


def run_inventory(ctx: PipelineContext) -> None:
    if ctx.source_kind == "directory":
        ctx.progress(message="walking directory tree", force=True)
        _walk_directory(ctx)
    repos = _load_git(ctx)
    venvs = _venv_roots(ctx)
    settings = ctx.settings.analysis
    excluded = {n.lower() for n in settings.excluded_dir_names}
    with ctx.session() as s:
        total = s.execute(select(func.count(FileRecord.id)).where(FileRecord.run_id == ctx.run_id)).scalar_one()
        done = s.execute(
            select(func.count(FileRecord.id)).where(FileRecord.run_id == ctx.run_id, FileRecord.inventory_status != InventoryStatus.PENDING)
        ).scalar_one()
    ctx.progress(done=done, total=total, message=f"{len(repos)} git repositories found", force=True)
    last_id = 0
    while True:
        ctx.cancel.check()
        with ctx.session() as s:
            rows = s.execute(
                select(
                    FileRecord.id,
                    FileRecord.rel_path,
                    FileRecord.size_bytes,
                    FileRecord.sha256,
                    FileRecord.is_binary,
                    FileRecord.line_count,
                    FileRecord.extraction_status,
                    FileRecord.encoding,
                )
                .where(FileRecord.run_id == ctx.run_id, FileRecord.inventory_status == InventoryStatus.PENDING, FileRecord.id > last_id)
                .order_by(FileRecord.id)
                .limit(1000)
            ).all()
        if not rows:
            break
        updates: list[dict] = []
        events: list[dict] = []
        for fid, rel, size, sha, is_bin, lines, xstatus, enc in rows:
            last_id = fid
            upd: dict = {"id": fid}
            inv_status = InventoryStatus.DONE
            if sha is None and xstatus == ExtractionStatus.NOT_APPLICABLE:
                try:
                    r = sniff_file(ctx.abs_path(rel))
                    sha, size, is_bin, lines, enc = r.sha256, r.size, r.is_binary, r.line_count, r.encoding
                    upd.update(sha256=sha, size_bytes=size, is_binary=is_bin, line_count=lines, encoding=enc)
                except OSError as exc:
                    inv_status = InventoryStatus.FAILED
                    upd.update(error=f"cannot read file: {exc}")
                    events.append({"level": "error", "code": "inventory_read_failed", "message": str(exc), "path": rel})
            tinfo = detect_type(rel)
            if inv_status == InventoryStatus.FAILED:
                dec = policy.PolicyDecision("ineligible", AnalysisStatus.FAILED, "file could not be read during inventory", False, False, False)
            else:
                dec = policy.decide(rel, tinfo, size or 0, is_bin, lines, xstatus, settings, excluded, venvs)
            gstat, groot = _git_status(rel, repos)
            upd.update(
                language=tinfo.language,
                file_type=tinfo.file_type,
                git_status=gstat,
                git_repo_root=groot,
                analysis_eligibility=dec.eligibility,
                analysis_status=dec.status,
                exclusion_reason=dec.reason,
                is_vendor=dec.is_vendor,
                is_generated=dec.is_generated,
                is_test=dec.is_test,
                inventory_status=inv_status,
            )
            updates.append(upd)
        with ctx.session() as s:
            groups: dict[tuple, list[dict]] = {}
            for u in updates:
                groups.setdefault(tuple(sorted(u)), []).append(u)
            for g in groups.values():
                s.execute(update(FileRecord), g)
            ctx.events_bulk(s, events)
        done += len(rows)
        ctx.progress(done=done, total=total)
    ctx.progress(done=done, total=total, message="inventory complete", force=True)
