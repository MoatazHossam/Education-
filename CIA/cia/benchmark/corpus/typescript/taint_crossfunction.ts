// Benchmark corpus — cross-function data-flow (taint) in TypeScript.
// Type annotations must not defeat the analysis. As in the JS file, the sink helpers use their parameter
// bare so only cross-function taint connects the request source to the sink. Safe cases are spaced apart.
import { execSync } from "child_process";
import axios from "axios";

function runShell(cmd: string): Buffer {
  return execSync(cmd);
}

export function pingHandler(req: Request, res: Response): void {
  const command: string = "ping -c1 " + req.query.host;
  runShell(command); // BENCH-VULN: command_injection cwe=CWE-78
}

export function sleepSafe(req: Request, res: Response): void {
  const command: string = "sleep " + Number(req.query.secs);
  runShell(command); // BENCH-SAFE: command_injection
}

async function callOut(u: string): Promise<unknown> {
  return axios(u);
}

export async function proxyHandler(req: Request, res: Response): Promise<void> {
  const target: string = req.query.url as string;
  await callOut(target); // BENCH-VULN: ssrf cwe=CWE-918
}

export async function healthSafe(req: Request, res: Response): Promise<void> {
  const target: string = "https://api.internal/health";
  await callOut(target); // BENCH-SAFE: ssrf
}
