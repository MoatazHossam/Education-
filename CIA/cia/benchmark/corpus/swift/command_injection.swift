// Benchmark corpus — OS command injection (CWE-78), Swift.
import Foundation

func vulnSystem(_ userInput: String) {
    system("ping \(userInput)")                 // BENCH-VULN: command_injection cwe=CWE-78
}

func safeArgs(_ host: String) {
    let task = Process()
    task.arguments = ["-c", "1", host]          // BENCH-SAFE: command_injection
    try? task.run()
}
