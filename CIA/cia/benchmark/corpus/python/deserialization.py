"""Benchmark corpus — unsafe deserialization (CWE-502)."""

import pickle

import yaml


def vuln_pickle(data):
    return pickle.loads(data)  # BENCH-VULN: deserialization cwe=CWE-502


def vuln_yaml(stream):
    return yaml.load(stream)  # BENCH-VULN: deserialization cwe=CWE-502


def safe_yaml(stream):
    return yaml.safe_load(stream)  # BENCH-SAFE: deserialization


def safe_json(text):
    import json
    return json.loads(text)  # BENCH-SAFE: deserialization
