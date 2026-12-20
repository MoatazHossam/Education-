# Benchmark corpus — OS command injection (CWE-78), Elixir.

defmodule Cmd do
  def vuln_shell(path) do
    System.shell("rm -rf #{path}")          # BENCH-VULN: command_injection cwe=CWE-78
  end

  def safe_args(host) do
    System.cmd("ping", ["-c", "1", host])   # BENCH-SAFE: command_injection
  end
end
