"""Inventory of an Android package (APK) without decompiling or running anything.

What is read (all bounded, nothing is executed, the APK is never extracted to disk):

* ``AndroidManifest.xml`` (binary XML): package, version, SDK levels, requested and declared permissions,
  application flags (debuggable, allowBackup, usesCleartextTraffic, networkSecurityConfig) and the components
  (activities, services, receivers, providers) with their exported state;
* the file list: DEX files, native libraries per ABI, and markers of cross-platform frameworks;
* the signature: v1 (JAR) signature files, the v2/v3 APK Signing Block, and the signer certificate's subject,
  issuer, validity and SHA-256 fingerprint (read with a minimal DER reader);
* text files inside the APK (assets, raw resources, JSON/properties/JS bundles): scanned with CIA's secret rules.

DEX bytecode and compiled resources are not analysed: that would need decompilation.
"""

from __future__ import annotations

import hashlib
import re
import struct
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from cia.android.axml import AxmlError, parse_axml

MAX_MEMBERS = 200_000
MAX_TEXT_MEMBER_BYTES = 5 * 1024 * 1024
MAX_TEXT_TOTAL_BYTES = 64 * 1024 * 1024
MAX_TEXT_MEMBERS = 5_000
MAX_SIGNATURE_FILE_BYTES = 1024 * 1024
MAX_SIGNING_BLOCK_BYTES = 16 * 1024 * 1024
MAX_RATIO = 250
TEXT_SUFFIXES = {".json", ".xml", ".properties", ".txt", ".js", ".bundle", ".html", ".htm", ".yaml", ".yml", ".cfg", ".conf",
                 ".ini", ".env", ".config", ".plist", ".csv", ".graphql", ".toml"}
TEXT_LANGUAGE = {".js": "JavaScript", ".bundle": "JavaScript", ".json": "JSON", ".xml": "XML", ".properties": "Properties",
                 ".yaml": "YAML", ".yml": "YAML", ".html": "HTML", ".htm": "HTML", ".ini": "INI"}
COMPONENT_TAGS = {"activity", "activity-alias", "service", "receiver", "provider"}
APK_SIG_MAGIC = b"APK Sig Block 42"
SIG_BLOCK_IDS = {0x7109871A: "v2", 0xF05368C0: "v3", 0x1B93AD61: "v3.1"}
# Runtime ("dangerous") permissions of the Android platform: the user must grant them explicitly.
DANGEROUS_PERMISSIONS = {
    "READ_CALENDAR", "WRITE_CALENDAR", "CAMERA", "READ_CONTACTS", "WRITE_CONTACTS", "GET_ACCOUNTS", "ACCESS_FINE_LOCATION",
    "ACCESS_COARSE_LOCATION", "ACCESS_BACKGROUND_LOCATION", "ACCESS_MEDIA_LOCATION", "RECORD_AUDIO", "READ_PHONE_STATE",
    "READ_PHONE_NUMBERS", "CALL_PHONE", "ANSWER_PHONE_CALLS", "READ_CALL_LOG", "WRITE_CALL_LOG", "ADD_VOICEMAIL", "USE_SIP",
    "PROCESS_OUTGOING_CALLS", "BODY_SENSORS", "BODY_SENSORS_BACKGROUND", "ACTIVITY_RECOGNITION", "SEND_SMS", "RECEIVE_SMS",
    "READ_SMS", "RECEIVE_WAP_PUSH", "RECEIVE_MMS", "READ_EXTERNAL_STORAGE", "WRITE_EXTERNAL_STORAGE", "READ_MEDIA_IMAGES",
    "READ_MEDIA_VIDEO", "READ_MEDIA_AUDIO", "READ_MEDIA_VISUAL_USER_SELECTED", "POST_NOTIFICATIONS", "NEARBY_WIFI_DEVICES",
    "BLUETOOTH_SCAN", "BLUETOOTH_CONNECT", "BLUETOOTH_ADVERTISE", "UWB_RANGING",
}
# Cross-platform frameworks recognised from file names inside the APK.
FRAMEWORK_MARKERS = [
    ("Flutter", re.compile(r"^(lib/[^/]+/libflutter\.so|assets/flutter_assets/)")),
    ("React Native", re.compile(r"^(assets/index\.android\.bundle|lib/[^/]+/libreactnativejni\.so)$")),
    ("Xamarin / .NET MAUI", re.compile(r"^(assemblies/|lib/[^/]+/libmonodroid\.so$|lib/[^/]+/libmonosgen)")),
    ("Cordova / Ionic", re.compile(r"^assets/www/(cordova\.js|index\.html)$")),
    ("Capacitor", re.compile(r"^assets/capacitor\.config\.json$")),
    ("Unity", re.compile(r"^(lib/[^/]+/libunity\.so|assets/bin/Data/)")),
    ("Kotlin", re.compile(r"^(kotlin/|META-INF/[^/]+\.kotlin_module$)")),
]
# OIDs of the X.509 name attributes shown in reports
NAME_OIDS = {bytes.fromhex("550403"): "CN", bytes.fromhex("55040a"): "O", bytes.fromhex("55040b"): "OU", bytes.fromhex("550407"): "L",
             bytes.fromhex("550408"): "ST", bytes.fromhex("550406"): "C"}


