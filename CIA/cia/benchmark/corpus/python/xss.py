"""Benchmark corpus — cross-site scripting (CWE-79)."""

from django.utils.html import escape
from django.utils.safestring import mark_safe


def vuln_mark_safe(request):
    return mark_safe(request.GET.get("bio"))   # BENCH-VULN: xss cwe=CWE-79


def safe_escape(request):
    return escape(request.GET.get("bio"))      # BENCH-SAFE: xss
