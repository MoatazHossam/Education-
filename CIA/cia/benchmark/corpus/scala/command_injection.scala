// Benchmark corpus — OS command injection (CWE-78), Scala string interpolation.

object Cmd {
  def vulnExec(host: String): Unit = {
    Runtime.getRuntime.exec(s"ping $host")   // BENCH-VULN: command_injection cwe=CWE-78
  }

  def safeArgs(host: String): Unit = {
    new ProcessBuilder("ping", "-c", "1", host).start()  // BENCH-SAFE: command_injection
  }
}
