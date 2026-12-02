"""Pipeline phase: project-level quality analysis and optional external quality tools.

Project level (per project): test availability, documentation, exact duplication, complexity
distribution, dead-code candidates (heuristic), unused dependency candidates (heuristic),
maintainability index (radon, Python), and a heuristic quality index (0-100) whose formula and inputs
are stored next to the result in ``Project.quality_json``.

External tools (each optional, one at a time, recorded in ``tool_runs``):
  ruff   - ``ruff check --isolated --no-cache --exit-zero --output-format json`` (project configs ignored)
  eslint - only with CIA's own config/eslint.cia.config.mjs (project configs/plugins are executable JS and are never loaded)
  pylint - only when ``tools.pylint`` is true, with an empty CIA rcfile (project plugins never loaded)
"""

from __future__ import annotations

import json
import re
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from sqlalchemy import and_, delete, func, or_, select, update

from cia.core.constants import AnalysisStatus, Eligibility
from cia.core.timeutil import utcnow
from cia.database.models import Component, Dependency, FileRecord, ImportRecord, Project, QualityFinding, Symbol, ToolRun
from cia.inventory.filetypes import SOURCE_LANGUAGES
from cia.inventory.sniff import read_text
from cia.services.context import PipelineContext
from cia.services.toolcheck import find_tool, run_tool, tool_version

PROJECT_RULE_PREFIX = "PRJ-"
EXTERNAL_TOOLS = ("ruff", "eslint", "pylint")
DEAD_CODE_MAX_FILES = 5000
DEAD_CODE_IGNORE = {
    "main", "setup", "teardown", "setUp", "tearDown", "setUpClass", "tearDownClass", "Main", "Configure", "ConfigureServices",
    "Startup", "Program", "index", "handler", "lambda_handler", "app", "create_app", "application", "register", "init", "constructor",
    "render", "default", "module", "exports", "get", "post", "put", "delete", "patch", "Page", "Layout", "middleware", "conftest",
}
PY_DIST_TO_IMPORT = {
    "pyyaml": "yaml", "beautifulsoup4": "bs4", "scikit_learn": "sklearn", "scikit-learn": "sklearn", "pillow": "PIL", "python_dateutil": "dateutil",
    "python-dateutil": "dateutil", "opencv_python": "cv2", "opencv-python": "cv2", "psycopg2_binary": "psycopg2", "psycopg2-binary": "psycopg2",
    "python_dotenv": "dotenv", "python-dotenv": "dotenv", "pyjwt": "jwt", "python_jose": "jose", "python-jose": "jose", "mysqlclient": "MySQLdb",
    "pymysql": "pymysql", "attrs": "attr", "protobuf": "google.protobuf", "google_cloud_storage": "google.cloud", "msgpack_python": "msgpack",
    "djangorestframework": "rest_framework", "django_cors_headers": "corsheaders", "django-cors-headers": "corsheaders", "pycryptodome": "Crypto",
    "python_multipart": "multipart", "python-multipart": "multipart", "typing_extensions": "typing_extensions", "pyserial": "serial",
    "pyzmq": "zmq", "ruamel.yaml": "ruamel", "markdown": "markdown", "faiss_cpu": "faiss", "tensorflow_gpu": "tensorflow",
}
PY_NON_IMPORT_PACKAGES = {"gunicorn", "uvicorn", "pytest", "black", "flake8", "ruff", "mypy", "pylint", "coverage", "pip", "setuptools",
                          "wheel", "tox", "isort", "pre_commit", "pre-commit", "twine", "waitress", "supervisor", "celery", "alembic",
                          "psycopg2", "psycopg2_binary", "psycopg2-binary", "mysqlclient", "pymysql", "gevent", "eventlet", "honcho"}
NPM_NON_IMPORT_PREFIXES = ("@types/", "eslint", "typescript", "webpack", "babel", "@babel/", "prettier", "jest", "ts-node", "nodemon",
                           "rimraf", "cross-env", "concurrently", "husky", "lint-staged", "vite", "rollup", "parcel", "postcss",
                           "autoprefixer", "tailwindcss", "sass", "less", "@angular/cli", "@vue/cli", "react-scripts", "next", "nuxt",
                           "pm2", "dotenv-cli", "npm-run-all", "serve", "http-server", "env-cmd")


def _fp(*parts: Any) -> str:
    import hashlib

    return hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8", "replace")).hexdigest()[:32]


