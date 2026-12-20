// Benchmark corpus — incorrect default permissions (CWE-276).
import java.io.File;
import java.nio.file.Files;
import java.nio.file.attribute.PosixFilePermissions;

public class Perms {
    void vulnWorldWritable(File f) {
        f.setWritable(true, false);   // BENCH-VULN: insecure_permissions cwe=CWE-276
    }

    void vulnPosixAll(java.nio.file.Path p) throws Exception {
        Files.setPosixFilePermissions(p, PosixFilePermissions.fromString("rwxrwxrwx"));  // BENCH-VULN: insecure_permissions cwe=CWE-276
    }

    void safeOwnerOnly(File f) {
        f.setWritable(true, true);    // BENCH-SAFE: insecure_permissions
    }
}
