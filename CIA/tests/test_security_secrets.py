"""Secret detection and masking. All secret-like values are SYNTHETIC and assembled at runtime from
fragments so that no realistic credential literal exists in the repository."""

from __future__ import annotations

import json
import time
from dataclasses import asdict

import pytest

from cia.analyzers.base import FileTask
from cia.core.config import CIASettings
from cia.core.constants import Confidence, Verification
from cia.security.scanner import LIMITED_RULE_ID, scan_text, scan_text_with_notes

# --- synthetic values (fragments joined at runtime) ---------------------------------------------
AWS_ID = "AKIA" + "Q3EGH7XK" + "2MNB5RTZ"
AWS_SECRET = "wJ8rXq2Lm" + "Z0pK7vT3bN" + "9sYd4Fh6Gc1" + "Ue5Ra8WkPo"  # 40 chars
GH_TOKEN = "ghp" + "_" + "a1B2c3D4e5F6g7H8i9J0" + "k1L2m3N4o5P6q7R8"
SLACK = "xox" + "b-" + "123456789012-" + "abcdEFGHijklMNOP"
STRIPE_LIVE = "sk_" + "live_" + "4eC39HqLyjWDar" + "jtT1zdp7dcQ"
GOOGLE = "AIza" + "SyD3x9Q2kLm8" + "Pz0Vt7Wb4Nc6Rf1Yh5Gj2Ab"
ANTHROPIC = "sk-" + "ant-" + "api03-" + "Zx8Kq2Lm9Pv4Tb7Nc"
PASSWORD = "Sup3r" + "$ecret" + "Pw!"
CONN_PW = "Xk9#" + "mQ2pLz"
URL_PW = "Rt5%" + "kq9Lm"
PEM_HEADER = "-----BEGIN " + "RSA PRIVATE KEY" + "-----"
ALL_RAW = [AWS_ID, AWS_SECRET, GH_TOKEN, SLACK, STRIPE_LIVE, GOOGLE, ANTHROPIC, PASSWORD, CONN_PW, URL_PW]


def _task(rel: str, lang: str | None, is_test: bool = False) -> FileTask:
    return FileTask(file_id=1, abs_path="/dev/null", rel_path=rel, filename=rel.rsplit("/", 1)[-1], language=lang, file_type="source",
                    size=0, sha256=None, encoding="utf-8", line_count=None, is_test=is_test)


def scan(rel: str, lang: str | None, text: str, is_test: bool = False, settings: CIASettings | None = None):
    return scan_text(text, None, _task(rel, lang, is_test), settings or CIASettings())


def _no_raw(findings, raws=ALL_RAW):
    for f in findings:
        blob = json.dumps(asdict(f), default=str)
        for raw in raws:
            assert raw not in blob, f"raw secret leaked in {f.rule_id}"


SAMPLE = f'''
aws_access_key_id = "{AWS_ID}"
aws_secret_access_key = "{AWS_SECRET}"
GITHUB_TOKEN = "{GH_TOKEN}"
slack = "{SLACK}"
stripe_key = "{STRIPE_LIVE}"
maps_key = "{GOOGLE}"
claude = "{ANTHROPIC}"
db_password = "{PASSWORD}"
conn = "Server=db1;Database=prod;User Id=app;Password={CONN_PW};"
broker = "amqp://svc:{URL_PW}@mq.internal:5672/"
'''


def test_detects_each_secret_type_and_masks():
    f = scan("app/settings.py", "Python", SAMPLE)
    ids = {x.rule_id for x in f}
    for rid in ("CIA-SEC-SECRET-AWS-ACCESS-KEY", "CIA-SEC-SECRET-AWS-SECRET-KEY", "CIA-SEC-SECRET-GITHUB-TOKEN", "CIA-SEC-SECRET-SLACK-TOKEN",
                "CIA-SEC-SECRET-STRIPE-LIVE", "CIA-SEC-SECRET-GOOGLE-API-KEY", "CIA-SEC-SECRET-ANTHROPIC-KEY",
                "CIA-SEC-SECRET-HARDCODED-PASSWORD", "CIA-SEC-SECRET-CONNECTION-STRING", "CIA-SEC-SECRET-URL-CREDENTIALS"):
        assert rid in ids, rid
    _no_raw(f)
    for x in f:
        assert x.finding_class == "secret"
        assert x.secret_fingerprint and len(x.secret_fingerprint) == 12
        assert x.cwe == "CWE-798"
        assert x.line is not None


def test_line_numbers_are_exact():
    f = scan("a.py", "Python", "x = 1\n\n" + f'token = "{GH_TOKEN}"\n')
    gh = [x for x in f if x.rule_id == "CIA-SEC-SECRET-GITHUB-TOKEN"]
    assert gh and gh[0].line == 3


