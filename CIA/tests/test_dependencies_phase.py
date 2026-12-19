"""Dependency phase, dependency hygiene analysis, SBOM and security phase on a synthetic portfolio."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import func, select

from cia.database.models import Dependency, FileRecord, Insight, Project, QualityFinding, SecurityFinding, ToolRun
from cia.database.session import session_scope
from cia.dependencies.sbom import build_cyclonedx, write_sboms
from cia.services.pipeline import run_pipeline

PEM = "-----BEGIN " + "OPENSSH PRIVATE KEY" + "-----\n" + "b3BlbnNzaC1rZXktdjEAAAAA" + "\n-----END " + "OPENSSH PRIVATE KEY-----\n"
PHASES = ["validation", "extraction", "inventory", "discovery", "dependencies", "security_scan"]


def portfolio() -> dict[str, str | bytes]:
    web_pkg = {"name": "web", "version": "1.0.0", "dependencies": {"lodash": "^4.17.15", "react": "18.2.0", "event-stream": "3.3.6", "angular": "1.8.2"},
               "devDependencies": {"jest": "^29.7.0"}}
    web_lock = {"name": "web", "lockfileVersion": 3, "packages": {
        "": {"dependencies": {"lodash": "^4.17.15", "react": "18.2.0", "event-stream": "3.3.6", "angular": "1.8.2"}},
        "node_modules/lodash": {"version": "4.17.15", "license": "MIT"},
        "node_modules/react": {"version": "18.2.0"},
        "node_modules/event-stream": {"version": "3.3.6", "license": "MIT"},
        "node_modules/angular": {"version": "1.8.2", "license": "MIT"},
        "node_modules/event-stream/node_modules/flatmap-stream": {"version": "0.1.1"},
        "node_modules/jest": {"version": "29.7.0", "dev": True},
    }}
    return {
        "portfolio/web/package.json": json.dumps(web_pkg, indent=2),
        "portfolio/web/package-lock.json": json.dumps(web_lock, indent=2),
        "portfolio/web/node_modules/react/package.json": json.dumps({"name": "react", "version": "18.2.0", "license": "MIT"}),
        "portfolio/web/node_modules/lodash/package.json": json.dumps({"name": "lodash", "version": "4.17.15", "license": "MIT"}),
        "portfolio/web/src/index.js": "console.log('hi');\n",
        "portfolio/web/.env": "DB_HOST=db\nDB_PASSWORD=" + "Qw7" + "Zr2Xk9Lm" + "\n",
        "portfolio/web/.env.example": "DB_PASSWORD=changeme\n",
        "portfolio/api/requirements.txt": "PyYAML==5.3.1\nrequests\nDjango==4.2.0\n",
        "portfolio/api/app.py": "import yaml\n",
        "portfolio/api/deploy/id_rsa": PEM,
        "portfolio/api/certs/store.pfx": b"\x30\x82\x01\x00" + b"\x00" * 64,
        "portfolio/svc/Svc.csproj": '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>net6.0</TargetFramework></PropertyGroup>'
                                    '<ItemGroup><PackageReference Include="Newtonsoft.Json" Version="12.0.3" />'
                                    '<ProjectReference Include="..\\lib\\Lib.csproj" /></ItemGroup></Project>',
        "portfolio/svc/Program.cs": "class P { static void Main() {} }\n",
        "portfolio/lib/Lib.csproj": '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>net8.0</TargetFramework></PropertyGroup></Project>',
        "portfolio/other/package.json": json.dumps({"name": "other", "dependencies": {"lodash": "3.10.1"}}),
        "portfolio/infra/main.tf": 'resource "x" "y" {}\n',
        "portfolio/infra/terraform.tfstate": '{"version": 4}\n',
    }


@pytest.fixture
def run(cia_home, make_zip, run_pipeline_for):
    z = make_zip(portfolio(), "portfolio.zip")
    run_id = run_pipeline_for(z, phases=PHASES)
    return cia_home, run_id


def _deps(settings, run_id):
    with session_scope(settings.database_path) as s:
        rows = s.execute(select(Dependency).where(Dependency.run_id == run_id)).scalars().all()
        s.expunge_all()
    return rows


def test_dependency_inventory_and_lockfile_merge(run):
    settings, run_id = run
    deps = _deps(settings, run_id)
    web = [d for d in deps if d.manifest_path.startswith("portfolio/web/")]
    lodash = [d for d in web if d.name == "lodash"]
    assert len(lodash) == 1, "lockfile entry must merge into the direct manifest entry"
    lo = lodash[0]
    assert lo.is_direct and lo.version_spec == "^4.17.15" and lo.resolved_version == "4.17.15"
    assert lo.license == "MIT" and "lockfile" in lo.license_source
    assert lo.purl == "pkg:npm/lodash@4.17.15"
    react = next(d for d in web if d.name == "react")
    assert react.license == "MIT" and "installed package manifest" in react.license_source
    flat = next(d for d in web if d.name == "flatmap-stream")
    assert not flat.is_direct and flat.parent == "event-stream" and flat.source == "lockfile"
    assert next(d for d in web if d.name == "jest").is_dev
    assert not [d for d in deps if "node_modules" in d.manifest_path], "vendor manifests are not portfolio dependencies"
    svc = [d for d in deps if d.manifest_path.endswith("Svc.csproj")]
    assert {d.ecosystem for d in svc} == {"nuget", "project", "framework"}
    assert next(d for d in svc if d.ecosystem == "project").name == "../lib/Lib.csproj"
    api = [d for d in deps if d.manifest_path.endswith("requirements.txt")]
    assert {d.name for d in api} == {"PyYAML", "requests", "Django"}
    assert None not in {d.project_id for d in deps}


def test_dependency_hygiene_findings(run):
    settings, run_id = run
    with session_scope(settings.database_path) as s:
        q = s.execute(select(QualityFinding).where(QualityFinding.run_id == run_id, QualityFinding.tool == "cia-deps")).scalars().all()
        ins = s.execute(select(Insight).where(Insight.run_id == run_id, Insight.source == "cia-deps")).scalars().all()
        by_rule: dict[str, list] = {}
        for f in q:
            by_rule.setdefault(f.rule_id, []).append(f)
        unpinned = by_rule["CIA-DEP-UNPINNED"]
        assert any("requests" in f.message for f in unpinned) and all(f.basis == "measured" for f in unpinned)
        assert not any("lodash" in f.message for f in unpinned), "lockfile-resolved deps are not unpinned"
        drift = by_rule["CIA-DEP-OUTDATED-DRIFT"]
        assert any(f.symbol == "lodash" and f.path.startswith("portfolio/other/") for f in drift)
        assert all(f.basis == "heuristic" for f in drift)
        eol = " ".join(f.message for f in by_rule["CIA-DEP-EOL"])
        assert "AngularJS" in eol and "Django below 5.2" in eol and ".NET 5-9" in eol
        assert ins and any("dependency records" in i.statement for i in ins)


def test_security_phase_files_advisories_risk(run):
    settings, run_id = run
    with session_scope(settings.database_path) as s:
        sec = s.execute(select(SecurityFinding).where(SecurityFinding.run_id == run_id)).scalars().all()
        rules = {(f.rule_id, f.path) for f in sec}
        assert ("CIA-SEC-FILE-DOTENV", "portfolio/web/.env") in rules
        assert not any(p == "portfolio/web/.env.example" for _r, p in rules)
        assert ("CIA-SEC-FILE-PRIVATE-KEY", "portfolio/api/deploy/id_rsa") in rules
        assert ("CIA-SEC-FILE-KEYSTORE", "portfolio/api/certs/store.pfx") in rules
        assert ("CIA-SEC-FILE-TFSTATE", "portfolio/infra/terraform.tfstate") in rules
        adv = {f.rule_id for f in sec if f.scanner == "cia-advisories"}
        assert {"CIA-ADV-CVE-2021-23337", "CIA-ADV-CIA-MAL-2018-EVENT-STREAM", "CIA-ADV-CIA-MAL-2018-FLATMAP-STREAM",
                "CIA-ADV-CVE-2020-14343", "CIA-ADV-GHSA-5crp-9r3c-p9vr"} <= adv
        lodash = next(f for f in sec if f.rule_id == "CIA-ADV-CVE-2021-23337")
        assert lodash.confidence == "high" and lodash.verification_status == "potential_vulnerability"
        assert "not a vulnerability database" in lodash.description
        assert lodash.uid and lodash.uid.startswith("SEC-")
        for p in s.execute(select(Project).where(Project.run_id == run_id)).scalars():
            r = json.loads(p.risk_json)
            assert "not evidence of security" in r["statement"] and 0 <= r["security_risk_index"] <= 100
            assert r["risk_index_basis"] == "heuristic"
        tools = {t.tool: t.status for t in s.execute(select(ToolRun).where(ToolRun.run_id == run_id)).scalars()}
        assert tools == {"gitleaks": "disabled", "semgrep": "disabled", "trivy": "disabled", "osv-scanner": "disabled",
                         "checkov": "disabled", "syft": "disabled"}


def test_phases_are_idempotent(run):
    settings, run_id = run

    def counts():
        with session_scope(settings.database_path) as s:
            return (
                s.execute(select(func.count(Dependency.id)).where(Dependency.run_id == run_id)).scalar_one(),
                s.execute(select(func.count(SecurityFinding.id)).where(SecurityFinding.run_id == run_id)).scalar_one(),
                s.execute(select(func.count(QualityFinding.id)).where(QualityFinding.run_id == run_id)).scalar_one(),
                s.execute(select(func.count(ToolRun.id)).where(ToolRun.run_id == run_id)).scalar_one(),
            )

    before = counts()
    run_pipeline(settings, run_id, only_phases=["dependencies", "security_scan"])
    assert counts() == before


def test_missing_tools_are_recorded_not_errors(cia_home, make_zip, run_pipeline_for, monkeypatch, tmp_path):
    empty = tmp_path / "emptybin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    # find_tool also looks inside CIA's own venv, so a developer who has e.g. semgrep pip-installed there
    # would otherwise see it as "ok" here. Force every optional tool to look missing so the test is
    # deterministic regardless of what is installed in the environment running it.
    monkeypatch.setattr("cia.security.external.find_tool", lambda name, settings: None)
    cia_home.tools.enabled = True
    z = make_zip({"p/requirements.txt": "flask==3.0.0\n"}, "t.zip")
    run_id = run_pipeline_for(z, phases=PHASES)
    with session_scope(cia_home.database_path) as s:
        tools = {t.tool: t.status for t in s.execute(select(ToolRun).where(ToolRun.run_id == run_id)).scalars()}
        from cia.database.models import PhaseStatus, RunEvent

        ph = s.execute(select(PhaseStatus).where(PhaseStatus.run_id == run_id, PhaseStatus.phase == "security_scan")).scalar_one()
        assert ph.status == "completed" and ph.errors == 0
        msgs = [e.message for e in s.execute(select(RunEvent).where(RunEvent.run_id == run_id, RunEvent.code == "tool_missing")).scalars()]
    assert tools == {"gitleaks": "missing", "semgrep": "missing", "trivy": "missing", "osv-scanner": "missing",
                     "checkov": "missing", "syft": "missing"}
    assert len(msgs) == 6


def test_osv_scanner_live_sca(cia_home, make_zip, run_pipeline_for):
    """End-to-end live SCA via osv-scanner (skipped unless the tool is installed).

    Verifies the new P1-1 dependency vulnerability scan against OSV's live database: a run produces
    osv-scanner dependency findings carrying real advisory ids, and the tool is recorded ok.
    """
    import shutil

    if not shutil.which("osv-scanner"):
        pytest.skip("osv-scanner is not installed on PATH")
    cia_home.tools.enabled = True
    for t in ("gitleaks", "semgrep", "trivy", "syft"):
        setattr(cia_home.tools, t, False)
    cia_home.tools.osv_scanner = True
    cia_home.tools.allow_network = True  # let osv-scanner fetch/refresh its offline OSV database
    z = make_zip({"svc/requirements.txt": "requests==2.19.1\npyyaml==5.1\n"}, "osv.zip")
    run_id = run_pipeline_for(z, phases=PHASES)
    with session_scope(cia_home.database_path) as s:
        tr = {t.tool: t.status for t in s.execute(select(ToolRun).where(ToolRun.run_id == run_id)).scalars()}
        assert tr.get("osv-scanner") == "ok", tr
        osv = list(s.execute(
            select(SecurityFinding).where(SecurityFinding.run_id == run_id, SecurityFinding.scanner == "osv-scanner")
        ).scalars())
        assert osv, "osv-scanner produced no findings for known-vulnerable packages"
        assert all(f.finding_class == "dependency" for f in osv)
        assert any(any(tag in (f.rule_id or "") for tag in ("CVE-", "GHSA", "PYSEC")) for f in osv)


def test_reachability_downranks_declared_but_unused(cia_home, make_zip, run_pipeline_for):
    """A vulnerable direct dependency the code never imports is down-ranked; an imported one is not."""
    import json
    import shutil

    if not shutil.which("osv-scanner"):
        pytest.skip("osv-scanner is not installed on PATH")
    cia_home.tools.enabled = True
    for t in ("gitleaks", "semgrep", "trivy", "checkov", "syft"):
        setattr(cia_home.tools, t, False)
    cia_home.tools.osv_scanner = True
    cia_home.tools.allow_network = True
    # pyyaml is imported (as `yaml`); requests is declared but never imported. Both are vulnerable.
    z = make_zip({
        "svc/requirements.txt": "requests==2.19.1\nPyYAML==5.1\n",
        "svc/app.py": "import yaml\n\n\ndef load(s):\n    return yaml.safe_load(s)\n",
    }, "reach.zip")
    run_id = run_pipeline_for(z, phases=["validation", "extraction", "inventory", "discovery",
                                         "static_analysis", "dependencies", "security_scan"])
    with session_scope(cia_home.database_path) as s:
        osv = list(s.execute(
            select(SecurityFinding).where(SecurityFinding.run_id == run_id, SecurityFinding.scanner == "osv-scanner")
        ).scalars())
        assert osv, "osv-scanner produced no findings"
        by_pkg = {}
        for f in osv:
            pkg = (json.loads(f.metadata_json) or {}).get("package", "")
            by_pkg.setdefault(pkg, []).append(f)
        assert "requests" in by_pkg and "pyyaml" in by_pkg
        # requests: declared, not imported -> tagged and down-ranked (not the default high)
        assert all((json.loads(f.metadata_json) or {}).get("reachability") == "declared_not_imported" for f in by_pkg["requests"])
        assert all(f.confidence != "high" for f in by_pkg["requests"])
        # pyyaml: imported as `yaml` -> untouched, still high confidence, no reachability tag
        assert all((json.loads(f.metadata_json) or {}).get("reachability") is None for f in by_pkg["pyyaml"])
        assert any(f.confidence == "high" for f in by_pkg["pyyaml"])


def test_checkov_iac_misconfig(cia_home, make_zip, run_pipeline_for):
    """End-to-end IaC misconfiguration scan via checkov (skipped unless the tool is installed)."""
    import shutil

    if not shutil.which("checkov"):
        pytest.skip("checkov is not installed on PATH")
    cia_home.tools.enabled = True
    for t in ("gitleaks", "semgrep", "trivy", "osv_scanner", "syft"):
        setattr(cia_home.tools, t, False)
    cia_home.tools.checkov = True
    z = make_zip({
        "infra/Dockerfile": "FROM ubuntu:latest\nRUN apt-get update\nCMD [\"/run.sh\"]\n",
        "infra/main.tf": 'resource "aws_s3_bucket" "b" {\n  bucket = "x"\n  acl    = "public-read"\n}\n',
    }, "iac.zip")
    run_id = run_pipeline_for(z, phases=PHASES)
    with session_scope(cia_home.database_path) as s:
        tr = {t.tool: t.status for t in s.execute(select(ToolRun).where(ToolRun.run_id == run_id)).scalars()}
        assert tr.get("checkov") == "ok", tr
        mis = list(s.execute(
            select(SecurityFinding).where(SecurityFinding.run_id == run_id, SecurityFinding.scanner == "checkov")
        ).scalars())
        assert mis, "checkov produced no misconfiguration findings"
        assert all(f.finding_class == "misconfiguration" for f in mis)
        assert any((f.rule_id or "").startswith("CHECKOV-CKV_") for f in mis)


def test_sbom_cyclonedx(run, tmp_path):
    settings, run_id = run
    with session_scope(settings.database_path) as s:
        web = s.execute(select(Project).where(Project.run_id == run_id, Project.root_path == "portfolio/web")).scalar_one()
        bom = build_cyclonedx(s, run_id, web.id)
        files = write_sboms(s, run_id, tmp_path / "sbom")
    assert bom["bomFormat"] == "CycloneDX" and bom["specVersion"] == "1.5" and bom["serialNumber"].startswith("urn:uuid:")
    comps = {c["bom-ref"]: c for c in bom["components"]}
    lodash = comps["pkg:npm/lodash@4.17.15"]
    assert lodash["version"] == "4.17.15" and lodash["licenses"] == [{"license": {"id": "MIT"}}] and lodash["scope"] == "required"
    assert any(c["name"] == "jest" and c["scope"] == "excluded" for c in comps.values())
    refs = set(comps) | {bom["metadata"]["component"]["bom-ref"]}
    for dep in bom["dependencies"]:
        assert dep["ref"] in refs
        assert set(dep["dependsOn"]) <= refs
    root = next(d for d in bom["dependencies"] if d["ref"] == bom["metadata"]["component"]["bom-ref"])
    assert "pkg:npm/lodash@4.17.15" in root["dependsOn"]
    es = next(d for d in bom["dependencies"] if d["ref"] == "pkg:npm/event-stream@3.3.6")
    assert "pkg:npm/flatmap-stream@0.1.1" in es["dependsOn"]
    assert all(not c.get("purl", "").startswith("pkg:framework") for c in comps.values())
    names = sorted(p.name for p in files)
    assert "portfolio.cdx.json" in names and len(files) >= 4
    port = json.loads((tmp_path / "sbom" / "portfolio.cdx.json").read_text(encoding="utf-8"))
    port_refs = {c["bom-ref"] for c in port["components"]} | {port["metadata"]["component"]["bom-ref"]}
    for dep in port["dependencies"]:
        assert dep["ref"] in port_refs and set(dep["dependsOn"]) <= port_refs


def test_with_static_analysis_content_findings_dedupe(cia_home, make_zip, run_pipeline_for):
    """With the static phase, content findings come from the worker scan (scanner 'cia'); the file-name rule for
    private keys is suppressed when key material was confirmed by content. Tolerates other modules being unavailable."""
    z = make_zip(portfolio(), "p2.zip")
    run_id = run_pipeline_for(z, phases=["validation", "extraction", "inventory", "discovery", "static_analysis", "dependencies", "security_scan"])
    with session_scope(cia_home.database_path) as s:
        key_file = s.execute(select(FileRecord).where(FileRecord.run_id == run_id, FileRecord.filename == "id_rsa")).scalar_one()
        sec = s.execute(select(SecurityFinding).where(SecurityFinding.run_id == run_id)).scalars().all()
        content = [f for f in sec if f.scanner == "cia" and f.file_id == key_file.id and f.rule_id == "CIA-SEC-SECRET-PRIVATE-KEY"]
        name_rule = [f for f in sec if f.rule_id == "CIA-SEC-FILE-PRIVATE-KEY"]
        if key_file.analysis_status in ("analyzed", "partial"):
            assert content and content[0].verification_status == "confirmed_issue"
            assert not name_rule
            env_secret = [f for f in sec if f.scanner == "cia" and f.path == "portfolio/web/.env"]
            assert env_secret and all("Zr2Xk9Lm" not in (f.evidence or "") for f in env_secret)
        else:
            pytest.skip(f"static analysis did not analyse files in this environment ({key_file.analysis_status}: {key_file.error})")
