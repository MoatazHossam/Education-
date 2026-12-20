package main

import (
	"fmt"
	"net/http"
)

func vulnConcat(host string) (*http.Response, error) {
	return http.Get("http://" + host + "/status") // BENCH-VULN: ssrf cwe=CWE-918
}

func vulnSprintf(r *http.Request) (*http.Response, error) {
	return http.Get(fmt.Sprintf("http://%s/x", r.FormValue("h"))) // BENCH-VULN: ssrf cwe=CWE-918
}

func safeStatic() (*http.Response, error) {
	return http.Get("https://api.example.com/health") // BENCH-SAFE: ssrf
}
