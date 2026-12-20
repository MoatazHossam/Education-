"""Suggested fixes for security findings — honest, structured remediation guidance.

CIA never rewrites a user's code on its own: a security fix is a judgement call about intent and context that
a static pattern cannot make safely. What this module adds is a **suggested fix** per finding — a concrete,
category-specific "do this instead", with a short *illustrative* before/after example — surfaced in
``cia fix``, in ``cia findings --format json`` and in the SARIF rule help so GitHub / IDEs show it on the alert.

It is guidance, not an applied patch. The examples are illustrations of the safe pattern, not a mechanical
transform of the user's line; the text says so. Where no curated suggestion matches a finding, the finding's
own stored ``remediation`` is used, so every finding still carries actionable advice.

Lookup order (most specific first): exact ``rule_id`` → rule KIND (the ``CIA-SEC-<KIND>-…`` segment) →
``category`` → ``cwe``. :func:`suggest_fix` always returns a :class:`FixSuggestion` (falling back to a generic
wrapper around the stored remediation), so callers never have to special-case "no suggestion".
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class FixSuggestion:
    """A structured, human-oriented suggested fix. Not applied automatically."""

    summary: str                       # one line: what to do
    guidance: str                      # a few sentences / concrete steps
    example_before: str = ""           # illustrative vulnerable snippet (not the user's exact line)
    example_after: str = ""            # illustrative fixed snippet
    references: tuple[str, ...] = ()    # doc / cheat-sheet URLs

    def as_dict(self) -> dict:
        d: dict = {"summary": self.summary, "guidance": self.guidance}
        if self.example_before or self.example_after:
            d["example"] = {"before": self.example_before, "after": self.example_after}
        if self.references:
            d["references"] = list(self.references)
        return d

    def help_text(self) -> str:
        """A compact multi-line form for SARIF rule ``help`` / CLI display."""
        parts = [self.summary.strip()]
        if self.guidance.strip():
            parts.append(self.guidance.strip())
        if self.example_before or self.example_after:
            parts.append(f"Example (illustrative):\n  avoid:  {self.example_before}\n  prefer: {self.example_after}")
        if self.references:
            parts.append("See: " + ", ".join(self.references))
        return "\n\n".join(parts)


_OWASP = "https://cheatsheetseries.owasp.org/"

# Keyed by finding category (the honest, language-independent fix for that weakness class).
FIX_BY_CATEGORY: dict[str, FixSuggestion] = {
    "sql_injection": FixSuggestion(
        "Use parameterised queries / bound parameters — never build SQL by string interpolation.",
        "Pass user data as query parameters so the driver sends it separately from the SQL text. Keep the "
        "query string a constant; put every value in the parameter list. Use an ORM or query builder where "
        "you can, and reserve raw SQL for cases the ORM can't express.",
        'cur.execute(f"SELECT * FROM users WHERE name = \'{name}\'")',
        'cur.execute("SELECT * FROM users WHERE name = %s", (name,))',
        (_OWASP + "cheatsheets/SQL_Injection_Prevention_Cheat_Sheet.html",),
    ),
    "command_injection": FixSuggestion(
        "Avoid the shell — pass an argument list to the process API, never a shell string.",
        "Call the process with an array of arguments (shell=False / exec-style) so the OS never re-parses a "
        "built command line. If you truly need a shell feature, allow-list the exact commands and validate "
        "every argument; never interpolate user input into the command string.",
        'os.system("ping " + host)',
        'subprocess.run(["ping", "-c", "1", host], shell=False)',
        (_OWASP + "cheatsheets/OS_Command_Injection_Defense_Cheat_Sheet.html",),
    ),
    "ssrf": FixSuggestion(
        "Allow-list the destination before making the request; reject user-controlled hosts.",
        "Resolve the target against an explicit allow-list of hosts/schemes and reject anything else "
        "(including redirects to internal addresses and IP-literal/metadata endpoints such as 169.254.169.254). "
        "Don't let user input choose an arbitrary URL; where possible use a fixed base URL plus a validated path.",
        'requests.get("http://" + user_host + "/api")',
        'if user_host not in ALLOWED_HOSTS: abort(400)\nrequests.get(f"https://{user_host}/api")',
        (_OWASP + "cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html",),
    ),
    "xss": FixSuggestion(
        "Output-encode for the HTML context, or let the template auto-escape — don't emit raw user input.",
        "Render user data through a template engine with contextual auto-escaping on, and never concatenate it "
        "into HTML/JS. For rich text, sanitise with a vetted allow-list library. Reserve 'raw'/'safe' markers "
        "for values you produced yourself.",
        'echo "<p>" . $_GET["q"] . "</p>";',
        'echo "<p>" . htmlspecialchars($_GET["q"], ENT_QUOTES) . "</p>";',
        (_OWASP + "cheatsheets/Cross_Site_Scripting_Prevention_Cheat_Sheet.html",),
    ),
    "path_traversal": FixSuggestion(
        "Resolve the path and confirm it stays inside the intended base directory.",
        "Join the user value to a fixed base, canonicalise it (resolve '..' and symlinks), then verify the "
        "result is still under the base before opening it. Prefer a generated id or an allow-list of names over "
        "a raw user-supplied path.",
        'open(base + "/" + user_name)',
        'p = (base / user_name).resolve()\nif base.resolve() not in p.parents: abort(400)\nopen(p)',
        ("https://cwe.mitre.org/data/definitions/22.html",),
    ),
    "deserialization": FixSuggestion(
        "Don't deserialise untrusted data with an executable format; use a data-only parser.",
        "Replace pickle/yaml.load/native deserialisation of attacker-controlled bytes with a safe, data-only "
        "format (JSON, or yaml.safe_load). If you must accept a rich object, validate against a strict schema "
        "and never reconstruct arbitrary types.",
        "data = yaml.load(payload)",
        "data = yaml.safe_load(payload)",
        (_OWASP + "cheatsheets/Deserialization_Cheat_Sheet.html",),
    ),
    "code_injection": FixSuggestion(
        "Never pass user input to eval/exec-style evaluators; parse it as data.",
        "Remove the dynamic-evaluation call. Map user choices to a fixed set of handlers, or parse structured "
        "input with a real parser (e.g. ast.literal_eval for literals, json for data). If you need a formula "
        "engine, use a sandboxed expression library with no access to the runtime.",
        "result = eval(user_expr)",
        "result = ast.literal_eval(user_expr)  # literals only, or map to fixed handlers",
        (_OWASP + "cheatsheets/Injection_Prevention_Cheat_Sheet.html",),
    ),
    "xxe": FixSuggestion(
        "Disable external entities and DTD processing in the XML parser.",
        "Configure the parser to forbid DTDs and external entities (e.g. defusedxml in Python, "
        "FEATURE_SECURE_PROCESSING / disallow-doctype-decl in Java). Don't resolve external references for "
        "untrusted XML.",
        "tree = etree.parse(untrusted)",
        "from defusedxml.ElementTree import parse\ntree = parse(untrusted)",
        (_OWASP + "cheatsheets/XML_External_Entity_Prevention_Cheat_Sheet.html",),
    ),
    "insecure_crypto": FixSuggestion(
        "Use a current algorithm — SHA-256+ for hashing, a vetted AEAD for encryption.",
        "Replace MD5/SHA-1/DES/RC4 with modern primitives: SHA-256/SHA-3 for integrity, AES-GCM or ChaCha20-"
        "Poly1305 for encryption, and a slow KDF (bcrypt/scrypt/Argon2) for passwords. Changing a hash changes "
        "stored values, so migrate rather than swap in place.",
        "h = hashlib.md5(data).hexdigest()",
        "h = hashlib.sha256(data).hexdigest()",
        (_OWASP + "cheatsheets/Cryptographic_Storage_Cheat_Sheet.html",),
    ),
    "insecure_transport": FixSuggestion(
        "Keep TLS certificate verification on; use HTTPS everywhere.",
        "Remove verify=False / trust-all-certs settings and connect over HTTPS. If a self-signed cert is "
        "genuinely needed, pin that specific CA bundle instead of disabling verification globally.",
        "requests.get(url, verify=False)",
        "requests.get(url)  # verification on; or verify='/path/to/ca-bundle.pem'",
        (_OWASP + "cheatsheets/Transport_Layer_Security_Cheat_Sheet.html",),
    ),
    "debug_exposure": FixSuggestion(
        "Turn debug off in production and don't expose stack traces or consoles.",
        "Drive debug/verbose flags from environment-specific config, default to off, and ensure error pages "
        "show a generic message while details go to server-side logs. Never ship an interactive debugger "
        "endpoint.",
        "DEBUG = True",
        "DEBUG = os.environ.get('DEBUG', '') == '1'  # off by default",
        (_OWASP + "cheatsheets/Error_Handling_Cheat_Sheet.html",),
    ),
    "weak_authentication": FixSuggestion(
        "Require authentication on the endpoint and verify it server-side.",
        "Protect the route with the framework's auth mechanism, check credentials/session on every request, "
        "and fail closed. Don't rely on client-side checks, hidden fields or obscurity.",
        "@app.route('/admin')\ndef admin(): ...",
        "@app.route('/admin')\n@login_required\ndef admin(): ...",
        (_OWASP + "cheatsheets/Authentication_Cheat_Sheet.html",),
    ),
    "weak_authorization": FixSuggestion(
        "Enforce an explicit authorization check for the resource and action.",
        "Check that the authenticated principal is allowed to act on this specific object (ownership / role) "
        "server-side, for every request. Centralise the policy and deny by default; never trust a client-"
        "supplied role or id alone.",
        "doc = Doc.get(request.args['id'])  # no owner check",
        "doc = Doc.get(request.args['id'])\nif doc.owner_id != current_user.id: abort(403)",
        (_OWASP + "cheatsheets/Authorization_Cheat_Sheet.html",),
    ),
    "privilege_management": FixSuggestion(
        "Run with the least privilege needed and drop elevated rights promptly.",
        "Avoid running as root/admin; request only the capabilities required, drop privileges after any step "
        "that needed them, and never widen privileges based on user input.",
        "os.setuid(0)",
        "# run as a non-root service account; drop privileges after binding the port",
        (_OWASP + "cheatsheets/Authorization_Cheat_Sheet.html",),
    ),
    "insecure_permissions": FixSuggestion(
        "Set least-privilege file/resource permissions — avoid world-writable / 0777.",
        "Grant the narrowest permissions that work (e.g. 0640/0750), own sensitive files by the service "
        "account, and never chmod 777. Create secrets with restrictive modes from the start.",
        "os.chmod(path, 0o777)",
        "os.chmod(path, 0o640)",
        ("https://cwe.mitre.org/data/definitions/732.html",),
    ),
    "format_string": FixSuggestion(
        "Use a constant format string and pass user data as arguments.",
        "Never let user input be the format string itself. Keep the format literal and pass values as "
        "arguments so specifiers can't be injected.",
        'printf(user_input);',
        'printf("%s", user_input);',
        ("https://cwe.mitre.org/data/definitions/134.html",),
    ),
    "container": FixSuggestion(
        "Harden the container: run as non-root, pin images, and drop unneeded privileges.",
        "Set a non-root USER, pin base images to a digest (not :latest), avoid --privileged and added "
        "capabilities, make the root filesystem read-only where possible, and don't bake secrets into layers. "
        "In Kubernetes, set runAsNonRoot, drop ALL capabilities and disable privilege escalation.",
        "FROM node:latest\n# (runs as root)",
        "FROM node:20-slim@sha256:...\nUSER node",
        ("https://cheatsheetseries.owasp.org/cheatsheets/Docker_Security_Cheat_Sheet.html",),
    ),
    "dangerous_function": FixSuggestion(
        "Replace the unsafe API with its bounded / memory-safe equivalent.",
        "Swap functions with no bounds (gets, strcpy, sprintf, strcat) for length-checked variants "
        "(fgets, strncpy/strlcpy, snprintf, strncat) and always track buffer sizes.",
        "strcpy(dst, src);",
        "snprintf(dst, sizeof(dst), \"%s\", src);",
        ("https://cwe.mitre.org/data/definitions/676.html",),
    ),
}

# Fallbacks keyed by CWE, for detectors that don't map to the categories above (secrets, SCA, …).
FIX_BY_CWE: dict[str, FixSuggestion] = {
    "CWE-798": FixSuggestion(
        "Remove the hard-coded secret; load it from a secret store or environment at runtime.",
        "Delete the literal from source and history, rotate the exposed credential immediately, and read it "
        "from an environment variable or a secrets manager. Add the pattern to secret-scanning / pre-commit.",
        'API_KEY = "sk_live_abc123..."',
        'API_KEY = os.environ["API_KEY"]  # rotate the leaked value',
        (_OWASP + "cheatsheets/Secrets_Management_Cheat_Sheet.html",),
    ),
    "CWE-1104": FixSuggestion(
        "Upgrade the vulnerable dependency to a patched version.",
        "Bump the package to the first fixed release (or later), re-run the audit, and pin the version in your "
        "lockfile. Where no fix exists, assess whether the vulnerable path is reachable and consider an "
        "alternative library.",
        "requests==2.19.0  # known CVE",
        "requests>=2.32.0",
        (),
    ),
}

# Map a rule KIND segment to a category when they differ (most match 1:1 via category already).
_KIND_TO_CATEGORY = {
    "SQLI": "sql_injection", "CMDI": "command_injection", "SSRF": "ssrf", "XSS": "xss",
    "PATH": "path_traversal", "DESER": "deserialization", "CODE": "code_injection", "XXE": "xxe",
    "CRYPTO": "insecure_crypto", "TLS": "insecure_transport", "DEBUG": "debug_exposure",
    "AUTH": "weak_authentication", "AUTHZ": "weak_authorization", "PRIV": "privilege_management",
    "PERM": "insecure_permissions", "FORMAT": "format_string", "DANGEROUS": "dangerous_function",
}

# Vulnerable-dependency categories used by the SCA detectors.
_SCA_CATEGORIES = {"vulnerable_dependency", "dependency_vulnerability", "sca"}


def _generic(remediation: str) -> FixSuggestion:
    return FixSuggestion(
        "Review and remediate this finding.",
        remediation.strip() or "Follow secure-coding guidance for this weakness class and re-scan to confirm.",
    )


def suggest_fix(
    rule_id: str | None = None,
    category: str | None = None,
    cwe: str | None = None,
    remediation: str = "",
) -> FixSuggestion:
    """Return the best suggested fix for a finding, always non-None.

    Falls back to a generic wrapper around ``remediation`` when nothing curated matches.
    """
    cat = (category or "").strip().lower()
    if cat in _SCA_CATEGORIES:
        return FIX_BY_CWE["CWE-1104"]
    if cat in FIX_BY_CATEGORY:
        return FIX_BY_CATEGORY[cat]

    if rule_id:
        parts = rule_id.split("-")
        if len(parts) >= 3 and parts[0] == "CIA" and parts[1] == "SEC":
            mapped = _KIND_TO_CATEGORY.get(parts[2].upper())
            if mapped and mapped in FIX_BY_CATEGORY:
                return FIX_BY_CATEGORY[mapped]

    if cwe:
        key = cwe.strip().upper()
        if key in FIX_BY_CWE:
            return FIX_BY_CWE[key]

    return _generic(remediation)
