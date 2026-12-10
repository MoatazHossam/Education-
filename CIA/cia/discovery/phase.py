"""Pipeline phase: project discovery.

Finds probable project roots from markers (manifests, solution/project files, Git repositories,
D365 F&O descriptors, ERP module manifests), builds the project hierarchy, explains nested
relationships, assigns every file to its deepest enclosing project and records language statistics.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import case, delete, func, select, update

from cia.core.constants import ExtractionStatus
from cia.core.ids import project_uid
from cia.database.models import FileRecord, Project, ProjectLanguage
from cia.discovery.markers import HIERARCHICAL, MIGRATION_DIR_RE, marker_for, read_d365_descriptor, read_manifest, readme_summary
from cia.inventory.filetypes import SOURCE_LANGUAGES, d365_folder
from cia.services.context import PipelineContext

README_NAMES = ("readme.md", "readme.rst", "readme.txt", "readme", "readme.markdown", "readme.adoc")
MANIFEST_PRIORITY = [
    ".sln", "package.json", "pyproject.toml", "setup.py", "pom.xml", "settings.gradle", "settings.gradle.kts",
    "build.gradle", "build.gradle.kts", ".csproj", ".vbproj", ".fsproj", "go.mod", "cargo.toml", "composer.json",
    ".rnrproj", "__manifest__.py", "__openerp__.py", "pipfile", "gemfile", "cmakelists.txt", "mix.exs", "pubspec.yaml",
]


@dataclass
class Candidate:
    root: str
    markers: list[dict[str, str]] = field(default_factory=list)
    ecosystems: set[str] = field(default_factory=set)
    strong: bool = False
    git: dict[str, Any] | None = None
    manifest: dict[str, Any] = field(default_factory=dict)
    manifest_marker: str | None = None
    d365: dict[str, Any] | None = None
    kind: str = "project"
    parent: str | None = None
    note: str | None = None
    confidence: str = "high"


def _parent_dir(rel: str) -> str:
    return rel.rsplit("/", 1)[0] if "/" in rel else ""


def _ancestors(path: str) -> list[str]:
    """Ancestor directories from deepest to the root ("")."""
    out = []
    p = path
    while p:
        p = _parent_dir(p)
        out.append(p)
        if p == "":
            break
    return out


def _within(child: str, parent: str) -> bool:
    return parent == "" or child == parent or child.startswith(parent + "/")


def run_discovery(ctx: PipelineContext) -> None:
    with ctx.session() as s:
        # Idempotent: recompute from scratch.
        s.execute(update(FileRecord).where(FileRecord.run_id == ctx.run_id).values(project_id=None))
        s.execute(delete(ProjectLanguage).where(ProjectLanguage.run_id == ctx.run_id))
        s.execute(delete(Project).where(Project.run_id == ctx.run_id))
        rows = s.execute(
            select(FileRecord.rel_path, FileRecord.filename, FileRecord.is_vendor, FileRecord.language, FileRecord.extraction_status)
            .where(FileRecord.run_id == ctx.run_id)
        ).all()
    ctx.progress(total=len(rows), done=0, message="scanning project markers", force=True)
    usable = {ExtractionStatus.EXTRACTED, ExtractionStatus.NOT_APPLICABLE}
    cands: dict[str, Candidate] = {}
    dirs_with_source: dict[str, int] = defaultdict(int)
    ax_model_dirs: set[str] = set()
    all_dirs: set[str] = set()

    def cand(root: str) -> Candidate:
        c = cands.get(root)
        if c is None:
            c = cands[root] = Candidate(root=root)
        return c

    for rel, filename, is_vendor, language, xstatus in rows:
        parent = _parent_dir(rel)
        if xstatus not in usable:
            continue
        all_dirs.add(parent)
        if is_vendor or "/.git/" in f"/{rel}":
            continue
        if language in SOURCE_LANGUAGES:
            dirs_with_source[parent] += 1
        ax = d365_folder(rel)
        if ax and ax.startswith("Ax"):
            ax_model_dirs.add(_parent_dir(parent))
        if ax == "Descriptor":
            desc = read_d365_descriptor(ctx.abs_path(rel))
            if desc is not None:
                pkg_root = _parent_dir(parent)
                c = cand(pkg_root)
                c.strong = True
                c.ecosystems.add("d365fo")
                c.markers.append({"marker": "D365 model descriptor", "path": rel})
                c.d365 = c.d365 or {"models": []}
                c.d365["models"].append({"descriptor": rel, **{k: v for k, v in desc.items()}})
            continue
        if MIGRATION_DIR_RE.search(parent) and filename.lower().endswith((".sql", ".py", ".rb", ".php", ".cs", ".java", ".xml", ".yaml", ".yml")):
            # Migration directories are architecture evidence, attached to the enclosing project later.
            pass
        m = marker_for(filename)
        if m is None:
            continue
        marker, eco, strength = m
        c = cand(parent)
        c.markers.append({"marker": marker if not marker.startswith(".") else f"*{marker}", "path": rel})
        c.ecosystems.add(eco)
        if strength == "strong":
            c.strong = True
        if marker in MANIFEST_PRIORITY:
            cur = c.manifest_marker
            if cur is None or MANIFEST_PRIORITY.index(marker) < MANIFEST_PRIORITY.index(cur):
                info = read_manifest(ctx.abs_path(rel), marker)
                c.manifest = {**info, "_path": rel} if info else {"_path": rel}
                c.manifest_marker = marker
    # D365 model folders without a descriptor in the archive.
    for mdir in ax_model_dirs:
        if not any(a in cands and cands[a].d365 for a in [mdir, *_ancestors(mdir)]):
            c = cand(mdir)
            c.ecosystems.add("d365fo")
            c.markers.append({"marker": "D365 metadata folders (Ax*)", "path": mdir or "."})
            c.strong = True
            c.kind = "d365fo_model"
            c.confidence = "medium"
            c.note = "D365 F&O model folder recognised from Ax* metadata folders; no model descriptor found"
    # Git repositories from the inventory phase.
    git_file = ctx.outputs_dir / "git_repos.json"
    if git_file.exists():
        for repo in json.loads(git_file.read_text(encoding="utf-8")):
            c = cand(repo["root"])
            c.git = repo
            c.strong = True
            c.markers.append({"marker": ".git", "path": repo.get("git_dir", "")})
    # Drop nested hierarchical build files (CMake/Make/Ant subdirectories of one build).
    for root, c in list(cands.items()):
        kinds = {mk["marker"] for mk in c.markers}
        if c.git or not kinds or not kinds <= HIERARCHICAL:
            continue
        if any(a in cands and ({mk["marker"] for mk in cands[a].markers} & kinds) for a in _ancestors(root)):
            del cands[root]
    # Weak-only candidates inside another candidate (strong or weak) are evidence of that project,
    # not projects of their own; their markers are merged into the nearest enclosing candidate.
    for root in sorted([r for r, c in cands.items() if not c.strong], key=lambda r: -r.count("/")):
        anc = next((a for a in _ancestors(root) if a in cands), None) if root else None
        if anc is not None:
            cands[anc].markers.extend(cands[root].markers)
            cands[anc].ecosystems |= cands[root].ecosystems
            del cands[root]
    _add_unmarked(ctx, cands, dirs_with_source, all_dirs)
    _classify(cands)
    _persist(ctx, cands)


def _classify(cands: dict[str, Candidate]) -> None:
    roots = sorted(cands, key=lambda r: (r.count("/") if r else -1, r))
    for r in roots:
        c = cands[r]
        c.parent = next((a for a in _ancestors(r) if a in cands), None) if r != "" else None
    children: dict[str | None, list[str]] = defaultdict(list)
    for r in roots:
        children[cands[r].parent].append(r)
    for r in roots:
        c = cands[r]
        mk = {m["marker"] for m in c.markers}
        if c.d365:
            c.kind = "d365fo_package"
        elif c.kind in ("d365fo_model", "unmarked"):
            pass
        elif "*.rnrproj" in mk:
            c.kind = "d365fo_vs_project"
        elif mk & {"__manifest__.py", "__openerp__.py"}:
            c.kind = "erp_odoo_module"
        elif ".abapgit.xml" in mk:
            c.kind = "erp_sap_abap"
        elif c.manifest.get("workspaces") or (len(children[r]) >= 2 and c.strong and not c.git):
            c.kind = "solution" if "*.sln" in mk else "monorepo"
        elif c.git and not (mk - {".git"}):
            c.kind = "repository"
        elif not c.strong:
            ecos = c.ecosystems
            if ecos <= {"docker", "terraform", "helm", "serverless"}:
                c.kind = "infrastructure"
            elif ecos <= {"database"}:
                c.kind = "database"
            else:
                c.kind = "project"
            c.confidence = "medium"
        else:
            c.kind = "project"
        if c.parent is not None:
            p = cands[c.parent]
            if c.git and p.git:
                c.note = f"nested Git repository inside '{p.root or '(archive root)'}' (submodule, vendored copy or nested checkout)"
            elif p.kind in ("monorepo", "solution") or p.manifest.get("workspaces"):
                if c.kind == "project":
                    c.kind = "sub_package" if "npm" in c.ecosystems or "cargo" in c.ecosystems else "module"
                c.note = f"member of {p.kind} '{p.root or '(archive root)'}'"
            elif p.kind == "d365fo_package":
                c.note = f"inside D365 package '{p.root}'"
            elif c.kind == "unmarked" or p.kind == "unmarked":
                c.note = (c.note or "") + f" (inside '{p.root or '(archive root)'}')"
            else:
                c.note = c.note or f"nested inside project '{p.root or '(archive root)'}' (counted separately; files belong to the innermost project)"


def _add_unmarked(ctx: PipelineContext, cands: dict[str, Candidate], dirs_with_source: dict[str, int], all_dirs: set[str]) -> None:
    """Group source files that belong to no project by top-level folder ("unmarked" projects, low confidence)."""
    covered_roots = set(cands)
    top_counts: dict[str, int] = defaultdict(int)
    # Skip a single wrapper directory at the archive root (common: portfolio.zip/portfolio/...).
    top_level = {d.split("/", 1)[0] for d in all_dirs if d}
    wrapper = next(iter(top_level)) if len(top_level) == 1 and "" not in cands else None
    for d, n in dirs_with_source.items():
        if d in covered_roots or any(a in covered_roots for a in _ancestors(d)):
            continue
        parts = d.split("/") if d else []
        if wrapper and parts and parts[0] == wrapper:
            key = "/".join(parts[:2]) if len(parts) >= 2 else wrapper
        else:
            key = parts[0] if parts else ""
        top_counts[key] += n
    for key, n in top_counts.items():
        if n >= 3 and key not in cands:
            c = cands[key] = Candidate(root=key)
            c.kind = "unmarked"
            c.confidence = "low"
            c.note = f"{n} source files with no build/manifest marker; grouped by folder (low confidence)"
            c.markers.append({"marker": "source files without manifest", "path": key or "."})


def _find_readme(directory: Path) -> Path | None:
    """The project's README with its real on-disk name (priority order of README_NAMES, case-insensitive)."""
    try:
        entries = {p.name.lower(): p for p in sorted(directory.iterdir()) if p.is_file()}
    except OSError:
        return None
    for name in README_NAMES:
        if name in entries:
            return entries[name]
    return None


