"""Configuration / build / infrastructure files.

Real parsers are used where the format has one in the standard library or the pinned dependencies
(json, PyYAML safe loader, defusedxml, tomllib, configparser) - method "config"/"parser"; Terraform,
Bicep, Gradle, CMake, Makefile and Dockerfile are read with patterns (method "pattern").

IMPORTANT: configuration VALUES are never copied into results. Only key NAMES are recorded
(``config_ref``), because values are frequently credentials. Secret detection is the security scanner's job.
"""

from __future__ import annotations

import configparser
import json
import re
import tomllib
from typing import Any, Iterator

from defusedxml import ElementTree as DET

from cia.analyzers.base import ComponentRec, FileTask, LanguageAnalyzer, LanguageResult, QualityRec, SymbolRec
from cia.analyzers.common import ComponentCollector, count_todos, url_hosts

try:  # libyaml-backed safe loader when available (faster); both are "safe" (no object construction)
    from yaml import CSafeLoader as _YamlLoader
except ImportError:  # pragma: no cover
    from yaml import SafeLoader as _YamlLoader  # type: ignore[assignment]
import yaml

NODE_BUDGET = 200_000
CI_FILES = {"azure-pipelines.yml", "azure-pipelines.yaml", ".gitlab-ci.yml", "bitbucket-pipelines.yml", ".travis.yml",
            "appveyor.yml", "cloudbuild.yaml", "cloudbuild.yml", "buildspec.yml", "codemagic.yaml", ".drone.yml"}
K8S_KINDS = {"Deployment", "Service", "Ingress", "StatefulSet", "DaemonSet", "Job", "CronJob", "ConfigMap", "Secret", "Pod",
             "PersistentVolumeClaim", "HorizontalPodAutoscaler", "Namespace", "ServiceAccount", "Role", "RoleBinding", "ClusterRole",
             "ClusterRoleBinding", "NetworkPolicy", "ReplicaSet", "Route", "Gateway", "VirtualService", "HelmRelease", "Kustomization"}


def _walk(obj: Any, budget: list[int], path: tuple = ()) -> Iterator[tuple[tuple, Any]]:
    """Depth-first walk with a node budget (protects against YAML alias bombs)."""
    stack = [(path, obj)]
    while stack:
        if budget[0] <= 0:
            return
        budget[0] -= 1
        p, o = stack.pop()
        yield p, o
        if isinstance(o, dict):
            for k, v in list(o.items())[:5000]:
                stack.append((p + (str(k),), v))
        elif isinstance(o, list):
            for i, v in enumerate(o[:5000]):
                stack.append((p + (i,), v))


def _line_of(lines: list[str], pattern: str, start: int = 0) -> int | None:
    rx = re.compile(pattern)
    for i in range(start, len(lines)):
        if rx.search(lines[i]):
            return i + 1
    return None


