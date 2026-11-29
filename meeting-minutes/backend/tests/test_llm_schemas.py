"""Every schema sent as Claude structured output stays within what the API accepts (raw schemas
are sent as they are: the SDK only rewrites schemas built from model classes). A schema outside
these rules makes every call fail with a 400 error."""

import inspect

import pytest

from mahdar.pipeline.llm import base, prompts

ALLOWED = {
    "type", "properties", "required", "items", "enum", "const", "anyOf", "allOf",
    "$ref", "$defs", "definitions", "description", "additionalProperties", "format", "title",
}  # fmt: skip
FORMATS = {"date-time", "time", "date", "duration", "email", "hostname", "uri", "ipv4", "ipv6", "uuid"}
SCHEMAS = sorted(n for n, f in inspect.getmembers(prompts, inspect.isfunction) if n.endswith("_schema"))


def _problems(s, path="") -> list[str]:
    out = []
    if isinstance(s, dict):
        out += [f"{path}: unsupported keyword {k}" for k in s if k not in ALLOWED]
        if isinstance(s.get("type"), list):
            out.append(f"{path}: list of types (use anyOf)")
        if (s.get("type") == "object" or "properties" in s) and s.get("additionalProperties") is not False:
            out.append(f"{path}: object without additionalProperties: false")
        if "format" in s and s["format"] not in FORMATS:
            out.append(f"{path}: format {s['format']}")
        for k, v in (s.get("properties") or {}).items():
            out += _problems(v, f"{path}.{k}")
        if "items" in s:
            out += _problems(s["items"], f"{path}[]")
        for k in ("anyOf", "allOf"):
            for i, x in enumerate(s.get(k) or []):
                out += _problems(x, f"{path}<{k}{i}>")
        for k, v in (s.get("$defs") or {}).items():
            out += _problems(v, f"{path}#{k}")
    return out


@pytest.mark.parametrize("name", SCHEMAS)
def test_schema_fits_structured_outputs(name):
    assert SCHEMAS, "no schemas found"
    assert _problems(getattr(prompts, name)(), name) == []


def test_nullable_fields_still_validate():
    s = {"type": "object", "properties": {"x": prompts._NSTR}, "required": ["x"], "additionalProperties": False}
    base.validate({"x": None}, s)
    base.validate({"x": "نص"}, s)
    with pytest.raises(base.LlmError):
        base.validate({"x": 3}, s)
