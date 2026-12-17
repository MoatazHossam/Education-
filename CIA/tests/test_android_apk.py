"""APK inventory without decompiling (cia.android). Every APK, manifest and certificate here is synthetic, built by the test."""

from __future__ import annotations

import json
import struct
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import select

from cia.android.apk import (
    certificate_facts,
    inspect_apk,
    manifest_facts,
    pkcs7_certificates,
    security_findings,
    signing_block,
)
from cia.android.axml import AxmlError, parse_axml
from cia.core.config import CIASettings
from cia.database.models import SecurityFinding
from cia.database.session import session_scope

GH_TOKEN = "ghp" + "_" + "a1B2c3D4e5F6g7H8i9J0" + "k1L2m3N4o5P6q7R8"  # synthetic, joined at runtime
ANDROID_IDS = {"name": 0x01010003, "permission": 0x01010006, "exported": 0x01010010, "debuggable": 0x0101000F, "versionCode": 0x0101021B,
               "versionName": 0x0101021C, "minSdkVersion": 0x0101020C, "targetSdkVersion": 0x01010270, "allowBackup": 0x01010280,
               "usesCleartextTraffic": 0x010104EC}
NO = 0xFFFFFFFF


# ------------------------------------------------------------------------------------------ AXML encoder (test support)


def axml(root: tuple, blank_android_names: bool = False) -> bytes:
    """Encode (tag, {attr: value}, [children]) as Android binary XML. str -> string, bool -> boolean, int -> decimal."""
    names: list[str] = []

    def walk(node):
        tag, attrs, kids = node
        for a in attrs:
            if a in ANDROID_IDS and a not in names:
                names.append(a)
        for k in kids:
            walk(k)
    walk(root)
    strings = ["" if blank_android_names else n for n in names]  # resource-mapped attribute names first
    index: dict[str, int] = {n: i for i, n in enumerate(names)}

    def sid(s: str) -> int:
        if s in index and s in ANDROID_IDS:
            return index[s]
        if s not in strings[len(names):]:
            strings.append(s)
        return len(names) + strings[len(names):].index(s)

    body = b""

    def element(node):
        nonlocal body
        tag, attrs, kids = node
        attr_bytes = b""
        for a, v in attrs.items():
            name_idx = sid(a)
            if isinstance(v, bool):
                raw, dtype, data = NO, 0x12, 0xFFFFFFFF if v else 0
            elif isinstance(v, int):
                raw, dtype, data = NO, 0x10, v
            else:
                raw = sid(v)
                dtype, data = 0x03, raw
            attr_bytes += struct.pack("<IIIHBBI", NO, name_idx, raw, 8, 0, dtype, data)
        tag_idx = sid(tag)
        ext = struct.pack("<IIHHHHHH", NO, tag_idx, 20, 20, len(attrs), 0, 0, 0)
        body += struct.pack("<HHIII", 0x0102, 16, 16 + len(ext) + len(attr_bytes), 1, NO) + ext + attr_bytes
        for k in kids:
            element(k)
        body += struct.pack("<HHIIIII", 0x0103, 16, 24, 1, NO, NO, tag_idx)
    element(root)
    data = b""
    offsets = []
    for s in strings:
        offsets.append(len(data))
        data += struct.pack("<H", len(s)) + s.encode("utf-16-le") + b"\x00\x00"
    data += b"\x00" * (-len(data) % 4)
    pool_header = struct.pack("<HHIIIIII", 0x0001, 28, 28 + 4 * len(strings) + len(data), len(strings), 0, 0, 28 + 4 * len(strings), 0)
    pool = pool_header + b"".join(struct.pack("<I", o) for o in offsets) + data
    resmap = struct.pack("<HHI", 0x0180, 8, 8 + 4 * len(names)) + b"".join(struct.pack("<I", ANDROID_IDS[n]) for n in names)
    chunks = pool + resmap + body
    return struct.pack("<HHI", 0x0003, 8, 8 + len(chunks)) + chunks


# ------------------------------------------------------------------------------------------ DER / PKCS#7 (test support)


