# Benchmark corpus — SQL injection (CWE-89), Elixir / Ecto raw SQL.

defmodule Dao do
  def vuln_query(repo, id) do
    Ecto.Adapters.SQL.query(repo, "SELECT * FROM users WHERE id = #{id}")  # BENCH-VULN: sql_injection cwe=CWE-89
  end

  def safe_param(repo, id) do
    Ecto.Adapters.SQL.query(repo, "SELECT * FROM users WHERE id = $1", [id])  # BENCH-SAFE: sql_injection
  end
end