def _project_name(ctx: PipelineContext, c: Candidate) -> str:
    name = c.manifest.get("name")
    if not name and c.d365:
        models = c.d365.get("models") or []
        name = (c.root.rsplit("/", 1)[-1] if c.root else None) or (models[0].get("Name") if models else None)
    if not name:
        name = c.root.rsplit("/", 1)[-1] if c.root else (ctx.source_path.stem if ctx.source_path else "archive-root")
    return str(name)[:200]


def _persist(ctx: PipelineContext, cands: dict[str, Candidate]) -> None:
    roots = sorted(cands, key=lambda r: (r.count("/") if r else -1, r))
    root_to_id: dict[str, int] = {}
    with ctx.session() as s:
        for n, r in enumerate(roots, 1):
            c = cands[r]
            readme = None
            desc = c.manifest.get("description")
            desc_src = f"{c.manifest['_path']} (manifest description)" if desc else None
            path = _find_readme(ctx.abs_path(r))
            if path is not None:
                # Use the file's real name: on case-insensitive filesystems (Windows) a guessed name such as
                # "readme.md" would also "exist" and end up in the evidence instead of "README.md".
                rp = f"{r}/{path.name}" if r else path.name
                readme = rp
                summ = readme_summary(path)
                if summ and not desc:
                    desc, desc_src = summ[0], f"{rp}:{summ[1]}-{summ[2]}"
            git = c.git or {}
            last = None
            if git.get("last_activity"):
                try:
                    last = datetime.fromisoformat(git["last_activity"])
                except ValueError:
                    last = None
            proj = Project(
                run_id=ctx.run_id,
                uid=project_uid(n),
                name=_project_name(ctx, c),
                root_path=r,
                parent_id=root_to_id.get(c.parent) if c.parent is not None else None,
                depth=0 if c.parent is None else (s.get(Project, root_to_id[c.parent]).depth + 1 if c.parent in root_to_id else 1),
                kind=c.kind,
                relationship_note=c.note,
                markers_json=json.dumps(c.markers[:200]),
                ecosystems_json=json.dumps(sorted(c.ecosystems)),
                is_git_repo=bool(c.git),
                git_json=json.dumps(c.git) if c.git else None,
                readme_path=readme,
                stated_description=desc,
                description_source=desc_src,
                manifest_name=c.manifest.get("name"),
                manifest_version=str(c.manifest.get("version"))[:64] if c.manifest.get("version") else None,
                last_activity=last,
                last_activity_source="git reflog (logs/HEAD)" if last else None,
                confidence=c.confidence,
                entry_points_json=json.dumps({"manifest": {k: v for k, v in c.manifest.items() if not k.startswith("_")}, "d365": c.d365}),
            )
            s.add(proj)
            s.flush()
            root_to_id[r] = proj.id
    _assign_files(ctx, root_to_id)
    _project_stats(ctx)