def _strip_json_comments(text: str) -> str:
    out = re.sub(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/', lambda m: m.group(1) or "", text, flags=re.S)
    return re.sub(r",(\s*[}\]])", r"\1", out)


def _flatten_keys(obj: Any, prefix: str = "", depth: int = 0, max_depth: int = 3, out: list[str] | None = None, sep: str = ":") -> list[str]:
    out = [] if out is None else out
    if isinstance(obj, dict) and depth < max_depth:
        for k, v in list(obj.items())[:500]:
            key = f"{prefix}{sep}{k}" if prefix else str(k)
            if isinstance(v, dict) and v and depth + 1 < max_depth:
                _flatten_keys(v, key, depth + 1, max_depth, out, sep)
            else:
                out.append(key)
            if len(out) > 400:
                break
    return out


class ConfigurationAnalyzer(LanguageAnalyzer):
    name = "config"
    version = "1.0"
    languages = {"JSON", "YAML", "XML", "MSBuild", "Visual Studio Solution", "TOML", "INI", "Config", "Properties", "Dotenv", "Terraform",
                 "HCL", "Bicep", "Gradle", "CMake", "Makefile", "Dockerfile", "Go Module"}
    default_method = "config"
    method_by_language = {"JSON": "parser", "YAML": "parser", "XML": "parser", "MSBuild": "parser", "TOML": "parser", "INI": "parser",
                          "Properties": "parser", "Dotenv": "parser"}

    def analyze(self, text: str, task: FileTask, settings: Any) -> LanguageResult:
        lang = task.language or ""
        fname = task.filename.lower()
        handler = {
            "JSON": self._json, "YAML": self._yaml, "XML": self._xml, "MSBuild": self._xml, "TOML": self._toml, "INI": self._ini,
            "Config": self._ini, "Properties": self._properties, "Dotenv": self._dotenv, "Terraform": self._terraform, "HCL": self._terraform,
            "Bicep": self._bicep, "Gradle": self._gradle, "CMake": self._cmake, "Makefile": self._makefile, "Dockerfile": self._dockerfile,
            "Go Module": self._gomod, "Visual Studio Solution": self._sln,
        }.get(lang)
        res = LanguageResult(method="pattern")
        comps = ComponentCollector()
        lines = text.splitlines()
        if handler is None:
            res.notes.append(f"no configuration handler for {lang}")
            return res
        try:
            handler(text, lines, task, fname, res, comps)
        except RecursionError:
            res.partial = True
            res.notes.append("structure too deeply nested to analyse")
        except Exception as exc:  # keep the file's other results; never raise
            res.partial = True
            res.notes.append(f"{lang} analysis error: {type(exc).__name__}: {str(exc)[:200]}")
        res.components = comps.items
        res.metrics["todo_count"] = count_todos(text)
        res.metrics.setdefault("config_format", lang)
        return res

    # ------------------------------------------------------------------ JSON
    def _json(self, text, lines, task, fname, res, comps):
        res.method = "parser"
        data = None
        try:
            data = json.loads(text)
        except ValueError as exc:
            try:
                data = json.loads(_strip_json_comments(text))
                res.metrics["json_with_comments"] = True
            except ValueError:
                res.partial = True
                res.notes.append(f"invalid JSON: {str(exc)[:160]}")
                res.metrics["parse_valid"] = False
                return
        res.metrics["parse_valid"] = True
        budget = [NODE_BUDGET]
        n = sum(1 for _ in _walk(data, budget))
        res.metrics["node_count"] = n
        if budget[0] <= 0:
            res.partial = True
            res.notes.append("structure walk truncated (node budget)")
        if not isinstance(data, dict):
            return
        if fname == "package.json":
            scripts = data.get("scripts") if isinstance(data.get("scripts"), dict) else {}
            res.metrics["npm_scripts"] = sorted(scripts)[:50]
            for k in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
                if isinstance(data.get(k), dict):
                    res.metrics[f"{k}_count"] = len(data[k])
            if data.get("main"):
                comps.add(ComponentRec(kind="entry_point", name=f"main: {str(data['main'])[:100]}", line=_line_of(lines, r'"main"\s*:'), confidence="high"))
            if data.get("bin"):
                bins = data["bin"] if isinstance(data["bin"], dict) else {data.get("name", "bin"): data["bin"]}
                for b in list(bins)[:20]:
                    comps.add(ComponentRec(kind="entry_point", name=f"bin: {b}", line=_line_of(lines, r'"bin"\s*:'), confidence="high"))
            if "start" in scripts:
                comps.add(ComponentRec(kind="entry_point", name="npm start", line=_line_of(lines, r'"start"\s*:'), confidence="high",
                                       detail="npm start script"))
            if isinstance(data.get("workspaces"), (list, dict)):
                res.metrics["workspaces"] = data["workspaces"] if isinstance(data["workspaces"], list) else data["workspaces"].get("packages", [])
            return
        if fname.startswith("appsettings") or fname in ("local.settings.json", "secrets.json", "config.json", "settings.json") or "settings" in fname:
            cs = data.get("ConnectionStrings")
            if isinstance(cs, dict):
                for name in list(cs)[:100]:
                    comps.add(ComponentRec(kind="config_ref", name=f"ConnectionStrings:{name}", line=_line_of(lines, rf'"{re.escape(name)}"\s*:'),
                                           confidence="high", detail="connection string (value not recorded)",
                                           metadata={"section": "ConnectionStrings", "connection_name": name}))
                    comps.add(ComponentRec(kind="db_access", name=f"connection '{name}'", line=_line_of(lines, rf'"{re.escape(name)}"\s*:'),
                                           confidence="medium", detail="configured connection string"))
            for key in _flatten_keys({k: v for k, v in data.items() if k != "ConnectionStrings"}, max_depth=2):
                top = key.split(":")[0]
                comps.add(ComponentRec(kind="config_ref", name=key, line=_line_of(lines, rf'"{re.escape(key.split(":")[-1])}"\s*:'),
                                       confidence="high", metadata={"section": top}))
            if "Serilog" in data or "Logging" in data or "NLog" in data:
                fw = "Serilog" if "Serilog" in data else ("NLog" if "NLog" in data else "Microsoft.Extensions.Logging")
                comps.add(ComponentRec(kind="logging", name=fw, line=_line_of(lines, rf'"{"Serilog" if "Serilog" in data else "Logging"}"\s*:'),
                                       confidence="medium", metadata={"framework": fw, "source": "configuration"}))
            for key in ("Jwt", "JwtSettings", "Authentication", "AzureAd", "IdentityServer", "Auth0"):
                if key in data:
                    comps.add(ComponentRec(kind="auth", name=f"{key} configuration", line=_line_of(lines, rf'"{key}"\s*:'), confidence="medium"))
            return
        if "openapi" in data or "swagger" in data:
            self._openapi(data, lines, comps, res)
            return
        if fname == "composer.json":
            for k in ("require", "require-dev"):
                if isinstance(data.get(k), dict):
                    res.metrics[f"{k}_count"] = len(data[k])
            return
        if fname in ("launchsettings.json",):
            return
        res.metrics["top_level_keys"] = sorted(map(str, data))[:30]

    def _openapi(self, data, lines, comps, res):
        res.metrics["api_spec"] = "openapi" if "openapi" in data else "swagger"
        paths = data.get("paths") if isinstance(data.get("paths"), dict) else {}
        base = ""
        if isinstance(data.get("basePath"), str):
            base = data["basePath"].rstrip("/")
        for path, ops in list(paths.items())[:2000]:
            if not isinstance(ops, dict):
                continue
            for meth in ops:
                if meth.lower() in ("get", "post", "put", "delete", "patch", "head", "options"):
                    full = base + str(path)
                    comps.add(ComponentRec(kind="endpoint", name=f"{meth.upper()} {full}", line=_line_of(lines, re.escape(str(path))),
                                           confidence="high", detail="declared in API specification",
                                           metadata={"method": meth.upper(), "path": full, "framework": "OpenAPI/Swagger spec", "declared": True}))
        for srv in (data.get("servers") or [])[:10] if isinstance(data.get("servers"), list) else []:
            if isinstance(srv, dict) and isinstance(srv.get("url"), str):
                for host, _ in url_hosts(srv["url"]):
                    comps.add(ComponentRec(kind="integration", name=host, line=_line_of(lines, re.escape(host)), confidence="medium",
                                           detail="API server declared in specification", metadata={"protocol": "HTTP"}))

    # ------------------------------------------------------------------ YAML
    def _yaml(self, text, lines, task, fname, res, comps):
        res.method = "parser"
        try:
            docs = list(yaml.load_all(text, Loader=_YamlLoader))
        except yaml.YAMLError as exc:
            mark = getattr(exc, "problem_mark", None)
            res.partial = True
            res.metrics["parse_valid"] = False
            res.notes.append(f"invalid YAML{f' at line {mark.line + 1}' if mark else ''}: {str(getattr(exc, 'problem', exc))[:150]}")
            return
        res.metrics["parse_valid"] = True
        res.metrics["documents"] = len(docs)
        rel = task.rel_path.replace("\\", "/").lower()
        budget = [NODE_BUDGET]
        res.metrics["node_count"] = sum(1 for d in docs for _ in _walk(d, budget))
        if budget[0] <= 0:
            res.partial = True
            res.notes.append("structure walk truncated (node budget; possible YAML alias expansion)")
        for doc in docs:
            if not isinstance(doc, dict):
                continue
            if "/.github/workflows/" in "/" + rel or fname in CI_FILES or rel.endswith(".circleci/config.yml"):
                self._ci(doc, lines, task, fname, comps)
            elif isinstance(doc.get("services"), dict) and (fname.startswith(("docker-compose", "compose")) or any(
                    isinstance(v, dict) and ("image" in v or "build" in v) for v in doc["services"].values())):
                self._compose(doc, lines, comps, res)
            elif "apiVersion" in doc and "kind" in doc:
                self._k8s(doc, lines, comps)
            elif "openapi" in doc or "swagger" in doc:
                self._openapi(doc, lines, comps, res)
            elif fname in ("serverless.yml", "serverless.yaml") and isinstance(doc.get("functions"), dict):
                for fn, spec in list(doc["functions"].items())[:200]:
                    comps.add(ComponentRec(kind="iac_resource", name=f"function {fn}", line=_line_of(lines, rf"^\s+{re.escape(str(fn))}\s*:"),
                                           confidence="high", detail="Serverless function"))
                    for ev in (spec or {}).get("events", []) if isinstance(spec, dict) else []:
                        if isinstance(ev, dict) and isinstance(ev.get("http"), dict):
                            h = ev["http"]
                            comps.add(ComponentRec(kind="endpoint", name=f"{str(h.get('method', 'ANY')).upper()} /{str(h.get('path', '')).lstrip('/')}",
                                                   line=_line_of(lines, r"\bhttp\s*:"), confidence="high", detail=f"Serverless function {fn}",
                                                   metadata={"framework": "Serverless", "method": str(h.get("method", "ANY")).upper()}))
            elif fname.startswith(("application", "bootstrap")) and fname.endswith((".yml", ".yaml")):
                keys = _flatten_keys(doc, sep=".", max_depth=4)
                for k in keys[:300]:
                    comps.add(ComponentRec(kind="config_ref", name=k, line=_line_of(lines, rf"^\s*{re.escape(k.split('.')[-1])}\s*:"), confidence="high",
                                           metadata={"source": "spring application config"}))
                if any(k.startswith(("spring.datasource", "spring.jpa", "spring.r2dbc", "spring.data")) for k in keys):
                    comps.add(ComponentRec(kind="db_access", name="Spring datasource configuration", line=_line_of(lines, r"datasource\s*:"), confidence="medium"))
                if any(k.startswith(("spring.kafka", "spring.rabbitmq")) for k in keys):
                    comps.add(ComponentRec(kind="queue", name="Spring messaging configuration", line=_line_of(lines, r"(kafka|rabbitmq)\s*:"), confidence="medium"))
                if any(k.startswith(("spring.redis", "spring.data.redis", "spring.cache")) for k in keys):
                    comps.add(ComponentRec(kind="cache", name="Spring cache/redis configuration", line=_line_of(lines, r"(redis|cache)\s*:"), confidence="medium"))
                if any(k.startswith("spring.security") for k in keys):
                    comps.add(ComponentRec(kind="auth", name="Spring Security configuration", line=_line_of(lines, r"security\s*:"), confidence="medium"))

    def _ci(self, doc, lines, task, fname, comps):
        name = str(doc.get("name") or task.filename)
        jobs = doc.get("jobs") if isinstance(doc.get("jobs"), dict) else (doc.get("stages") or {})
        triggers = doc.get("on", doc.get(True, doc.get("trigger")))
        uses = []
        if isinstance(doc.get("jobs"), dict):
            for j in doc["jobs"].values():
                if isinstance(j, dict):
                    for st in j.get("steps") or []:
                        if isinstance(st, dict) and isinstance(st.get("uses"), str):
                            uses.append(st["uses"])
        comps.add(ComponentRec(kind="ci_pipeline", name=name[:200], line=1, confidence="high",
                               detail=f"{'GitHub Actions' if '.github' in task.rel_path else fname}",
                               metadata={"jobs": list(jobs)[:50] if isinstance(jobs, dict) else (jobs[:50] if isinstance(jobs, list) else []),
                                         "triggers": (list(triggers) if isinstance(triggers, dict) else triggers) if triggers is not None else None,
                                         "actions_used": sorted(set(uses))[:50], "pinned_actions": sum(1 for u in uses if re.search(r"@[0-9a-f]{40}$", u))}))

    def _compose(self, doc, lines, comps, res):
        start = (_line_of(lines, r"^services\s*:") or 1) - 1
        for svc, spec in list(doc["services"].items())[:300]:
            spec = spec if isinstance(spec, dict) else {}
            line = _line_of(lines, rf"^\s+{re.escape(str(svc))}\s*:", start)
            ports = spec.get("ports") or []
            deps = spec.get("depends_on") or []
            env = spec.get("environment")
            env_names = list(env)[:50] if isinstance(env, dict) else [str(e).split("=", 1)[0] for e in env][:50] if isinstance(env, list) else []
            meta = {"image": spec.get("image"), "build": spec.get("build") if isinstance(spec.get("build"), str) else ("(build section)" if spec.get("build") else None),
                    "ports": [str(p) for p in ports][:20], "depends_on": list(deps)[:30] if isinstance(deps, (list, dict)) else [],
                    "environment_names": env_names, "privileged": bool(spec.get("privileged")), "network_mode": spec.get("network_mode"),
                    "volumes": len(spec.get("volumes") or [])}
            comps.add(ComponentRec(kind="docker_service", name=str(svc), line=line, confidence="high", detail=str(spec.get("image") or "build"), metadata=meta))
            if spec.get("image"):
                comps.add(ComponentRec(kind="container_image", name=str(spec["image"]), line=_line_of(lines, r"^\s+image\s*:", (line or 1) - 1), confidence="high",
                                       detail=f"service {svc}", metadata={"latest_or_untagged": ":" not in str(spec["image"]).split("/")[-1] or str(spec["image"]).endswith(":latest")}))
            for n in env_names:
                comps.add(ComponentRec(kind="config_ref", name=n, line=_line_of(lines, rf"\b{re.escape(n)}\b", (line or 1) - 1), confidence="high",
                                       metadata={"source": f"compose service {svc}"}))
        res.metrics["compose_services"] = len(doc["services"])

    def _k8s(self, doc, lines, comps):
        kind = str(doc.get("kind"))
        name = str((doc.get("metadata") or {}).get("name", "?")) if isinstance(doc.get("metadata"), dict) else "?"
        comps.add(ComponentRec(kind="iac_resource", name=f"{kind}/{name}", line=_line_of(lines, rf"^kind\s*:\s*{re.escape(kind)}") or 1, confidence="high",
                               detail=f"Kubernetes {doc.get('apiVersion')}", metadata={"platform": "kubernetes", "kind": kind, "known_kind": kind in K8S_KINDS}))
        budget = [20000]
        for path, v in _walk(doc, budget):
            if path and path[-1] == "image" and isinstance(v, str):
                comps.add(ComponentRec(kind="container_image", name=v, line=_line_of(lines, rf"image\s*:\s*['\"]?{re.escape(v)}"), confidence="high",
                                       detail=f"{kind}/{name}"))

    # ------------------------------------------------------------------ XML
    def _xml(self, text, lines, task, fname, res, comps):
        res.method = "parser"
        try:
            root = DET.fromstring(text.encode("utf-8"))
        except Exception as exc:  # ParseError, DTDForbidden, EntitiesForbidden...
            res.partial = True
            res.metrics["parse_valid"] = False
            what = type(exc).__name__
            if what in ("EntitiesForbidden", "DTDForbidden", "ExternalReferenceForbidden"):
                res.notes.append(f"XML refused by defusedxml ({what}); entity declarations are never expanded")
            else:
                res.notes.append(f"invalid XML: {str(exc)[:160]}")
            return
        res.metrics["parse_valid"] = True

        def tag(el) -> str:
            return el.tag.split("}", 1)[-1] if isinstance(el.tag, str) else str(el.tag)

        res.metrics["root_element"] = tag(root)
        count = 0
        for _ in root.iter():
            count += 1
            if count > NODE_BUDGET:
                break
        res.metrics["element_count"] = count
        rt = tag(root)
        if fname.endswith((".csproj", ".vbproj", ".fsproj", ".vcxproj", ".props", ".targets")) or rt == "Project":
            tf = [el.text.strip() for el in root.iter() if tag(el) in ("TargetFramework", "TargetFrameworks", "TargetFrameworkVersion") and el.text]
            ot = [el.text.strip() for el in root.iter() if tag(el) == "OutputType" and el.text]
            pkgs = [el for el in root.iter() if tag(el) == "PackageReference"]
            prefs = [el.get("Include") for el in root.iter() if tag(el) == "ProjectReference" and el.get("Include")]
            res.metrics.update({"target_frameworks": tf[:10], "output_type": ot[0] if ot else None, "package_reference_count": len(pkgs),
                                "project_references": prefs[:50], "sdk": root.get("Sdk")})
            if ot and ot[0].lower() in ("exe", "winexe"):
                comps.add(ComponentRec(kind="entry_point", name=f"{task.filename} ({ot[0]})", line=_line_of(lines, r"<OutputType>"), confidence="high",
                                       detail="executable project"))
            return
        if rt == "configuration" or fname in ("web.config", "app.config") or fname.endswith(".config"):
            for el in root.iter():
                t = tag(el)
                if t == "add" and el.get("connectionString") is not None and el.get("name"):
                    n = el.get("name")
                    comps.add(ComponentRec(kind="config_ref", name=f"connectionStrings:{n}", line=_line_of(lines, rf'name\s*=\s*"{re.escape(n)}"'),
                                           confidence="high", detail="connection string (value not recorded)", metadata={"section": "connectionStrings"}))
                    comps.add(ComponentRec(kind="db_access", name=f"connection '{n}'", line=_line_of(lines, rf'name\s*=\s*"{re.escape(n)}"'),
                                           confidence="medium", detail=el.get("providerName") or "configured connection"))
                elif t == "add" and el.get("key") is not None:
                    k = el.get("key")
                    comps.add(ComponentRec(kind="config_ref", name=f"appSettings:{k}", line=_line_of(lines, rf'key\s*=\s*"{re.escape(k)}"'), confidence="high",
                                           metadata={"section": "appSettings"}))
                elif t == "authentication" and el.get("mode"):
                    comps.add(ComponentRec(kind="auth", name=f"ASP.NET {el.get('mode')} authentication", line=_line_of(lines, r"<authentication\b"), confidence="high"))
                elif t == "endpoint" and el.get("address"):
                    for host, _ in url_hosts(el.get("address")):
                        comps.add(ComponentRec(kind="integration", name=host, line=_line_of(lines, re.escape(host)), confidence="high",
                                               detail=f"WCF endpoint ({el.get('binding')})", metadata={"protocol": "SOAP/WCF"}))
            return
        if rt == "project" and fname == "pom.xml":
            mods = [el.text for el in root.iter() if tag(el) == "module" and el.text]
            deps = [el for el in root.iter() if tag(el) == "dependency"]
            pk = [el.text for el in root if tag(el) == "packaging" and el.text]
            res.metrics.update({"maven_modules": mods[:50], "dependency_count": len(deps), "packaging": pk[0] if pk else "jar"})
            return
        if rt in ("definitions",) and fname.endswith((".wsdl", ".xml")):
            for el in root.iter():
                if tag(el) == "address" and el.get("location"):
                    for host, _ in url_hosts(el.get("location")):
                        comps.add(ComponentRec(kind="integration", name=host, line=_line_of(lines, re.escape(host)), confidence="high",
                                               detail="SOAP service address (WSDL)", metadata={"protocol": "SOAP"}))
                if tag(el) == "service" and el.get("name"):
                    comps.add(ComponentRec(kind="integration", name=f"SOAP service {el.get('name')}", line=_line_of(lines, rf'name="{re.escape(el.get("name"))}"'),
                                           confidence="high", metadata={"protocol": "SOAP"}))
            return
        if rt == "Report" and fname.endswith((".rdl", ".rdlc")):
            ds = [el.get("Name") for el in root.iter() if tag(el) == "DataSet" and el.get("Name")]
            src = [el.get("Name") for el in root.iter() if tag(el) == "DataSource" and el.get("Name")]
            params = [el.get("Name") for el in root.iter() if tag(el) == "ReportParameter" and el.get("Name")]
            res.metrics.update({"report_datasets": ds[:50], "report_datasources": src[:20], "report_parameters": params[:50]})
            for d in ds[:50]:
                comps.add(ComponentRec(kind="db_access", name=f"report dataset {d}", line=_line_of(lines, rf'DataSet Name="{re.escape(d)}"'),
                                       confidence="medium", detail="SSRS/RDL dataset"))
            comps.add(ComponentRec(kind="ui_view", name=f"report {task.filename}", line=1, confidence="high", detail="RDL report"))
            return
        if rt in ("configuration", "log4j:configuration", "Configuration") or fname in ("logback.xml", "logback-spring.xml", "log4j.xml", "log4j2.xml", "nlog.config"):
            comps.add(ComponentRec(kind="logging", name=fname, line=1, confidence="medium", metadata={"source": "configuration"}))
            return
        if rt == "persistence" or fname in ("persistence.xml", "hibernate.cfg.xml"):
            comps.add(ComponentRec(kind="db_access", name="JPA/Hibernate configuration", line=1, confidence="high"))
            return
        if rt == "manifest" and fname == "androidmanifest.xml":
            for el in root.iter():
                if tag(el) == "activity":
                    n = next((v for k, v in el.attrib.items() if k.endswith("name")), None)
                    if n:
                        comps.add(ComponentRec(kind="ui_view", name=n, line=_line_of(lines, re.escape(n)), confidence="high", detail="Android activity"))
            return
        if rt == "beans":
            res.metrics["spring_beans"] = sum(1 for el in root.iter() if tag(el) == "bean")
            return
        if rt == "web-app":
            servlets = [el.text for el in root.iter() if tag(el) == "url-pattern" and el.text]
            for p in servlets[:100]:
                comps.add(ComponentRec(kind="endpoint", name=f"ANY {p}", line=_line_of(lines, re.escape(p)), confidence="medium",
                                       detail="servlet mapping (web.xml)", metadata={"method": "ANY", "path": p, "framework": "Java Servlet"}))
            return

    # ------------------------------------------------------------------ TOML / INI / properties / dotenv
    def _toml(self, text, lines, task, fname, res, comps):
        res.method = "parser"
        try:
            data = tomllib.loads(text)
        except tomllib.TOMLDecodeError as exc:
            res.partial = True
            res.metrics["parse_valid"] = False
            res.notes.append(f"invalid TOML: {str(exc)[:160]}")
            return
        res.metrics["parse_valid"] = True
        res.metrics["top_level_tables"] = sorted(data)[:30]
        if fname == "pyproject.toml":
            proj = data.get("project") or {}
            scripts = dict(proj.get("scripts") or {})
            scripts.update(((data.get("tool") or {}).get("poetry") or {}).get("scripts") or {})
            for s in list(scripts)[:30]:
                comps.add(ComponentRec(kind="entry_point", name=f"console script {s}", line=_line_of(lines, rf"^\s*{re.escape(s)}\s*="), confidence="high"))
            res.metrics["tools_configured"] = sorted((data.get("tool") or {}))[:30]
        if fname == "cargo.toml":
            for b in data.get("bin") or []:
                if isinstance(b, dict) and b.get("name"):
                    comps.add(ComponentRec(kind="entry_point", name=f"binary {b['name']}", line=_line_of(lines, r"\[\[bin\]\]"), confidence="high"))

    def _ini(self, text, lines, task, fname, res, comps):
        if fname in (".gitignore", ".dockerignore", ".gitattributes", ".npmignore", ".eslintignore", ".prettierignore"):
            res.method = "pattern"
            res.metrics["patterns"] = sum(1 for ln in lines if ln.strip() and not ln.strip().startswith("#"))
            return
        cp = configparser.RawConfigParser(strict=False, allow_no_value=True, interpolation=None)
        try:
            cp.read_string(text if re.search(r"(?m)^\s*\[", text) else "[__root__]\n" + text)
            res.method = "parser"
            res.metrics["parse_valid"] = True
            res.metrics["sections"] = [s for s in cp.sections() if s != "__root__"][:50]
            res.metrics["key_count"] = sum(len(cp.options(s)) for s in cp.sections())
            return
        except (configparser.Error, UnicodeError) as exc:
            res.method = "pattern"
            res.metrics["parse_valid"] = False
            res.notes.append(f"not an INI file ({type(exc).__name__}); pattern scan only")
        # nginx / apache style configuration
        for i, ln in enumerate(lines, 1):
            s = ln.strip()
            m = re.match(r"(?:proxy_pass|fastcgi_pass|uwsgi_pass|ProxyPass\s+\S+)\s+(https?://[^\s;]+)", s)
            if m:
                for host, _ in url_hosts(m.group(1)):
                    comps.add(ComponentRec(kind="integration", name=host, line=i, confidence="medium", detail="reverse proxy upstream", metadata={"protocol": "HTTP"}))
            m = re.match(r"location\s+[=~^*]*\s*(\S+)\s*\{", s)
            if m:
                comps.add(ComponentRec(kind="endpoint", name=f"ANY {m.group(1)}", line=i, confidence="low", detail="web server location block",
                                       metadata={"method": "ANY", "path": m.group(1), "framework": "web server config"}))

    def _properties(self, text, lines, task, fname, res, comps):
        res.method = "parser"
        keys = []
        for i, ln in enumerate(lines, 1):
            s = ln.strip()
            if not s or s.startswith(("#", "!")):
                continue
            m = re.match(r"([^=:\s]+)\s*[=:]", s)
            if m:
                keys.append((m.group(1), i))
        res.metrics["key_count"] = len(keys)
        for k, i in keys[:400]:
            comps.add(ComponentRec(kind="config_ref", name=k, line=i, confidence="high", metadata={"source": task.filename}))
        ks = [k for k, _ in keys]
        if any(k.startswith(("spring.datasource", "jdbc.", "db.", "database.", "hibernate.")) for k in ks):
            comps.add(ComponentRec(kind="db_access", name="datasource configuration", line=next(i for k, i in keys if k.startswith(("spring.datasource", "jdbc.", "db.", "database.", "hibernate."))), confidence="medium"))
        if any(k.startswith(("logging.", "log4j.")) for k in ks):
            comps.add(ComponentRec(kind="logging", name="logging configuration", line=next(i for k, i in keys if k.startswith(("logging.", "log4j."))), confidence="medium"))

    def _dotenv(self, text, lines, task, fname, res, comps):
        res.method = "parser"
        n = 0
        for i, ln in enumerate(lines, 1):
            m = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_.]*)\s*=", ln)
            if m:
                n += 1
                comps.add(ComponentRec(kind="config_ref", name=m.group(1), line=i, confidence="high", detail="environment file (value not recorded)",
                                       metadata={"source": task.filename}))
        res.metrics["variable_count"] = n

    # ------------------------------------------------------------------ IaC / build scripts (patterns)
    def _terraform(self, text, lines, task, fname, res, comps):
        res.method = "pattern"
        counts: dict[str, int] = {}
        for i, ln in enumerate(lines, 1):
            m = re.match(r'\s*(resource|data)\s+"([\w\-]+)"\s+"([\w\-]+)"', ln)
            if m:
                kind = "iac_resource" if m.group(1) == "resource" else "config_ref"
                if m.group(1) == "resource":
                    comps.add(ComponentRec(kind=kind, name=f"{m.group(2)}.{m.group(3)}", line=i, confidence="high", detail="terraform resource",
                                           metadata={"platform": "terraform", "type": m.group(2), "provider": m.group(2).split("_")[0]}))
                counts[m.group(1)] = counts.get(m.group(1), 0) + 1
                continue
            m = re.match(r'\s*(module|provider|variable|output|locals|terraform)\b\s*(?:"([\w\-]+)")?', ln)
            if m and ln.rstrip().endswith("{"):
                counts[m.group(1)] = counts.get(m.group(1), 0) + 1
                if m.group(1) == "module" and m.group(2):
                    comps.add(ComponentRec(kind="iac_resource", name=f"module.{m.group(2)}", line=i, confidence="high", detail="terraform module",
                                           metadata={"platform": "terraform"}))
                if m.group(1) == "variable" and m.group(2):
                    comps.add(ComponentRec(kind="config_ref", name=f"var.{m.group(2)}", line=i, confidence="high", metadata={"source": "terraform variable"}))
        res.metrics["terraform_blocks"] = counts
        code = re.sub(r'"(?:\\.|[^"\\])*"|#[^\n]*|//[^\n]*', "", text)
        if code.count("{") != code.count("}"):
            res.partial = True
            res.notes.append("unbalanced braces: file may be truncated or invalid HCL")

    def _bicep(self, text, lines, task, fname, res, comps):
        res.method = "pattern"
        for i, ln in enumerate(lines, 1):
            m = re.match(r"\s*(resource|module)\s+(\w+)\s+'([^']+)'", ln)
            if m:
                comps.add(ComponentRec(kind="iac_resource", name=f"{m.group(2)} ({m.group(3).split('@')[0]})", line=i, confidence="high",
                                       detail=f"bicep {m.group(1)}", metadata={"platform": "azure-bicep", "type": m.group(3)}))
            m = re.match(r"\s*param\s+(\w+)\s", ln)
            if m:
                comps.add(ComponentRec(kind="config_ref", name=f"param.{m.group(1)}", line=i, confidence="high", metadata={"source": "bicep parameter"}))

    def _gradle(self, text, lines, task, fname, res, comps):
        res.method = "pattern"
        deps = re.findall(r"(?m)^\s*(implementation|api|compile|compileOnly|runtimeOnly|testImplementation|testCompile|annotationProcessor|kapt)\s*[( ]", text)
        plugins = re.findall(r"""id\s*\(?\s*['"]([\w.\-]+)['"]""", text) + re.findall(r"""apply\s+plugin\s*:\s*['"]([\w.\-]+)['"]""", text)
        res.metrics.update({"gradle_dependency_declarations": len(deps), "gradle_plugins": sorted(set(plugins))[:40]})
        m = re.search(r"""mainClass(?:Name)?\s*(?:=|\.set\()\s*['"]([\w.]+)['"]""", text)
        if m:
            comps.add(ComponentRec(kind="entry_point", name=f"main class {m.group(1)}", line=text[: m.start()].count("\n") + 1, confidence="high"))
        if fname.startswith("settings.gradle"):
            inc = re.findall(r"""include\s*\(?\s*['"]([^'"]+)['"]""", text)
            res.metrics["included_projects"] = inc[:100]

    def _cmake(self, text, lines, task, fname, res, comps):
        res.method = "pattern"
        for i, ln in enumerate(lines, 1):
            m = re.match(r"\s*add_executable\s*\(\s*([\w\-.${}]+)", ln, re.I)
            if m:
                comps.add(ComponentRec(kind="entry_point", name=f"executable {m.group(1)}", line=i, confidence="high", detail="CMake add_executable"))
            m = re.match(r"\s*add_library\s*\(\s*([\w\-.${}]+)", ln, re.I)
            if m:
                res.metrics.setdefault("libraries", []).append(m.group(1))
        res.metrics["find_package"] = sorted(set(re.findall(r"(?i)find_package\s*\(\s*([\w\-]+)", text)))[:50]
        pm = re.search(r"(?i)\bproject\s*\(\s*([\w\-.]+)", text)
        if pm:
            res.metrics["cmake_project"] = pm.group(1)

    def _makefile(self, text, lines, task, fname, res, comps):
        res.method = "pattern"
        targets = []
        for i, ln in enumerate(lines, 1):
            m = re.match(r"^([A-Za-z0-9_.\-/%$(){}]+)\s*:(?!=)", ln)
            if m and not ln.startswith("\t"):
                targets.append(m.group(1))
        res.metrics["make_targets"] = targets[:100]

    def _dockerfile(self, text, lines, task, fname, res, comps):
        res.method = "pattern"
        stages = 0
        instr: dict[str, int] = {}
        joined = re.sub(r"\\\r?\n", " ", text)
        for raw in joined.splitlines():
            s = raw.strip()
            if not s or s.startswith("#"):
                continue
            word = s.split(None, 1)[0].upper()
            instr[word] = instr.get(word, 0) + 1
        for i, ln in enumerate(lines, 1):
            s = ln.strip()
            m = re.match(r"(?i)FROM\s+(?:--platform=\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?", s)
            if m:
                stages += 1
                image = m.group(1)
                base = image.split("@")[0]
                tagged = ":" in base.split("/")[-1]
                comps.add(ComponentRec(kind="container_image", name=image, line=i, confidence="high", detail=f"base image (stage {m.group(2) or stages})",
                                       metadata={"stage": m.group(2), "pinned_digest": "@sha256:" in image,
                                                 "latest_or_untagged": (not tagged) or base.endswith(":latest"), "scratch": image == "scratch"}))
                continue
            m = re.match(r"(?i)EXPOSE\s+(.+)", s)
            if m:
                res.metrics.setdefault("exposed_ports", []).extend(m.group(1).split())
                continue
            m = re.match(r"(?i)(ENTRYPOINT|CMD)\s+(.+)", s)
            if m:
                arg = m.group(2).strip()
                exe = ""
                if arg.startswith("["):
                    try:
                        parts = json.loads(arg)
                        exe = str(parts[0]) if parts else ""
                    except ValueError:
                        exe = arg.strip("[]\"' ").split()[0] if arg.strip("[]\"' ") else ""
                else:
                    exe = arg.split()[0]
                comps.add(ComponentRec(kind="entry_point", name=f"{m.group(1).upper()} {exe[:80]}", line=i, confidence="high", detail="container start command",
                                       metadata={"instruction": m.group(1).upper()}))
                continue
            m = re.match(r"(?i)(ENV|ARG)\s+([A-Za-z_][\w]*)", s)
            if m:
                comps.add(ComponentRec(kind="config_ref", name=m.group(2), line=i, confidence="high", detail=f"Dockerfile {m.group(1).upper()} (value not recorded)",
                                       metadata={"source": "Dockerfile"}))
        res.metrics.update({"instructions": instr, "stages": stages, "has_user": "USER" in instr, "has_healthcheck": "HEALTHCHECK" in instr})
        if stages == 0:
            res.partial = True
            res.notes.append("no FROM instruction found (not a valid Dockerfile?)")

    def _gomod(self, text, lines, task, fname, res, comps):
        res.method = "pattern"
        m = re.search(r"(?m)^module\s+(\S+)", text)
        if m:
            res.metrics["go_module"] = m.group(1)
        g = re.search(r"(?m)^go\s+(\S+)", text)
        if g:
            res.metrics["go_version"] = g.group(1)
        res.metrics["require_count"] = len(re.findall(r"(?m)^\s+[\w.\-/]+\s+v\S+", text)) + len(re.findall(r"(?m)^require\s+[\w.\-/]+\s+v", text))

    def _sln(self, text, lines, task, fname, res, comps):
        res.method = "pattern"
        projs = re.findall(r'(?m)^Project\("\{([^}]+)\}"\)\s*=\s*"([^"]+)",\s*"([^"]+)"', text)
        res.metrics["solution_projects"] = [{"name": p[1], "path": p[2].replace("\\", "/")} for p in projs if not p[2].endswith(p[1]) or "." in p[2]][:300]
        vs = re.search(r"(?m)^VisualStudioVersion\s*=\s*(\S+)", text)
        if vs:
            res.metrics["visual_studio_version"] = vs.group(1)
        if not projs and "Microsoft Visual Studio Solution File" not in text[:500]:
            res.partial = True
            res.notes.append("solution header not recognised")


__all__ = ["ConfigurationAnalyzer", "QualityRec", "SymbolRec"]
