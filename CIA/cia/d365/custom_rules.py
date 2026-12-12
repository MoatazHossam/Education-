"""Organisational D365 rules from ``d365.custom_rules_file`` (a YAML file the organisation writes).

The file is declarative: CIA never executes code from it. Each rule is one of four kinds:

``code_pattern``        a regular expression searched in X++ code (comments ignored unless ``search_comments``)
``naming``              element names must match a regular expression (e.g. an organisation prefix)
``metadata_property``   a top-level metadata property must be set / equal / differ / match / be one of a list
``forbidden_reference`` X++ code or metadata must not reference the listed elements (tables, classes, EDTs ...)

Common filters: ``element_types``, ``packages``, ``models``, ``exclude_elements`` (glob patterns, case-insensitive),
``custom_only`` (default true: Microsoft/ISV models listed in ``d365.standard_publishers`` are skipped) and
``include_extensions``. Diagnostics carry ``source = org_rule`` so they are never mistaken for CIA's built-in rules
or for Microsoft diagnostics.

A file that cannot be read or parsed runs no rule; a single invalid rule is skipped and reported while the valid
rules still run. Every problem is returned as a readable message (``load_custom_rules``) and recorded in the run.
"""

from __future__ import annotations

import fnmatch
import hashlib
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

from cia.d365.rules import RULES, DiagSink, Elem

KINDS = ("code_pattern", "naming", "metadata_property", "forbidden_reference")
SEVERITIES = ("critical", "high", "medium", "low", "info")
CATEGORIES = tuple(sorted({v[0] for v in RULES.values()}))
CLASSIFICATIONS = ("confirmed_metadata_issue", "static_risk_indicator", "runtime_verification_required", "observation")
RESERVED_PREFIXES = tuple(sorted({k.split("-")[0].upper() for k in RULES}))  # MD, PKG, RPT, SEC, XPP
DEFAULT_CATEGORY = {"code_pattern": "best_practice", "naming": "naming", "metadata_property": "best_practice",
                    "forbidden_reference": "best_practice"}
DEFAULT_CLASSIFICATION = {"code_pattern": "static_risk_indicator", "naming": "confirmed_metadata_issue",
                          "metadata_property": "confirmed_metadata_issue", "forbidden_reference": "static_risk_indicator"}
COMMON_KEYS = {"id", "title", "kind", "description", "severity", "category", "classification", "remediation", "enabled",
               "element_types", "packages", "models", "exclude_elements", "custom_only", "include_extensions"}
KIND_KEYS = {
    "code_pattern": {"pattern", "ignore_case", "search_comments", "max_findings_per_element"},
    "naming": {"pattern", "ignore_case"},
    "metadata_property": {"property", "required", "equals", "not_equals", "one_of", "matches", "ignore_case", "default"},
    "forbidden_reference": {"targets"},
}
CONDITIONS = ("required", "equals", "not_equals", "one_of", "matches")
ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.\-]{0,47}$")
MAX_FILE_BYTES = 1_000_000
MAX_RULES = 500
MAX_PATTERN_CHARS = 500
RULE_TIME_BUDGET_SECONDS = 120.0  # cumulative regex time per rule; a slower rule is stopped and reported


