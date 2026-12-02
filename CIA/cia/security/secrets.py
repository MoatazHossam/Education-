"""Hard-coded secret detection (credentials, tokens, keys, connection strings).

Design:
* Specific token formats (AWS, GitHub, Slack, ...) are matched first; the generic
  "credential-like key = value" rules skip any span already claimed by a specific rule.
* Placeholder / reference values (``changeme``, ``${VAR}``, ``os.environ[...]``, ``<password>``,
  AWS documentation examples ...) are filtered out.
* The raw secret value never leaves this module: callers receive the masked evidence line and a keyed
  HMAC fingerprint (see ``cia.core.masking``).
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field

from cia.core.constants import Confidence, Severity, Verification

CWE_HARDCODED = "CWE-798"


@dataclass(frozen=True)
class SecretRule:
    rule_id: str
    title: str
    regex: re.Pattern[str]
    group: int | str
    kind: str
    severity: str
    confidence: str
    verification: str = Verification.POTENTIAL
    keywords: tuple[str, ...] = ()
    min_entropy: float | None = None
    min_length: int = 0
    description: str = ""
    remediation: str = "Remove the value from source control, rotate/revoke it, and load it from a secret store or environment variable at runtime."
    cwe: str = CWE_HARDCODED


@dataclass
class SecretMatch:
    rule: SecretRule
    value: str
    start: int
    end: int
    severity: str
    confidence: str
    extra: dict = field(default_factory=dict)


def shannon_entropy(value: str) -> float:
    if not value:
        return 0.0
    counts = Counter(value)
    n = len(value)
    return -sum((c / n) * math.log2(c / n) for c in counts.values())


_R = re.compile

SPECIFIC_RULES: list[SecretRule] = [
    SecretRule(
        "CIA-SEC-SECRET-PRIVATE-KEY",
        "Private key material in source",
        _R(r"-----BEGIN ((?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED |SSH2 )?PRIVATE KEY(?: BLOCK)?)-----"),
        1,
        "private_key",
        Severity.CRITICAL,
        Confidence.HIGH,
        Verification.CONFIRMED,
        keywords=("private key",),
        description="A PEM/OpenSSH/PGP private key block is present in the file (key material confirmed by its header). Whether the key is still in use is unknown.",
        remediation="Remove the key from the repository and its history, revoke/rotate it, and distribute keys through a secret manager or key vault.",
    ),
    SecretRule(
        "CIA-SEC-SECRET-AWS-ACCESS-KEY",
        "AWS access key ID",
        _R(r"(?<![A-Z0-9])((?:AKIA|ASIA|AGPA|AIDA|AROA|ANPA|ANVA|AIPA)[0-9A-Z]{16})(?![A-Z0-9])"),
        1,
        "aws_access_key_id",
        Severity.HIGH,
        Confidence.HIGH,
        keywords=("akia", "asia", "agpa", "aida", "aroa", "anpa", "anva", "aipa"),
        description="An AWS access key identifier was found. On its own it is not a secret, but it identifies a credential pair that may be exposed nearby.",
    ),
    SecretRule(
        "CIA-SEC-SECRET-AWS-SECRET-KEY",
        "AWS secret access key",
        _R(r"(?i)aws.{0,24}?(?:secret|sk|private).{0,24}?[\"']?\s*[:=]>?\s*[\"']?([A-Za-z0-9/+=]{40})(?![A-Za-z0-9/+=])"),
        1,
        "aws_secret_access_key",
        Severity.CRITICAL,
        Confidence.HIGH,
        keywords=("aws",),
        min_entropy=3.5,
        description="A 40-character value assigned to an AWS secret-key style variable.",
    ),
    SecretRule(
        "CIA-SEC-SECRET-GITHUB-TOKEN",
        "GitHub token",
        _R(r"\b((?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,255}|github_pat_[A-Za-z0-9_]{22,255})\b"),
        1,
        "github_token",
        Severity.CRITICAL,
        Confidence.HIGH,
        keywords=("ghp_", "gho_", "ghu_", "ghs_", "ghr_", "github_pat_"),
    ),
    SecretRule(
        "CIA-SEC-SECRET-GITLAB-TOKEN",
        "GitLab personal access token",
        _R(r"\b(glpat-[A-Za-z0-9_\-]{20,})\b"),
        1,
        "gitlab_token",
        Severity.CRITICAL,
        Confidence.HIGH,
        keywords=("glpat-",),
    ),
    SecretRule(
        "CIA-SEC-SECRET-SLACK-TOKEN",
        "Slack token",
        _R(r"\b(xox[abposr]-[A-Za-z0-9-]{10,})\b"),
        1,
        "slack_token",
        Severity.HIGH,
        Confidence.HIGH,
        keywords=("xox",),
    ),
    SecretRule(
        "CIA-SEC-SECRET-SLACK-WEBHOOK",
        "Slack incoming webhook URL",
        _R(r"(https://hooks\.slack\.com/services/T[A-Za-z0-9_]{6,}/B[A-Za-z0-9_]{6,}/[A-Za-z0-9_]{12,})"),
        1,
        "slack_webhook",
        Severity.MEDIUM,
        Confidence.HIGH,
        keywords=("hooks.slack.com",),
    ),
    SecretRule(
        "CIA-SEC-SECRET-STRIPE-LIVE",
        "Stripe live secret/restricted key",
        _R(r"\b((?:sk|rk)_live_[A-Za-z0-9]{20,})\b"),
        1,
        "stripe_key",
        Severity.CRITICAL,
        Confidence.HIGH,
        keywords=("_live_",),
    ),
    SecretRule(
        "CIA-SEC-SECRET-STRIPE-TEST",
        "Stripe test secret key",
        _R(r"\b(sk_test_[A-Za-z0-9]{20,})\b"),
        1,
        "stripe_test_key",
        Severity.LOW,
        Confidence.HIGH,
        keywords=("sk_test_",),
        description="A Stripe test-mode key (no access to live payments, but still a credential).",
    ),
    SecretRule(
        "CIA-SEC-SECRET-GOOGLE-API-KEY",
        "Google API key",
        _R(r"\b(AIza[0-9A-Za-z_\-]{35})(?![0-9A-Za-z_\-])"),
        1,
        "google_api_key",
        Severity.HIGH,
        Confidence.HIGH,
        keywords=("aiza",),
    ),
    SecretRule(
        "CIA-SEC-SECRET-AZURE-STORAGE-KEY",
        "Azure storage account key",
        _R(r"(?i)AccountKey\s*=\s*([A-Za-z0-9+/]{60,}={0,2})"),
        1,
        "azure_storage_key",
        Severity.CRITICAL,
        Confidence.HIGH,
        keywords=("accountkey",),
    ),
    SecretRule(
        "CIA-SEC-SECRET-AZURE-SAS",
        "Azure shared access signature",
        _R(r"(?i)[?&;]sig=([A-Za-z0-9%+/]{30,}={0,2})"),
        1,
        "azure_sas",
        Severity.MEDIUM,
        Confidence.MEDIUM,
        keywords=("sig=",),
    ),
    SecretRule(
        "CIA-SEC-SECRET-SENDGRID",
        "SendGrid API key",
        _R(r"\b(SG\.[A-Za-z0-9_\-]{22}\.[A-Za-z0-9_\-]{43})\b"),
        1,
        "sendgrid_key",
        Severity.HIGH,
        Confidence.HIGH,
        keywords=("sg.",),
    ),
    SecretRule(
        "CIA-SEC-SECRET-TWILIO",
        "Twilio API key",
        _R(r"(?i)twilio.{0,40}?\b(SK[0-9a-fA-F]{32})\b"),
        1,
        "twilio_key",
        Severity.HIGH,
        Confidence.MEDIUM,
        keywords=("twilio",),
    ),
    SecretRule(
        "CIA-SEC-SECRET-NPM-TOKEN",
        "npm access token",
        _R(r"\b(npm_[A-Za-z0-9]{36})\b"),
        1,
        "npm_token",
        Severity.HIGH,
        Confidence.HIGH,
        keywords=("npm_",),
    ),
    SecretRule(
        "CIA-SEC-SECRET-NPMRC-AUTH",
        "npm registry auth token in .npmrc",
        _R(r"(?i)_auth(?:Token)?\s*=\s*([^\s\"'$]{16,})"),
        1,
        "npm_auth",
        Severity.HIGH,
        Confidence.MEDIUM,
        keywords=("_auth",),
    ),
    SecretRule(
        "CIA-SEC-SECRET-PYPI-TOKEN",
        "PyPI upload token",
        _R(r"\b(pypi-AgEIcHlwaS5vcmc[A-Za-z0-9_\-]{50,})\b"),
        1,
        "pypi_token",
        Severity.HIGH,
        Confidence.HIGH,
        keywords=("pypi-",),
    ),
    SecretRule(
        "CIA-SEC-SECRET-ANTHROPIC-KEY",
        "Anthropic API key",
        _R(r"\b(sk-ant-[A-Za-z0-9_\-]{20,})"),
        1,
        "anthropic_key",
        Severity.CRITICAL,
        Confidence.HIGH,
        keywords=("sk-ant-",),
    ),
    SecretRule(
        "CIA-SEC-SECRET-OPENAI-KEY",
        "OpenAI-style API key",
        _R(r"(?<![A-Za-z0-9_\-])(sk-(?!ant-)(?:proj-|svcacct-|admin-)?[A-Za-z0-9_\-]{32,})"),
        1,
        "openai_key",
        Severity.CRITICAL,
        Confidence.MEDIUM,
        keywords=("sk-",),
        min_entropy=3.5,
        description="A value with the 'sk-' prefix used by OpenAI-style API keys. The prefix is shared by other vendors; confirm the issuer.",
    ),
    SecretRule(
        "CIA-SEC-SECRET-JWT",
        "JSON Web Token",
        _R(r"\b(eyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,})"),
        1,
        "jwt",
        Severity.MEDIUM,
        Confidence.MEDIUM,
        keywords=("eyj",),
        description="A signed JWT is embedded in the file. It may be an expired or test token; if valid it grants the access encoded in its claims.",
    ),
    SecretRule(
        "CIA-SEC-SECRET-CONNECTION-STRING",
        "Connection string with embedded password",
        _R(
            r"(?i)(?:server|data source|host|address|addr|network address|initial catalog|database|uid|user id)\s*=[^;\"']{1,200};"
            r"(?:[^;\"']*;){0,8}?\s*(?:password|pwd)\s*=\s*([^;\"'\s]{3,200})"
        ),
        1,
        "connection_string_password",
        Severity.HIGH,
        Confidence.HIGH,
        keywords=("password", "pwd"),
        description="A database connection string contains an inline password.",
        remediation="Use integrated authentication / managed identity, or load the password from a secret store; rotate the exposed password.",
    ),
    SecretRule(
        "CIA-SEC-SECRET-URL-CREDENTIALS",
        "Credentials embedded in URL",
        _R(r"\b(?:[a-z][a-z0-9+.\-]{1,20})://([^:/\s@'\"<>]{1,64}):([^@/\s'\"<>]{3,128})@[A-Za-z0-9.\-_\[\]]+"),
        2,
        "url_password",
        Severity.HIGH,
        Confidence.MEDIUM,
        keywords=("://",),
        description="A URL (database, broker, HTTP, JDBC ...) carries a user name and password.",
    ),
]

# Generic "credential-like name = literal value" rules.
_KEY_WORDS = (
    r"password|passwd|passphrase|pwd|secret|api[_\-.]?key|apikey|access[_\-.]?key|access[_\-.]?token|auth[_\-.]?token|"
    r"client[_\-.]?secret|private[_\-.]?key|secret[_\-.]?key|signing[_\-.]?key|encryption[_\-.]?key|bearer|token"
)
GENERIC_QUOTED = _R(
    r"(?i)(?P<key>[\w.\-\[\]]{0,40}?(?:" + _KEY_WORDS + r")[\w.\-\]]{0,40})[\"'\]]?\s*(?::=|=>|==|[:=])\s*(?P<q>[\"'`])(?P<val>[^\"'`\s]{4,200})(?P=q)"
)
GENERIC_UNQUOTED = _R(
    r"(?i)^\s*(?:export\s+|set\s+|setx\s+)?(?P<key>[\w.\-]{0,40}?(?:" + _KEY_WORDS + r")[\w.\-]{0,40})\s*[:=]\s*(?P<val>[^\s#\"'`;]{4,200})\s*(?:#.*)?$"
)
XML_KEY_VALUE = _R(
    r"(?i)key\s*=\s*\"(?P<key>[^\"]{0,60}?(?:" + _KEY_WORDS + r")[^\"]{0,60})\"\s+value\s*=\s*\"(?P<val>[^\"]{4,200})\""
)
XML_ELEMENT = _R(r"(?i)<(?P<key>[\w.\-]{0,40}?(?:password|secret|apikey|api_key|token)[\w.\-]{0,40})>(?P<val>[^<\s]{4,200})</(?P=key)>")

_KEYWORD_RE = _R(r"(?i)(?:" + _KEY_WORDS + r")")
_QUOTED_TAIL = _R(r"[\"'\]]?\s*(?::=|=>|==|[:=])\s*(?P<q>[\"'`])(?P<val>[^\"'`\s]{4,200})(?P=q)")
_UNQUOTED_PREFIX = _R(r"\s*(?:export\s+|set\s+|setx\s+)?", re.IGNORECASE)
_UNQUOTED_TAIL = _R(r"\s*[:=]\s*(?P<val>[^\s#\"'`;]{4,200})\s*(?:#.*)?$")

UNQUOTED_LANGUAGES = {"Dotenv", "Properties", "INI", "Config", "YAML", "TOML", "Shell", "PowerShell", "Batch", "Dockerfile", "Text", "Makefile"}

PLACEHOLDER_SUBSTRINGS = (
    "changeme", "change_me", "change-me", "changeit", "example", "dummy", "sample", "placeholder", "your_", "your-", "yourpass",
    "replace", "redacted", "xxxx", "****", "....", "<", ">", "${", "{{", "}}", "$(", "%(", "#{", "@@", "todo", "fixme",
    "insert", "enter_", "notset", "not_set", "not-set", "none", "null", "undefined", "fake", "mock", "secret_here", "here>",
    "_here", "-here", "foobar", "lorem", "1234567890abcdef",
)
REFERENCE_PREFIXES = (
    "os.environ", "os.getenv", "getenv", "process.env", "env.", "env(", "environ", "config.", "config[", "configuration[",
    "settings.", "self.", "this.", "$", "%", "@", "&", "*", "vault:", "secret:", "arn:aws:secretsmanager", "keyvault",
    "{", "[", "(", "!", "ref(", "secrets.", "context.", "params.", "args.", "request.", "req.", "input(",
)
WEAK_DEFAULTS = {"password", "passw0rd", "admin", "administrator", "root", "123456", "12345678", "secret", "pass", "test",
                 "guest", "qwerty", "letmein", "welcome", "default", "sa", "postgres", "mysql", "oracle", "toor"}
NON_SECRET_KEY_HINTS = ("_path", "_file", "_url_template", "_name", "_label", "_field", "_length", "_len", "_min", "_max",
                        "_policy", "_type", "_hint", "_prompt", "_placeholder", "_regex", "_pattern", "_header", "_param",
                        "_column", "_expiry", "_expires", "_timeout", "_ttl", "_format", "_rule", "_dir", "_endpoint",
                        "_reset", "_confirm", "_strength", "_hash_algorithm", "_cost", "_rounds", "_chars", "_count", "_id")
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)+(\(\))?$")


def is_placeholder(value: str) -> bool:
    v = value.strip().strip("\"'`")
    low = v.lower()
    if len(v) < 4:
        return True
    if any(s in low for s in PLACEHOLDER_SUBSTRINGS):
        return True
    if low.startswith(REFERENCE_PREFIXES):
        return True
    if "EXAMPLE" in v:  # AWS documentation keys, e.g. ...EXAMPLE
        return True
    if len(set(v)) <= 2:  # "aaaaaaa", "********", "00000000"
        return True
    if _IDENTIFIER_RE.match(v):  # code reference such as settings.DB_PASSWORD
        return True
    return False


def _key_is_noise(key: str) -> bool:
    low = key.lower()
    return any(low.endswith(h) or (h + ".") in low for h in NON_SECRET_KEY_HINTS)


_PREFILTER = re.compile(
    "|".join(
        re.escape(k)
        for k in sorted(
            {kw for r in SPECIFIC_RULES for kw in r.keywords}
            | {"pass", "pwd", "secret", "key", "token", "bearer", "credential", "auth"},
            key=len,
            reverse=True,
        )
    )
)


_SPECIFIC_KWS = sorted({kw for r in SPECIFIC_RULES for kw in r.keywords}, key=len, reverse=True)
_SPECIFIC_KW_RE = re.compile("|".join(re.escape(k) for k in _SPECIFIC_KWS))
# A found keyword also "contains" every shorter keyword that is a substring of it.
_KW_CLOSURE = {k: {j for j in _SPECIFIC_KWS if j in k} for k in _SPECIFIC_KWS}


def line_may_contain_secret(lower_line: str) -> bool:
    return _PREFILTER.search(lower_line) is not None


def find_secrets(line: str, lower: str, language: str | None) -> list[SecretMatch]:
    """All secret matches in one line (specific first, then generic on unclaimed spans)."""
    out: list[SecretMatch] = []
    claimed: list[tuple[int, int]] = []

    def overlaps(a: int, b: int) -> bool:
        return any(a < e and s < b for s, e in claimed)

    present: set[str] = set()
    for k in _SPECIFIC_KW_RE.findall(lower):
        present |= _KW_CLOSURE[k]
    for rule in SPECIFIC_RULES:
        if rule.keywords and present.isdisjoint(rule.keywords):
            continue
        for m in rule.regex.finditer(line):
            value = m.group(rule.group)
            if not value:
                continue
            s, e = m.span(rule.group)
            if overlaps(s, e):
                continue
            if rule.rule_id == "CIA-SEC-SECRET-PRIVATE-KEY":
                sev = Severity.HIGH if "ENCRYPTED" in value else rule.severity
                out.append(SecretMatch(rule, value, s, e, sev, rule.confidence, {"key_type": value}))
                claimed.append((m.start(), m.end()))
                continue
            if is_placeholder(value):
                continue
            if rule.rule_id == "CIA-SEC-SECRET-URL-CREDENTIALS":
                user = m.group(1).lower()
                if user in ("user", "username", "usr", "login") and value.lower() in ("pass", "password", "pwd", "secret"):
                    continue
                host_part = line[m.end(rule.group) + 1 : m.end()].lower()
                if host_part.startswith(("example.", "localhost.example")) and value.lower() in WEAK_DEFAULTS:
                    continue
            if rule.min_entropy and shannon_entropy(value) < rule.min_entropy:
                continue
            sev, conf = rule.severity, rule.confidence
            if rule.rule_id in ("CIA-SEC-SECRET-CONNECTION-STRING", "CIA-SEC-SECRET-URL-CREDENTIALS") and value.lower() in WEAK_DEFAULTS:
                conf = Confidence.MEDIUM
            out.append(SecretMatch(rule, value, s, e, sev, conf))
            claimed.append((s, e))
    # Generic assignments: locate credential keywords first (fast), then match the assignment tail.
    candidates: list[tuple[str, int, int, str]] = []  # (key, val_start, val_end, style)
    for km in _KEYWORD_RE.finditer(line):
        ks = km.start()
        lo = max(0, ks - 40)
        while ks > lo and (line[ks - 1].isalnum() or line[ks - 1] in "_.-[]"):
            ks -= 1
        ke = km.end()
        hi = min(len(line), km.end() + 40)
        while ke < hi and (line[ke].isalnum() or line[ke] in "_.-]"):
            ke += 1
        key = line[ks:ke].strip("[]")
        tm = _QUOTED_TAIL.match(line, ke)
        if tm:
            candidates.append((key, tm.start("val"), tm.end("val"), "quoted"))
            continue
        if language in UNQUOTED_LANGUAGES or language is None:
            if _UNQUOTED_PREFIX.fullmatch(line, 0, ks):
                um = _UNQUOTED_TAIL.match(line, ke)
                if um:
                    candidates.append((key, um.start("val"), um.end("val"), "unquoted"))
    if "value" in lower and "key" in lower:
        for m in XML_KEY_VALUE.finditer(line):
            candidates.append((m.group("key"), m.start("val"), m.end("val"), "xml"))
    if "</" in line:
        for m in XML_ELEMENT.finditer(line):
            candidates.append((m.group("key"), m.start("val"), m.end("val"), "xml"))
    for key, s, e, style in candidates:
        value = line[s:e]
        if overlaps(s, e) or _key_is_noise(key):
            continue
        if is_placeholder(value):
            continue
        if value.lower() == key.lower() or value.lower().strip("_-") in key.lower():
            continue
        key_low = key.lower()
        is_password_key = any(w in key_low for w in ("pass", "pwd"))
        ent = shannon_entropy(value)
        if value.lower() in WEAK_DEFAULTS:
            rule = GENERIC_WEAK_DEFAULT
            sev, conf = rule.severity, rule.confidence
        elif is_password_key:
            if len(value) < 6:
                continue
            rule = GENERIC_PASSWORD
            sev, conf = rule.severity, (Confidence.MEDIUM if ent >= 2.5 else Confidence.LOW)
        else:
            if len(value) < 8 or ent < 3.0:
                continue
            if re.fullmatch(r"[a-z]+(?:[_\-.][a-z]+)*", value):  # plain words / identifiers
                continue
            rule = GENERIC_SECRET
            sev, conf = rule.severity, (Confidence.MEDIUM if ent >= 3.5 else Confidence.LOW)
        out.append(SecretMatch(rule, value, s, e, sev, conf, {"key": key[:80], "style": style}))
        claimed.append((s, e))
    return out


GENERIC_PASSWORD = SecretRule(
    "CIA-SEC-SECRET-HARDCODED-PASSWORD",
    "Hard-coded password",
    GENERIC_QUOTED,
    "val",
    "password",
    Severity.HIGH,
    Confidence.MEDIUM,
    Verification.POTENTIAL,
    description="A password-like variable/key is assigned a literal value.",
)
GENERIC_SECRET = SecretRule(
    "CIA-SEC-SECRET-GENERIC",
    "Hard-coded secret / API key / token",
    GENERIC_QUOTED,
    "val",
    "secret",
    Severity.HIGH,
    Confidence.MEDIUM,
    Verification.POTENTIAL,
    description="A secret-like variable/key (token, API key, client secret ...) is assigned a high-entropy literal value.",
)
GENERIC_WEAK_DEFAULT = SecretRule(
    "CIA-SEC-SECRET-WEAK-DEFAULT",
    "Default or trivially weak credential",
    GENERIC_QUOTED,
    "val",
    "weak_credential",
    Severity.MEDIUM,
    Confidence.LOW,
    Verification.HEURISTIC,
    description="A credential-like key is set to a well-known default/weak value (e.g. 'admin', 'password'). Often development configuration; verify it is not used in production.",
    remediation="Replace default credentials, enforce strong unique secrets per environment and load them at runtime.",
)

ALL_SECRET_RULES = [*SPECIFIC_RULES, GENERIC_PASSWORD, GENERIC_SECRET, GENERIC_WEAK_DEFAULT]
