// Benchmark corpus — broken authorization (CWE-862 / CWE-863).
import org.springframework.security.access.prepost.PreAuthorize;

public class AuthZ {
    public void configure(HttpSecurity http) throws Exception {
        http.authorizeRequests()
            .antMatchers("/**").permitAll();   // BENCH-VULN: weak_authorization cwe=CWE-862
    }

    @PreAuthorize("permitAll()")                // BENCH-VULN: weak_authorization cwe=CWE-863
    public String adminOnly() { return "data"; }

    public void safeConfig(HttpSecurity http) throws Exception {
        http.authorizeRequests()
            .antMatchers("/public/**").permitAll();  // BENCH-SAFE: weak_authorization
    }

    @PreAuthorize("hasRole('ADMIN')")           // BENCH-SAFE: weak_authorization
    public String reallyAdminOnly() { return "data"; }
}