# --------------------------------------------------------------------------------------------- helpers
def _reset(ctx: PipelineContext) -> None:
    with ctx.session() as s:
        s.execute(
            delete(QualityFinding).where(
                QualityFinding.run_id == ctx.run_id,
                or_(QualityFinding.tool.in_(EXTERNAL_TOOLS), QualityFinding.rule_id.like(f"{PROJECT_RULE_PREFIX}%")),
            )
        )
        s.execute(delete(ToolRun).where(ToolRun.run_id == ctx.run_id, ToolRun.tool.in_(EXTERNAL_TOOLS + ("radon",))))


def _file_lookup(ctx: PipelineContext) -> dict[str, tuple[int, int | None, str]]:
    """rel_path -> (file_id, project_id, analysis_status) for files that were content-eligible."""
    out: dict[str, tuple[int, int | None, str]] = {}
    with ctx.session() as s:
        for fid, rel, pid, st in s.execute(
            select(FileRecord.id, FileRecord.rel_path, FileRecord.project_id, FileRecord.analysis_status).where(
                FileRecord.run_id == ctx.run_id, FileRecord.analysis_eligibility == Eligibility.ELIGIBLE
            )
        ):
            out[rel] = (fid, pid, st)
    return out


def _rel(ctx: PipelineContext, filename: str) -> str | None:
    try:
        p = Path(filename)
        if not p.is_absolute():
            return p.as_posix()
        return p.resolve().relative_to(ctx.extraction_root.resolve()).as_posix()
    except (ValueError, OSError):
        return None


def _record_tool(ctx: PipelineContext, tool: str, status: str, version: str | None = None, project_id: int | None = None,
                 command: str | None = None, duration: float | None = None, exit_code: int | None = None, findings: int = 0,
                 output_path: str | None = None, error: str | None = None, details: dict | None = None) -> None:
    with ctx.session() as s:
        s.add(ToolRun(run_id=ctx.run_id, tool=tool, version=version, status=status, project_id=project_id, command=command,
                      duration_seconds=duration, exit_code=exit_code, findings_count=findings, output_path=output_path,
                      error=(error or None) and error[:2000], details_json=json.dumps(details) if details else None))
    if version:
        ctx.record_tool_version(tool, version)


