"""File type and language detection by name/extension (content sniffing is in ``sniff.py``)."""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass

# extension -> (language, file_type)
EXTENSIONS: dict[str, tuple[str | None, str]] = {
    # --- source code
    ".py": ("Python", "source"),
    ".pyw": ("Python", "source"),
    ".pyi": ("Python", "source"),
    ".js": ("JavaScript", "source"),
    ".mjs": ("JavaScript", "source"),
    ".cjs": ("JavaScript", "source"),
    ".jsx": ("JavaScript", "source"),
    ".ts": ("TypeScript", "source"),
    ".mts": ("TypeScript", "source"),
    ".cts": ("TypeScript", "source"),
    ".tsx": ("TypeScript", "source"),
    ".vue": ("Vue", "source"),
    ".svelte": ("Svelte", "source"),
    ".cs": ("C#", "source"),
    ".csx": ("C#", "source"),
    ".vb": ("Visual Basic .NET", "source"),
    ".fs": ("F#", "source"),
    ".fsx": ("F#", "source"),
    ".java": ("Java", "source"),
    ".kt": ("Kotlin", "source"),
    ".kts": ("Kotlin", "source"),
    ".scala": ("Scala", "source"),
    ".groovy": ("Groovy", "source"),
    ".gvy": ("Groovy", "source"),
    ".php": ("PHP", "source"),
    ".phtml": ("PHP", "source"),
    ".php3": ("PHP", "source"),
    ".php4": ("PHP", "source"),
    ".php5": ("PHP", "source"),
    ".inc": ("PHP", "source"),
    ".c": ("C", "source"),
    ".h": ("C/C++ Header", "source"),
    ".cpp": ("C++", "source"),
    ".cc": ("C++", "source"),
    ".cxx": ("C++", "source"),
    ".c++": ("C++", "source"),
    ".hpp": ("C/C++ Header", "source"),
    ".hh": ("C/C++ Header", "source"),
    ".hxx": ("C/C++ Header", "source"),
    ".ino": ("C++", "source"),
    ".m": ("Objective-C", "source"),
    ".mm": ("Objective-C", "source"),
    ".swift": ("Swift", "source"),
    ".go": ("Go", "source"),
    ".rs": ("Rust", "source"),
    ".rb": ("Ruby", "source"),
    ".erb": ("Ruby", "markup"),
    ".pl": ("Perl", "source"),
    ".pm": ("Perl", "source"),
    ".lua": ("Lua", "source"),
    ".r": ("R", "source"),
    ".dart": ("Dart", "source"),
    ".ex": ("Elixir", "source"),
    ".exs": ("Elixir", "source"),
    ".erl": ("Erlang", "source"),
    ".hs": ("Haskell", "source"),
    ".clj": ("Clojure", "source"),
    ".jl": ("Julia", "source"),
    ".sol": ("Solidity", "source"),
    ".pas": ("Pascal", "source"),
    ".dpr": ("Pascal", "source"),
    ".asm": ("Assembly", "source"),
    ".s": ("Assembly", "source"),
    ".cob": ("COBOL", "source"),
    ".cbl": ("COBOL", "source"),
    ".f90": ("Fortran", "source"),
    ".f": ("Fortran", "source"),
    ".abap": ("ABAP", "source"),
    ".bas": ("Visual Basic", "source"),
    ".cls": ("Visual Basic", "source"),
    ".frm": ("Visual Basic", "source"),
    ".vbs": ("VBScript", "script"),
    ".sql": ("SQL", "database"),
    ".psql": ("SQL", "database"),
    ".pls": ("SQL", "database"),
    ".pks": ("SQL", "database"),
    ".pkb": ("SQL", "database"),
    ".ddl": ("SQL", "database"),
    ".dml": ("SQL", "database"),
    ".prc": ("SQL", "database"),
    ".fnc": ("SQL", "database"),
    ".trg": ("SQL", "database"),
    ".graphql": ("GraphQL", "source"),
    ".gql": ("GraphQL", "source"),
    ".proto": ("Protocol Buffers", "source"),
    # --- scripts
    ".sh": ("Shell", "script"),
    ".bash": ("Shell", "script"),
    ".zsh": ("Shell", "script"),
    ".ksh": ("Shell", "script"),
    ".ps1": ("PowerShell", "script"),
    ".psm1": ("PowerShell", "script"),
    ".psd1": ("PowerShell", "script"),
    ".bat": ("Batch", "script"),
    ".cmd": ("Batch", "script"),
    # --- web / markup
    ".html": ("HTML", "markup"),
    ".htm": ("HTML", "markup"),
    ".xhtml": ("HTML", "markup"),
    ".cshtml": ("Razor", "markup"),
    ".razor": ("Razor", "markup"),
    ".aspx": ("ASP.NET", "markup"),
    ".ascx": ("ASP.NET", "markup"),
    ".master": ("ASP.NET", "markup"),
    ".jsp": ("JSP", "markup"),
    ".jspx": ("JSP", "markup"),
    ".twig": ("Twig", "markup"),
    ".blade.php": ("PHP", "markup"),
    ".hbs": ("Handlebars", "markup"),
    ".ejs": ("EJS", "markup"),
    ".pug": ("Pug", "markup"),
    ".css": ("CSS", "style"),
    ".scss": ("SCSS", "style"),
    ".sass": ("Sass", "style"),
    ".less": ("Less", "style"),
    # --- configuration / data formats
    ".json": ("JSON", "config"),
    ".jsonc": ("JSON", "config"),
    ".json5": ("JSON", "config"),
    ".yaml": ("YAML", "config"),
    ".yml": ("YAML", "config"),
    ".xml": ("XML", "config"),
    ".xsd": ("XML", "config"),
    ".xsl": ("XML", "config"),
    ".xslt": ("XML", "config"),
    ".wsdl": ("XML", "config"),
    ".plist": ("XML", "config"),
    ".resx": ("XML", "config"),
    ".config": ("XML", "config"),
    ".csproj": ("MSBuild", "build"),
    ".vbproj": ("MSBuild", "build"),
    ".fsproj": ("MSBuild", "build"),
    ".vcxproj": ("MSBuild", "build"),
    ".props": ("MSBuild", "build"),
    ".targets": ("MSBuild", "build"),
    ".sln": ("Visual Studio Solution", "build"),
    ".toml": ("TOML", "config"),
    ".ini": ("INI", "config"),
    ".cfg": ("INI", "config"),
    ".conf": ("Config", "config"),
    ".properties": ("Properties", "config"),
    ".env": ("Dotenv", "config"),
    ".tf": ("Terraform", "infrastructure"),
    ".tfvars": ("Terraform", "infrastructure"),
    ".hcl": ("HCL", "infrastructure"),
    ".bicep": ("Bicep", "infrastructure"),
    ".gradle": ("Gradle", "build"),
    ".cmake": ("CMake", "build"),
    ".mk": ("Makefile", "build"),
    ".dockerfile": ("Dockerfile", "infrastructure"),
    ".xpp": ("X++", "source"),
    ".xpo": ("X++", "source"),
    ".rnrproj": ("D365 Metadata", "build"),
    ".rdl": ("XML", "config"),
    ".rdlc": ("XML", "config"),
    ".ipynb": ("Jupyter Notebook", "notebook"),
    # --- documentation / text
    ".md": ("Markdown", "documentation"),
    ".markdown": ("Markdown", "documentation"),
    ".rst": ("reStructuredText", "documentation"),
    ".adoc": ("AsciiDoc", "documentation"),
    ".txt": ("Text", "documentation"),
    ".rtf": (None, "documentation"),
    ".csv": ("CSV", "data"),
    ".tsv": ("CSV", "data"),
    ".log": ("Log", "data"),
    # --- binary families (metadata only)
    ".pdf": (None, "document"),
    ".doc": (None, "document"),
    ".docx": (None, "document"),
    ".xls": (None, "document"),
    ".xlsx": (None, "document"),
    ".ppt": (None, "document"),
    ".pptx": (None, "document"),
    ".png": (None, "image"),
    ".jpg": (None, "image"),
    ".jpeg": (None, "image"),
    ".gif": (None, "image"),
    ".bmp": (None, "image"),
    ".ico": (None, "image"),
    ".svg": ("SVG", "image"),
    ".webp": (None, "image"),
    ".tif": (None, "image"),
    ".tiff": (None, "image"),
    ".psd": (None, "image"),
    ".mp3": (None, "media"),
    ".wav": (None, "media"),
    ".mp4": (None, "media"),
    ".avi": (None, "media"),
    ".mov": (None, "media"),
    ".woff": (None, "font"),
    ".woff2": (None, "font"),
    ".ttf": (None, "font"),
    ".otf": (None, "font"),
    ".eot": (None, "font"),
    ".zip": (None, "archive"),
    ".7z": (None, "archive"),
    ".rar": (None, "archive"),
    ".tar": (None, "archive"),
    ".gz": (None, "archive"),
    ".tgz": (None, "archive"),
    ".bz2": (None, "archive"),
    ".xz": (None, "archive"),
    ".jar": (None, "binary"),
    ".war": (None, "binary"),
    ".ear": (None, "binary"),
    ".class": (None, "binary"),
    ".dll": (None, "binary"),
    ".exe": (None, "binary"),
    ".so": (None, "binary"),
    ".dylib": (None, "binary"),
    ".o": (None, "binary"),
    ".obj": (None, "binary"),
    ".lib": (None, "binary"),
    ".a": (None, "binary"),
    ".pdb": (None, "binary"),
    ".pyc": (None, "binary"),
    ".pyo": (None, "binary"),
    ".nupkg": (None, "binary"),
    ".whl": (None, "binary"),
    ".apk": (None, "binary"),
    ".msi": (None, "binary"),
    ".bin": (None, "binary"),
    ".dat": (None, "data"),
    ".db": (None, "database"),
    ".sqlite": (None, "database"),
    ".sqlite3": (None, "database"),
    ".mdb": (None, "database"),
    ".accdb": (None, "database"),
    ".bak": (None, "database"),
    ".mdf": (None, "database"),
    ".ldf": (None, "database"),
    ".dmp": (None, "database"),
    ".fmb": (None, "binary"),
    ".pem": ("PEM", "credential"),
    ".key": ("PEM", "credential"),
    ".crt": ("PEM", "credential"),
    ".cer": ("PEM", "credential"),
    ".pfx": (None, "credential"),
    ".p12": (None, "credential"),
    ".jks": (None, "credential"),
    ".keystore": (None, "credential"),
    ".kdbx": (None, "credential"),
    ".ppk": ("PEM", "credential"),
    ".pub": ("PEM", "credential"),
}

