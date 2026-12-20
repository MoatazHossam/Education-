// Benchmark corpus — server-side request forgery (CWE-918), Dart.
import 'package:http/http.dart' as http;

Future<void> vulnFetch(String host) async {
  await http.get(Uri.parse('http://$host/status'));                 // BENCH-VULN: ssrf cwe=CWE-918
}

Future<void> safeStatic() async {
  await http.get(Uri.parse('https://api.example.com/health'));      // BENCH-SAFE: ssrf
}
