#include <string.h>
#include <stdio.h>

void vuln_gets(char *buf) {
    gets(buf);                          // BENCH-VULN: dangerous_function cwe=CWE-676
}

void vuln_strcpy(char *dst, const char *src) {
    strcpy(dst, src);                   // BENCH-VULN: dangerous_function cwe=CWE-676
}

void safe_bounded(char *dst, const char *src, size_t n) {
    strncpy(dst, src, n);               // BENCH-SAFE: dangerous_function
}
