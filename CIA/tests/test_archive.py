"""Archive validation and extraction tests (synthetic archives only)."""

from __future__ import annotations

import hashlib
import io
import os
import zipfile
from pathlib import Path, PureWindowsPath

import pytest
from sqlalchemy import select

from cia.archive.safety import CollisionTracker, check_member_name
from cia.archive.validator import detect_zip64, validate_zip
from cia.core.config import ArchiveLimits
from cia.core.constants import ExtractionStatus
from cia.database.models import Archive, FileRecord, RunEvent
from cia.database.session import session_scope
from cia.services.sample import mark_entry_encrypted
from tests.conftest import zip_bytes


def _files(settings, run_id):
    with session_scope(settings.database_path) as s:
        return {f.rel_path: f for f in s.execute(select(FileRecord).where(FileRecord.run_id == run_id)).scalars()}


# ----------------------------------------------------------------- name safety
@pytest.mark.parametrize(
    "name,reason",
    [
        ("../evil.txt", "traversal"),
        ("a/../../evil.txt", "traversal"),
        ("a\\..\\..\\evil.txt", "traversal"),
        ("/etc/passwd", "absolute"),
        ("\\\\server\\share\\x", "absolute"),
        ("C:\\Windows\\system32\\x.dll", "drive"),
        ("c:relative.txt", "drive"),
        ("", "empty"),
        ("a\x00b", "NUL"),
    ],
)
def test_unsafe_names_are_blocked(name, reason):
    res = check_member_name(name)
    assert res.blocked, name
    assert reason.lower() in res.block_reason.lower()


def test_windows_specific_sanitisation():
    r = check_member_name("dir/CON.txt")
    assert not r.blocked and r.safe_path == "dir/_CON.txt"
    r = check_member_name('dir/a<b>c:d"e|f?g*.txt')
    assert not r.blocked and r.safe_path == "dir/a_b_c_d_e_f_g_.txt"
    r = check_member_name("dir/trailing. ")
    assert r.safe_path == "dir/trailing"
    r = check_member_name("x/invoice.pdf.exe")
    assert any("double extension" in f for f in r.flags)
    r = check_member_name("x/doc\u202etxt.exe")
    assert any("bidirectional" in f for f in r.flags)
    # resulting path must be a valid relative Windows path
    assert not PureWindowsPath(check_member_name("a/b/c.txt").safe_path).is_absolute()


def test_depth_and_length_limits():
    deep = "/".join(["d"] * 70) + "/f.txt"
    assert check_member_name(deep, max_depth=64).blocked
    long = "a/" + "x" * 300 + ".txt"
    assert check_member_name(long).blocked


def test_collision_tracker():
    t = CollisionTracker()
    assert t.register("a/README.md") == ("a/README.md", None, None)
    path, dup, problem = t.register("a/readme.md")
    assert dup is None and problem is None and path != "a/readme.md" and "~cia-case" in path
    assert t.register("a/README.md")[1] == "a/README.md"  # exact duplicate
    assert t.register("a/README.md/x.txt")[2] is not None  # parent is a file


# ----------------------------------------------------------------- validation
def test_valid_zip(make_zip):
    p = make_zip({"p/a.py": "print(1)\n", "p/b.txt": "hello\n"})
    summary, decisions = validate_zip(p, ArchiveLimits(), check_disk=False)
    assert summary.status == "valid"
    assert summary.file_entries == 2
    assert all(d.status == ExtractionStatus.PENDING for d in decisions)


def test_empty_zip(make_zip):
    p = make_zip({})
    summary, _ = validate_zip(p, ArchiveLimits(), check_disk=False)
    assert summary.entry_count == 0
    assert "no entries" in " ".join(summary.warnings)


def test_zero_byte_and_not_a_zip(tmp_path):
    empty = tmp_path / "empty.zip"
    empty.write_bytes(b"")
    assert validate_zip(empty, ArchiveLimits(), check_disk=False)[0].status == "invalid"
    junk = tmp_path / "junk.zip"
    junk.write_bytes(b"this is not a zip file" * 100)
    s, _ = validate_zip(junk, ArchiveLimits(), check_disk=False)
    assert s.status == "invalid" and "not a ZIP" in s.errors[0]