@dataclass
class CustomRule:
    id: str
    title: str
    kind: str
    severity: str
    category: str
    classification: str
    remediation: str
    description: str = ""
    element_types: list[str] = field(default_factory=list)
    packages: list[str] = field(default_factory=list)
    models: list[str] = field(default_factory=list)
    exclude_elements: list[str] = field(default_factory=list)
    custom_only: bool = True
    include_extensions: bool = True
    regex: re.Pattern[str] | None = None  # code_pattern, naming, metadata_property 'matches'
    search_comments: bool = False
    max_findings_per_element: int = 20
    prop: str = ""
    condition: str = ""
    value: Any = None
    ignore_case: bool = False
    default: str | None = None
    targets: list[str] = field(default_factory=list)
    # run-time accounting
    seconds: float = 0.0
    stop_reason: str | None = None  # set when the rule was stopped (time budget or unexpected error): findings incomplete
    truncated: int = 0  # elements whose findings for this rule were capped at max_findings_per_element

    @property
    def stopped(self) -> bool:
        return self.stop_reason is not None

    def catalog_entry(self) -> tuple[str, str, str, str, str]:
        return (self.category, self.severity, self.classification, self.title, self.remediation)

    def applies_to(self, e: Elem, check_custom: bool = True) -> bool:
        if check_custom and self.custom_only and not e.custom:
            return False
        if not self.include_extensions and e.info.is_extension:
            return False
        if self.element_types and e.etype.lower() not in self.element_types:
            return False
        if self.packages and not _glob_any(e.package, self.packages):
            return False
        if self.models and not _glob_any(e.model, self.models):
            return False
        if self.exclude_elements and _glob_any(e.name, self.exclude_elements):
            return False
        return True


@dataclass
class CustomRuleSet:
    path: str | None = None
    sha256: str | None = None
    status: str = "not_configured"  # not_configured | loaded | partial | failed
    rules: list[CustomRule] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    disabled: list[str] = field(default_factory=list)
    text: str | None = None

    @property
    def catalog(self) -> dict[str, tuple[str, str, str, str, str]]:
        return {r.id: r.catalog_entry() for r in self.rules}

    def summary(self, findings: dict[str, int] | None = None) -> dict[str, Any]:
        findings = findings or {}
        return {
            "status": self.status, "file": self.path, "sha256": self.sha256, "rules_loaded": len(self.rules),
            "rules_disabled": self.disabled, "errors": self.errors,
            "rules": [{"id": r.id, "kind": r.kind, "title": r.title, "severity": r.severity, "category": r.category,
                       "classification": r.classification, "findings": findings.get(r.id, 0), "stopped": r.stopped,
                       "stop_reason": r.stop_reason,
                       "truncated": r.truncated, "seconds": round(r.seconds, 3)} for r in self.rules],
        }


def _glob_any(value: str | None, patterns: list[str]) -> bool:
    v = (value or "").lower()
    return any(fnmatch.fnmatchcase(v, p) for p in patterns)


# ----------------------------------------------------------------------------- loading


@dataclass
class YamlDocument:
    sha256: str | None = None
    text: str | None = None  # decoded text, kept for the audit copy (also when the YAML is invalid)
    data: Any = None
    error: str | None = None


