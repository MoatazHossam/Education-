// Benchmark corpus — incorrect default permissions (CWE-276).
using System.Security.AccessControl;

public class Perms {
    public void VulnEveryoneFull(FileSecurity sec) {
        sec.AddAccessRule(new FileSystemAccessRule("Everyone", FileSystemRights.FullControl, AccessControlType.Allow));  // BENCH-VULN: insecure_permissions cwe=CWE-276
    }

    public void SafeNamedUser(FileSecurity sec) {
        sec.AddAccessRule(new FileSystemAccessRule("APP\\svc", FileSystemRights.Read, AccessControlType.Allow));  // BENCH-SAFE: insecure_permissions
    }
}
