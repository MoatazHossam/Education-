"""Data-driven Segregation of Duties: loaders + role/user conflict evaluation. See cia/d365/sod.py."""

from __future__ import annotations

import zipfile
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import select

from cia.d365.rules import DiagSink
from cia.d365.sample import write_synthetic_d365_repo
from cia.d365.sod import (
    evaluate_sod,
    load_sod_rules,
    load_user_role_assignments,
)
from cia.database.models_d365 import D365Diagnostic
from cia.database.session import session_scope

PHASES = ["validation", "extraction", "inventory", "discovery", "d365"]

EXAMPLE_RULES = Path(__file__).resolve().parents[1] / "config" / "d365_sod_rules.example.yaml"
EXAMPLE_ASSIGN = Path(__file__).resolve().parents[1] / "config" / "d365_user_role_assignments.example.csv"


def _write(tmp_path: Path, name: str, text: str) -> Path:
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


def _role_elem(name: str):
    info = SimpleNamespace(name_line=1, etype="AxSecurityRole")
    return SimpleNamespace(etype="AxSecurityRole", name=name, path=f"AxSecurityRole/{name}.xml",
                           project_id=1, package="Custom", model="Custom", custom=True, info=info)


def _graph():
    """Vendor-clerk graph: a maintain duty, a pay duty, and roles that hold one, the other, or both."""
    duties = {
        "VendMaintainDuty": {"privileges": {"VendVendorMaintainPriv"}, "elems": []},
        "VendPayDuty": {"privileges": {"VendPaymentPriv"}, "elems": []},
    }
    privs = {
        "VendVendorMaintainPriv": {"permissions": [], "elem": _role_elem("VendVendorMaintainPriv")},
        "VendPaymentPriv": {"permissions": [], "elem": _role_elem("VendPaymentPriv")},
    }

    def role(name, duties_set):
        return {"duties": set(duties_set), "privileges": set(), "sub_roles": set(), "elems": [_role_elem(name)]}

    roles = {
        "APClerkBoth": role("APClerkBoth", {"VendMaintainDuty", "VendPayDuty"}),
        "APMaintainer": role("APMaintainer", {"VendMaintainDuty"}),
        "APPayer": role("APPayer", {"VendPayDuty"}),
    }
    return {"roles": roles, "duties": duties, "privileges": privs}


RULES_YAML = """
version: 1
rules:
  - id: SOD-VEND
    title: Vendor maintenance vs payment
    severity: high
    a: ["*VendMaintain*"]
    b: ["*VendPay*"]
"""


# ----------------------------------------------------------------- loaders
def test_load_sod_rules_valid_and_invalid(tmp_path):
    assert load_sod_rules("").status == "not_configured"
    rs = load_sod_rules(_write(tmp_path, "sod.yaml", RULES_YAML))
    assert rs.status == "loaded" and not rs.errors and len(rs.rules) == 1
    assert rs.rules[0].id == "SOD-VEND" and rs.rules[0].side_a == ["*VendMaintain*"]

    bad = load_sod_rules(_write(tmp_path, "bad.yaml", "version: 1\nrules:\n  - {id: X, a: []}\n"))
    assert bad.status == "failed" and any("'a' and 'b'" in e for e in bad.errors)


def test_example_rules_file_loads():
    rs = load_sod_rules(EXAMPLE_RULES)
    assert rs.status == "loaded" and not rs.errors and len(rs.rules) >= 3


def test_load_assignments_header_semicolons_and_comments(tmp_path):
    csv_text = "User,Role\n# a comment, with a comma\namina,APVendorClerk\namina,APPaymentApprover\nomar,APVendorClerk;APPaymentApprover\n"
    a = load_user_role_assignments(_write(tmp_path, "a.csv", csv_text))
    assert a.status == "loaded"
    assert a.by_user["amina"] == {"APVendorClerk", "APPaymentApprover"}
    assert a.by_user["omar"] == {"APVendorClerk", "APPaymentApprover"}
    assert "# a comment" not in " ".join(a.by_user)  # comment line ignored


