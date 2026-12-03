"""Shell / PowerShell / Batch / VBScript analyzer (pattern-based; scripts are never executed)."""

from __future__ import annotations

import re
from typing import Any

from cia.analyzers.base import ComponentRec, FileTask, ImportRec, LanguageAnalyzer, LanguageResult, SymbolRec
from cia.analyzers.common import ComponentCollector, LineIndex, cap_long_lines, count_todos, decisions, strip_source, url_hosts

TOOLS = {
    "curl": ("integration", "HTTP (curl)"), "wget": ("integration", "HTTP (wget)"), "invoke-webrequest": ("integration", "HTTP (Invoke-WebRequest)"),
    "invoke-restmethod": ("integration", "HTTP (Invoke-RestMethod)"), "iwr": ("integration", "HTTP (Invoke-WebRequest)"), "irm": ("integration", "HTTP (Invoke-RestMethod)"),
    "ssh": ("integration", "SSH"), "scp": ("integration", "SCP"), "sftp": ("integration", "SFTP"), "rsync": ("integration", "rsync"), "ftp": ("integration", "FTP"),
    "psql": ("db_access", "PostgreSQL (psql)"), "mysql": ("db_access", "MySQL client"), "sqlcmd": ("db_access", "SQL Server (sqlcmd)"), "sqlplus": ("db_access", "Oracle (sqlplus)"),
    "mongo": ("db_access", "MongoDB shell"), "mongosh": ("db_access", "MongoDB shell"), "redis-cli": ("cache", "Redis CLI"), "invoke-sqlcmd": ("db_access", "SQL Server (Invoke-Sqlcmd)"),
    "pg_dump": ("db_access", "PostgreSQL dump"), "mysqldump": ("db_access", "MySQL dump"), "docker": ("iac_resource", "Docker CLI"),
    "docker-compose": ("iac_resource", "Docker Compose CLI"), "kubectl": ("iac_resource", "Kubernetes CLI"), "helm": ("iac_resource", "Helm CLI"),
    "terraform": ("iac_resource", "Terraform CLI"), "az": ("integration", "Azure CLI"), "aws": ("integration", "AWS CLI"), "gcloud": ("integration", "Google Cloud CLI"),
    "crontab": ("background_job", "crontab"), "schtasks": ("background_job", "Windows scheduled task"), "register-scheduledtask": ("background_job", "Windows scheduled task"),
    "sendmail": ("integration", "SMTP (sendmail)"), "send-mailmessage": ("integration", "SMTP (Send-MailMessage)"),
}
CMD_RE = re.compile(r"(?im)(?:^[ \t]*|[;&|`(][ \t]*|\bthen[ \t]+|\bdo[ \t]+|=[ \t]*\$\(|\$\([ \t]*)(?:@?sudo[ \t]+|&[ \t]*)?([A-Za-z][\w\-]*)\b")
SH_FUNC_RE = re.compile(r"(?m)^\s*(?:function\s+([A-Za-z_][\w\-]*)\s*(?:\(\s*\))?|([A-Za-z_][\w\-]*)\s*\(\s*\))\s*\{")
PS_FUNC_RE = re.compile(r"(?im)^\s*(?:function|filter|workflow)\s+([\w\-]+)")
BAT_LABEL_RE = re.compile(r"(?m)^\s*:([A-Za-z_][\w\-]*)\s*$")
VBS_FUNC_RE = re.compile(r"(?im)^\s*(?:public\s+|private\s+)?(sub|function)\s+(\w+)")
SOURCE_RE = re.compile(r"""(?m)^\s*(?:source|\.)\s+["']?([^\s"';]+)""")
PS_IMPORT_RE = re.compile(r"(?im)^\s*(?:Import-Module|using\s+module)\s+([\w.\-\\/]+)|^\s*\.\s+([\w.\-\\/$]+\.ps1)")
CALL_RE = re.compile(r"(?im)^\s*call\s+([^\s]+\.(?:bat|cmd))")


