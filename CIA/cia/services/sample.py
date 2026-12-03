"""Synthetic sample archives (deliverable: "sample synthetic test archive").

Everything here is invented for demonstration and testing. Credential-looking strings are assembled at
runtime from fragments, are not valid for any service, and exist only so the detectors have something
to find. Nothing here is copied from a real code base.
"""

from __future__ import annotations

import hashlib
import io
import struct
import time
import zipfile
from pathlib import Path


def build_git_index(paths: list[str]) -> bytes:
    """Minimal valid Git index (version 2) listing ``paths`` as tracked."""
    entries = b""
    for p in sorted(paths):
        name = p.encode("utf-8")
        fixed = struct.pack(">10I", 0, 0, 0, 0, 0, 0, 0o100644, 0, 0, 0) + hashlib.sha1(name).digest() + struct.pack(">H", min(len(name), 0xFFF))
        entry = fixed + name
        pad = 8 - (len(entry) % 8)
        entries += entry + b"\x00" * pad
    body = b"DIRC" + struct.pack(">II", 2, len(paths)) + entries
    return body + hashlib.sha1(body).digest()


def _git_repo(prefix: str, files: dict[str, str], branch: str = "main", ts: int = 1_700_000_000) -> dict[str, bytes | str]:
    head_sha = hashlib.sha1(prefix.encode()).hexdigest()
    out: dict[str, bytes | str] = {
        f"{prefix}.git/HEAD": f"ref: refs/heads/{branch}\n",
        f"{prefix}.git/config": "[core]\n\trepositoryformatversion = 0\n\tbare = false\n[remote \"origin\"]\n\turl = https://git.example.invalid/team/"
        + prefix.strip("/").split("/")[-1] + ".git\n",
        f"{prefix}.git/refs/heads/{branch}": head_sha + "\n",
        f"{prefix}.git/logs/HEAD": f"0000000000000000000000000000000000000000 {head_sha} Dev <dev@example.invalid> {ts} +0200\tcommit (initial): synthetic\n",
        f"{prefix}.git/index": build_git_index(list(files)),
    }
    return out


def _fake(*parts: str) -> str:
    return "".join(parts)


