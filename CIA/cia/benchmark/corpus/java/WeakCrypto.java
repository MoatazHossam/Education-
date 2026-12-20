// Benchmark corpus — weak cipher in Java (CWE-327).
public class WeakCrypto {
    void vuln() throws Exception {
        javax.crypto.Cipher.getInstance("DES/ECB/PKCS5Padding"); // BENCH-VULN: insecure_crypto cwe=CWE-327
    }
    void safe() throws Exception {
        javax.crypto.Cipher.getInstance("AES/GCM/NoPadding"); // BENCH-SAFE: insecure_crypto
    }
}