def read_yaml_document(path: Path, noun: str, max_bytes: int = MAX_FILE_BYTES) -> YamlDocument:
    """Read a small organisation YAML file safely (size limit, UTF-8, ``yaml.safe_load``). Never raises."""
    doc = YamlDocument()
    try:
        size = path.stat().st_size
        if size > max_bytes:
            doc.error = f"{noun} is {size:,} bytes; the limit is {max_bytes:,}"
            return doc
        raw = path.read_bytes()
    except OSError as exc:
        doc.error = f"{noun} cannot be read: {exc.strerror or exc}"
        return doc
    doc.sha256 = hashlib.sha256(raw).hexdigest()
    try:
        doc.text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        doc.error = f"{noun} is not UTF-8 text"
        return doc
    import yaml

    try:
        doc.data = yaml.safe_load(doc.text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" (line {mark.line + 1}, column {mark.column + 1})" if mark is not None else ""
        doc.error = f"{noun} is not valid YAML{where}: {getattr(exc, 'problem', None) or exc}"
    return doc


def load_custom_rules(path: str | Path | None) -> CustomRuleSet:
    """Read and validate a rules file. Never raises for bad content: problems are returned in ``errors``."""
    if not path or not str(path).strip():
        return CustomRuleSet()
    p = Path(path)
    rs = CustomRuleSet(path=str(p), status="failed")
    doc = read_yaml_document(p, "rules file")
    rs.sha256, rs.text, data = doc.sha256, doc.text, doc.data
    if doc.error:
        rs.errors.append(doc.error)
        return rs
    if isinstance(data, list):
        data = {"rules": data}
    if not isinstance(data, dict) or not isinstance(data.get("rules"), list):
        rs.errors.append("rules file must contain a 'rules:' list")
        return rs
    unknown_top = sorted(set(data) - {"version", "rules"})
    if unknown_top:
        rs.errors.append(f"unknown top-level key(s): {', '.join(map(str, unknown_top))} (expected 'version' and 'rules')")
    if data.get("version", 1) != 1:
        rs.errors.append(f"unsupported rules file version {data.get('version')!r} (supported: 1)")
        return rs
    items = data["rules"]
    if len(items) > MAX_RULES:
        rs.errors.append(f"{len(items)} rules; only the first {MAX_RULES} are read")
        items = items[:MAX_RULES]
    seen: set[str] = set()
    for i, item in enumerate(items, 1):
        label = f"rule #{i}"
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            label = f"rule #{i} ({item['id']})"
        try:
            rule = _parse_rule(item)
        except ValueError as exc:
            rs.errors.append(f"{label}: {exc}")
            continue
        if rule is None:
            rs.disabled.append(str(item.get("id")))
            continue
        if rule.id.upper() in seen:
            rs.errors.append(f"{label}: duplicate id")
            continue
        seen.add(rule.id.upper())
        rs.rules.append(rule)
    rs.status = "loaded" if not rs.errors else ("partial" if rs.rules else "failed")
    return rs


def _str_list(item: dict[str, Any], key: str) -> list[str]:
    v = item.get(key)
    if v is None:
        return []
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list) or not all(isinstance(x, str) and x.strip() for x in v):
        raise ValueError(f"'{key}' must be a list of non-empty strings")
    return [x.strip().lower() for x in v]


def _bool(item: dict[str, Any], key: str, default: bool) -> bool:
    v = item.get(key, default)
    if not isinstance(v, bool):
        raise ValueError(f"'{key}' must be true or false")
    return v


def _compile(pattern: Any, ignore_case: bool, key: str = "pattern") -> re.Pattern[str]:
    if not isinstance(pattern, str) or not pattern:
        raise ValueError(f"'{key}' must be a non-empty string")
    if len(pattern) > MAX_PATTERN_CHARS:
        raise ValueError(f"'{key}' is longer than {MAX_PATTERN_CHARS} characters")
    try:
        return re.compile(pattern, re.MULTILINE | (re.IGNORECASE if ignore_case else 0))
    except re.error as exc:
        raise ValueError(f"'{key}' is not a valid regular expression: {exc}") from None