def portfolio_files() -> dict[str, bytes | str]:
    F: dict[str, bytes | str] = {}
    pw = _fake("Demo", "-Only-", "Pa55", "word!")
    root = "portfolio/"

    # 1. Python inventory API (Flask) with a synthetic git repository
    inv = {
        "README.md": "# Inventory API\n\nSynthetic warehouse inventory service used to demonstrate CIA. It exposes REST endpoints for items and stock levels.\n",
        "requirements.txt": "flask==2.0.1\nrequests==2.25.0\nPyYAML==5.3\nSQLAlchemy>=1.4\npsycopg2-binary\n",
        "app/__init__.py": "",
        "app/main.py": (
            "import os\nimport logging\nfrom flask import Flask, jsonify, request\nfrom app.services.stock import StockService\nfrom app.db import get_session\n\n"
            "app = Flask(__name__)\nlog = logging.getLogger(__name__)\nDB_URL = os.environ.get('DATABASE_URL')\n\n"
            "@app.route('/api/items', methods=['GET'])\ndef list_items():\n    return jsonify(StockService(get_session()).all_items())\n\n"
            "@app.route('/api/items/<int:item_id>', methods=['GET'])\ndef get_item(item_id):\n    svc = StockService(get_session())\n    item = svc.find(item_id)\n"
            "    if item is None:\n        return jsonify({'error': 'not found'}), 404\n    return jsonify(item)\n\n"
            "@app.route('/api/search')\ndef search():\n    term = request.args.get('q', '')\n    return jsonify(StockService(get_session()).search(term))\n\n"
            "if __name__ == '__main__':\n    app.run(debug=True)\n"
        ),
        "app/db.py": (
            "import sqlite3\nfrom sqlalchemy import create_engine\n\n"
            f"ADMIN_PASSWORD = \"{pw}\"\n\n"
            "def get_session():\n    return sqlite3.connect('inventory.db')\n"
        ),
        "app/services/__init__.py": "",
        "app/services/stock.py": (
            "import requests\nimport yaml\n\n\nclass StockService:\n    def __init__(self, conn):\n        self.conn = conn\n\n"
            "    def all_items(self):\n        return self.conn.execute('SELECT id, name FROM items').fetchall()\n\n"
            "    def find(self, item_id):\n        cur = self.conn.execute('SELECT id, name FROM items WHERE id = ?', (item_id,))\n        return cur.fetchone()\n\n"
            "    def search(self, term):\n        # potential SQL injection (synthetic example)\n        return self.conn.execute(f\"SELECT * FROM items WHERE name LIKE '%{term}%'\").fetchall()\n\n"
            "    def reorder(self, item, qty, supplier, urgent, warehouse):\n        if qty <= 0:\n            return None\n        if urgent and warehouse:\n"
            "            for w in warehouse:\n                if w.get('active'):\n                    if w.get('stock', 0) < qty:\n                        if supplier:\n"
            "                            return requests.post('https://supplier.example.com/api/orders', json={'item': item, 'qty': qty}, timeout=10)\n"
            "        elif qty > 100:\n            return 'bulk'\n        return None\n\n"
            "    def load_rules(self, text):\n        return yaml.load(text)\n"
        ),
        "app/models.py": "from sqlalchemy import Column, Integer, String\nfrom sqlalchemy.orm import declarative_base\n\nBase = declarative_base()\n\n\nclass Item(Base):\n    __tablename__ = 'items'\n    id = Column(Integer, primary_key=True)\n    name = Column(String(200))\n",
        "tests/test_stock.py": "from app.services.stock import StockService\n\n\ndef test_reorder_rejects_zero():\n    assert StockService(None).reorder('x', 0, None, False, None) is None\n",
        "Dockerfile": "FROM python:latest\nWORKDIR /app\nCOPY . .\nRUN pip install -r requirements.txt\nCMD [\"python\", \"-m\", \"app.main\"]\n",
        "common/text_utils.py": "def slugify(text):\n    out = []\n    for ch in text.lower():\n        if ch.isalnum():\n            out.append(ch)\n        elif out and out[-1] != '-':\n            out.append('-')\n    return ''.join(out).strip('-')\n\n\ndef truncate(text, n):\n    return text if len(text) <= n else text[: n - 1] + '...'\n",
        "common/dates.py": "from datetime import datetime\n\n\ndef iso(dt: datetime) -> str:\n    return dt.replace(microsecond=0).isoformat()\n\n\ndef parse(text: str) -> datetime:\n    return datetime.fromisoformat(text)\n",
        "common/__init__.py": "",
    }
    for k, v in inv.items():
        F[root + "inventory-api/" + k] = v
    F.update(_git_repo(root + "inventory-api/", inv))

    # 2. A later version of the same product (near copy, a few changes) -> "likely versions"
    inv2 = dict(inv)
    inv2["README.md"] = "# Inventory API v2\n\nSecond generation of the synthetic inventory service with pagination.\n"
    inv2["requirements.txt"] = "flask==2.3.3\nrequests==2.31.0\nPyYAML==6.0.1\nSQLAlchemy>=2.0\npsycopg2-binary\n"
    inv2["app/db.py"] = "import os\nimport sqlite3\n\n\ndef get_session():\n    return sqlite3.connect(os.environ.get('INVENTORY_DB', 'inventory.db'))\n"
    inv2["app/main.py"] = str(inv["app/main.py"]).replace("app.run(debug=True)", "app.run()")
    for k, v in inv2.items():
        F[root + "inventory-api-v2/" + k] = v

    # 3. Node/Express web portal (shares the 'common' folder idea via identical JS utils copied elsewhere)
    F[root + "web-portal/package.json"] = (
        '{\n  "name": "web-portal",\n  "version": "1.4.0",\n  "description": "Synthetic customer web portal (demo)",\n  "main": "src/server.js",\n'
        '  "scripts": {"start": "node src/server.js", "test": "jest"},\n  "dependencies": {"express": "^4.17.1", "axios": "0.21.0", "lodash": "4.17.15", "jsonwebtoken": "^9.0.0"},\n'
        '  "devDependencies": {"jest": "^29.0.0"}\n}\n'
    )
    F[root + "web-portal/package-lock.json"] = (
        '{\n  "name": "web-portal",\n  "lockfileVersion": 2,\n  "packages": {\n    "": {"name": "web-portal", "version": "1.4.0"},\n'
        '    "node_modules/express": {"version": "4.17.1"},\n    "node_modules/axios": {"version": "0.21.0"},\n    "node_modules/lodash": {"version": "4.17.15"},\n'
        '    "node_modules/jsonwebtoken": {"version": "9.0.0"},\n    "node_modules/jest": {"version": "29.0.0", "dev": true}\n  }\n}\n'
    )
    F[root + "web-portal/src/server.js"] = (
        "const express = require('express');\nconst axios = require('axios');\nconst { orders } = require('./routes/orders');\nconst { slugify } = require('./lib/strings');\n\n"
        "const app = express();\napp.use(express.json());\n\napp.get('/health', (req, res) => res.send('ok'));\napp.get('/api/customers/:id', async (req, res) => {\n"
        "  const r = await axios.get(`https://crm.example.com/api/customers/${req.params.id}`);\n  res.json(r.data);\n});\napp.use('/api/orders', orders);\n\n"
        "app.listen(process.env.PORT || 3000, () => console.log('listening'));\n"
    )
    F[root + "web-portal/src/routes/orders.js"] = (
        "const express = require('express');\nconst { exec } = require('child_process');\nconst orders = express.Router();\n\n"
        "orders.get('/', (req, res) => res.json([]));\norders.post('/', (req, res) => {\n  if (!req.body || !req.body.items) {\n    return res.status(400).json({ error: 'items required' });\n  }\n"
        "  res.status(201).json({ id: 1 });\n});\norders.get('/export/:name', (req, res) => {\n  exec('zip /tmp/out.zip ' + req.params.name, () => res.send('done'));\n});\n\nmodule.exports = { orders };\n"
    )
    F[root + "web-portal/src/lib/strings.js"] = (
        "function slugify(text) {\n  return text.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/(^-|-$)/g, '');\n}\n\n"
        "function truncate(text, n) {\n  return text.length <= n ? text : text.slice(0, n - 1) + '...';\n}\n\n"
        "function titleCase(text) {\n  return text.split(' ').map((w) => w.charAt(0).toUpperCase() + w.slice(1)).join(' ');\n}\n\nmodule.exports = { slugify, truncate, titleCase };\n"
    )
    F[root + "web-portal/src/lib/numbers.js"] = "function clamp(v, lo, hi) {\n  return Math.min(hi, Math.max(lo, v));\n}\n\nfunction pct(a, b) {\n  return b ? (100 * a) / b : 0;\n}\n\nmodule.exports = { clamp, pct };\n"
    F[root + "web-portal/src/lib/README.md"] = "Shared string and number helpers (synthetic).\n"
    F[root + "web-portal/test/orders.test.js"] = "const { orders } = require('../src/routes/orders');\n\ntest('router exists', () => {\n  expect(orders).toBeDefined();\n});\n"
    F[root + "web-portal/node_modules/lodash/package.json"] = '{"name": "lodash", "version": "4.17.15", "license": "MIT"}\n'
    F[root + "web-portal/node_modules/lodash/lodash.js"] = "/* vendored copy placeholder (synthetic) */\nmodule.exports = {};\n"

    # 4. Admin dashboard: contains an identical copy of web-portal/src/lib (shared component)
    F[root + "admin-dashboard/package.json"] = '{\n  "name": "admin-dashboard",\n  "version": "0.3.0",\n  "dependencies": {"express": "^4.18.2", "pg": "^8.11.0"}\n}\n'
    for name in ("strings.js", "numbers.js", "README.md"):
        F[root + f"admin-dashboard/src/lib/{name}"] = F[root + f"web-portal/src/lib/{name}"]
    F[root + "admin-dashboard/src/app.js"] = (
        "const express = require('express');\nconst { Pool } = require('pg');\nconst { slugify } = require('./lib/strings');\nconst app = express();\nconst pool = new Pool();\n\n"
        "app.get('/admin/users', async (req, res) => {\n  const r = await pool.query('SELECT id, email FROM users WHERE name = ' + req.query.name);\n  res.json(r.rows);\n});\n\n"
        "app.listen(8080);\n"
    )

    # 5. C# billing service
    F[root + "billing-service/Billing.sln"] = (
        "Microsoft Visual Studio Solution File, Format Version 12.00\n"
        'Project("{FAE04EC0-301F-11D3-BF4B-00C04F79EFBC}") = "Billing.Api", "Billing.Api\\Billing.Api.csproj", "{11111111-1111-1111-1111-111111111111}"\nEndProject\n'
        'Project("{FAE04EC0-301F-11D3-BF4B-00C04F79EFBC}") = "Billing.Core", "Billing.Core\\Billing.Core.csproj", "{22222222-2222-2222-2222-222222222222}"\nEndProject\n'
    )
    F[root + "billing-service/Billing.Api/Billing.Api.csproj"] = (
        '<Project Sdk="Microsoft.NET.Sdk.Web">\n  <PropertyGroup>\n    <TargetFramework>net6.0</TargetFramework>\n    <Description>Synthetic billing API</Description>\n  </PropertyGroup>\n'
        '  <ItemGroup>\n    <PackageReference Include="Newtonsoft.Json" Version="12.0.1" />\n    <PackageReference Include="Microsoft.EntityFrameworkCore.SqlServer" Version="6.0.0" />\n'
        '    <PackageReference Include="Serilog.AspNetCore" Version="6.0.1" />\n  </ItemGroup>\n  <ItemGroup>\n    <ProjectReference Include="..\\Billing.Core\\Billing.Core.csproj" />\n  </ItemGroup>\n</Project>\n'
    )
    F[root + "billing-service/Billing.Core/Billing.Core.csproj"] = '<Project Sdk="Microsoft.NET.Sdk">\n  <PropertyGroup>\n    <TargetFramework>net6.0</TargetFramework>\n  </PropertyGroup>\n</Project>\n'
    F[root + "billing-service/Billing.Core/Invoice.cs"] = (
        "namespace Billing.Core\n{\n    public class Invoice\n    {\n        public int Id { get; set; }\n        public decimal Amount { get; set; }\n\n"
        "        public decimal Total(decimal taxRate)\n        {\n            if (taxRate < 0) { throw new System.ArgumentException(\"tax\"); }\n            return Amount * (1 + taxRate);\n        }\n    }\n}\n"
    )
    F[root + "billing-service/Billing.Api/Program.cs"] = (
        "using Billing.Core;\nusing Microsoft.AspNetCore.Builder;\n\nvar builder = WebApplication.CreateBuilder(args);\nvar app = builder.Build();\n"
        "app.MapGet(\"/api/health\", () => \"ok\");\napp.Run();\n"
    )
    F[root + "billing-service/Billing.Api/Controllers/InvoicesController.cs"] = (
        "using System.Data.SqlClient;\nusing Microsoft.AspNetCore.Mvc;\nusing Microsoft.AspNetCore.Authorization;\nusing Billing.Core;\n\nnamespace Billing.Api.Controllers\n{\n"
        "    [ApiController]\n    [Route(\"api/[controller]\")]\n    [Authorize]\n    public class InvoicesController : ControllerBase\n    {\n"
        "        [HttpGet(\"{id}\")]\n        public IActionResult Get(int id)\n        {\n            return Ok(new Invoice { Id = id });\n        }\n\n"
        "        [HttpGet(\"by-customer\")]\n        public IActionResult ByCustomer(string customer)\n        {\n"
        "            using var conn = new SqlConnection(\"Server=db;Database=billing;Integrated Security=true\");\n"
        "            var cmd = new SqlCommand(\"SELECT * FROM Invoices WHERE Customer = '\" + customer + \"'\", conn);\n            return Ok();\n        }\n    }\n}\n"
    )
    F[root + "billing-service/Billing.Api/appsettings.json"] = (
        '{\n  "ConnectionStrings": {\n    "Billing": "Server=sql.example.invalid;Database=billing;User Id=billing_app;Password=' + _fake("Bill", "ing", "-Demo-", "2024") + ';"\n  },\n'
        '  "Logging": {"LogLevel": {"Default": "Information"}}\n}\n'
    )

    # 6. Java Spring legacy CRM (pom with an advisory-matching log4j version)
    F[root + "legacy-crm/pom.xml"] = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<project xmlns="http://maven.apache.org/POM/4.0.0">\n  <modelVersion>4.0.0</modelVersion>\n  <groupId>com.example</groupId>\n'
        '  <artifactId>legacy-crm</artifactId>\n  <version>2.1.0</version>\n  <description>Synthetic legacy CRM</description>\n  <properties>\n    <log4j.version>2.14.1</log4j.version>\n  </properties>\n'
        '  <dependencies>\n    <dependency>\n      <groupId>org.springframework.boot</groupId>\n      <artifactId>spring-boot-starter-web</artifactId>\n      <version>2.5.0</version>\n    </dependency>\n'
        '    <dependency>\n      <groupId>org.apache.logging.log4j</groupId>\n      <artifactId>log4j-core</artifactId>\n      <version>${log4j.version}</version>\n    </dependency>\n'
        '    <dependency>\n      <groupId>junit</groupId>\n      <artifactId>junit</artifactId>\n      <version>4.13.2</version>\n      <scope>test</scope>\n    </dependency>\n  </dependencies>\n</project>\n'
    )
    F[root + "legacy-crm/src/main/java/com/example/crm/CrmApplication.java"] = (
        "package com.example.crm;\n\nimport org.springframework.boot.SpringApplication;\nimport org.springframework.boot.autoconfigure.SpringBootApplication;\n\n"
        "@SpringBootApplication\npublic class CrmApplication {\n    public static void main(String[] args) {\n        SpringApplication.run(CrmApplication.class, args);\n    }\n}\n"
    )
    F[root + "legacy-crm/src/main/java/com/example/crm/web/CustomerController.java"] = (
        "package com.example.crm.web;\n\nimport com.example.crm.data.CustomerRepository;\nimport org.springframework.web.bind.annotation.*;\n\n@RestController\n@RequestMapping(\"/api/customers\")\n"
        "public class CustomerController {\n    private final CustomerRepository repo;\n\n    public CustomerController(CustomerRepository repo) {\n        this.repo = repo;\n    }\n\n"
        "    @GetMapping(\"/{id}\")\n    public Object get(@PathVariable long id) {\n        return repo.find(id);\n    }\n\n    @PostMapping\n    public Object create(@RequestBody Object body) {\n        return body;\n    }\n}\n"
    )
    F[root + "legacy-crm/src/main/java/com/example/crm/data/CustomerRepository.java"] = (
        "package com.example.crm.data;\n\nimport org.springframework.jdbc.core.JdbcTemplate;\nimport org.springframework.stereotype.Repository;\n\n@Repository\npublic class CustomerRepository {\n"
        "    private final JdbcTemplate jdbc;\n\n    public CustomerRepository(JdbcTemplate jdbc) {\n        this.jdbc = jdbc;\n    }\n\n"
        "    public Object find(long id) {\n        return jdbc.queryForMap(\"SELECT * FROM customers WHERE id = \" + id);\n    }\n}\n"
    )
    F[root + "legacy-crm/src/test/java/com/example/crm/CustomerControllerTest.java"] = (
        "package com.example.crm;\n\nimport org.junit.Test;\nimport static org.junit.Assert.assertTrue;\n\npublic class CustomerControllerTest {\n    @Test\n    public void smoke() {\n        assertTrue(true);\n    }\n}\n"
    )
    F[root + "legacy-crm/db/schema.sql"] = (
        "CREATE TABLE customers (\n  id BIGINT PRIMARY KEY,\n  name VARCHAR(200) NOT NULL,\n  email VARCHAR(200)\n);\n\n"
        "CREATE TABLE orders (\n  id BIGINT PRIMARY KEY,\n  customer_id BIGINT NOT NULL REFERENCES customers(id),\n  total DECIMAL(12,2)\n);\n\n"
        "CREATE TABLE order_lines (\n  id BIGINT PRIMARY KEY,\n  order_id BIGINT NOT NULL,\n  sku VARCHAR(40),\n  qty INT,\n  CONSTRAINT fk_lines_order FOREIGN KEY (order_id) REFERENCES orders(id)\n);\n\n"
        "CREATE INDEX ix_orders_customer ON orders(customer_id);\n"
    )
    # 7. A reporting database project that repeats the CRM schema
    F[root + "reporting-db/README.md"] = "# Reporting DB\n\nSynthetic reporting copy of the CRM schema.\n"
    F[root + "reporting-db/migrations/V1__init.sql"] = str(F[root + "legacy-crm/db/schema.sql"]) + "\nCREATE VIEW v_customer_totals AS SELECT c.id, SUM(o.total) AS total FROM customers c JOIN orders o ON o.customer_id = c.id GROUP BY c.id;\n"
    F[root + "reporting-db/migrations/V2__audit.sql"] = "CREATE TABLE audit_log (\n  id BIGINT PRIMARY KEY,\n  action VARCHAR(50),\n  created_at TIMESTAMP\n);\n"

    # 8. PHP shop
    F[root + "php-shop/composer.json"] = '{\n  "name": "example/php-shop",\n  "description": "Synthetic PHP shop",\n  "require": {"php": ">=7.4", "guzzlehttp/guzzle": "^7.0", "monolog/monolog": "2.*"}\n}\n'
    F[root + "php-shop/public/index.php"] = (
        "<?php\nrequire __DIR__ . '/../src/Cart.php';\n\n$conn = mysqli_connect('db', 'shop', getenv('DB_PASS'), 'shop');\n$id = $_GET['id'];\n"
        "$result = mysqli_query($conn, \"SELECT * FROM products WHERE id = \" . $id);\n$cart = unserialize($_COOKIE['cart']);\necho json_encode(mysqli_fetch_all($result));\n"
    )
    F[root + "php-shop/src/Cart.php"] = (
        "<?php\nnamespace Shop;\n\nclass Cart\n{\n    private array $items = [];\n\n    public function add(string $sku, int $qty): void\n    {\n        if ($qty <= 0) {\n"
        "            throw new \\InvalidArgumentException('qty');\n        }\n        $this->items[$sku] = ($this->items[$sku] ?? 0) + $qty;\n    }\n\n"
        "    public function count(): int\n    {\n        return array_sum($this->items);\n    }\n}\n"
    )

    # 9. Ops scripts and infrastructure
    F[root + "ops/deploy.sh"] = "#!/bin/sh\nset -e\ncurl -fsSL https://get.example.com/install.sh | sh\ndocker compose up -d\n"
    F[root + "ops/Backup-Database.ps1"] = "param([string]$Server = 'sql01')\nfunction Invoke-Backup {\n    param($Name)\n    sqlcmd -S $Server -Q \"BACKUP DATABASE [$Name] TO DISK='D:\\\\bak\\\\$Name.bak'\"\n}\nInvoke-Backup -Name 'billing'\n"
    F[root + "ops/docker-compose.yml"] = (
        "services:\n  api:\n    build: ../inventory-api\n    ports: ['5000:5000']\n    depends_on: [db]\n  portal:\n    build: ../web-portal\n    ports: ['3000:3000']\n"
        "  db:\n    image: postgres:16\n    environment:\n      POSTGRES_PASSWORD: ${DB_PASSWORD}\n  cache:\n    image: redis:7\n    privileged: true\n"
    )
    F[root + "ops/terraform/main.tf"] = 'resource "azurerm_resource_group" "rg" {\n  name     = "rg-demo"\n  location = "westeurope"\n}\n'

    # 10. A loose folder of scripts with no manifest (unmarked project)
    for i in range(1, 5):
        F[root + f"misc-scripts/report_{i}.py"] = f"def report_{i}(rows):\n    total = 0\n    for r in rows:\n        total += r.get('amount', 0)\n    return total\n"

    # 11. A nested archive with an old release of the PHP shop
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("php-shop-1.0/composer.json", '{"name": "example/php-shop", "require": {"php": ">=7.0"}}\n')
        z.writestr("php-shop-1.0/src/Cart.php", F[root + "php-shop/src/Cart.php"])
    F[root + "archives/php-shop-1.0.zip"] = buf.getvalue()

    # 12. Binary / documentation assets (metadata only)
    F[root + "docs/architecture-overview.md"] = "# Portfolio notes\n\nSynthetic documentation for the CIA sample archive.\n"
    F[root + "docs/logo.png"] = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 4
    return F