def test_corrupted_central_directory(tmp_path, make_zip):
    p = make_zip({"a.txt": "x" * 1000})
    data = bytearray(p.read_bytes())
    cd = data.rfind(b"PK\x01\x02")
    data[cd : cd + 4] = b"XXXX"  # destroy the central directory record signature
    bad = tmp_path / "bad.zip"
    bad.write_bytes(bytes(data))
    s, _ = validate_zip(bad, ArchiveLimits(), check_disk=False)
    assert s.status == "invalid"


def test_corrupted_entry_data_is_recorded_as_failed(cia_home, run_pipeline_for, tmp_path):
    good = zip_bytes({"p/ok.txt": "fine\n", "p/broken.txt": "A" * 5000 + "unique-tail"})
    data = bytearray(good)
    # flip bytes inside the compressed data of broken.txt (after its local header)
    idx = data.find(b"p/broken.txt") + len("p/broken.txt") + 5
    for i in range(idx, idx + 8):
        data[i] ^= 0xFF
    p = tmp_path / "corrupt.zip"
    p.write_bytes(bytes(data))
    run_id = run_pipeline_for(p, phases=["validation", "extraction", "inventory"])
    files = _files(cia_home, run_id)
    assert files["p/ok.txt"].extraction_status == ExtractionStatus.EXTRACTED
    assert files["p/broken.txt"].extraction_status == ExtractionStatus.FAILED
    assert files["p/broken.txt"].extraction_reason
    assert not (Path(cia_home.workspace_dir) / run_id / "extracted" / "p" / "broken.txt").exists()


def test_zip64_archive(tmp_path):
    p = tmp_path / "many.zip"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_STORED) as zf:
        for i in range(65_600):
            zf.writestr(f"f/{i}.txt", b"")
    assert detect_zip64(p)
    s, d = validate_zip(p, ArchiveLimits(), check_disk=False)
    assert s.is_zip64 and s.file_entries == 65_600 and s.status == "valid"


def test_file_count_limit(make_zip):
    p = make_zip({f"f{i}.txt": "x" for i in range(20)})
    s, _ = validate_zip(p, ArchiveLimits(max_file_count=10), check_disk=False)
    assert s.status == "invalid" and "max_file_count" in s.errors[0]


def test_zip_bomb_entry_ratio_blocked(make_zip):
    p = make_zip({"bomb/zeros.bin": b"\x00" * (10 * 1024 * 1024), "ok.txt": "x"})
    s, d = validate_zip(p, ArchiveLimits(), check_disk=False)
    bomb = next(x for x in d if x.name == "bomb/zeros.bin")
    assert bomb.status == ExtractionStatus.BLOCKED and "compression ratio" in bomb.reason


def test_zip_bomb_total_limits(make_zip):
    p = make_zip({f"z{i}.bin": b"\x00" * (2 * 1024 * 1024) for i in range(6)})
    s, _ = validate_zip(p, ArchiveLimits(max_total_uncompressed_bytes=5 * 1024 * 1024), check_disk=False)
    assert s.status == "invalid" and any("max_total_uncompressed_bytes" in e for e in s.errors)
    # per-entry ratio permissive, whole-archive ratio strict -> the archive-level check must catch it
    limits = ArchiveLimits(max_total_compression_ratio=20, ratio_check_min_bytes=1024, max_compression_ratio=1e9)
    s, _ = validate_zip(p, limits, check_disk=False)
    assert s.status == "invalid" and any("zip bomb" in e for e in s.errors)
    # entries that are already blocked individually do not count towards the whole-archive limits
    s, d = validate_zip(p, ArchiveLimits(max_total_compression_ratio=20, ratio_check_min_bytes=1024), check_disk=False)
    assert all(x.status == "blocked" for x in d) and s.status != "invalid"


def test_overlapping_entries_blocked(tmp_path):
    """Two central-directory records pointing at the same local header (classic overlap bomb)."""
    p = tmp_path / "overlap.zip"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("a.txt", "A" * 1000)
        zf.writestr("b.txt", "B" * 1000)
    data = bytearray(p.read_bytes())
    cd = data.find(b"PK\x01\x02")
    cd2 = data.find(b"PK\x01\x02", cd + 4)
    data[cd2 + 42 : cd2 + 46] = data[cd + 42 : cd + 46]  # b.txt header offset := a.txt header offset
    p.write_bytes(bytes(data))
    s, d = validate_zip(p, ArchiveLimits(), check_disk=False)
    assert s.overlapping_entries >= 2
    assert all(x.status == ExtractionStatus.BLOCKED for x in d)