def _parse_rule(item: Any) -> CustomRule | None:
    if not isinstance(item, dict):
        raise ValueError("must be a mapping with id, title, kind ...")
    rid = item.get("id")
    if not isinstance(rid, str) or not ID_RE.match(rid):
        raise ValueError("'id' must start with a letter and use letters, digits, '-', '_' or '.' (max 48 characters)")
    if rid.split("-")[0].upper() in RESERVED_PREFIXES or rid in RULES:
        raise ValueError(f"id prefixes {', '.join(p + '-' for p in RESERVED_PREFIXES)} are reserved for CIA's built-in rules; "
                         "use your own prefix such as ORG-")
    kind = item.get("kind")
    if kind not in KINDS:
        raise ValueError(f"'kind' must be one of {', '.join(KINDS)}")
    unknown = sorted(set(map(str, item)) - COMMON_KEYS - KIND_KEYS[kind])
    if unknown:
        raise ValueError(f"unknown key(s) for kind {kind}: {', '.join(unknown)}")
    if not _bool(item, "enabled", True):
        return None
    title = item.get("title")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("'title' is required")
    severity = str(item.get("severity", "medium")).lower()
    if severity not in SEVERITIES:
        raise ValueError(f"'severity' must be one of {', '.join(SEVERITIES)}")
    category = str(item.get("category", DEFAULT_CATEGORY[kind])).lower()
    if category not in CATEGORIES:
        raise ValueError(f"'category' must be one of {', '.join(CATEGORIES)}")
    classification = str(item.get("classification", DEFAULT_CLASSIFICATION[kind])).lower()
    if classification not in CLASSIFICATIONS:
        raise ValueError(f"'classification' must be one of {', '.join(CLASSIFICATIONS)}")
    for key in ("remediation", "description"):
        if item.get(key) is not None and not isinstance(item.get(key), str):
            raise ValueError(f"'{key}' must be text")
    rule = CustomRule(
        id=rid, title=title.strip()[:200], kind=kind, severity=severity, category=category, classification=classification,
        remediation=(item.get("remediation") or "Follow the organisation's rule (see the rules file).").strip()[:1000],
        description=(item.get("description") or "").strip()[:1000],
        element_types=_str_list(item, "element_types"), packages=_str_list(item, "packages"), models=_str_list(item, "models"),
        exclude_elements=_str_list(item, "exclude_elements"), custom_only=_bool(item, "custom_only", True),
        include_extensions=_bool(item, "include_extensions", kind != "naming"),
    )
    rule.ignore_case = _bool(item, "ignore_case", False)
    if kind in ("code_pattern", "naming"):
        rule.regex = _compile(item.get("pattern"), rule.ignore_case)
    if kind == "code_pattern":
        rule.search_comments = _bool(item, "search_comments", False)
        n = item.get("max_findings_per_element", 20)
        if not isinstance(n, int) or isinstance(n, bool) or not 1 <= n <= 1000:
            raise ValueError("'max_findings_per_element' must be a whole number from 1 to 1000")
        rule.max_findings_per_element = n
    elif kind == "metadata_property":
        prop = item.get("property")
        if not isinstance(prop, str) or not prop.strip():
            raise ValueError("'property' is required (a top-level metadata property such as ConfigurationKey)")
        rule.prop = prop.strip()
        given = [c for c in CONDITIONS if c in item]
        if len(given) != 1:
            raise ValueError(f"give exactly one condition: {', '.join(CONDITIONS)}")
        rule.condition = given[0]
        v = item[rule.condition]
        if rule.condition == "required":
            if v is not True:
                raise ValueError("'required' must be true")
        elif rule.condition == "one_of":
            if not isinstance(v, list) or not v or not all(isinstance(x, (str, int, float, bool)) for x in v):
                raise ValueError("'one_of' must be a non-empty list of values")
            v = [_text(x) for x in v]
        elif rule.condition == "matches":
            rule.regex = _compile(v, rule.ignore_case, "matches")
        elif not isinstance(v, (str, int, float, bool)):
            raise ValueError(f"'{rule.condition}' must be a single value")
        else:
            v = _text(v)
        rule.value = v
        d = item.get("default")
        if d is not None and not isinstance(d, (str, int, float, bool)):
            raise ValueError("'default' must be a single value")
        rule.default = None if d is None else _text(d)
    elif kind == "forbidden_reference":
        rule.targets = _str_list(item, "targets")
        if not rule.targets:
            raise ValueError("'targets' is required (element names, glob patterns allowed)")
    return rule


def _text(v: Any) -> str:
    if isinstance(v, bool):
        return "Yes" if v else "No"  # YAML reads Yes/No as booleans; D365 metadata writes them as text
    return str(v)


# ----------------------------------------------------------------------------- X++ text helpers


def blank_comments(src: str) -> str:
    """Replace X++ comments with spaces (line breaks kept), leaving code and string literals in place."""
    out = list(src)
    i, n = 0, len(src)
    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            j = src.find("\n", i)
            j = n if j == -1 else j
            for k in range(i, j):
                out[k] = " "
            i = j
        elif ch == "/" and nxt == "*":
            j = src.find("*/", i + 2)
            j = n if j == -1 else j + 2
            for k in range(i, j):
                if out[k] != "\n":
                    out[k] = " "
            i = j
        elif ch == "@" and nxt == '"':  # verbatim string: "" is an escaped quote
            i += 2
            while i < n:
                if src[i] == '"':
                    if i + 1 < n and src[i + 1] == '"':
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
        elif ch in ('"', "'"):
            quote = ch
            i += 1
            while i < n and src[i] != quote and src[i] != "\n":
                i += 2 if src[i] == "\\" else 1
            i += 1
        else:
            i += 1
    return "".join(out)


