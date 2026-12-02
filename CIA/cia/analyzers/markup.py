"""HTML / Razor / ASP.NET / JSP / template / CSS-family / SVG analyzer (pattern-based)."""

from __future__ import annotations

import re
from typing import Any

from cia.analyzers.base import ComponentRec, FileTask, ImportRec, LanguageAnalyzer, LanguageResult, QualityRec
from cia.analyzers.common import ComponentCollector, LineIndex, cap_long_lines, count_todos, url_hosts

FORM_RE = re.compile(r"""(?is)<form\b([^>]*)>""")
SCRIPT_SRC_RE = re.compile(r"""(?is)<script\b[^>]*\bsrc\s*=\s*["']([^"']+)["'][^>]*>""")
SCRIPT_INLINE_RE = re.compile(r"""(?is)<script\b(?![^>]*\bsrc\s*=)[^>]*>(.*?)</script\s*>""")
LINK_RE = re.compile(r"""(?is)<link\b[^>]*\bhref\s*=\s*["']([^"']+)["'][^>]*>""")
IFRAME_RE = re.compile(r"""(?is)<iframe\b[^>]*\bsrc\s*=\s*["']([^"']+)["']""")
ATTR_RE = re.compile(r"""(?is)\b(action|method)\s*=\s*["']([^"']*)["']""")
INLINE_HANDLER_RE = re.compile(r"""(?i)\son(?:click|load|change|submit|error|mouseover|focus|blur|keyup|keydown|input)\s*=""")
CSS_RULE_RE = re.compile(r"([^{}@;]+)\{")
CSS_IMPORT_RE = re.compile(r"""@import\s+(?:url\()?\s*["']?([^"')\s;]+)""")
RAZOR_RE = re.compile(r"(?m)^\s*@(model|using|inject|page|inherits)\s+(\S+)")
JSP_RE = re.compile(r"""<%@\s*(page|include|taglib)\b([^%]*)%>""")