# --------------------------------------------------------------------------------------------- project level
def _project_quality(ctx: PipelineContext, proj: Project, settings: Any) -> dict[str, Any]:
    a = settings.analysis
    pid = proj.id
    findings: list[dict[str, Any]] = []
    with ctx.session() as s:
        files = s.execute(
            select(FileRecord.id, FileRecord.rel_path, FileRecord.language, FileRecord.sha256, FileRecord.size_bytes, FileRecord.is_test,
                   FileRecord.code_lines, FileRecord.comment_lines, FileRecord.analysis_status, FileRecord.file_type, FileRecord.encoding,
                   FileRecord.metrics_json, FileRecord.is_vendor, FileRecord.is_generated)
            .where(FileRecord.run_id == ctx.run_id, FileRecord.project_id == pid)
        ).all()
        sym_rows = s.execute(
            select(Symbol.name, Symbol.kind, Symbol.complexity, Symbol.length, Symbol.metadata_json, Symbol.file_id, Symbol.line_start,
                   Symbol.parent_name, Symbol.qualified_name)
            .where(Symbol.run_id == ctx.run_id, Symbol.project_id == pid)
        ).all()
        test_components = s.execute(
            select(func.count(Component.id)).where(Component.run_id == ctx.run_id, Component.project_id == pid, Component.kind == "test")
        ).scalar_one()
        handler_names = set(
            n
            for (meta,) in s.execute(
                select(Component.metadata_json).where(Component.run_id == ctx.run_id, Component.project_id == pid, Component.kind == "endpoint")
            )
            if meta
            for n in [str(json.loads(meta).get("handler") or "").split(".")[-1].split("::")[-1]]
            if n
        )
        deps = s.execute(
            select(Dependency.ecosystem, Dependency.name, Dependency.manifest_path, Dependency.line, Dependency.manifest_file_id)
            .where(Dependency.run_id == ctx.run_id, Dependency.project_id == pid, Dependency.is_direct.is_(True), Dependency.is_dev.is_(False))
        ).all()
        imports = [m for (m,) in s.execute(select(ImportRecord.module).where(ImportRecord.run_id == ctx.run_id, ImportRecord.project_id == pid,
                                                                           ImportRecord.is_relative.is_(False)))]
        high_q = s.execute(
            select(func.count(QualityFinding.id)).where(QualityFinding.run_id == ctx.run_id, QualityFinding.project_id == pid,
                                                        QualityFinding.severity.in_(["critical", "high"]))
        ).scalar_one()
    own = [f for f in files if not f.is_vendor and not f.is_generated]
    source = [f for f in own if f.language in SOURCE_LANGUAGES]
    tests = [f for f in source if f.is_test]
    frameworks: Counter[str] = Counter()
    mis: list[float] = []
    for f in source:
        if f.metrics_json:
            try:
                mj = json.loads(f.metrics_json)
            except ValueError:
                continue
            for fw in mj.get("test_frameworks") or []:
                frameworks[fw] += 1
            if mj.get("maintainability_index") is not None:
                mis.append(float(mj["maintainability_index"]))
    code = sum(f.code_lines or 0 for f in source)
    comment = sum(f.comment_lines or 0 for f in source)
    comment_ratio = comment / max(code + comment, 1)
    # documentation
    readme_size = None
    if proj.readme_path:
        readme_size = next((f.size_bytes for f in files if f.rel_path == proj.readme_path), None)
    doc_files = sum(1 for f in own if f.file_type == "documentation")
    # duplication (exact, within project)
    sha_counts = Counter(f.sha256 for f in source if f.sha256 and (f.size_bytes or 0) >= 64)
    dup_files = sum(c for c in sha_counts.values() if c > 1)
    dup_ratio = dup_files / max(len(source), 1)
    # complexity
    funcs = [r for r in sym_rows if r.kind in ("function", "method", "procedure")]
    cxs = [r.complexity for r in funcs if r.complexity is not None]
    high_cx = sum(1 for c in cxs if c > a.high_complexity)
    long_fn = sum(1 for r in funcs if r.length is not None and r.length > a.long_function_lines)
    pct_high = 100.0 * high_cx / max(len(cxs), 1)
    pct_long = 100.0 * long_fn / max(len(funcs), 1)
    kloc = max(code / 1000.0, 0.001)
    # project-level findings
    root = proj.root_path or "."
    if len(source) >= 5 and not tests and test_components == 0:
        findings.append(dict(rule_id="PRJ-NO-TESTS", category="tests", severity="medium", basis="measured",
                             message=f"no test files or test cases detected among {len(source)} source files",
                             path=root, metric_name="test_files", metric_value=0.0))
    elif len(source) >= 20 and len(tests) / max(len(source), 1) < 0.05:
        findings.append(dict(rule_id="PRJ-LOW-TEST-RATIO", category="tests", severity="low", basis="measured",
                             message=f"{len(tests)} test files for {len(source)} source files ({100.0 * len(tests) / len(source):.1f}%)",
                             path=root, metric_name="test_file_ratio", metric_value=round(len(tests) / len(source), 4), threshold=0.05))
    if not proj.readme_path and len(own) >= 3:
        findings.append(dict(rule_id="PRJ-NO-README", category="documentation", severity="low", basis="measured",
                             message="no README file at the project root", path=root))
    elif readme_size is not None and readme_size < 200:
        findings.append(dict(rule_id="PRJ-THIN-README", category="documentation", severity="info", basis="measured",
                             message=f"README is only {readme_size} bytes", path=proj.readme_path, metric_name="readme_bytes",
                             metric_value=float(readme_size), threshold=200.0))
    if dup_files >= 3 and dup_ratio > 0.10:
        findings.append(dict(rule_id="PRJ-EXACT-DUPLICATION", category="duplication", severity="medium" if dup_ratio > 0.25 else "low",
                             basis="measured", message=f"{dup_files} source files share identical content with another file in this project "
                                                       f"({100 * dup_ratio:.1f}% of source files)", path=root,
                             metric_name="duplicate_file_ratio", metric_value=round(dup_ratio, 4), threshold=0.10))
    dead = _dead_code_candidates(ctx, source, sym_rows, handler_names)
    for name, kind, rel, line in dead[:200]:
        findings.append(dict(rule_id="PRJ-DEAD-CODE-CANDIDATE", category="dead_code", severity="info", basis="heuristic",
                             message=f"{kind} '{name}' is never referenced by name elsewhere in this project (candidate only: dynamic use, "
                                     f"reflection, framework callbacks or external callers are not visible to CIA)",
                             path=rel, line=line, symbol=name))
    unused, unused_note = _unused_dependencies(deps, imports)
    for eco, name, mpath, line, mfid in unused[:100]:
        findings.append(dict(rule_id="PRJ-UNUSED-DEPENDENCY-CANDIDATE", category="dependencies", severity="info", basis="heuristic",
                             message=f"{eco} dependency '{name}' is declared but no matching import was found (candidate: it may be loaded "
                                     f"dynamically, used as a plugin/CLI, or imported under another name)",
                             path=mpath, line=line, symbol=name, file_id=mfid))
    # heuristic quality index
    penalties = {
        "complexity": min(20.0, pct_high * 0.5),
        "long_functions": min(10.0, pct_long * 0.3),
        "duplication": min(15.0, dup_ratio * 30.0),
        "tests": 15.0 if (len(source) >= 5 and not tests and test_components == 0) else (5.0 if len(source) >= 20 and len(tests) / max(len(source), 1) < 0.05 else 0.0),
        "readme": 5.0 if not proj.readme_path and len(own) >= 3 else 0.0,
        "comments": 5.0 if code > 500 and comment_ratio < 0.05 else 0.0,
        "high_severity_findings": min(15.0, (high_q / kloc) * 2.0) if code else 0.0,
    }
    index = max(0.0, min(100.0, 100.0 - sum(penalties.values())))
    statuses = Counter(f.analysis_status for f in files)
    summary = {
        "quality_index": round(index, 1),
        "basis": "heuristic index (not an objective measurement)",
        "formula": "100 - min(20, 0.5*%functions over high_complexity) - min(10, 0.3*%long functions) - min(15, 30*duplicate_ratio)"
                   " - (15 if no tests else 5 if test ratio < 5% for >=20 source files) - (5 if no README) - (5 if comment ratio < 5% and"
                   " > 500 code lines) - min(15, 2*high/critical quality findings per KLOC); clamped to 0..100",
        "penalties": {k: round(v, 2) for k, v in penalties.items()},
        "inputs": {
            "source_files": len(source), "test_files": len(tests), "test_cases_detected": int(test_components),
            "test_frameworks": dict(frameworks), "code_lines": code, "comment_lines": comment, "comment_ratio": round(comment_ratio, 4),
            "functions": len(funcs), "functions_measured": len(cxs), "avg_complexity": round(sum(cxs) / len(cxs), 2) if cxs else None,
            "max_complexity": max(cxs) if cxs else None, "functions_over_high_complexity": high_cx, "long_functions": long_fn,
            "duplicate_files": dup_files, "duplicate_ratio": round(dup_ratio, 4), "readme": proj.readme_path, "readme_bytes": readme_size,
            "documentation_files": doc_files, "high_severity_quality_findings": int(high_q),
            "maintainability_index_avg": round(sum(mis) / len(mis), 2) if mis else None, "maintainability_index_files": len(mis),
            "dead_code_candidates": len(dead), "unused_dependency_candidates": len(unused),
        },
        "analysis_status_counts": dict(statuses),
        "notes": [n for n in [unused_note,
                              "complexity values are McCabe (Python AST) or keyword estimates (other languages); see symbols.metadata.complexity_method"] if n],
    }
    rows = []
    for f in findings:
        rows.append({
            "run_id": ctx.run_id, "project_id": pid, "file_id": f.get("file_id"), "path": f.get("path"), "line": f.get("line"),
            "rule_id": f["rule_id"], "category": f["category"], "severity": f["severity"], "message": f["message"], "symbol": f.get("symbol"),
            "metric_name": f.get("metric_name"), "metric_value": f.get("metric_value"), "threshold": f.get("threshold"),
            "basis": f["basis"], "tool": "cia", "fingerprint": _fp(f["rule_id"], f.get("path"), f.get("symbol") or f.get("line")),
        })
    with ctx.session() as s:
        ctx.bulk_insert(s, QualityFinding, rows)
        s.execute(update(Project).where(Project.id == pid).values(quality_json=json.dumps(summary)))
    return summary


