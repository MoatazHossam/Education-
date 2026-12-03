"""Dependency manifest and lockfile parsers.

All parsers are pure functions over text (no code execution: ``setup.py`` and Gradle scripts are read
with regular expressions only). Each returns ``ParseResult`` with ``DepRec`` entries and optional notes.
"""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

import yaml
from defusedxml import ElementTree as DET

from cia.security.advisories import exact_version_from_spec


@dataclass
class DepRec:
    ecosystem: str
    name: str
    version_spec: str | None = None
    resolved_version: str | None = None
    is_direct: bool = True
    is_dev: bool = False
    scope: str | None = None
    line: int | None = None
    source: str = "manifest"  # manifest | lockfile
    parent: str | None = None
    license: str | None = None
    is_pinned: bool | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class ParseResult:
    deps: list[DepRec] = field(default_factory=list)
    includes: list[str] = field(default_factory=list)  # e.g. requirements -r other.txt
    notes: list[str] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)  # e.g. central package versions, target frameworks


def _line_of(text: str, needle: str, start: int = 0) -> int | None:
    if not needle:
        return None
    idx = text.find(needle, start)
    if idx < 0:
        return None
    return text.count("\n", 0, idx) + 1


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _xml(text: str):
    return DET.fromstring(text.encode("utf-8"))


# --------------------------------------------------------------------------------------------- Python
_PEP508 = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._\-]*)\s*(\[[^\]]*\])?\s*(.*)$")


def _split_pep508(req: str) -> tuple[str, str | None, str | None, list[str]]:
    """Return (name, version_spec, marker, extras)."""
    req = req.strip()
    marker = None
    if ";" in req:
        req, marker = req.split(";", 1)
        marker = marker.strip()
    m = _PEP508.match(req)
    if not m:
        return req, None, marker, []
    name, extras, rest = m.group(1), m.group(2), m.group(3).strip()
    ex = [e.strip() for e in extras[1:-1].split(",")] if extras else []
    if rest.startswith("@"):
        return name, rest, marker, ex  # direct URL reference
    rest = rest.strip("() ")
    return name, (rest or None), marker, ex


def parse_requirements(text: str, path: str = "") -> ParseResult:
    res = ParseResult()
    logical: list[tuple[int, str]] = []
    buf, start = "", 0
    for i, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip()
        if not buf:
            start = i
        if line.endswith("\\"):
            buf += line[:-1] + " "
            continue
        buf += line
        logical.append((start, buf))
        buf = ""
    if buf:
        logical.append((start, buf))
    for lineno, line in logical:
        s = re.split(r"(?:^|\s)#", line, maxsplit=1)[0].strip()
        if not s:
            continue
        if s.startswith(("-r ", "--requirement ", "-c ", "--constraint ", "-r", "-c")) and not s.startswith(("-c=",)):
            parts = s.split(None, 1)
            target = parts[1].strip() if len(parts) > 1 else s[2:].strip()
            if target:
                res.includes.append(target)
            continue
        if s.startswith(("-e ", "--editable ")):
            target = s.split(None, 1)[1].strip()
            m = re.search(r"#egg=([A-Za-z0-9._\-]+)", line)
            name = m.group(1) if m else target.rstrip("/").rsplit("/", 1)[-1]
            res.deps.append(DepRec("pypi", name, target, line=lineno, is_pinned=False, metadata={"editable": True}))
            continue
        if s.startswith("-"):
            continue  # --index-url, --hash-only lines, etc.
        s = re.sub(r"\s--hash[= ]\S+", "", s).strip()
        if re.match(r"^(?:git\+|hg\+|svn\+|https?://|file:)", s):
            m = re.search(r"#egg=([A-Za-z0-9._\-]+)", s)
            res.deps.append(DepRec("pypi", m.group(1) if m else s[:80], s, line=lineno, is_pinned=False, metadata={"vcs_or_url": True}))
            continue
        name, spec, marker, extras = _split_pep508(s)
        meta: dict[str, Any] = {}
        if marker:
            meta["marker"] = marker
        if extras:
            meta["extras"] = extras
        res.deps.append(DepRec("pypi", name, spec, line=lineno, is_pinned=exact_version_from_spec("pypi", spec) is not None, metadata=meta))
    return res


