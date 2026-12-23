"""Data-driven Segregation of Duties (SoD) for D365 F&O.

The built-in ``SEC-D365-003`` check only flags *name-based* SoD candidates (a role whose item
names mix "maintain" and "approve" verbs). A real SoD assessment needs two inputs that are **not**
part of a source archive, so they are supplied as optional, declarative files (CIA never executes
anything from them):

``d365.sod_rules_file``              a business SoD matrix — pairs of conflicting function groups,
                                     each group a list of duty/privilege name patterns (glob, case-insensitive)::

                                         version: 1
                                         rules:
                                           - id: SOD-VEND-PAY
                                             title: Vendor maintenance vs vendor payment
                                             severity: high
                                             a: ["*VendMaintain*", "VendVendorMaintain"]
                                             b: ["*VendPay*", "*VendorInvoice*Approve*"]

``d365.user_role_assignments_file``  a user -> role export (e.g. SysUserRole), CSV: ``user,role`` per row,
                                     or ``user,role1;role2`` — a header row is detected and skipped.

With the matrix alone CIA reports **role-level** conflicts (``SEC-D365-006``: one role grants both sides of a
rule). With the assignments too it reports **user-level** conflicts (``SEC-D365-007``: a user whose assigned
roles *together* grant both sides, even when no single role does). Roles reached transitively through sub-roles
and the duties' privileges are all expanded. The result is only as complete as the matrix and the metadata
present in the archive — roles not in the archive cannot be expanded; this is stated on every finding.
"""

from __future__ import annotations

import csv
import fnmatch
import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cia.d365.custom_rules import ID_RE, SEVERITIES, read_yaml_document
from cia.d365.rules import DiagSink

MAX_RULES = 500
MAX_PATTERNS_PER_SIDE = 200
MAX_PATTERN_CHARS = 120
MAX_ASSIGNMENT_BYTES = 5_000_000
MAX_ASSIGNMENT_ROWS = 500_000
_HEADER_TOKENS = {"user", "username", "userid", "user_id", "systemuser", "role", "rolename", "role_name", "securityrole"}


# --------------------------------------------------------------------------- SoD matrix


@dataclass
class SodRule:
    id: str
    title: str
    side_a: list[str]
    side_b: list[str]
    severity: str = "high"
    description: str = ""


@dataclass
class SodRuleSet:
    path: str | None = None
    status: str = "not_configured"  # not_configured | loaded | failed
    rules: list[SodRule] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    sha256: str | None = None
    text: str | None = None


def _patterns(value: Any) -> list[str] | None:
    if isinstance(value, str):
        items = [value]
    elif isinstance(value, list):
        items = value
    else:
        return None
    out: list[str] = []
    for it in items:
        if not isinstance(it, str) or not it.strip() or len(it) > MAX_PATTERN_CHARS:
            return None
        out.append(it.strip())
    return out[:MAX_PATTERNS_PER_SIDE] if out else None


def _parse_sod_rule(raw: Any, index: int, seen: set[str]) -> tuple[SodRule | None, str | None]:
    if not isinstance(raw, dict):
        return None, f"rule #{index} is not a mapping"
    rid = raw.get("id")
    if not isinstance(rid, str) or not ID_RE.match(rid):
        return None, f"rule #{index}: 'id' is required and must match {ID_RE.pattern}"
    if rid.lower() in seen:
        return None, f"rule #{index}: duplicate id {rid!r}"
    side_a = _patterns(raw.get("a", raw.get("side_a")))
    side_b = _patterns(raw.get("b", raw.get("side_b")))
    if side_a is None or side_b is None:
        return None, f"rule {rid}: 'a' and 'b' must each be a non-empty list of pattern strings (max {MAX_PATTERN_CHARS} chars each)"
    severity = raw.get("severity", "high")
    if severity not in SEVERITIES:
        return None, f"rule {rid}: severity {severity!r} is not one of {', '.join(SEVERITIES)}"
    title = raw.get("title") if isinstance(raw.get("title"), str) and raw.get("title").strip() else rid
    description = raw.get("description") if isinstance(raw.get("description"), str) else ""
    unknown = sorted(set(raw) - {"id", "title", "severity", "description", "a", "b", "side_a", "side_b"})
    rule = SodRule(id=rid, title=title, side_a=side_a, side_b=side_b, severity=severity, description=description)
    if unknown:
        return rule, f"rule {rid}: ignored unknown key(s): {', '.join(map(str, unknown))}"
    return rule, None


