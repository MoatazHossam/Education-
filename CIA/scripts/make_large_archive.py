"""Generate a large, representative SYNTHETIC portfolio archive for scale testing.

Usage (PowerShell):
    .venv\\Scripts\\python.exe scripts\\make_large_archive.py --out D:\\cia-test\\large.zip --projects 200 --binary-mb 1200

Content: N projects in five ecosystems (Python, Node, C#, Java, PHP) with manifests, sources, tests,
READMEs, some vendored node_modules trees, a few near-copies (versions) and copied shared folders,
plus incompressible binary assets to reach the requested size. Deterministic (seeded). No real code.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import time
import zipfile
from pathlib import Path

WORDS = ("order invoice customer item stock payment ledger account report user session cart price tax "
         "shipment warehouse supplier contract budget asset employee payroll ticket audit").split()


def ident(rng: random.Random) -> str:
    return rng.choice(WORDS) + "_" + rng.choice(WORDS) + str(rng.randint(0, 999))


def py_file(rng: random.Random, n: int) -> str:
    out = ["import os", "import logging", "from typing import Any", "", "log = logging.getLogger(__name__)", ""]
    for _ in range(n):
        name = ident(rng)
        out.append(f"def {name}(data: dict[str, Any], limit: int = {rng.randint(1, 99)}) -> list:")
        out.append("    result = []")
        out.append("    for key, value in data.items():")
        out.append(f"        if value and len(str(value)) > {rng.randint(1, 20)}:")
        out.append("            result.append((key, value))")
        out.append(f"        elif key.startswith('{rng.choice(WORDS)}'):")
        out.append("            log.info('skip %s', key)")
        out.append("    return result[:limit]")
        out.append("")
    return "\n".join(out)


def js_file(rng: random.Random, n: int) -> str:
    out = ["const axios = require('axios');", ""]
    for _ in range(n):
        name = ident(rng)
        out.append(f"async function {name}(req, res) {{")
        out.append(f"  const r = await axios.get('https://api.example.com/{rng.choice(WORDS)}/' + req.params.id);")
        out.append(f"  if (r.status !== 200) {{ return res.status(502).json({{ error: '{rng.choice(WORDS)}' }}); }}")
        out.append("  return res.json(r.data);")
        out.append("}")
        out.append("")
    out.append("module.exports = {};")
    return "\n".join(out)


def cs_file(rng: random.Random, n: int, ns: str) -> str:
    out = ["using System;", "using System.Collections.Generic;", "", f"namespace {ns}", "{", f"    public class {ident(rng).title().replace('_', '')}", "    {"]
    for _ in range(n):
        name = ident(rng).title().replace("_", "")
        out.append(f"        public int {name}(List<int> values)")
        out.append("        {")
        out.append("            var total = 0;")
        out.append("            foreach (var v in values) { if (v > " + str(rng.randint(0, 50)) + ") { total += v; } }")
        out.append("            return total;")
        out.append("        }")
    out += ["    }", "}"]
    return "\n".join(out)


def java_file(rng: random.Random, n: int, pkg: str, cls: str) -> str:
    out = [f"package {pkg};", "", "import java.util.List;", "", f"public class {cls} {{"]
    for _ in range(n):
        name = ident(rng).replace("_", "")
        out.append(f"    public int {name}(List<Integer> values) {{")
        out.append("        int total = 0;")
        out.append("        for (int v : values) { if (v > " + str(rng.randint(0, 50)) + ") { total += v; } }")
        out.append("        return total;")
        out.append("    }")
    out.append("}")
    return "\n".join(out)


def php_file(rng: random.Random, n: int) -> str:
    out = ["<?php", "namespace App;", ""]
    for _ in range(n):
        name = ident(rng)
        out.append(f"function {name}(array $rows): int {{")
        out.append("    $t = 0;")
        out.append("    foreach ($rows as $r) { if ($r > " + str(rng.randint(0, 50)) + ") { $t += $r; } }")
        out.append("    return $t;")
        out.append("}")
    return "\n".join(out)


def project_files(rng: random.Random, kind: str, name: str, nfiles: int) -> dict[str, str]:
    files: dict[str, str] = {"README.md": f"# {name}\n\nSynthetic {kind} project generated for CIA scale testing.\n"}
    if kind == "python":
        files["pyproject.toml"] = f'[project]\nname = "{name}"\nversion = "1.{rng.randint(0, 9)}.0"\ndependencies = ["requests==2.31.0", "flask>=2.0"]\n'
        for i in range(nfiles):
            files[f"{name.replace('-', '_')}/module_{i}.py"] = py_file(rng, rng.randint(3, 25))
        for i in range(max(1, nfiles // 10)):
            files[f"tests/test_module_{i}.py"] = f"def test_{i}():\n    assert {i} == {i}\n"
    elif kind == "node":
        files["package.json"] = json.dumps({"name": name, "version": "2.0.0", "dependencies": {"express": "^4.18.2", "axios": "^1.6.0"}}, indent=2)
        for i in range(nfiles):
            files[f"src/handlers/h{i}.js"] = js_file(rng, rng.randint(3, 20))
        if rng.random() < 0.3:
            for i in range(rng.randint(200, 1200)):
                files[f"node_modules/pkg{i % 97}/lib/f{i}.js"] = f"module.exports = {i};\n"
    elif kind == "csharp":
        ns = name.replace("-", ".").title()
        files[f"{name}.csproj"] = '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><TargetFramework>net8.0</TargetFramework></PropertyGroup>' \
                                  '<ItemGroup><PackageReference Include="Newtonsoft.Json" Version="13.0.3" /></ItemGroup></Project>'
        for i in range(nfiles):
            files[f"Services/Service{i}.cs"] = cs_file(rng, rng.randint(3, 20), ns)
    elif kind == "java":
        files["pom.xml"] = f"<project><modelVersion>4.0.0</modelVersion><groupId>com.example</groupId><artifactId>{name}</artifactId><version>1.0</version></project>"
        for i in range(nfiles):
            files[f"src/main/java/com/example/svc/Svc{i}.java"] = java_file(rng, rng.randint(3, 20), "com.example.svc", f"Svc{i}")
    else:
        files["composer.json"] = json.dumps({"name": f"example/{name}", "require": {"php": ">=8.1"}})
        for i in range(nfiles):
            files[f"src/f{i}.php"] = php_file(rng, rng.randint(3, 20))
    return files


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--projects", type=int, default=200)
    ap.add_argument("--min-files", type=int, default=20)
    ap.add_argument("--max-files", type=int, default=400)
    ap.add_argument("--binary-mb", type=int, default=1000, help="incompressible binary assets to add (MiB)")
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args()
    rng = random.Random(a.seed)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    nfiles = 0
    kinds = ["python", "node", "csharp", "java", "php"]
    copies: list[tuple[str, dict[str, str]]] = []
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, allowZip64=True, compresslevel=6) as zf:
        for p in range(a.projects):
            kind = kinds[p % len(kinds)]
            name = f"{kind}-app-{p:03d}"
            files = project_files(rng, kind, name, rng.randint(a.min_files, a.max_files))
            if p % 25 == 0:
                copies.append((name, files))
            for rel, content in files.items():
                zf.writestr(f"portfolio/{name}/{rel}", content)
                nfiles += 1
        # versions: near copies of some projects with a few changed files
        for name, files in copies:
            for rel, content in files.items():
                if rng.random() < 0.1:
                    content = content + "\n# changed in v2\n"
                zf.writestr(f"portfolio/{name}-v2/{rel}", content)
                nfiles += 1
        # binary assets (incompressible, stored)
        remaining = a.binary_mb * 1024 * 1024
        i = 0
        while remaining > 0:
            size = min(remaining, rng.choice([1, 2, 5, 8, 16]) * 1024 * 1024)
            info = zipfile.ZipInfo(f"portfolio/assets/blob_{i:04d}.bin")
            info.compress_type = zipfile.ZIP_STORED
            with zf.open(info, "w", force_zip64=True) as fh:
                left = size
                while left > 0:
                    chunk = os.urandom(min(left, 4 * 1024 * 1024))
                    fh.write(chunk)
                    left -= len(chunk)
            remaining -= size
            nfiles += 1
            i += 1
    print(json.dumps({"archive": str(out), "bytes": out.stat().st_size, "entries": nfiles, "seconds": round(time.time() - t0, 1)}))


if __name__ == "__main__":
    main()
