-- Benchmark corpus — SQL injection (CWE-89), Lua.

local function vuln_concat(conn, id)
  return conn:execute("SELECT * FROM users WHERE id = " .. id)  -- BENCH-VULN: sql_injection cwe=CWE-89
end

local function safe_param(conn, id)
  local stmt = conn:prepare("SELECT * FROM users WHERE id = ?") -- BENCH-SAFE: sql_injection
  stmt:bind(1, id)
end
