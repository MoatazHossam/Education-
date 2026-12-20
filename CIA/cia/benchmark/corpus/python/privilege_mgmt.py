"""Benchmark corpus — improper privilege management (CWE-269)."""

from django.contrib.auth.models import User


def vuln_role_from_request(user, request):
    user.is_staff = request.POST.get("is_staff")   # BENCH-VULN: privilege_management cwe=CWE-269
    user.is_superuser = request.data["su"]          # BENCH-VULN: privilege_management cwe=CWE-269
    user.save()


def vuln_mass_assignment(request):
    return User.objects.create(**request.POST)      # BENCH-VULN: privilege_management cwe=CWE-269


def safe_server_side(user, request):
    user.is_staff = False                           # BENCH-SAFE: privilege_management
    return User.objects.create(username=request.POST["u"], is_staff=False)  # BENCH-SAFE: privilege_management