def _dead_code_candidates(ctx: PipelineContext, source: list[Any], sym_rows: list[Any], handlers: set[str]) -> list[tuple[str, str, str, int | None]]:
    analysed = [f for f in source if f.analysis_status in (AnalysisStatus.ANALYZED, AnalysisStatus.PARTIAL)]
    if not analysed or len(analysed) > DEAD_CODE_MAX_FILES:
        return []
    by_file = {f.id: f.rel_path for f in analysed}
    candidates = []
    for r in sym_rows:
        if r.kind not in ("function", "class") or r.file_id not in by_file or r.parent_name:
            continue
        n = r.name or ""
        if (len(n) < 3 or n in DEAD_CODE_IGNORE or n in handlers or n.startswith(("test", "Test", "__")) or n.endswith("Test")
                or (r.metadata_json and ('"decorators": ["' in r.metadata_json or '"annotations": ["' in r.metadata_json
                                         or '"attributes": ["' in r.metadata_json))):
            continue
        candidates.append(r)
    if not candidates:
        return []
    wanted = {r.name for r in candidates}
    counts: Counter[str] = Counter()
    ident = re.compile(r"[A-Za-z_$][\w$]*")
    max_bytes = ctx.settings.analysis.max_source_file_bytes
    for i, f in enumerate(analysed):
        if i % 200 == 0:
            ctx.cancel.check()
        try:
            text, _ = read_text(ctx.abs_path(f.rel_path), f.encoding, max_bytes)
        except OSError:
            return []  # cannot see every file -> no candidates (avoid false positives)
        for tok in ident.findall(text):
            if tok in wanted:
                counts[tok] += 1
    out = []
    for r in candidates:
        if counts.get(r.name, 0) <= 1:
            out.append((r.name, r.kind, by_file[r.file_id], r.line_start))
    return out