def _pep508_list(items: Any, text: str, is_dev: bool, scope: str | None) -> list[DepRec]:
    out = []
    for req in items or []:
        if not isinstance(req, str):
            continue
        name, spec, marker, extras = _split_pep508(req)
        meta = {"marker": marker} if marker else {}
        out.append(DepRec("pypi", name, spec, is_dev=is_dev, scope=scope, line=_line_of(text, req.strip()[:60]),
                          is_pinned=exact_version_from_spec("pypi", spec) is not None, metadata=meta))
    return out


def _poetry_spec(v: Any) -> tuple[str | None, dict[str, Any]]:
    if isinstance(v, str):
        return v, {}
    if isinstance(v, dict):
        if "version" in v:
            return str(v["version"]), {k: v[k] for k in ("optional", "extras", "markers") if k in v}
        for k in ("path", "git", "url"):
            if k in v:
                return f"{k}:{v[k]}", {"source": k}
    return None, {}


def _poetry_pinned(spec: str | None) -> bool:
    if not spec:
        return False
    s = spec.strip()
    return bool(re.fullmatch(r"=?=?\s*\d+(?:\.\d+)*(?:[-.]?[A-Za-z]+\d*)?", s)) and not s.startswith(("^", "~", ">", "<"))


def parse_pyproject(text: str, path: str = "") -> ParseResult:
    res = ParseResult()
    data = tomllib.loads(text)
    proj = data.get("project") or {}
    res.deps += _pep508_list(proj.get("dependencies"), text, False, None)
    for group, items in (proj.get("optional-dependencies") or {}).items():
        res.deps += _pep508_list(items, text, group in ("dev", "test", "tests", "lint", "docs"), f"optional:{group}")
    for group, items in (data.get("dependency-groups") or {}).items():
        res.deps += _pep508_list([i for i in items if isinstance(i, str)], text, True, f"group:{group}")
    poetry = (data.get("tool") or {}).get("poetry") or {}

    def add_poetry(section: dict, is_dev: bool, scope: str | None) -> None:
        for name, v in (section or {}).items():
            if name.lower() == "python":
                continue
            spec, meta = _poetry_spec(v)
            res.deps.append(DepRec("pypi", name, spec, is_dev=is_dev, scope=scope, line=_line_of(text, f"{name} ="),
                                   is_pinned=_poetry_pinned(spec), metadata=meta))

    add_poetry(poetry.get("dependencies"), False, None)
    add_poetry(poetry.get("dev-dependencies"), True, "dev")
    for g, gdata in (poetry.get("group") or {}).items():
        add_poetry((gdata or {}).get("dependencies"), g != "main", f"group:{g}")
    return res


def parse_setup_py(text: str, path: str = "") -> ParseResult:
    """Regex-based reading of setup.py literals. The file is never executed."""
    res = ParseResult(notes=["setup.py read with regular expressions only; computed requirement lists are not visible"])
    for key, is_dev, scope in (("install_requires", False, None), ("tests_require", True, "test"), ("setup_requires", True, "build")):
        m = re.search(key + r"\s*=\s*\[(.*?)\]", text, re.DOTALL)
        if not m:
            continue
        for q in re.finditer(r"[\"']([^\"']+)[\"']", m.group(1)):
            name, spec, marker, _ = _split_pep508(q.group(1))
            res.deps.append(DepRec("pypi", name, spec, is_dev=is_dev, scope=scope, line=text.count("\n", 0, m.start(1) + q.start()) + 1,
                                   is_pinned=exact_version_from_spec("pypi", spec) is not None, metadata={"marker": marker} if marker else {}))
    return res


def parse_setup_cfg(text: str, path: str = "") -> ParseResult:
    res = ParseResult()
    m = re.search(r"(?ms)^install_requires\s*=\s*\n?((?:[ \t]+\S.*\n?)+)", text)
    if m:
        for raw in m.group(1).splitlines():
            req = raw.strip()
            if req and not req.startswith("#"):
                name, spec, marker, _ = _split_pep508(req)
                res.deps.append(DepRec("pypi", name, spec, line=_line_of(text, req), is_pinned=exact_version_from_spec("pypi", spec) is not None))
    return res


def parse_pipfile(text: str, path: str = "") -> ParseResult:
    res = ParseResult()
    data = tomllib.loads(text)
    for section, is_dev in (("packages", False), ("dev-packages", True)):
        for name, v in (data.get(section) or {}).items():
            spec = v if isinstance(v, str) else (v.get("version") if isinstance(v, dict) else None)
            if spec == "*":
                spec = None
            res.deps.append(DepRec("pypi", name, spec or "*", is_dev=is_dev, line=_line_of(text, f"{name} ="),
                                   is_pinned=exact_version_from_spec("pypi", spec) is not None))
    return res