# --------------------------------------------------------------------------------------------- DER (X.509, PKCS#7)


def _tlv(b: bytes, o: int) -> tuple[int, int, int]:
    """(tag, value start, value end) of the DER element at ``o``."""
    if o + 2 > len(b):
        raise ValueError("truncated DER")
    tag, ln = b[o], b[o + 1]
    o += 2
    if ln & 0x80:
        n = ln & 0x7F
        if not 1 <= n <= 4 or o + n > len(b):
            raise ValueError("bad DER length")
        ln = int.from_bytes(b[o:o + n], "big")
        o += n
    if o + ln > len(b):
        raise ValueError("DER element exceeds the data")
    return tag, o, o + ln


def _children(b: bytes, start: int, end: int) -> list[tuple[int, int, int, int]]:
    """Child elements as (tag, element start, value start, value end)."""
    out = []
    o = start
    while o < end:
        tag, vs, ve = _tlv(b, o)
        out.append((tag, o, vs, ve))
        o = ve
    return out


def _name(b: bytes, vs: int, ve: int) -> str:
    parts = []
    for _t, _s, rvs, rve in _children(b, vs, ve):  # SET OF AttributeTypeAndValue
        for _t2, _s2, avs, ave in _children(b, rvs, rve):
            kids = _children(b, avs, ave)
            if len(kids) >= 2 and kids[0][0] == 0x06:
                oid = b[kids[0][2]:kids[0][3]]
                label = NAME_OIDS.get(oid)
                if label:
                    parts.append(f"{label}={b[kids[1][2]:kids[1][3]].decode('utf-8', errors='replace')}")
    return ", ".join(parts)


def _time(b: bytes, tag: int, vs: int, ve: int) -> str:
    s = b[vs:ve].decode("ascii", errors="replace")
    if tag == 0x17 and len(s) >= 12:  # UTCTime YYMMDDhhmmssZ
        year = int(s[:2])
        return f"{2000 + year if year < 50 else 1900 + year}-{s[2:4]}-{s[4:6]}"
    if tag == 0x18 and len(s) >= 8:  # GeneralizedTime
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return s


def certificate_facts(der: bytes) -> dict[str, Any]:
    """Subject, issuer, validity and SHA-256 fingerprint of an X.509 certificate (DER)."""
    _tag, vs, ve = _tlv(der, 0)
    tbs = _children(der, vs, ve)[0]
    fields = _children(der, tbs[2], tbs[3])
    i = 1 if fields and fields[0][0] == 0xA0 else 0  # explicit version
    issuer, validity, subject = fields[i + 2], fields[i + 3], fields[i + 4]
    times = _children(der, validity[2], validity[3])
    return {"subject": _name(der, subject[2], subject[3]), "issuer": _name(der, issuer[2], issuer[3]),
            "valid_from": _time(der, times[0][0], times[0][2], times[0][3]), "valid_to": _time(der, times[1][0], times[1][2], times[1][3]),
            "sha256": hashlib.sha256(der[:ve]).hexdigest(), "self_signed": _name(der, subject[2], subject[3]) == _name(der, issuer[2], issuer[3])}


