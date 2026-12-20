#include <stdlib.h>
#include <stdio.h>

void vuln_system(const char *user_input) {
    char cmd[256];
    snprintf(cmd, sizeof(cmd), "ping %s", user_input);
    system(cmd);                        // BENCH-VULN: command_injection cwe=CWE-78
}

void safe_static(void) {
    system("/bin/ls -la /tmp");         // BENCH-SAFE: command_injection
}
