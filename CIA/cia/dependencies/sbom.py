"""CycloneDX 1.5 SBOM generation from the declared/locked dependency inventory.

The SBOM describes what manifests and lockfiles *declare*; it is not verified against installed
artefacts or binaries (stated in the SBOM metadata properties).
"""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from cia import __version__
from cia.core.timeutil import utcnow
from cia.database.models import AnalysisRun, Dependency, Project
from cia.security.advisories import exact_version_from_spec

SPEC_VERSION = "1.5"
_NAMESPACE = uuid.UUID("6f1d5a0e-2b7c-4c55-9a3e-c1a0c0de0001")
KNOWN_SPDX = {
    "MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC", "GPL-2.0", "GPL-2.0-only", "GPL-2.0-or-later", "GPL-3.0",
    "GPL-3.0-only", "GPL-3.0-or-later", "LGPL-2.1", "LGPL-2.1-only", "LGPL-2.1-or-later", "LGPL-3.0", "LGPL-3.0-only",
    "LGPL-3.0-or-later", "MPL-2.0", "AGPL-3.0", "AGPL-3.0-only", "AGPL-3.0-or-later", "Unlicense", "CC0-1.0", "0BSD", "EPL-1.0",
    "EPL-2.0", "BSL-1.0", "Zlib", "Python-2.0", "PSF-2.0", "Artistic-2.0", "CC-BY-4.0", "CC-BY-3.0", "WTFPL", "BlueOak-1.0.0",
}
EXCLUDED_ECOSYSTEMS = {"project", "framework"}


def _license_entry(lic: str) -> dict[str, Any]:
    lic = lic.strip()
    if re.search(r"\s(?:OR|AND|WITH)\s", lic):
        return {"expression": lic}
    if lic in KNOWN_SPDX:
        return {"license": {"id": lic}}
    return {"license": {"name": lic}}


def _bom_ref(d: Dependency) -> str:
    ver = d.resolved_version or exact_version_from_spec(d.ecosystem, d.version_spec) or ""
    return d.purl or f"cia:{d.ecosystem}/{d.name}@{ver}"


def _component(d: Dependency) -> dict[str, Any]:
    ver = d.resolved_version or exact_version_from_spec(d.ecosystem, d.version_spec)
    comp: dict[str, Any] = {"type": "library", "bom-ref": _bom_ref(d)}
    name = d.name
    if d.ecosystem == "maven" and ":" in name:
        group, name = name.split(":", 1)
        comp["group"] = group
    elif d.ecosystem == "npm" and name.startswith("@") and "/" in name:
        group, name = name.split("/", 1)
        comp["group"] = group
    comp["name"] = name
    if ver:
        comp["version"] = ver
    if d.purl:
        comp["purl"] = d.purl
    comp["scope"] = "excluded" if d.is_dev else ("optional" if (d.scope or "").startswith("optional") else "required")
    if d.license:
        comp["licenses"] = [_license_entry(d.license)]
    props = [
        {"name": "cia:ecosystem", "value": d.ecosystem},
        {"name": "cia:direct", "value": "true" if d.is_direct else "false"},
        {"name": "cia:source", "value": d.source},
    ]
    if d.version_spec:
        props.append({"name": "cia:version_spec", "value": str(d.version_spec)})
    if d.manifest_path:
        props.append({"name": "cia:manifest", "value": d.manifest_path})
    if d.license_source:
        props.append({"name": "cia:license_source", "value": d.license_source})
    if d.is_dev:
        props.append({"name": "cia:dev", "value": "true"})
    comp["properties"] = props
    return comp