def parse_pipfile_lock(text: str, path: str = "") -> ParseResult:
    res = ParseResult()
    data = json.loads(text)
    for section, is_dev in (("default", False), ("develop", True)):
        for name, v in (data.get(section) or {}).items():
            ver = (v or {}).get("version", "")
            res.deps.append(DepRec("pypi", name, ver or None, resolved_version=ver.lstrip("=") or None, is_direct=False, is_dev=is_dev,
                                   source="lockfile", is_pinned=True, line=_line_of(text, f'"{name}"')))
    return res


def parse_poetry_lock(text: str, path: str = "") -> ParseResult:
    res = ParseResult()
    data = tomllib.loads(text)
    for pkg in data.get("package") or []:
        name, ver = pkg.get("name"), pkg.get("version")
        if not name:
            continue
        cat = pkg.get("category")
        res.deps.append(DepRec("pypi", name, ver, resolved_version=ver, is_direct=False, is_dev=(cat == "dev"), source="lockfile",
                               is_pinned=True, line=_line_of(text, f'name = "{name}"')))
    return res


def parse_uv_lock(text: str, path: str = "") -> ParseResult:
    res = ParseResult()
    data = tomllib.loads(text)
    for pkg in data.get("package") or []:
        name, ver = pkg.get("name"), pkg.get("version")
        src = pkg.get("source") or {}
        if not name or not ver or "editable" in src or "virtual" in src:
            continue
        res.deps.append(DepRec("pypi", name, ver, resolved_version=ver, is_direct=False, source="lockfile", is_pinned=True,
                               line=_line_of(text, f'name = "{name}"')))
    return res


# ----------------------------------------------------------------------------------------- JavaScript
def npm_pinned(spec: str | None) -> bool:
    return exact_version_from_spec("npm", spec) is not None


def parse_package_json(text: str, path: str = "") -> ParseResult:
    res = ParseResult()
    data = json.loads(text)
    if not isinstance(data, dict):
        return res
    for section, is_dev, scope in (("dependencies", False, None), ("devDependencies", True, "dev"), ("peerDependencies", False, "peer"),
                                   ("optionalDependencies", False, "optional")):
        sec = data.get(section)
        if not isinstance(sec, dict):
            continue
        sec_start = text.find(f'"{section}"')
        for name, spec in sec.items():
            spec = str(spec)
            meta = {}
            if spec.startswith(("file:", "link:", "workspace:", "portal:")):
                meta["local_reference"] = True
            elif spec.startswith(("git", "github:", "http:", "https:")) or "/" in spec and not spec.startswith(("^", "~", "<", ">", "=")):
                meta["remote_reference"] = True
            res.deps.append(DepRec("npm", name, spec, is_dev=is_dev, scope=scope, line=_line_of(text, f'"{name}"', max(sec_start, 0)),
                                   is_pinned=npm_pinned(spec), metadata=meta))
    eng = data.get("engines")
    if isinstance(eng, dict):
        res.meta["engines"] = {k: str(v) for k, v in eng.items()}
    return res


def _npm_name_from_key(key: str) -> tuple[str, str | None]:
    """'node_modules/a/node_modules/@s/b' -> ('@s/b', 'a')."""
    parts = key.split("node_modules/")
    names = [p.strip("/") for p in parts[1:] if p.strip("/")]
    if not names:
        return key, None
    return names[-1], (names[-2] if len(names) > 1 else None)


def parse_package_lock(text: str, path: str = "") -> ParseResult:
    res = ParseResult()
    data = json.loads(text)
    version = data.get("lockfileVersion", 1)
    res.meta["lockfileVersion"] = version
    packages = data.get("packages")
    if isinstance(packages, dict) and packages:
        root = packages.get("", {}) or {}
        direct = set((root.get("dependencies") or {}).keys()) | set((root.get("devDependencies") or {}).keys())
        for key, info in packages.items():
            if not key or not isinstance(info, dict) or "node_modules/" not in key:
                continue
            if info.get("link"):
                continue
            name, parent = _npm_name_from_key(key)
            name = info.get("name") or name
            ver = info.get("version")
            lic = info.get("license")
            if isinstance(lic, dict):
                lic = lic.get("type")
            res.deps.append(
                DepRec("npm", name, ver, resolved_version=ver, is_direct=(parent is None and name in direct), is_dev=bool(info.get("dev")),
                       scope="optional" if info.get("optional") else None, source="lockfile", parent=parent, license=lic if isinstance(lic, str) else None,
                       is_pinned=True, metadata={"lock_key": key} if parent else {})
            )
        return res

    def walk(deps: dict, parent: str | None, depth: int) -> None:
        if depth > 50:
            return
        for name, info in (deps or {}).items():
            if not isinstance(info, dict):
                continue
            ver = info.get("version")
            res.deps.append(DepRec("npm", name, ver, resolved_version=ver, is_direct=False, is_dev=bool(info.get("dev")), source="lockfile",
                                   parent=parent, is_pinned=True))
            if isinstance(info.get("dependencies"), dict):
                walk(info["dependencies"], name, depth + 1)

    walk(data.get("dependencies") or {}, None, 0)
    return res


