"""Benchmark corpus — broken authentication / authorization (CWE-287 / CWE-862)."""

from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.views import APIView


class VulnOpenView(APIView):
    permission_classes = [AllowAny]       # BENCH-VULN: weak_authorization cwe=CWE-862
    authentication_classes = []           # BENCH-VULN: weak_authentication cwe=CWE-287

    def post(self, request):
        password = request.data.get("password")
        if password == "sup3rsecret":     # BENCH-VULN: weak_authentication cwe=CWE-287  BENCH-VULN: hardcoded_secret cwe=CWE-798
            return "ok"
        return "no"


class SafeView(APIView):
    permission_classes = [IsAuthenticated]  # BENCH-SAFE: weak_authorization

    def post(self, request):
        password = request.data.get("password")
        if password == request.session["pw"]:  # BENCH-SAFE: weak_authentication
            return "ok"
        return "no"
