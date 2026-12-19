"""SCA reachability filtering helpers (security roadmap P3-1)."""

from __future__ import annotations

from cia.security.phase import _declared_unused, _module_candidates, _top_module


def test_module_candidates_pypi_aliases_and_normalisation():
    assert "yaml" in _module_candidates("pypi", "PyYAML")
    assert "sklearn" in _module_candidates("pypi", "scikit-learn")
    assert "bs4" in _module_candidates("pypi", "beautifulsoup4")
    assert "dateutil" in _module_candidates("pypi", "python-dateutil")  # python- prefix stripped
    assert _module_candidates("pypi", "requests") == {"requests"}
    assert "ruamel_yaml" in _module_candidates("pypi", "ruamel.yaml")  # dots -> underscores


def test_module_candidates_npm_keeps_specifier():
    assert _module_candidates("npm", "lodash") == {"lodash"}
    assert _module_candidates("npm", "@scope/pkg") == {"@scope/pkg"}


def test_top_module():
    assert _top_module("requests.adapters") == "requests"
    assert _top_module("lodash/fp") == "lodash"
    assert _top_module("@Scope/Pkg/sub") == "@scope/pkg"
    assert _top_module("os") == "os"


def test_declared_unused_rules():
    assert _declared_unused("pypi", "requests", {"os", "sys"}) is True       # declared, not imported
    assert _declared_unused("pypi", "requests", {"requests"}) is False        # imported directly
    assert _declared_unused("pypi", "PyYAML", {"yaml"}) is False              # imported under its module alias
    assert _declared_unused("npm", "lodash", {"react"}) is True
    assert _declared_unused("npm", "@scope/pkg", {"@scope/pkg"}) is False
    assert _declared_unused("pypi", "requests", set()) is False               # no import data -> never "unused"