_YARN_HEADER = re.compile(r'^("?)(?P<specs>[^\s].*?)\1:\s*$')


def _yarn_name(spec: str) -> str:
    spec = spec.strip().strip('"')
    if spec.startswith("@"):
        at = spec.find("@", 1)
        return spec[:at] if at > 0 else spec
    return spec.split("@", 1)[0]


def parse_yarn_lock(text: str, path: str = "") -> ParseResult:
    res = ParseResult()
    berry = "__metadata:" in text
    res.meta["format"] = "berry" if berry else "v1"
    cur_specs: list[str] = []
    cur_line = 0
    for i, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line.startswith((" ", "\t")):
            m = _YARN_HEADER.match(line)
            if m:
                specs = [s.strip().strip('"') for s in m.group("specs").split(",")]
                cur_specs = [s for s in specs if s and s != "__metadata"]
                cur_line = i
            else:
                cur_specs = []
            continue
        if not cur_specs:
            continue
        m = re.match(r'^\s+version:?\s+"?([^"\s]+)"?\s*$', line)
        if m:
            name = _yarn_name(cur_specs[0])
            if berry and "@workspace:" in cur_specs[0]:
                cur_specs = []
                continue
            ver = m.group(1)
            res.deps.append(DepRec("npm", name, ver, resolved_version=ver, is_direct=False, source="lockfile", line=cur_line, is_pinned=True,
                                   metadata={"specs": [s.split("@npm:")[-1] for s in cur_specs][:5]}))
            cur_specs = []
    return res


def _pnpm_key(key: str) -> tuple[str, str] | None:
    k = key.lstrip("/")
    k = re.sub(r"\(.*\)$", "", k)  # peer suffix (v6+)
    if "@" in k[1:] and ("/" not in k[1:].split("@", 1)[0] or k.startswith("@")):
        # v6/v9: name@version  (scoped: @scope/name@version)
        at = k.rfind("@")
        if at > 0:
            name, ver = k[:at], k[at + 1 :]
            ver = ver.split("_", 1)[0]
            if re.match(r"^\d", ver):
                return name, ver
    parts = k.split("/")
    if k.startswith("@") and len(parts) >= 3:
        return f"{parts[0]}/{parts[1]}", parts[2].split("_", 1)[0]
    if len(parts) >= 2:
        return parts[0], parts[1].split("_", 1)[0]
    return None


def parse_pnpm_lock(text: str, path: str = "") -> ParseResult:
    res = ParseResult()
    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    data = yaml.load(text, Loader=loader) or {}
    pkgs = data.get("packages") or {}
    for key, info in pkgs.items():
        parsed = _pnpm_key(str(key))
        if not parsed:
            continue
        name, ver = parsed
        info = info or {}
        res.deps.append(DepRec("npm", name, ver, resolved_version=ver, is_direct=False, is_dev=bool(info.get("dev")), source="lockfile", is_pinned=True))
    return res


# ------------------------------------------------------------------------------------------------ JVM
_PROP_RE = re.compile(r"\$\{([^}]+)\}")