@dataclass
class CodeHit:
    rule: CustomRule
    line: int
    snippet: str


def scan_code(rules: list[CustomRule], e: Elem, segments: list[tuple[str, int]]) -> list[CodeHit]:
    """Search the code_pattern rules that apply to ``e`` in its X++ ``segments`` ((text, first file line) pairs).

    The custom_only filter is the caller's job (model ownership is known only once every descriptor is read)."""
    hits: list[CodeHit] = []
    if not segments:
        return hits
    blanked: list[tuple[str, str, int]] | None = None
    for rule in rules:
        if rule.stopped or not rule.applies_to(e, check_custom=False):
            continue
        if blanked is None:
            blanked = [(text, blank_comments(text), base) for text, base in segments]
        t0 = time.perf_counter()
        try:
            _scan_rule(rule, blanked, hits)
        except Exception as exc:  # defensive: an organisational rule must not abort the run
            rule.stop_reason = f"internal error {type(exc).__name__}: {str(exc)[:200]}"
        rule.seconds += time.perf_counter() - t0
        if rule.seconds > RULE_TIME_BUDGET_SECONDS and not rule.stopped:
            rule.stop_reason = f"time budget of {RULE_TIME_BUDGET_SECONDS:.0f} s for pattern matching used up"
    return hits


def _scan_rule(rule: CustomRule, blanked: list[tuple[str, str, int]], hits: list[CodeHit]) -> int:
    count = 0
    for original, code, base in blanked:
        searched = original if rule.search_comments else code
        lines = None
        for m in rule.regex.finditer(searched):  # type: ignore[union-attr]
            if count >= rule.max_findings_per_element:
                rule.truncated += 1  # more matches than reported in this element
                return count
            text = m.group(0)
            start = m.start() + (len(text) - len(text.lstrip())) if text.strip() else m.start()  # skip leading blank lines
            rel = searched.count("\n", 0, start)
            if lines is None:
                lines = original.split("\n")
            hits.append(CodeHit(rule, base + rel, lines[rel].strip()[:200] if rel < len(lines) else m.group(0)[:200]))
            count += 1
    return count


# ----------------------------------------------------------------------------- evaluation


def _where(e: Elem, line: int) -> str:
    best = None
    for m in e.methods():
        if m.line_start <= line <= m.line_end and (best is None or m.line_end - m.line_start < best.line_end - best.line_start):
            best = m
    return f"{best.owner or e.name}.{best.name}" if best else e.name


def report_code_hits(sink: DiagSink, e: Elem, hits: list[CodeHit]) -> None:
    for h in hits:
        if h.rule.custom_only and not e.custom:
            continue
        sink.add(e, h.rule.id, f"{_where(e, h.line)} line {h.line}", line=h.line, evidence=h.snippet, source="org_rule",
                 meta={"rule_kind": "code_pattern", "pattern": h.rule.regex.pattern if h.rule.regex else None})


def element_references(e: Elem) -> Iterator[tuple[str, str, int | None, str]]:
    """(target name, reference kind, line, where) for metadata and X++ references of one element."""
    for _ttype, target, kind, _meta in e.info.refs:
        if target:
            yield target, kind, e.info.name_line, e.name
    for c in e.classes():
        if c.extends:
            yield c.extends, "class_extends", c.line_start, c.name
        for itf in c.implements:
            yield itf, "class_implements", c.line_start, c.name
    for m in e.methods():
        where = f"{m.owner or e.name}.{m.name}"
        for s in m.statements:
            if s.kind in ("select", "update_recordset", "insert_recordset", "delete_from"):
                if s.data.get("table"):
                    yield s.data["table"], s.kind, s.line, where
                for j in s.data.get("joins") or []:
                    if j.get("table"):
                        yield j["table"], "select_join", s.line, where
        for _rtype, target, ln in m.references:
            yield target, "code_reference", ln, where