SPECIAL_FILENAMES: dict[str, tuple[str | None, str]] = {
    "dockerfile": ("Dockerfile", "infrastructure"),
    "containerfile": ("Dockerfile", "infrastructure"),
    "makefile": ("Makefile", "build"),
    "gnumakefile": ("Makefile", "build"),
    "cmakelists.txt": ("CMake", "build"),
    "jenkinsfile": ("Groovy", "build"),
    "vagrantfile": ("Ruby", "infrastructure"),
    "gemfile": ("Ruby", "build"),
    "rakefile": ("Ruby", "build"),
    "podfile": ("Ruby", "build"),
    "procfile": ("Config", "config"),
    "pipfile": ("TOML", "build"),
    "go.mod": ("Go Module", "build"),
    "go.sum": ("Go Module", "lockfile"),
    "go.work": ("Go Module", "build"),
    ".env": ("Dotenv", "config"),
    ".gitignore": ("Config", "config"),
    ".gitattributes": ("Config", "config"),
    ".gitmodules": ("Config", "config"),
    ".dockerignore": ("Config", "config"),
    ".editorconfig": ("INI", "config"),
    ".npmrc": ("INI", "config"),
    ".yarnrc": ("Config", "config"),
    ".htaccess": ("Config", "config"),
    ".babelrc": ("JSON", "config"),
    ".eslintrc": ("JSON", "config"),
    ".prettierrc": ("JSON", "config"),
    "license": ("Text", "documentation"),
    "licence": ("Text", "documentation"),
    "copying": ("Text", "documentation"),
    "readme": ("Text", "documentation"),
    "changelog": ("Text", "documentation"),
    "authors": ("Text", "documentation"),
    "notice": ("Text", "documentation"),
    "id_rsa": ("PEM", "credential"),
    "id_dsa": ("PEM", "credential"),
    "id_ecdsa": ("PEM", "credential"),
    "id_ed25519": ("PEM", "credential"),
    "package-lock.json": ("JSON", "lockfile"),
    "yarn.lock": ("YAML", "lockfile"),
    "pnpm-lock.yaml": ("YAML", "lockfile"),
    "composer.lock": ("JSON", "lockfile"),
    "cargo.lock": ("TOML", "lockfile"),
    "poetry.lock": ("TOML", "lockfile"),
    "pipfile.lock": ("JSON", "lockfile"),
    "gemfile.lock": ("Text", "lockfile"),
    "packages.lock.json": ("JSON", "lockfile"),
    "uv.lock": ("TOML", "lockfile"),
    "mix.lock": ("Elixir", "lockfile"),
}