def parse_pom(text: str, path: str = "") -> ParseResult:
    res = ParseResult()
    root = _xml(text)

    def child(el, name):
        for c in list(el):
            if _strip_ns(c.tag) == name:
                return c
        return None

    def ctext(el, name):
        c = child(el, name) if el is not None else None
        return c.text.strip() if c is not None and c.text else None

    props: dict[str, str] = {}
    pe = child(root, "properties")
    if pe is not None:
        for c in list(pe):
            if c.text:
                props[_strip_ns(c.tag)] = c.text.strip()
    parent = child(root, "parent")
    proj_version = ctext(root, "version") or ctext(parent, "version")
    proj_group = ctext(root, "groupId") or ctext(parent, "groupId")
    for k, v in (("project.version", proj_version), ("version", proj_version), ("project.groupId", proj_group),
                 ("project.parent.version", ctext(parent, "version"))):
        if v:
            props.setdefault(k, v)
    if parent is not None:
        res.meta["parent"] = f"{ctext(parent, 'groupId')}:{ctext(parent, 'artifactId')}:{ctext(parent, 'version')}"

    def resolve(v: str | None) -> str | None:
        if not v:
            return v
        for _ in range(5):
            nv = _PROP_RE.sub(lambda m: props.get(m.group(1), m.group(0)), v)
            if nv == v:
                break
            v = nv
        return v

    managed: dict[str, str] = {}
    dm = child(root, "dependencyManagement")
    if dm is not None:
        dmd = child(dm, "dependencies")
        for d in list(dmd) if dmd is not None else []:
            if _strip_ns(d.tag) != "dependency":
                continue
            ga = f"{ctext(d, 'groupId')}:{ctext(d, 'artifactId')}"
            v = resolve(ctext(d, "version"))
            if v:
                managed[ga] = v
    res.meta["managed"] = managed
    deps = child(root, "dependencies")
    dm_end = text.find("</dependencyManagement>")
    search_from = max(dm_end, 0)
    for d in list(deps) if deps is not None else []:
        if _strip_ns(d.tag) != "dependency":
            continue
        g, a = ctext(d, "groupId"), ctext(d, "artifactId")
        if not a:
            continue
        ga = f"{g}:{a}"
        raw_v = ctext(d, "version")
        v = resolve(raw_v) if raw_v else managed.get(ga)
        scope = ctext(d, "scope") or "compile"
        meta: dict[str, Any] = {}
        if raw_v is None:
            meta["version_source"] = "dependencyManagement" if ga in managed else "parent/BOM (not resolved)"
        if v and "${" in v:
            meta["unresolved_property"] = True
        res.deps.append(DepRec("maven", ga, v, is_dev=scope == "test", scope=scope,
                               line=_line_of(text, f"<artifactId>{a}</artifactId>", search_from) or _line_of(text, f"<artifactId>{a}</artifactId>"),
                               is_pinned=exact_version_from_spec("maven", v) is not None, metadata=meta))
    return res


_GRADLE_STR = re.compile(
    r"""(?m)^\s*(?P<conf>implementation|api|compile|compileOnly|runtimeOnly|runtime|testImplementation|testCompile|testRuntimeOnly|"""
    r"""androidTestImplementation|annotationProcessor|kapt|ksp|classpath|developmentOnly|providedCompile|providedRuntime)\s*\(?\s*(?:platform\s*\(\s*)?"""
    r"""["'](?P<g>[^"':\s]+):(?P<a>[^"':\s]+)(?::(?P<v>[^"'@\s]+))?(?:@\w+)?["']"""
)
_GRADLE_MAP = re.compile(
    r"""(?m)^\s*(?P<conf>\w+)\s*\(?\s*group\s*[:=]\s*["'](?P<g>[^"']+)["']\s*,\s*name\s*[:=]\s*["'](?P<a>[^"']+)["']"""
    r"""(?:\s*,\s*version\s*[:=]\s*["'](?P<v>[^"']+)["'])?"""
)


def parse_gradle(text: str, path: str = "") -> ParseResult:
    res = ParseResult()
    vars_: dict[str, str] = {}
    for m in re.finditer(r"""(?m)^\s*(?:ext\.|def\s+|val\s+|var\s+)?(\w+)\s*=\s*["']([0-9][^"']*)["']""", text):
        vars_[m.group(1)] = m.group(2)
    for regex in (_GRADLE_STR, _GRADLE_MAP):
        for m in regex.finditer(text):
            conf, g, a, v = m.group("conf"), m.group("g"), m.group("a"), m.group("v")
            if v and "$" in v:
                key = v.strip("${}").replace("rootProject.ext.", "").replace("project.", "")
                v = vars_.get(key, v)
            is_dev = conf.lower().startswith(("test", "androidtest"))
            pinned = v is not None and exact_version_from_spec("gradle", v) is not None
            res.deps.append(DepRec("maven", f"{g}:{a}", v, is_dev=is_dev, scope=conf, line=text.count("\n", 0, m.start()) + 1, is_pinned=pinned))
    return res


