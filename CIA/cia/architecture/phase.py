"""Pipeline phase: architecture analysis per project.

Builds, from static evidence only:
  * import resolution (internal vs external) and a module dependency graph,
  * technology/framework stack (dependencies + imports),
  * layering and dependency-direction violations,
  * API, database, integration, messaging, caching, auth, background and deployment facts,
  * entry points and main execution paths,
  * project-to-project references (shared libraries),
  * Mermaid diagrams (context, component, module dependency, API integration, database ER).
Every statement is stored as an Insight with its basis (observed / static_analysis / hypothesis),
confidence and evidence (path:line). Nothing is invented: absent evidence yields no statement or an
explicit "insufficient evidence" note.
"""

from __future__ import annotations

import json
import posixpath
import re
from collections import Counter, defaultdict
from typing import Any

from sqlalchemy import delete, select, update

from cia.architecture import diagrams as D
from cia.architecture.catalog import LAYER_NAMES, LAYER_VIOLATIONS, lookup
from cia.core.constants import Basis
from cia.database.models import Component, Dependency, FileRecord, ImportRecord, Insight, Project, Relationship, Symbol
from cia.services.context import PipelineContext

SOURCE_ROOT_NAMES = {"src", "source", "lib", "app", "main", "java", "kotlin", "scala", "python", "js", "ts", "server", "client"}
JS_EXTS = [".js", ".ts", ".tsx", ".jsx", ".mjs", ".cjs", ".vue", ".svelte"]


def _ev(path: str | None, line: int | None = None, note: str | None = None) -> dict[str, Any]:
    d: dict[str, Any] = {"path": path}
    if line:
        d["line"] = line
    if note:
        d["note"] = note
    return d


