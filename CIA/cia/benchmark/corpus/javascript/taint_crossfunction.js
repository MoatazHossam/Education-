// Benchmark corpus — cross-function data-flow (taint) in JavaScript.
// These cases are built so the *line-level pattern rules do not fire*: the dangerous string is assembled in
// the route handler and passed to a helper that uses it bare, so only the same-file cross-function taint
// analysis connects the request source to the sink. Safe look-alikes are spaced >=3 lines from vuln lines.
const { execSync } = require("child_process");
const axios = require("axios");

// ---- command injection: source built in handler, reaches exec via a helper -----------------------
function runShell(cmd) {
  return execSync(cmd); // bare variable: pattern rule stays silent; taint resolves the flow
}

app.get("/ping", (req, res) => {
  const command = "ping -c1 " + req.query.host;
  runShell(command); // BENCH-VULN: command_injection cwe=CWE-78
});

app.get("/sleepSafe", (req, res) => {
  const command = "sleep " + Number(req.query.secs);
  runShell(command); // BENCH-SAFE: command_injection
});

// ---- SSRF: request URL reaches an HTTP client through a helper ------------------------------------
function callOut(u) {
  return axios(u);
}

app.get("/proxy", (req, res) => {
  const target = req.query.url;
  callOut(target); // BENCH-VULN: ssrf cwe=CWE-918
});

app.get("/healthSafe", (req, res) => {
  const target = "https://api.internal/health";
  callOut(target); // BENCH-SAFE: ssrf
});

// ---- SQL injection: query assembled from a request value, executed by a helper -------------------
function runQuery(sql) {
  return db.query(sql);
}

app.get("/list", (req, res) => {
  const sql = "SELECT * FROM items ORDER BY " + req.query.sort;
  runQuery(sql); // BENCH-VULN: sql_injection cwe=CWE-89
});

// safe: the request value is bound as a query parameter, not concatenated into the SQL text
function runParameterized(id) {
  return db.query("SELECT * FROM items WHERE id = ?", [id]);
}

app.get("/getSafe", (req, res) => {
  runParameterized(req.query.id); // BENCH-SAFE: sql_injection
});

// ---- return flow: a helper returns request input, which then reaches a sink ----------------------
function readName(req) {
  return req.query.name;
}

app.get("/greet", (req, res) => {
  const name = readName(req);
  const cmd = "echo " + name;
  runShell(cmd); // BENCH-VULN: command_injection cwe=CWE-78
});
