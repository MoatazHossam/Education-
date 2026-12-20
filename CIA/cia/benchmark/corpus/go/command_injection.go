package main

import "os/exec"

func vulnShell(userInput string) error {
	return exec.Command("sh", "-c", "ping "+userInput).Run() // BENCH-VULN: command_injection cwe=CWE-78
}

func safeArgs(host string) error {
	return exec.Command("ping", "-c", "1", host).Run() // BENCH-SAFE: command_injection
}