def _norm(n: str) -> str:
    return n.lower().replace("-", "_").replace(".", "_")


def _unused_dependencies(deps: list[Any], imports: list[str]) -> tuple[list[Any], str | None]:
    if not deps:
        return [], None
    mods = {m for m in imports}
    py_roots = {_norm(m.split(".")[0]) for m in mods}
    unused = []
    skipped_ecos = set()
    for eco, name, mpath, line, mfid in deps:
        if eco == "pypi":
            base = re.split(r"[\[<>=!~; ]", name, maxsplit=1)[0]
            nn = _norm(base)
            if nn in {_norm(x) for x in PY_NON_IMPORT_PACKAGES}:
                continue
            alias = PY_DIST_TO_IMPORT.get(base.lower()) or PY_DIST_TO_IMPORT.get(nn)
            cands = {nn, nn.removeprefix("python_"), nn.removesuffix("_python"), nn.replace("py", "", 1) if nn.startswith("py") else nn}
            if alias:
                cands.add(_norm(alias.split(".")[0]))
            if not (cands & py_roots) and not any(r.startswith(nn) for r in py_roots):
                unused.append((eco, name, mpath, line, mfid))
        elif eco == "npm":
            if name.startswith(NPM_NON_IMPORT_PREFIXES):
                continue
            if not any(m == name or m.startswith(name + "/") for m in mods):
                unused.append((eco, name, mpath, line, mfid))
        else:
            skipped_ecos.add(eco)
    note = None
    if skipped_ecos:
        note = ("unused-dependency check not applied to " + ", ".join(sorted(skipped_ecos)) +
                " (package names do not map reliably to imported namespaces)")
    return unused, note