# Languages whose content CIA analyses (parser-based or pattern-based, see analyzers/registry.py).
ANALYZABLE_LANGUAGES = {
    "X++",
    "D365 Metadata",
    "Python",
    "JavaScript",
    "TypeScript",
    "Vue",
    "Svelte",
    "C#",
    "Visual Basic .NET",
    "F#",
    "Java",
    "Kotlin",
    "Scala",
    "Groovy",
    "PHP",
    "C",
    "C++",
    "C/C++ Header",
    "Objective-C",
    "Swift",
    "Go",
    "Rust",
    "Ruby",
    "Perl",
    "Lua",
    "R",
    "Dart",
    "Elixir",
    "Erlang",
    "Haskell",
    "Clojure",
    "Julia",
    "Solidity",
    "Pascal",
    "COBOL",
    "Fortran",
    "ABAP",
    "Visual Basic",
    "VBScript",
    "SQL",
    "GraphQL",
    "Protocol Buffers",
    "Shell",
    "PowerShell",
    "Batch",
    "HTML",
    "Razor",
    "ASP.NET",
    "JSP",
    "Twig",
    "Handlebars",
    "EJS",
    "Pug",
    "CSS",
    "SCSS",
    "Sass",
    "Less",
    "JSON",
    "YAML",
    "XML",
    "MSBuild",
    "Visual Studio Solution",
    "TOML",
    "INI",
    "Config",
    "Properties",
    "Dotenv",
    "Terraform",
    "HCL",
    "Bicep",
    "Gradle",
    "CMake",
    "Makefile",
    "Dockerfile",
    "Jupyter Notebook",
    "Markdown",
    "reStructuredText",
    "AsciiDoc",
    "Text",
    "CSV",
    "Log",
    "PEM",
    "SVG",
    "Go Module",
    "Assembly",
}