class ProjectArch:
    def __init__(self, ctx: PipelineContext, project: Project) -> None:
        self.ctx = ctx
        self.p = project
        self.root = project.root_path
        self.insights: list[dict[str, Any]] = []
        self.relationships: list[dict[str, Any]] = []
        self.arch: dict[str, Any] = {}

    # ------------------------------------------------------------------
    def rel_to_project(self, path: str) -> str:
        if self.root and path.startswith(self.root + "/"):
            return path[len(self.root) + 1 :]
        return path if not self.root else path

    def insight(self, category: str, statement: str, basis: str, confidence: str, evidence: list[dict[str, Any]]) -> None:
        self.insights.append(
            {
                "run_id": self.ctx.run_id,
                "project_id": self.p.id,
                "category": category,
                "statement": statement[:2000],
                "basis": basis,
                "confidence": confidence,
                "evidence_json": json.dumps(evidence[:20]),
                "source": "cia-architecture",
            }
        )

    def rel(self, source_kind: str, source: str, target_kind: str, target: str, kind: str, observed: bool,
            path: str | None = None, line: int | None = None, weight: int = 1, confidence: str = "high") -> None:
        self.relationships.append(
            {
                "run_id": self.ctx.run_id,
                "project_id": self.p.id,
                "source_kind": source_kind,
                "source": source[:500],
                "target_kind": target_kind,
                "target": target[:500],
                "kind": kind,
                "basis": Basis.OBSERVED if observed else Basis.HYPOTHESIS,
                "confidence": confidence,
                "weight": weight,
                "evidence_path": path,
                "evidence_line": line,
            }
        )

    # ------------------------------------------------------------------
    def run(self) -> None:
        ctx = self.ctx
        with ctx.session() as s:
            files = s.execute(
                select(FileRecord.id, FileRecord.rel_path, FileRecord.language, FileRecord.is_test, FileRecord.is_vendor)
                .where(FileRecord.run_id == ctx.run_id, FileRecord.project_id == self.p.id)
            ).all()
            comps = s.execute(
                select(Component.kind, Component.name, Component.detail, Component.line, Component.metadata_json, FileRecord.rel_path, Component.confidence)
                .join(FileRecord, FileRecord.id == Component.file_id, isouter=True)
                .where(Component.run_id == ctx.run_id, Component.project_id == self.p.id)
            ).all()
            deps = s.execute(
                select(Dependency.ecosystem, Dependency.name, Dependency.version_spec, Dependency.manifest_path, Dependency.line, Dependency.is_direct)
                .where(Dependency.run_id == ctx.run_id, Dependency.project_id == self.p.id)
            ).all()
            imports = s.execute(
                select(ImportRecord.id, ImportRecord.file_id, ImportRecord.module, ImportRecord.line, ImportRecord.is_relative)
                .where(ImportRecord.run_id == ctx.run_id, ImportRecord.project_id == self.p.id)
            ).all()
            namespaces = set(
                s.execute(
                    select(Symbol.name).where(Symbol.run_id == ctx.run_id, Symbol.project_id == self.p.id, Symbol.kind.in_(["namespace", "package"]))
                ).scalars()
            )
        file_by_id = {f.id: f for f in files}
        path_set = {f.rel_path: f.id for f in files}
        lower_paths = {p.lower(): fid for p, fid in path_set.items()}
        suffix_index: dict[str, list[int]] = defaultdict(list)
        for p, fid in path_set.items():
            suffix_index[p.rsplit("/", 1)[-1].lower()].append(fid)

        # ---- module keys (adaptive depth) ----
        src_files = [f for f in files if not f.is_vendor and f.language and f.language not in ("Markdown", "Text")]
        depth = 1
        for d in (1, 2, 3):
            n = len({self.module_of(f.rel_path, d) for f in src_files})
            depth = d
            if n >= 6:
                break
        while depth > 1 and len({self.module_of(f.rel_path, depth) for f in src_files}) > 30:
            depth -= 1
        module_of_file = {f.id: self.module_of(f.rel_path, depth) for f in files}

        # ---- import resolution ----
        resolved_updates: list[dict[str, Any]] = []
        mod_edges: Counter[tuple[str, str]] = Counter()
        edge_evidence: dict[tuple[str, str], tuple[str, int | None]] = {}
        external_counter: Counter[str] = Counter()
        for imp in imports:
            f = file_by_id.get(imp.file_id)
            if f is None:
                continue
            target = self.resolve_import(f.rel_path, f.language, imp.module, imp.is_relative, path_set, lower_paths, suffix_index, namespaces)
            if target is None:
                resolved_updates.append({"id": imp.id, "is_external": True, "resolved_file_id": None})
                external_counter[self.package_name(imp.module, f.language)] += 1
                continue
            if target == -1:  # internal namespace, no single file
                resolved_updates.append({"id": imp.id, "is_external": False, "resolved_file_id": None})
                continue
            resolved_updates.append({"id": imp.id, "is_external": False, "resolved_file_id": target})
            a, b = module_of_file.get(f.id), module_of_file.get(target)
            if a and b and a != b:
                mod_edges[(a, b)] += 1
                edge_evidence.setdefault((a, b), (f.rel_path, imp.line))
        if resolved_updates:
            with ctx.session() as s:
                for i in range(0, len(resolved_updates), 5000):
                    s.execute(update(ImportRecord), resolved_updates[i : i + 5000])

        # ---- layers ----
        modules = sorted({m for m in module_of_file.values() if m})
        layer_of = {m: self.layer_of(m) for m in modules}
        edges_sorted = sorted(((a, b, w) for (a, b), w in mod_edges.items()), key=lambda x: -x[2])
        for a, b, w in edges_sorted[:500]:
            path, line = edge_evidence[(a, b)]
            self.rel("module", a, "module", b, "imports", True, path, line, w)
        violations = []
        for a, b, w in edges_sorted:
            la, lb = layer_of.get(a), layer_of.get(b)
            if la and lb and (la, lb) in LAYER_VIOLATIONS:
                violations.append((a, b, w))
        present_layers = Counter(l for l in layer_of.values() if l and l not in ("shared", "test"))

        # ---- technology stack ----
        stack: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
        for d in deps:
            hit = lookup(d.name) if d.ecosystem != "project" else None
            if hit:
                stack[hit[0]][hit[1]].append(_ev(d.manifest_path, d.line, f"dependency {d.name} {d.version_spec or ''}".strip()))
        for imp in imports:
            hit = lookup(imp.module)
            if hit:
                f = file_by_id.get(imp.file_id)
                if f is not None and len(stack[hit[0]][hit[1]]) < 5:
                    stack[hit[0]][hit[1]].append(_ev(f.rel_path, imp.line, f"import {imp.module}"))

        # ---- components ----
        by_kind: dict[str, list[Any]] = defaultdict(list)
        for c in comps:
            by_kind[c.kind].append(c)
        endpoints = by_kind.get("endpoint", [])
        db_access = by_kind.get("db_access", [])
        tables = by_kind.get("db_table", [])
        relations = by_kind.get("db_relation", [])
        integrations = by_kind.get("integration", [])
        queues = by_kind.get("queue", [])
        caches = by_kind.get("cache", [])
        auths = by_kind.get("auth", [])
        jobs = by_kind.get("background_job", [])
        entry_points = by_kind.get("entry_point", [])
        docker_services = by_kind.get("docker_service", [])
        images = by_kind.get("container_image", [])
        pipelines = by_kind.get("ci_pipeline", [])
        iac = by_kind.get("iac_resource", [])
        tests = by_kind.get("test", [])

        def evs(items: list[Any], n: int = 8) -> list[dict[str, Any]]:
            return [_ev(c.rel_path, c.line, f"{c.kind}: {c.name}") for c in items[:n]]

        frameworks = {cat: sorted(techs) for cat, techs in stack.items()}
        for cat, techs in stack.items():
            for tech, ev in techs.items():
                self.insight(f"technology:{cat}", f"Uses {tech} ({cat.replace('_', ' ')}).", Basis.OBSERVED, "high", ev)
        # API style
        api_style = []
        if endpoints:
            methods = Counter((self.meta(c).get("method") or str(c.name).split(" ", 1)[0]).upper() for c in endpoints)
            api_style.append("HTTP/REST-style endpoints")
            self.insight(
                "api",
                f"{len(endpoints)} HTTP endpoints/routes detected (methods: {', '.join(f'{k} {v}' for k, v in methods.most_common(6))}).",
                Basis.STATIC, "high", evs(endpoints),
            )
        for cat_tech in ("GraphQL", "gRPC"):
            if any(cat_tech in t for t in frameworks.get("api_style", [])):
                api_style.append(cat_tech)
        if any(f.rel_path.lower().endswith((".wsdl", ".asmx", ".svc")) for f in files):
            api_style.append("SOAP/WCF (service files present)")
        # Database architecture
        dbs = set(frameworks.get("database", [])) | {str(self.meta(c)["technology"]) for c in db_access if self.meta(c).get("technology")}
        orm = frameworks.get("orm", [])
        if db_access or tables or dbs or orm:
            parts = []
            if dbs:
                parts.append("database engines referenced: " + ", ".join(sorted(dbs)))
            if orm:
                parts.append("data access via " + ", ".join(orm))
            if db_access:
                parts.append(f"{len(db_access)} database-access sites in code")
            if tables:
                parts.append(f"{len(tables)} tables defined in SQL/ORM")
            self.insight("database", "; ".join(parts) + ".", Basis.STATIC, "high" if (dbs or tables) else "medium", evs(db_access or tables))
        # Integrations
        hosts = Counter()
        for c in integrations:
            host = self.meta(c).get("host") or c.name
            hosts[str(host)] += 1
        if integrations:
            self.insight("integration", f"Outbound integrations detected: {', '.join(h for h, _ in hosts.most_common(10))}.", Basis.STATIC, "medium", evs(integrations))
        for label, items, cat in (("Messaging/queues", queues, "messaging"), ("Caching", caches, "caching"), ("Authentication/authorization", auths, "auth"),
                                  ("Background processing", jobs, "background")):
            techs = sorted({str(self.meta(c).get("technology") or c.name) for c in items})
            fw = frameworks.get({"messaging": "messaging", "caching": "cache", "auth": "auth", "background": "background"}[cat], [])
            if items or fw:
                self.insight(cat, f"{label}: {', '.join((techs + fw)[:10])} ({len(items)} code sites).", Basis.STATIC, "high" if items else "medium",
                             evs(items) or [e for t in fw for e in stack[{'messaging': 'messaging', 'caching': 'cache', 'auth': 'auth', 'background': 'background'}[cat]][t][:2]])
        # Deployment
        deploy = []
        if images:
            deploy.append(f"container images built from: {', '.join(sorted({c.name for c in images})[:6])}")
        if docker_services:
            deploy.append(f"{len(docker_services)} docker-compose services ({', '.join(sorted({c.name for c in docker_services})[:8])})")
        if iac:
            deploy.append(f"{len(iac)} infrastructure-as-code resources")
        if pipelines:
            deploy.append(f"CI/CD pipelines: {', '.join(sorted({c.name for c in pipelines})[:5])}")
        if deploy:
            self.insight("deployment", "Deployment evidence: " + "; ".join(deploy) + ".", Basis.OBSERVED, "high", evs(images + docker_services + iac + pipelines))
        else:
            self.insight("deployment", "No deployment configuration (Dockerfile, compose, IaC, CI pipeline) found in this project.", Basis.OBSERVED, "high", [])
        # Entry points & execution paths
        eps = [{"name": c.name, "path": c.rel_path, "line": c.line, "detail": c.detail} for c in entry_points[:30]]
        exec_paths = []
        for c in entry_points[:10]:
            fid = path_set.get(c.rel_path or "")
            if fid is None:
                continue
            m = module_of_file.get(fid)
            nxt = [b for (a, b), _w in mod_edges.most_common() if a == m][:6]
            exec_paths.append({"entry": f"{c.rel_path}:{c.line or ''}", "module": m, "calls_into_modules": nxt, "basis": "static imports (not runtime traces)"})
        if eps:
            self.insight("entry_points", f"{len(eps)} entry points: " + ", ".join(f"{e['path']}:{e['line'] or '?'}" for e in eps[:6]), Basis.STATIC, "high",
                         [_ev(e["path"], e["line"], e["name"]) for e in eps[:10]])
        # Architecture style (hypotheses, explicitly labelled)
        styles = []
        layer_set = set(present_layers)
        mod_names = {m.split("/")[-1].lower() for m in modules}
        if {"presentation", "domain"} <= layer_set and ("controllers" in mod_names or "views" in mod_names) and ("models" in mod_names):
            styles.append(("MVC-style separation (controllers/views + models)", "medium"))
        if {"presentation", "application", "data"} <= layer_set:
            styles.append(("Layered architecture (presentation / service / data-access folders)", "medium"))
        if {"domain", "infrastructure"} <= layer_set and ("application" in layer_set):
            styles.append(("Clean/hexagonal-style layering (domain / application / infrastructure)", "low"))
        if len(docker_services) >= 3 and len({c.rel_path for c in images}) >= 2:
            styles.append(("Multiple deployable services (microservice-style deployment)", "low"))
        if not styles and src_files:
            styles.append(("No recognisable layering convention in folder structure", "low"))
        for st, conf in styles:
            self.insight("architecture_style", st + " - inferred from folder names and import directions, not from documentation.", Basis.HYPOTHESIS, conf,
                         [_ev(self.root or ".", None, f"modules: {', '.join(modules[:12])}")])
        if violations:
            self.insight(
                "dependency_direction",
                f"{len(violations)} import edges point from inner/lower layers to presentation/infrastructure layers (e.g. "
                + ", ".join(f"{a} -> {b}" for a, b, _ in violations[:5]) + ").",
                Basis.STATIC, "medium", [_ev(*edge_evidence[(a, b)]) for a, b, _ in violations[:8]],
            )
        # Testing evidence
        test_files = [f for f in files if f.is_test]
        if test_files or tests:
            self.insight("testing", f"{len(test_files)} test files, {len(tests)} test cases/suites detected.", Basis.STATIC, "high",
                         [_ev(f.rel_path) for f in test_files[:5]])
        else:
            self.insight("testing", "No test files or test cases detected.", Basis.OBSERVED, "high", [])
        # Application vs library hint
        if entry_points or endpoints:
            self.insight("project_type", "Runnable application (entry points or HTTP endpoints present).", Basis.STATIC, "medium", evs(entry_points or endpoints, 3))
        elif src_files:
            self.insight("project_type", "No entry points or endpoints found: possibly a library, a component of a larger system, or incomplete.", Basis.HYPOTHESIS, "low", [])

        # ---- diagrams ----
        db_nodes = [(t, True) for t in sorted(dbs)] + [(f"tables ({len(tables)})", True)] * (1 if tables and not dbs else 0)
        ext_nodes = [(h, True) for h, _ in hosts.most_common(8)]
        mq_nodes = [(t, True) for t in sorted({str(self.meta(c).get("technology") or c.name) for c in queues})] + [
            (t, False) for t in frameworks.get("messaging", []) if not queues
        ]
        cache_nodes = [(t, True) for t in sorted({str(self.meta(c).get("technology") or c.name) for c in caches})] + [
            (t, False) for t in frameworks.get("cache", []) if not caches
        ]
        diagrams: dict[str, Any] = {}
        diagrams["system_context"] = {"mermaid": D.context_diagram(self.p.name, bool(endpoints), db_nodes, ext_nodes, mq_nodes, cache_nodes), "legend": D.LEGEND}
        if modules:
            layers: dict[str, list[str]] = defaultdict(list)
            for m in modules:
                layers[layer_of.get(m) or "other"].append(m)
            diagrams["component"] = {"mermaid": D.component_diagram(dict(layers), edges_sorted, [h for h, _ in hosts.most_common(6)]),
                                     "legend": D.LEGEND + " Layers are inferred from folder names."}
            diagrams["module_dependency"] = {"mermaid": D.module_diagram(layer_of, edges_sorted), "legend": D.LEGEND}
        if endpoints:
            groups: dict[str, list[str]] = defaultdict(list)
            for c in endpoints:
                groups[module_of_file.get(path_set.get(c.rel_path or ""), "") or (c.rel_path or "?")].append(str(c.name))
            outbound = []
            for c in integrations[:30]:
                m = module_of_file.get(path_set.get(c.rel_path or ""), "")
                outbound.append((m or (c.rel_path or "?"), str(self.meta(c).get("host") or c.name)))
            diagrams["api_integration"] = {"mermaid": D.api_diagram(dict(groups), outbound), "legend": D.LEGEND}
        er_tables: dict[str, list[dict]] = {}
        for c in tables:
            cols = self.meta(c).get("columns") or []
            norm = []
            for col in cols:
                if isinstance(col, dict):
                    norm.append(col)
                else:
                    norm.append({"name": str(col)})
            er_tables[str(c.name)] = norm
        er_rel = []
        for c in relations:
            md = self.meta(c)
            a, b = md.get("from_table"), md.get("to_table")
            if a and b:
                er_rel.append((str(a), str(b), ",".join(md.get("columns") or []) if isinstance(md.get("columns"), list) else "FK"))
                self.rel("table", str(a), "table", str(b), "foreign_key", True, c.rel_path, c.line)
        if er_tables and (er_rel or len(er_tables) >= 2):
            diagrams["database"] = {"mermaid": D.er_diagram(er_tables, er_rel),
                                    "legend": "Tables and foreign keys parsed from SQL DDL / ORM models (observed). Missing relations may exist in the live database."}
        elif tables:
            diagrams["database"] = {"mermaid": None, "legend": "Insufficient schema evidence for an ER diagram (fewer than two tables or no column data)."}

        self.arch = {
            "module_depth": depth,
            "modules": [{"name": m, "layer": layer_of.get(m)} for m in modules[:200]],
            "module_edges": [{"from": a, "to": b, "imports": w} for a, b, w in edges_sorted[:200]],
            "layer_violations": [{"from": a, "to": b, "imports": w} for a, b, w in violations[:50]],
            "frameworks": frameworks,
            "api_style": api_style,
            "endpoint_count": len(endpoints),
            "endpoints_sample": [{"endpoint": str(c.name), "path": c.rel_path, "line": c.line} for c in endpoints[:100]],
            "databases": sorted(dbs),
            "orm": orm,
            "tables": len(tables),
            "integrations": [{"target": h, "sites": n} for h, n in hosts.most_common(30)],
            "external_packages_top": [{"package": n, "imports": c} for n, c in external_counter.most_common(30)],
            "messaging": sorted({str(self.meta(c).get("technology") or c.name) for c in queues}) or frameworks.get("messaging", []),
            "caching": sorted({str(self.meta(c).get("technology") or c.name) for c in caches}) or frameworks.get("cache", []),
            "auth": sorted({str(self.meta(c).get("technology") or c.name) for c in auths})[:20] or frameworks.get("auth", []),
            "background": sorted({str(self.meta(c).get("technology") or c.name) for c in jobs})[:20] or frameworks.get("background", []),
            "deployment": deploy,
            "entry_points": eps,
            "execution_paths": exec_paths,
            "style_hypotheses": [s for s, _ in styles],
            "diagrams": diagrams,
            "evidence_note": "Derived from static analysis of source and configuration; no code was executed.",
        }

    # ------------------------------------------------------------------
    def module_of(self, path: str, depth: int) -> str:
        rel = self.rel_to_project(path)
        parts = rel.split("/")[:-1]
        # skip conventional source roots and Java-style reverse-domain prefixes
        while parts and parts[0].lower() in SOURCE_ROOT_NAMES and len(parts) > 1:
            parts = parts[1:]
        while len(parts) > 1 and parts[0].lower() in ("com", "org", "net", "io", "de", "eg", "uk"):
            parts = parts[2:] if len(parts) > 2 else parts[1:]
        if not parts:
            return "(root)"
        return "/".join(parts[:depth])

    @staticmethod
    def layer_of(module: str) -> str | None:
        for part in reversed(module.lower().split("/")):
            if part in LAYER_NAMES:
                return LAYER_NAMES[part]
        return None

    @staticmethod
    def meta(c: Any) -> dict[str, Any]:
        try:
            return json.loads(c.metadata_json) if c.metadata_json else {}
        except (ValueError, TypeError):
            return {}

    @staticmethod
    def package_name(module: str, language: str | None) -> str:
        m = module.strip()
        if language in ("JavaScript", "TypeScript", "Vue", "Svelte"):
            if m.startswith("@"):
                return "/".join(m.split("/")[:2])
            return m.split("/")[0]
        if language == "Python":
            return m.split(".")[0]
        if language in ("Java", "Kotlin", "Scala", "C#"):
            return ".".join(m.split(".")[:2])
        if language == "PHP":
            return "\\".join(m.split("\\")[:2])
        return m.split("/")[0]

    def resolve_import(self, src_path: str, language: str | None, module: str, is_relative: bool, paths: dict[str, int],
                       lower_paths: dict[str, int], suffix_index: dict[str, list[int]], namespaces: set[str]) -> int | None:
        """File id the import refers to, -1 for an internal namespace without a single file, None = external."""
        src_dir = posixpath.dirname(src_path)
        mod = module.strip().strip("'\"")
        if not mod:
            return None
        if language == "Python":
            if is_relative or mod.startswith("."):
                dots = len(mod) - len(mod.lstrip("."))
                base = src_dir
                for _ in range(max(0, dots - 1)):
                    base = posixpath.dirname(base)
                rest = mod.lstrip(".").replace(".", "/")
                cand = posixpath.join(base, rest) if rest else base
                for c in (cand + ".py", cand + "/__init__.py"):
                    if c in paths:
                        return paths[c]
                return -1
            rel = mod.replace(".", "/")
            roots = {self.root, posixpath.join(self.root, "src") if self.root else "src"}
            # The project root directory can itself be the top-level importable package (the archive's
            # top folder *is* the package), so an absolute import repeats the root's leaf (root "pkg",
            # import "pkg.app" -> file "pkg/app.py"). Resolving from the root's parent then finds it.
            if self.root:
                roots.add(posixpath.dirname(self.root))
            for r in roots:
                for c in (posixpath.join(r, rel + ".py") if r else rel + ".py", posixpath.join(r, rel, "__init__.py") if r else rel + "/__init__.py"):
                    if c in paths:
                        return paths[c]
            # module in a sub-folder of the project (e.g. backend/app/x.py imported as app.x), or at the
            # project root itself when the root is the package (match an exact path, not only a suffix)
            leaf = (rel.rsplit("/", 1)[-1] + ".py").lower()
            for fid in suffix_index.get(leaf, []):
                p = self._path_of(fid, paths)
                if p == rel + ".py" or p.endswith("/" + rel + ".py"):
                    return fid
            for fid in suffix_index.get("__init__.py", []):
                p = self._path_of(fid, paths)
                if p == rel + "/__init__.py" or p.endswith("/" + rel + "/__init__.py"):
                    return fid
            return None
        if language in ("JavaScript", "TypeScript", "Vue", "Svelte"):
            if mod.startswith((".", "/")):
                cand = posixpath.normpath(posixpath.join(src_dir, mod)) if not mod.startswith("/") else mod.lstrip("/")
                for ext in ["", *JS_EXTS]:
                    if cand + ext in paths:
                        return paths[cand + ext]
                for ext in JS_EXTS:
                    if f"{cand}/index{ext}" in paths:
                        return paths[f"{cand}/index{ext}"]
                return -1
            if mod.startswith(("@/", "~/")):
                return -1
            return None
        if language in ("Java", "Kotlin", "Scala", "Groovy"):
            rel = mod.replace(".", "/").rstrip("/*")
            leaf = rel.rsplit("/", 1)[-1]
            for ext in (".java", ".kt", ".scala", ".groovy"):
                for fid in suffix_index.get((leaf + ext).lower(), []):
                    if self._path_of(fid, paths).lower().endswith((rel + ext).lower()):
                        return fid
            pkg = mod.rsplit(".", 1)[0]
            if any(ns == pkg or ns.startswith(pkg + ".") or pkg.startswith(ns + ".") for ns in namespaces):
                return -1
            return None
        if language == "C#":
            m = mod.replace("static ", "").split("=")[-1].strip()
            if any(ns == m or ns.startswith(m + ".") or m.startswith(ns + ".") for ns in namespaces):
                return -1
            return None
        if language == "PHP":
            rel = mod.replace("\\", "/").strip("/")
            leaf = rel.rsplit("/", 1)[-1] + ".php"
            for fid in suffix_index.get(leaf.lower(), []):
                p = self._path_of(fid, paths)
                tail = "/".join(rel.split("/")[1:]) + ".php"
                if p.lower().endswith(tail.lower()):
                    return fid
            if any(mod.startswith(ns) for ns in namespaces):
                return -1
            return None
        if language in ("C", "C++", "C/C++ Header", "Objective-C"):
            cand = posixpath.normpath(posixpath.join(src_dir, mod))
            if cand in paths:
                return paths[cand]
            leaf = mod.rsplit("/", 1)[-1].lower()
            hits = suffix_index.get(leaf, [])
            return hits[0] if len(hits) == 1 else (-1 if hits else None)
        return None

    def _path_of(self, fid: int, paths: dict[str, int]) -> str:
        if not hasattr(self, "_rev"):
            self._rev = {v: k for k, v in paths.items()}
        return self._rev.get(fid, "")


