"""Project root markers and manifest readers (read-only, size-capped, no code execution)."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from typing import Any

from defusedxml import ElementTree as DET

MAX_MANIFEST_BYTES = 2 * 1024 * 1024

# marker filename (lowercase) -> (ecosystem, strength)
EXACT_MARKERS: dict[str, tuple[str, str]] = {
    "package.json": ("npm", "strong"),
    "pyproject.toml": ("python", "strong"),
    "setup.py": ("python", "strong"),
    "setup.cfg": ("python", "weak"),
    "pipfile": ("python", "strong"),
    "requirements.txt": ("python", "weak"),
    "environment.yml": ("python", "weak"),
    "manage.py": ("python", "weak"),
    "pom.xml": ("maven", "strong"),
    "build.gradle": ("gradle", "strong"),
    "build.gradle.kts": ("gradle", "strong"),
    "settings.gradle": ("gradle", "strong"),
    "settings.gradle.kts": ("gradle", "strong"),
    "build.xml": ("ant", "weak"),
    "composer.json": ("composer", "strong"),
    "gemfile": ("ruby", "strong"),
    "go.mod": ("go", "strong"),
    "go.work": ("go", "strong"),
    "cargo.toml": ("cargo", "strong"),
    "cmakelists.txt": ("cmake", "strong"),
    "makefile": ("make", "weak"),
    "mix.exs": ("elixir", "strong"),
    "pubspec.yaml": ("dart", "strong"),
    "package.swift": ("swift", "strong"),
    "directory.build.props": ("dotnet", "weak"),
    "global.json": ("dotnet", "weak"),
    "tsconfig.json": ("npm", "weak"),
    "lerna.json": ("npm", "weak"),
    "pnpm-workspace.yaml": ("npm", "weak"),
    "nx.json": ("npm", "weak"),
    "dockerfile": ("docker", "weak"),
    "docker-compose.yml": ("docker", "weak"),
    "docker-compose.yaml": ("docker", "weak"),
    "compose.yml": ("docker", "weak"),
    "compose.yaml": ("docker", "weak"),
    "alembic.ini": ("database", "weak"),
    "liquibase.properties": ("database", "weak"),
    "flyway.conf": ("database", "weak"),
    "__manifest__.py": ("odoo", "strong"),
    "__openerp__.py": ("odoo", "strong"),
    ".abapgit.xml": ("abap", "strong"),
    "serverless.yml": ("serverless", "weak"),
    "chart.yaml": ("helm", "weak"),
    "main.tf": ("terraform", "weak"),
}
# extension -> (ecosystem, strength)
EXT_MARKERS: dict[str, tuple[str, str]] = {
    ".sln": ("dotnet", "strong"),
    ".csproj": ("dotnet", "strong"),
    ".vbproj": ("dotnet", "strong"),
    ".fsproj": ("dotnet", "strong"),
    ".vcxproj": ("cpp-msbuild", "strong"),
    ".rnrproj": ("d365fo", "strong"),
    ".tf": ("terraform", "weak"),
}
# Hierarchical build systems: nested marker files of the same kind are sub-directories of one build,
# not independent projects.
HIERARCHICAL = {"cmakelists.txt", "makefile", "build.xml"}
MIGRATION_DIR_RE = re.compile(r"(^|/)(migrations|db/migrate|alembic/versions|flyway|liquibase|database/migrations|sql/migrations)(/|$)", re.I)


def marker_for(filename: str) -> tuple[str, str, str] | None:
    low = filename.lower()
    if low in EXACT_MARKERS:
        eco, strength = EXACT_MARKERS[low]
        return low, eco, strength
    for ext, (eco, strength) in EXT_MARKERS.items():
        if low.endswith(ext):
            return ext, eco, strength
    return None


def _read(path: Path) -> str | None:
    try:
        if path.stat().st_size > MAX_MANIFEST_BYTES:
            return None
        return path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return None


def _xml_root(text: str):
    try:
        return DET.fromstring(text.encode("utf-8"))
    except Exception:
        return None


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _xml_child_text(root, name: str) -> str | None:
    for child in list(root):
        if _strip_ns(child.tag) == name and child.text:
            return child.text.strip()
    return None


def read_manifest(path: Path, marker: str) -> dict[str, Any]:
    """Extract name/version/description/workspace info from a manifest. Never raises."""
    info: dict[str, Any] = {}
    text = _read(path)
    if text is None:
        return info
    try:
        if marker == "package.json":
            data = json.loads(text)
            if isinstance(data, dict):
                info["name"] = data.get("name")
                info["version"] = data.get("version")
                info["description"] = data.get("description")
                ws = data.get("workspaces")
                if isinstance(ws, dict):
                    ws = ws.get("packages")
                if ws:
                    info["workspaces"] = ws if isinstance(ws, list) else [str(ws)]
                info["has_bin"] = bool(data.get("bin"))
                scripts = data.get("scripts") if isinstance(data.get("scripts"), dict) else {}
                info["scripts"] = sorted(scripts)[:40]
                info["main"] = data.get("main")
                info["private"] = data.get("private")
        elif marker == "pyproject.toml":
            data = tomllib.loads(text)
            proj = data.get("project") or {}
            poetry = (data.get("tool") or {}).get("poetry") or {}
            info["name"] = proj.get("name") or poetry.get("name")
            info["version"] = proj.get("version") or poetry.get("version")
            info["description"] = proj.get("description") or poetry.get("description")
            info["has_bin"] = bool(proj.get("scripts") or poetry.get("scripts"))
        elif marker == "setup.py":
            m = re.search(r"""name\s*=\s*['"]([^'"]+)['"]""", text)
            if m:
                info["name"] = m.group(1)
            m = re.search(r"""version\s*=\s*['"]([^'"]+)['"]""", text)
            if m:
                info["version"] = m.group(1)
            m = re.search(r"""description\s*=\s*['"]([^'"]{3,300})['"]""", text)
            if m:
                info["description"] = m.group(1)
        elif marker == "composer.json":
            data = json.loads(text)
            if isinstance(data, dict):
                info.update({k: data.get(k) for k in ("name", "version", "description")})
        elif marker == "cargo.toml":
            data = tomllib.loads(text)
            pkg = data.get("package") or {}
            info.update({"name": pkg.get("name"), "version": pkg.get("version"), "description": pkg.get("description")})
            if data.get("workspace"):
                info["workspaces"] = (data["workspace"] or {}).get("members") or ["*"]
        elif marker == "go.mod":
            m = re.search(r"(?m)^module\s+(\S+)", text)
            if m:
                info["name"] = m.group(1).rsplit("/", 1)[-1]
                info["module_path"] = m.group(1)
        elif marker == "go.work":
            info["workspaces"] = re.findall(r"(?m)^\s*use\s+(\S+)", text) or ["(use block)"]
        elif marker == "pom.xml":
            root = _xml_root(text)
            if root is not None:
                info["name"] = _xml_child_text(root, "artifactId") or _xml_child_text(root, "name")
                info["version"] = _xml_child_text(root, "version")
                info["description"] = _xml_child_text(root, "description")
                info["packaging"] = _xml_child_text(root, "packaging")
                mods = [m for m in root.iter() if _strip_ns(m.tag) == "module" and m.text]
                if mods:
                    info["workspaces"] = [m.text.strip() for m in mods][:200]
        elif marker in ("settings.gradle", "settings.gradle.kts"):
            inc = re.findall(r"""include\s*\(?\s*['"]([^'"]+)['"]""", text)
            if inc:
                info["workspaces"] = inc[:200]
            m = re.search(r"""rootProject\.name\s*=\s*['"]([^'"]+)['"]""", text)
            if m:
                info["name"] = m.group(1)
        elif marker in (".csproj", ".vbproj", ".fsproj", ".vcxproj"):
            info["name"] = path.stem
            root = _xml_root(text)
            if root is not None:
                for el in root.iter():
                    tag = _strip_ns(el.tag)
                    if tag in ("Description",) and el.text and "description" not in info:
                        info["description"] = el.text.strip()
                    if tag in ("Version", "AssemblyVersion") and el.text and "version" not in info:
                        info["version"] = el.text.strip()
                    if tag == "OutputType" and el.text:
                        info["output_type"] = el.text.strip()
                    if tag == "TargetFramework" and el.text:
                        info["target_framework"] = el.text.strip()
                    if tag == "TargetFrameworkVersion" and el.text:
                        info["target_framework"] = el.text.strip()
                refs = [el.get("Include") for el in root.iter() if _strip_ns(el.tag) == "ProjectReference" and el.get("Include")]
                if refs:
                    info["project_references"] = refs[:200]
                info["sdk"] = root.get("Sdk")
        elif marker == ".sln":
            info["name"] = path.stem
            projs = re.findall(r'(?m)^Project\("\{[^}]+\}"\)\s*=\s*"([^"]+)",\s*"([^"]+)"', text)
            info["workspaces"] = [p[1].replace("\\", "/") for p in projs if p[1].lower().endswith(("proj", ".rnrproj"))][:500]
        elif marker == ".rnrproj":
            info["name"] = path.stem
            root = _xml_root(text)
            if root is not None:
                for el in root.iter():
                    tag = _strip_ns(el.tag)
                    if tag == "Model" and el.text:
                        info["d365_model"] = el.text.strip()
        elif marker in ("__manifest__.py", "__openerp__.py"):
            m = re.search(r"""['"]name['"]\s*:\s*['"]([^'"]+)['"]""", text)
            if m:
                info["name"] = m.group(1)
            m = re.search(r"""['"]summary['"]\s*:\s*['"]([^'"]{3,300})['"]""", text)
            if m:
                info["description"] = m.group(1)
        elif marker in ("lerna.json", "pnpm-workspace.yaml", "nx.json"):
            info["workspaces"] = ["(declared by " + marker + ")"]
    except (ValueError, tomllib.TOMLDecodeError, TypeError, AttributeError):
        info["parse_error"] = True
    return {k: v for k, v in info.items() if v not in (None, "", [], {})}


def read_d365_descriptor(path: Path) -> dict[str, Any] | None:
    """Parse Descriptor/<Model>.xml (AxModelInfo). Returns None if the file is not a model descriptor."""
    text = _read(path)
    if not text or "AxModelInfo" not in text[:4000]:
        return None
    root = _xml_root(text)
    if root is None:
        return {"parse_error": True}
    info: dict[str, Any] = {}
    for key in ("Name", "DisplayName", "Publisher", "Layer", "VersionMajor", "VersionMinor", "VersionBuild", "VersionRevision", "Id", "Description"):
        v = _xml_child_text(root, key)
        if v:
            info[key] = v
    refs = []
    for el in root.iter():
        if _strip_ns(el.tag) == "ModuleReferences":
            refs = [c.text.strip() for c in el if c.text and c.text.strip()]
    info["ModuleReferences"] = refs
    return info


def readme_summary(path: Path, max_chars: int = 600) -> tuple[str, int, int] | None:
    """First prose paragraph of a README: (text, first_line, last_line). Quoted verbatim, never rewritten."""
    text = _read(path)
    if not text:
        return None
    lines = text.splitlines()
    para: list[str] = []
    start = end = 0
    in_code = False
    for i, ln in enumerate(lines, 1):
        s = ln.strip()
        if s.startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            continue
        is_noise = (
            not s
            or s.startswith(("#", "=", "-" * 3, "[![", "![", "<", "|", ">", "---", "***"))
            or re.fullmatch(r"[=\-~^*#]+", s) is not None
        )
        if is_noise:
            if para:
                break
            continue
        if not para:
            start = i
        para.append(s)
        end = i
        if sum(len(p) for p in para) > max_chars:
            break
    if not para:
        return None
    txt = " ".join(para)
    if len(txt) > max_chars:
        txt = txt[: max_chars - 1].rstrip() + "…"
    return txt, start, end