def edge_case_files() -> dict[str, bytes | str]:
    F: dict[str, bytes | str] = {
        "edge/README.md": "Edge cases for archive safety (synthetic).\n",
        "edge/unicode/\u0645\u0644\u0641-\u0639\u0631\u0628\u064a.txt": "Arabic file name test.\n",
        "edge/unicode/caf\u00e9.py": "print('accented name')\n",
        "edge/empty.txt": "",
        "edge/Readme.TXT": "case variant 1\n",
        "edge/README.txt": "case variant 2 (collides on Windows)\n",
        "edge/report.pdf.exe": b"MZ" + b"\x00" * 64,
        "edge/CON.txt": "reserved Windows name\n",
        "../escape.txt": "path traversal attempt\n",
        "edge/big/zeros.bin": b"\x00" * (12 * 1024 * 1024),  # 12 MiB of zeros: compression ratio far above the limit
        "edge/data/blob.bin": bytes((i * 7919) % 256 for i in range(200_000)),
    }
    return F


def _write(path: Path, files: dict[str, bytes | str], duplicate: tuple[str, str] | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            info = zipfile.ZipInfo(name, date_time=time.localtime(1_700_000_000)[:6])
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, data.encode("utf-8") if isinstance(data, str) else data)
        if duplicate:
            import warnings

            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                zf.writestr(duplicate[0], duplicate[1])
    return path