def test_private_key_is_confirmed_and_masked():
    text = f"{PEM_HEADER}\nMIIEowIBAAKCAQEA" + "x" * 40 + "\n-----END " + "RSA PRIVATE KEY-----\n"
    f = scan("deploy/key.pem", "PEM", text)
    pk = [x for x in f if x.rule_id == "CIA-SEC-SECRET-PRIVATE-KEY"]
    assert len(pk) == 1
    assert pk[0].verification == Verification.CONFIRMED
    assert "MIIEowIBAAKCAQEA" not in pk[0].evidence


def test_same_secret_same_fingerprint_across_files():
    a = scan("a.py", "Python", f'token = "{GH_TOKEN}"')
    b = scan("b/c.js", "JavaScript", f'const t = "{GH_TOKEN}";')
    fa = [x.secret_fingerprint for x in a if x.rule_id == "CIA-SEC-SECRET-GITHUB-TOKEN"]
    fb = [x.secret_fingerprint for x in b if x.rule_id == "CIA-SEC-SECRET-GITHUB-TOKEN"]
    assert fa and fa == fb


@pytest.mark.parametrize(
    "line",
    [
        'password = "changeme"',
        'password = "<your-password>"',
        'api_key = "${API_KEY}"',
        "password = os.environ['DB_PASSWORD']",
        'db_password = settings.DB_PASSWORD',
        'secret = "xxxxxxxxxxxx"',
        'token = ""',
        'password_field = "password_input_box"',
        'aws_key = "AKIAIOSFODNN7EXAMPLE"',
        'password = "********"',
        'PASSWORD_MIN_LENGTH = "12345678"',
    ],
)
def test_placeholders_and_references_are_not_reported(line):
    f = [x for x in scan("cfg.py", "Python", line) if x.finding_class == "secret"]
    assert f == [], [x.rule_id for x in f]


def test_weak_default_is_low_confidence_heuristic():
    f = scan("config/app.yml", "YAML", "database:\n  password: admin\n")
    weak = [x for x in f if x.rule_id == "CIA-SEC-SECRET-WEAK-DEFAULT"]
    assert weak and weak[0].confidence == Confidence.LOW and weak[0].verification == Verification.HEURISTIC


def test_dotenv_unquoted_values():
    env = "DB_HOST=localhost\nDB_PASSWORD=" + PASSWORD + "\nAPI_TOKEN=" + "a8F3kd92" + "LmQp0Zx7" + "\nDEBUG=true\n"
    f = scan("svc/.env", "Dotenv", env)
    ids = [x.rule_id for x in f]
    assert "CIA-SEC-SECRET-HARDCODED-PASSWORD" in ids
    assert "CIA-SEC-SECRET-GENERIC" in ids
    _no_raw(f, [PASSWORD, "a8F3kd92" + "LmQp0Zx7"])


def test_xml_appsettings_and_json():
    web = '<appSettings><add key="SmtpPassword" value="' + PASSWORD + '" /></appSettings>'
    f = scan("web/web.config", "XML", web)
    assert any(x.rule_id == "CIA-SEC-SECRET-HARDCODED-PASSWORD" for x in f)
    js = '{ "ConnectionStrings": { "Main": "Data Source=sql1;Initial Catalog=erp;User ID=u;Password=' + CONN_PW + ';" } }'
    f2 = scan("api/appsettings.json", "JSON", js)
    assert any(x.rule_id == "CIA-SEC-SECRET-CONNECTION-STRING" for x in f2)
    _no_raw(f + f2)


def test_test_location_lowers_confidence():
    normal = [x for x in scan("src/a.py", "Python", f'token = "{GH_TOKEN}"') if x.rule_id == "CIA-SEC-SECRET-GITHUB-TOKEN"][0]
    tst = [x for x in scan("tests/test_a.py", "Python", f'token = "{GH_TOKEN}"', is_test=True) if x.rule_id == "CIA-SEC-SECRET-GITHUB-TOKEN"][0]
    assert normal.confidence == Confidence.HIGH
    assert tst.confidence == Confidence.MEDIUM
    assert "test location" in tst.description


def test_evidence_never_contains_raw_secret_even_when_repeated():
    line = f'a = "{GH_TOKEN}"; b = "{GH_TOKEN}"'
    f = scan("x.py", "Python", line)
    _no_raw(f, [GH_TOKEN])


def test_long_lines_are_truncated_and_reported():
    s = CIASettings()
    s.analysis.max_line_length_for_patterns = 100
    text = "x = 1\n" + ("a" * 500) + f' token = "{GH_TOKEN}"\n'
    findings, notes = scan_text_with_notes(text, None, _task("min.js", "JavaScript"), s)
    assert not any(x.rule_id == "CIA-SEC-SECRET-GITHUB-TOKEN" for x in findings)  # beyond the cut
    assert notes and "longer than" in notes[0]
    full = scan("min.js", "JavaScript", text, settings=s)
    assert any(x.rule_id == LIMITED_RULE_ID for x in full)


