// Benchmark corpus — server-side request forgery (CWE-918).
const axios = require("axios");

function vulnTemplate(host) {
  return axios.get(`http://${host}/status`); // BENCH-VULN: ssrf cwe=CWE-918
}

function vulnReqInput(req) {
  return fetch(req.query.url); // BENCH-VULN: ssrf cwe=CWE-918
}

function safeStatic() {
  return axios.get("https://api.example.com/health"); // BENCH-SAFE: ssrf
}

function safeRelative() {
  return fetch("/api/users"); // BENCH-SAFE: ssrf
}

module.exports = { vulnTemplate, vulnReqInput, safeStatic, safeRelative };
