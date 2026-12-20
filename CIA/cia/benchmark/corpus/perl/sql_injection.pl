#!/usr/bin/perl
# Benchmark corpus — SQL injection (CWE-89), Perl / DBI.
use strict;
use warnings;

sub vuln_do {
    my ($dbh, $id) = @_;
    $dbh->do("DELETE FROM users WHERE id = $id");          # BENCH-VULN: sql_injection cwe=CWE-89
}

sub safe_param {
    my ($dbh, $id) = @_;
    $dbh->do("DELETE FROM users WHERE id = ?", undef, $id); # BENCH-SAFE: sql_injection
}
