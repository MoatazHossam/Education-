# frozen_string_literal: true
# Benchmark corpus — code injection (CWE-95), Ruby.

def vuln_eval(expr)
  eval(expr) # BENCH-VULN: code_injection cwe=CWE-95
end

def vuln_instance_eval(obj, code)
  obj.instance_eval(code) # BENCH-VULN: code_injection cwe=CWE-95
end

def safe_dispatch(key)
  { "a" => 1, "b" => 2 }.fetch(key) # BENCH-SAFE: code_injection
end
