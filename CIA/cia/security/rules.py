"""Language-aware security pattern rules (injection, deserialisation, crypto, TLS, debug, containers ...).

These are *static pattern* rules: they flag code shapes associated with vulnerabilities. They do not
perform data-flow (taint) analysis, so most results are "potential vulnerabilities" or "heuristic
warnings". ``confirmed_issue`` is used only where the matched text itself is the problem (for example
``DEBUG = True`` literally set in a Django settings module).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from cia.core.constants import Confidence, Severity, Verification

PY = frozenset({"Python", "Jupyter Notebook"})
JS = frozenset({"JavaScript", "TypeScript", "Vue", "Svelte", "EJS", "Handlebars", "HTML"})
CS = frozenset({"C#", "Razor", "Visual Basic .NET", "ASP.NET"})
JAVA = frozenset({"Java", "Kotlin", "Scala", "Groovy", "JSP"})
PHP = frozenset({"PHP", "Twig"})
RUBY = frozenset({"Ruby"})
GO = frozenset({"Go"})
KOTLIN = frozenset({"Kotlin"})  # subset of JAVA, named for Kotlin-only idioms (string templates)
RUST = frozenset({"Rust"})
C_CPP = frozenset({"C", "C++"})
SWIFT = frozenset({"Swift"})
SCALA = frozenset({"Scala"})  # subset of JAVA, named for Scala-only idioms (s"..." interpolation)
DART = frozenset({"Dart"})
PERL = frozenset({"Perl"})
ELIXIR = frozenset({"Elixir"})
HASKELL = frozenset({"Haskell"})
LUA = frozenset({"Lua"})
POWERSHELL = frozenset({"PowerShell"})
GROOVY = frozenset({"Groovy"})  # subset of JAVA, named for Groovy-only idioms (GString ${} + .execute())
CODE = (PY | JS | CS | JAVA | PHP | RUBY | GO | RUST | SWIFT | DART | ELIXIR | HASKELL | LUA
        | frozenset({"C", "C++", "Shell", "PowerShell", "Perl"}))
CONFIG = frozenset({"JSON", "YAML", "XML", "Properties", "Dotenv", "INI", "Config", "TOML", "MSBuild"})
DOCKERFILE = frozenset({"Dockerfile"})
YAML = frozenset({"YAML"})
XMLISH = frozenset({"XML", "Config", "MSBuild"})


@dataclass(frozen=True)
class PatternRule:
    rule_id: str
    title: str
    category: str
    finding_class: str
    severity: str
    confidence: str
    verification: str
    cwe: str | None
    regex: re.Pattern[str]
    languages: frozenset[str] | None = None  # None = every language
    keywords: tuple[str, ...] = ()  # lowercase pre-filter: at least one must occur in the line
    filename: re.Pattern[str] | None = None  # rule applies only to matching file names (lowercase rel path)
    negative: re.Pattern[str] | None = None  # line-level exclusion
    file_negative: re.Pattern[str] | None = None  # whole-file exclusion (e.g. a guard exists elsewhere)
    description: str = ""
    remediation: str = ""
    tags: tuple[str, ...] = field(default_factory=tuple)


def _r(p: str, flags: int = 0) -> re.Pattern[str]:
    return re.compile(p, flags)


I = re.IGNORECASE
SQLI_DESC = "SQL text is built from non-constant data and passed to a query API. Without parameter binding this is a SQL injection candidate (no data-flow analysis was performed)."
SQLI_FIX = "Use parameterised queries / prepared statements or ORM parameter binding; never build SQL with string formatting or concatenation."
CMDI_DESC = "A command is executed with arguments built from non-constant data (or through a shell). This is a command-injection candidate."
CMDI_FIX = "Avoid shells; pass arguments as a list, validate against an allow-list and never include request data in command strings."
PATH_DESC = "A file path is derived from request input. Without canonicalisation and an allow-list this is a path traversal / local file inclusion candidate."
PATH_FIX = "Resolve the path, verify it stays inside an allowed base directory, and map user input to known identifiers instead of raw paths."
DESER_DESC = "Untrusted data deserialised with a format that can instantiate arbitrary types may lead to remote code execution."
DESER_FIX = "Use data-only formats (JSON with explicit schemas), safe loaders, or type allow-lists; never deserialise untrusted input with native serializers."
TLS_FIX = "Keep certificate and host-name validation enabled; fix trust problems by installing the correct CA instead of disabling checks."
SSRF_DESC = ("An outbound request (HTTP/URL fetch) is sent to a target built from non-constant data. If any part of "
             "the URL is attacker-controlled this is a server-side request forgery candidate (no data-flow analysis was performed).")
SSRF_FIX = ("Validate the URL against an allow-list of hosts/schemes, resolve and re-check the address to block internal "
            "ranges and redirects, and never send requests to a raw user-supplied URL.")
PRIV_DESC = ("A privilege or role attribute is set from client-supplied request data, which lets a caller raise their own "
             "privileges (privilege escalation / mass assignment).")
PRIV_FIX = ("Never assign roles/flags from request input; set privileges server-side from a trusted source and bind "
            "request data through an explicit field allow-list.")
PERM_DESC = ("A resource is given world-/everyone-writable (or otherwise overly broad) permissions, so other local users can "
             "modify it.")
PERM_FIX = ("Grant the least privilege required; avoid world-writable modes (e.g. 0o777/0o666), umask(0) and "
            "Everyone/Full-Control ACLs.")
FMT_DESC = ("A printf-family function is called with a non-literal format string. If any part is attacker-controlled "
            "this is an uncontrolled format-string bug (information disclosure or memory corruption).")
FMT_FIX = "Always pass a constant format string; put the variable in an argument, e.g. printf(\"%s\", data)."
DANGER_DESC = ("A C/C++ function with no bounds checking is used (a banned-function lint). This flags the API by name; "
               "CIA performs no buffer-bounds or data-flow analysis and does not prove an overflow.")
DANGER_FIX = ("Use the bounded variants (snprintf, strncpy/strlcpy, strncat/strlcat, fgets) with an explicit size, "
              "and validate lengths.")

RULES: list[PatternRule] = [
    # ---------------------------------------------------------------- SQL injection
    PatternRule("CIA-SEC-SQLI-PY-FSTRING", "SQL built with f-string passed to execute()", "sql_injection", "vulnerability", Severity.HIGH, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-89",
                # The SQL string itself usually contains quotes (… name = '{x}'), so scan up to the first
                # interpolation brace rather than up to the first quote of any kind.
                _r(r"\.(?:execute|executemany|executescript|raw|extra|text)\s*\(\s*f[\"'][^{\n]*\{"), PY, ("execute", "raw(", "extra(", "text("),
                description=SQLI_DESC, remediation=SQLI_FIX),
    PatternRule("CIA-SEC-SQLI-PY-FORMAT", "SQL built with % / format() / concatenation passed to execute()", "sql_injection", "vulnerability", Severity.HIGH,
                Confidence.MEDIUM, Verification.POTENTIAL, "CWE-89",
                # Match a full Python string literal (which may contain the other quote, e.g. an SQL '…') then
                # a %, .format( or + operator - instead of a quote-free body that broke on real SQL.
                _r(r"\.(?:execute|executemany|raw)\s*\(\s*(?:\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*')\s*(?:%\s*[\w(]|\.format\s*\(|\+\s*\w)"), PY, ("execute", "raw("),
                description=SQLI_DESC, remediation=SQLI_FIX),
    PatternRule("CIA-SEC-SQLI-JS-TEMPLATE", "SQL template literal with interpolation passed to query()", "sql_injection", "vulnerability", Severity.HIGH,
                Confidence.MEDIUM, Verification.POTENTIAL, "CWE-89",
                _r(r"\.(?:query|execute|raw|unsafe|\$queryRawUnsafe|\$executeRawUnsafe)\s*\(\s*`[^`]*\$\{"), JS, ("query", "execute", "raw", "unsafe"),
                description=SQLI_DESC, remediation=SQLI_FIX),
    PatternRule("CIA-SEC-SQLI-JS-CONCAT", "SQL string concatenation passed to query()", "sql_injection", "vulnerability", Severity.HIGH, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-89", _r(r"\.(?:query|execute|raw)\s*\(\s*[\"'][^\"']*(?:select|insert|update|delete)\b[^\"']*[\"']\s*\+", I), JS,
                ("query", "execute", "raw"), description=SQLI_DESC, remediation=SQLI_FIX),
    PatternRule("CIA-SEC-SQLI-CS", "SqlCommand / raw EF query built from interpolated or concatenated string", "sql_injection", "vulnerability", Severity.HIGH,
                Confidence.MEDIUM, Verification.POTENTIAL, "CWE-89",
                _r(r"(?:new\s+(?:[\w.]+\.)?(?:Sql|OleDb|Odbc|MySql|Npgsql|Oracle|SQLite)Command\s*\(\s*(?:\$\"|\"[^\"]*\"\s*\+|string\.Format)|"
                   r"(?:ExecuteSqlRaw|ExecuteSqlCommand|FromSqlRaw|SqlQuery)\s*\(\s*(?:\$\"|\"[^\"]*\"\s*\+|string\.Format)|"
                   r"CommandText\s*=\s*(?:\$\"|\"[^\"]*\"\s*\+|string\.Format))"),
                CS, ("command", "sql", "commandtext"), description=SQLI_DESC, remediation=SQLI_FIX),
    PatternRule("CIA-SEC-SQLI-JAVA", "JDBC/JPA query built by string concatenation", "sql_injection", "vulnerability", Severity.HIGH, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-89",
                _r(r"\.(?:createQuery|createNativeQuery|createSQLQuery|executeQuery|executeUpdate|prepareStatement|execute|queryForObject|queryForList|query|update)"
                   r"\s*\(\s*(?:\"[^\"]*\"\s*\+|String\.format\s*\()"),
                JAVA, ("query", "execute", "statement", "update"), description=SQLI_DESC, remediation=SQLI_FIX),
    PatternRule("CIA-SEC-SQLI-PHP-REQUEST", "Request input used directly in a SQL query", "sql_injection", "vulnerability", Severity.CRITICAL, Confidence.HIGH,
                Verification.POTENTIAL, "CWE-89",
                _r(r"(?:mysql_query|mysqli_query|pg_query|sqlsrv_query|->query|->exec|->prepare)\s*\([^;]*\$_(?:GET|POST|REQUEST|COOKIE)"), PHP, ("$_",),
                description="Request input ($_GET/$_POST/...) is placed directly into a SQL call. " + SQLI_DESC, remediation=SQLI_FIX),
    PatternRule("CIA-SEC-SQLI-PHP-INTERP", "SQL string with interpolated variable passed to query()", "sql_injection", "vulnerability", Severity.MEDIUM,
                Confidence.LOW, Verification.HEURISTIC, "CWE-89",
                _r(r"(?:mysql_query|mysqli_query|pg_query|->query)\s*\(\s*(?:\$\w+\s*,\s*)?\"[^\"]*(?:select|insert|update|delete)\b[^\"]*\$\w+", I), PHP, ("query",),
                description=SQLI_DESC, remediation=SQLI_FIX),
    PatternRule("CIA-SEC-SQLI-CONCAT-GENERIC", "SQL statement concatenated with a variable", "sql_injection", "weakness", Severity.MEDIUM, Confidence.LOW,
                Verification.HEURISTIC, "CWE-89",
                _r(r"[\"'](?:\s*)(?:select\s[^\"']*\sfrom|insert\s+into|update\s+\w+\s+set|delete\s+from)\b[^\"']*[\"']\s*(?:\+|\.\s*\$|&)\s*[\w$]", I),
                CODE - PHP, ("select", "insert", "update", "delete"),
                description="A SQL statement literal is concatenated with a variable. It may later reach a query API (not traced). " + SQLI_DESC, remediation=SQLI_FIX),
    PatternRule("CIA-SEC-SQLI-RUBY", "ActiveRecord query built with string interpolation", "sql_injection", "vulnerability", Severity.HIGH, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-89",
                _r(r"\.(?:where|find_by_sql|exec_query|execute|select_all|select_rows|order|group|having|joins|pluck|from)\s*\(\s*\"[^\"]*#\{", I),
                RUBY, ("where", "find_by_sql", "exec_query", "execute", "select_all", "joins", "pluck"),
                description=SQLI_DESC, remediation=SQLI_FIX),
    PatternRule("CIA-SEC-SQLI-KOTLIN", "JDBC/JPA query built with a Kotlin string template", "sql_injection", "vulnerability", Severity.HIGH, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-89",
                _r(r"\.(?:executeQuery|executeUpdate|execute|prepareStatement|createQuery|createNativeQuery|rawQuery|query)\s*\(\s*\"[^\"]*\$", I),
                KOTLIN, ("executequery", "executeupdate", "preparestatement", "createquery", "createnativequery", "rawquery", "query"),
                description=SQLI_DESC, remediation=SQLI_FIX),
    PatternRule("CIA-SEC-SQLI-RUST", "SQL built with format!() interpolation", "sql_injection", "vulnerability", Severity.HIGH, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-89",
                _r(r"format!\s*\(\s*\"[^\"]*(?:select|insert|update|delete)\b[^\"]*\{", I), RUST, ("format!",),
                description="A SQL statement is built with format!() interpolation; passed to a query API this is a SQL injection candidate. " + SQLI_DESC,
                remediation="Use parameter binding (sqlx bind parameters / `$1` placeholders); never interpolate values into SQL with format!()."),
    PatternRule("CIA-SEC-SQLI-SWIFT", "SQL built with Swift string interpolation", "sql_injection", "vulnerability", Severity.HIGH, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-89",
                _r(r"\"[^\"]*(?:select|insert|update|delete)\b[^\"]*\\\(", I), SWIFT, ("select", "insert", "update", "delete"),
                description=SQLI_DESC, remediation=SQLI_FIX),
    PatternRule("CIA-SEC-SQLI-SCALA", "JDBC query built with a Scala s-interpolated string", "sql_injection", "vulnerability", Severity.HIGH, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-89",
                _r(r"\.(?:executeQuery|executeUpdate|execute|prepareStatement|createQuery|createNativeQuery|sql)\s*\(\s*s\"[^\"]*\$", I),
                SCALA, ("executequery", "executeupdate", "execute", "preparestatement", "createquery", "sql"),
                description=SQLI_DESC, remediation=SQLI_FIX),
    PatternRule("CIA-SEC-SQLI-DART", "sqflite raw query built with string interpolation", "sql_injection", "vulnerability", Severity.HIGH, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-89",
                _r(r"\.(?:rawQuery|rawInsert|rawUpdate|rawDelete|execute|query)\s*\(\s*['\"][^'\"]*\$", I), DART,
                ("rawquery", "rawinsert", "rawupdate", "rawdelete", "execute", "query"),
                description=SQLI_DESC, remediation=SQLI_FIX),
    PatternRule("CIA-SEC-SQLI-PERL", "DBI query built with Perl string interpolation", "sql_injection", "vulnerability", Severity.HIGH, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-89",
                _r(r"->(?:do|prepare|selectall_arrayref|selectrow_array|selectrow_arrayref|selectcol_arrayref|selectall_hashref)\s*\(\s*\"[^\"]*\$", I),
                PERL, ("->do", "->prepare", "selectall", "selectrow", "selectcol"),
                description=SQLI_DESC, remediation=SQLI_FIX),
    PatternRule("CIA-SEC-SQLI-ELIXIR", "Raw SQL built with Elixir interpolation", "sql_injection", "vulnerability", Severity.HIGH, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-89",
                _r(r"\"[^\"]*(?:select|insert|update|delete)\b[^\"]*#\{", I), ELIXIR, ("select", "insert", "update", "delete"),
                description=SQLI_DESC, remediation=SQLI_FIX),
    PatternRule("CIA-SEC-SQLI-HASKELL", "SQL built by string concatenation (++)", "sql_injection", "vulnerability", Severity.HIGH, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-89",
                _r(r"\"[^\"]*(?:select|insert|update|delete)\b[^\"]*\"\s*\+\+", I), HASKELL, ("select", "insert", "update", "delete"),
                description=SQLI_DESC, remediation=SQLI_FIX),
    PatternRule("CIA-SEC-SQLI-LUA", "SQL built by concatenation (..)", "sql_injection", "vulnerability", Severity.HIGH, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-89",
                _r(r"\"[^\"]*(?:select|insert|update|delete)\b[^\"]*\"\s*\.\.", I), LUA, ("select", "insert", "update", "delete"),
                description=SQLI_DESC, remediation=SQLI_FIX),
    PatternRule("CIA-SEC-SQLI-POWERSHELL", "SQL built with PowerShell variable interpolation", "sql_injection", "vulnerability", Severity.HIGH,
                Confidence.MEDIUM, Verification.POTENTIAL, "CWE-89",
                _r(r"\"[^\"]*(?:select|insert|update|delete)\b[^\"]*\$\w", I), POWERSHELL, ("select", "insert", "update", "delete"),
                description=SQLI_DESC, remediation=SQLI_FIX),
    PatternRule("CIA-SEC-SQLI-GROOVY", "groovy.sql query built with a GString (${...})", "sql_injection", "vulnerability", Severity.HIGH, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-89",
                _r(r"\"[^\"]*(?:select|insert|update|delete)\b[^\"]*\$\{", I), GROOVY, ("select", "insert", "update", "delete"),
                description=SQLI_DESC, remediation=SQLI_FIX),
    # ---------------------------------------------------------------- command injection
    PatternRule("CIA-SEC-CMDI-PY-SYSTEM", "os.system/os.popen with non-literal command", "command_injection", "vulnerability", Severity.HIGH, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-78", _r(r"\bos\.(?:system|popen)\s*\(\s*(?:f[\"']|[\"'][^\"']*[\"']\s*[+%]|[A-Za-z_][\w.]*\s*[,)+])"), PY, ("os.system", "os.popen"),
                description=CMDI_DESC, remediation=CMDI_FIX),
    PatternRule("CIA-SEC-CMDI-PY-SHELL", "subprocess called with shell=True", "command_injection", "weakness", Severity.MEDIUM, Confidence.MEDIUM,
                Verification.HEURISTIC, "CWE-78", _r(r"\bsubprocess\.\w+\s*\(.*shell\s*=\s*True"), PY, ("shell",),
                description="shell=True runs the command through the system shell; combined with variable input this enables command injection.", remediation=CMDI_FIX),
    PatternRule("CIA-SEC-CMDI-JAVA", "Runtime.exec with concatenated command", "command_injection", "vulnerability", Severity.HIGH, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-78", _r(r"(?:Runtime\.getRuntime\(\)\.exec|new\s+ProcessBuilder)\s*\(\s*(?:\"[^\"]*\"\s*\+|String\.format|\w+\s*\+)"), JAVA,
                ("exec", "processbuilder"), description=CMDI_DESC, remediation=CMDI_FIX),
    PatternRule("CIA-SEC-CMDI-CS", "Process.Start with interpolated/concatenated arguments", "command_injection", "vulnerability", Severity.HIGH, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-78", _r(r"(?:Process\.Start\s*\([^;)]*(?:\$\"|\"\s*\+|\+\s*\w)|\.Arguments\s*=\s*(?:\$\"|\"[^\"]*\"\s*\+))"), CS,
                ("process.start", "arguments"), description=CMDI_DESC, remediation=CMDI_FIX),
    PatternRule("CIA-SEC-CMDI-PHP", "Shell execution with request input", "command_injection", "vulnerability", Severity.CRITICAL, Confidence.HIGH,
                Verification.POTENTIAL, "CWE-78", _r(r"\b(?:exec|shell_exec|system|passthru|popen|proc_open|pcntl_exec)\s*\([^;]*\$_(?:GET|POST|REQUEST|COOKIE)|`[^`]*\$_(?:GET|POST|REQUEST)"),
                PHP, ("$_",), description=CMDI_DESC, remediation=CMDI_FIX),
    PatternRule("CIA-SEC-CMDI-JS", "child_process exec with template literal or concatenation", "command_injection", "vulnerability", Severity.HIGH,
                Confidence.MEDIUM, Verification.POTENTIAL, "CWE-78", _r(r"\b(?:exec|execSync)\s*\(\s*(?:`[^`]*\$\{|[\"'][^\"']*[\"']\s*\+)"), JS, ("exec",),
                negative=_r(r"\.exec\s*\(\s*[\"'`]"), description=CMDI_DESC, remediation=CMDI_FIX),
    PatternRule("CIA-SEC-CMDI-GO", "os/exec runs a shell or a concatenated command", "command_injection", "vulnerability", Severity.HIGH, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-78",
                _r(r"exec\.Command\s*\(\s*\"(?:/bin/)?(?:sh|bash|zsh|cmd)\"\s*,\s*\"(?:-c|/c|/C)\"|exec\.Command\s*\([^)]*\+"), GO, ("exec.command",),
                description=CMDI_DESC, remediation=CMDI_FIX),
    PatternRule("CIA-SEC-CMDI-RUBY", "Shell command built with interpolation / backticks", "command_injection", "vulnerability", Severity.HIGH, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-78",
                _r(r"(?:system|exec|spawn|IO\.popen|Open3\.\w+)\s*\(\s*\"[^\"]*#\{|`[^`]*#\{|%x[\(\[\{][^)\]}]*#\{"), RUBY,
                ("system", "exec", "spawn", "popen", "open3", "`", "%x"),
                description=CMDI_DESC, remediation=CMDI_FIX),
    PatternRule("CIA-SEC-CMDI-KOTLIN", "exec/ProcessBuilder with a Kotlin string template", "command_injection", "vulnerability", Severity.HIGH,
                Confidence.MEDIUM, Verification.POTENTIAL, "CWE-78",
                _r(r"(?:Runtime\.getRuntime\(\)\.exec|ProcessBuilder)\s*\(\s*\"[^\"]*\$"), KOTLIN, ("exec", "processbuilder"),
                description=CMDI_DESC, remediation=CMDI_FIX),
    PatternRule("CIA-SEC-CMDI-RUST", "std::process::Command with a formatted/dynamic argument", "command_injection", "vulnerability", Severity.HIGH,
                Confidence.MEDIUM, Verification.POTENTIAL, "CWE-78",
                _r(r"Command::new\s*\(\s*&?format!|\.(?:arg|args)\s*\(\s*&?format!"), RUST, ("command::new", ".arg", "format!"),
                description=CMDI_DESC, remediation=CMDI_FIX),
    PatternRule("CIA-SEC-CMDI-C", "system()/popen() with a non-literal command", "command_injection", "vulnerability", Severity.HIGH, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-78", _r(r"\b(?:system|popen)\s*\((?!\s*[\"'\)])"), C_CPP, ("system", "popen"),
                description=CMDI_DESC, remediation=CMDI_FIX),
    PatternRule("CIA-SEC-CMDI-SWIFT", "Shell command built with Swift string interpolation", "command_injection", "vulnerability", Severity.HIGH,
                Confidence.MEDIUM, Verification.POTENTIAL, "CWE-78",
                _r(r"\bsystem\s*\(\s*\"[^\"]*\\\(|\.arguments\s*=\s*\[[^\]]*\\\("), SWIFT, ("system", ".arguments"),
                description=CMDI_DESC, remediation=CMDI_FIX),
    PatternRule("CIA-SEC-CMDI-SCALA", "exec/ProcessBuilder with a Scala s-interpolated string", "command_injection", "vulnerability", Severity.HIGH,
                Confidence.MEDIUM, Verification.POTENTIAL, "CWE-78",
                _r(r"(?:Runtime\.getRuntime\.exec|ProcessBuilder|\bexec)\s*\(\s*s\"[^\"]*\$|s\"[^\"]*\$[^\"]*\"\s*\.\s*!!?"), SCALA,
                ("exec", "processbuilder", "!"),
                description=CMDI_DESC, remediation=CMDI_FIX),
    PatternRule("CIA-SEC-CMDI-DART", "Process.run invoking a shell or an interpolated command", "command_injection", "vulnerability", Severity.HIGH,
                Confidence.MEDIUM, Verification.POTENTIAL, "CWE-78",
                _r(r"Process\.run(?:Sync)?\s*\(\s*['\"](?:/bin/)?(?:sh|bash|zsh)['\"]|Process\.run(?:Sync)?\s*\([^)]*['\"][^'\"]*\$"), DART,
                ("process.run",), description=CMDI_DESC, remediation=CMDI_FIX),
    PatternRule("CIA-SEC-CMDI-PERL", "Shell command built with Perl interpolation / backticks", "command_injection", "vulnerability", Severity.HIGH,
                Confidence.MEDIUM, Verification.POTENTIAL, "CWE-78",
                _r(r"(?:system|exec)\s*(?:\(\s*)?\"[^\"]*\$|`[^`]*\$|open\s*\([^,]*,\s*\"[^\"]*\$[^\"]*\|"), PERL,
                ("system", "exec", "`", "open"),
                description=CMDI_DESC, remediation=CMDI_FIX),
    PatternRule("CIA-SEC-CMDI-ELIXIR", "Shell command built with Elixir interpolation", "command_injection", "vulnerability", Severity.HIGH,
                Confidence.MEDIUM, Verification.POTENTIAL, "CWE-78",
                _r(r"System\.shell\s*\(\s*\"[^\"]*#\{|:os\.cmd\s*\(\s*'[^']*#\{|System\.cmd\s*\(\s*\"(?:/bin/)?(?:sh|bash|zsh)\""),
                ELIXIR, ("system.shell", "system.cmd", ":os.cmd"),
                description=CMDI_DESC, remediation=CMDI_FIX),
    PatternRule("CIA-SEC-CMDI-HASKELL", "Shell command built by concatenation (System.Process)", "command_injection", "vulnerability", Severity.HIGH,
                Confidence.MEDIUM, Verification.POTENTIAL, "CWE-78",
                _r(r"(?:system|callCommand|runCommand|spawnCommand|runInteractiveCommand|shell)\s+(?:\(\s*)?\"[^\"]*\"\s*\+\+|\bshell\s*\$"),
                HASKELL, ("system", "callcommand", "runcommand", "spawncommand", "shell"),
                description=CMDI_DESC, remediation=CMDI_FIX),
    PatternRule("CIA-SEC-CMDI-LUA", "os.execute/io.popen with a concatenated command", "command_injection", "vulnerability", Severity.HIGH,
                Confidence.MEDIUM, Verification.POTENTIAL, "CWE-78",
                _r(r"(?:os\.execute|io\.popen)\s*\(\s*\"[^\"]*\"\s*\.\."), LUA, ("os.execute", "io.popen"),
                description=CMDI_DESC, remediation=CMDI_FIX),
    PatternRule("CIA-SEC-CMDI-POWERSHELL", "Invoke-Expression / iex on a variable", "command_injection", "vulnerability", Severity.HIGH,
                Confidence.MEDIUM, Verification.POTENTIAL, "CWE-78",
                _r(r"(?:Invoke-Expression|\biex)\b[^\n#]*\$"), POWERSHELL, ("invoke-expression", "iex"),
                description=CMDI_DESC, remediation=CMDI_FIX),
    PatternRule("CIA-SEC-CMDI-GROOVY", "GString command executed (.execute() / sh) with interpolation", "command_injection", "vulnerability",
                Severity.HIGH, Confidence.MEDIUM, Verification.POTENTIAL, "CWE-78",
                _r(r"\"[^\"]*\$\{[^\"]*\"(?:\.\w+)*\.execute\b|(?:Runtime\.getRuntime\(\)\.exec|ProcessBuilder)\s*\(\s*\"[^\"]*\$\{|\b(?:sh|bat)\s+\"[^\"]*\$\{"),
                GROOVY, (".execute", "sh ", "bat ", "processbuilder"),
                description=CMDI_DESC, remediation=CMDI_FIX),
    PatternRule("CIA-SEC-CODE-EVAL", "Dynamic code evaluation of non-literal input", "code_injection", "weakness", Severity.MEDIUM, Confidence.LOW,
                Verification.HEURISTIC, "CWE-95", _r(r"(?<![\w.])(?:eval|exec|new\s+Function)\s*\(\s*(?![\"'`)\s]|\s*$)"), PY | JS | PHP, ("eval", "exec", "function"),
                negative=_r(r"(?:\.exec\s*\(|re\.\w+|regex|pattern|\bexec\s*\(\s*(?:sql|query|stmt|cmd\b))", I),
                description="Code is evaluated from a non-literal expression. If any part is attacker-controlled this allows code injection.",
                remediation="Remove eval/exec; use explicit dispatch tables or safe parsers (e.g. ast.literal_eval, JSON.parse)."),
    PatternRule("CIA-SEC-CODE-RUBY", "Ruby eval / instance_eval of non-literal input", "code_injection", "weakness", Severity.MEDIUM, Confidence.LOW,
                Verification.HEURISTIC, "CWE-95",
                _r(r"(?<![\w.])eval\s*\(\s*(?![\"'])|\.(?:instance_eval|class_eval|module_eval)\s*\(\s*(?![\"'])"), RUBY, ("eval",),
                description="Code is evaluated from a non-literal expression. If any part is attacker-controlled this allows code injection.",
                remediation="Remove eval/instance_eval; use an explicit dispatch table (a Hash of allowed operations)."),
    # ---------------------------------------------------------------- SSRF (server-side request forgery)
    # These flag an outbound-request sink whose URL is built from request input or by concatenation/
    # interpolation (a bare constant variable is NOT flagged - the Python taint engine covers request->URL
    # flows precisely). No data-flow is performed here, so results are "potential"/"heuristic".
    PatternRule("CIA-SEC-SSRF-PY", "HTTP request to a URL built from non-constant data", "ssrf", "vulnerability", Severity.HIGH, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-918",
                _r(r"(?:\b(?:requests|httpx)\.(?:get|post|put|delete|patch|head|options|request)|\burlopen)\s*\(\s*"
                   r"(?:f[\"']|[\"'][^\"']*[\"']\s*[+%]|[A-Za-z_][\w.]*\s*\+)"),
                PY, ("requests", "httpx", "urlopen"),
                description=SSRF_DESC, remediation=SSRF_FIX),
    PatternRule("CIA-SEC-SSRF-PHP", "Outbound fetch with request input", "ssrf", "vulnerability", Severity.HIGH, Confidence.HIGH,
                Verification.POTENTIAL, "CWE-918",
                _r(r"(?:curl_setopt\s*\([^;]*CURLOPT_URL[^;]*\$_(?:GET|POST|REQUEST|COOKIE)|"
                   r"(?:curl_init|file_get_contents|fopen|fsockopen|get_headers)\s*\(\s*(?:[\"']https?://[\"']\s*\.\s*)?\$_(?:GET|POST|REQUEST|COOKIE))"),
                PHP, ("curl", "file_get_contents", "fopen", "fsockopen", "get_headers"),
                description="Request input ($_GET/$_POST/...) is used as the target of an outbound fetch. " + SSRF_DESC, remediation=SSRF_FIX),
    PatternRule("CIA-SEC-SSRF-JS", "HTTP request to a URL built from request input or concatenation", "ssrf", "vulnerability", Severity.MEDIUM, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-918",
                _r(r"(?:\baxios(?:\.(?:get|post|put|delete|patch|request))?|\bfetch|\bgot|\bsuperagent|\b(?:https?)\.(?:get|request))\s*\(\s*"
                   r"(?:`[^`]*\$\{|[\"'][^\"']*[\"']\s*\+|[A-Za-z_][\w.]*\s*\+|req(?:uest)?\.(?:query|params|body))"),
                JS, ("axios", "fetch", "got", "superagent", "http"),
                description=SSRF_DESC, remediation=SSRF_FIX),
    PatternRule("CIA-SEC-SSRF-JAVA", "URL opened from request input or concatenation", "ssrf", "vulnerability", Severity.MEDIUM, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-918",
                _r(r"(?:new\s+URL|new\s+URI|(?:restTemplate|webClient)\.(?:getForObject|getForEntity|exchange|get|post))\s*\(\s*"
                   r"[^;)]*(?:\"\s*\+|\+\s*\w|getParameter|getHeader|\brequest\.)"),
                JAVA, ("url", "uri", "resttemplate", "webclient"),
                description=SSRF_DESC, remediation=SSRF_FIX),
    PatternRule("CIA-SEC-SSRF-CS", "HTTP request to a URL built from request input or concatenation", "ssrf", "vulnerability", Severity.MEDIUM, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-918",
                _r(r"(?:WebRequest\.Create|\.DownloadString|\.DownloadData|\.OpenRead|\.GetAsync|\.GetStringAsync|\.GetByteArrayAsync|\.PostAsync)\s*\(\s*"
                   r"[^;)]*(?:\$\"|\"\s*\+|\+\s*\w|Request\.(?:Query|Form|Params)|\.QueryString)"),
                CS, ("webrequest", "downloadstring", "downloaddata", "openread", "getasync", "getstringasync", "postasync"),
                description=SSRF_DESC, remediation=SSRF_FIX),
    PatternRule("CIA-SEC-SSRF-GO", "HTTP request to a URL built from non-constant data", "ssrf", "vulnerability", Severity.MEDIUM, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-918",
                _r(r"http\.(?:Get|Post|Head|PostForm)\s*\(\s*(?:\"[^\"]*\"\s*\+|[A-Za-z_][\w.]*\s*\+|fmt\.Sprintf)|"
                   r"http\.NewRequest\s*\(\s*\"[A-Z]+\"\s*,\s*(?:\"[^\"]*\"\s*\+|[A-Za-z_][\w.]*\s*\+|fmt\.Sprintf)"),
                GO, ("http.get", "http.post", "http.head", "http.postform", "http.newrequest"),
                description=SSRF_DESC, remediation=SSRF_FIX),
    PatternRule("CIA-SEC-SSRF-RUST", "HTTP request to a URL built from non-constant data", "ssrf", "vulnerability", Severity.MEDIUM, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-918",
                _r(r"reqwest::(?:get|post)\s*\(\s*(?:&?format!|\"[^\"]*\"\.to_owned\(\)\s*\+|[\w.]+\s*\+)"), RUST, ("reqwest",),
                description=SSRF_DESC, remediation=SSRF_FIX),
    PatternRule("CIA-SEC-SSRF-SWIFT", "URL built from Swift string interpolation", "ssrf", "vulnerability", Severity.MEDIUM, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-918",
                _r(r"URL\s*\(\s*string:\s*\"[^\"]*\\\("), SWIFT, ("url(string",),
                description=SSRF_DESC, remediation=SSRF_FIX),
    PatternRule("CIA-SEC-SSRF-DART", "HTTP request to a URL built from Dart string interpolation", "ssrf", "vulnerability", Severity.MEDIUM, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-918",
                _r(r"Uri\.parse\s*\(\s*['\"][^'\"]*\$"), DART, ("uri.parse",),
                description=SSRF_DESC, remediation=SSRF_FIX),
    PatternRule("CIA-SEC-SSRF-ELIXIR", "HTTP request to a URL built from Elixir interpolation", "ssrf", "vulnerability", Severity.MEDIUM, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-918",
                _r(r"(?:HTTPoison|Req|Finch|Tesla|HTTPotion)\.\w+\s*\(\s*\"[^\"]*#\{"), ELIXIR,
                ("httpoison", "req.", "finch", "tesla", "httpotion"),
                description=SSRF_DESC, remediation=SSRF_FIX),
    PatternRule("CIA-SEC-SSRF-LUA", "HTTP request to a URL built by concatenation", "ssrf", "vulnerability", Severity.MEDIUM, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-918",
                _r(r"(?:http\.request|http\.get|httpc?:request)\s*\(\s*\"https?://[^\"]*\"\s*\.\."), LUA, ("http.request", "http.get", ":request"),
                description=SSRF_DESC, remediation=SSRF_FIX),
    PatternRule("CIA-SEC-SSRF-POWERSHELL", "Web request to a URL built with variable interpolation", "ssrf", "vulnerability", Severity.MEDIUM,
                Confidence.MEDIUM, Verification.POTENTIAL, "CWE-918",
                _r(r"(?:Invoke-WebRequest|Invoke-RestMethod|\biwr|\birm)\b[^\n#]*\"[^\"]*\$"), POWERSHELL,
                ("invoke-webrequest", "invoke-restmethod", "iwr", "irm"),
                description=SSRF_DESC, remediation=SSRF_FIX),
    PatternRule("CIA-SEC-SSRF-GROOVY", "URL opened from a GString (${...})", "ssrf", "vulnerability", Severity.MEDIUM, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-918",
                _r(r"new\s+URL\s*\(\s*\"[^\"]*\$\{|\"[^\"]*\$\{[^\"]*\"\.toURL\(\)"), GROOVY, ("url", "tourl"),
                description=SSRF_DESC, remediation=SSRF_FIX),
    # ---------------------------------------------------------------- path traversal
    PatternRule("CIA-SEC-PATH-PHP-INCLUDE", "File include/read with request input", "path_traversal", "vulnerability", Severity.CRITICAL, Confidence.HIGH,
                Verification.POTENTIAL, "CWE-98",
                _r(r"\b(?:include|require|include_once|require_once|file_get_contents|fopen|readfile|file|unlink)\s*\(?\s*[^;]*\$_(?:GET|POST|REQUEST|COOKIE)"), PHP, ("$_",),
                description=PATH_DESC, remediation=PATH_FIX),
    PatternRule("CIA-SEC-PATH-PY", "File opened/sent using request data", "path_traversal", "vulnerability", Severity.HIGH, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-22", _r(r"\b(?:open|send_file|send_from_directory|FileResponse)\s*\([^)]*\brequest\.(?:args|form|values|GET|POST|files|json|query_params)"),
                PY, ("request.",), description=PATH_DESC, remediation=PATH_FIX),
    PatternRule("CIA-SEC-PATH-JS", "File read/sent using request parameters", "path_traversal", "vulnerability", Severity.HIGH, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-22", _r(r"(?:readFile|readFileSync|createReadStream|sendFile|download|unlink)\s*\([^;)]*\breq\.(?:query|params|body)"), JS,
                ("req.",), description=PATH_DESC, remediation=PATH_FIX),
    PatternRule("CIA-SEC-PATH-JAVA", "File constructed from request parameter", "path_traversal", "vulnerability", Severity.HIGH, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-22", _r(r"new\s+File(?:InputStream|Reader|OutputStream)?\s*\([^;]*getParameter\s*\("), JAVA, ("getparameter",),
                description=PATH_DESC, remediation=PATH_FIX),
    PatternRule("CIA-SEC-PATH-CS", "File API called with Request data", "path_traversal", "vulnerability", Severity.HIGH, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-22",
                _r(r"(?:File\.(?:ReadAllText|ReadAllBytes|OpenRead|Open|Delete|WriteAllText)|new\s+FileStream|PhysicalFile|Server\.MapPath)\s*\([^;]*Request\.(?:QueryString|Form|Query|Params)"),
                CS, ("request.",), description=PATH_DESC, remediation=PATH_FIX),
    # ---------------------------------------------------------------- deserialization
    PatternRule("CIA-SEC-DESER-PICKLE", "pickle/marshal deserialisation", "deserialization", "vulnerability", Severity.HIGH, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-502", _r(r"\b(?:c?pickle|marshal|dill|shelve|jsonpickle)\.(?:loads?|Unpickler|decode|open)\s*\("), PY,
                ("pickle", "marshal", "dill", "shelve", "jsonpickle"), description=DESER_DESC, remediation=DESER_FIX),
    PatternRule("CIA-SEC-DESER-YAML", "yaml.load without a safe loader", "deserialization", "vulnerability", Severity.HIGH, Confidence.HIGH,
                Verification.POTENTIAL, "CWE-502", _r(r"\byaml\.(?:load|load_all|unsafe_load|full_load)\s*\("), PY, ("yaml.",),
                negative=_r(r"Loader\s*=\s*(?:yaml\.)?(?:C?SafeLoader|BaseLoader)|safe_load"),
                description="yaml.load without SafeLoader can construct arbitrary Python objects. " + DESER_DESC, remediation="Use yaml.safe_load (or Loader=yaml.SafeLoader)."),
    PatternRule("CIA-SEC-DESER-DOTNET", "Dangerous .NET serializer / type handling", "deserialization", "vulnerability", Severity.HIGH, Confidence.HIGH,
                Verification.POTENTIAL, "CWE-502",
                _r(r"new\s+(?:BinaryFormatter|NetDataContractSerializer|LosFormatter|ObjectStateFormatter|SoapFormatter)\s*\(|"
                   r"TypeNameHandling\s*=\s*TypeNameHandling\.(?:All|Auto|Objects|Arrays)|new\s+JavaScriptSerializer\s*\(\s*new\s+SimpleTypeResolver"),
                CS, ("formatter", "typenamehandling", "serializer"), description=DESER_DESC, remediation=DESER_FIX),
    PatternRule("CIA-SEC-DESER-JAVA", "Java native deserialisation (ObjectInputStream/XMLDecoder)", "deserialization", "vulnerability", Severity.HIGH,
                Confidence.MEDIUM, Verification.POTENTIAL, "CWE-502", _r(r"new\s+(?:ObjectInputStream|XMLDecoder)\s*\(|\.readObject\s*\(\s*\)|xstream\.fromXML\s*\(", I),
                JAVA, ("objectinputstream", "xmldecoder", "readobject", "fromxml"), description=DESER_DESC, remediation=DESER_FIX),
    PatternRule("CIA-SEC-DESER-PHP", "unserialize() on request data", "deserialization", "vulnerability", Severity.CRITICAL, Confidence.HIGH,
                Verification.POTENTIAL, "CWE-502", _r(r"\bunserialize\s*\([^;]*\$_(?:GET|POST|REQUEST|COOKIE)"), PHP, ("unserialize",),
                description=DESER_DESC, remediation=DESER_FIX),
    PatternRule("CIA-SEC-DESER-PHP-VAR", "unserialize() on a variable", "deserialization", "weakness", Severity.MEDIUM, Confidence.LOW,
                Verification.HEURISTIC, "CWE-502", _r(r"\bunserialize\s*\(\s*\$"), PHP, ("unserialize",),
                negative=_r(r"\$_(?:GET|POST|REQUEST|COOKIE)|allowed_classes\s*=>\s*false"), description=DESER_DESC, remediation=DESER_FIX),
    PatternRule("CIA-SEC-DESER-NODE", "node-serialize unserialize", "deserialization", "vulnerability", Severity.CRITICAL, Confidence.HIGH,
                Verification.POTENTIAL, "CWE-502", _r(r"require\s*\(\s*[\"']node-serialize[\"']\s*\)|\bserialize\.unserialize\s*\("), JS, ("serialize",),
                description="node-serialize evaluates functions embedded in serialised data (CVE-2017-5941).", remediation=DESER_FIX),
    # ---------------------------------------------------------------- crypto
    PatternRule("CIA-SEC-CRYPTO-WEAK-PWHASH", "MD5/SHA-1 used for password hashing", "insecure_crypto", "weakness", Severity.HIGH, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-916",
                _r(r"(?:md5|sha1|sha-1)\b.{0,60}pass(?:word|wd)?|pass(?:word|wd)?\b.{0,60}(?:md5|sha1|sha-1)\b", I), CODE, ("md5", "sha1", "sha-1"),
                description="A fast, broken hash (MD5/SHA-1) appears to be used for passwords; these can be brute-forced quickly.",
                remediation="Use a password hashing function: Argon2id, scrypt, bcrypt or PBKDF2 with a high work factor and per-user salt."),
    PatternRule("CIA-SEC-CRYPTO-WEAK-CIPHER", "Weak cipher or ECB mode", "insecure_crypto", "weakness", Severity.MEDIUM, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-327",
                _r(r"Cipher\.getInstance\s*\(\s*\"(?:DES|DESede|RC2|RC4|ARCFOUR|Blowfish|AES)(?:/ECB[^\"]*)?\"|/ECB/|\b(?:DES|ARC4|Blowfish|DES3)\.new\s*\(|MODE_ECB|modes\.ECB\s*\(|"
                   r"new\s+(?:DESCryptoServiceProvider|TripleDESCryptoServiceProvider|RC2CryptoServiceProvider)|\b(?:DES|TripleDES|RC2)\.Create\s*\(|CipherMode\.ECB|"
                   r"createCipher(?:iv)?\s*\(\s*[\"'](?:des|des-ede3?|rc4|rc2|bf|aes-\d+-ecb)", I),
                CODE, ("cipher", "des", "rc4", "rc2", "ecb", "blowfish", "arc4", "crypto"),
                negative=_r(r"AES/(?:GCM|CBC|CTR)", I),
                description="DES/3DES/RC2/RC4/Blowfish or ECB mode do not provide adequate confidentiality today (Cipher.getInstance(\"AES\") defaults to ECB).",
                remediation="Use AES-GCM or ChaCha20-Poly1305 from a vetted library with random nonces."),
    PatternRule("CIA-SEC-CRYPTO-WEAK-RANDOM", "Non-cryptographic random used for a security value", "insecure_crypto", "weakness", Severity.MEDIUM,
                Confidence.LOW, Verification.HEURISTIC, "CWE-338",
                _r(r"(?:token|secret|password|passwd|nonce|salt|otp|session|csrf|apikey|api_key)\w*\s*[:=].{0,80}?(?:\brandom\.(?:random|randint|choice|choices|getrandbits)\s*\(|Math\.random\s*\(|new\s+Random\s*\(|\bmt_rand\s*\(|\brand\s*\()", I),
                CODE, ("random", "rand("),
                description="A security-sensitive value (token/password/salt) appears to be generated with a non-cryptographic PRNG.",
                remediation="Use a CSPRNG: secrets (Python), crypto.randomBytes / crypto.getRandomValues (JS), RandomNumberGenerator (.NET), SecureRandom (Java), random_bytes (PHP)."),
    PatternRule("CIA-SEC-CRYPTO-WEAK-HASH-JAVA", "Broken hash algorithm (MD2/MD4/MD5/SHA-1)", "insecure_crypto", "weakness",
                Severity.MEDIUM, Confidence.MEDIUM, Verification.POTENTIAL, "CWE-328",
                _r(r"\bMessageDigest\s*\.\s*getInstance\s*\(\s*\"(?:MD[245]|SHA(?:-?[01])?|RIPEMD\d*)\""
                   r"|\bDigestUtils\s*\.\s*(?:md[245]|sha1)(?:Hex)?\s*\("
                   r"|\bDigestUtils\s*\.\s*get(?:Md[245]|Sha1?)Digest\s*\("
                   r"|\bHashing\s*\.\s*(?:md5|sha1)\s*\(", I),
                JAVA, ("messagedigest", "digestutils", "hashing"),
                description="A cryptographically broken hash (MD2/MD4/MD5 or SHA-1) is requested by name. These have practical "
                "collision/preimage attacks and must not be used for integrity, signatures or password storage. (Only literal "
                "algorithm names are flagged; an algorithm read from config is not traced.)",
                remediation="Use SHA-256/SHA-384/SHA-512 (or SHA-3) for integrity, and a dedicated password hash "
                "(Argon2id/bcrypt/scrypt/PBKDF2) for passwords."),
    PatternRule("CIA-SEC-CRYPTO-WEAK-RANDOM-JAVA", "Non-cryptographic PRNG (java.util.Random / Math.random)", "insecure_crypto",
                "weakness", Severity.LOW, Confidence.LOW, Verification.HEURISTIC, "CWE-338",
                _r(r"\bnew\s+(?:java\s*\.\s*util\s*\.\s*)?Random\s*\(|\bMath\s*\.\s*random\s*\("),
                JAVA, ("random",), negative=_r(r"SecureRandom"),
                description="java.util.Random / Math.random is a predictable, non-cryptographic PRNG seeded from the clock. "
                "If its output is used for anything security-sensitive (token, nonce, salt, key, OTP, session id, password reset) "
                "it is guessable. Flagged broadly and at low confidence — it is harmless for non-security randomness (shuffling, "
                "jitter, test data).",
                remediation="Use java.security.SecureRandom for any value an attacker must not be able to predict."),
    # ---------------------------------------------------------------- TLS
    PatternRule("CIA-SEC-TLS-PY-VERIFY", "TLS certificate verification disabled (verify=False)", "insecure_transport", "vulnerability", Severity.HIGH,
                Confidence.HIGH, Verification.POTENTIAL, "CWE-295",
                _r(r"\bverify\s*=\s*False\b|ssl\._create_unverified_context|cert_reqs\s*=\s*(?:ssl\.)?CERT_NONE|check_hostname\s*=\s*False"), PY,
                ("verify", "unverified", "cert_none", "check_hostname"), description="TLS certificate validation is disabled; traffic can be intercepted (MITM).", remediation=TLS_FIX),
    PatternRule("CIA-SEC-TLS-NODE", "TLS certificate verification disabled (Node.js)", "insecure_transport", "vulnerability", Severity.HIGH, Confidence.HIGH,
                Verification.POTENTIAL, "CWE-295", _r(r"rejectUnauthorized\s*:\s*false|NODE_TLS_REJECT_UNAUTHORIZED[\"']?\s*[:=]?\s*[\"']?0\b"), None,
                ("rejectunauthorized", "node_tls_reject_unauthorized"), description="TLS certificate validation is disabled; traffic can be intercepted (MITM).", remediation=TLS_FIX),
    PatternRule("CIA-SEC-TLS-DOTNET", "Server certificate validation callback accepts everything", "insecure_transport", "vulnerability", Severity.HIGH,
                Confidence.HIGH, Verification.POTENTIAL, "CWE-295",
                _r(r"(?:ServerCertificateValidationCallback|ServerCertificateCustomValidationCallback|RemoteCertificateValidationCallback)\s*(?:\+?=)\s*"
                   r"(?:\([^)]*\)\s*=>\s*true|delegate\s*\{\s*return\s+true|\w+\s*=>\s*true|HttpClientHandler\.DangerousAcceptAnyServerCertificateValidator)"),
                CS, ("validationcallback",), description="Every server certificate is accepted; TLS no longer authenticates the server.", remediation=TLS_FIX),
    PatternRule("CIA-SEC-TLS-JAVA", "Trust-all certificate / host-name verification disabled", "insecure_transport", "vulnerability", Severity.HIGH,
                Confidence.MEDIUM, Verification.POTENTIAL, "CWE-295",
                _r(r"ALLOW_ALL_HOSTNAME_VERIFIER|NoopHostnameVerifier|TrustAllStrategy|TrustSelfSignedStrategy|setHostnameVerifier\s*\(\s*\(\s*\w+\s*,\s*\w+\s*\)\s*->\s*true|"
                   r"class\s+\w*TrustAll\w*|new\s+X509TrustManager\s*\(\s*\)"),
                JAVA, ("hostname", "trust", "x509trustmanager"), description="Certificate or host-name validation is disabled or trivially overridden.", remediation=TLS_FIX),
    PatternRule("CIA-SEC-TLS-PHP-CURL", "cURL TLS verification disabled", "insecure_transport", "vulnerability", Severity.HIGH, Confidence.HIGH,
                Verification.POTENTIAL, "CWE-295", _r(r"CURLOPT_SSL_VERIFY(?:PEER\s*,\s*(?:false|0)|HOST\s*,\s*(?:false|0))", I), PHP, ("curlopt_ssl",),
                description="cURL TLS peer/host verification is disabled.", remediation=TLS_FIX),
    PatternRule("CIA-SEC-HTTP-PLAINTEXT", "Plain-text HTTP endpoint in configuration", "insecure_transport", "weakness", Severity.LOW, Confidence.LOW,
                Verification.HEURISTIC, "CWE-319",
                _r(r"(?i)(?:url|uri|endpoint|host|api|base|server|address|callback)[\w.\-]*[\"']?\s*[:=]\s*[\"']?http://(?!localhost|127\.|0\.0\.0\.0|\[::1\]|(?:www\.)?example\.|schemas\.|www\.w3\.org)"),
                CONFIG, ("http://",),
                description="A service endpoint is configured with unencrypted HTTP.", remediation="Use HTTPS (TLS) for all non-local endpoints."),
    # ---------------------------------------------------------------- debug / exposure
    PatternRule("CIA-SEC-DEBUG-DJANGO", "Django DEBUG = True in a settings module", "debug_exposure", "misconfiguration", Severity.MEDIUM, Confidence.HIGH,
                Verification.CONFIRMED, "CWE-489", _r(r"^\s*DEBUG\s*=\s*True\b"), PY, ("debug",), filename=_r(r"(^|/)settings(/[^/]+)?\.py$|(^|/)settings_?\w*\.py$"),
                description="DEBUG is literally set to True in a Django settings module; in production this leaks stack traces, settings and SQL.",
                remediation="Set DEBUG from the environment and default to False; use separate settings per environment."),
    PatternRule("CIA-SEC-DEBUG-FLASK", "Flask/Werkzeug debug server enabled", "debug_exposure", "misconfiguration", Severity.MEDIUM, Confidence.HIGH,
                Verification.CONFIRMED, "CWE-489", _r(r"\.run\s*\([^)]*debug\s*=\s*True"), PY, ("debug",),
                description="The application starts with debug=True. The Werkzeug debugger allows code execution if reachable.",
                remediation="Never enable the debugger outside local development; drive it from configuration."),
    PatternRule("CIA-SEC-DEBUG-ASPNET-ERRORS", "customErrors mode Off", "debug_exposure", "misconfiguration", Severity.MEDIUM, Confidence.HIGH,
                Verification.CONFIRMED, "CWE-209", _r(r"<customErrors\b[^>]*mode\s*=\s*\"Off\"", I), XMLISH, ("customerrors",),
                description="Detailed ASP.NET error pages are shown to remote users.", remediation="Use mode=\"RemoteOnly\" or \"On\" with a generic error page."),
    PatternRule("CIA-SEC-DEBUG-ASPNET-COMPILATION", "ASP.NET compilation debug=true", "debug_exposure", "misconfiguration", Severity.LOW, Confidence.HIGH,
                Verification.CONFIRMED, "CWE-489", _r(r"<compilation\b[^>]*debug\s*=\s*\"true\"", I), XMLISH, ("compilation",),
                description="Debug compilation is enabled in web.config (performance and information exposure).", remediation="Set debug=\"false\" for deployed configurations (use config transforms)."),
    PatternRule("CIA-SEC-DEBUG-ASPNET-TRACE", "ASP.NET tracing enabled", "debug_exposure", "misconfiguration", Severity.MEDIUM, Confidence.HIGH,
                Verification.CONFIRMED, "CWE-489", _r(r"<trace\b[^>]*enabled\s*=\s*\"true\"", I), XMLISH, ("trace",),
                description="Request tracing is enabled and may expose request details.", remediation="Disable tracing in deployed configurations."),
    PatternRule("CIA-SEC-DEBUG-DEVEXCEPTION", "Developer exception page without environment guard", "debug_exposure", "misconfiguration", Severity.LOW,
                Confidence.LOW, Verification.HEURISTIC, "CWE-209", _r(r"UseDeveloperExceptionPage\s*\("), CS, ("usedeveloperexceptionpage",),
                file_negative=_r(r"IsDevelopment|IsEnvironment\s*\("),
                description="UseDeveloperExceptionPage() is called and no environment check was found in the same file.", remediation="Wrap it in if (env.IsDevelopment())."),
    PatternRule("CIA-SEC-DEBUG-PHP-DISPLAY-ERRORS", "PHP display_errors enabled", "debug_exposure", "misconfiguration", Severity.LOW, Confidence.MEDIUM,
                Verification.CONFIRMED, "CWE-209", _r(r"display_errors[\"']?\s*(?:,|=)\s*[\"']?(?:1|on|true)\b", I), PHP | frozenset({"INI", "Config"}),
                ("display_errors",), description="PHP errors are displayed to users.", remediation="Set display_errors=Off in production and log errors instead."),
    PatternRule("CIA-SEC-DEBUG-SPRING-ACTUATOR", "All Spring Boot actuator endpoints exposed", "debug_exposure", "misconfiguration", Severity.MEDIUM,
                Confidence.HIGH, Verification.CONFIRMED, "CWE-200", _r(r"management\.endpoints\.web\.exposure\.include\s*[:=]\s*[\"']?\*|include\s*:\s*[\"']\*[\"']"),
                frozenset({"Properties", "YAML"}), ("include",), negative=_r(r"^\s*#"),
                description="Every actuator endpoint (env, heapdump, ...) is exposed over HTTP.", remediation="Expose only health/info, and protect the rest with authentication."),
    # ---------------------------------------------------------------- authentication / authorization
    PatternRule("CIA-SEC-AUTH-JWT-NOVERIFY", "JWT signature verification disabled", "weak_authentication", "vulnerability", Severity.HIGH, Confidence.HIGH,
                Verification.POTENTIAL, "CWE-347",
                _r(r"verify_signature[\"']?\s*:\s*False|jwt\.decode\s*\([^)]*verify\s*=\s*False|algorithms\s*[=:]\s*\[\s*[\"']none[\"']|"
                   r"parseUnsecuredClaims|ignoreExpiration\s*:\s*true|(?:ValidateIssuerSigningKey|RequireSignedTokens|RequireExpirationTime)\s*=\s*false", I),
                None, ("verify", "algorithms", "unsecured", "ignoreexpiration", "validateissuersigningkey", "requiresignedtokens", "requireexpirationtime"),
                description="Token signature or expiry validation is disabled, so forged or expired tokens may be accepted.",
                remediation="Always verify signature, algorithm (allow-list) and expiry of JWTs."),
    PatternRule("CIA-SEC-AUTH-CORS-CREDENTIALS", "CORS allows any origin together with credentials", "weak_authorization", "misconfiguration", Severity.MEDIUM,
                Confidence.MEDIUM, Verification.POTENTIAL, "CWE-942",
                _r(r"origin\s*:\s*(?:true|[\"']\*[\"'])[^}\n]*credentials\s*:\s*true|credentials\s*:\s*true[^}\n]*origin\s*:\s*(?:true|[\"']\*[\"'])|"
                   r"AllowAnyOrigin\(\)[^;\n]*AllowCredentials\(\)|AllowCredentials\(\)[^;\n]*AllowAnyOrigin\(\)|CORS_(?:ORIGIN_ALLOW_ALL|ALLOW_ALL_ORIGINS)\s*=\s*True", I),
                None, ("origin", "cors"), description="Any web origin may call the API (with credentials in some configurations).",
                remediation="Restrict allowed origins to an explicit list; never combine wildcard origins with credentials."),
    PatternRule("CIA-SEC-AUTH-CSRF-EXEMPT", "CSRF protection disabled", "weak_authorization", "weakness", Severity.LOW, Confidence.MEDIUM,
                Verification.HEURISTIC, "CWE-352", _r(r"@csrf_exempt|\.csrf\(\)\.disable\(\)|csrf\s*\(\s*\w*\s*->\s*\w*\.disable\(\)|\[IgnoreAntiforgeryToken\]|csrf\s*:\s*false", I),
                None, ("csrf", "antiforgery"), description="CSRF protection is disabled for a view/controller or globally.",
                remediation="Keep CSRF protection on for cookie-authenticated, state-changing endpoints."),
    PatternRule("CIA-SEC-AUTH-ALLOW-ANONYMOUS", "[AllowAnonymous] endpoint", "weak_authorization", "weakness", Severity.INFO, Confidence.HIGH,
                Verification.HEURISTIC, "CWE-284", _r(r"\[AllowAnonymous\]"), CS, ("allowanonymous",),
                description="The action/controller is reachable without authentication (often intended - review).", remediation="Confirm the endpoint must be public."),
    PatternRule("CIA-SEC-AUTH-PERMITALL", "All requests permitted (Spring Security)", "weak_authorization", "misconfiguration", Severity.MEDIUM,
                Confidence.MEDIUM, Verification.POTENTIAL, "CWE-284", _r(r"anyRequest\(\)\s*\.\s*permitAll\(\)"), JAVA, ("permitall",),
                description="The security configuration permits every request without authentication.", remediation="Require authentication by default and open specific paths explicitly."),
    # improper authentication (CWE-287)
    PatternRule("CIA-SEC-AUTH-DRF-NO-AUTHN", "DRF view disables authentication (authentication_classes = [])", "weak_authentication", "weakness",
                Severity.MEDIUM, Confidence.MEDIUM, Verification.POTENTIAL, "CWE-287",
                _r(r"authentication_classes\s*=\s*[\[\(]\s*[\]\)]"), PY, ("authentication_classes",),
                description="The view/viewset sets no authentication classes, so requests are processed without authenticating the caller.",
                remediation="Use a real authenticator (or keep the project default); never set authentication_classes to empty on protected views."),
    PatternRule("CIA-SEC-AUTH-HARDCODED-CRED", "Credential compared against a hard-coded literal", "weak_authentication", "weakness",
                Severity.MEDIUM, Confidence.MEDIUM, Verification.HEURISTIC, "CWE-287",
                _r(r"(?<![\w.])(?:password|passwd|pwd|secret|token|api[_-]?key|apikey)\s*===?\s*[\"'][^\"']{3,}[\"']|"
                   r"[\"'][^\"']{3,}[\"']\s*===?\s*(?:password|passwd|pwd|secret|token|api[_-]?key|apikey)\b|"
                   r"(?:password|passwd|pwd|secret|token)\w*\.equals\s*\(\s*[\"'][^\"']{3,}[\"']", I),
                PY | JS | PHP | JAVA, ("password", "passwd", "pwd", "secret", "token", "apikey", "api_key", "equals"),
                negative=_r(r"os\.environ|getenv|process\.env|\bconfig\b|settings\.|request\.|\$_|==\s*[\"'][\"']"),
                description="A password/token/key is compared against a string literal in code - a backdoor or hard-coded authentication secret.",
                remediation="Verify credentials against a secure store with a constant-time comparison; never embed secrets in source."),
    PatternRule("CIA-SEC-AUTH-ACTUATOR-OPEN", "Management endpoints exposed without authentication", "weak_authentication", "misconfiguration",
                Severity.MEDIUM, Confidence.MEDIUM, Verification.POTENTIAL, "CWE-306",
                _r(r"management\.security\.enabled\s*[=:]\s*false|management\.endpoints\.web\.exposure\.include\s*[=:]\s*[\"']?\s*\*", I),
                CONFIG, ("management",),
                description="Spring Boot management/actuator endpoints are exposed by wildcard or have security disabled, reaching sensitive functions without authentication.",
                remediation="Expose only the endpoints you need and secure them; never disable management security in production."),
    # missing / incorrect authorization (CWE-862 / CWE-863)
    PatternRule("CIA-SEC-AUTHZ-DRF-ALLOWANY", "DRF view authorizes any user (AllowAny / no permission)", "weak_authorization", "weakness",
                Severity.MEDIUM, Confidence.MEDIUM, Verification.POTENTIAL, "CWE-862",
                _r(r"permission_classes\s*=\s*[\[\(]\s*(?:AllowAny\b\s*,?\s*)?[\]\)]"), PY, ("permission_classes",),
                description="The view uses AllowAny (or empty) permission classes, so every caller - authenticated or not - is authorized.",
                remediation="Require an explicit permission (e.g. IsAuthenticated or an object-level permission) on non-public views."),
    PatternRule("CIA-SEC-AUTHZ-SPRING-WILDCARD-PERMITALL", "Whole-application path matcher permits all requests (Spring Security)", "weak_authorization",
                "misconfiguration", Severity.MEDIUM, Confidence.MEDIUM, Verification.POTENTIAL, "CWE-862",
                _r(r"(?:antMatchers|requestMatchers|mvcMatchers)\s*\(\s*[\"']/\*\*[\"']\s*\)\s*\.\s*permitAll\(\)"), JAVA, ("permitall",),
                description="A whole-application (\"/**\") path matcher is permitted to all users, exposing every endpoint without authorization.",
                remediation="Scope permitAll() to specific public paths and require authentication for the rest."),
    PatternRule("CIA-SEC-AUTHZ-PREAUTH-ALWAYS-TRUE", "Authorization annotation grants everyone (@PreAuthorize permitAll/true)", "weak_authorization",
                "weakness", Severity.MEDIUM, Confidence.MEDIUM, Verification.POTENTIAL, "CWE-863",
                _r(r"@(?:PreAuthorize|PostAuthorize|PreFilter)\s*\(\s*[\"']\s*(?:permitAll(?:\(\))?|true)\s*[\"']\s*\)", I), JAVA,
                ("preauthorize", "postauthorize", "prefilter"),
                description="A method-security annotation authorizes every caller (permitAll/true), so its access check is ineffective.",
                remediation="Express a real authority/role rule (e.g. hasRole('ADMIN')) instead of an always-true expression."),
    # ---------------------------------------------------------------- privilege management (CWE-269)
    PatternRule("CIA-SEC-PRIV-CLIENT-ROLE", "Privilege/role attribute set from request input", "privilege_management", "vulnerability",
                Severity.HIGH, Confidence.MEDIUM, Verification.POTENTIAL, "CWE-269",
                _r(r"\.(?:is_admin|is_staff|is_superuser|isAdmin|is_root|role|user_type|access_level|privilege)\s*=\s*(?!=)\s*"
                   r"(?:request\b|req\.(?:body|query|params)|\$_(?:GET|POST|REQUEST))", I),
                PY | JS | PHP, ("is_admin", "is_staff", "is_superuser", "isadmin", "role", "user_type", "access_level", "privilege"),
                description=PRIV_DESC, remediation=PRIV_FIX),
    PatternRule("CIA-SEC-PRIV-MASS-ASSIGN", "Model created/updated from request input by mass assignment", "privilege_management", "weakness",
                Severity.MEDIUM, Confidence.MEDIUM, Verification.POTENTIAL, "CWE-269",
                _r(r"\.(?:objects\.)?(?:create|update|save)\s*\(\s*\*\*\s*request\.(?:POST|GET|data|query_params)"), PY, ("create", "update", "save"),
                description="A model is populated from **request data with no field allow-list, so a caller can set protected fields (e.g. is_admin). " + PRIV_DESC,
                remediation=PRIV_FIX),
    # ---------------------------------------------------------------- insecure permissions (CWE-276)
    PatternRule("CIA-SEC-PERM-WORLD-WRITABLE", "World-writable permissions / permissive umask", "insecure_permissions", "weakness",
                Severity.MEDIUM, Confidence.MEDIUM, Verification.POTENTIAL, "CWE-276",
                _r(r"os\.chmod\s*\([^)]*,\s*0o?[0-7]{0,2}[2367]\b|os\.umask\s*\(\s*0+\s*\)|"
                   r"\bchmod\s+(?:-R\s+)?(?:0?[0-7]{2}[2367]|[ugoa]*\+w|o\+w|a\+w)\b"),
                PY | frozenset({"Shell", "Dockerfile"}), ("chmod", "umask"),
                description=PERM_DESC, remediation=PERM_FIX),
    PatternRule("CIA-SEC-PERM-EVERYONE", "Everyone/world granted write or full control", "insecure_permissions", "weakness",
                Severity.MEDIUM, Confidence.MEDIUM, Verification.POTENTIAL, "CWE-276",
                _r(r"FileSystemAccessRule\s*\(\s*[\"']Everyone[\"'][^)]*(?:FullControl|Modify|Write)|"
                   r"\.setWritable\s*\(\s*true\s*,\s*false\s*\)|\.setReadable\s*\(\s*true\s*,\s*false\s*\)|"
                   r"PosixFilePermissions\.fromString\s*\(\s*[\"'][rwx-]{7}w[rwx-]?[\"']", I),
                CS | JAVA, ("everyone", "setwritable", "setreadable", "posixfilepermissions"),
                description=PERM_DESC, remediation=PERM_FIX),
    # ---------------------------------------------------------------- XSS / output encoding
    PatternRule("CIA-SEC-XSS-RAW-HTML", "Unencoded HTML output", "xss", "weakness", Severity.MEDIUM, Confidence.LOW, Verification.HEURISTIC, "CWE-79",
                _r(r"\.innerHTML\s*=\s*(?![\"'`]\s*[;\"'`]|[\"'][^\"'+$`]*[\"']\s*;)|dangerouslySetInnerHTML|document\.write\s*\(|@Html\.Raw\s*\(|\{!!\s*\$|\|\s*safe\b|mark_safe\s*\(|v-html\s*="),
                JS | CS | PHP | PY | frozenset({"Razor", "Twig", "HTML", "Handlebars"}), ("innerhtml", "dangerouslysetinnerhtml", "document.write", "html.raw", "{!!", "safe", "v-html"),
                description="Data is written into HTML without automatic encoding; if it contains user input this is an XSS candidate.",
                remediation="Use the framework's auto-escaping, or sanitise with a vetted HTML sanitiser."),
    PatternRule("CIA-SEC-XSS-PHP-ECHO", "Request input echoed without output encoding", "xss", "vulnerability", Severity.HIGH, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-79",
                _r(r"\b(?:echo|print)\b[^;\n]*\$_(?:GET|POST|REQUEST|COOKIE)\b", I), PHP, ("echo", "print"),
                negative=_r(r"htmlspecialchars|htmlentities|urlencode|rawurlencode|strip_tags|intval|floatval|filter_var|\((?:int|float)\)", I),
                description="Request input ($_GET/$_POST/...) is echoed straight into the response without HTML encoding - a reflected XSS candidate.",
                remediation="Encode output with htmlspecialchars()/htmlentities() (or a template engine's auto-escaping) before echoing user input."),
    # ---------------------------------------------------------------- XML
    PatternRule("CIA-SEC-XXE", "XML parser configured to resolve external entities / DTDs", "xxe", "vulnerability", Severity.HIGH, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-611",
                _r(r"DtdProcessing\s*=\s*DtdProcessing\.Parse|XmlResolver\s*=\s*new\s+XmlUrlResolver|resolve_entities\s*=\s*True|LIBXML_NOENT|setExpandEntityReferences\s*\(\s*true", I),
                CODE, ("dtdprocessing", "xmlresolver", "resolve_entities", "libxml_noent", "expandentity"),
                description="The XML parser resolves external entities or processes DTDs; untrusted XML can read local files or trigger SSRF.",
                remediation="Disable DTD processing and external entity resolution (or use defusedxml/secure defaults)."),
    # ---------------------------------------------------------------- C/C++ format string & dangerous functions
    # NOTE: these are pattern/banned-API lints, NOT buffer-bounds analysis. CIA still performs no memory-safety
    # analysis, so out-of-bounds read/write (CWE-125/787), use-after-free (CWE-416) etc. remain out of scope.
    PatternRule("CIA-SEC-FORMAT-STRING-C", "printf-family called with a non-literal format string", "format_string", "vulnerability",
                Severity.HIGH, Confidence.MEDIUM, Verification.POTENTIAL, "CWE-134",
                _r(r"\b(?:printf|vprintf)\s*\((?!\s*[\"'])|\b(?:fprintf|vfprintf|sprintf|dprintf|syslog)\s*\([^,)]+,(?!\s*[\"'])|"
                   r"\bsnprintf\s*\([^,)]+,[^,)]+,(?!\s*[\"'])"),
                C_CPP, ("printf", "syslog"),
                description=FMT_DESC, remediation=FMT_FIX),
    PatternRule("CIA-SEC-DANGEROUS-FUNC-C", "Use of an unbounded C string function", "dangerous_function", "weakness",
                Severity.MEDIUM, Confidence.MEDIUM, Verification.HEURISTIC, "CWE-676",
                _r(r"\b(?:gets|strcpy|strcat|stpcpy|sprintf|vsprintf)\s*\(|\bscanf\s*\(\s*\"[^\"]*%s"),
                C_CPP, ("gets", "strcpy", "strcat", "stpcpy", "sprintf", "scanf"),
                description=DANGER_DESC, remediation=DANGER_FIX),
    # ---------------------------------------------------------------- Dockerfile
    PatternRule("CIA-SEC-DOCKER-USER-ROOT", "Container runs as root (USER root)", "container", "misconfiguration", Severity.MEDIUM, Confidence.HIGH,
                Verification.CONFIRMED, "CWE-250", _r(r"^\s*USER\s+(?:root|0)(?::\S+)?\s*$", I), DOCKERFILE, ("user",),
                description="The image explicitly switches to the root user.", remediation="Create and switch to an unprivileged user for the final stage."),
    PatternRule("CIA-SEC-DOCKER-ADD-URL", "ADD with a remote URL", "container", "weakness", Severity.MEDIUM, Confidence.HIGH, Verification.POTENTIAL, "CWE-829",
                _r(r"^\s*ADD\s+(?:--\S+\s+)*https?://", I), DOCKERFILE, ("add",),
                description="Remote content is downloaded at build time without integrity verification.", remediation="Download with a pinned checksum (RUN curl + sha256sum) or COPY a vetted artifact."),
    PatternRule("CIA-SEC-DOCKER-CURL-PIPE-SH", "Remote script piped into a shell", "container", "weakness", Severity.MEDIUM, Confidence.HIGH,
                Verification.POTENTIAL, "CWE-494", _r(r"(?:curl|wget)\b[^|;&]*\|\s*(?:sudo\s+)?(?:ba|z|k)?sh\b", I), DOCKERFILE | frozenset({"Shell", "PowerShell"}),
                ("curl", "wget"), description="A downloaded script is executed without integrity verification.", remediation="Download, verify a checksum/signature, then execute."),
    PatternRule("CIA-SEC-DOCKER-SECRET-ENV", "Secret passed through ENV/ARG", "container", "secret", Severity.HIGH, Confidence.MEDIUM,
                Verification.POTENTIAL, "CWE-538",
                _r(r"^\s*(?:ENV|ARG)\s+\w*(?:PASSWORD|PASSWD|SECRET|TOKEN|API_?KEY|ACCESS_?KEY|PRIVATE_?KEY)\w*(?:\s*=\s*|\s+)(?![\"']?\$)[\"']?[^\s\"'$]{4,}", I),
                DOCKERFILE, ("env", "arg"), description="A secret-like value is baked into the image (ENV/ARG values persist in image metadata/layers).",
                remediation="Use BuildKit secrets (RUN --mount=type=secret) or runtime secret injection."),
    PatternRule("CIA-SEC-DOCKER-CHMOD-777", "World-writable permissions", "container", "weakness", Severity.LOW, Confidence.HIGH, Verification.CONFIRMED,
                "CWE-732", _r(r"\bchmod\s+(?:-R\s+)?0?777\b"), DOCKERFILE | frozenset({"Shell"}), ("chmod",),
                description="Files are made world-writable.", remediation="Grant the minimal permissions required."),
    # ---------------------------------------------------------------- Compose / Kubernetes
    PatternRule("CIA-SEC-CONTAINER-PRIVILEGED", "Privileged container", "container", "misconfiguration", Severity.HIGH, Confidence.HIGH,
                Verification.CONFIRMED, "CWE-250", _r(r"^\s*-?\s*privileged\s*:\s*true\b", I), YAML, ("privileged",),
                description="The container runs privileged, i.e. with near-host-level access.", remediation="Remove privileged mode; grant only the specific capabilities needed."),
    PatternRule("CIA-SEC-CONTAINER-DOCKER-SOCK", "Docker socket mounted into a container", "container", "misconfiguration", Severity.HIGH, Confidence.HIGH,
                Verification.CONFIRMED, "CWE-250", _r(r"/var/run/docker\.sock"), YAML, ("docker.sock",),
                description="Mounting the Docker socket gives the container control of the host's Docker daemon (root-equivalent).",
                remediation="Avoid mounting docker.sock; use a restricted API proxy if unavoidable."),
    PatternRule("CIA-SEC-CONTAINER-HOST-NAMESPACE", "Host network/PID namespace shared", "container", "misconfiguration", Severity.MEDIUM, Confidence.HIGH,
                Verification.CONFIRMED, "CWE-250", _r(r"^\s*(?:network_mode\s*:\s*[\"']?host|pid\s*:\s*[\"']?host|hostNetwork\s*:\s*true|hostPID\s*:\s*true)\b", I), YAML,
                ("host",), description="The container shares the host's network or process namespace.", remediation="Use isolated namespaces unless strictly required."),
    PatternRule("CIA-SEC-CONTAINER-PRIV-ESC", "Privilege escalation / root user allowed (Kubernetes)", "container", "misconfiguration", Severity.MEDIUM,
                Confidence.HIGH, Verification.CONFIRMED, "CWE-250", _r(r"^\s*(?:allowPrivilegeEscalation\s*:\s*true|runAsUser\s*:\s*0|runAsNonRoot\s*:\s*false)\b", I), YAML,
                ("allowprivilegeescalation", "runasuser", "runasnonroot"), description="The pod security context allows root or privilege escalation.",
                remediation="Set runAsNonRoot: true and allowPrivilegeEscalation: false."),
    PatternRule("CIA-SEC-CONTAINER-SYS-ADMIN", "SYS_ADMIN capability added", "container", "misconfiguration", Severity.MEDIUM, Confidence.HIGH,
                Verification.CONFIRMED, "CWE-250", _r(r"\bSYS_ADMIN\b"), YAML, ("sys_admin",),
                description="CAP_SYS_ADMIN is close to full root on the host.", remediation="Drop SYS_ADMIN; add only narrowly scoped capabilities."),
]

RULES_BY_ID = {r.rule_id: r for r in RULES}


def rules_for(language: str | None, rel_path_lower: str) -> list[PatternRule]:
    out = []
    for r in RULES:
        if r.languages is not None and (language is None or language not in r.languages):
            continue
        if r.filename is not None and not r.filename.search(rel_path_lower):
            continue
        out.append(r)
    return out


# Procedural Dockerfile checks (implemented in cia.security.scanner, metadata kept here).
DOCKER_UNPINNED_BASE = PatternRule(
    "CIA-SEC-DOCKER-UNPINNED-BASE", "Base image not pinned (latest / no tag)", "container", "weakness", Severity.LOW, Confidence.HIGH,
    Verification.CONFIRMED, "CWE-1357", _r(r"$^"), DOCKERFILE,
    description="The base image uses ':latest' or no tag, so builds are not reproducible and may pull unexpected versions.",
    remediation="Pin base images to a version tag and preferably a digest.",
)

DOCKER_NO_USER = PatternRule(
    "CIA-SEC-DOCKER-NO-USER", "Container image has no USER instruction (runs as root)", "container", "misconfiguration", Severity.LOW, Confidence.MEDIUM,
    Verification.HEURISTIC, "CWE-250", _r(r"$^"), DOCKERFILE,
    description="No USER instruction was found, so the container process runs as root unless the base image sets a user.",
    remediation="Add a non-root USER to the final build stage.",
)
