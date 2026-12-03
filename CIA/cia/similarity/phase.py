"""Pipeline phase: cross-project intelligence.

* Exact duplicate files (SHA-256 groups) and near-duplicate source files (MinHash/LSH signatures).
* Project similarity matrix from content overlap, structure overlap, near-duplicate files and dependencies.
  Name similarity is reported but NEVER used alone to classify projects as duplicates.
* Shared components: identical directory subtrees (Merkle hashes) present in several projects.
* Repeated database schemas, repeated API surfaces, similar container/CI configuration.
* Common dependencies, technology portfolio map, inactive/incomplete project evidence.
* Reuse / consolidation opportunities -> Recommendation rows; then the portfolio recommendation pass.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
from collections import Counter, defaultdict
from datetime import timedelta
from itertools import combinations
from typing import Any

from sqlalchemy import delete, func, select, update

from cia.core.constants import Basis, ExtractionStatus
from cia.database.models import (
    AnalysisRun,
    Component,
    ContentSignature,
    Dependency,
    DuplicateCandidate,
    FileRecord,
    Insight,
    Project,
    ProjectSimilarity,
    Recommendation,
)
from cia.services.context import PipelineContext
from cia.similarity.signature import estimate_jaccard, lsh_bands

TRIVIAL_BYTES = 64
MAX_GROUP_EVIDENCE = 50
MAX_SIMILAR_PAIRS = 20000


def _norm_name(name: str) -> str:
    n = name.lower()
    n = re.sub(r"[\s_\-.]*(v\d+(\.\d+)*|\d+(\.\d+)+|old|new|backup|bak|copy|final|latest|\(\d+\)|\d+)$", "", n)
    return re.sub(r"[^a-z0-9]", "", n)


def name_similarity(a: str, b: str) -> float:
    return round(difflib.SequenceMatcher(None, _norm_name(a), _norm_name(b)).ratio(), 3)


def _jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    return inter / (len(a) + len(b) - inter)


def run_cross_project(ctx: PipelineContext) -> None:
    with ctx.session() as s:
        s.execute(delete(DuplicateCandidate).where(DuplicateCandidate.run_id == ctx.run_id))
        s.execute(delete(ProjectSimilarity).where(ProjectSimilarity.run_id == ctx.run_id))
        s.execute(delete(Insight).where(Insight.run_id == ctx.run_id, Insight.source == "cia-cross-project"))
        s.execute(delete(Recommendation).where(Recommendation.run_id == ctx.run_id))
        projects = s.execute(select(Project).where(Project.run_id == ctx.run_id).order_by(Project.id)).scalars().all()
    steps = 8
    ctx.progress(total=steps, done=0, message="exact duplicates", force=True)
    summary: dict[str, Any] = {}
    summary["exact_duplicates"] = _exact_duplicates(ctx)
    ctx.progress(done=1, message="near-duplicate files")
    similar_pairs = _similar_files(ctx) if ctx.settings.analysis.similarity_enabled else []
    summary["similar_file_pairs"] = len(similar_pairs)
    ctx.progress(done=2, message="project similarity")
    summary["project_pairs"] = _project_similarity(ctx, projects, similar_pairs)
    ctx.progress(done=3, message="shared components")
    summary["shared_components"] = _shared_components(ctx, projects)
    ctx.progress(done=4, message="schemas, APIs, configuration")
    summary["repeated"] = _repeated_structures(ctx, projects)
    ctx.progress(done=5, message="common dependencies and technology map")
    summary["common_dependencies"], summary["technology_map"] = _portfolio_maps(ctx, projects)
    ctx.progress(done=6, message="activity and completeness evidence")
    summary["inactive_or_incomplete"] = _activity(ctx, projects)
    ctx.progress(done=7, message="recommendations")
    from cia.architecture.recommendations import generate_recommendations

    summary["recommendations"] = generate_recommendations(ctx)
    with ctx.session() as s:
        s.execute(update(AnalysisRun).where(AnalysisRun.id == ctx.run_id).values(summary_json=json.dumps(summary, default=str)))
    ctx.progress(done=steps, message="cross-project analysis complete", force=True)


# --------------------------------------------------------------------------- exact duplicates
def _exact_duplicates(ctx: PipelineContext) -> dict[str, Any]:
    with ctx.session() as s:
        groups = s.execute(
            select(FileRecord.sha256, func.count(FileRecord.id), func.max(FileRecord.size_bytes), func.count(func.distinct(FileRecord.project_id)))
            .where(
                FileRecord.run_id == ctx.run_id,
                FileRecord.sha256.is_not(None),
                FileRecord.size_bytes >= TRIVIAL_BYTES,
                FileRecord.extraction_status.in_([ExtractionStatus.EXTRACTED, ExtractionStatus.NOT_APPLICABLE]),
                FileRecord.is_vendor.is_(False),
            )
            .group_by(FileRecord.sha256)
            .having(func.count(FileRecord.id) > 1)
            .order_by((func.count(FileRecord.id) * func.max(FileRecord.size_bytes)).desc())
        ).all()
        rows = []
        wasted = 0
        cross = 0
        for sha, n, size, nproj in groups:
            wasted += (n - 1) * (size or 0)
            if nproj > 1:
                cross += 1
            if len(rows) < 50000:
                members = s.execute(
                    select(FileRecord.rel_path, FileRecord.project_id).where(FileRecord.run_id == ctx.run_id, FileRecord.sha256 == sha).limit(MAX_GROUP_EVIDENCE)
                ).all()
                rows.append(
                    {
                        "run_id": ctx.run_id, "kind": "exact_file_group", "group_key": sha, "left_ref": members[0][0],
                        "right_ref": members[1][0] if len(members) > 1 else None,
                        "left_project_id": members[0][1], "right_project_id": members[1][1] if len(members) > 1 else None,
                        "member_count": n, "size_bytes": size, "similarity": 1.0, "method": "sha256", "classification": "identical content",
                        "confidence": "high",
                        "evidence_json": json.dumps({"paths": [m[0] for m in members], "projects": sorted({m[1] for m in members if m[1]}), "distinct_projects": nproj}),
                    }
                )
        for i in range(0, len(rows), 2000):
            ctx.bulk_insert(s, DuplicateCandidate, rows[i : i + 2000])
    return {"groups": len(groups), "redundant_bytes": wasted, "cross_project_groups": cross, "stored_groups": len(rows)}


# --------------------------------------------------------------------------- near duplicates
def _similar_files(ctx: PipelineContext) -> list[tuple[str, str, float]]:
    thr = ctx.settings.analysis.similar_file_threshold
    max_bucket = ctx.settings.analysis.max_lsh_bucket_size
    with ctx.session() as s:
        sigs = s.execute(select(ContentSignature.sha256, ContentSignature.signature).where(ContentSignature.run_id == ctx.run_id)).all()
    buckets: dict[bytes, list[int]] = defaultdict(list)
    for idx, (_sha, sig) in enumerate(sigs):
        for band in lsh_bands(sig):
            buckets[band].append(idx)
    seen: set[tuple[int, int]] = set()
    pairs: list[tuple[str, str, float]] = []
    skipped_buckets = 0
    for members in buckets.values():
        if len(members) < 2:
            continue
        if len(members) > max_bucket:
            skipped_buckets += 1
            continue
        for a, b in combinations(members, 2):
            key = (a, b) if a < b else (b, a)
            if key in seen:
                continue
            seen.add(key)
            j = estimate_jaccard(sigs[a][1], sigs[b][1])
            if j >= thr:
                pairs.append((sigs[a][0], sigs[b][0], j))
    if skipped_buckets:
        ctx.event("info", f"{skipped_buckets} very large similarity buckets skipped (analysis.max_lsh_bucket_size={max_bucket}); "
                  "near-duplicate detection is incomplete for very common boilerplate", code="lsh_bucket_skipped")
    pairs.sort(key=lambda x: -x[2])
    stored = pairs[:MAX_SIMILAR_PAIRS]
    if len(pairs) > MAX_SIMILAR_PAIRS:
        ctx.event("info", f"{len(pairs)} near-duplicate file pairs found; the {MAX_SIMILAR_PAIRS} most similar are stored", code="similar_pairs_capped")
    shas = {x for p in stored for x in p[:2]}
    rep: dict[str, tuple[str, int | None]] = {}
    with ctx.session() as s:
        shas_l = list(shas)
        for i in range(0, len(shas_l), 900):
            for sha, path, pid in s.execute(
                select(FileRecord.sha256, FileRecord.rel_path, FileRecord.project_id).where(FileRecord.run_id == ctx.run_id, FileRecord.sha256.in_(shas_l[i : i + 900]))
            ).all():
                rep.setdefault(sha, (path, pid))
        rows = []
        for a, b, j in stored:
            pa, pb = rep.get(a, ("?", None)), rep.get(b, ("?", None))
            rows.append(
                {
                    "run_id": ctx.run_id, "kind": "similar_file", "group_key": f"{a[:16]}:{b[:16]}", "left_ref": pa[0], "right_ref": pb[0],
                    "left_project_id": pa[1], "right_project_id": pb[1], "member_count": 2, "similarity": round(j, 3),
                    "method": "minhash-oph-32 (token 5-shingles)", "classification": "near-duplicate source", "confidence": "medium",
                    "evidence_json": json.dumps({"left_sha256": a, "right_sha256": b, "estimated_jaccard": round(j, 3)}),
                }
            )
        for i in range(0, len(rows), 2000):
            ctx.bulk_insert(s, DuplicateCandidate, rows[i : i + 2000])
    return pairs


# --------------------------------------------------------------------------- project similarity
def _project_sets(ctx: PipelineContext, projects: list[Project]) -> tuple[dict[int, set[str]], dict[int, set[str]], dict[int, set[str]], dict[str, set[int]]]:
    content: dict[int, set[str]] = defaultdict(set)
    structure: dict[int, set[str]] = defaultdict(set)
    deps: dict[int, set[str]] = defaultdict(set)
    sha_projects: dict[str, set[int]] = defaultdict(set)
    roots = {p.id: p.root_path for p in projects}
    with ctx.session() as s:
        last = 0
        while True:
            rows = s.execute(
                select(FileRecord.id, FileRecord.project_id, FileRecord.rel_path, FileRecord.sha256, FileRecord.size_bytes)
                .where(FileRecord.run_id == ctx.run_id, FileRecord.project_id.is_not(None), FileRecord.is_vendor.is_(False), FileRecord.id > last)
                .order_by(FileRecord.id)
                .limit(20000)
            ).all()
            if not rows:
                break
            for fid, pid, rel, sha, size in rows:
                last = fid
                root = roots.get(pid, "")
                rp = rel[len(root) + 1 :] if root and rel.startswith(root + "/") else rel
                if "/.git/" in "/" + rp + "/" or rp.startswith(".git/"):
                    continue
                structure[pid].add(rp.lower())
                if sha and (size or 0) >= TRIVIAL_BYTES:
                    content[pid].add(sha)
                    sha_projects[sha].add(pid)
        for pid, eco, name in s.execute(
            select(Dependency.project_id, Dependency.ecosystem, Dependency.name).where(Dependency.run_id == ctx.run_id, Dependency.is_direct.is_(True))
        ).all():
            if pid is not None and eco != "project":
                deps[pid].add(f"{eco}:{name.lower()}")
    return content, structure, deps, sha_projects


def _pair_counts(sets: dict[int, set[str]], cap: int = 400) -> Counter:
    inv: dict[str, list[int]] = defaultdict(list)
    for pid, items in sets.items():
        for it in items:
            inv[it].append(pid)
    counts: Counter = Counter()
    for pids in inv.values():
        if 1 < len(pids) <= cap:
            for a, b in combinations(sorted(pids), 2):
                counts[(a, b)] += 1
    return counts


def _project_similarity(ctx: PipelineContext, projects: list[Project], similar_pairs: list[tuple[str, str, float]]) -> dict[str, Any]:
    content, structure, deps, sha_projects = _project_sets(ctx, projects)
    c_counts = _pair_counts(content)
    s_counts = _pair_counts(structure)
    d_counts = _pair_counts(deps)
    # near-duplicate file links between projects
    near: dict[tuple[int, int], set[str]] = defaultdict(set)
    for a, b, _j in similar_pairs:
        for pa in sha_projects.get(a, ()):
            for pb in sha_projects.get(b, ()):
                if pa != pb:
                    k = (min(pa, pb), max(pa, pb))
                    near[k].add(a if pa == k[0] else b)
    pairs = set(c_counts) | set(s_counts) | set(near) | {k for k, v in d_counts.items() if v >= 3}
    pmap = {p.id: p for p in projects}
    rows, dup_rows = [], []
    classified = Counter()
    for a, b in pairs:
        pa, pb = pmap.get(a), pmap.get(b)
        if pa is None or pb is None:
            continue
        ca, cb = content.get(a, set()), content.get(b, set())
        inter = c_counts.get((a, b), 0)
        cj = inter / (len(ca) + len(cb) - inter) if (ca or cb) and (len(ca) + len(cb) - inter) else 0.0
        cont_ab = inter / len(ca) if ca else 0.0
        cont_ba = inter / len(cb) if cb else 0.0
        sa, sb = structure.get(a, set()), structure.get(b, set())
        si = s_counts.get((a, b), 0)
        sj = si / (len(sa) + len(sb) - si) if (len(sa) + len(sb) - si) else 0.0
        da, db = deps.get(a, set()), deps.get(b, set())
        di = d_counts.get((a, b), 0)
        dj = di / (len(da) + len(db) - di) if (len(da) + len(db) - di) else 0.0
        nf = len(near.get((a, b), ()))
        sim_ratio = min(1.0, nf / max(1, min(len(ca), len(cb)))) if (ca and cb) else 0.0
        ns = name_similarity(pa.name, pb.name)
        combined = round(0.5 * cj + 0.2 * sj + 0.15 * sim_ratio + 0.15 * dj, 4)
        cls, conf = None, "low"
        small = min(len(ca), len(cb))
        if cj >= 0.9 and small >= 3:
            cls, conf = "near-identical copies", "high"
        elif (cj >= 0.5 or (sj >= 0.6 and (cj >= 0.3 or sim_ratio >= 0.5))) and small >= 3:
            cls, conf = "likely versions of the same product", "high" if ns >= 0.7 else "medium"
        elif max(cont_ab, cont_ba) >= 0.8 and small >= 5:
            cls, conf = "one project contains a copy of the other (embedded copy or fork)", "medium"
        elif sj >= 0.5 and sim_ratio >= 0.3 and small >= 3:
            cls, conf = "similar structure with diverged content (possible older/newer generation)", "low"
        elif dj >= 0.7 and min(len(da), len(db)) >= 5:
            cls, conf = "similar technology profile (shared dependency set)", "low"
        elif combined >= ctx.settings.analysis.project_similarity_threshold:
            cls, conf = "related (partial overlap)", "low"
        if combined < 0.02 and cls is None:
            continue
        evidence = {
            "shared_identical_files": inter, "files_a": len(ca), "files_b": len(cb), "shared_relative_paths": si,
            "near_duplicate_files": nf, "shared_direct_dependencies": di, "name_similarity_note": "supporting evidence only",
        }
        rows.append(
            {"run_id": ctx.run_id, "project_a_id": a, "project_b_id": b, "content_jaccard": round(cj, 4), "containment_a_in_b": round(cont_ab, 4),
             "containment_b_in_a": round(cont_ba, 4), "structure_jaccard": round(sj, 4), "dependency_jaccard": round(dj, 4),
             "similar_file_ratio": round(sim_ratio, 4), "name_similarity": ns, "combined": combined, "classification": cls,
             "confidence": conf, "evidence_json": json.dumps(evidence)}
        )
        if cls:
            classified[cls] += 1
            if cls != "similar technology profile (shared dependency set)":
                dup_rows.append(
                    {"run_id": ctx.run_id, "kind": "similar_project", "group_key": f"{pa.uid}:{pb.uid}", "left_ref": pa.uid, "right_ref": pb.uid,
                     "left_project_id": a, "right_project_id": b, "member_count": 2, "similarity": combined, "method": "content+structure+deps",
                     "classification": cls, "confidence": conf, "evidence_json": json.dumps(evidence)}
                )
    with ctx.session() as s:
        for i in range(0, len(rows), 2000):
            ctx.bulk_insert(s, ProjectSimilarity, rows[i : i + 2000])
        ctx.bulk_insert(s, DuplicateCandidate, dup_rows)
    return {"pairs_with_overlap": len(rows), "classified": dict(classified)}


# --------------------------------------------------------------------------- shared components
def _shared_components(ctx: PipelineContext, projects: list[Project]) -> dict[str, Any]:
    """Identical directory subtrees (>= 3 files) that occur in at least two different projects."""
    proj_of: dict[str, int] = {}
    files_by_dir: dict[str, list[tuple[str, str]]] = defaultdict(list)
    dir_project: dict[str, int | None] = {}
    with ctx.session() as s:
        last = 0
        while True:
            rows = s.execute(
                select(FileRecord.id, FileRecord.rel_path, FileRecord.sha256, FileRecord.project_id)
                .where(FileRecord.run_id == ctx.run_id, FileRecord.sha256.is_not(None), FileRecord.is_vendor.is_(False), FileRecord.id > last)
                .order_by(FileRecord.id)
                .limit(20000)
            ).all()
            if not rows:
                break
            for fid, rel, sha, pid in rows:
                last = fid
                if "/.git/" in "/" + rel:
                    continue
                d, name = (rel.rsplit("/", 1) if "/" in rel else ("", rel))
                files_by_dir[d].append((name, sha))
                dir_project[d] = pid
                proj_of[rel] = pid
    children: dict[str, set[str]] = defaultdict(set)
    for d in list(files_by_dir):
        cur = d
        while cur:
            parent = cur.rsplit("/", 1)[0] if "/" in cur else ""
            children[parent].add(cur)
            cur = parent
    all_dirs = set(files_by_dir) | set(children)
    tree_hash: dict[str, str] = {}
    file_count: dict[str, int] = {}
    for d in sorted(all_dirs, key=lambda x: -x.count("/") if x else 1):
        h = hashlib.sha256()
        n = 0
        for name, sha in sorted(files_by_dir.get(d, [])):
            h.update(f"f:{name}:{sha}\n".encode("utf-8", "replace"))
            n += 1
        for c in sorted(children.get(d, ())):
            if c in tree_hash:
                h.update(f"d:{c.rsplit('/', 1)[-1]}:{tree_hash[c]}\n".encode("utf-8", "replace"))
                n += file_count[c]
        tree_hash[d] = h.hexdigest()
        file_count[d] = n
    groups: dict[str, list[str]] = defaultdict(list)
    for d, hsh in tree_hash.items():
        if d and file_count[d] >= 3:
            groups[hsh].append(d)

    def owner(d: str) -> int | None:
        if d in dir_project:
            return dir_project[d]
        for c in sorted(children.get(d, ())):
            o = owner(c)
            if o is not None:
                return o
        return None

    rows = []
    reported: set[str] = set()
    for hsh, dirs in sorted(groups.items(), key=lambda kv: -file_count[kv[1][0]]):
        if len(dirs) < 2:
            continue
        # keep maximal subtrees: skip if every dir's parent is itself part of a reported duplicate subtree
        parents = [d.rsplit("/", 1)[0] if "/" in d else "" for d in dirs]
        if all(p in reported for p in parents):
            reported.update(dirs)
            continue
        owners = {owner(d) for d in dirs}
        owners.discard(None)
        reported.update(dirs)
        if len(owners) < 2:
            continue
        rows.append(
            {"run_id": ctx.run_id, "kind": "shared_component", "group_key": hsh[:32], "left_ref": dirs[0], "right_ref": dirs[1],
             "left_project_id": owner(dirs[0]), "right_project_id": owner(dirs[1]), "member_count": len(dirs), "similarity": 1.0,
             "method": "identical directory subtree (Merkle hash)", "classification": "shared component copied between projects",
             "confidence": "high", "size_bytes": None,
             "evidence_json": json.dumps({"directories": dirs[:30], "files_per_copy": file_count[dirs[0]], "projects": sorted(owners)})}
        )
        if len(rows) >= 5000:
            break
    with ctx.session() as s:
        ctx.bulk_insert(s, DuplicateCandidate, rows)
    return {"shared_subtrees": len(rows)}


# --------------------------------------------------------------------------- repeated structures
def _norm_endpoint(name: str) -> str:
    n = re.sub(r"\{[^}]*\}|:[A-Za-z_]\w*|<[^>]*>|\d+", "{}", name.strip())
    return re.sub(r"/+", "/", n).rstrip("/").lower()


def _repeated_structures(ctx: PipelineContext, projects: list[Project]) -> dict[str, int]:
    pmap = {p.id: p for p in projects}
    tables: dict[int, set[str]] = defaultdict(set)
    apis: dict[int, set[str]] = defaultdict(set)
    configs: dict[int, set[str]] = defaultdict(set)
    with ctx.session() as s:
        for pid, kind, name in s.execute(
            select(Component.project_id, Component.kind, Component.name).where(
                Component.run_id == ctx.run_id, Component.kind.in_(["db_table", "endpoint", "container_image", "ci_pipeline", "docker_service"])
            )
        ).all():
            if pid is None:
                continue
            if kind == "db_table":
                tables[pid].add(str(name).lower().split(".")[-1].strip('"[]`'))
            elif kind == "endpoint":
                apis[pid].add(_norm_endpoint(str(name)))
            else:
                configs[pid].add(f"{kind}:{str(name).lower()}")
    rows = []
    counts = Counter()
    for kind, sets, minimum, label, conf in (
        ("repeated_schema", tables, 3, "repeated database schema", "medium"),
        ("repeated_api", apis, 3, "repeated API surface", "medium"),
        ("similar_config", configs, 2, "similar container/CI configuration", "low"),
    ):
        ids = sorted(sets)
        for a, b in combinations(ids, 2):
            sa, sb = sets[a], sets[b]
            inter = sa & sb
            if len(inter) < minimum:
                continue
            j = _jaccard(sa, sb)
            if j < 0.5:
                continue
            counts[kind] += 1
            rows.append(
                {"run_id": ctx.run_id, "kind": kind, "group_key": f"{pmap[a].uid}:{pmap[b].uid}", "left_ref": pmap[a].uid, "right_ref": pmap[b].uid,
                 "left_project_id": a, "right_project_id": b, "member_count": 2, "similarity": round(j, 3), "method": "Jaccard of names",
                 "classification": label, "confidence": conf, "evidence_json": json.dumps({"shared": sorted(inter)[:60], "shared_count": len(inter)})}
            )
    with ctx.session() as s:
        ctx.bulk_insert(s, DuplicateCandidate, rows)
    return dict(counts)


# --------------------------------------------------------------------------- portfolio maps
def _portfolio_maps(ctx: PipelineContext, projects: list[Project]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    with ctx.session() as s:
        dep_rows = s.execute(
            select(Dependency.ecosystem, Dependency.name, func.count(func.distinct(Dependency.project_id)), func.group_concat(func.distinct(Dependency.version_spec)))
            .where(Dependency.run_id == ctx.run_id, Dependency.is_direct.is_(True), Dependency.ecosystem != "project")
            .group_by(Dependency.ecosystem, Dependency.name)
            .having(func.count(func.distinct(Dependency.project_id)) >= 2)
            .order_by(func.count(func.distinct(Dependency.project_id)).desc())
            .limit(100)
        ).all()
    common = [{"ecosystem": e, "name": n, "projects": c, "version_specs": (v or "").split(",")[:10]} for e, n, c, v in dep_rows]
    tech_map: dict[str, Any] = {"projects": [], "technologies": []}
    techs = set()
    for p in projects:
        fw = json.loads(p.frameworks_json) if p.frameworks_json else {}
        flat = sorted({t for lst in fw.values() for t in lst})
        techs.update(flat)
        tech_map["projects"].append({"uid": p.uid, "name": p.name, "primary_language": p.primary_language, "technologies": flat, "kind": p.kind})
    tech_map["technologies"] = sorted(techs)
    with ctx.session() as s:
        if common:
            s.add(Insight(run_id=ctx.run_id, project_id=None, category="common_dependencies",
                          statement=f"{len(common)} direct dependencies are shared by two or more projects; most common: "
                          + ", ".join(f"{c['name']} ({c['projects']} projects)" for c in common[:8]) + ".",
                          basis=Basis.OBSERVED, confidence="high", evidence_json=json.dumps(common[:20]), source="cia-cross-project"))
    return common, tech_map


def _activity(ctx: PipelineContext, projects: list[Project]) -> list[dict[str, Any]]:
    out = []
    with ctx.session() as s:
        mt = dict(
            s.execute(
                select(FileRecord.project_id, func.max(FileRecord.mtime)).where(FileRecord.run_id == ctx.run_id, FileRecord.project_id.is_not(None)).group_by(FileRecord.project_id)
            ).all()
        )
        newest_candidates = [p.last_activity for p in projects if p.last_activity] + [v for v in mt.values() if v]
        newest = max(newest_candidates) if newest_candidates else None
        for p in projects:
            last = p.last_activity or mt.get(p.id)
            src = p.last_activity_source if p.last_activity else ("latest file timestamp in archive" if mt.get(p.id) else None)
            reasons, ev = [], []
            if last and newest and newest - last > timedelta(days=730):
                reasons.append(f"last recorded activity {last.date()} is more than two years older than the newest activity in the portfolio ({newest.date()})")
                ev.append({"note": f"activity source: {src}"})
            if p.source_file_count == 0 and p.kind not in ("infrastructure", "database", "d365fo_package", "d365fo_model"):
                reasons.append("no source files (build manifest or configuration only)")
            if p.source_file_count and p.source_file_count < 3 and p.kind not in ("infrastructure", "database"):
                reasons.append(f"only {p.source_file_count} source files")
            if not p.readme_path and p.source_file_count >= 10:
                reasons.append("no README")
            todo = s.execute(
                select(func.count(FileRecord.id)).where(FileRecord.run_id == ctx.run_id, FileRecord.project_id == p.id, FileRecord.metrics_json.like('%"todo_count": %'))
            ).scalar_one()
            if reasons:
                strong = any("two years" in r for r in reasons) or any("no source files" in r for r in reasons)
                statement = ("Possibly inactive or incomplete: " if strong else "Completeness observations: ") + "; ".join(reasons) + "."
                s.add(Insight(run_id=ctx.run_id, project_id=p.id, category="activity", statement=statement, basis=Basis.HYPOTHESIS,
                              confidence="medium" if strong else "low", evidence_json=json.dumps(ev), source="cia-cross-project"))
                out.append({"uid": p.uid, "reasons": reasons, "files_with_todo_metric": todo})
    return out
