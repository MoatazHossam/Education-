// Benchmark corpus — injection in TypeScript (covered by the JavaScript rules).
import { execSync } from "child_process";
import axios from "axios";

export function vulnExec(host: string): void {
  execSync(`ping ${host}`);                                   // BENCH-VULN: command_injection cwe=CWE-78
}

export function vulnQuery(db: any, id: string): Promise<unknown> {
  return db.query(`SELECT * FROM users WHERE id = ${id}`);    // BENCH-VULN: sql_injection cwe=CWE-89
}

export function vulnFetch(host: string): Promise<unknown> {
  return axios.get(`http://${host}/status`);                  // BENCH-VULN: ssrf cwe=CWE-918
}

export function safeExec(): void {
  execSync("ping -c 1 example.com");                          // BENCH-SAFE: command_injection
}