def test_performance_50k_lines():
    """Guards against catastrophic regex backtracking without depending on the machine's speed.

    A fixed wall-clock limit measured the hardware instead (3.47 s for this file on a 2016 4-core laptop,
    about 1-2 s on CI). Backtracking blow-ups are super-linear, so check that 5x the lines costs about 5x the
    time, and that the full scan stays inside CIA's own per-file time budget without being cut short.
    """

    def timed(n: int):
        text = "\n".join(f"    result_{i} = self.service.process(item, options={{'retry': 3}})  # token handling" for i in range(n))
        t0 = time.monotonic()
        findings = scan("big.py", "Python", text)
        return time.monotonic() - t0, findings

    timed(2_000)  # warm-up: regex compilation, imports
    small = min(timed(10_000)[0] for _ in range(2))
    big, findings = timed(50_000)
    assert big <= 12 * max(small, 0.05), f"super-linear scan time: 10k lines {small:.2f}s, 50k lines {big:.2f}s"
    assert big < CIASettings().analysis.per_file_time_budget_seconds
    assert not any(f.rule_id == LIMITED_RULE_ID for f in findings)  # scanned completely, not cut short by the budget


# --------------------------------------------------------------------- P1-3 shape verification
def _gh_token_with_valid_crc() -> str:
    """Build a classic GitHub token whose last 6 chars are the correct Base62 CRC32 of the body."""
    import zlib

    from cia.security.secrets import _b62_encode

    body = "a1B2c3D4e5" + "F6g7H8i9J0" + "k1L2m3N4o5"  # 30 base62 chars
    crc = _b62_encode(zlib.crc32(body.encode("ascii")) & 0xFFFFFFFF).rjust(6, "0")
    return "ghp" + "_" + body + crc


def _jwt(payload_segment: str) -> str:
    import base64

    def seg(obj) -> str:
        return base64.urlsafe_b64encode(json.dumps(obj, separators=(",", ":")).encode()).rstrip(b"=").decode()

    header = seg({"alg": "HS256", "typ": "JWT"})
    # a hyphen in the signature keeps the value from looking like a dotted code identifier
    return f"{header}.{payload_segment}.sig-Natur3Value00"


def test_verify_secret_shape_units():
    from cia.security.secrets import verify_secret_shape

    assert verify_secret_shape("github_token", _gh_token_with_valid_crc())[0] == "confirmed"
    assert verify_secret_shape("github_token", "ghp_" + "a" * 30 + "000000")[0] == "unverified"  # confirm-only: never 'invalid'
    import base64

    good_payload = base64.urlsafe_b64encode(json.dumps({"sub": "123", "role": "admin"}).encode()).rstrip(b"=").decode()
    assert verify_secret_shape("jwt", _jwt(good_payload))[0] == "confirmed"
    assert verify_secret_shape("jwt", "eyJhbGciOi.notthree")[0] == "invalid"
    assert verify_secret_shape("sendgrid_key", "SG." + "A" * 22 + "." + "B" * 43)[0] == "confirmed"
    assert verify_secret_shape("sendgrid_key", "SG.short.short")[0] == "invalid"
    assert verify_secret_shape("google_api_key", "AIza" + "x" * 35) == ("unverified", "")  # no verifier -> unchanged


def test_github_token_checksum_confirms_and_masks():
    tok = _gh_token_with_valid_crc()
    findings = scan("config.py", "Python", f'GITHUB_TOKEN = "{tok}"')
    gh = [f for f in findings if f.rule_id == "CIA-SEC-SECRET-GITHUB-TOKEN"]
    assert gh, "github token not detected"
    f = gh[0]
    assert f.verification == Verification.CONFIRMED and f.confidence == Confidence.HIGH
    assert "verified offline" in f.description.lower()
    assert tok not in json.dumps(asdict(f))  # the raw secret never appears in the finding


def test_valid_jwt_confirmed_malformed_downgraded():
    import base64

    good_payload = base64.urlsafe_b64encode(json.dumps({"sub": "u1", "scope": "read"}).encode()).rstrip(b"=").decode()
    good = _jwt(good_payload)
    bad = _jwt("eyJ" + "A" * 14)  # valid base64url, but decodes to non-JSON -> not a real JWT

    gf = [f for f in scan("t.py", "Python", f'tok = "{good}"') if f.rule_id == "CIA-SEC-SECRET-JWT"]
    bf = [f for f in scan("t.py", "Python", f'tok = "{bad}"') if f.rule_id == "CIA-SEC-SECRET-JWT"]
    assert gf and gf[0].verification == Verification.CONFIRMED
    assert bf and bf[0].verification == Verification.HEURISTIC and bf[0].confidence == Confidence.LOW
    assert "false positive" in bf[0].description.lower()
