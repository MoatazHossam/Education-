"""Inventory (types, binary, encoding, hashes, git status, policy) and project discovery tests."""

from __future__ import annotations

import hashlib
import json

from sqlalchemy import select

from cia.core.constants import AnalysisStatus
from cia.database.models import FileRecord, Project, ProjectLanguage
from cia.database.session import session_scope
from cia.inventory.filetypes import detect_type, is_test_path
from cia.inventory.gitinfo import parse_index
from cia.inventory.sniff import StreamSniffer, sniff_file
from cia.services.sample import _git_repo, build_git_index

PHASES = ["validation", "extraction", "inventory", "discovery"]


def _files(settings, run_id):
    with session_scope(settings.database_path) as s:
        return {f.rel_path: f for f in s.execute(select(FileRecord).where(FileRecord.run_id == run_id)).scalars()}


def _projects(settings, run_id):
    with session_scope(settings.database_path) as s:
        return {p.root_path: p for p in s.execute(select(Project).where(Project.run_id == run_id)).scalars()}


# ---------------------------------------------------------------- type detection
def test_detect_types():
    cases = {
        "a/b.py": ("Python", "source"),
        "x.tsx": ("TypeScript", "source"),
        "Controllers/Home.cs": ("C#", "source"),
        "db/schema.sql": ("SQL", "database"),
        "Dockerfile": ("Dockerfile", "infrastructure"),
        "Dockerfile.prod": ("Dockerfile", "infrastructure"),
        "docker-compose.yml": ("YAML", "infrastructure"),
        ".env": ("Dotenv", "config"),
        ".env.production": ("Dotenv", "config"),
        "img/logo.png": (None, "image"),
        "weird.unknownext": (None, "unknown"),
        "Makefile": ("Makefile", "build"),
        "keys/id_rsa": ("PEM", "credential"),
        "Pkg/Model/AxTable/CustTable.xml": ("X++", "source"),
        "Pkg/Model/AxSecurityDuty/D.xml": ("D365 Metadata", "config"),
        "views/index.blade.php": ("PHP", "markup"),
    }
    for path, (lang, ftype) in cases.items():
        t = detect_type(path)
        assert (t.language, t.file_type) == (lang, ftype), path


def test_test_path_detection():
    for p in ["tests/test_x.py", "src/foo_test.go", "web/a.spec.ts", "src/__tests__/a.js", "Proj.Tests/FooTests.cs", "src/test/java/FooTest.java"]:
        assert is_test_path(p), p
    for p in ["src/app.py", "lib/contest.py", "latest/main.js"]:
        assert not is_test_path(p), p


# ---------------------------------------------------------------- sniffing
def test_sniffer_text_binary_encoding(tmp_path):
    cases = {
        "ascii.txt": (b"hello\nworld\n", False, "ascii", 2),
        "utf8.txt": ("مرحبا\nworld".encode("utf-8"), False, "utf-8", 2),
        "bom.txt": (b"\xef\xbb\xbfhi\n", False, "utf-8-sig", 1),
        "utf16.txt": ("hi\nthere\n".encode("utf-16"), False, "utf-16", 2),
        "bin.dat": (bytes(range(256)) * 10, True, None, None),
        "empty.txt": (b"", False, "empty", 0),
        "cp1252.txt": ("caf\xe9 cr\xe8me br\xfbl\xe9e\n".encode("cp1252"), False, None, 1),
    }
    for name, (data, is_bin, enc, lines) in cases.items():
        p = tmp_path / name
        p.write_bytes(data)
        r = sniff_file(p)
        assert r.sha256 == hashlib.sha256(data).hexdigest()
        assert r.size == len(data)
        assert r.is_binary == is_bin, name
        if enc is not None:
            assert r.encoding == enc, (name, r.encoding)
        if name == "cp1252.txt":
            assert r.encoding not in ("utf-8", "ascii")
        if lines is not None:
            assert r.line_count == lines, name


def test_sniffer_chunk_boundary_utf8():
    data = ("é" * 1000).encode("utf-8")
    sn = StreamSniffer()
    for i in range(0, len(data), 7):  # splits multi-byte characters across chunks
        sn.feed(data[i : i + 7])
    r = sn.result()
    assert r.encoding == "utf-8" and not r.is_binary


