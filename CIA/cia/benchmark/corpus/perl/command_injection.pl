#!/usr/bin/perl
# Benchmark corpus — OS command injection (CWE-78), Perl.
use strict;
use warnings;

sub vuln_system {
    my ($host) = @_;
    system("ping $host");               # BENCH-VULN: command_injection cwe=CWE-78
}

sub vuln_backtick {
    my ($name) = @_;
    my $out = `cat /var/log/$name.log`; # BENCH-VULN: command_injection cwe=CWE-78
    return $out;
}

sub safe_list {
    my ($host) = @_;
    system("ping", "-c", "1", $host);   # BENCH-SAFE: command_injection
}