SOURCE_LANGUAGES = {
    lang
    for lang in ANALYZABLE_LANGUAGES
    if lang
    not in {
        "JSON",
        "YAML",
        "XML",
        "MSBuild",
        "Visual Studio Solution",
        "TOML",
        "INI",
        "Config",
        "Properties",
        "Dotenv",
        "Markdown",
        "reStructuredText",
        "AsciiDoc",
        "Text",
        "CSV",
        "Log",
        "PEM",
        "SVG",
        "Go Module",
        "CMake",
        "Makefile",
        "Gradle",
        "HTML",
        "CSS",
        "SCSS",
        "Sass",
        "Less",
        "Jupyter Notebook",
        "D365 Metadata",
    }
}

# Microsoft Dynamics 365 Finance & Operations metadata folders. Element XML files in folders that can
# contain X++ source are classified as "X++"; the others as "D365 Metadata". Both are routed to the
# D365 analyzer (cia.d365). Unknown Ax* folders are still recognised as D365 metadata.
D365_CODE_FOLDERS = {
    "axclass", "axtable", "axform", "axdataentityview", "axview", "axmap", "axquery", "axreport",
    "axcompositedataentityview", "axaggregatedataentity", "axtablecollection",
}
_AX_FOLDER_RE = re.compile(r"^Ax[A-Z][A-Za-z0-9]+$")


