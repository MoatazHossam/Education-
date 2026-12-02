"""Manifest and lockfile parsers (small synthetic manifests)."""

from __future__ import annotations

import json

from cia.dependencies import parsers as P


def by_name(res):
    return {d.name: d for d in res.deps}


def test_requirements():
    text = """# comment
requests==2.31.0
flask>=2.0  # web
django[argon2]~=4.2 ; python_version >= "3.8"
-r base.txt
-e git+https://example.org/repo.git#egg=mylib
numpy==1.26.4 \\
    --hash=sha256:abc
pkg @ https://example.org/pkg-1.0.tar.gz
--index-url https://pypi.example.org/simple
"""
    res = P.parse_requirements(text)
    d = by_name(res)
    assert d["requests"].is_pinned and d["requests"].version_spec == "==2.31.0" and d["requests"].line == 2
    assert not d["flask"].is_pinned
    assert d["django"].metadata["extras"] == ["argon2"] and "python_version" in d["django"].metadata["marker"]
    assert d["numpy"].is_pinned and d["numpy"].line == 7
    assert d["mylib"].metadata.get("editable")
    assert res.includes == ["base.txt"]
    assert "pkg" in d


def test_pyproject_pep621_and_poetry():
    text = """
[project]
name = "x"
dependencies = ["httpx>=0.27", "pydantic==2.7.1"]
[project.optional-dependencies]
dev = ["pytest==8.0.0"]
[dependency-groups]
lint = ["ruff==0.5.0"]
[tool.poetry.dependencies]
python = "^3.11"
fastapi = "^0.110"
[tool.poetry.group.test.dependencies]
coverage = {version = "7.4.0"}
"""
    d = by_name(P.parse_pyproject(text))
    assert d["pydantic"].is_pinned and not d["httpx"].is_pinned
    assert d["pytest"].is_dev and d["pytest"].scope == "optional:dev"
    assert d["ruff"].is_dev
    assert "python" not in d and d["fastapi"].version_spec == "^0.110" and not d["fastapi"].is_pinned
    assert d["coverage"].is_dev and d["coverage"].is_pinned


def test_setup_py_is_regex_only():
    text = "from setuptools import setup\nsetup(name='a', install_requires=['click>=8', 'rich==13.7.0'], tests_require=['pytest'])\n"
    d = by_name(P.parse_setup_py(text))
    assert d["rich"].is_pinned and d["pytest"].is_dev and not d["click"].is_pinned


def test_pipfile_and_lock():
    d = by_name(P.parse_pipfile('[packages]\nrequests = "==2.31.0"\nflask = "*"\n[dev-packages]\npytest = "*"\n'))
    assert d["requests"].is_pinned and d["pytest"].is_dev and not d["flask"].is_pinned
    lock = {"default": {"requests": {"version": "==2.31.0"}}, "develop": {"pytest": {"version": "==8.0.0"}}}
    dl = by_name(P.parse_pipfile_lock(json.dumps(lock)))
    assert dl["requests"].resolved_version == "2.31.0" and dl["pytest"].is_dev and dl["requests"].source == "lockfile"


def test_poetry_and_uv_lock():
    d = by_name(P.parse_poetry_lock('[[package]]\nname = "idna"\nversion = "3.7"\ncategory = "main"\n'))
    assert d["idna"].resolved_version == "3.7"
    d2 = by_name(P.parse_uv_lock('version = 1\n[[package]]\nname = "anyio"\nversion = "4.4.0"\nsource = { registry = "https://pypi.org/simple" }\n'))
    assert d2["anyio"].resolved_version == "4.4.0"


def test_package_json_and_lock_v3():
    pkg = {"name": "web", "dependencies": {"lodash": "^4.17.15", "react": "18.2.0", "shared": "file:../shared", "ws": "workspace:*"},
           "devDependencies": {"jest": "^29.0.0"}, "peerDependencies": {"react-dom": ">=18"}}
    d = by_name(P.parse_package_json(json.dumps(pkg, indent=2)))
    assert d["react"].is_pinned and not d["lodash"].is_pinned and d["jest"].is_dev and d["react-dom"].scope == "peer"
    assert d["shared"].metadata.get("local_reference") and d["ws"].metadata.get("local_reference")
    assert d["lodash"].line is not None
    lock = {"lockfileVersion": 3, "packages": {
        "": {"dependencies": {"lodash": "^4.17.15"}},
        "node_modules/lodash": {"version": "4.17.21", "license": "MIT"},
        "node_modules/@scope/util": {"version": "1.0.0", "dev": True},
        "node_modules/lodash/node_modules/inner": {"version": "0.1.0"},
    }}
    dl = by_name(P.parse_package_lock(json.dumps(lock)))
    assert dl["lodash"].resolved_version == "4.17.21" and dl["lodash"].license == "MIT" and dl["lodash"].is_direct
    assert dl["@scope/util"].is_dev
    assert dl["inner"].parent == "lodash" and not dl["inner"].is_direct


