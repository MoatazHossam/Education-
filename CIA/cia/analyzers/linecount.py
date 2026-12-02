"""Code / comment / blank line classification for common comment syntaxes (approximate for
languages where comment markers can appear inside strings; documented as such)."""

from __future__ import annotations

HASH = {"Python", "Ruby", "Perl", "Shell", "PowerShell", "R", "YAML", "TOML", "Dockerfile", "Makefile", "CMake",
        "Terraform", "HCL", "Dotenv", "Properties", "INI", "Config", "Elixir", "Julia", "Go Module"}
SLASH = {"JavaScript", "TypeScript", "Vue", "Svelte", "C#", "Java", "Kotlin", "Scala", "Groovy", "Gradle", "PHP", "C",
         "C++", "C/C++ Header", "Objective-C", "Swift", "Go", "Rust", "Dart", "Solidity", "CSS", "SCSS", "Less",
         "Protocol Buffers", "Bicep", "F#", "JSON"}
DASH = {"SQL", "Haskell", "Lua"}
XMLISH = {"HTML", "XML", "MSBuild", "Razor", "ASP.NET", "JSP", "SVG", "Markdown"}
BATCH = {"Batch"}
VB = {"Visual Basic", "Visual Basic .NET", "VBScript"}


def count_lines(text: str, language: str | None) -> tuple[int, int, int, int]:
    """Return (total, code, comment, blank)."""
    lines = text.splitlines()
    total = len(lines)
    code = comment = blank = 0
    in_block = False
    block_end = "*/"
    for raw in lines:
        s = raw.strip()
        if not s:
            blank += 1
            continue
        if in_block:
            comment += 1
            if block_end in s:
                in_block = False
            continue
        if language in SLASH or language in DASH or language in XMLISH or language == "Python":
            if language in XMLISH and s.startswith("<!--"):
                comment += 1
                in_block, block_end = ("-->" not in s), "-->"
                continue
            if language == "Python" and (s.startswith('"""') or s.startswith("'''")):
                q = s[:3]
                if s.count(q) == 1:
                    in_block, block_end = True, q
                comment += 1
                continue
            if s.startswith("/*") and language not in XMLISH:
                comment += 1
                in_block, block_end = ("*/" not in s[2:]), "*/"
                continue
        if language in HASH and s.startswith("#") and not s.startswith("#!"):
            comment += 1
        elif language in SLASH and s.startswith("//"):
            comment += 1
        elif language in DASH and s.startswith("--"):
            comment += 1
        elif language in BATCH and (s.lower().startswith("rem ") or s.startswith("::")):
            comment += 1
        elif language in VB and (s.startswith("'") or s.lower().startswith("rem ")):
            comment += 1
        elif language == "PowerShell" and s.startswith("<#"):
            comment += 1
            in_block, block_end = ("#>" not in s), "#>"
        else:
            code += 1
    return total, code, comment, blank
