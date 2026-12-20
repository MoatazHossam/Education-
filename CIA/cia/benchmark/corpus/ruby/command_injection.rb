# frozen_string_literal: true
# Benchmark corpus — OS command injection (CWE-78), Ruby.

def vuln_system(user_input)
  system("ping #{user_input}") # BENCH-VULN: command_injection cwe=CWE-78
end

def vuln_backtick(name)
  `cat /var/log/#{name}.log` # BENCH-VULN: command_injection cwe=CWE-78
end

def safe_args(host)
  system("ping", "-c", "1", host) # BENCH-SAFE: command_injection
end