def pkcs7_certificates(data: bytes) -> list[bytes]:
    """Certificates of a PKCS#7 SignedData blob (the v1 signature file META-INF/*.RSA|DSA|EC)."""
    _t, vs, ve = _tlv(data, 0)
    content = [k for k in _children(data, vs, ve) if k[0] == 0xA0]
    if not content:
        return []
    signed = _children(data, content[0][2], content[0][3])[0]  # SignedData SEQUENCE
    certs = [k for k in _children(data, signed[2], signed[3]) if k[0] == 0xA0]
    return [data[s:ve2] for _t2, s, _vs2, ve2 in _children(data, certs[0][2], certs[0][3])] if certs else []


# --------------------------------------------------------------------------------------------- APK Signing Block


def _lp(b: bytes, o: int) -> tuple[bytes, int]:
    """uint32 length-prefixed slice."""
    if o + 4 > len(b):
        raise ValueError("truncated length prefix")
    n = struct.unpack_from("<I", b, o)[0]
    if o + 4 + n > len(b):
        raise ValueError("length-prefixed value exceeds the data")
    return b[o + 4:o + 4 + n], o + 4 + n


def signing_block(path: Path, cd_offset: int | None) -> dict[str, Any]:
    """Schemes in the APK Signing Block (v2, v3, v3.1) and the first signer certificate (DER)."""
    out: dict[str, Any] = {"schemes": [], "certificate": None}
    if not cd_offset or cd_offset < 32:
        return out
    with path.open("rb") as fh:
        fh.seek(cd_offset - 24)
        footer = fh.read(24)
        if len(footer) != 24 or footer[8:] != APK_SIG_MAGIC:
            return out
        size = struct.unpack_from("<Q", footer, 0)[0]
        if size > MAX_SIGNING_BLOCK_BYTES or size + 8 > cd_offset:
            return out
        fh.seek(cd_offset - size - 8)
        block = fh.read(size + 8)
    o, end = 8, len(block) - 24
    while o + 12 <= end:
        plen, pid = struct.unpack_from("<QI", block, o)
        value = block[o + 12:o + 8 + plen]
        o += 8 + plen
        scheme = SIG_BLOCK_IDS.get(pid)
        if not scheme:
            continue
        out["schemes"].append(scheme)
        if out["certificate"] is None:
            try:
                signers, _ = _lp(value, 0)
                signer, _ = _lp(signers, 0)
                signed_data, _ = _lp(signer, 0)
                _digests, after = _lp(signed_data, 0)
                certs, _ = _lp(signed_data, after)
                out["certificate"], _ = _lp(certs, 0)
            except ValueError:
                pass
    return out


# --------------------------------------------------------------------------------------------- manifest


def _int(v: str | None) -> int | None:
    try:
        return int(v) if v is not None else None
    except ValueError:
        return None


def manifest_facts(data: bytes) -> dict[str, Any]:
    els = parse_axml(data)
    m: dict[str, Any] = {"package": None, "version_code": None, "version_name": None, "min_sdk": None, "target_sdk": None,
                         "permissions": [], "declared_permissions": [], "application": {}, "components": []}
    comp: dict[str, Any] | None = None
    for el in els:
        if comp is not None and el.depth <= comp["_depth"]:
            comp = None
        a = el.attrs
        if el.name == "manifest":
            m.update(package=a.get("package"), version_code=a.get("versionCode"), version_name=a.get("versionName"),
                     compile_sdk=_int(a.get("compileSdkVersion") or a.get("platformBuildVersionCode")))
        elif el.name == "uses-sdk":
            m["min_sdk"] = _int(a.get("minSdkVersion"))
            m["target_sdk"] = _int(a.get("targetSdkVersion")) or m["min_sdk"]
        elif el.name in ("uses-permission", "uses-permission-sdk-23", "uses-permission-sdk-m") and a.get("name"):
            m["permissions"].append(a["name"])
        elif el.name == "permission" and a.get("name"):
            m["declared_permissions"].append({"name": a["name"], "protection_level": a.get("protectionLevel")})
        elif el.name == "application":
            m["application"] = {k: a.get(k) for k in ("debuggable", "allowBackup", "usesCleartextTraffic", "networkSecurityConfig", "name")}
        elif el.name in COMPONENT_TAGS:
            comp = {"type": el.name, "name": a.get("name") or "", "exported_attr": a.get("exported"), "permission": a.get("permission"),
                    "has_intent_filter": False, "actions": [], "categories": [], "_depth": el.depth}
            m["components"].append(comp)
        elif comp is not None:
            if el.name == "intent-filter":
                comp["has_intent_filter"] = True
            elif el.name == "action" and a.get("name"):
                comp["actions"].append(a["name"])
            elif el.name == "category" and a.get("name"):
                comp["categories"].append(a["name"])
    pkg = m["package"] or ""
    for c in m["components"]:
        c.pop("_depth", None)
        if c["name"].startswith(".") and pkg:
            c["name"] = pkg + c["name"]
        attr = (c["exported_attr"] or "").lower()
        if attr in ("true", "false"):
            c["exported"] = attr == "true"
        elif c["type"] == "provider":  # providers were exported by default before API 17
            c["exported"] = m["target_sdk"] is not None and m["target_sdk"] < 17
        else:  # before Android 12 a component with an intent filter was exported implicitly
            c["exported"] = c["has_intent_filter"]
        c["launcher"] = "android.intent.action.MAIN" in c["actions"] and "android.intent.category.LAUNCHER" in c["categories"]
    m["permissions"] = sorted(set(m["permissions"]))
    m["dangerous_permissions"] = [p for p in m["permissions"] if p.rsplit(".", 1)[-1] in DANGEROUS_PERMISSIONS]
    return m