# ---------------------------------------------------------------- git index
def test_git_index_roundtrip():
    paths = ["a.py", "src/b.py", "docs/" + "x" * 40 + ".md"]
    version, parsed = parse_index(build_git_index(paths))
    assert version == 2 and parsed == sorted(paths)


# ---------------------------------------------------------------- inventory through the pipeline
def test_inventory_classification_and_policy(cia_home, run_pipeline_for, make_zip):
    files = {
        "app/main.py": "def main():\n    return 1\n",
        "app/data.bin": bytes(range(256)) * 4,
        "app/notes.unknownext": "?",
        "app/empty.py": "",
        "app/copy1.txt": "same content\n",
        "app/copy2.txt": "same content\n",
        "app/node_modules/lib/index.js": "module.exports = 1;\n",
        "app/static/app.min.js": "var a=1;",
        "app/package-lock.json": "{}",
        "app/huge.py": "x = 1\n" * 10,
    }
    cia_home.analysis.max_source_file_bytes = 40
    run_id = run_pipeline_for(make_zip(files), phases=PHASES)
    f = _files(cia_home, run_id)
    assert f["app/main.py"].analysis_eligibility == "eligible" and f["app/main.py"].analysis_status == AnalysisStatus.PENDING
    assert f["app/data.bin"].analysis_status == AnalysisStatus.METADATA_ONLY and f["app/data.bin"].is_binary
    assert f["app/notes.unknownext"].analysis_status == AnalysisStatus.METADATA_ONLY
    assert "no content analyzer" in f["app/notes.unknownext"].exclusion_reason
    assert f["app/node_modules/lib/index.js"].analysis_status == AnalysisStatus.EXCLUDED and f["app/node_modules/lib/index.js"].is_vendor
    assert f["app/static/app.min.js"].analysis_status == AnalysisStatus.EXCLUDED and f["app/static/app.min.js"].is_generated
    assert f["app/package-lock.json"].analysis_status == AnalysisStatus.EXCLUDED
    assert f["app/huge.py"].analysis_status == AnalysisStatus.EXCLUDED and "max_source_file_bytes" in f["app/huge.py"].exclusion_reason
    assert f["app/copy1.txt"].sha256 == f["app/copy2.txt"].sha256 == hashlib.sha256(b"same content\n").hexdigest()
    assert f["app/empty.py"].size_bytes == 0 and f["app/empty.py"].line_count == 0
    # every file has a hash, an inventory status and (if not eligible) a reason
    for rec in f.values():
        assert rec.inventory_status == "done"
        assert rec.sha256
        if rec.analysis_eligibility != "eligible":
            assert rec.exclusion_reason


def test_directory_input_and_symlink(cia_home, run_pipeline_for, tmp_path):
    src = tmp_path / "src_dir"
    (src / "proj").mkdir(parents=True)
    (src / "proj" / "pyproject.toml").write_text('[project]\nname = "dirproj"\nversion = "1.0"\n', encoding="utf-8")
    (src / "proj" / "m.py").write_text("print(1)\n", encoding="utf-8")
    try:
        (src / "proj" / "link").symlink_to(tmp_path)
        has_link = True
    except OSError:
        has_link = False
    run_id = run_pipeline_for(src, phases=PHASES)
    f = _files(cia_home, run_id)
    assert f["proj/m.py"].extraction_status == "not_applicable" and f["proj/m.py"].sha256
    if has_link:
        assert f["proj/link"].extraction_status == "blocked"
    p = _projects(cia_home, run_id)
    assert p["proj"].name == "dirproj"


def test_git_status(cia_home, run_pipeline_for, make_zip):
    tracked = {"README.md": "# r\n", "src/a.py": "a = 1\n"}
    files = {f"repo/{k}": v for k, v in tracked.items()}
    files["repo/untracked.py"] = "u = 1\n"
    files.update(_git_repo("repo/", tracked))
    run_id = run_pipeline_for(make_zip(files), phases=PHASES)
    f = _files(cia_home, run_id)
    assert f["repo/src/a.py"].git_status == "tracked"
    assert f["repo/untracked.py"].git_status == "untracked"
    assert f["repo/.git/HEAD"].git_status == "git_internal"
    p = _projects(cia_home, run_id)["repo"]
    git = json.loads(p.git_json)
    assert p.is_git_repo and git["branch"] == "main" and git["head_commit"]
    assert "example.invalid" in json.dumps(git["remotes"])
    assert p.last_activity is not None


