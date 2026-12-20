// Benchmark corpus — server-side request forgery (CWE-918), Swift.
import Foundation

func vulnFetch(_ host: String) {
    let url = URL(string: "http://\(host)/status")!   // BENCH-VULN: ssrf cwe=CWE-918
    URLSession.shared.dataTask(with: url).resume()
}

func safeStatic() {
    let url = URL(string: "https://api.example.com/health")!  // BENCH-SAFE: ssrf
    URLSession.shared.dataTask(with: url).resume()
}