# ------------------------------------------------------------------------------------------------ PHP
def parse_composer_json(text: str, path: str = "") -> ParseResult:
    res = ParseResult()
    data = json.loads(text)
    for section, is_dev in (("require", False), ("require-dev", True)):
        for name, spec in (data.get(section) or {}).items():
            if name == "php" or name.startswith(("ext-", "lib-")) or "/" not in name:
                res.meta.setdefault("platform", {})[name] = spec
                continue
            res.deps.append(DepRec("composer", name, str(spec), is_dev=is_dev, line=_line_of(text, f'"{name}"'),
                                   is_pinned=exact_version_from_spec("composer", str(spec)) is not None))
    return res


def parse_composer_lock(text: str, path: str = "") -> ParseResult:
    res = ParseResult()
    data = json.loads(text)
    for section, is_dev in (("packages", False), ("packages-dev", True)):
        for pkg in data.get(section) or []:
            name, ver = pkg.get("name"), str(pkg.get("version", "")).lstrip("v")
            lic = pkg.get("license")
            lic_s = " OR ".join(lic) if isinstance(lic, list) and len(lic) > 1 else (lic[0] if isinstance(lic, list) and lic else (lic if isinstance(lic, str) else None))
            res.deps.append(DepRec("composer", name, ver, resolved_version=ver or None, is_direct=False, is_dev=is_dev, source="lockfile",
                                   license=lic_s, is_pinned=True, line=_line_of(text, f'"name": "{name}"')))
    return res


# ----------------------------------------------------------------------------------------- Go / Rust / Ruby
def parse_go_mod(text: str, path: str = "") -> ParseResult:
    res = ParseResult()
    in_block = False
    for i, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if line.startswith("require ("):
            in_block = True
            continue
        if in_block and line.startswith(")"):
            in_block = False
            continue
        entry = None
        if in_block:
            entry = line
        elif line.startswith("require "):
            entry = line[len("require ") :].strip()
        if not entry or entry.startswith("//"):
            if line.startswith("replace "):
                res.meta.setdefault("replace", []).append(line[8:].strip())
            continue
        indirect = "// indirect" in entry
        entry = entry.split("//", 1)[0].strip()
        parts = entry.split()
        if len(parts) >= 2:
            ver = parts[1].lstrip("v")
            res.deps.append(DepRec("go", parts[0], parts[1], resolved_version=ver, is_direct=not indirect, line=i, is_pinned=True,
                                   metadata={"indirect": True} if indirect else {}))
        if line.startswith("go "):
            res.meta["go"] = line[3:]
    m = re.search(r"(?m)^go\s+(\S+)", text)
    if m:
        res.meta["go_version"] = m.group(1)
    return res


def parse_cargo_toml(text: str, path: str = "") -> ParseResult:
    res = ParseResult()
    data = tomllib.loads(text)

    def add(section: dict | None, is_dev: bool, scope: str | None) -> None:
        for name, v in (section or {}).items():
            meta: dict[str, Any] = {}
            if isinstance(v, str):
                spec = v
            elif isinstance(v, dict):
                spec = v.get("version")
                for k in ("path", "git"):
                    if k in v:
                        meta[k] = v[k]
                        spec = spec or f"{k}:{v[k]}"
                if v.get("workspace"):
                    spec = spec or "workspace"
            else:
                spec = None
            res.deps.append(DepRec("cargo", name, spec, is_dev=is_dev, scope=scope, line=_line_of(text, f"{name} ="),
                                   is_pinned=exact_version_from_spec("cargo", spec) is not None, metadata=meta))

    add(data.get("dependencies"), False, None)
    add(data.get("dev-dependencies"), True, "dev")
    add(data.get("build-dependencies"), True, "build")
    for tname, tdata in (data.get("target") or {}).items():
        add((tdata or {}).get("dependencies"), False, f"target:{tname}")
    ws = data.get("workspace") or {}
    add(ws.get("dependencies"), False, "workspace")
    return res


def parse_cargo_lock(text: str, path: str = "") -> ParseResult:
    res = ParseResult()
    data = tomllib.loads(text)
    for pkg in data.get("package") or []:
        name, ver = pkg.get("name"), pkg.get("version")
        if not name or not pkg.get("source"):  # local workspace crates have no source
            continue
        res.deps.append(DepRec("cargo", name, ver, resolved_version=ver, is_direct=False, source="lockfile", is_pinned=True,
                               line=_line_of(text, f'name = "{name}"')))
    return res