def _assign_files(ctx: PipelineContext, root_to_id: dict[str, int]) -> None:
    if not root_to_id:
        return
    last_id = 0
    done = 0
    while True:
        with ctx.session() as s:
            rows = s.execute(
                select(FileRecord.id, FileRecord.rel_path).where(FileRecord.run_id == ctx.run_id, FileRecord.id > last_id).order_by(FileRecord.id).limit(5000)
            ).all()
            if not rows:
                break
            ups = []
            for fid, rel in rows:
                last_id = fid
                pid = None
                for a in _ancestors(rel):
                    if a in root_to_id:
                        pid = root_to_id[a]
                        break
                if pid is not None:
                    ups.append({"id": fid, "project_id": pid})
            if ups:
                s.execute(update(FileRecord), ups)
            done += len(rows)
        ctx.progress(done=done)


def _project_stats(ctx: PipelineContext) -> None:
    refresh_project_stats(ctx)


def refresh_project_stats(ctx: PipelineContext) -> None:
    """(Re)compute per-project counts and the languages table (called again after static analysis)."""
    with ctx.session() as s:
        s.execute(delete(ProjectLanguage).where(ProjectLanguage.run_id == ctx.run_id))
        agg = s.execute(
            select(
                FileRecord.project_id,
                func.count(FileRecord.id),
                func.sum(case((FileRecord.language.in_(sorted(SOURCE_LANGUAGES)), 1), else_=0)),
                func.sum(case((FileRecord.is_test.is_(True), 1), else_=0)),
                func.coalesce(func.sum(FileRecord.line_count), 0),
                func.coalesce(func.sum(FileRecord.code_lines), 0),
                func.coalesce(func.sum(FileRecord.size_bytes), 0),
            )
            .where(FileRecord.run_id == ctx.run_id, FileRecord.project_id.is_not(None))
            .group_by(FileRecord.project_id)
        ).all()
        for pid, n, src, tests, lines, code, size in agg:
            s.execute(
                update(Project)
                .where(Project.id == pid)
                .values(file_count=n, source_file_count=int(src or 0), test_file_count=int(tests or 0), total_lines=int(lines or 0),
                        code_lines=int(code or 0), total_bytes=int(size or 0))
            )
        langs = s.execute(
            select(
                FileRecord.project_id,
                FileRecord.language,
                func.count(FileRecord.id),
                func.coalesce(func.sum(FileRecord.line_count), 0),
                func.coalesce(func.sum(FileRecord.code_lines), 0),
                func.coalesce(func.sum(FileRecord.size_bytes), 0),
            )
            .where(FileRecord.run_id == ctx.run_id, FileRecord.language.is_not(None), FileRecord.is_vendor.is_(False))
            .group_by(FileRecord.project_id, FileRecord.language)
        ).all()
        rows = []
        best: dict[int, tuple[int, str]] = {}
        for pid, lang, n, lines, code, size in langs:
            rows.append({"run_id": ctx.run_id, "project_id": pid, "language": lang, "file_count": n, "line_count": int(lines),
                         "code_lines": int(code), "bytes": int(size)})
            if pid is not None and lang in SOURCE_LANGUAGES:
                weight = int(code) or int(lines)
                if weight > best.get(pid, (-1, ""))[0]:
                    best[pid] = (weight, lang)
        ctx.bulk_insert(s, ProjectLanguage, rows)
        for pid, (_w, lang) in best.items():
            s.execute(update(Project).where(Project.id == pid).values(primary_language=lang))
    with ctx.session() as s:
        n = s.execute(select(func.count(Project.id)).where(Project.run_id == ctx.run_id)).scalar_one()
        unassigned = s.execute(
            select(func.count(FileRecord.id)).where(FileRecord.run_id == ctx.run_id, FileRecord.project_id.is_(None))
        ).scalar_one()
    ctx.progress(message=f"{n} projects; {unassigned} files outside any project", force=True)


__all__ = ["run_discovery", "refresh_project_stats", "PurePosixPath"]
