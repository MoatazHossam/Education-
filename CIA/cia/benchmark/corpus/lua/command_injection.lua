-- Benchmark corpus — OS command injection (CWE-78), Lua.

local function vuln_execute(path)
  os.execute("rm -rf " .. path)            -- BENCH-VULN: command_injection cwe=CWE-78
end

local function vuln_popen(name)
  return io.popen("cat /var/log/" .. name) -- BENCH-VULN: command_injection cwe=CWE-78
end

local function safe_static()
  os.execute("ls -la /tmp")                -- BENCH-SAFE: command_injection
end
