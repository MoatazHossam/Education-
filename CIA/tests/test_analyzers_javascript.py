"""JavaScript / TypeScript analyzer tests."""

from __future__ import annotations

import time

from cia.analyzers.base import FileTask
from cia.analyzers.javascript import JavaScriptAnalyzer
from cia.core.config import CIASettings

S = CIASettings()


def run(src: str, rel: str = "web/src/server.ts", lang: str = "TypeScript", is_test: bool = False):
    name = rel.rsplit("/", 1)[-1]
    t = FileTask(1, "/unused", rel, name, lang, "source", len(src), "0" * 64, "utf-8", None, is_test)
    return JavaScriptAnalyzer().analyze(src, t, S)


SRC = """const express = require('express');
import axios from "axios";
import { Pool } from 'pg';
const app = express();
const router = express.Router();
// app.get('/commented-out', h)
const s = "app.get('/in-a-string', h)";
app.get('/api/users/:id', async (req, res) => {
  if (req.params.id && req.query.x) { res.send(1) }
  try { await axios.get("https://billing.partner.example.io/v2/charges") } catch (e) {}
});
router.post("/orders", createOrder);
app.use('/v1', router);
function createOrder(req, res) {
  const key = process.env.STRIPE_KEY;
  for (const x of y) { while (z) { } }
  return res.json({ ok: true });
}
export default function App({ title, items }) {
  return <div>{title}</div>;
}
const add = (a, b) => a + b;
class Repo extends Base {
  constructor(db) { super(db); }
  async find(id: string): Promise<User> { return this.db.query("SELECT * FROM users WHERE id = $1", [id]); }
}
interface User { id: string }
const re = /ab{2}c/g;
app.listen(3000);
"""


def test_structure():
    r = run(SRC)
    assert r.method == "pattern"
    by = {(s.kind, s.qualified_name): s for s in r.symbols}
    assert by[("function", "createOrder")].line_start == 14 and by[("function", "createOrder")].line_end == 18
    assert by[("function", "createOrder")].complexity == 3  # for + while + 1
    assert by[("function", "App")].line_start == 19  # destructured params kept the signature
    assert ("class", "Repo") in by and ("method", "Repo.find") in by and ("method", "Repo.constructor") in by
    assert ("interface", "User") in by
    assert any(s.name == "add" and s.metadata.get("arrow_expression") for s in r.symbols)


def test_routes_ignore_comments_and_strings():
    r = run(SRC)
    eps = {c.name: c for c in r.components if c.kind == "endpoint"}
    assert "GET /api/users/:id" in eps and eps["GET /api/users/:id"].line == 8
    assert "POST /orders" in eps and "MOUNT /v1" in eps
    assert not any("commented-out" in n or "in-a-string" in n for n in eps)


def test_imports_integrations_db_config_entry():
    r = run(SRC)
    mods = {(i.module, i.kind) for i in r.imports}
    assert ("express", "require") in mods and ("axios", "import") in mods and ("pg", "import") in mods
    hosts = {c.name for c in r.components if c.kind == "integration"}
    assert "billing.partner.example.io" in hosts
    assert any(c.kind == "db_access" and c.name == "PostgreSQL (pg)" for c in r.components)
    assert any(c.kind == "db_access" and c.name == "raw SQL" for c in r.components)
    assert {c.name for c in r.components if c.kind == "config_ref"} == {"STRIPE_KEY"}
    assert any(c.kind == "entry_point" and c.line == 29 for c in r.components)
    assert r.metrics["swallowed_exceptions"] == 1 and any(q.rule_id == "JS-EMPTY-CATCH" for q in r.quality)


def test_nest_and_next_routes():
    nest = """import { Controller, Get, Post } from '@nestjs/common';
@Controller('orders')
export class OrdersController {
  @Get(':id')
  findOne() { return 1 }
  @Post()
  create() { return 2 }
}
"""
    r = run(nest, rel="api/orders.controller.ts")
    eps = {c.name for c in r.components if c.kind == "endpoint"}
    assert "GET /orders/:id" in eps and "POST /orders" in eps
    nxt = "export async function GET(req) { return Response.json({}) }\nexport async function POST(req) { return 1 }\n"
    r = run(nxt, rel="web/app/api/users/route.ts")
    eps = {c.name for c in r.components if c.kind == "endpoint"}
    assert {"GET /api/users", "POST /api/users"} <= eps


def test_vue_single_file_component():
    vue = """<template><div @click="go">{{ x }}</div></template>
<script>
import axios from 'axios';
export default {
  methods: { go() { return axios.get('/api/x') } }
}
</script>
<style>.a { color: red }</style>
"""
    r = run(vue, rel="web/src/A.vue", lang="Vue")
    assert any(i.module == "axios" and i.line == 3 for i in r.imports)
    assert any(s.name == "go" for s in r.symbols)


def test_tests_detected():
    src = "import { describe, it, expect } from 'vitest';\ndescribe('math', () => {\n  it('adds', () => { expect(1).toBe(1) });\n  test('subs', () => {});\n});\n"
    r = run(src, rel="web/src/math.test.ts", is_test=True)
    assert r.metrics["test_count"] == 2
    assert "vitest" in r.metrics["test_frameworks"]


def test_minified_line_is_capped_and_marked_partial():
    src = "var a=1;" * 2000 + "\nfunction ok(){return 1}\n"
    r = run(src, rel="web/vendor.js", lang="JavaScript")
    assert r.partial and any("truncated" in n for n in r.notes)


def test_performance_5000_lines():
    block = "function f{n}(a, b) {{\n  if (a && b) {{ return a; }}\n  for (const x of b) {{ console.log(x) }}\n  return fetch('https://api.example-host.net/x');\n}}\n"
    src = "".join(block.format(n=i) for i in range(1000))
    t0 = time.perf_counter()
    r = run(src, rel="web/big.js", lang="JavaScript")
    assert time.perf_counter() - t0 < 5.0
    assert sum(1 for s in r.symbols if s.kind == "function") == 1000