# --------------------------------------------------------------------------------------------- external tools
def _ruff(ctx: PipelineContext, lookup: dict[str, tuple[int, int | None, str]]) -> None:
    st = ctx.settings
    if not st.tools.ruff:
        _record_tool(ctx, "ruff", "disabled")
        return
    if not any(rel.endswith((".py", ".pyi")) for rel in lookup):
        _record_tool(ctx, "ruff", "skipped", error="no eligible Python files")
        return
    exe = find_tool("ruff", st)
    if not exe:
        _record_tool(ctx, "ruff", "missing")
        ctx.event("info", "ruff is not installed; Python lint results from ruff are not available", code="tool_missing")
        return
    ver = tool_version("ruff", exe)
    excl = ",".join(sorted(set(st.analysis.excluded_dir_names)))
    cmd = [exe, "check", "--isolated", "--no-cache", "--exit-zero", "--output-format", "json", "--extend-exclude", excl, "."]
    res = run_tool("ruff", cmd, ctx.outputs_dir / "tools", st.tools.timeout_seconds, cwd=ctx.extraction_root)
    if res.status != "ok":
        _record_tool(ctx, "ruff", res.status, ver, command=res.command, duration=res.duration, error=res.stderr_tail)
        ctx.event("warning", f"ruff {res.status}: {res.stderr_tail[:300]}", code="tool_failed")
        return
    try:
        data = json.loads(res.stdout_path.read_text(encoding="utf-8", errors="replace") or "[]")
    except ValueError as exc:
        _record_tool(ctx, "ruff", "failed", ver, command=res.command, duration=res.duration, exit_code=res.exit_code, error=f"unreadable JSON output: {exc}")
        return
    rows = []
    unmatched = 0
    for d in data if isinstance(data, list) else []:
        rel = _rel(ctx, d.get("filename", ""))
        info = lookup.get(rel or "")
        if info is None:
            unmatched += 1
            continue
        code = str(d.get("code") or "syntax-error")
        sev = "high" if code.startswith(("E9", "F63", "F7", "F82")) or code == "syntax-error" else ("medium" if code.startswith("F") else "low")
        cat = "correctness" if code.startswith("F") or code.startswith("E9") else "style"
        loc = d.get("location") or {}
        rows.append({"run_id": ctx.run_id, "project_id": info[1], "file_id": info[0], "path": rel, "line": loc.get("row"),
                     "rule_id": f"ruff:{code}", "category": "dead_code" if code in ("F401", "F841", "F811") else cat, "severity": sev,
                     "message": str(d.get("message", ""))[:1000], "basis": "measured", "tool": "ruff",
                     "fingerprint": _fp("ruff", code, rel, loc.get("row"))})
    with ctx.session() as s:
        for i in range(0, len(rows), 2000):
            ctx.bulk_insert(s, QualityFinding, rows[i : i + 2000])
    _record_tool(ctx, "ruff", "ok", ver, command=res.command, duration=res.duration, exit_code=res.exit_code, findings=len(rows),
                 output_path=str(res.stdout_path), details={"results_outside_inventory": unmatched, "mode": "--isolated (project config ignored)"})


