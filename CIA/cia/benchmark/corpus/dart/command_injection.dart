// Benchmark corpus — OS command injection (CWE-78), Dart.
import 'dart:io';

Future<void> vulnShell(String userInput) async {
  await Process.run('sh', ['-c', 'ping $userInput']);   // BENCH-VULN: command_injection cwe=CWE-78
}

Future<void> safeArgs(String host) async {
  await Process.run('ping', ['-c', '1', host]);          // BENCH-SAFE: command_injection
}
