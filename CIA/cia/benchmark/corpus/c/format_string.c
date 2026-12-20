#include <stdio.h>

void vuln_printf(const char *user_input) {
    printf(user_input);                 // BENCH-VULN: format_string cwe=CWE-134
}

void vuln_fprintf(const char *user_input) {
    fprintf(stderr, user_input);        // BENCH-VULN: format_string cwe=CWE-134
}

void safe_fmt(const char *user_input) {
    printf("%s", user_input);           // BENCH-SAFE: format_string
}
