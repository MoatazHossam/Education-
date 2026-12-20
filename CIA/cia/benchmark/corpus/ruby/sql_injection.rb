# frozen_string_literal: true
# Benchmark corpus — SQL injection (CWE-89), Ruby / ActiveRecord.

def vuln_where(name)
  User.where("name = '#{name}'") # BENCH-VULN: sql_injection cwe=CWE-89
end

def safe_param(name)
  User.where("name = ?", name) # BENCH-SAFE: sql_injection
end