# --------------------------------------------------------------------------------------------- inspection


def _read(zf: zipfile.ZipFile, info: zipfile.ZipInfo, limit: int) -> bytes | None:
    if info.file_size > limit or (info.compress_size and info.file_size / max(info.compress_size, 1) > MAX_RATIO and info.file_size > 1024 * 1024):
        return None
    with zf.open(info) as fh:
        return fh.read(limit + 1)[:limit]


def _scan_text_members(zf: zipfile.ZipFile, infos: list[zipfile.ZipInfo], apk_rel: str, settings: Any) -> tuple[list[dict[str, Any]], dict[str, int]]:
    from cia.analyzers.base import FileTask
    from cia.security.scanner import scan_text

    findings: list[dict[str, Any]] = []
    stats = {"scanned": 0, "skipped_large": 0, "bytes": 0}
    for info in infos:
        name = info.filename
        p = PurePosixPath(name)
        if info.is_dir() or name == "AndroidManifest.xml" or not (p.suffix.lower() in TEXT_SUFFIXES or name.startswith(("assets/", "res/raw/"))):
            continue
        if stats["scanned"] >= MAX_TEXT_MEMBERS or stats["bytes"] >= MAX_TEXT_TOTAL_BYTES:
            break
        data = _read(zf, info, MAX_TEXT_MEMBER_BYTES)
        if data is None:
            stats["skipped_large"] += 1
            continue
        if b"\x00" in data[:8192]:  # compiled (binary) resource or other binary file
            continue
        stats["scanned"] += 1
        stats["bytes"] += len(data)
        text = data.decode("utf-8", errors="replace")
        task = FileTask(file_id=0, abs_path="", rel_path=f"{apk_rel}!/{name}", filename=p.name, language=TEXT_LANGUAGE.get(p.suffix.lower()),
                        file_type="config", size=len(data), sha256=None, encoding="utf-8", line_count=text.count("\n") + 1)
        for rec in scan_text(text, None, task, settings):
            if rec.finding_class == "secret":
                findings.append({"member": name, "rec": rec})
    return findings, stats


