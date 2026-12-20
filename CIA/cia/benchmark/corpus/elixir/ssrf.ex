# Benchmark corpus — server-side request forgery (CWE-918), Elixir.

defmodule Fetch do
  def vuln_get(host) do
    HTTPoison.get("http://#{host}/status")                 # BENCH-VULN: ssrf cwe=CWE-918
  end

  def safe_static do
    HTTPoison.get("https://api.example.com/health")        # BENCH-SAFE: ssrf
  end
end