def build_cyclonedx(session: Session, run_id: str, project_id: int | None = None) -> dict[str, Any]:
    run = session.get(AnalysisRun, run_id)
    q = select(Dependency).where(Dependency.run_id == run_id, Dependency.ecosystem.not_in(EXCLUDED_ECOSYSTEMS))
    projects = {p.id: p for p in session.execute(select(Project).where(Project.run_id == run_id)).scalars()}
    if project_id is not None:
        q = q.where(Dependency.project_id == project_id)
        proj = projects.get(project_id)
        root_name = proj.name if proj else f"project-{project_id}"
        root_ref = f"cia-project:{proj.uid if proj else project_id}"
        root_version = proj.manifest_version if proj else None
    else:
        root_name = (run.source_filename if run else None) or "portfolio"
        root_ref = f"cia-portfolio:{run_id}"
        root_version = None
    deps = session.execute(q.order_by(Dependency.ecosystem, Dependency.name)).scalars().all()
    components: dict[str, dict[str, Any]] = {}
    direct_by_root: dict[str, set[str]] = {}
    children: dict[str, set[str]] = {}
    name_to_ref: dict[tuple, str] = {}
    for d in deps:
        ref = _bom_ref(d)
        if ref not in components:
            components[ref] = _component(d)
        name_to_ref[(d.project_id, d.ecosystem, d.name.lower())] = ref
    for d in deps:
        ref = _bom_ref(d)
        owner = root_ref if project_id is not None else f"cia-project:{projects[d.project_id].uid}" if d.project_id in projects else root_ref
        if d.is_direct:
            direct_by_root.setdefault(owner, set()).add(ref)
        elif d.parent:
            pref = name_to_ref.get((d.project_id, d.ecosystem, d.parent.lower()))
            if pref:
                children.setdefault(pref, set()).add(ref)
    meta_component: dict[str, Any] = {"type": "application", "name": root_name, "bom-ref": root_ref}
    if root_version:
        meta_component["version"] = str(root_version)
    dependencies: list[dict[str, Any]] = []
    if project_id is None:
        proj_refs = sorted(direct_by_root.keys() - {root_ref})
        dependencies.append({"ref": root_ref, "dependsOn": proj_refs + sorted(direct_by_root.get(root_ref, set()))})
        extra_components = []
        for pref in proj_refs:
            uid = pref.split(":", 1)[1]
            p = next((x for x in projects.values() if x.uid == uid), None)
            extra_components.append({"type": "application", "bom-ref": pref, "name": p.name if p else uid})
            dependencies.append({"ref": pref, "dependsOn": sorted(direct_by_root[pref])})
    else:
        extra_components = []
        dependencies.append({"ref": root_ref, "dependsOn": sorted(direct_by_root.get(root_ref, set()))})
    for parent, kids in sorted(children.items()):
        dependencies.append({"ref": parent, "dependsOn": sorted(kids)})
    serial = uuid.uuid5(_NAMESPACE, f"{run_id}:{project_id}")
    return {
        "bomFormat": "CycloneDX",
        "specVersion": SPEC_VERSION,
        "serialNumber": f"urn:uuid:{serial}",
        "version": 1,
        "metadata": {
            "timestamp": utcnow().replace(microsecond=0).isoformat() + "Z",
            "tools": {"components": [{"type": "application", "name": "Codebase Intelligence Auditor (CIA)", "version": __version__}]},
            "component": meta_component,
            "properties": [
                {"name": "cia:run_id", "value": run_id},
                {"name": "cia:archive_sha256", "value": (run.source_sha256 if run else None) or ""},
                {"name": "cia:note", "value": "Generated from declared manifests and lockfiles; not verified against installed artefacts. "
                                              "Components without a version were declared with a range and no lockfile resolution."},
            ],
        },
        "components": extra_components + list(components.values()),
        "dependencies": dependencies,
    }


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name)[:60] or "project"


def write_sboms(session: Session, run_id: str, out_dir: Path | str) -> list[Path]:
    """Write one CycloneDX JSON per project with dependencies, plus ``portfolio.cdx.json``."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    pids = sorted({pid for (pid,) in session.execute(
        select(Dependency.project_id).where(Dependency.run_id == run_id, Dependency.ecosystem.not_in(EXCLUDED_ECOSYSTEMS)).distinct()
    ).all() if pid is not None})
    projects = {p.id: p for p in session.execute(select(Project).where(Project.run_id == run_id)).scalars()}
    for pid in pids:
        p = projects.get(pid)
        path = out / f"{p.uid if p else pid}-{_safe(p.name if p else str(pid))}.cdx.json"
        path.write_text(json.dumps(build_cyclonedx(session, run_id, pid), indent=2), encoding="utf-8")
        written.append(path)
    port = out / "portfolio.cdx.json"
    port.write_text(json.dumps(build_cyclonedx(session, run_id, None), indent=2), encoding="utf-8")
    written.append(port)
    return written