def inspect_apk(path: Path, rel_path: str, settings: Any) -> dict[str, Any]:
    """Facts about one APK; never raises (problems are listed in ``errors``)."""
    path = Path(path)
    facts: dict[str, Any] = {"path": rel_path, "size_bytes": path.stat().st_size if path.exists() else None, "errors": [],
                             "manifest": None, "signing": {"v1": False, "schemes": [], "certificates": []}, "secrets": []}
    try:
        zf = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as exc:
        facts["errors"].append(f"not a readable ZIP/APK: {exc}")
        return facts
    with zf:
        infos = zf.infolist()[:MAX_MEMBERS]
        names = [i.filename for i in infos]
        facts["entries"] = len(infos)
        dex = [i for i in infos if re.fullmatch(r"classes\d*\.dex", i.filename)]
        facts["dex"] = {"files": len(dex), "bytes": sum(i.file_size for i in dex)}
        libs: dict[str, list[str]] = {}
        for n in names:
            parts = n.split("/")
            if len(parts) == 3 and parts[0] == "lib" and parts[2].endswith(".so"):
                libs.setdefault(parts[1], []).append(parts[2])
        facts["native_libs"] = {abi: sorted(v) for abi, v in sorted(libs.items())}
        facts["frameworks"] = [fw for fw, rx in FRAMEWORK_MARKERS if any(rx.search(n) for n in names)]
        info = next((i for i in infos if i.filename == "AndroidManifest.xml"), None)
        if info is None:
            facts["errors"].append("no AndroidManifest.xml: not an APK (an Android App Bundle .aab keeps it elsewhere)")
        else:
            data = _read(zf, info, 8 * 1024 * 1024)
            try:
                facts["manifest"] = manifest_facts(data or b"")
            except AxmlError as exc:
                facts["errors"].append(f"AndroidManifest.xml not readable: {exc}")
        # signatures
        v1 = [i for i in infos if re.fullmatch(r"META-INF/[^/]+\.(RSA|DSA|EC)", i.filename, re.I)]
        facts["signing"]["v1"] = bool(v1)
        certs: list[bytes] = []
        for i in v1[:3]:
            blob = _read(zf, i, MAX_SIGNATURE_FILE_BYTES)
            try:
                certs.extend(pkcs7_certificates(blob or b""))
            except ValueError as exc:
                facts["errors"].append(f"{i.filename}: certificate not readable ({exc})")
        try:
            blk = signing_block(path, getattr(zf, "start_dir", None))
            facts["signing"]["schemes"] = (["v1"] if v1 else []) + blk["schemes"]
            if blk["certificate"] and not certs:
                certs.append(blk["certificate"])
        except (OSError, ValueError, struct.error) as exc:
            facts["errors"].append(f"APK Signing Block not readable: {exc}")
        seen: set[str] = set()
        for der in certs:
            try:
                cf = certificate_facts(der)
            except (ValueError, IndexError) as exc:
                facts["errors"].append(f"certificate not readable: {exc}")
                continue
            if cf["sha256"] not in seen:
                seen.add(cf["sha256"])
                facts["signing"]["certificates"].append(cf)
        try:
            secrets, stats = _scan_text_members(zf, infos, rel_path, settings)
            facts["secrets"] = secrets
            facts["text_scan"] = stats
        except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
            facts["errors"].append(f"text files not scanned: {exc}")
    return facts


# --------------------------------------------------------------------------------------------- findings


