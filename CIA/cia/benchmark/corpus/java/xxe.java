// Benchmark corpus — XML external entity (CWE-611).
import javax.xml.parsers.DocumentBuilderFactory;

public class Xxe {
    void vuln(DocumentBuilderFactory dbf) {
        dbf.setExpandEntityReferences(true);   // BENCH-VULN: xxe cwe=CWE-611
    }

    void safe(DocumentBuilderFactory dbf) {
        dbf.setExpandEntityReferences(false);  // BENCH-SAFE: xxe
    }
}