def _eslint(ctx: PipelineContext, lookup: dict[str, tuple[int, int | None, str]]) -> None:
    st = ctx.settings
    if not st.tools.eslint:
        _record_tool(ctx, "eslint", "disabled")
        return
    js_projects: dict[int | None, int] = defaultdict(int)
    for rel, (_fid, pid, _st) in lookup.items():
        if rel.lower().endswith((".js", ".mjs", ".cjs", ".jsx")) and not rel.lower().endswith(".min.js"):
            js_projects[pid] += 1
    if not js_projects:
        _record_tool(ctx, "eslint", "skipped", error="no eligible JavaScript files")
        return
    exe = find_tool("eslint", st)
    if not exe:
        _record_tool(ctx, "eslint", "missing")
        ctx.event("info", "eslint is not installed; JavaScript lint results from ESLint are not available", code="tool_missing")
        return
    ver = tool_version("eslint", exe)
    cfg = st.home_path / "config" / "eslint.cia.config.mjs"
    if not cfg.exists():
        cfg = Path(__file__).resolve().parents[2] / "config" / "eslint.cia.config.mjs"
    if not cfg.exists():
        _record_tool(ctx, "eslint", "failed", ver, error="CIA ESLint configuration (config/eslint.cia.config.mjs) not found; not running ESLint with project configs")
        return
    with ctx.session() as s:
        roots = {p.id: p.root_path for p in s.execute(select(Project).where(Project.run_id == ctx.run_id)).scalars()}
    targets: list[tuple[int | None, str]] = []
    for pid in js_projects:
        targets.append((pid, roots.get(pid, "") if pid is not None else ""))
    # Lint each project root once; nested projects are covered by their parent's run, so drop roots inside another target.
    targets.sort(key=lambda t: len(t[1]))
    chosen: list[tuple[int | None, str]] = []
    for pid, root in targets:
        if any(root == r or (r and root.startswith(r + "/")) or r == "" for _p, r in chosen):
            continue
        chosen.append((pid, root))
    total = 0
    for pid, root in chosen:
        ctx.cancel.check()
        cwd = ctx.abs_path(root)
        cmd = [exe, "--config", str(cfg), "--no-config-lookup", "--no-inline-config", "--no-warn-ignored", "-f", "json", "."]
        res = run_tool("eslint", cmd, ctx.outputs_dir / "tools", st.tools.timeout_seconds, cwd=cwd, tag=f"p{pid or 0}")
        if res.status != "ok" or res.exit_code not in (0, 1):
            _record_tool(ctx, "eslint", res.status if res.status != "ok" else "failed", ver, project_id=pid, command=res.command,
                         duration=res.duration, exit_code=res.exit_code, error=res.stderr_tail)
            ctx.event("warning", f"eslint failed for {root or '(root)'}: {res.stderr_tail[:300]}", code="tool_failed")
            continue
        try:
            data = json.loads(res.stdout_path.read_text(encoding="utf-8", errors="replace") or "[]")
        except ValueError as exc:
            _record_tool(ctx, "eslint", "failed", ver, project_id=pid, command=res.command, duration=res.duration, error=f"unreadable JSON: {exc}")
            continue
        rows = []
        parse_errors = 0
        for f in data if isinstance(data, list) else []:
            rel = _rel(ctx, f.get("filePath", ""))
            info = lookup.get(rel or "")
            if info is None:
                continue
            for msg in f.get("messages") or []:
                if msg.get("fatal"):
                    parse_errors += 1
                    continue
                rule = msg.get("ruleId") or "eslint"
                sev = "medium" if rule in ("no-eval", "no-implied-eval", "no-new-func", "complexity", "max-depth", "no-unreachable",
                                           "no-dupe-keys", "no-unsafe-finally") or msg.get("severity") == 2 else "low"
                cat = {"complexity": "complexity", "max-depth": "nesting", "max-params": "maintainability", "no-unused-vars": "dead_code",
                       "no-empty": "error_handling", "max-nested-callbacks": "nesting"}.get(rule, "correctness")
                rows.append({"run_id": ctx.run_id, "project_id": info[1], "file_id": info[0], "path": rel, "line": msg.get("line"),
                             "rule_id": f"eslint:{rule}", "category": cat, "severity": sev, "message": str(msg.get("message", ""))[:1000],
                             "basis": "measured", "tool": "eslint", "fingerprint": _fp("eslint", rule, rel, msg.get("line"))})
        with ctx.session() as s:
            for i in range(0, len(rows), 2000):
                ctx.bulk_insert(s, QualityFinding, rows[i : i + 2000])
        total += len(rows)
        _record_tool(ctx, "eslint", "ok", ver, project_id=pid, command=res.command, duration=res.duration, exit_code=res.exit_code,
                     findings=len(rows), output_path=str(res.stdout_path),
                     details={"config": "CIA built-in rules only (project configs and plugins ignored)", "files_not_parsed": parse_errors,
                              "note": "files ESLint's default parser cannot read (TypeScript, Flow, some JSX) are counted as files_not_parsed"})


def _pylint(ctx: PipelineContext, lookup: dict[str, tuple[int, int | None, str]]) -> None:
    st = ctx.settings
    if not st.tools.pylint:
        _record_tool(ctx, "pylint", "disabled")
        return
    py = [rel for rel in lookup if rel.endswith(".py")]
    if not py:
        _record_tool(ctx, "pylint", "skipped", error="no eligible Python files")
        return
    exe = find_tool("pylint", st)
    if not exe:
        _record_tool(ctx, "pylint", "missing")
        ctx.event("info", "pylint is not installed (tools.pylint is enabled)", code="tool_missing")
        return
    ver = tool_version("pylint", exe)
    rc = ctx.tmp_dir / "cia-pylintrc"
    rc.write_text("[MAIN]\nload-plugins=\njobs=1\nunsafe-load-any-extension=no\npersistent=no\n"
                  "ignore=" + ",".join(sorted(set(st.analysis.excluded_dir_names))) + "\n", encoding="utf-8")
    cmd = [exe, f"--rcfile={rc}", "--output-format=json", "--exit-zero", "--recursive=y", "--persistent=n", "."]
    res = run_tool("pylint", cmd, ctx.outputs_dir / "tools", st.tools.timeout_seconds, cwd=ctx.extraction_root)
    if res.status != "ok":
        _record_tool(ctx, "pylint", res.status, ver, command=res.command, duration=res.duration, error=res.stderr_tail)
        return
    try:
        data = json.loads(res.stdout_path.read_text(encoding="utf-8", errors="replace") or "[]")
    except ValueError as exc:
        _record_tool(ctx, "pylint", "failed", ver, command=res.command, duration=res.duration, error=f"unreadable JSON: {exc}")
        return
    rows = []
    for d in data if isinstance(data, list) else []:
        rel = _rel(ctx, d.get("path", ""))
        info = lookup.get(rel or "")
        if info is None:
            continue
        t = d.get("type", "")
        sev = {"fatal": "high", "error": "high", "warning": "medium"}.get(t, "low")
        rows.append({"run_id": ctx.run_id, "project_id": info[1], "file_id": info[0], "path": rel, "line": d.get("line"),
                     "rule_id": f"pylint:{d.get('message-id') or d.get('symbol')}", "category": "correctness" if t in ("error", "fatal") else "style",
                     "severity": sev, "message": str(d.get("message", ""))[:1000], "symbol": d.get("obj") or None, "basis": "measured",
                     "tool": "pylint", "fingerprint": _fp("pylint", d.get("message-id"), rel, d.get("line"))})
    with ctx.session() as s:
        for i in range(0, len(rows), 2000):
            ctx.bulk_insert(s, QualityFinding, rows[i : i + 2000])
    _record_tool(ctx, "pylint", "ok", ver, command=res.command, duration=res.duration, exit_code=res.exit_code, findings=len(rows),
                 output_path=str(res.stdout_path), details={"rcfile": "CIA minimal rcfile (project plugins never loaded)"})