def security_findings(facts: dict[str, Any]) -> list[dict[str, Any]]:
    """SecurityFinding fields (without run/project/file ids) for one inspected APK."""
    from cia.core.constants import Verification as V

    out: list[dict[str, Any]] = []
    path = facts["path"]

    def add(rule: str, title: str, severity: str, verification: str, evidence: str, description: str, remediation: str, cwe: str,
            member: str = "AndroidManifest.xml", confidence: str = "high", key: str = "") -> None:
        out.append({"rule_id": rule, "title": title, "severity": severity, "confidence": confidence, "verification_status": verification,
                    "category": "android", "finding_class": "misconfiguration", "evidence": f"{member}: {evidence}",
                    "description": description, "remediation": remediation, "cwe": cwe, "path": path, "line": None, "key": key or evidence})

    m = facts.get("manifest") or {}
    app = m.get("application") or {}
    target = m.get("target_sdk")
    if (app.get("debuggable") or "").lower() == "true":
        add("CIA-APK-DEBUGGABLE", "APK is debuggable", "high", V.CONFIRMED, 'application android:debuggable="true"',
            "A debuggable app lets anyone with USB access attach a debugger and read or change its memory and data.",
            "Build the release variant (debuggable is false by default) and never ship debug builds.", "CWE-489")
    for cert in (facts.get("signing") or {}).get("certificates", []):
        if "CN=Android Debug" in cert.get("subject", ""):
            add("CIA-APK-DEBUG-CERT", "APK signed with the Android debug certificate", "high", V.CONFIRMED, f"signer {cert['subject']}",
                "The debug certificate is generated by the Android SDK on every developer machine; an APK signed with it is a development build.",
                "Sign release builds with the organisation's release key (Play App Signing or a protected keystore).", "CWE-489",
                member="APK signature", key=cert.get("sha256", ""))
    cleartext = (app.get("usesCleartextTraffic") or "").lower()
    if cleartext == "true":
        add("CIA-APK-CLEARTEXT", "APK allows cleartext HTTP traffic", "medium", V.CONFIRMED, 'application android:usesCleartextTraffic="true"',
            "Unencrypted HTTP can be read and changed by anyone on the network path.",
            "Use HTTPS only; if a few hosts need HTTP, allow them in a network security config instead.", "CWE-319")
    elif not cleartext and not app.get("networkSecurityConfig") and target is not None and target < 28:
        add("CIA-APK-CLEARTEXT", "APK allows cleartext HTTP traffic by default (targetSdkVersion < 28)", "low", V.HEURISTIC,
            f"targetSdkVersion {target}, no usesCleartextTraffic, no networkSecurityConfig",
            "Before Android 9 (API 28) cleartext traffic is allowed unless the app disables it.",
            'Set android:usesCleartextTraffic="false" or a network security config, and raise targetSdkVersion.', "CWE-319", confidence="medium")
    backup = (app.get("allowBackup") or "").lower()
    if backup == "true":
        add("CIA-APK-BACKUP", "APK allows backup of its data", "low", V.CONFIRMED, 'application android:allowBackup="true"',
            "App data can be copied off the device with a backup (adb backup or cloud backup) unless excluded by backup rules.",
            'Set android:allowBackup="false", or define dataExtractionRules / fullBackupContent that exclude sensitive files.', "CWE-530")
    elif not backup and m:
        add("CIA-APK-BACKUP", "APK allows backup of its data (allowBackup not set, default true)", "low", V.HEURISTIC, "application without android:allowBackup",
            "android:allowBackup defaults to true, so app data can be included in device backups.",
            'Set android:allowBackup="false", or define backup rules that exclude sensitive files.', "CWE-530", confidence="medium")
    if target is not None and target < 30:
        add("CIA-APK-OLD-TARGET-SDK", f"Old targetSdkVersion ({target})", "low", V.CONFIRMED, f"targetSdkVersion {target}",
            "Newer platform security behaviour (scoped storage, package visibility, safer defaults) only applies to apps targeting newer API levels.",
            "Raise targetSdkVersion to the level that app stores currently require.", "CWE-1104")
    for c in m.get("components") or []:
        if c.get("exported") and not c.get("permission") and not c.get("launcher"):
            sev = "low" if c["type"] in ("activity", "activity-alias") else "medium"
            how = 'android:exported="true"' if (c.get("exported_attr") or "").lower() == "true" else "intent filter without android:exported (implicitly exported)"
            add("CIA-APK-EXPORTED", f"Exported {c['type']} without a permission", sev, V.HEURISTIC, f"{c['type']} {c['name']}: {how}",
                "Other apps on the device can start or bind to this component; any data or action it offers is open to them.",
                'Set android:exported="false" if no other app needs it, or protect it with android:permission.', "CWE-926",
                confidence="medium", key=f"{c['type']}:{c['name']}")
    for s in facts.get("secrets") or []:
        rec = s["rec"]
        out.append({"rule_id": rec.rule_id, "title": rec.title, "severity": rec.severity, "confidence": rec.confidence,
                    "verification_status": rec.verification, "category": "hardcoded_secret", "finding_class": "secret",
                    "evidence": f"{s['member']}:{rec.line}: {rec.evidence}", "description": rec.description, "remediation": rec.remediation,
                    "cwe": rec.cwe, "path": f"{path}!/{s['member']}", "line": rec.line, "secret_fingerprint": rec.secret_fingerprint,
                    "key": f"{s['member']}:{rec.line}:{rec.secret_fingerprint}"})
    return out


def summary_facts(facts: dict[str, Any]) -> dict[str, Any]:
    """The facts kept in outputs/android_apks.json (secrets are reported as findings only)."""
    keep = {k: v for k, v in facts.items() if k != "secrets"}
    keep["secret_findings"] = len(facts.get("secrets") or [])
    return keep
