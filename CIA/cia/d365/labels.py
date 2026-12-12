"""Label translation coverage for D365 F&O label files (``<LabelFileId>.<language>.label.txt``).

Two checks, both deterministic facts about the label files in the archive (classification
``confirmed_metadata_issue``):

* MD-LBL-002 (always on): a label file exists in several languages and some label IDs are missing, or have empty
  text, in one of them compared with the others. It only fires when the archive itself contains at least two
  languages of the same label file, so single-language (for example English-only) solutions get no findings.
* MD-LBL-003 (opt-in): ``d365.required_label_languages`` lists languages every label file must provide (e.g. ``["ar"]``).
  Empty by default, so nothing is reported unless an organisation asks for it.

Only label files are compared. Whether the translation text is correct, and whether metadata references labels
that do not exist, are out of scope here.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from cia.d365.rules import DiagSink

MAX_SAMPLE_IDS = 10


@dataclass
class LabelFile:
    path: str
    package: str | None
    model: str | None
    project_id: int | None
    label_file: str  # e.g. "CIAXLabels" from "CIAXLabels.en-US.label.txt"
    language: str  # as written in the file name, e.g. "en-US", "ar"
    entries: dict[str, str] = field(default_factory=dict)  # label ID -> text


def parse_label_entries(text: str) -> dict[str, str]:
    """Label ID -> text. Comment lines (``;...``, or indented ``;...`` after a label) are ignored."""
    out: dict[str, str] = {}
    for line in text.lstrip("\ufeff").splitlines():
        if not line.strip() or line.startswith((" ", "\t")):
            continue  # blank, or a comment/continuation belonging to the previous label
        s = line.strip()
        if s.startswith(";") or "=" not in s:
            continue
        label_id, _, value = s.partition("=")
        label_id = label_id.strip()
        if label_id:
            out[label_id] = value.strip()
    return out


def split_label_filename(filename: str) -> tuple[str, str] | None:
    """("CIAXLabels", "en-US") for "CIAXLabels.en-US.label.txt"; None when the name has no language part."""
    if not filename.lower().endswith(".label.txt"):
        return None
    stem = filename[: -len(".label.txt")]
    if "." not in stem:
        return None
    base, lang = stem.rsplit(".", 1)
    if not base or not lang:
        return None
    return base, lang


def language_matches(language: str, required: str) -> bool:
    """A required "ar" accepts any Arabic variant (ar, ar-EG, ar-SA); a required "ar-EG" accepts only ar-EG."""
    lang, req = language.lower(), required.strip().lower()
    if not req:
        return False
    if "-" in req:
        return lang == req
    return lang == req or lang.split("-")[0] == req


def evaluate_label_coverage(files: list[LabelFile], sink: DiagSink, required_languages: list[str] | None = None) -> dict[str, dict[str, Any]]:
    """Record MD-LBL-002/003 diagnostics. Returns {path: {"missing_translations": n | None}} for the report table."""
    required = [r for r in (required_languages or []) if r and r.strip()]
    groups: dict[tuple[str | None, str | None, str], list[LabelFile]] = defaultdict(list)
    for f in files:
        groups[(f.package, f.model, f.label_file)].append(f)
    per_file: dict[str, dict[str, Any]] = {}
    for (package, model, label_file), members in sorted(groups.items(), key=lambda kv: tuple(str(x) for x in kv[0])):
        members = sorted(members, key=lambda m: (m.language.lower(), m.path))
        reference = {lid for m in members for lid, txt in m.entries.items() if txt}
        multilingual = len({m.language.lower() for m in members}) >= 2
        for m in members:
            if not multilingual:
                per_file[m.path] = {"missing_translations": None, "reference_labels": len(reference)}
                continue
            translated = {lid for lid, txt in m.entries.items() if txt}
            missing = sorted(reference - translated)
            per_file[m.path] = {"missing_translations": len(missing), "reference_labels": len(reference)}
            if missing:
                empty = sorted(lid for lid in missing if lid in m.entries)
                others = ", ".join(sorted({o.language for o in members if o is not m}))
                sample = missing[:MAX_SAMPLE_IDS]
                sink.add(
                    None,
                    "MD-LBL-002",
                    f"label file '{label_file}' ({m.language}): {len(missing)} of {len(reference)} labels are missing or empty "
                    f"compared with {others}",
                    evidence="missing IDs: " + ", ".join(sample) + (" ..." if len(missing) > len(sample) else ""),
                    artifact_type="AxLabelFile",
                    artifact_name=f"{label_file} ({m.language})",
                    package=package,
                    model=model,
                    path=m.path,
                    project_id=m.project_id,
                    meta={"language": m.language, "missing_count": len(missing), "empty_text_count": len(empty),
                          "reference_count": len(reference), "missing_sample": sample, "compared_with": others},
                )
        present = sorted({m.language for m in members})
        for req in required:
            if any(language_matches(lang, req) for lang in present):
                continue
            first = members[0]
            sink.add(
                None,
                "MD-LBL-003",
                f"label file '{label_file}' has no '{req}' translation (languages present: {', '.join(present)}; "
                f"{len(reference)} labels)",
                artifact_type="AxLabelFile",
                artifact_name=label_file,
                package=package,
                model=model,
                path=first.path,
                project_id=first.project_id,
                meta={"required_language": req, "languages_present": present, "label_count": len(reference)},
            )
    return per_file
