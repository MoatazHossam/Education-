// Benchmark corpus — weak cipher / hash / PRNG in Java (CWE-327 / CWE-328 / CWE-338).
public class WeakCrypto {
    void vulnCipher() throws Exception {
        javax.crypto.Cipher.getInstance("DES/ECB/PKCS5Padding"); // BENCH-VULN: insecure_crypto cwe=CWE-327
    }

    void safeCipher() throws Exception {
        javax.crypto.Cipher.getInstance("AES/GCM/NoPadding"); // BENCH-SAFE: insecure_crypto
    }

    void vulnHashMd5() throws Exception {
        java.security.MessageDigest.getInstance("MD5"); // BENCH-VULN: insecure_crypto cwe=CWE-328
    }

    void vulnHashSha1() throws Exception {
        java.security.MessageDigest.getInstance("SHA-1"); // BENCH-VULN: insecure_crypto cwe=CWE-328
    }

    void safeHash() throws Exception {
        java.security.MessageDigest.getInstance("SHA-256"); // BENCH-SAFE: insecure_crypto
    }

    void vulnRandom() throws Exception {
        float r = new java.util.Random().nextFloat(); // BENCH-VULN: insecure_crypto cwe=CWE-338
    }

    void safeRandom() throws Exception {
        int r = java.security.SecureRandom.getInstance("SHA1PRNG").nextInt(99); // BENCH-SAFE: insecure_crypto
    }
}