# ---------------------------------------------------------------- discovery
def test_discovery_project_types(cia_home, run_pipeline_for, make_zip):
    files = {
        "pf/py-svc/pyproject.toml": '[project]\nname = "py-svc"\nversion = "0.2"\ndescription = "A python service"\n',
        "pf/py-svc/py_svc/main.py": "def main(): pass\n",
        "pf/node-app/package.json": '{"name": "node-app", "version": "1.0.0"}',
        "pf/node-app/index.js": "console.log(1)\n",
        "pf/dotnet/App.sln": 'Project("{X}") = "App", "App\\App.csproj", "{Y}"\nEndProject\n',
        "pf/dotnet/App/App.csproj": '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>net8.0</TargetFramework></PropertyGroup></Project>',
        "pf/dotnet/App/Program.cs": "class P { static void Main() {} }\n",
        "pf/java/pom.xml": "<project><artifactId>java-app</artifactId><version>3.1</version></project>",
        "pf/java/src/main/java/A.java": "class A {}\n",
        "pf/cmake/CMakeLists.txt": "project(x)\n",
        "pf/cmake/sub/CMakeLists.txt": "add_library(y y.c)\n",
        "pf/cmake/sub/y.c": "int y(){return 1;}\n",
        "pf/node-app/node_modules/dep/package.json": '{"name": "dep"}',
    }
    run_id = run_pipeline_for(make_zip(files), phases=PHASES)
    p = _projects(cia_home, run_id)
    assert p["pf/py-svc"].name == "py-svc" and p["pf/py-svc"].stated_description == "A python service"
    assert p["pf/py-svc"].description_source.startswith("pf/py-svc/pyproject.toml")
    assert p["pf/node-app"].name == "node-app" and p["pf/node-app"].manifest_version == "1.0.0"
    assert p["pf/dotnet"].kind == "solution"
    assert p["pf/dotnet/App"].parent_id == p["pf/dotnet"].id and p["pf/dotnet/App"].kind == "module"
    assert p["pf/java"].name == "java-app"
    assert "pf/cmake/sub" not in p  # nested CMake directory is part of one build
    assert "pf/node-app/node_modules/dep" not in p  # vendor manifests are not projects
    uids = [x.uid for x in p.values()]
    assert len(uids) == len(set(uids))
    f = _files(cia_home, run_id)
    assert f["pf/dotnet/App/Program.cs"].project_id == p["pf/dotnet/App"].id
    assert f["pf/cmake/sub/y.c"].project_id == p["pf/cmake"].id


def test_monorepo_and_nested_repositories(cia_home, run_pipeline_for, make_zip):
    files = {
        "mono/package.json": '{"name": "mono", "private": true, "workspaces": ["packages/*"]}',
        "mono/packages/a/package.json": '{"name": "@mono/a"}',
        "mono/packages/a/index.js": "module.exports = 1\n",
        "mono/packages/b/package.json": '{"name": "@mono/b", "dependencies": {"@mono/a": "workspace:*"}}',
        "mono/packages/b/index.js": "require('@mono/a')\n",
    }
    outer = {"README.md": "# outer\n"}
    inner = {"lib.py": "x = 1\n"}
    for k, v in outer.items():
        files[f"repo/{k}"] = v
    files.update(_git_repo("repo/", outer))
    for k, v in inner.items():
        files[f"repo/vendor_lib/{k}"] = v
    files.update(_git_repo("repo/vendor_lib/", inner))
    run_id = run_pipeline_for(make_zip(files), phases=PHASES)
    p = _projects(cia_home, run_id)
    assert p["mono"].kind == "monorepo"
    assert p["mono/packages/a"].parent_id == p["mono"].id and p["mono/packages/a"].kind == "sub_package"
    assert "member of monorepo" in p["mono/packages/b"].relationship_note
    assert p["repo/vendor_lib"].parent_id == p["repo"].id
    assert "nested Git repository" in p["repo/vendor_lib"].relationship_note