def load_sod_rules(path: str | Path | None) -> SodRuleSet:
    """Read and validate the SoD matrix. Never raises: problems are returned in ``errors``."""
    if not path or not str(path).strip():
        return SodRuleSet()
    p = Path(path)
    rs = SodRuleSet(path=str(p), status="failed")
    doc = read_yaml_document(p, "SoD rules file")
    rs.sha256, rs.text, data = doc.sha256, doc.text, doc.data
    if doc.error:
        rs.errors.append(doc.error)
        return rs
    if isinstance(data, list):
        data = {"rules": data}
    if not isinstance(data, dict) or not isinstance(data.get("rules"), list):
        rs.errors.append("SoD rules file must contain a 'rules:' list")
        return rs
    unknown_top = sorted(set(data) - {"version", "rules"})
    if unknown_top:
        rs.errors.append(f"unknown top-level key(s): {', '.join(map(str, unknown_top))} (expected 'version' and 'rules')")
    if data.get("version", 1) != 1:
        rs.errors.append(f"unsupported SoD rules file version {data.get('version')!r} (supported: 1)")
    seen: set[str] = set()
    for i, raw in enumerate(data["rules"][:MAX_RULES], 1):
        rule, err = _parse_sod_rule(raw, i, seen)
        if err:
            rs.errors.append(err)
        if rule:
            rs.rules.append(rule)
            seen.add(rule.id.lower())
    if len(data["rules"]) > MAX_RULES:
        rs.errors.append(f"only the first {MAX_RULES} SoD rules were read ({len(data['rules'])} present)")
    if not rs.rules and not rs.errors:
        rs.errors.append("SoD rules file has no usable rules")
    rs.status = "loaded" if rs.rules else "failed"
    return rs


# --------------------------------------------------------------------------- user-role assignments


@dataclass
class Assignments:
    path: str | None = None
    status: str = "not_configured"  # not_configured | loaded | failed
    by_user: dict[str, set[str]] = field(default_factory=dict)
    pairs: int = 0
    errors: list[str] = field(default_factory=list)
    sha256: str | None = None


def _looks_like_header(cells: list[str]) -> bool:
    return any(c.strip().lower().replace(" ", "") in _HEADER_TOKENS for c in cells[:2])


def load_user_role_assignments(path: str | Path | None) -> Assignments:
    """Read a user->role CSV (``user,role`` per row, or ``user,role1;role2``). Never raises."""
    if not path or not str(path).strip():
        return Assignments()
    p = Path(path)
    a = Assignments(path=str(p), status="failed")
    try:
        size = p.stat().st_size
        if size > MAX_ASSIGNMENT_BYTES:
            a.errors.append(f"assignments file is {size:,} bytes; the limit is {MAX_ASSIGNMENT_BYTES:,}")
            return a
        raw = p.read_bytes()
    except OSError as exc:
        a.errors.append(f"assignments file cannot be read: {exc.strerror or exc}")
        return a
    a.sha256 = hashlib.sha256(raw).hexdigest()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        a.errors.append("assignments file is not UTF-8 text")
        return a
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    rows = list(csv.reader(lines))
    first_data = 0
    if rows and _looks_like_header(rows[0]):
        first_data = 1
    seen_rows = 0
    for r in rows[first_data:]:
        cells = [c.strip() for c in r if c.strip()]
        if len(cells) < 2:
            continue
        seen_rows += 1
        if seen_rows > MAX_ASSIGNMENT_ROWS:
            a.errors.append(f"only the first {MAX_ASSIGNMENT_ROWS:,} assignment rows were read")
            break
        user = cells[0]
        roles: list[str] = []
        for c in cells[1:]:
            roles.extend(part.strip() for part in c.replace("|", ";").split(";") if part.strip())
        if not roles:
            continue
        bucket = a.by_user.setdefault(user, set())
        for role in roles:
            bucket.add(role)
            a.pairs += 1
    if not a.by_user and not a.errors:
        a.errors.append("assignments file has no usable 'user,role' rows")
    a.status = "loaded" if a.by_user else "failed"
    return a


