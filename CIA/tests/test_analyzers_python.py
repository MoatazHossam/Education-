"""Python / notebook analyzer tests (synthetic snippets only)."""

from __future__ import annotations

import json

from radon.complexity import cc_visit

from cia.analyzers.base import FileTask
from cia.analyzers.python import NotebookAnalyzer, PythonAnalyzer
from cia.core.config import CIASettings

S = CIASettings()


def run(src: str, name: str = "mod.py", rel: str | None = None, lang: str = "Python", is_test: bool = False):
    t = FileTask(1, "/unused", rel or f"pkg/{name}", name, lang, "source", len(src), "0" * 64, "utf-8", src.count("\n") + 1, is_test)
    return PythonAnalyzer().analyze(src, t, S) if lang == "Python" else NotebookAnalyzer().analyze(src, t, S)


SAMPLE = '''import os
import logging
from fastapi import FastAPI, APIRouter
import requests

log = logging.getLogger(__name__)
app = FastAPI()
router = APIRouter(prefix="/items")


class Repo(Base):
    __tablename__ = "orders"
    id = Column(Integer, primary_key=True)
    customer_id = Column(Integer, ForeignKey("customers.id"))

    def find(self, key, default=None):
        return key


def branchy(x, y):
    if x and y:
        for i in range(3):
            if i % 2:
                pass
    elif x or y:
        while x:
            x -= 1
    try:
        pass
    except ValueError:
        pass
    except:
        pass
    return [i for i in range(10) if i]


@router.get("/{item_id}")
async def get_item(item_id: int):
    token = os.environ["SERVICE_TOKEN"]
    url = os.getenv("UPSTREAM_URL")
    r = requests.get("https://inventory.partner.example.net/v1/items")
    log.info("fetched")
    return r.json()


@app.route("/legacy", methods=["GET", "POST"])
def legacy():
    return "ok"


if __name__ == "__main__":
    app.run()
'''


def line_of(text: str, needle: str) -> int:
    return next(i for i, ln in enumerate(text.splitlines(), 1) if needle in ln)


def test_symbols_with_lines_and_parent():
    r = run(SAMPLE)
    assert r.method == "parser" and not r.partial
    by = {s.qualified_name: s for s in r.symbols}
    assert by["Repo"].kind == "class" and by["Repo"].line_start == line_of(SAMPLE, "class Repo")
    assert by["Repo"].line_end == line_of(SAMPLE, "return key")
    assert by["Repo.find"].kind == "method" and by["Repo.find"].line_start == line_of(SAMPLE, "def find")
    assert by["Repo.find"].params == 2  # self excluded
    assert by["branchy"].kind == "function" and by["branchy"].line_start == line_of(SAMPLE, "def branchy")
    assert by["branchy"].line_end == line_of(SAMPLE, "return [i for i")
    assert by["get_item"].metadata["async"] is True


def test_mccabe_complexity_matches_radon():
    r = run(SAMPLE)
    ours = {s.name: s.complexity for s in r.symbols if s.kind in ("function", "method")}
    for block in cc_visit(SAMPLE):
        if block.name in ours:
            assert ours[block.name] == block.complexity, block.name
    assert ours["branchy"] == 12
    assert next(s for s in r.symbols if s.name == "branchy").nesting == 3


def test_routes_config_integrations_db_entry_points():
    r = run(SAMPLE)
    eps = {c.name for c in r.components if c.kind == "endpoint"}
    assert {"GET /items/{item_id}", "GET /legacy", "POST /legacy"} <= eps
    cfg = {c.name for c in r.components if c.kind == "config_ref"}
    assert cfg == {"SERVICE_TOKEN", "UPSTREAM_URL"}
    hosts = {c.name for c in r.components if c.kind == "integration"}
    assert "inventory.partner.example.net" in hosts
    tables = {c.name for c in r.components if c.kind == "db_table"}
    assert "orders" in tables
    rel = next(c for c in r.components if c.kind == "db_relation")
    assert rel.metadata["from_table"] == "orders" and rel.metadata["to_table"] == "customers"
    assert rel.line == line_of(SAMPLE, "customer_id = Column")
    entry = [c for c in r.components if c.kind == "entry_point"]
    assert any(c.name == "__main__ guard" and c.line == line_of(SAMPLE, "if __name__") for c in entry)
    assert any(c.kind == "logging" and c.name == "logging" for c in r.components)


def test_error_handling_quality_records():
    r = run(SAMPLE)
    ids = [q.rule_id for q in r.quality]
    assert ids.count("PY-BARE-EXCEPT") == 1
    assert ids.count("PY-SWALLOWED-EXCEPTION") == 2
    assert r.metrics["bare_except"] == 1 and r.metrics["try_count"] == 1