def test_encrypted_entry_detected(tmp_path):
    p = tmp_path / "enc.zip"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr("plain.txt", "visible\n")
        zf.writestr("secret.txt", "pretend encrypted\n")
    mark_entry_encrypted(p, "secret.txt")
    s, d = validate_zip(p, ArchiveLimits(), check_disk=False)
    assert s.encrypted == 1
    enc = next(x for x in d if x.name == "secret.txt")
    assert enc.status == ExtractionStatus.ENCRYPTED and "encrypted" in enc.reason


def test_symlink_entry_blocked(tmp_path):
    p = tmp_path / "link.zip"
    with zipfile.ZipFile(p, "w") as zf:
        info = zipfile.ZipInfo("p/link")
        info.create_system = 3
        info.external_attr = (0o120777 << 16)
        zf.writestr(info, "../../etc/passwd")
        zf.writestr("p/real.txt", "x")
    s, d = validate_zip(p, ArchiveLimits(), check_disk=False)
    link = next(x for x in d if x.name == "p/link")
    assert link.status == ExtractionStatus.BLOCKED and "symbolic link" in link.reason


def test_unsupported_compression_reported(tmp_path):
    p = tmp_path / "m.zip"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr("x.txt", "data")
    data = bytearray(p.read_bytes())
    for sig, off in ((b"PK\x03\x04", 8), (b"PK\x01\x02", 10)):
        i = data.find(sig)
        data[i + off : i + off + 2] = (9).to_bytes(2, "little")  # deflate64
    p.write_bytes(bytes(data))
    s, d = validate_zip(p, ArchiveLimits(), check_disk=False)
    assert s.unsupported_compression == 1 and "deflate64" in d[0].reason


# ----------------------------------------------------------------- extraction through the pipeline
def test_extraction_records_everything(cia_home, run_pipeline_for, tmp_path):
    inner = zip_bytes({"lib/x.py": "x = 1\n", "lib/y.py": "y = 2\n"})
    data = {
        "p/a.py": "print('a')\n",
        "p/\u0645\u0644\u0641.txt": "unicode name\n",
        "p/caf\u00e9.md": "accent\n",
        "p/README.md": "one\n",
        "p/readme.md": "two\n",
        "../escape.txt": "nope\n",
        "nested/inner.zip": inner,
    }
    p = tmp_path / "in.zip"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as zf:
        for k, v in data.items():
            zf.writestr(k, v)
        import warnings

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            zf.writestr("p/a.py", "print('second copy')\n")
    run_id = run_pipeline_for(p, phases=["validation", "extraction", "inventory"])
    files = _files(cia_home, run_id)
    root = Path(cia_home.workspace_dir) / run_id / "extracted"
    with session_scope(cia_home.database_path) as s:
        rows = s.execute(select(FileRecord).where(FileRecord.run_id == run_id)).scalars().all()
    # every entry is accounted for, nothing silently skipped
    assert len(rows) == len(data) + 1 + 2  # + duplicate entry + 2 nested files
    a = [f for f in rows if f.archive_path == "p/a.py"]
    assert {x.extraction_status for x in a} == {ExtractionStatus.EXTRACTED, ExtractionStatus.DUPLICATE_PATH}
    dup = next(x for x in a if x.extraction_status == ExtractionStatus.DUPLICATE_PATH)
    assert dup.sha256 == hashlib.sha256(b"print('second copy')\n").hexdigest()
    assert (root / "p" / "a.py").read_text(encoding="utf-8") == "print('a')\n"
    assert (root / "p" / "\u0645\u0644\u0641.txt").exists()
    # case collision renamed instead of overwritten
    assert (root / "p" / "README.md").read_text() == "one\n"
    renamed = [f for f in files.values() if "~cia-case" in f.rel_path]
    assert len(renamed) == 1 and (root / Path(renamed[0].rel_path)).read_text() == "two\n"
    # traversal never written outside the root
    blocked = [f for f in files.values() if f.extraction_status == ExtractionStatus.BLOCKED]
    assert len(blocked) == 1 and "traversal" in blocked[0].extraction_reason
    assert not (Path(cia_home.workspace_dir) / run_id / "escape.txt").exists()
    # nested archive expanded with its own archive row
    assert files["nested/inner.zip.extracted/lib/x.py"].nested_depth == 1
    assert (root / "nested" / "inner.zip.extracted" / "lib" / "x.py").read_text() == "x = 1\n"
    with session_scope(cia_home.database_path) as s:
        archives = s.execute(select(Archive).where(Archive.run_id == run_id)).scalars().all()
        assert len(archives) == 2
        events = s.execute(select(RunEvent).where(RunEvent.run_id == run_id)).scalars().all()
        assert any("traversal" in e.message for e in events)
    # SHA-256 of every extracted file matches the bytes on disk
    for f in files.values():
        if f.extraction_status == ExtractionStatus.EXTRACTED:
            assert hashlib.sha256((root / Path(f.rel_path)).read_bytes()).hexdigest() == f.sha256


