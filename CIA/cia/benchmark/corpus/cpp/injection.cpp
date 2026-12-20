#include <cstdlib>
#include <cstdio>
#include <string>

void vuln_system(const std::string &userInput) {
    std::string cmd = "ping " + userInput;
    system(cmd.c_str());                // BENCH-VULN: command_injection cwe=CWE-78
}

void vuln_printf(const char *userInput) {
    printf(userInput);                  // BENCH-VULN: format_string cwe=CWE-134
}

void safe_fmt(const char *userInput) {
    printf("%s", userInput);            // BENCH-SAFE: format_string
}
