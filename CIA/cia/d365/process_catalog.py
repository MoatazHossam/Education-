"""Organisation process catalog from ``d365.process_catalog_file`` (a YAML file the organisation writes).

CIA maps D365 customisations to business processes through a built-in list of standard element names per process
(``PROCESS_ELEMENTS`` in ``rules.py``). This file lets an organisation add its own processes, add names to a built-in
process, and name its own custom elements::

    version: 1
    processes:
      - name: Employee loans            # a new process, or the name of a built-in process to add names to it
        description: Staff loans and salary deductions      # optional
        elements:
          - XYZLoanTable                # an exact element name (standard or custom)
          - "XYZLoan*"                  # a pattern: * = any characters, ? = one character

Rules:

* An exact name in this file wins over the built-in list: a standard name that the built-in list puts in another
  process moves to the process named here (the move is reported).
* An exact name, built-in or from this file, wins over a pattern; the first matching pattern in file order wins.
* A custom element whose own name is listed (exact or pattern) is mapped to the process with basis ``declared``.
  Other custom elements are mapped, as before, only through references (extension, handler, relation, data source,
  data access) to a listed name, with basis ``static_analysis``.

The file is declarative; CIA never executes anything from it. A file that cannot be used leaves the built-in list
unchanged; an invalid entry is skipped and reported while the valid entries are used.
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cia.d365.custom_rules import read_yaml_document
from cia.d365.rules import PROCESS_ELEMENTS, PROCESS_INDEX

MAX_FILE_BYTES = 1_000_000
MAX_PROCESSES = 200
MAX_ELEMENTS = 5000  # exact names and patterns in the whole file
MAX_NAME_CHARS = 80
MAX_DESCRIPTION_CHARS = 300
PROCESS_KEYS = {"name", "description", "elements"}
ELEMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,80}$")
PATTERN_RE = re.compile(r"^[A-Za-z0-9_*?]{1,81}$")
LITERAL_RUN_RE = re.compile(r"[A-Za-z0-9_]{3,}")
BUILTIN_BY_LOWER = {p.lower(): p for p in PROCESS_ELEMENTS}


@dataclass
class CatalogProcess:
    name: str
    description: str = ""
    extends_builtin: bool = False
    names: list[str] = field(default_factory=list)
    patterns: list[str] = field(default_factory=list)
    moved: dict[str, str] = field(default_factory=dict)  # name -> built-in process it was moved from


@dataclass
class ProcessCatalog:
    path: str | None = None
    sha256: str | None = None
    status: str = "not_configured"  # not_configured | loaded | partial | failed
    errors: list[str] = field(default_factory=list)
    text: str | None = None
    processes: list[CatalogProcess] = field(default_factory=list)
    index: dict[str, str] = field(default_factory=lambda: dict(PROCESS_INDEX))
    declared_exact: dict[str, tuple[str, str]] = field(default_factory=dict)  # lower name -> (process, name as written)
    pattern_rules: list[tuple[re.Pattern[str], str, str]] = field(default_factory=list)  # (regex, process, pattern)
    _cache: dict[str, tuple[str, str] | None] = field(default_factory=dict, repr=False)

    def lookup(self, name: str | None) -> str | None:
        """Process of a referenced element name (built-in list + this file), or None."""
        if not name:
            return None
        key = name.lower()
        hit = self.index.get(key)
        if hit is not None:
            return hit
        m = self._pattern(key)
        return m[0] if m else None

    def declared(self, name: str) -> tuple[str, str] | None:
        """(process, entry) when this file itself names the element, by exact name or pattern."""
        key = name.lower()
        if key in self.declared_exact:
            return self.declared_exact[key]
        if key in self.index:  # an exact built-in name wins over a pattern of this file
            return None
        return self._pattern(key)

    @property
    def has_declarations(self) -> bool:
        return bool(self.declared_exact or self.pattern_rules)

    def _pattern(self, key: str) -> tuple[str, str] | None:
        if not self.pattern_rules:
            return None
        if key not in self._cache:
            self._cache[key] = next(((proc, pat) for rx, proc, pat in self.pattern_rules if rx.match(key)), None)
        return self._cache[key]

    def effective(self) -> dict[str, dict[str, list[str]]]:
        """Process -> {"names": [...], "patterns": [...]} as used in a run (built-in list plus this file)."""
        written = {n.lower(): n for names in PROCESS_ELEMENTS.values() for n in names}
        written.update({k: v[1] for k, v in self.declared_exact.items()})
        out: dict[str, dict[str, list[str]]] = {p: {"names": [], "patterns": []} for p in PROCESS_ELEMENTS}
        for cp in self.processes:
            out.setdefault(cp.name, {"names": [], "patterns": []})
        for key, proc in self.index.items():
            out.setdefault(proc, {"names": [], "patterns": []})["names"].append(written.get(key, key))
        for _, proc, pat in self.pattern_rules:
            out[proc]["patterns"].append(pat)
        for v in out.values():
            v["names"].sort(key=str.lower)
        return out

    def summary(self, components: dict[str, int] | None = None) -> dict[str, Any]:
        components = components or {}
        return {
            "status": self.status, "file": self.path, "sha256": self.sha256, "errors": self.errors,
            "processes": [{"name": cp.name, "origin": "extends built-in" if cp.extends_builtin else "new", "description": cp.description,
                           "names": len(cp.names), "patterns": cp.patterns, "moved": cp.moved,
                           "components": components.get(cp.name, 0)} for cp in self.processes],
        }


def builtin_catalog() -> ProcessCatalog:
    return ProcessCatalog()


def load_process_catalog(path: str | Path | None) -> ProcessCatalog:
    """Read and validate a process catalog file. Never raises for bad content: problems are returned in ``errors``."""
    if not path or not str(path).strip():
        return builtin_catalog()
    p = Path(path)
    cat = ProcessCatalog(path=str(p), status="failed")
    doc = read_yaml_document(p, "process catalog file", MAX_FILE_BYTES)
    cat.sha256, cat.text, data = doc.sha256, doc.text, doc.data
    if doc.error:
        cat.errors.append(doc.error)
        return cat
    if isinstance(data, list):
        data = {"processes": data}
    if not isinstance(data, dict) or not isinstance(data.get("processes"), list):
        cat.errors.append("process catalog file must contain a 'processes:' list")
        return cat
    unknown_top = sorted(set(map(str, data)) - {"version", "processes"})
    if unknown_top:
        cat.errors.append(f"unknown top-level key(s): {', '.join(unknown_top)} (expected 'version' and 'processes')")
    if data.get("version", 1) != 1:
        cat.errors.append(f"unsupported process catalog version {data.get('version')!r} (supported: 1)")
        return cat
    items = data["processes"]
    if len(items) > MAX_PROCESSES:
        cat.errors.append(f"{len(items)} processes; only the first {MAX_PROCESSES} are read")
        items = items[:MAX_PROCESSES]
    seen_process: set[str] = set()
    owner: dict[str, str] = {}  # lower exact name or pattern -> process that listed it first in this file
    budget = MAX_ELEMENTS
    for i, item in enumerate(items, 1):
        label = f"process #{i}"
        if isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"].strip():
            label = f"process #{i} ({item['name'].strip()})"
        try:
            cp, raw_elements = _parse_process(item)
        except ValueError as exc:
            cat.errors.append(f"{label}: {exc}")
            continue
        if cp.name.lower() in seen_process:
            cat.errors.append(f"{label}: this process is listed twice; only the first entry is used")
            continue
        seen_process.add(cp.name.lower())
        if len(raw_elements) > budget:
            cat.errors.append(f"{label}: the file lists more than {MAX_ELEMENTS} element names and patterns; the rest are ignored")
            raw_elements = raw_elements[:budget]
        budget -= len(raw_elements)
        for j, raw in enumerate(raw_elements, 1):
            problem = _add_element(cat, cp, raw, owner)
            if problem:
                cat.errors.append(f"{label}, element #{j}: {problem}")
        if cp.names or cp.patterns:
            cat.processes.append(cp)
        else:
            cat.errors.append(f"{label}: no valid element name; the process is not used")
    cat.status = "loaded" if not cat.errors else ("partial" if cat.processes else "failed")
    if cat.status == "failed":  # nothing usable: the built-in list stays exactly as it is
        keep = (cat.path, cat.sha256, cat.errors, cat.text)
        cat = ProcessCatalog(status="failed")
        cat.path, cat.sha256, cat.errors, cat.text = keep
    return cat


def _parse_process(item: Any) -> tuple[CatalogProcess, list[Any]]:
    if not isinstance(item, dict):
        raise ValueError("each process must be a mapping with 'name' and 'elements'")
    unknown = sorted(set(map(str, item)) - PROCESS_KEYS)
    if unknown:
        raise ValueError(f"unknown key(s): {', '.join(unknown)} (allowed: {', '.join(sorted(PROCESS_KEYS))})")
    name = item.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("'name' is required (the process name shown in the reports)")
    name = " ".join(name.split())
    if len(name) > MAX_NAME_CHARS:
        raise ValueError(f"'name' is longer than {MAX_NAME_CHARS} characters")
    if any(ord(ch) < 32 for ch in name):
        raise ValueError("'name' contains control characters")
    desc = item.get("description", "")
    if desc is None:
        desc = ""
    if not isinstance(desc, str):
        raise ValueError("'description' must be text")
    if len(desc) > MAX_DESCRIPTION_CHARS:
        raise ValueError(f"'description' is longer than {MAX_DESCRIPTION_CHARS} characters")
    elements = item.get("elements")
    if not isinstance(elements, list) or not elements:
        raise ValueError("'elements' must be a non-empty list of element names or patterns")
    builtin = BUILTIN_BY_LOWER.get(name.lower())
    return CatalogProcess(name=builtin or name, description=" ".join(desc.split()), extends_builtin=builtin is not None), elements


def _add_element(cat: ProcessCatalog, cp: CatalogProcess, raw: Any, owner: dict[str, str]) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return "must be an element name such as XYZLoanTable or a pattern such as XYZLoan*"
    value = raw.strip()
    key = value.lower()
    if key in owner:
        first = owner[key]
        return f"'{value}' is already listed" + (" in this process" if first == cp.name else f" under '{first}'") + "; the first entry is used"
    if "*" in value or "?" in value:
        if not PATTERN_RE.match(value):
            return f"'{value}' is not a valid pattern (letters, digits, _, * and ? only)"
        if not LITERAL_RUN_RE.search(value):
            return f"'{value}' is too broad: a pattern needs at least 3 letters or digits in a row"
        owner[key] = cp.name
        cp.patterns.append(value)
        cat.pattern_rules.append((re.compile(fnmatch.translate(key)), cp.name, value))
        return None
    if not ELEMENT_RE.match(value):
        return f"'{value}' is not a valid element name (letters, digits and _, starting with a letter or _)"
    owner[key] = cp.name
    previous = cat.index.get(key)
    if previous is not None and previous != cp.name:
        cp.moved[value] = previous
    cat.index[key] = cp.name
    cat.declared_exact[key] = (cp.name, value)
    cp.names.append(value)
    return None