def _radon(ctx: PipelineContext) -> None:
    with ctx.session() as s:
        n = s.execute(
            select(func.count(FileRecord.id)).where(FileRecord.run_id == ctx.run_id, FileRecord.metrics_json.like('%"maintainability_index_tool": "radon"%'))
        ).scalar_one()
        findings = s.execute(
            select(func.count(QualityFinding.id)).where(QualityFinding.run_id == ctx.run_id, QualityFinding.tool == "radon")
        ).scalar_one()
    ver = tool_version("radon", None)
    if not ctx.settings.tools.radon:
        _record_tool(ctx, "radon", "disabled", ver)
        return
    _record_tool(ctx, "radon", "ok" if ver else "missing", ver, findings=int(findings),
                 details={"mode": "in-process library used by the Python analyzer for the maintainability index", "files_with_mi": int(n)})


# --------------------------------------------------------------------------------------------- entry point
def run_quality(ctx: PipelineContext) -> None:
    _reset(ctx)
    with ctx.session() as s:
        projects = s.execute(select(Project).where(Project.run_id == ctx.run_id).order_by(Project.id)).scalars().all()
    tools_steps = 4 if ctx.settings.tools.enabled else 0
    total = len(projects) + tools_steps
    ctx.progress(done=0, total=total, message=f"project quality for {len(projects)} projects", force=True)
    done = 0
    for p in projects:
        ctx.cancel.check()
        try:
            _project_quality(ctx, p, ctx.settings)
        except Exception as exc:  # one project's failure must not stop the others
            ctx.event("error", f"quality analysis failed for {p.uid}: {type(exc).__name__}: {exc}", code="quality_failed", path=p.root_path)
        done += 1
        ctx.progress(done=done)
    if not ctx.settings.tools.enabled:
        for t in EXTERNAL_TOOLS + ("radon",):
            _record_tool(ctx, t, "disabled")
        ctx.event("info", "external quality tools disabled (tools.enabled = false)", code="tools_disabled")
        ctx.progress(done=done, message="quality analysis complete (external tools disabled)", force=True)
        return
    lookup = _file_lookup(ctx)
    for name, fn in (("ruff", _ruff), ("eslint", _eslint), ("pylint", _pylint)):
        ctx.cancel.check()
        ctx.progress(message=f"running {name}", force=True)
        t0 = time.monotonic()
        try:
            fn(ctx, lookup)
        except Exception as exc:
            _record_tool(ctx, name, "failed", error=f"{type(exc).__name__}: {exc}", duration=time.monotonic() - t0)
            ctx.event("warning", f"{name} integration error: {type(exc).__name__}: {exc}", code="tool_failed")
        done += 1
        ctx.progress(done=done)
    _radon(ctx)
    done += 1
    ctx.progress(done=done, message="quality analysis complete", force=True)


__all__ = ["run_quality", "and_", "utcnow"]
