"""Embedded advisory list: version parsing/comparison and range matching."""

from __future__ import annotations

import pytest

from cia.security.advisories import (
    ADVISORIES,
    CURATED_ON,
    Version,
    exact_version_from_spec,
    match_dependency,
    parse_version,
)


@pytest.mark.parametrize(
    "a,b",
    [("1.0", "1.0.1"), ("2.0-beta9", "2.0"), ("2.0-beta9", "2.0-rc1"), ("4.17.20", "4.17.21"), ("1.9", "1.10"), ("2.12.3", "2.12.4"), ("v1.2", "1.3")],
)
def test_version_ordering(a, b):
    assert Version(a) < Version(b)


def test_version_equality_and_qualifiers():
    assert Version("1.0") == Version("1.0.0")
    assert Version("2.17.1.Final") == Version("2.17.1")
    assert hash(Version("1.0")) == hash(Version("1.0.0"))
    assert parse_version("not-a-version") is None


def ids(eco, name, spec=None, resolved=None):
    return [(m.advisory.id, m.exact) for m in match_dependency(eco, name, spec, resolved)]


def test_log4j_ranges_including_backports():
    assert ("CVE-2021-44228", True) in ids("maven", "org.apache.logging.log4j:log4j-core", "2.14.1")
    assert ids("maven", "org.apache.logging.log4j:log4j-core", "2.17.1") == []
    assert ids("maven", "org.apache.logging.log4j:log4j-core", "2.12.4") == []  # Java 7 backport fixed
    assert ids("maven", "org.apache.logging.log4j:log4j-core", "2.3.2") == []  # Java 6 backport fixed
    assert ids("maven", "org.apache.logging.log4j:log4j-core", "2.12.1")
    assert ids("maven", "org.apache.logging.log4j:log4j-core", "1.2.17") == []  # log4j 1.x is a different advisory/EOL item


def test_npm_and_pypi_matches():
    assert ids("npm", "lodash", "4.17.15") == [("CVE-2021-23337", True)]
    assert ids("npm", "lodash", "4.17.21") == []
    assert ids("npm", "lodash", "^4.17.15", "4.17.21") == []  # lockfile resolution wins
    assert ids("npm", "lodash", "^4.17.15") == [("CVE-2021-23337", False)]  # range only: heuristic
    assert ids("pypi", "PyYAML", "==5.3.1") == [("CVE-2020-14343", True)]
    assert ids("pypi", "pyyaml", ">=6.0") == []
    assert ids("pypi", "requests", "==2.30.0") == [("CVE-2023-32681", True)]
    assert ids("nuget", "Newtonsoft.Json", "12.0.3") == [("GHSA-5crp-9r3c-p9vr", True)]
    assert ids("npm", "minimist", "0.2.3") and not ids("npm", "minimist", "0.2.4") and ids("npm", "minimist", "1.2.5")


def test_malicious_exact_versions_and_all_versions():
    assert ids("npm", "event-stream", "3.3.6") == [("CIA-MAL-2018-EVENT-STREAM", True)]
    assert ids("npm", "event-stream", "3.3.5") == []
    assert ids("npm", "event-stream", "^3.3.4") == []  # exact-version advisories need an exact version
    assert ids("npm", "ua-parser-js", "0.7.29") and not ids("npm", "ua-parser-js", "0.7.30")
    assert ids("npm", "node-serialize", "0.0.4") == [("CVE-2017-5941", True)]


def test_exact_version_from_spec():
    assert exact_version_from_spec("pypi", "==1.2.3") == "1.2.3"
    assert exact_version_from_spec("pypi", ">=1.2") is None
    assert exact_version_from_spec("npm", "1.2.3") == "1.2.3"
    assert exact_version_from_spec("npm", "^1.2.3") is None
    assert exact_version_from_spec("maven", "[1.0,2.0)") is None
    assert exact_version_from_spec("maven", "${spring.version}") is None
    assert exact_version_from_spec("nuget", "[13.0.1]") == "13.0.1"


def test_list_is_dated_and_small():
    assert CURATED_ON == "2026-12-02"
    assert 5 <= len(ADVISORIES) <= 30