# --------------------------------------------------------------------------- evaluation


def _role_grants(graph: dict[str, Any]) -> dict[str, set[str]]:
    """For each role (lower-cased name) the set of granted security-object names (lower-cased):
    the role's duties and privileges, each duty's privileges, expanded through sub-roles (cycle-safe)."""
    roles: dict[str, dict[str, Any]] = graph["roles"]
    duties: dict[str, dict[str, Any]] = graph["duties"]
    roles_lc = {k.lower(): v for k, v in roles.items()}
    duties_lc = {k.lower(): v for k, v in duties.items()}
    out: dict[str, set[str]] = {}
    for start in roles_lc:
        grants: set[str] = set()
        stack = [start]
        seen: set[str] = set()
        while stack:
            rn = stack.pop()
            if rn in seen:
                continue
            seen.add(rn)
            r = roles_lc.get(rn)
            if not r:
                continue
            for d in r["duties"]:
                grants.add(d.lower())
                dd = duties_lc.get(d.lower())
                if dd:
                    grants.update(p.lower() for p in dd["privileges"])
            grants.update(p.lower() for p in r["privileges"])
            stack.extend(sr.lower() for sr in r["sub_roles"])
        out[start] = grants
    return out


def _matched(patterns: list[str], names: set[str]) -> list[str]:
    hits: set[str] = set()
    for pat in patterns:
        pl = pat.lower()
        for n in names:
            if fnmatch.fnmatchcase(n, pl):
                hits.add(n)
    return sorted(hits)


def evaluate_sod(graph: dict[str, Any], ruleset: SodRuleSet, assignments: Assignments, sink: DiagSink) -> dict[str, Any]:
    """Emit rule-based SoD findings (SEC-D365-006 role-level, SEC-D365-007 user-level). Returns a summary."""
    summary = {"rules": len(ruleset.rules), "assignment_users": len(assignments.by_user),
               "role_conflicts": 0, "user_conflicts": 0, "users_with_unknown_roles": 0}
    if not ruleset.rules:
        return summary
    roles: dict[str, dict[str, Any]] = graph["roles"]
    grants_by_role = _role_grants(graph)

    for rname, r in roles.items():
        if not r["elems"]:
            continue
        grants = grants_by_role.get(rname.lower(), set())
        for rule in ruleset.rules:
            a = _matched(rule.side_a, grants)
            b = _matched(rule.side_b, grants)
            if a and b:
                summary["role_conflicts"] += 1
                sink.add(r["elems"][0], "SEC-D365-006",
                         f"role {rname} grants both sides of SoD rule '{rule.id}' ({rule.title}): "
                         f"{', '.join(a[:3])} vs {', '.join(b[:3])}",
                         line=r["elems"][0].info.name_line, artifact_name=rname, severity=rule.severity,
                         meta={"sod_rule": rule.id, "side_a": a[:20], "side_b": b[:20],
                               "note": "Rule-based conflict from the configured SoD matrix. Accuracy depends on the matrix "
                                       "and the security metadata present in the archive."})

    if assignments.by_user:
        roles_lc = {k.lower() for k in roles}
        for user, user_roles in sorted(assignments.by_user.items()):
            known = sorted(ur for ur in user_roles if ur.lower() in roles_lc)
            if len(known) < len(user_roles):
                summary["users_with_unknown_roles"] += 1
            if not known:
                continue
            ugrants: set[str] = set()
            for ur in known:
                ugrants |= grants_by_role.get(ur.lower(), set())
            for rule in ruleset.rules:
                a = _matched(rule.side_a, ugrants)
                b = _matched(rule.side_b, ugrants)
                if a and b:
                    summary["user_conflicts"] += 1
                    sink.add(None, "SEC-D365-007",
                             f"user {user} is assigned roles that together grant both sides of SoD rule "
                             f"'{rule.id}' ({rule.title})",
                             artifact_type="User", artifact_name=user, severity=rule.severity,
                             meta={"sod_rule": rule.id, "roles": known, "side_a": a[:20], "side_b": b[:20],
                                   "note": "Rule-based conflict from the SoD matrix and the user-role assignments. "
                                           "Roles not present in the archive metadata are not expanded."})
    return summary