def test_unmarked_sources_grouped_with_low_confidence(cia_home, run_pipeline_for, make_zip):
    files = {f"wrapper/scripts/s{i}.php": "<?php echo 1;" for i in range(4)}
    files["wrapper/app/package.json"] = '{"name": "app"}'
    files["wrapper/app/i.js"] = "1\n"
    run_id = run_pipeline_for(make_zip(files), phases=PHASES)
    p = _projects(cia_home, run_id)
    assert p["wrapper/scripts"].kind == "unmarked" and p["wrapper/scripts"].confidence == "low"
    with session_scope(cia_home.database_path) as s:
        langs = s.execute(select(ProjectLanguage).where(ProjectLanguage.run_id == run_id, ProjectLanguage.project_id == p["wrapper/scripts"].id)).scalars().all()
    assert any(l.language == "PHP" and l.file_count == 4 for l in langs)


def test_readme_description_is_quoted_not_invented(cia_home, run_pipeline_for, make_zip):
    files = {
        "x/setup.py": "from setuptools import setup\nsetup(name='xpkg')\n",
        "x/README.md": "# X\n\n[![badge](b.svg)](l)\n\nX converts invoices to PDF.\nIt runs nightly.\n\n## Install\n",
        "y/go.mod": "module example.com/team/yservice\n\ngo 1.22\n",
        "y/main.go": "package main\nfunc main(){}\n",
    }
    run_id = run_pipeline_for(make_zip(files), phases=PHASES)
    p = _projects(cia_home, run_id)
    assert p["x"].stated_description == "X converts invoices to PDF. It runs nightly."
    assert p["x"].description_source == "x/README.md:5-6"
    assert p["y"].name == "yservice" and p["y"].stated_description is None


def test_d365_package_detected(cia_home, run_pipeline_for, make_zip):
    files = {
        "Metadata/CiaxPkg/Descriptor/CiaxModel.xml": "<?xml version=\"1.0\"?><AxModelInfo><Name>CiaxModel</Name><Publisher>Synthetic</Publisher>"
        "<ModuleReferences><string>ApplicationSuite</string></ModuleReferences></AxModelInfo>",
        "Metadata/CiaxPkg/CiaxModel/AxClass/CiaxHelper.xml": "<AxClass><Name>CiaxHelper</Name></AxClass>",
    }
    run_id = run_pipeline_for(make_zip(files), phases=PHASES)
    p = _projects(cia_home, run_id)
    pkg = p["Metadata/CiaxPkg"]
    assert pkg.kind == "d365fo_package"
    models = json.loads(pkg.entry_points_json)["d365"]["models"]
    assert models[0]["Name"] == "CiaxModel" and models[0]["ModuleReferences"] == ["ApplicationSuite"]
    assert _files(cia_home, run_id)["Metadata/CiaxPkg/CiaxModel/AxClass/CiaxHelper.xml"].language == "X++"


def _count_files(settings, run_id):
    from sqlalchemy import func

    with session_scope(settings.database_path) as s:
        return s.execute(select(func.count(FileRecord.id)).where(FileRecord.run_id == run_id)).scalar_one()


def test_walk_releases_write_lock_between_batches(cia_home, run_pipeline_for, tmp_path):
    """Regression: the directory walk must commit each file batch in its own short transaction so the
    write lock is released between batches. Before the fix the whole walk ran inside one open
    transaction, so the per-batch progress/heartbeat write (on a separate connection) blocked and
    eventually failed with 'database is locked' on large trees."""
    import sqlite3

    from cia.inventory.phase import _walk_directory
    from cia.services.context import PipelineContext
    from cia.services.pipeline import ensure_phase_rows

    src = tmp_path / "many"
    src.mkdir()
    for i in range(50):
        (src / f"f{i:02d}.py").write_text("x = 1\n", encoding="utf-8")

    run_id = run_pipeline_for(src, phases=["validation", "extraction"])
    cia_home.analysis.db_batch_size = 10
    ctx = PipelineContext(cia_home, run_id)
    ensure_phase_rows(ctx)
    ctx.current_phase = "inventory"

    db = str(cia_home.database_path)
    results = {"ok": 0, "locked": 0}

    def probe_concurrent_write() -> None:
        # Stand in for the real progress/heartbeat writer, which uses a *separate* connection.
        con = sqlite3.connect(db, timeout=0)
        try:
            con.execute("PRAGMA busy_timeout=1000")
            con.execute("UPDATE analysis_runs SET heartbeat_at=? WHERE id=?", ("2026-01-01T00:00:00", run_id))
            con.commit()
            results["ok"] += 1
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc).lower():
                results["locked"] += 1
            else:
                raise
        finally:
            con.close()

    orig_progress = ctx.progress

    def progress(*a, **k):
        probe_concurrent_write()
        return orig_progress(*a, **k)

    ctx.progress = progress  # type: ignore[method-assign]
    _walk_directory(ctx)

    assert results["ok"] >= 1, "walk never yielded the lock to a concurrent writer"
    assert results["locked"] == 0, "concurrent write hit 'database is locked' — the walk held the lock across batches"
    assert (ctx.outputs_dir / "inventory_walk_complete").exists()
    assert _count_files(cia_home, run_id) == 50