class MarkupAnalyzer(LanguageAnalyzer):
    name = "markup-pattern"
    version = "1.0"
    languages = {"HTML", "Razor", "ASP.NET", "JSP", "Twig", "Handlebars", "EJS", "Pug", "CSS", "SCSS", "Sass", "Less", "SVG"}
    default_method = "pattern"

    def analyze(self, text: str, task: FileTask, settings: Any) -> LanguageResult:
        res = LanguageResult(method="pattern")
        lang = task.language or "HTML"
        max_len = getattr(getattr(settings, "analysis", None), "max_line_length_for_patterns", 4000)
        src = cap_long_lines(text, max_len)
        li = LineIndex(src)
        comps = ComponentCollector()
        if lang in ("CSS", "SCSS", "Sass", "Less"):
            body = re.sub(r"/\*.*?(?:\*/|\Z)", lambda m: re.sub(r"[^\n]", " ", m.group(0)), src, flags=re.S)
            rules = CSS_RULE_RE.findall(body)
            selectors = sum(len([s for s in r.split(",") if s.strip()]) for r in rules)
            res.metrics.update({"css_rules": len(rules), "css_selectors": selectors,
                                "important_count": body.count("!important"), "media_queries": len(re.findall(r"@media\b", body))})
            for m in CSS_IMPORT_RE.finditer(body):
                res.imports.append(ImportRec(module=m.group(1), line=li.line(m.start()), kind="import", is_relative=not m.group(1).startswith("http")))
            for host, off in url_hosts(body)[:50]:
                comps.add(ComponentRec(kind="integration", name=host, line=li.line(off), confidence="low", detail="external asset (CSS)", metadata={"evidence": "url_literal"}))
            res.components = comps.items
            res.metrics["todo_count"] = count_todos(text)
            return res
        if lang == "SVG":
            res.metrics["has_script"] = bool(re.search(r"(?i)<script\b", src))
            res.metrics["external_refs"] = len(url_hosts(src))
            res.metrics["todo_count"] = 0
            return res
        forms = 0
        for m in FORM_RE.finditer(src):
            forms += 1
            attrs = {k.lower(): v for k, v in ATTR_RE.findall(m.group(1))}
            action = attrs.get("action", "")
            method = (attrs.get("method") or "GET").upper()
            comps.add(ComponentRec(kind="ui_view", name=f"form {method} {action or '(same page)'}"[:200], line=li.line(m.start()), confidence="high",
                                   detail="HTML form", metadata={"method": method, "action": action, "csrf_token_present": bool(re.search(r"(?i)csrf|__RequestVerificationToken|antiforgery", src[m.start(): m.start() + 4000]))}))
            for host, _ in url_hosts(action):
                comps.add(ComponentRec(kind="integration", name=host, line=li.line(m.start()), confidence="high", detail="form posts to external host",
                                       metadata={"protocol": "HTTP"}))
        for rx, what in ((SCRIPT_SRC_RE, "script"), (LINK_RE, "stylesheet/link"), (IFRAME_RE, "iframe")):
            for m in rx.finditer(src):
                url = m.group(1)
                res.imports.append(ImportRec(module=url[:300], line=li.line(m.start()), kind=what, is_relative=not url.startswith(("http://", "https://", "//"))))
                hosts = url_hosts(url if not url.startswith("//") else "https:" + url)
                for host, _ in hosts:
                    integrity = "integrity=" in m.group(0).lower()
                    comps.add(ComponentRec(kind="integration", name=host, line=li.line(m.start()), confidence="high", detail=f"external {what}",
                                           metadata={"asset": what, "subresource_integrity": integrity}))
        inline_scripts = SCRIPT_INLINE_RE.findall(src)
        res.metrics.update({"forms": forms, "inline_scripts": len(inline_scripts), "inline_script_chars": sum(len(s) for s in inline_scripts),
                            "inline_event_handlers": len(INLINE_HANDLER_RE.findall(src)), "external_scripts": len(SCRIPT_SRC_RE.findall(src))})
        if lang == "Razor":
            for m in RAZOR_RE.finditer(src):
                if m.group(1) == "page":
                    comps.add(ComponentRec(kind="endpoint", name=f"PAGE {m.group(2)}", line=li.line(m.start()), confidence="medium",
                                           detail="Razor page route", metadata={"method": "ANY", "path": m.group(2).strip('"'), "framework": "Razor Pages"}))
                elif m.group(1) in ("using", "inject"):
                    res.imports.append(ImportRec(module=m.group(2), line=li.line(m.start()), kind=m.group(1)))
        if lang == "JSP":
            for m in JSP_RE.finditer(src):
                im = re.search(r"""import\s*=\s*["']([^"']+)""", m.group(2))
                if im:
                    for mod in im.group(1).split(","):
                        res.imports.append(ImportRec(module=mod.strip(), line=li.line(m.start()), kind="jsp-import"))
            res.metrics["scriptlets"] = len(re.findall(r"<%(?![@=-])", src))
        title = re.search(r"(?is)<title>(.*?)</title>", src)
        if title or forms or lang in ("Razor", "ASP.NET", "JSP"):
            comps.add(ComponentRec(kind="ui_view", name=(title.group(1).strip()[:120] if title else task.filename), line=li.line(title.start()) if title else 1,
                                   confidence="medium", detail=f"{lang} view"))
        if res.metrics["inline_event_handlers"] > 20:
            res.quality.append(QualityRec(rule_id="HTML-INLINE-HANDLERS", category="maintainability", severity="low",
                                          message=f"{res.metrics['inline_event_handlers']} inline event handlers (mixing markup and behaviour)",
                                          metric_name="inline_event_handlers", metric_value=res.metrics["inline_event_handlers"], threshold=20, basis="heuristic"))
        res.components = comps.items
        res.metrics["todo_count"] = count_todos(text)
        return res
