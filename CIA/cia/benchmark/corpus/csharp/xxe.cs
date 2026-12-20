// Benchmark corpus — XML external entity (CWE-611).
using System.Xml;

public class Xxe {
    public void Vuln(XmlReaderSettings s) {
        s.DtdProcessing = DtdProcessing.Parse;     // BENCH-VULN: xxe cwe=CWE-611
    }

    public void Safe(XmlReaderSettings s) {
        s.DtdProcessing = DtdProcessing.Prohibit;  // BENCH-SAFE: xxe
    }
}
