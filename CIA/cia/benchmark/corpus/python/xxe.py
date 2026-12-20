"""Benchmark corpus — XML external entity (CWE-611)."""

from lxml import etree


def vuln_resolve_entities(xml_bytes):
    parser = etree.XMLParser(resolve_entities=True)   # BENCH-VULN: xxe cwe=CWE-611
    return etree.fromstring(xml_bytes, parser)


def safe_no_entities(xml_bytes):
    parser = etree.XMLParser(resolve_entities=False)  # BENCH-SAFE: xxe
    return etree.fromstring(xml_bytes, parser)