def der(tag: int, content: bytes) -> bytes:
    n = len(content)
    length = bytes([n]) if n < 0x80 else bytes([0x80 | ((n.bit_length() + 7) // 8)]) + n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([tag]) + length + content


def seq(*p: bytes) -> bytes:
    return der(0x30, b"".join(p))


def oid(h: str) -> bytes:
    return der(0x06, bytes.fromhex(h))


def name(cn: str, o: str = "Android", c: str = "US") -> bytes:
    return seq(der(0x31, seq(oid("550406"), der(0x13, c.encode()))), der(0x31, seq(oid("55040a"), der(0x0C, o.encode()))),
               der(0x31, seq(oid("550403"), der(0x0C, cn.encode()))))


def certificate(cn: str) -> bytes:
    tbs = seq(der(0xA0, der(0x02, b"\x02")), der(0x02, b"\x01"), seq(oid("2a864886f70d01010b")), name(cn),
              seq(der(0x17, b"200101000000Z"), der(0x17, b"491231235959Z")), name(cn), seq(seq(oid("2a864886f70d010101")), der(0x03, b"\x00\x01")))
    return seq(tbs, seq(oid("2a864886f70d01010b")), der(0x03, b"\x00\x02"))


def pkcs7(cert: bytes) -> bytes:
    signed = seq(der(0x02, b"\x01"), der(0x31, b""), seq(oid("2a864886f70d010701")), der(0xA0, cert), der(0x31, b""))
    return seq(oid("2a864886f70d010702"), der(0xA0, signed))


MANIFEST = ("manifest", {"package": "com.ciax.gov.fees", "versionCode": 42, "versionName": "2.1.0"}, [
    ("uses-sdk", {"minSdkVersion": 21, "targetSdkVersion": 26}, []),
    ("uses-permission", {"name": "android.permission.INTERNET"}, []),
    ("uses-permission", {"name": "android.permission.CAMERA"}, []),
    ("uses-permission", {"name": "android.permission.READ_SMS"}, []),
    ("application", {"name": ".FeesApp", "debuggable": True, "usesCleartextTraffic": True}, [
        ("activity", {"name": ".MainActivity"}, [
            ("intent-filter", {}, [("action", {"name": "android.intent.action.MAIN"}, []),
                                   ("category", {"name": "android.intent.category.LAUNCHER"}, [])])]),
        ("activity", {"name": ".DeepLinkActivity"}, [("intent-filter", {}, [("action", {"name": "android.intent.action.VIEW"}, [])])]),
        ("service", {"name": ".SyncService", "exported": True}, []),
        ("service", {"name": ".PrivateService", "exported": False}, []),
        ("receiver", {"name": ".SmsReceiver", "exported": True, "permission": "android.permission.BROADCAST_SMS"}, []),
        ("provider", {"name": ".FeesProvider"}, []),
    ]),
])


def make_apk(path: Path, manifest: bytes | None = None, *, cert_cn: str | None = "Android Debug", extra: dict[str, bytes] | None = None) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        if manifest is not None:
            z.writestr("AndroidManifest.xml", manifest)
        z.writestr("classes.dex", b"dex\n035\x00" + b"\x00" * 64)
        z.writestr("classes2.dex", b"dex\n035\x00" + b"\x00" * 32)
        z.writestr("lib/arm64-v8a/libflutter.so", b"\x7fELF")
        z.writestr("lib/arm64-v8a/libapp.so", b"\x7fELF")
        z.writestr("lib/armeabi-v7a/libflutter.so", b"\x7fELF")
        z.writestr("res/layout/main.xml", b"\x03\x00\x08\x00binary")
        if cert_cn:
            z.writestr("META-INF/CERT.RSA", pkcs7(certificate(cert_cn)))
        for k, v in (extra or {}).items():
            z.writestr(k, v)
    return path


# ------------------------------------------------------------------------------------------ tests


def test_manifest_facts_from_binary_xml():
    m = manifest_facts(axml(MANIFEST))
    assert (m["package"], m["version_code"], m["version_name"], m["min_sdk"], m["target_sdk"]) == ("com.ciax.gov.fees", "42", "2.1.0", 21, 26)
    assert m["permissions"] == ["android.permission.CAMERA", "android.permission.INTERNET", "android.permission.READ_SMS"]
    assert m["dangerous_permissions"] == ["android.permission.CAMERA", "android.permission.READ_SMS"]
    assert m["application"]["debuggable"] == "true" and m["application"]["usesCleartextTraffic"] == "true" and m["application"]["allowBackup"] is None
    comps = {c["name"]: c for c in m["components"]}
    assert comps["com.ciax.gov.fees.MainActivity"]["launcher"] and comps["com.ciax.gov.fees.MainActivity"]["exported"]
    assert comps["com.ciax.gov.fees.DeepLinkActivity"]["exported"] and comps["com.ciax.gov.fees.DeepLinkActivity"]["exported_attr"] is None
    assert comps["com.ciax.gov.fees.SyncService"]["exported"] and not comps["com.ciax.gov.fees.PrivateService"]["exported"]
    assert comps["com.ciax.gov.fees.SmsReceiver"]["permission"] == "android.permission.BROADCAST_SMS"
    assert not comps["com.ciax.gov.fees.FeesProvider"]["exported"]  # providers are not exported by default from API 17


def test_shrunk_manifest_uses_attribute_resource_ids():
    m = manifest_facts(axml(MANIFEST, blank_android_names=True))
    assert m["package"] == "com.ciax.gov.fees" and m["target_sdk"] == 26 and m["application"]["debuggable"] == "true"
    assert "android.permission.CAMERA" in m["permissions"]


def test_invalid_manifests_raise_axml_error():
    for bad in (b"", b"<?xml version='1.0'?><manifest/>", axml(MANIFEST)[:60], b"\x03\x00\x08\x00\xff\xff\xff\x7f" + b"\x00" * 40):
        with pytest.raises(AxmlError):
            parse_axml(bad)


def test_certificates_from_v1_signature_and_v2_signing_block(tmp_path):
    cert = certificate("Android Debug")
    facts = certificate_facts(pkcs7_certificates(pkcs7(cert))[0])
    assert facts["subject"] == "C=US, O=Android, CN=Android Debug" and facts["self_signed"]
    assert (facts["valid_from"], facts["valid_to"]) == ("2020-01-01", "2049-12-31") and len(facts["sha256"]) == 64

    def lp(b: bytes) -> bytes:
        return struct.pack("<I", len(b)) + b
    signed_data = lp(b"") + lp(lp(cert)) + lp(b"")
    value = lp(lp(lp(signed_data) + lp(b"") + lp(b"")))
    pairs = struct.pack("<QI", 4 + len(value), 0x7109871A) + value
    size = len(pairs) + 24
    block = struct.pack("<Q", size) + pairs + struct.pack("<Q", size) + b"APK Sig Block 42"
    f = tmp_path / "signed.bin"
    f.write_bytes(b"LOCALFILES" + block + b"CENTRALDIR")
    out = signing_block(f, len(b"LOCALFILES") + len(block))
    assert out["schemes"] == ["v2"] and certificate_facts(out["certificate"])["sha256"] == facts["sha256"]
    assert signing_block(f, 30) == {"schemes": [], "certificate": None}  # no block at that offset


def test_inspect_apk_and_findings(tmp_path):
    config = json.dumps({"api": "https://api.ciax.invalid", "github_token": GH_TOKEN}).encode()
    apk = make_apk(tmp_path / "fees.apk", axml(MANIFEST), extra={"assets/config.json": config, "assets/flutter_assets/AssetManifest.json": b"{}"})
    facts = inspect_apk(apk, "mobile/fees.apk", CIASettings())
    assert facts["errors"] == []
    assert facts["dex"] == {"files": 2, "bytes": facts["dex"]["bytes"]} and facts["dex"]["bytes"] > 0
    assert facts["native_libs"] == {"arm64-v8a": ["libapp.so", "libflutter.so"], "armeabi-v7a": ["libflutter.so"]}
    assert facts["frameworks"] == ["Flutter"] and facts["signing"]["schemes"] == ["v1"]
    assert facts["signing"]["certificates"][0]["subject"].endswith("CN=Android Debug")
    rules = [f["rule_id"] for f in security_findings(facts)]
    assert {"CIA-APK-DEBUGGABLE", "CIA-APK-DEBUG-CERT", "CIA-APK-CLEARTEXT", "CIA-APK-BACKUP", "CIA-APK-OLD-TARGET-SDK"} <= set(rules)
    exported = [f for f in security_findings(facts) if f["rule_id"] == "CIA-APK-EXPORTED"]
    assert sorted(f["evidence"].split(": ")[1] for f in exported) == ["activity com.ciax.gov.fees.DeepLinkActivity", "service com.ciax.gov.fees.SyncService"]
    secrets = [f for f in security_findings(facts) if f["finding_class"] == "secret"]
    assert secrets and secrets[0]["path"] == "mobile/fees.apk!/assets/config.json"
    assert GH_TOKEN not in json.dumps(security_findings(facts), default=str)  # evidence is masked
    assert "secrets" not in __import__("cia.android.apk", fromlist=["summary_facts"]).summary_facts(facts)


def test_unreadable_inputs_never_raise(tmp_path):
    not_zip = tmp_path / "broken.apk"
    not_zip.write_bytes(b"not a zip")
    assert "not a readable ZIP/APK" in inspect_apk(not_zip, "broken.apk", CIASettings())["errors"][0]
    no_manifest = make_apk(tmp_path / "nomanifest.apk", None, cert_cn=None)
    f = inspect_apk(no_manifest, "nomanifest.apk", CIASettings())
    assert f["manifest"] is None and "no AndroidManifest.xml" in f["errors"][0] and f["signing"]["schemes"] == []
    garbled = make_apk(tmp_path / "garbled.apk", b"\x03\x00\x08\x00garbage-garbage")
    f = inspect_apk(garbled, "garbled.apk", CIASettings())
    assert f["manifest"] is None and "AndroidManifest.xml not readable" in f["errors"][0]
    assert security_findings(f) == [f2 for f2 in security_findings(f) if f2["rule_id"] == "CIA-APK-DEBUG-CERT"]


def test_pipeline_reports_android_packages(cia_home, run_pipeline_for, tmp_path):
    src = tmp_path / "src" / "mobile"
    src.mkdir(parents=True)
    make_apk(src / "fees.apk", axml(MANIFEST), extra={"assets/config.json": json.dumps({"token": GH_TOKEN}).encode()})
    (src / "README.md").write_text("# Mobile apps\n", encoding="utf-8")
    z = tmp_path / "in" / "mobile.zip"
    z.parent.mkdir()
    with zipfile.ZipFile(z, "w") as f:
        for p in sorted((tmp_path / "src").rglob("*")):
            if p.is_file():
                f.write(p, "portfolio/" + p.relative_to(tmp_path / "src").as_posix())
    run_id = run_pipeline_for(z, phases=["validation", "extraction", "inventory", "discovery", "security_scan"])
    with session_scope(cia_home.database_path) as s:
        rows = s.execute(select(SecurityFinding).where(SecurityFinding.run_id == run_id, SecurityFinding.scanner == "cia-apk")).scalars().all()
        rules = {r.rule_id for r in rows}
        assert {"CIA-APK-DEBUGGABLE", "CIA-APK-DEBUG-CERT", "CIA-APK-EXPORTED"} <= rules
        assert any(r.finding_class == "secret" and r.path.endswith("fees.apk!/assets/config.json") for r in rows)
        assert all(GH_TOKEN not in (r.evidence or "") for r in rows)
    facts = json.loads((Path(cia_home.workspace_dir) / run_id / "outputs" / "android_apks.json").read_text(encoding="utf-8"))
    assert facts["inspected"] == 1 and facts["apks"][0]["manifest"]["package"] == "com.ciax.gov.fees"
    # re-running the phase replaces the APK findings instead of duplicating them
    run_count = len(rows)
    from cia.services.pipeline import run_pipeline

    run_pipeline(cia_home, run_id, only_phases=["security_scan"])
    with session_scope(cia_home.database_path) as s:
        assert len(s.execute(select(SecurityFinding).where(SecurityFinding.run_id == run_id, SecurityFinding.scanner == "cia-apk")).scalars().all()) == run_count

    from cia.reporting.context import build_context
    from cia.reporting.generate import generate_reports

    with session_scope(cia_home.database_path) as s:
        ctx = build_context(s, run_id, cia_home)
    assert ctx.android["title"] == "Android packages (APK)"
    tables = {t["title"]: t for t in ctx.android["tables"]}
    assert tables["Packages"]["rows"][0][1] == "com.ciax.gov.fees"
    assert ["com.ciax.gov.fees", "android.permission.CAMERA", "yes"] in tables["Permissions"]["rows"]
    written = dict(generate_reports(cia_home, run_id, formats=["xlsx", "html", "json", "docx"]))
    from openpyxl import load_workbook

    assert any(n.startswith("Android") for n in load_workbook(str(written["xlsx"]), read_only=True).sheetnames)
    assert '["android","Android packages"]' in written["html"].read_text(encoding="utf-8")
    assert json.loads(written["json"].read_text(encoding="utf-8"))["android"]["kpis"][0] == {"label": "APKs", "value": 1}
    from docx import Document

    assert any(p.text == "Android packages (APK)" for p in Document(str(written["docx"])).paragraphs)