def evaluate_custom_rules(rules: list[CustomRule], elems: list[Elem], sink: DiagSink) -> None:
    """naming, metadata_property and forbidden_reference rules (code_pattern rules run while files are read).

    A rule that fails on unexpected input is stopped (``stop_reason``); it never stops the D365 phase."""
    for rule in rules:
        if rule.kind == "code_pattern":
            continue
        try:
            _evaluate_rule(rule, elems, sink)
        except Exception as exc:  # defensive: an organisational rule must not abort the run
            rule.stop_reason = f"internal error {type(exc).__name__}: {str(exc)[:200]}"


def _evaluate_rule(rule: CustomRule, elems: list[Elem], sink: DiagSink) -> None:
    for e in elems:
        if not rule.applies_to(e):
            continue
        if rule.kind == "naming":
            if not rule.regex.search(e.name):  # type: ignore[union-attr]
                sink.add(e, rule.id, f"{e.etype} {e.name} does not match {rule.regex.pattern!r}", line=e.info.name_line,  # type: ignore[union-attr]
                         evidence=f"{e.etype} {e.name}", source="org_rule", meta={"rule_kind": "naming"})
        elif rule.kind == "metadata_property":
            _check_property(rule, e, sink)
        elif rule.kind == "forbidden_reference":
            reported: set[tuple[str, str]] = set()  # first occurrence per method/element and target
            for target, kind, line, where in element_references(e):
                key = (where, target.lower())
                if key in reported:
                    continue
                if _glob_any(target.rsplit(".", 1)[-1], rule.targets) or _glob_any(target, rule.targets):
                    reported.add(key)
                    sink.add(e, rule.id, f"{where} references {target} ({kind})", line=line, evidence=f"{where} -> {target}",
                             source="org_rule", meta={"rule_kind": "forbidden_reference", "target": target, "reference_kind": kind})


def _check_property(rule: CustomRule, e: Elem, sink: DiagSink) -> None:
    if e.info.parse_error and "XML parse error" in e.info.parse_error:
        return  # properties of an unparsable file are unknown, not missing
    props = {k.lower(): v for k, v in e.info.properties.items()} | e.info.top_properties
    raw = props.get(rule.prop.lower())
    value = (raw if raw not in (None, "") else rule.default)
    value = None if value is None else str(value).strip()
    fold = (lambda s: s.lower()) if rule.ignore_case or rule.condition in ("equals", "not_equals", "one_of") else (lambda s: s)
    ok: bool
    if rule.condition == "required":
        ok = bool(value)
    elif value in (None, ""):
        ok = rule.condition == "not_equals"
    elif rule.condition == "equals":
        ok = fold(value) == fold(rule.value)
    elif rule.condition == "not_equals":
        ok = fold(value) != fold(rule.value)
    elif rule.condition == "one_of":
        ok = fold(value) in {fold(v) for v in rule.value}
    else:
        ok = bool(rule.regex.search(value))  # type: ignore[union-attr]
    if ok:
        return
    shown = "not set" if value in (None, "") else f"= {value!r}"
    if rule.condition == "required":
        expected = "must be set"
    elif rule.condition == "one_of":
        expected = f"must be one of {', '.join(rule.value)}"
    elif rule.condition == "matches":
        expected = f"must match {rule.regex.pattern!r}"  # type: ignore[union-attr]
    else:
        expected = f"must {'not ' if rule.condition == 'not_equals' else ''}be {rule.value!r}"
    sink.add(e, rule.id, f"{e.etype} {e.name}: {rule.prop} {shown} ({expected})", line=e.info.name_line,
             evidence=f"{rule.prop} {shown}", source="org_rule",
             meta={"rule_kind": "metadata_property", "property": rule.prop, "value": value, "default_used": raw in (None, "") and rule.default is not None})