def _project_references(ctx: PipelineContext, projects: list[Project]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Project -> project references from csproj ProjectReference and npm file:/workspace: specs."""
    rels: list[dict[str, Any]] = []
    insights: list[dict[str, Any]] = []
    by_root = {p.root_path: p for p in projects}
    by_name = defaultdict(list)
    for p in projects:
        by_name[(p.manifest_name or p.name).lower()].append(p)
    referenced_by: dict[int, set[int]] = defaultdict(set)
    with ctx.session() as s:
        deps = s.execute(
            select(Dependency.project_id, Dependency.ecosystem, Dependency.name, Dependency.version_spec, Dependency.manifest_path, Dependency.line)
            .where(Dependency.run_id == ctx.run_id)
        ).all()
    for d in deps:
        if d.project_id is None:
            continue
        target: Project | None = None
        if d.ecosystem == "project" and d.manifest_path:
            ref = posixpath.normpath(posixpath.join(posixpath.dirname(d.manifest_path), d.name.replace("\\", "/")))
            cand = posixpath.dirname(ref)
            while cand and cand not in by_root:
                cand = posixpath.dirname(cand)
            target = by_root.get(cand) if cand else by_root.get("")
        elif d.ecosystem == "npm" and d.version_spec and re.match(r"^(file:|link:|workspace:)", d.version_spec):
            if d.version_spec.startswith("workspace:"):
                cands = by_name.get(d.name.lower(), [])
                target = cands[0] if len(cands) == 1 else None
            elif d.manifest_path:
                ref = posixpath.normpath(posixpath.join(posixpath.dirname(d.manifest_path), d.version_spec.split(":", 1)[1]))
                target = by_root.get(ref)
        if target is not None and target.id != d.project_id:
            referenced_by[target.id].add(d.project_id)
            rels.append({"run_id": ctx.run_id, "project_id": d.project_id, "source_kind": "project", "source": str(d.project_id),
                         "target_kind": "project", "target": str(target.id), "kind": "references_project", "basis": Basis.OBSERVED,
                         "confidence": "high", "weight": 1, "evidence_path": d.manifest_path, "evidence_line": d.line})
    uid = {p.id: p.uid for p in projects}
    for target_id, srcs in referenced_by.items():
        if len(srcs) >= 2:
            insights.append({"run_id": ctx.run_id, "project_id": target_id, "category": "shared_library",
                             "statement": f"Referenced as a project dependency by {len(srcs)} projects ({', '.join(sorted(uid[s] for s in srcs))}): shared library candidate.",
                             "basis": Basis.STATIC, "confidence": "high", "evidence_json": json.dumps([]), "source": "cia-architecture"})
    return rels, insights


def run_architecture(ctx: PipelineContext) -> None:
    from cia.discovery.phase import refresh_project_stats

    refresh_project_stats(ctx)  # code_lines are known now
    with ctx.session() as s:
        s.execute(delete(Insight).where(Insight.run_id == ctx.run_id, Insight.source == "cia-architecture"))
        s.execute(delete(Relationship).where(Relationship.run_id == ctx.run_id))
        projects = s.execute(select(Project).where(Project.run_id == ctx.run_id).order_by(Project.id)).scalars().all()
    ctx.progress(total=len(projects), done=0, force=True)
    for i, p in enumerate(projects, 1):
        ctx.cancel.check()
        pa = ProjectArch(ctx, p)
        try:
            pa.run()
        except Exception as exc:  # one project's failure must not stop the others
            ctx.event("error", f"architecture analysis failed for {p.uid}: {type(exc).__name__}: {exc}", code="architecture_failed", path=p.root_path)
            continue
        with ctx.session() as s:
            ctx.bulk_insert(s, Insight, pa.insights)
            for j in range(0, len(pa.relationships), 2000):
                ctx.bulk_insert(s, Relationship, pa.relationships[j : j + 2000])
            fw = pa.arch.get("frameworks", {})
            s.execute(
                update(Project)
                .where(Project.id == p.id)
                .values(architecture_json=json.dumps(pa.arch, default=str), frameworks_json=json.dumps(fw))
            )
        ctx.progress(done=i, message=f"{p.uid} {p.name}")
    rels, ins = _project_references(ctx, projects)
    with ctx.session() as s:
        ctx.bulk_insert(s, Relationship, rels)
        ctx.bulk_insert(s, Insight, ins)
    ctx.progress(done=len(projects), message="architecture analysis complete", force=True)