def test_walk_resume_after_interrupted_attempt_is_not_truncated(cia_home, run_pipeline_for, tmp_path):
    """A walk interrupted part-way leaves rows but no completion marker. Re-walking must discard the
    partial rows and register every file exactly once — never skip (truncate) or duplicate them."""
    from cia.inventory.phase import _walk_directory
    from cia.services.context import PipelineContext
    from cia.services.pipeline import ensure_phase_rows

    src = tmp_path / "proj"
    src.mkdir()
    for i in range(5):
        (src / f"f{i}.py").write_text("x = 1\n", encoding="utf-8")

    run_id = run_pipeline_for(src, phases=["validation", "extraction"])
    ctx = PipelineContext(cia_home, run_id)
    ensure_phase_rows(ctx)
    ctx.current_phase = "inventory"

    _walk_directory(ctx)
    marker = ctx.outputs_dir / "inventory_walk_complete"
    assert marker.exists() and _count_files(cia_home, run_id) == 5

    # A second call once complete is a no-op (idempotent) — files are not duplicated.
    _walk_directory(ctx)
    assert _count_files(cia_home, run_id) == 5

    # Simulate a crashed earlier attempt: a stray partial row and no marker.
    with session_scope(cia_home.database_path) as s:
        s.add(FileRecord(run_id=run_id, rel_path="stale/partial.py", filename="partial.py", extraction_status="not_applicable", inventory_status="pending", analysis_status="pending"))
    marker.unlink()

    _walk_directory(ctx)
    assert marker.exists()
    files = _files(cia_home, run_id)
    assert "stale/partial.py" not in files  # partial row cleared
    assert _count_files(cia_home, run_id) == 5  # every real file registered once, no duplicates


def test_readme_source_uses_real_file_name_on_case_insensitive_filesystems(cia_home, run_pipeline_for, make_zip, monkeypatch):
    """Windows regression: Path('readme.md').exists() is True for README.md there, and the guessed lowercase name
    must not end up in the evidence (it would not match the inventoried path)."""
    import pathlib

    real_exists = pathlib.Path.exists

    def case_insensitive_exists(self, *a, **kw):
        if real_exists(self, *a, **kw):
            return True
        parent = self.parent
        return real_exists(parent) and parent.is_dir() and any(c.name.lower() == self.name.lower() for c in parent.iterdir())

    files = {
        "x/setup.py": "from setuptools import setup\nsetup(name='xpkg')\n",
        "x/README.md": "# X\n\nX converts invoices to PDF.\n",
        "y/package.json": '{"name": "y"}',
        "y/ReadMe.Md": "# Y\n\nY sends reminders.\n",
    }
    archive = make_zip(files)
    monkeypatch.setattr(pathlib.Path, "exists", case_insensitive_exists)
    run_id = run_pipeline_for(archive, phases=PHASES)
    p = _projects(cia_home, run_id)
    assert p["x"].readme_path == "x/README.md" and p["x"].description_source == "x/README.md:3-3"
    assert p["y"].readme_path == "y/ReadMe.Md" and p["y"].description_source == "y/ReadMe.Md:3-3"
    inventoried = set(_files(cia_home, run_id))
    assert p["x"].readme_path in inventoried and p["y"].readme_path in inventoried
