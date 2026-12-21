"""Tests for same-file cross-function JS/TS taint (cia.security.taint_js)."""

from __future__ import annotations

from cia.security.taint_js import analyze_js_taint


def _cats(code: str) -> set[str]:
    return {r.category for r in analyze_js_taint(code)}


def _flows(code: str) -> set[str]:
    return {r.metadata.get("flow_kind") for r in analyze_js_taint(code)}


# ------------------------------------------------------------------ true positives
def test_cross_function_command_injection():
    code = (
        "const { exec } = require('child_process');\n"
        "function runCmd(name){ exec('ping ' + name); }\n"
        "app.get('/p',(req,res)=>{ const host=req.query.host; runCmd(host); });"
    )
    assert "command_injection" in _cats(code)
    assert "argument_to_sink" in _flows(code)


def test_same_function_sql_injection():
    code = "app.get('/u',(req,res)=>{ const id=req.query.id; db.query(`SELECT * FROM users WHERE id = ${id}`); });"
    recs = analyze_js_taint(code)
    assert any(r.category == "sql_injection" and r.metadata["flow_kind"] == "same_function" for r in recs)


def test_cross_function_ssrf():
    code = "async function callOut(u){ return fetch(u); }\napp.get('/f',async(req,res)=>{ await callOut(req.query.url); });"
    assert "ssrf" in _cats(code)


def test_two_hop_resolves_family_transitively():
    code = (
        "const cp=require('child_process');\n"
        "function a(x){ return b(x); }\n"
        "function b(y){ cp.execSync(y); }\n"
        "app.post('/r',(req,res)=>{ a(req.body.cmd); });"
    )
    # the finding at the call site must be command_injection (b's sink), not the fallback code_injection
    assert _cats(code) == {"command_injection"}


def test_return_flow_source_through_helper():
    code = (
        "function getName(req){ return req.query.name; }\n"
        "app.get('/g',(req,res)=>{ const n=getName(req); db.query('SELECT '+n); });"
    )
    assert "sql_injection" in _cats(code)


def test_typescript_type_annotations_do_not_break_flow():
    code = (
        "import { execSync } from 'child_process';\n"
        "function run(cmd: string): Buffer { return execSync(cmd); }\n"
        "export function h(req: Request, res: Response): void { const c: string = 'ls ' + req.params.dir; run(c); }"
    )
    assert "command_injection" in _cats(code)


# ------------------------------------------------------------------ true negatives (no false positives)
def test_safe_parameterized_query():
    code = "app.get('/u',(req,res)=>{ const id=req.query.id; db.query('SELECT * FROM users WHERE id = ?', [id]); });"
    assert analyze_js_taint(code) == []


def test_safe_parameterized_via_helper():
    code = (
        "function q(id){ return db.query('SELECT * FROM t WHERE id = ?', [id]); }\n"
        "app.get('/u',(req,res)=>{ q(req.query.id); });"
    )
    assert analyze_js_taint(code) == []


def test_safe_numeric_sanitizer_same_function():
    code = "app.get('/u',(req,res)=>{ const id=Number(req.query.id); db.query(`SELECT * FROM t WHERE id=${id}`); });"
    assert analyze_js_taint(code) == []


def test_safe_numeric_sanitizer_cross_function():
    code = (
        "function run(n){ const { exec }=require('child_process'); exec('sleep '+n); }\n"
        "app.get('/s',(req,res)=>{ run(parseInt(req.query.n)); });"
    )
    assert analyze_js_taint(code) == []


def test_safe_static_url():
    code = "async function callOut(u){ return fetch(u); }\napp.get('/f',async(req,res)=>{ await callOut('https://api.internal/health'); });"
    assert analyze_js_taint(code) == []


def test_safe_literal_argument():
    code = "function runCmd(name){ const { exec }=require('child_process'); exec('ping ' + name); }\nrunCmd('localhost');"
    assert analyze_js_taint(code) == []


def test_regexp_exec_is_not_a_command_sink():
    # RegExp.prototype.exec must never be mistaken for child_process.exec
    code = "app.get('/x',(req,res)=>{ const q=req.query.q; const m=/ab+c/.exec(q); });"
    assert analyze_js_taint(code) == []


def test_tainted_var_name_inside_a_string_literal_is_not_a_flow():
    # the var name `id` appears inside the SQL text but the value bound is a parameter -> safe
    code = "app.get('/u',(req,res)=>{ const id=req.query.id; db.query('SELECT * FROM users WHERE id = ?', [id]); });"
    assert analyze_js_taint(code) == []


def test_no_source_no_findings():
    code = "function f(a){ return db.query('SELECT * FROM t WHERE x = ' + a); }\nf('constant');"
    assert analyze_js_taint(code) == []


def test_allowlist_strip_is_safe():
    # stripping every character outside an allow-list constrains the value -> no command-injection flow
    code = (
        "const { exec } = require('child_process');\n"
        "function h(req) {\n"
        "  const id = req.query.id.replace(/[^0-9]/g, '');\n"
        "  exec('ping -c ' + id);\n"
        "}\n"
    )
    assert analyze_js_taint(code) == []


def test_denylist_replace_is_not_a_sanitiser():
    # a deny-list replace (no caret) does not constrain the value -> still flagged
    code = (
        "const { exec } = require('child_process');\n"
        "function h(req) {\n"
        "  const cmd = req.query.cmd.replace(/[0-9]/g, '');\n"
        "  exec('ping ' + cmd);\n"
        "}\n"
    )
    assert "command_injection" in _cats(code)


def test_empty_and_parse_safe():
    assert analyze_js_taint("") == []
    assert analyze_js_taint("const x = ;;; {{{ broken") == []  # never raises