def parse_gemfile(text: str, path: str = "") -> ParseResult:
    res = ParseResult()
    group_dev = False
    depth = 0
    for i, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if re.match(r"^group\b.*\bdo\b", line):
            depth += 1
            group_dev = bool(re.search(r":(?:development|test)\b|[\"'](?:development|test)[\"']", line))
            continue
        if line == "end" and depth:
            depth -= 1
            if depth == 0:
                group_dev = False
            continue
        m = re.match(r"""^gem\s+["']([^"']+)["']\s*(?:,\s*["']([^"']+)["'])?(?:\s*,\s*["']([^"']+)["'])?""", line)
        if m:
            spec = ", ".join(x for x in (m.group(2), m.group(3)) if x) or None
            res.deps.append(DepRec("gem", m.group(1), spec, is_dev=group_dev or bool(re.search(r"group:\s*\[?:(?:development|test)", line)),
                                   line=i, is_pinned=exact_version_from_spec("gem", spec) is not None))
    return res


def parse_gemfile_lock(text: str, path: str = "") -> ParseResult:
    res = ParseResult()
    in_specs = False
    for i, line in enumerate(text.splitlines(), 1):
        if line.strip() == "specs:":
            in_specs = True
            continue
        if in_specs and line and not line.startswith(" "):
            in_specs = False
        if not in_specs:
            continue
        m = re.match(r"^ {4}([A-Za-z0-9_.\-]+) \(([^)]+)\)\s*$", line)
        if m:
            ver = m.group(2).split("-", 1)[0] if re.match(r"\d", m.group(2)) else m.group(2)
            res.deps.append(DepRec("gem", m.group(1), m.group(2), resolved_version=ver, is_direct=False, source="lockfile", line=i, is_pinned=True))
    return res


# ---------------------------------------------------------------------------------------------- .NET
def parse_msbuild_project(text: str, path: str = "") -> ParseResult:
    res = ParseResult()
    root = _xml(text)
    frameworks: list[str] = []
    for el in root.iter():
        tag = _strip_ns(el.tag)
        if tag in ("TargetFramework", "TargetFrameworks", "TargetFrameworkVersion") and el.text:
            frameworks += [f.strip() for f in el.text.split(";") if f.strip()]
        if tag == "PackageReference":
            name = el.get("Include") or el.get("Update")
            if not name:
                continue
            ver = el.get("Version") or el.get("VersionOverride")
            if ver is None:
                for c in list(el):
                    if _strip_ns(c.tag) in ("Version", "VersionOverride") and c.text:
                        ver = c.text.strip()
            meta = {}
            if ver is None:
                meta["central_version"] = True
            pa = el.get("PrivateAssets") or ""
            is_dev = "all" in pa.lower()
            res.deps.append(DepRec("nuget", name, ver, is_dev=is_dev, line=_line_of(text, f'"{name}"'),
                                   is_pinned=exact_version_from_spec("nuget", ver) is not None, metadata=meta))
        if tag == "ProjectReference":
            inc = el.get("Include")
            if inc:
                res.deps.append(DepRec("project", inc.replace("\\", "/"), None, line=_line_of(text, inc), is_pinned=True,
                                       metadata={"kind": "ProjectReference"}))
        if tag == "Reference":
            inc = el.get("Include") or ""
            hint = None
            for c in list(el):
                if _strip_ns(c.tag) == "HintPath" and c.text:
                    hint = c.text.strip()
            if hint and "packages" in hint.replace("\\", "/").lower():
                m = re.search(r"Version=([0-9.]+)", inc)
                res.deps.append(DepRec("nuget", inc.split(",", 1)[0].strip(), m.group(1) if m else None, line=_line_of(text, inc[:40]),
                                       is_pinned=bool(m), metadata={"legacy_reference": True, "hint_path": hint}))
    if frameworks:
        res.meta["target_frameworks"] = frameworks
        for fw in frameworks:
            res.deps.append(DepRec("framework", _framework_name(fw), fw, resolved_version=fw, scope="target-framework", line=_line_of(text, fw),
                                   is_pinned=True))
    return res


def _framework_name(fw: str) -> str:
    low = fw.lower()
    if low.startswith("v") or re.match(r"^net[1-4]\d", low):
        return ".NET Framework"
    if low.startswith("netstandard"):
        return ".NET Standard"
    if low.startswith("netcoreapp"):
        return ".NET Core"
    return ".NET"


def parse_packages_config(text: str, path: str = "") -> ParseResult:
    res = ParseResult()
    root = _xml(text)
    for el in root.iter():
        if _strip_ns(el.tag) == "package" and el.get("id"):
            ver = el.get("version")
            res.deps.append(DepRec("nuget", el.get("id"), ver, resolved_version=ver, is_dev=(el.get("developmentDependency") == "true"),
                                   line=_line_of(text, f'"{el.get("id")}"'), is_pinned=True))
    return res