def d365_folder(rel_path: str) -> str | None:
    """Return the Ax* metadata folder name if the file is a D365 F&O metadata element XML."""
    parts = rel_path.split("/")
    if len(parts) < 2 or not parts[-1].lower().endswith(".xml"):
        return None
    parent = parts[-2]
    if _AX_FOLDER_RE.match(parent):
        return parent
    if parent == "Descriptor":
        return "Descriptor"
    return None

_TEST_DIR_RE = re.compile(r"(^|/)(tests?|__tests__|specs?|testing|unittests?|integrationtests?|e2e|cypress)(/|$)", re.I)
_TEST_FILE_RES = [
    re.compile(r"^test_.*\.py$", re.I),
    re.compile(r".*_test\.(py|go|rb|exs?)$", re.I),
    re.compile(r".*\.(test|spec)\.(js|jsx|ts|tsx|mjs|cjs)$", re.I),
    re.compile(r".*(Tests?|Spec|IT)\.(cs|java|kt|scala|vb)$"),
    re.compile(r".*Test\.php$"),
    re.compile(r".*_spec\.rb$", re.I),
    re.compile(r"^conftest\.py$", re.I),
]


@dataclass(frozen=True)
class TypeInfo:
    language: str | None
    file_type: str
    extension: str


def split_ext(filename: str) -> str:
    low = filename.lower()
    if low.endswith(".blade.php"):
        return ".blade.php"
    if low.startswith(".") and low.count(".") == 1:
        return ""  # dotfile such as .env, .gitignore
    dot = low.rfind(".")
    if dot <= 0:
        return ""
    return low[dot:]


def detect_type(rel_path: str) -> TypeInfo:
    filename = rel_path.rsplit("/", 1)[-1]
    low = filename.lower()
    ext = split_ext(filename)
    if low in SPECIAL_FILENAMES:
        lang, ftype = SPECIAL_FILENAMES[low]
        return TypeInfo(lang, ftype, ext)
    if low.startswith(".env.") or low.endswith(".env"):
        return TypeInfo("Dotenv", "config", ext)
    if low.startswith("dockerfile") or low.endswith(".dockerfile"):
        return TypeInfo("Dockerfile", "infrastructure", ext)
    if low.startswith(("docker-compose", "compose.")) and ext in (".yml", ".yaml"):
        return TypeInfo("YAML", "infrastructure", ext)
    if low.startswith(("readme", "license", "licence", "changelog")) and ext in ("", ".txt"):
        return TypeInfo("Text", "documentation", ext)
    ax = d365_folder(rel_path)
    if ax is not None:
        if ax.lower() in D365_CODE_FOLDERS:
            return TypeInfo("X++", "source", ext)
        return TypeInfo("D365 Metadata", "config", ext)
    if low.endswith(".label.txt"):
        return TypeInfo("Text", "documentation", ext)
    if ext in EXTENSIONS:
        lang, ftype = EXTENSIONS[ext]
        if ext == ".h":
            lang = "C/C++ Header"
        return TypeInfo(lang, ftype, ext)
    return TypeInfo(None, "unknown", ext)


def is_test_path(rel_path: str) -> bool:
    filename = rel_path.rsplit("/", 1)[-1]
    if any(r.match(filename) for r in _TEST_FILE_RES):
        return True
    directory = rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""
    return bool(_TEST_DIR_RE.search(directory))


def matches_any(filename: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(filename, p) or fnmatch.fnmatchcase(filename.lower(), p.lower()) for p in patterns)