def test_large_file_streamed(cia_home, run_pipeline_for, tmp_path):
    big = os.urandom(48 * 1024 * 1024)
    p = tmp_path / "big.zip"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr("data/big.bin", big)
    run_id = run_pipeline_for(p, phases=["validation", "extraction", "inventory"])
    f = _files(cia_home, run_id)["data/big.bin"]
    assert f.extraction_status == ExtractionStatus.EXTRACTED
    assert f.sha256 == hashlib.sha256(big).hexdigest()
    assert f.size_bytes == len(big)
    assert f.analysis_status == "metadata_only"


def test_file_size_limit_blocks_entry(cia_home, run_pipeline_for, tmp_path):
    cia_home.limits.max_file_size_bytes = 1000
    p = tmp_path / "s.zip"
    with zipfile.ZipFile(p, "w") as zf:
        zf.writestr("big.txt", "y" * 5000)
        zf.writestr("small.txt", "y")
    run_id = run_pipeline_for(p, phases=["validation", "extraction", "inventory"])
    files = _files(cia_home, run_id)
    assert files["big.txt"].extraction_status == ExtractionStatus.BLOCKED
    assert "max_file_size_bytes" in files["big.txt"].extraction_reason
    assert files["small.txt"].extraction_status == ExtractionStatus.EXTRACTED


def test_nested_depth_limit(cia_home, run_pipeline_for, tmp_path):
    lvl3 = zip_bytes({"deep.txt": "3\n"})
    lvl2 = zip_bytes({"l3.zip": lvl3, "two.txt": "2\n"})
    lvl1 = zip_bytes({"l2.zip": lvl2, "one.txt": "1\n"})
    p = tmp_path / "n.zip"
    p.write_bytes(zip_bytes({"l1.zip": lvl1}))
    cia_home.limits.max_nested_depth = 2
    run_id = run_pipeline_for(p, phases=["validation", "extraction"])
    files = _files(cia_home, run_id)
    assert "l1.zip.extracted/l2.zip.extracted/two.txt" in files
    assert not any(k.endswith("deep.txt") for k in files)
    with session_scope(cia_home.database_path) as s:
        msgs = [e.message for e in s.execute(select(RunEvent).where(RunEvent.run_id == run_id)).scalars()]
    assert any("max_nested_depth" in m for m in msgs)


def test_invalid_archive_fails_run_cleanly(cia_home, run_pipeline_for, tmp_path):
    p = tmp_path / "not.zip"
    p.write_bytes(b"garbage" * 10)
    from cia.database.models import AnalysisRun

    run_id = run_pipeline_for(p)
    with session_scope(cia_home.database_path) as s:
        run = s.get(AnalysisRun, run_id)
        assert run.status == "failed" and "validation failed" in run.error


def test_no_file_written_outside_root_even_with_absolute_names(cia_home, run_pipeline_for, tmp_path):
    p = tmp_path / "abs.zip"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("ok.txt", "ok")
    data = bytearray(buf.getvalue())
    p.write_bytes(bytes(data))
    with zipfile.ZipFile(p, "a") as zf:
        info = zipfile.ZipInfo("tmp_evil_abs.txt")
        zf.writestr(info, "x")
    # rewrite the stored name to an absolute path of equal length
    raw = p.read_bytes().replace(b"tmp_evil_abs.txt", b"/tmp/evil_a.txt_"[:16])
    p.write_bytes(raw)
    run_id = run_pipeline_for(p, phases=["validation", "extraction"])
    files = _files(cia_home, run_id)
    blocked = [f for f in files.values() if f.extraction_status == ExtractionStatus.BLOCKED]
    assert blocked and "absolute" in blocked[0].extraction_reason
    assert not Path("/tmp/evil_a.txt_").exists()