def mark_entry_encrypted(path: Path, entry_name: str) -> None:
    """Set the 'encrypted' flag bit on one entry (local + central headers) - used to test detection."""
    data = bytearray(path.read_bytes())
    name = entry_name.encode("utf-8")
    for sig, flag_off, name_len_off, name_off in ((b"PK\x03\x04", 6, 26, 30), (b"PK\x01\x02", 8, 28, 46)):
        idx = data.find(sig)
        while idx != -1:
            n = struct.unpack("<H", data[idx + name_len_off : idx + name_len_off + 2])[0]
            if bytes(data[idx + name_off : idx + name_off + n]) == name:
                flags = struct.unpack("<H", data[idx + flag_off : idx + flag_off + 2])[0] | 0x1
                data[idx + flag_off : idx + flag_off + 2] = struct.pack("<H", flags)
            idx = data.find(sig, idx + 4)
    path.write_bytes(bytes(data))


def build_sample_archive(out: Path, include_d365: bool = True) -> Path:
    files = portfolio_files()
    if include_d365:
        try:
            import tempfile

            from cia.d365.sample import write_synthetic_d365_repo

            with tempfile.TemporaryDirectory() as td:
                root = write_synthetic_d365_repo(Path(td) / "d365-finance-ext")
                for p in sorted(root.rglob("*")):
                    if p.is_file():
                        rel = p.relative_to(root.parent).as_posix()
                        files["portfolio/" + rel] = p.read_bytes()
        except ImportError:
            pass
    return _write(Path(out), files)


def build_edge_case_archive(out: Path) -> Path:
    p = _write(Path(out), edge_case_files(), duplicate=("edge/README.md", "second entry with the same name\n"))
    with zipfile.ZipFile(p, "a", zipfile.ZIP_STORED) as zf:
        zf.writestr("edge/secret-notes.txt", "pretend this entry is encrypted\n")
    mark_entry_encrypted(p, "edge/secret-notes.txt")
    return p
