"""Language -> analyzer mapping. Modules are imported lazily; a missing or broken analyzer module
falls back to the generic analyzer (and the file is then marked as partially analysed)."""

from __future__ import annotations

import importlib
from functools import lru_cache

from cia.analyzers.base import LanguageAnalyzer

_JS = ("cia.analyzers.javascript", "JavaScriptAnalyzer")
_JAVA = ("cia.analyzers.java", "JavaAnalyzer")
_CPP = ("cia.analyzers.cpp", "CppAnalyzer")
_CFG = ("cia.analyzers.configuration", "ConfigurationAnalyzer")
_MARKUP = ("cia.analyzers.markup", "MarkupAnalyzer")
_SHELL = ("cia.analyzers.shell", "ShellAnalyzer")
GENERIC = ("cia.analyzers.generic", "GenericAnalyzer")

ANALYZER_MODULES: dict[str, tuple[str, str]] = {
    "X++": ("cia.d365.xpp_analyzer", "XppAnalyzer"),
    "D365 Metadata": ("cia.d365.xpp_analyzer", "XppAnalyzer"),
    "Python": ("cia.analyzers.python", "PythonAnalyzer"),
    "Jupyter Notebook": ("cia.analyzers.python", "NotebookAnalyzer"),
    "JavaScript": _JS,
    "TypeScript": _JS,
    "Vue": _JS,
    "Svelte": _JS,
    "C#": ("cia.analyzers.csharp", "CSharpAnalyzer"),
    "Java": _JAVA,
    "Kotlin": _JAVA,
    "Scala": _JAVA,
    "Groovy": _JAVA,
    "PHP": ("cia.analyzers.php", "PhpAnalyzer"),
    "C": _CPP,
    "C++": _CPP,
    "C/C++ Header": _CPP,
    "Objective-C": _CPP,
    "SQL": ("cia.analyzers.sql", "SqlAnalyzer"),
    "JSON": _CFG,
    "YAML": _CFG,
    "XML": _CFG,
    "MSBuild": _CFG,
    "Visual Studio Solution": _CFG,
    "TOML": _CFG,
    "INI": _CFG,
    "Config": _CFG,
    "Properties": _CFG,
    "Dotenv": _CFG,
    "Terraform": _CFG,
    "HCL": _CFG,
    "Bicep": _CFG,
    "Gradle": _CFG,
    "CMake": _CFG,
    "Makefile": _CFG,
    "Dockerfile": _CFG,
    "Go Module": _CFG,
    "HTML": _MARKUP,
    "Razor": _MARKUP,
    "ASP.NET": _MARKUP,
    "JSP": _MARKUP,
    "Twig": _MARKUP,
    "Handlebars": _MARKUP,
    "EJS": _MARKUP,
    "Pug": _MARKUP,
    "CSS": _MARKUP,
    "SCSS": _MARKUP,
    "Sass": _MARKUP,
    "Less": _MARKUP,
    "SVG": _MARKUP,
    "Shell": _SHELL,
    "PowerShell": _SHELL,
    "Batch": _SHELL,
    "VBScript": _SHELL,
}


@lru_cache(maxsize=None)
def _load(module: str, cls: str) -> LanguageAnalyzer | None:
    try:
        mod = importlib.import_module(module)
        return getattr(mod, cls)()
    except (ImportError, AttributeError):
        return None


def get_analyzer(language: str | None) -> tuple[LanguageAnalyzer, bool]:
    """Return (analyzer, is_fallback). ``is_fallback`` is True when the dedicated analyzer is unavailable."""
    spec = ANALYZER_MODULES.get(language or "", GENERIC)
    an = _load(*spec)
    if an is not None:
        return an, False
    generic = _load(*GENERIC)
    if generic is None:  # pragma: no cover - generic analyzer always ships
        raise RuntimeError("generic analyzer missing")
    return generic, spec != GENERIC


def analyzer_inventory() -> list[dict[str, str]]:
    """Which analyzer handles which language, and how (for reports and documentation)."""
    out = []
    for lang, spec in sorted(ANALYZER_MODULES.items()):
        an = _load(*spec)
        out.append({"language": lang, "analyzer": getattr(an, "name", spec[1]) if an else "unavailable",
                    "version": getattr(an, "version", "-") if an else "-",
                    "method": getattr(an, "method_by_language", {}).get(lang, getattr(an, "default_method", "pattern")) if an else "-"})
    return out
