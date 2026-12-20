-- Benchmark corpus — server-side request forgery (CWE-918), Lua.
local http = require("socket.http")

local function vuln_concat(host)
  return http.request("http://" .. host .. "/status")      -- BENCH-VULN: ssrf cwe=CWE-918
end

local function safe_static()
  return http.request("https://api.example.com/health")    -- BENCH-SAFE: ssrf
end