def test_package_lock_v1():
    lock = {"lockfileVersion": 1, "dependencies": {"a": {"version": "1.0.0", "dependencies": {"b": {"version": "2.0.0"}}}}}
    d = by_name(P.parse_package_lock(json.dumps(lock)))
    assert d["a"].resolved_version == "1.0.0" and d["b"].parent == "a"


def test_yarn_lock_v1_and_berry():
    v1 = '# yarn lockfile v1\n\n"@babel/core@^7.0.0", "@babel/core@^7.1.0":\n  version "7.24.0"\n  resolved "x"\n\nlodash@^4.17.0:\n  version "4.17.21"\n'
    d = by_name(P.parse_yarn_lock(v1))
    assert d["@babel/core"].resolved_version == "7.24.0" and d["lodash"].resolved_version == "4.17.21"
    berry = '__metadata:\n  version: 6\n\n"lodash@npm:^4.17.0":\n  version: 4.17.21\n  resolution: "lodash@npm:4.17.21"\n\n"app@workspace:.":\n  version: 0.0.0-use.local\n'
    d2 = by_name(P.parse_yarn_lock(berry))
    assert d2["lodash"].resolved_version == "4.17.21" and "app" not in d2


def test_pnpm_lock_versions():
    v6 = "lockfileVersion: '6.0'\npackages:\n  /lodash@4.17.21:\n    resolution: {integrity: x}\n  /@scope/pkg@1.2.3(react@18.2.0):\n    dev: true\n"
    d = by_name(P.parse_pnpm_lock(v6))
    assert d["lodash"].resolved_version == "4.17.21" and d["@scope/pkg"].resolved_version == "1.2.3" and d["@scope/pkg"].is_dev
    v5 = "lockfileVersion: 5.4\npackages:\n  /lodash/4.17.20:\n    dev: false\n  /@types/node/20.1.0:\n    dev: true\n"
    d5 = by_name(P.parse_pnpm_lock(v5))
    assert d5["lodash"].resolved_version == "4.17.20" and d5["@types/node"].resolved_version == "20.1.0"


def test_pom_properties_and_management():
    pom = """<project xmlns="http://maven.apache.org/POM/4.0.0">
  <groupId>com.example</groupId><artifactId>app</artifactId><version>1.0.0</version>
  <properties><log4j.version>2.14.1</log4j.version></properties>
  <dependencyManagement><dependencies>
    <dependency><groupId>org.apache.commons</groupId><artifactId>commons-text</artifactId><version>1.9</version></dependency>
  </dependencies></dependencyManagement>
  <dependencies>
    <dependency><groupId>org.apache.logging.log4j</groupId><artifactId>log4j-core</artifactId><version>${log4j.version}</version></dependency>
    <dependency><groupId>org.apache.commons</groupId><artifactId>commons-text</artifactId></dependency>
    <dependency><groupId>junit</groupId><artifactId>junit</artifactId><version>4.13.2</version><scope>test</scope></dependency>
    <dependency><groupId>com.example</groupId><artifactId>lib</artifactId><version>${project.version}</version></dependency>
  </dependencies>
</project>"""
    d = by_name(P.parse_pom(pom))
    assert d["org.apache.logging.log4j:log4j-core"].version_spec == "2.14.1" and d["org.apache.logging.log4j:log4j-core"].is_pinned
    assert d["org.apache.commons:commons-text"].version_spec == "1.9"
    assert d["junit:junit"].is_dev and d["junit:junit"].scope == "test"
    assert d["com.example:lib"].version_spec == "1.0.0"
    assert d["org.apache.logging.log4j:log4j-core"].line == 8
    assert d["org.apache.commons:commons-text"].line == 9  # the direct dependency, not the managed entry


def test_gradle_notations():
    g = """
ext.jacksonVersion = '2.17.0'
dependencies {
    implementation 'org.springframework.boot:spring-boot-starter-web:3.2.0'
    implementation("com.fasterxml.jackson.core:jackson-databind:$jacksonVersion")
    testImplementation group: 'junit', name: 'junit', version: '4.13.2'
    runtimeOnly 'org.postgresql:postgresql:42.+'
}
"""
    d = by_name(P.parse_gradle(g))
    assert d["org.springframework.boot:spring-boot-starter-web"].is_pinned
    assert d["com.fasterxml.jackson.core:jackson-databind"].version_spec == "2.17.0"
    assert d["junit:junit"].is_dev
    assert not d["org.postgresql:postgresql"].is_pinned


def test_composer_and_lock_licenses():
    cj = {"require": {"php": ">=8.1", "ext-json": "*", "monolog/monolog": "^3.0", "guzzlehttp/guzzle": "7.8.1"}, "require-dev": {"phpunit/phpunit": "^10"}}
    d = by_name(P.parse_composer_json(json.dumps(cj)))
    assert "php" not in d and d["guzzlehttp/guzzle"].is_pinned and d["phpunit/phpunit"].is_dev
    lock = {"packages": [{"name": "monolog/monolog", "version": "3.5.0", "license": ["MIT"]}], "packages-dev": []}
    dl = by_name(P.parse_composer_lock(json.dumps(lock)))
    assert dl["monolog/monolog"].license == "MIT" and dl["monolog/monolog"].resolved_version == "3.5.0"


