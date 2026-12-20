// Benchmark corpus — disabled TLS verification in Node (CWE-295).
const https = require("https");

function vulnNoVerify() {
  return https.request({ rejectUnauthorized: false }); // BENCH-VULN: insecure_transport cwe=CWE-295
}

function safeVerify() {
  return https.request({ rejectUnauthorized: true }); // BENCH-SAFE: insecure_transport
}
