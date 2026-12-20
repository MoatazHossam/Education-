package main

import "database/sql"

func vulnConcat(db *sql.DB, id string) (*sql.Rows, error) {
	return db.Query("SELECT * FROM users WHERE id = " + id) // BENCH-VULN: sql_injection cwe=CWE-89
}

func safeParam(db *sql.DB, id string) (*sql.Rows, error) {
	return db.Query("SELECT * FROM users WHERE id = ?", id) // BENCH-SAFE: sql_injection
}