def test_go_mod():
    text = "module example.com/app\n\ngo 1.22\n\nrequire (\n\tgithub.com/gin-gonic/gin v1.9.1\n\tgolang.org/x/text v0.14.0 // indirect\n)\nrequire github.com/x/y v0.1.0\n"
    res = P.parse_go_mod(text)
    d = by_name(res)
    assert d["github.com/gin-gonic/gin"].resolved_version == "1.9.1" and d["github.com/gin-gonic/gin"].is_direct
    assert not d["golang.org/x/text"].is_direct
    assert "github.com/x/y" in d and res.meta["go_version"] == "1.22"


def test_cargo():
    d = by_name(P.parse_cargo_toml('[package]\nname="a"\n[dependencies]\nserde = "1.0"\ntokio = { version = "=1.36.0", features=["full"] }\nlocal = { path = "../local" }\n[dev-dependencies]\nproptest = "1"\n'))
    assert not d["serde"].is_pinned and d["tokio"].is_pinned and d["proptest"].is_dev and d["local"].metadata["path"] == "../local"
    dl = by_name(P.parse_cargo_lock('version = 3\n[[package]]\nname = "serde"\nversion = "1.0.197"\nsource = "registry+https://github.com/rust-lang/crates.io-index"\n[[package]]\nname = "a"\nversion = "0.1.0"\n'))
    assert dl["serde"].resolved_version == "1.0.197" and "a" not in dl


def test_gemfile_and_lock():
    gf = "source 'https://rubygems.org'\ngem 'rails', '7.1.3'\ngem 'pg', '~> 1.5'\ngroup :development, :test do\n  gem 'rspec-rails'\nend\n"
    d = by_name(P.parse_gemfile(gf))
    assert d["rails"].is_pinned and not d["pg"].is_pinned and d["rspec-rails"].is_dev
    lock = "GEM\n  remote: https://rubygems.org/\n  specs:\n    rails (7.1.3)\n      actionpack (= 7.1.3)\n    pg (1.5.4)\n\nPLATFORMS\n  ruby\n"
    dl = by_name(P.parse_gemfile_lock(lock))
    assert dl["pg"].resolved_version == "1.5.4" and "actionpack" not in dl


def test_csproj_packages_projectrefs_frameworks():
    cs = """<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup><TargetFramework>net6.0</TargetFramework></PropertyGroup>
  <ItemGroup>
    <PackageReference Include="Newtonsoft.Json" Version="12.0.3" />
    <PackageReference Include="Serilog"><Version>3.1.1</Version></PackageReference>
    <PackageReference Include="Central.Pkg" />
    <ProjectReference Include="..\\Shared\\Shared.csproj" />
  </ItemGroup>
</Project>"""
    res = P.parse_msbuild_project(cs)
    d = by_name(res)
    assert d["Newtonsoft.Json"].version_spec == "12.0.3" and d["Serilog"].version_spec == "3.1.1"
    assert d["Central.Pkg"].metadata.get("central_version")
    assert d["../Shared/Shared.csproj"].ecosystem == "project"
    assert d[".NET"].ecosystem == "framework" and d[".NET"].version_spec == "net6.0"
    old = '<Project ToolsVersion="15.0" xmlns="http://schemas.microsoft.com/developer/msbuild/2003"><PropertyGroup><TargetFrameworkVersion>v4.5.2</TargetFrameworkVersion></PropertyGroup></Project>'
    d2 = by_name(P.parse_msbuild_project(old))
    assert d2[".NET Framework"].version_spec == "v4.5.2"


def test_packages_config_and_central_props():
    d = by_name(P.parse_packages_config('<packages><package id="EntityFramework" version="6.2.0" targetFramework="net472" /></packages>'))
    assert d["EntityFramework"].resolved_version == "6.2.0"
    res = P.parse_directory_packages_props('<Project><ItemGroup><PackageVersion Include="Central.Pkg" Version="2.0.0" /></ItemGroup></Project>')
    assert res.meta["central_versions"] == {"central.pkg": "2.0.0"}


def test_parser_dispatch_and_purls():
    assert P.parser_for("requirements-dev.txt")[1] is P.parse_requirements
    assert P.parser_for("dev-requirements.txt")[1] is P.parse_requirements
    assert P.parser_for("package-lock.json")[0] == "lockfile"
    assert P.parser_for("App.csproj")[1] is P.parse_msbuild_project
    assert P.parser_for("README.md") is None
    assert P.is_requirements_dir_file("svc/requirements/base.txt")
    assert P.make_purl("npm", "@scope/pkg", "1.0.0") == "pkg:npm/%40scope/pkg@1.0.0"
    assert P.make_purl("pypi", "Django_Rest", "3.0") == "pkg:pypi/django-rest@3.0"
    assert P.make_purl("maven", "org.a:b", "1.0") == "pkg:maven/org.a/b@1.0"
    assert P.make_purl("nuget", "Newtonsoft.Json", None) == "pkg:nuget/Newtonsoft.Json"