def test_example_assignments_file_loads():
    a = load_user_role_assignments(EXAMPLE_ASSIGN)
    assert a.status == "loaded" and a.by_user.get("omar") == {"APPaymentApprover", "APVendorClerk"}


# ----------------------------------------------------------------- evaluation
def test_role_level_conflict(tmp_path):
    rs = load_sod_rules(_write(tmp_path, "sod.yaml", RULES_YAML))
    sink = DiagSink("RUN-X")
    summary = evaluate_sod(_graph(), rs, load_user_role_assignments(None), sink)
    role_hits = [r for r in sink.rows if r["rule_id"] == "SEC-D365-006"]
    assert summary["role_conflicts"] == 1
    assert len(role_hits) == 1 and role_hits[0]["artifact_name"] == "APClerkBoth"
    assert role_hits[0]["severity"] == "high"
    assert [r for r in sink.rows if r["rule_id"] == "SEC-D365-007"] == []  # no assignments -> no user findings


def test_user_level_conflict_across_two_roles(tmp_path):
    rs = load_sod_rules(_write(tmp_path, "sod.yaml", RULES_YAML))
    # omar holds the two single-sided roles; neither alone conflicts, together they do.
    assign = load_user_role_assignments(_write(tmp_path, "a.csv", "user,role\nomar,APMaintainer\nomar,APPayer\nsafe,APMaintainer\n"))
    sink = DiagSink("RUN-X")
    summary = evaluate_sod(_graph(), rs, assign, sink)
    user_hits = [r for r in sink.rows if r["rule_id"] == "SEC-D365-007"]
    assert summary["user_conflicts"] == 1
    assert len(user_hits) == 1 and user_hits[0]["artifact_name"] == "omar" and user_hits[0]["artifact_type"] == "User"
    # 'safe' (one side only) is not flagged
    assert "safe" not in {r["artifact_name"] for r in user_hits}


def test_no_rules_means_no_findings():
    sink = DiagSink("RUN-X")
    summary = evaluate_sod(_graph(), load_sod_rules(None), load_user_role_assignments(None), sink)
    assert summary == {"rules": 0, "assignment_users": 0, "role_conflicts": 0, "user_conflicts": 0, "users_with_unknown_roles": 0}
    assert sink.rows == []


def test_unknown_user_roles_are_counted_not_expanded(tmp_path):
    rs = load_sod_rules(_write(tmp_path, "sod.yaml", RULES_YAML))
    assign = load_user_role_assignments(_write(tmp_path, "a.csv", "user,role\nlila,SomeStandardRoleNotInArchive\n"))
    sink = DiagSink("RUN-X")
    summary = evaluate_sod(_graph(), rs, assign, sink)
    assert summary["users_with_unknown_roles"] == 1
    assert [r for r in sink.rows if r["rule_id"] == "SEC-D365-007"] == []


# ----------------------------------------------------------------- end-to-end (pipeline)
PIPELINE_RULES = """
version: 1
rules:
  - id: SOD-RATING
    title: Rating maintenance vs approval
    severity: high
    a: ["*RatingMaintain*", "*CustomerRatingMaintain*"]
    b: ["*RatingApprove*", "*RatingPost*"]
"""


def _repo_zip(tmp_path: Path) -> Path:
    root = write_synthetic_d365_repo(tmp_path / "d365repo")
    z = tmp_path / "in.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(root.rglob("*")):
            if p.is_file():
                zf.write(p, "portfolio/d365/" + p.relative_to(root).as_posix())
    return z


def test_pipeline_emits_sod_findings_from_configured_files(cia_home, run_pipeline_for, tmp_path):
    # The synthetic repo's CIAXRatingManager role holds both the maintain and the approve/post duties.
    cia_home.d365.sod_rules_file = str(_write(tmp_path, "sod.yaml", PIPELINE_RULES))
    cia_home.d365.user_role_assignments_file = str(_write(tmp_path, "assign.csv", "user,role\nmona,CIAXRatingManager\n"))
    run_id = run_pipeline_for(_repo_zip(tmp_path), phases=PHASES)
    with session_scope(cia_home.database_path) as s:
        diags = s.execute(select(D365Diagnostic).where(D365Diagnostic.run_id == run_id)).scalars().all()
    by_rule = {d.rule_id for d in diags}
    assert "SEC-D365-006" in by_rule, by_rule
    assert any(d.rule_id == "SEC-D365-006" and d.artifact_name == "CIAXRatingManager" for d in diags)
    # mona is assigned that conflicting role -> user-level finding too
    assert any(d.rule_id == "SEC-D365-007" and d.artifact_name == "mona" for d in diags)


