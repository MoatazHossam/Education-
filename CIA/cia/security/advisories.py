"""Small curated, embedded list of well-known vulnerable / malicious package versions.

IMPORTANT - what this is and is not:
* Curated on 2026-12-02 by the CIA maintainers from public advisories.
* It is NOT a vulnerability database and NOT exhaustive: it covers a handful of high-profile cases so
  that an offline run still flags them. Absence of a match says nothing about the security of a
  dependency. For real coverage run an up-to-date scanner (e.g. Trivy with a current database) and
  record its database date.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import total_ordering

CURATED_ON = "2026-12-02"
DISCLAIMER = (
    f"Embedded CIA reference list curated on {CURATED_ON}; not a vulnerability database and not exhaustive. "
    "A missing match is not evidence that a dependency is free of vulnerabilities."
)

_PRE_TAGS = ("alpha", "beta", "rc", "pre", "preview", "dev", "snapshot", "milestone", "cr", "a", "b", "m")
_REL_QUALIFIERS = ("final", "release", "ga", "jre", "android", "sp")


@total_ordering
class Version:
    """Lenient version: numeric release tuple + optional pre-release tag (pre-release < release)."""

    __slots__ = ("pre", "raw", "release")

    def __init__(self, raw: str) -> None:
        self.raw = raw
        s = raw.strip().lstrip("vV=").strip()
        m = re.match(r"^(\d+(?:\.\d+)*)(.*)$", s)
        if not m:
            raise ValueError(f"not a version: {raw!r}")
        self.release = tuple(int(x) for x in m.group(1).split("."))
        rest = m.group(2).strip(".-_+ ").lower()
        self.pre: tuple | None = None
        if rest:
            word = re.match(r"([a-z]+)\.?(\d*)", rest)
            if word and word.group(1) in _PRE_TAGS:
                self.pre = (word.group(1), int(word.group(2) or 0))
            elif word and word.group(1) in _REL_QUALIFIERS or rest.startswith("+"):
                self.pre = None

    def _key(self, n: int) -> tuple:
        rel = self.release + (0,) * (n - len(self.release))
        return (rel, 0 if self.pre is not None else 1, self.pre or ("", 0))

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Version):
            return NotImplemented
        n = max(len(self.release), len(other.release))
        return self._key(n) == other._key(n)

    def __lt__(self, other: Version) -> bool:
        n = max(len(self.release), len(other.release))
        return self._key(n) < other._key(n)

    def __hash__(self) -> int:
        rel = self.release
        while len(rel) > 1 and rel[-1] == 0:
            rel = rel[:-1]
        return hash((rel, self.pre))

    def __repr__(self) -> str:
        return f"Version({self.raw!r})"


def parse_version(raw: str | None) -> Version | None:
    if not raw:
        return None
    try:
        return Version(raw)
    except ValueError:
        return None


@dataclass(frozen=True)
class Advisory:
    id: str
    ecosystem: str  # npm | pypi | maven | nuget
    package: str  # normalised name (maven: group:artifact)
    title: str
    severity: str
    summary: str
    # list of [introduced, fixed) ranges; None = unbounded on that side
    ranges: tuple[tuple[str | None, str | None], ...] = ()
    exact_versions: tuple[str, ...] = ()
    all_versions: bool = False
    aliases: tuple[str, ...] = ()
    fixed_in: str | None = None
    kind: str = "vulnerability"  # vulnerability | malicious
    references: tuple[str, ...] = field(default_factory=tuple)

    def affects(self, version: Version) -> bool:
        if self.all_versions:
            return True
        if any(version == Version(v) for v in self.exact_versions):
            return True
        for lo, hi in self.ranges:
            if lo is not None and version < Version(lo):
                continue
            if hi is not None and not version < Version(hi):
                continue
            return True
        return False


ADVISORIES: list[Advisory] = [
    Advisory(
        "CVE-2021-44228", "maven", "org.apache.logging.log4j:log4j-core",
        "Log4Shell: remote code execution via JNDI lookups (and follow-up CVEs)", "critical",
        "Apache Log4j 2 message lookup substitution allows remote code execution (CVE-2021-44228); follow-up fixes for "
        "CVE-2021-45046, CVE-2021-45105 and CVE-2021-44832 ended in 2.17.1 (Java 8), 2.12.4 (Java 7) and 2.3.2 (Java 6).",
        ranges=(("2.0-beta9", "2.3.2"), ("2.4", "2.12.4"), ("2.13.0", "2.17.1")),
        aliases=("CVE-2021-45046", "CVE-2021-45105", "CVE-2021-44832"), fixed_in="2.17.1",
        references=("https://logging.apache.org/log4j/2.x/security.html",),
    ),
    Advisory(
        "CVE-2021-23337", "npm", "lodash", "lodash: command injection via template()", "high",
        "lodash versions before 4.17.21 are vulnerable to command injection through the template function.",
        ranges=((None, "4.17.21"),), fixed_in="4.17.21",
    ),
    Advisory(
        "CVE-2020-11022", "npm", "jquery", "jQuery: cross-site scripting in htmlPrefilter / DOM manipulation methods", "medium",
        "jQuery before 3.5.0 may execute untrusted HTML passed to DOM manipulation methods (CVE-2020-11022, CVE-2020-11023).",
        ranges=((None, "3.5.0"),), aliases=("CVE-2020-11023",), fixed_in="3.5.0",
    ),
    Advisory(
        "CVE-2021-44906", "npm", "minimist", "minimist: prototype pollution", "critical",
        "minimist before 1.2.6 (and before 0.2.4 on the 0.x line) allows prototype pollution via crafted arguments.",
        ranges=((None, "0.2.4"), ("1.0.0", "1.2.6")), fixed_in="1.2.6",
    ),
    Advisory(
        "CVE-2020-14343", "pypi", "pyyaml", "PyYAML: arbitrary code execution through full_load / FullLoader", "critical",
        "PyYAML before 5.4 allows arbitrary code execution when processing untrusted YAML with full_load/FullLoader.",
        ranges=((None, "5.4"),), fixed_in="5.4",
    ),
    Advisory(
        "CVE-2023-32681", "pypi", "requests", "Requests: Proxy-Authorization header leaked on redirect", "medium",
        "Requests 2.3.0 to before 2.31.0 can leak Proxy-Authorization headers to destination servers on HTTPS redirects.",
        ranges=(("2.3.0", "2.31.0"),), fixed_in="2.31.0",
    ),
    Advisory(
        "CVE-2022-42889", "maven", "org.apache.commons:commons-text", "Apache Commons Text: 'Text4Shell' variable interpolation RCE", "critical",
        "Apache Commons Text 1.5 to before 1.10.0 performs unsafe variable interpolation (script, dns, url lookups) by default.",
        ranges=(("1.5", "1.10.0"),), fixed_in="1.10.0",
    ),
    Advisory(
        "GHSA-5crp-9r3c-p9vr", "nuget", "newtonsoft.json", "Newtonsoft.Json: denial of service via deeply nested input", "high",
        "Newtonsoft.Json before 13.0.1 can be driven into a stack overflow / excessive resource use by crafted JSON.",
        ranges=((None, "13.0.1"),), fixed_in="13.0.1",
    ),
    Advisory(
        "CVE-2017-5941", "npm", "node-serialize", "node-serialize: remote code execution through unserialize()", "critical",
        "node-serialize evaluates JavaScript functions embedded in serialised objects; all published versions are affected (no fix).",
        all_versions=True,
    ),
    Advisory(
        "CIA-MAL-2018-EVENT-STREAM", "npm", "event-stream", "event-stream 3.3.6: compromised release (malicious flatmap-stream dependency)", "critical",
        "event-stream 3.3.6 pulled in the malicious flatmap-stream package that targeted cryptocurrency wallets (November 2018).",
        exact_versions=("3.3.6",), kind="malicious",
    ),
    Advisory(
        "CIA-MAL-2018-FLATMAP-STREAM", "npm", "flatmap-stream", "flatmap-stream 0.1.1: malicious package", "critical",
        "flatmap-stream 0.1.1 contained an encrypted malicious payload (event-stream incident, November 2018).",
        exact_versions=("0.1.1",), kind="malicious",
    ),
    Advisory(
        "CIA-MAL-2021-UA-PARSER-JS", "npm", "ua-parser-js", "ua-parser-js: hijacked releases 0.7.29, 0.8.0, 1.0.0", "critical",
        "The npm account of ua-parser-js was compromised in October 2021; versions 0.7.29, 0.8.0 and 1.0.0 installed malware.",
        exact_versions=("0.7.29", "0.8.0", "1.0.0"), kind="malicious",
    ),
]


def normalize_name(ecosystem: str, name: str) -> str:
    n = name.strip()
    if ecosystem == "pypi":
        return re.sub(r"[-_.]+", "-", n).lower()
    if ecosystem in ("npm", "nuget", "composer", "gem", "cargo"):
        return n.lower()
    return n


def exact_version_from_spec(ecosystem: str, spec: str | None) -> str | None:
    """Return the version if ``spec`` pins exactly one version, else None."""
    if not spec:
        return None
    s = spec.strip()
    if ecosystem == "pypi":
        m = re.fullmatch(r"===?\s*([0-9][0-9A-Za-z.\-+!]*)", s)
        return m.group(1) if m and "*" not in m.group(1) else None
    if ecosystem in ("npm", "composer"):
        m = re.fullmatch(r"=?v?(\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.\-]+)?)", s)
        return m.group(1) if m else None
    if ecosystem == "nuget":
        m = re.fullmatch(r"\[?\s*(\d+(?:\.\d+){0,3}(?:-[0-9A-Za-z.\-]+)?)\s*\]?", s)
        return m.group(1) if m else None
    if ecosystem in ("maven", "gradle"):
        if any(c in s for c in "[](),") or s.upper() in ("LATEST", "RELEASE") or s.endswith("+") or "${" in s:
            return None
        return s if re.match(r"^\d", s) else None
    if ecosystem == "cargo":
        m = re.fullmatch(r"=\s*(\d+\.\d+\.\d+\S*)", s)
        return m.group(1) if m else None
    if ecosystem == "gem":
        m = re.fullmatch(r"=?\s*(\d+(?:\.\d+)*)", s)
        return m.group(1) if m else None
    if ecosystem == "go":
        m = re.fullmatch(r"v?(\d+\.\d+\.\d+\S*)", s)
        return m.group(1) if m else None
    return None


def lower_bound_from_spec(spec: str | None) -> str | None:
    """The first version number in a range spec (e.g. '^4.17.15' -> '4.17.15', '>=2.0,<3' -> '2.0')."""
    if not spec:
        return None
    m = re.search(r"(\d+(?:\.\d+)+(?:-[0-9A-Za-z.]+)?)", spec)
    return m.group(1) if m else None


@dataclass
class AdvisoryMatch:
    advisory: Advisory
    version: str
    exact: bool  # True: resolved/pinned version known; False: inferred from a range lower bound


def match_dependency(ecosystem: str, name: str, version_spec: str | None, resolved_version: str | None) -> list[AdvisoryMatch]:
    eco = "maven" if ecosystem == "gradle" else ecosystem
    norm = normalize_name(eco, name)
    cands = [a for a in ADVISORIES if a.ecosystem == eco and a.package == norm]
    if not cands:
        return []
    exact = resolved_version or exact_version_from_spec(eco, version_spec)
    out: list[AdvisoryMatch] = []
    for adv in cands:
        if adv.all_versions:
            out.append(AdvisoryMatch(adv, exact or (version_spec or "any"), exact is not None))
            continue
        if exact:
            v = parse_version(exact)
            if v is not None and adv.affects(v):
                out.append(AdvisoryMatch(adv, exact, True))
            continue
        lb = lower_bound_from_spec(version_spec)
        v = parse_version(lb)
        if v is not None and adv.affects(v) and not adv.exact_versions:
            out.append(AdvisoryMatch(adv, lb or "", False))
    return out
