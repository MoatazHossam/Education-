"""Label translation coverage (MD-LBL-002 always on, MD-LBL-003 opt-in via d365.required_label_languages)."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from sqlalchemy import select

from cia.d365.labels import LabelFile, evaluate_label_coverage, language_matches, parse_label_entries, split_label_filename
from cia.d365.rules import DiagSink
from cia.d365.sample import write_synthetic_d365_repo
from cia.database.models_d365 import D365Diagnostic
from cia.database.session import session_scope

PHASES = ["validation", "extraction", "inventory", "discovery", "d365"]
LABEL_RULES = ("MD-LBL-002", "MD-LBL-003")


# ---------------------------------------------------------------- parsing
def test_parse_label_entries_handles_comments_empty_text_and_bom():
    text = "\ufeffCustomer=Customer\n ;comment about Customer\n;top-level comment\nVendor=\nAmount = Amount \n\nno equals sign\n"
    entries = parse_label_entries(text)
    assert entries == {"Customer": "Customer", "Vendor": "", "Amount": "Amount"}


def test_split_label_filename_and_language_matching():
    assert split_label_filename("CIAXLabels.en-US.label.txt") == ("CIAXLabels", "en-US")
    assert split_label_filename("Gov.Finance.ar.label.txt") == ("Gov.Finance", "ar")
    assert split_label_filename("NoLanguage.label.txt") is None
    assert split_label_filename("readme.txt") is None
    assert language_matches("ar", "ar") and language_matches("ar-EG", "ar") and language_matches("AR-eg", "ar")
    assert language_matches("ar-EG", "ar-EG") and not language_matches("ar-SA", "ar-EG") and not language_matches("ar", "ar-EG")
    assert not language_matches("en-US", "ar")


# ---------------------------------------------------------------- rule evaluation
def _lf(lang: str, entries: dict[str, str], base: str = "GovLabels", model: str = "GovModel") -> LabelFile:
    return LabelFile(path=f"Metadata/GovPkg/{model}/AxLabelFile/LabelResources/{lang}/{base}.{lang}.label.txt", package="GovPkg",
                     model=model, project_id=1, label_file=base, language=lang, entries=entries)


def test_missing_and_empty_translations_reported_once_per_language():
    en = _lf("en-US", {"Budget": "Budget", "Encumbrance": "Encumbrance", "Approve": "Approve", "Reject": "Reject"})
    ar = _lf("ar", {"Budget": "الموازنة", "Approve": "", "Extra": "إضافي"})
    sink = DiagSink("RUN-T")
    per_file = evaluate_label_coverage([en, ar], sink)
    rows = sink.rows
    assert [r["rule_id"] for r in rows] == ["MD-LBL-002", "MD-LBL-002"]
    ar_row = next(r for r in rows if r["path"] == ar.path)
    meta = json.loads(ar_row["metadata_json"])
    assert meta["missing_count"] == 3 and meta["empty_text_count"] == 1  # Encumbrance, Reject missing; Approve empty
    assert set(meta["missing_sample"]) == {"Approve", "Encumbrance", "Reject"}
    assert ar_row["classification"] == "confirmed_metadata_issue" and ar_row["source"] == "cia_static"
    assert ar_row["artifact_name"] == "GovLabels (ar)" and "Approve" in ar_row["evidence"]
    en_row = next(r for r in rows if r["path"] == en.path)
    assert json.loads(en_row["metadata_json"])["missing_sample"] == ["Extra"]  # gaps are reported in both directions
    assert per_file[ar.path]["missing_translations"] == 3 and per_file[en.path]["missing_translations"] == 1


def test_single_language_label_files_produce_nothing_by_default():
    sink = DiagSink("RUN-T")
    per_file = evaluate_label_coverage([_lf("en-US", {"A": "A", "B": ""})], sink)
    assert sink.rows == []
    assert per_file[next(iter(per_file))]["missing_translations"] is None


def test_required_language_is_opt_in():
    files = [_lf("en-US", {"A": "A", "B": "B"}), _lf("en-US", {"C": "C"}, base="OtherLabels"),
             _lf("ar-EG", {"C": "ج"}, base="OtherLabels")]
    sink = DiagSink("RUN-T")
    evaluate_label_coverage(files, sink, required_languages=["ar"])
    lbl3 = [r for r in sink.rows if r["rule_id"] == "MD-LBL-003"]
    assert len(lbl3) == 1 and lbl3[0]["artifact_name"] == "GovLabels"  # OtherLabels has ar-EG, which satisfies "ar"
    assert json.loads(lbl3[0]["metadata_json"])["label_count"] == 2
    sink2 = DiagSink("RUN-T")
    evaluate_label_coverage(files, sink2, required_languages=["ar-SA"])
    assert sorted(r["artifact_name"] for r in sink2.rows if r["rule_id"] == "MD-LBL-003") == ["GovLabels", "OtherLabels"]


# ---------------------------------------------------------------- through the pipeline
def _repo_zip(tmp_path: Path, extra: dict[str, str] | None = None) -> Path:
    root = write_synthetic_d365_repo(tmp_path / "d365repo")
    z = tmp_path / "in.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(root.rglob("*")):
            if p.is_file():
                zf.write(p, "portfolio/d365/" + p.relative_to(root).as_posix())
        for name, data in (extra or {}).items():
            zf.writestr(name, data)
    return z


def _en_label_path(tmp_path: Path) -> str:
    root = tmp_path / "d365repo"
    en = next(root.rglob("*.en-US.label.txt"))
    return "portfolio/d365/" + en.relative_to(root).as_posix()


def _label_diags(settings, run_id):
    with session_scope(settings.database_path) as s:
        return s.execute(select(D365Diagnostic).where(D365Diagnostic.run_id == run_id, D365Diagnostic.rule_id.in_(LABEL_RULES))).scalars().all()


def test_default_settings_add_nothing_to_the_synthetic_repository(cia_home, run_pipeline_for, tmp_path):
    run_id = run_pipeline_for(_repo_zip(tmp_path), phases=PHASES)
    assert _label_diags(cia_home, run_id) == []  # English-only label file, no required languages configured


def test_partial_arabic_label_file_is_reported_with_evidence(cia_home, run_pipeline_for, tmp_path):
    zpath = _repo_zip(tmp_path)  # writes the repo so the English label path is known
    en_path = _en_label_path(tmp_path)
    ar_path = en_path.replace("/en-US/", "/ar/").replace(".en-US.label.txt", ".ar.label.txt")
    with zipfile.ZipFile(zpath, "a") as zf:
        zf.writestr(ar_path, "CustomerRating=تقييم العميل\nRatingLevel=مستوى التقييم\nLoyaltyId=\n")
    run_id = run_pipeline_for(zpath, phases=PHASES)
    rows = _label_diags(cia_home, run_id)
    assert len(rows) == 1
    row = rows[0]
    assert row.rule_id == "MD-LBL-002" and row.path == ar_path and row.artifact_type == "AxLabelFile"
    meta = json.loads(row.metadata_json)
    assert meta["language"] == "ar" and meta["empty_text_count"] == 1
    assert meta["missing_count"] == meta["reference_count"] - 2  # only two labels have Arabic text
    summary = json.loads((Path(cia_home.workspace_dir) / run_id / "outputs" / "d365_summary.json").read_text(encoding="utf-8"))
    by_path = {x["path"]: x for x in summary["labels"]}
    assert by_path[ar_path]["missing_translations"] == meta["missing_count"] and by_path[en_path]["missing_translations"] == 0


def test_required_arabic_reports_label_files_without_any_arabic(cia_home, run_pipeline_for, tmp_path):
    cia_home.d365.required_label_languages = ["ar"]
    run_id = run_pipeline_for(_repo_zip(tmp_path), phases=PHASES)
    rows = _label_diags(cia_home, run_id)
    assert [r.rule_id for r in rows] == ["MD-LBL-003"]
    assert rows[0].path == _en_label_path(tmp_path) and "'ar'" in rows[0].message