def test_pipeline_without_sod_files_emits_no_rule_based_sod(cia_home, run_pipeline_for, tmp_path):
    run_id = run_pipeline_for(_repo_zip(tmp_path), phases=PHASES)
    with session_scope(cia_home.database_path) as s:
        codes = {d.rule_id for d in s.execute(select(D365Diagnostic).where(D365Diagnostic.run_id == run_id)).scalars()}
    assert "SEC-D365-006" not in codes and "SEC-D365-007" not in codes


# ----------------------------------------------------------------- CLI: cia check-sod
def test_check_sod_command(cia_home, tmp_path):
    from typer.testing import CliRunner

    from cia.cli import app

    runner = CliRunner()
    ok = runner.invoke(app, ["check-sod", str(EXAMPLE_RULES), "--assignments", str(EXAMPLE_ASSIGN)])
    assert ok.exit_code == 0 and "4 SoD rule(s) ready: all rules are valid" in ok.output and "Assignments: usable" in ok.output

    shown = runner.invoke(app, ["check-sod", str(EXAMPLE_RULES), "--show"])
    assert shown.exit_code == 0 and "a: *VendVendorMaintain*" in shown.output

    bad_rules = _write(tmp_path, "bad.yaml", "version: 1\nrules:\n  - {id: X, a: []}\n")
    bad = runner.invoke(app, ["check-sod", str(bad_rules)])
    assert bad.exit_code == 1 and "ERROR" in bad.output and "NO rule-based SoD will run" in bad.output

    bad_assign = runner.invoke(app, ["check-sod", str(EXAMPLE_RULES), "--assignments", str(_write(tmp_path, "a.csv", "nocols\n"))])
    assert bad_assign.exit_code == 1 and "will be skipped" in bad_assign.output

    none = runner.invoke(app, ["check-sod"])
    assert none.exit_code == 1  # nothing given and nothing configured


# ----------------------------------------------------------------- D365 report (DOCX) section
def _docx_text(docx_path) -> str:
    from docx import Document

    return "\n".join(p.text for p in Document(str(docx_path)).paragraphs)


def test_report_has_sod_section_when_configured(cia_home, run_pipeline_for, tmp_path):
    cia_home.d365.sod_rules_file = str(_write(tmp_path, "sod.yaml", PIPELINE_RULES))
    cia_home.d365.user_role_assignments_file = str(_write(tmp_path, "assign.csv", "user,role\nmona,CIAXRatingManager\n"))
    run_id = run_pipeline_for(_repo_zip(tmp_path), phases=PHASES)
    from cia.d365.report import generate_d365_reports

    with session_scope(cia_home.database_path) as s:
        docx_p, _x, _j = generate_d365_reports(s, run_id, tmp_path / "rep", cia_home)
    text = _docx_text(docx_p)
    assert "Segregation of Duties (data-driven)" in text
    assert "Role-level conflicts (SEC-D365-006): 1" in text
    assert "User-level conflicts (SEC-D365-007): 1" in text


def test_report_sod_section_notes_absence_when_not_configured(cia_home, run_pipeline_for, tmp_path):
    run_id = run_pipeline_for(_repo_zip(tmp_path), phases=PHASES)
    from cia.d365.report import generate_d365_reports

    with session_scope(cia_home.database_path) as s:
        docx_p, _x, _j = generate_d365_reports(s, run_id, tmp_path / "rep", cia_home)
    text = _docx_text(docx_p)
    assert "Segregation of Duties (data-driven)" in text
    assert "No business SoD matrix was supplied" in text