def test_config_values_never_recorded():
    secret_value = "s3cr" + "et-v" + "alue-123"
    src = f'import os\nPASSWORD = os.environ.get("DB_PASSWORD", "{secret_value}")\n'
    r = run(src)
    dump = json.dumps([c.__dict__ for c in r.components])
    assert "DB_PASSWORD" in dump and secret_value not in dump


def test_django_urls_and_models():
    urls = 'from django.urls import path, re_path\nfrom . import views\nurlpatterns = [\n    path("orders/<int:pk>/", views.detail),\n    re_path(r"^api/v1/", views.api),\n]\n'
    r = run(urls, name="urls.py")
    eps = {c.name for c in r.components if c.kind == "endpoint"}
    assert "ANY /orders/<int:pk>/" in eps and "ANY /api/v1/" in eps
    models = "from django.db import models\nclass Order(models.Model):\n    total = models.DecimalField()\n    customer = models.ForeignKey('Customer', on_delete=models.CASCADE)\n"
    r = run(models, name="models.py")
    assert any(c.kind == "db_table" and c.name == "Order" for c in r.components)
    assert any(c.kind == "db_relation" and c.metadata["to_table"] == "Customer" for c in r.components)


def test_odoo_models_columns_and_relations():
    """Odoo models inherit models.Model like Django but declare fields via fields.* and identify by _name;
    columns and Many2one/One2many/Many2many relations must be extracted (not an empty, relation-less table)."""
    src = (
        "from odoo import models, fields\n"
        "class SaleOrder(models.Model):\n"
        "    _name = 'sale.order'\n"
        "    _description = 'Sales Order'\n"
        "    name = fields.Char(required=True)\n"
        "    amount_total = fields.Float()\n"
        "    partner_id = fields.Many2one('res.partner', string='Customer')\n"
        "    line_ids = fields.One2many('sale.order.line', 'order_id')\n"
        "    tag_ids = fields.Many2many(comodel_name='crm.tag')\n"
    )
    r = run(src, name="sale_order.py")
    table = next(c for c in r.components if c.kind == "db_table")
    assert table.name == "sale.order" and table.metadata["orm"] == "Odoo" and table.metadata["model"] == "SaleOrder"
    assert {"name", "amount_total", "partner_id", "line_ids", "tag_ids"} <= set(table.metadata["columns"])
    rels = {c.metadata["to_table"] for c in r.components if c.kind == "db_relation"}
    assert {"res.partner", "sale.order.line", "crm.tag"} <= rels
    assert all(c.metadata["from_table"] == "sale.order" for c in r.components if c.kind == "db_relation")


def test_python2_falls_back_to_patterns():
    src = "import os\nclass Old:\n    def m(self):\n        print 'hello'\n\ndef f(x):\n    return x\n"
    r = run(src)
    assert r.method == "pattern" and r.partial
    assert "syntax error" in r.notes[0]
    names = {(s.kind, s.name) for s in r.symbols}
    assert ("class", "Old") in names and ("method", "m") in names and ("function", "f") in names
    assert r.metrics["python2_print_statements"] == 1


def test_tests_detected():
    src = "import pytest\n\ndef test_one():\n    assert 1\n\nclass TestX:\n    def test_two(self):\n        pass\n"
    r = run(src, name="test_mod.py", is_test=True)
    assert r.metrics["test_count"] == 2
    assert "pytest" in r.metrics["test_frameworks"]
    assert sum(1 for c in r.components if c.kind == "test") >= 2


def test_notebook_code_cells_only():
    nb = {"cells": [{"cell_type": "markdown", "source": ["# Title"]},
                    {"cell_type": "code", "source": ["%matplotlib inline\n", "import pandas as pd\n", "def load(p):\n", "    return pd.read_csv(p)\n"]},
                    {"cell_type": "code", "source": "!pip install x\nx = load('a.csv')\n"}],
          "nbformat": 4}
    r = run(json.dumps(nb), name="nb.ipynb", lang="Jupyter Notebook")
    assert any(s.name == "load" for s in r.symbols)
    assert r.metrics["notebook_code_cells"] == 2 and r.metrics["notebook_markdown_cells"] == 1
    assert any(i.module == "pandas" for i in r.imports)


def test_invalid_notebook_is_partial():
    r = run("{not json", name="nb.ipynb", lang="Jupyter Notebook")
    assert r.partial


def test_maintainability_index_present():
    r = run(SAMPLE)
    assert 0 <= r.metrics["maintainability_index"] <= 100