class ShellAnalyzer(LanguageAnalyzer):
    name = "script-pattern"
    version = "1.0"
    languages = {"Shell", "PowerShell", "Batch", "VBScript"}
    default_method = "pattern"

    def analyze(self, text: str, task: FileTask, settings: Any) -> LanguageResult:
        res = LanguageResult(method="pattern")
        lang = task.language or "Shell"
        max_len = getattr(getattr(settings, "analysis", None), "max_line_length_for_patterns", 4000)
        src = cap_long_lines(text, max_len)
        family = {"Shell": "hash", "PowerShell": "ps", "Batch": "batch", "VBScript": "none"}.get(lang, "hash")
        code_str, code_nostr = strip_source(src, family)
        if lang == "VBScript":
            code_nostr = re.sub(r"(?im)'[^\n]*|^\s*rem\b[^\n]*", lambda m: " " * len(m.group(0)), code_nostr)
        li = LineIndex(src)
        comps = ComponentCollector()
        if lang == "Shell":
            for m in SH_FUNC_RE.finditer(code_nostr):
                name = m.group(1) or m.group(2)
                res.symbols.append(SymbolRec(kind="function", name=name, line_start=li.line(m.start()), qualified_name=name))
            for m in SOURCE_RE.finditer(code_str):
                res.imports.append(ImportRec(module=m.group(1), line=li.line(m.start()), kind="source", is_relative=not m.group(1).startswith("/")))
        elif lang == "PowerShell":
            for m in PS_FUNC_RE.finditer(code_nostr):
                res.symbols.append(SymbolRec(kind="function", name=m.group(1), line_start=li.line(m.start()), qualified_name=m.group(1)))
            for m in PS_IMPORT_RE.finditer(code_str):
                res.imports.append(ImportRec(module=m.group(1) or m.group(2), line=li.line(m.start()), kind="import-module"))
        elif lang == "Batch":
            for m in BAT_LABEL_RE.finditer(code_nostr):
                if m.group(1).lower() != "eof":
                    res.symbols.append(SymbolRec(kind="function", name=m.group(1), line_start=li.line(m.start()), qualified_name=m.group(1),
                                                 metadata={"batch_label": True}))
            for m in CALL_RE.finditer(code_str):
                res.imports.append(ImportRec(module=m.group(1), line=li.line(m.start()), kind="call"))
        else:
            for m in VBS_FUNC_RE.finditer(code_nostr):
                res.symbols.append(SymbolRec(kind="function", name=m.group(2), line_start=li.line(m.start()), qualified_name=m.group(2),
                                             metadata={"vb_kind": m.group(1).lower()}))
        used: dict[str, int] = {}
        for m in CMD_RE.finditer(code_nostr):
            cmd = m.group(1).lower()
            if cmd in TOOLS:
                used[cmd] = used.get(cmd, 0) + 1
                kind, label = TOOLS[cmd]
                comps.add(ComponentRec(kind=kind, name=label, line=li.line(m.start(1)), confidence="medium", detail=f"command '{cmd}'",
                                       metadata={"command": cmd}))
        res.metrics["commands_of_interest"] = used
        for host, off in url_hosts(code_str)[:100]:
            comps.add(ComponentRec(kind="integration", name=host, line=li.line(off), confidence="medium", detail="URL in script", metadata={"protocol": "HTTP"}))
        first = src.split("\n", 1)[0]
        if first.startswith("#!"):
            comps.add(ComponentRec(kind="entry_point", name=f"script ({first[2:].strip()[:60]})", line=1, confidence="high"))
        elif lang in ("Batch", "PowerShell") and task.filename.lower().startswith(("run", "start", "install", "deploy", "build", "setup")):
            comps.add(ComponentRec(kind="entry_point", name=f"script {task.filename}", line=1, confidence="medium"))
        fam = "shell" if lang in ("Shell", "Batch") else "c"
        res.metrics["decision_points"] = decisions(code_nostr, fam)
        res.metrics["set_e"] = bool(re.search(r"(?m)^\s*set\s+-[a-z]*e", code_nostr)) if lang == "Shell" else None
        res.metrics["error_action_stop"] = bool(re.search(r"(?i)\$ErrorActionPreference\s*=\s*['\"]Stop", code_str)) if lang == "PowerShell" else None
        res.components = comps.items
        res.metrics["todo_count"] = count_todos(text)
        res.metrics["function_count"] = len(res.symbols)
        return res