def parse_directory_packages_props(text: str, path: str = "") -> ParseResult:
    res = ParseResult()
    root = _xml(text)
    central: dict[str, str] = {}
    for el in root.iter():
        if _strip_ns(el.tag) == "PackageVersion" and el.get("Include") and el.get("Version"):
            central[el.get("Include").lower()] = el.get("Version")
    res.meta["central_versions"] = central
    return res


# ------------------------------------------------------------------------------------------- dispatch
ParserFn = Callable[[str, str], ParseResult]


def parser_for(filename: str) -> tuple[str, ParserFn] | None:
    """Return (kind, parser) for a manifest/lockfile name, or None."""
    low = filename.lower()
    table: dict[str, tuple[str, ParserFn]] = {
        "pyproject.toml": ("manifest", parse_pyproject),
        "setup.py": ("manifest", parse_setup_py),
        "setup.cfg": ("manifest", parse_setup_cfg),
        "pipfile": ("manifest", parse_pipfile),
        "pipfile.lock": ("lockfile", parse_pipfile_lock),
        "poetry.lock": ("lockfile", parse_poetry_lock),
        "uv.lock": ("lockfile", parse_uv_lock),
        "package.json": ("manifest", parse_package_json),
        "package-lock.json": ("lockfile", parse_package_lock),
        "npm-shrinkwrap.json": ("lockfile", parse_package_lock),
        "yarn.lock": ("lockfile", parse_yarn_lock),
        "pnpm-lock.yaml": ("lockfile", parse_pnpm_lock),
        "pom.xml": ("manifest", parse_pom),
        "build.gradle": ("manifest", parse_gradle),
        "build.gradle.kts": ("manifest", parse_gradle),
        "composer.json": ("manifest", parse_composer_json),
        "composer.lock": ("lockfile", parse_composer_lock),
        "go.mod": ("manifest", parse_go_mod),
        "cargo.toml": ("manifest", parse_cargo_toml),
        "cargo.lock": ("lockfile", parse_cargo_lock),
        "gemfile": ("manifest", parse_gemfile),
        "gemfile.lock": ("lockfile", parse_gemfile_lock),
        "packages.config": ("manifest", parse_packages_config),
        "directory.packages.props": ("central", parse_directory_packages_props),
    }
    if low in table:
        return table[low]
    if low.endswith((".csproj", ".vbproj", ".fsproj")):
        return ("manifest", parse_msbuild_project)
    if re.fullmatch(r"(?:.*[-_.])?requirements(?:[-_.].*)?\.(?:txt|in)", low) or re.fullmatch(r"(?:dev|test|prod|base|constraints)[-_.]?req\w*\.txt", low):
        return ("manifest", parse_requirements)
    return None


def is_requirements_dir_file(rel_path: str) -> bool:
    """Files such as requirements/base.txt."""
    parts = rel_path.lower().split("/")
    return len(parts) >= 2 and parts[-2] == "requirements" and parts[-1].endswith((".txt", ".in"))


# ------------------------------------------------------------------------------------------------ purl
def make_purl(ecosystem: str, name: str, version: str | None) -> str | None:
    ver = f"@{quote(version, safe='.+-_~')}" if version else ""
    if ecosystem == "pypi":
        return f"pkg:pypi/{re.sub(r'[-_.]+', '-', name).lower()}{ver}"
    if ecosystem == "npm":
        if name.startswith("@") and "/" in name:
            scope, pkg = name[1:].split("/", 1)
            return f"pkg:npm/%40{quote(scope)}/{quote(pkg)}{ver}"
        return f"pkg:npm/{quote(name)}{ver}"
    if ecosystem == "maven" and ":" in name:
        g, a = name.split(":", 1)
        return f"pkg:maven/{quote(g)}/{quote(a)}{ver}"
    if ecosystem == "nuget":
        return f"pkg:nuget/{quote(name)}{ver}"
    if ecosystem == "composer" and "/" in name:
        v, n = name.split("/", 1)
        return f"pkg:composer/{quote(v)}/{quote(n)}{ver}"
    if ecosystem == "go":
        return f"pkg:golang/{quote(name, safe='/.-_~')}{ver}"
    if ecosystem == "cargo":
        return f"pkg:cargo/{quote(name)}{ver}"
    if ecosystem == "gem":
        return f"pkg:gem/{quote(name)}{ver}"
    return None
