"""Language-aware vulnerability pattern rules (synthetic fixtures, positive and negative cases)."""

from __future__ import annotations

import pytest

from cia.analyzers.base import FileTask
from cia.core.config import CIASettings
from cia.core.constants import Verification
from cia.security.rules import RULES
from cia.security.scanner import scan_text


def ids(rel: str, lang: str, text: str) -> list[str]:
    t = FileTask(1, "/dev/null", rel, rel.rsplit("/", 1)[-1], lang, "source", 0, None, "utf-8", None, False)
    return [f.rule_id for f in scan_text(text, None, t, CIASettings())]


@pytest.mark.parametrize(
    "rel,lang,code,expected",
    [
        ("a.py", "Python", 'cur.execute(f"SELECT * FROM t WHERE id={uid}")', "CIA-SEC-SQLI-PY-FSTRING"),
        ("a.py", "Python", 'cur.execute("SELECT * FROM t WHERE id=%s" % uid)', "CIA-SEC-SQLI-PY-FORMAT"),
        # SQL that embeds quotes must still be caught (regression: the body regex used to stop at the first quote).
        ("a.py", "Python", 'cur.execute(f"SELECT * FROM t WHERE name = \'{name}\'")', "CIA-SEC-SQLI-PY-FSTRING"),
        ("a.py", "Python", 'cur.execute("SELECT * FROM t WHERE name = \'" + name + "\'")', "CIA-SEC-SQLI-PY-FORMAT"),
        ("a.py", "Python", 'cur.execute("SELECT * FROM t WHERE name = \'{}\'".format(name))', "CIA-SEC-SQLI-PY-FORMAT"),
        ("a.js", "JavaScript", "db.query(`SELECT * FROM t WHERE id = ${req.params.id}`)", "CIA-SEC-SQLI-JS-TEMPLATE"),
        ("A.cs", "C#", 'var cmd = new SqlCommand("SELECT * FROM t WHERE n=\'" + name + "\'", conn);', "CIA-SEC-SQLI-CS"),
        # Namespace-qualified command type must also be caught (regression: used to require `new SqlCommand`).
        ("A.cs", "C#", 'var cmd = new System.Data.SqlClient.SqlCommand("SELECT * FROM t WHERE n=\'" + name + "\'", conn);', "CIA-SEC-SQLI-CS"),
        ("A.java", "Java", 'stmt.executeQuery("SELECT * FROM t WHERE id=" + id);', "CIA-SEC-SQLI-JAVA"),
        ("a.php", "PHP", '$r = mysqli_query($c, "SELECT * FROM t WHERE id=" . $_GET["id"]);', "CIA-SEC-SQLI-PHP-REQUEST"),
        ("a.py", "Python", 'os.system("ping " + host)', "CIA-SEC-CMDI-PY-SYSTEM"),
        ("a.py", "Python", "subprocess.run(cmd, shell=True)", "CIA-SEC-CMDI-PY-SHELL"),
        ("A.java", "Java", 'Runtime.getRuntime().exec("ls " + dir);', "CIA-SEC-CMDI-JAVA"),
        ("A.cs", "C#", 'Process.Start("cmd.exe", "/c " + arg);', "CIA-SEC-CMDI-CS"),
        ("a.php", "PHP", "system('ping ' . $_GET['h']);", "CIA-SEC-CMDI-PHP"),
        ("a.js", "JavaScript", "exec(`git clone ${repo}`)", "CIA-SEC-CMDI-JS"),
        ("a.php", "PHP", "include($_GET['page'] . '.php');", "CIA-SEC-PATH-PHP-INCLUDE"),
        ("a.js", "JavaScript", "res.sendFile(path.join(base, req.query.f))", "CIA-SEC-PATH-JS"),
        ("a.py", "Python", "data = pickle.loads(blob)", "CIA-SEC-DESER-PICKLE"),
        ("a.py", "Python", "cfg = yaml.load(fh)", "CIA-SEC-DESER-YAML"),
        ("A.cs", "C#", "var f = new BinaryFormatter();", "CIA-SEC-DESER-DOTNET"),
        ("A.cs", "C#", "TypeNameHandling = TypeNameHandling.All,", "CIA-SEC-DESER-DOTNET"),
        ("A.java", "Java", "ObjectInputStream in = new ObjectInputStream(sock.getInputStream());", "CIA-SEC-DESER-JAVA"),
        ("a.php", "PHP", "$o = unserialize($_COOKIE['state']);", "CIA-SEC-DESER-PHP"),
        ("a.py", "Python", "h = hashlib.md5(password.encode()).hexdigest()", "CIA-SEC-CRYPTO-WEAK-PWHASH"),
        ("A.java", "Java", 'Cipher c = Cipher.getInstance("DES/ECB/PKCS5Padding");', "CIA-SEC-CRYPTO-WEAK-CIPHER"),
        ("a.js", "JavaScript", "const token = Math.random().toString(36)", "CIA-SEC-CRYPTO-WEAK-RANDOM"),
        ("a.py", "Python", "requests.get(url, verify=False)", "CIA-SEC-TLS-PY-VERIFY"),
        ("a.js", "JavaScript", "https.request({ rejectUnauthorized: false })", "CIA-SEC-TLS-NODE"),
        ("A.cs", "C#", "handler.ServerCertificateCustomValidationCallback = (m, c, ch, e) => true;", "CIA-SEC-TLS-DOTNET"),
        ("a.php", "PHP", "curl_setopt($ch, CURLOPT_SSL_VERIFYPEER, false);", "CIA-SEC-TLS-PHP-CURL"),
        ("proj/settings.py", "Python", "DEBUG = True", "CIA-SEC-DEBUG-DJANGO"),
        ("app.py", "Python", "app.run(host='0.0.0.0', debug=True)", "CIA-SEC-DEBUG-FLASK"),
        ("web.config", "XML", '<customErrors mode="Off" />', "CIA-SEC-DEBUG-ASPNET-ERRORS"),
        ("Startup.cs", "C#", "app.UseDeveloperExceptionPage();", "CIA-SEC-DEBUG-DEVEXCEPTION"),
        ("a.py", "Python", 'jwt.decode(tok, options={"verify_signature": False})', "CIA-SEC-AUTH-JWT-NOVERIFY"),
        ("a.js", "JavaScript", "app.use(cors({ origin: '*', credentials: true }))", "CIA-SEC-AUTH-CORS-CREDENTIALS"),
        ("views.py", "Python", "@csrf_exempt", "CIA-SEC-AUTH-CSRF-EXEMPT"),
        ("docker-compose.yml", "YAML", "    privileged: true", "CIA-SEC-CONTAINER-PRIVILEGED"),
        ("docker-compose.yml", "YAML", "      - /var/run/docker.sock:/var/run/docker.sock", "CIA-SEC-CONTAINER-DOCKER-SOCK"),
        ("docker-compose.yml", "YAML", "    network_mode: host", "CIA-SEC-CONTAINER-HOST-NAMESPACE"),
        # SSRF (CWE-918): URL built from non-constant data / request input.
        ("a.py", "Python", 'requests.get("http://" + host + "/x")', "CIA-SEC-SSRF-PY"),
        ("a.py", "Python", 'httpx.get(f"http://{host}/x")', "CIA-SEC-SSRF-PY"),
        ("a.js", "JavaScript", "axios.get(`http://${host}/x`)", "CIA-SEC-SSRF-JS"),
        ("a.js", "JavaScript", "fetch(req.query.url)", "CIA-SEC-SSRF-JS"),
        ("a.php", "PHP", 'curl_setopt($ch, CURLOPT_URL, $_GET["u"]);', "CIA-SEC-SSRF-PHP"),
        ("A.java", "Java", 'URL u = new URL(request.getParameter("u"));', "CIA-SEC-SSRF-JAVA"),
        ("A.cs", "C#", 'var r = WebRequest.Create("http://" + host);', "CIA-SEC-SSRF-CS"),
        # Broken authentication (CWE-287) / missing-authn-for-critical-function (CWE-306).
        ("views.py", "Python", "    authentication_classes = []", "CIA-SEC-AUTH-DRF-NO-AUTHN"),
        ("auth.py", "Python", '    if password == "sup3rsecret":', "CIA-SEC-AUTH-HARDCODED-CRED"),
        ("auth.js", "JavaScript", '  if (token === "s3cr3t-value") return true;', "CIA-SEC-AUTH-HARDCODED-CRED"),
        ("Login.java", "Java", '    if (password.equals("letmein123")) {', "CIA-SEC-AUTH-HARDCODED-CRED"),
        ("application.properties", "Properties", "management.endpoints.web.exposure.include=*", "CIA-SEC-AUTH-ACTUATOR-OPEN"),
        ("application.properties", "Properties", "management.security.enabled=false", "CIA-SEC-AUTH-ACTUATOR-OPEN"),
        # Missing / incorrect authorization (CWE-862 / CWE-863).
        ("views.py", "Python", "    permission_classes = [AllowAny]", "CIA-SEC-AUTHZ-DRF-ALLOWANY"),
        ("views.py", "Python", "    permission_classes = []", "CIA-SEC-AUTHZ-DRF-ALLOWANY"),
        ("Security.java", "Java", '        .antMatchers("/**").permitAll();', "CIA-SEC-AUTHZ-SPRING-WILDCARD-PERMITALL"),
        ("Ctrl.java", "Java", '    @PreAuthorize("permitAll()")', "CIA-SEC-AUTHZ-PREAUTH-ALWAYS-TRUE"),
        # Improper privilege management (CWE-269) / incorrect default permissions (CWE-276).
        ("views.py", "Python", '    user.is_staff = request.POST.get("s")', "CIA-SEC-PRIV-CLIENT-ROLE"),
        ("views.py", "Python", "    return User.objects.create(**request.POST)", "CIA-SEC-PRIV-MASS-ASSIGN"),
        ("util.py", "Python", "    os.chmod(path, 0o777)", "CIA-SEC-PERM-WORLD-WRITABLE"),
        ("deploy.sh", "Shell", "chmod 666 /var/data", "CIA-SEC-PERM-WORLD-WRITABLE"),
        ("Perms.cs", "C#", 'new FileSystemAccessRule("Everyone", FileSystemRights.FullControl, AccessControlType.Allow);', "CIA-SEC-PERM-EVERYONE"),
        ("Perms.java", "Java", "        f.setWritable(true, false);", "CIA-SEC-PERM-EVERYONE"),
        # XSS (CWE-79), XXE (CWE-611), debug exposure (CWE-489/209).
        ("page.php", "PHP", 'echo $_GET["name"];', "CIA-SEC-XSS-PHP-ECHO"),
        ("app.js", "JavaScript", "el.innerHTML = userInput;", "CIA-SEC-XSS-RAW-HTML"),
        ("parse.py", "Python", "p = etree.XMLParser(resolve_entities=True)", "CIA-SEC-XXE"),
        ("settings.py", "Python", "DEBUG = True", "CIA-SEC-DEBUG-DJANGO"),
        ("app.py", "Python", "app.run(debug=True)", "CIA-SEC-DEBUG-FLASK"),
        # Go / Ruby injection idioms.
        ("main.go", "Go", 'exec.Command("sh", "-c", "ping "+userInput)', "CIA-SEC-CMDI-GO"),
        ("client.go", "Go", 'http.Get("http://" + host + "/x")', "CIA-SEC-SSRF-GO"),
        ("svc.rb", "Ruby", 'system("ping #{user_input}")', "CIA-SEC-CMDI-RUBY"),
        ("model.rb", "Ruby", 'User.where("name = \'#{name}\'")', "CIA-SEC-SQLI-RUBY"),
        ("run.rb", "Ruby", "eval(expr)", "CIA-SEC-CODE-RUBY"),
        # Kotlin / Rust injection idioms.
        ("Svc.kt", "Kotlin", 'Runtime.getRuntime().exec("ping $host")', "CIA-SEC-CMDI-KOTLIN"),
        ("Dao.kt", "Kotlin", 'stmt.executeQuery("SELECT * FROM t WHERE id = $id")', "CIA-SEC-SQLI-KOTLIN"),
        ("main.rs", "Rust", 'Command::new("sh").arg("-c").arg(format!("ping {}", x))', "CIA-SEC-CMDI-RUST"),
        ("db.rs", "Rust", 'let q = format!("SELECT * FROM t WHERE n = \'{}\'", name);', "CIA-SEC-SQLI-RUST"),
        ("http.rs", "Rust", 'reqwest::get(format!("http://{}/s", host))', "CIA-SEC-SSRF-RUST"),
        # C / C++ injection, format string, dangerous functions.
        ("svc.c", "C", "    system(cmd);", "CIA-SEC-CMDI-C"),
        ("log.c", "C", "    printf(userInput);", "CIA-SEC-FORMAT-STRING-C"),
        ("log.c", "C", "    fprintf(stderr, userInput);", "CIA-SEC-FORMAT-STRING-C"),
        ("buf.c", "C", "    strcpy(dst, src);", "CIA-SEC-DANGEROUS-FUNC-C"),
        ("app.cpp", "C++", "    system(cmd.c_str());", "CIA-SEC-CMDI-C"),
        # Swift / Scala interpolation idioms.
        ("Cmd.swift", "Swift", 'system("ping \\(userInput)")', "CIA-SEC-CMDI-SWIFT"),
        ("Db.swift", "Swift", 'sqlite3_exec(db, "SELECT * FROM t WHERE n = \\(name)", nil)', "CIA-SEC-SQLI-SWIFT"),
        ("Net.swift", "Swift", 'let u = URL(string: "http://\\(host)/x")', "CIA-SEC-SSRF-SWIFT"),
        ("Cmd.scala", "Scala", 'Runtime.getRuntime.exec(s"ping $host")', "CIA-SEC-CMDI-SCALA"),
        ("Dao.scala", "Scala", 'stmt.executeQuery(s"SELECT * FROM t WHERE id = $id")', "CIA-SEC-SQLI-SCALA"),
        # Dart / Perl interpolation idioms.
        ("app.dart", "Dart", "await Process.run('sh', ['-c', 'ping $x']);", "CIA-SEC-CMDI-DART"),
        ("db.dart", "Dart", "db.rawQuery('SELECT * FROM t WHERE id = $id');", "CIA-SEC-SQLI-DART"),
        ("net.dart", "Dart", "http.get(Uri.parse('http://$host/x'));", "CIA-SEC-SSRF-DART"),
        ("svc.pl", "Perl", 'system("ping $host");', "CIA-SEC-CMDI-PERL"),
        ("dao.pl", "Perl", '$dbh->do("DELETE FROM t WHERE id = $id");', "CIA-SEC-SQLI-PERL"),
        # Elixir / Haskell interpolation & concatenation idioms.
        ("cmd.ex", "Elixir", 'System.shell("rm -rf #{path}")', "CIA-SEC-CMDI-ELIXIR"),
        ("dao.ex", "Elixir", 'SQL.query(repo, "SELECT * FROM t WHERE id = #{id}")', "CIA-SEC-SQLI-ELIXIR"),
        ("net.ex", "Elixir", 'HTTPoison.get("http://#{host}/x")', "CIA-SEC-SSRF-ELIXIR"),
        ("Cmd.hs", "Haskell", 'system ("ping " ++ userInput)', "CIA-SEC-CMDI-HASKELL"),
        ("Dao.hs", "Haskell", 'run conn (fromString ("SELECT * FROM t WHERE n = \'" ++ name ++ "\'")) []', "CIA-SEC-SQLI-HASKELL"),
        # Lua / PowerShell idioms.
        ("cmd.lua", "Lua", 'os.execute("rm -rf " .. path)', "CIA-SEC-CMDI-LUA"),
        ("dao.lua", "Lua", 'conn:execute("SELECT * FROM t WHERE id = " .. id)', "CIA-SEC-SQLI-LUA"),
        ("net.lua", "Lua", 'http.request("http://" .. host .. "/x")', "CIA-SEC-SSRF-LUA"),
        ("cmd.ps1", "PowerShell", 'Invoke-Expression "Get-Content $UserInput"', "CIA-SEC-CMDI-POWERSHELL"),
        ("dao.ps1", "PowerShell", '$cmd.CommandText = "SELECT * FROM t WHERE id = $Id"', "CIA-SEC-SQLI-POWERSHELL"),
        ("net.ps1", "PowerShell", 'Invoke-WebRequest "http://$Host/x"', "CIA-SEC-SSRF-POWERSHELL"),
        # TypeScript is covered by the JavaScript rules (no TS-specific rule needed).
        ("app.ts", "TypeScript", "execSync(`ping ${host}`)", "CIA-SEC-CMDI-JS"),
        ("app.ts", "TypeScript", "db.query(`SELECT * FROM t WHERE id = ${id}`)", "CIA-SEC-SQLI-JS-TEMPLATE"),
        # Groovy GString idioms.
        ("build.groovy", "Groovy", '"ping ${host}".execute()', "CIA-SEC-CMDI-GROOVY"),
        ("Jenkinsfile.groovy", "Groovy", 'sh "git checkout ${ref}"', "CIA-SEC-CMDI-GROOVY"),
        ("dao.groovy", "Groovy", 'sql.rows("SELECT * FROM t WHERE id = ${id}")', "CIA-SEC-SQLI-GROOVY"),
        ("net.groovy", "Groovy", 'new URL("http://${host}/x").text', "CIA-SEC-SSRF-GROOVY"),
        # Weak hash (CWE-328) and non-cryptographic PRNG (CWE-338) in Java — literal weak algorithms / java.util.Random.
        ("Hash.java", "Java", 'MessageDigest md = java.security.MessageDigest.getInstance("MD5");', "CIA-SEC-CRYPTO-WEAK-HASH-JAVA"),
        ("Hash.java", "Java", 'MessageDigest md = MessageDigest.getInstance("SHA-1");', "CIA-SEC-CRYPTO-WEAK-HASH-JAVA"),
        ("Hash.java", "Java", "String h = org.apache.commons.codec.digest.DigestUtils.md5Hex(data);", "CIA-SEC-CRYPTO-WEAK-HASH-JAVA"),
        ("Rng.java", "Java", "float r = new java.util.Random().nextFloat();", "CIA-SEC-CRYPTO-WEAK-RANDOM-JAVA"),
        ("Rng.java", "Java", "int n = (int) (Math.random() * 100);", "CIA-SEC-CRYPTO-WEAK-RANDOM-JAVA"),
    ],
)
def test_positive(rel, lang, code, expected):
    assert expected in ids(rel, lang, code)


@pytest.mark.parametrize(
    "rel,lang,code,forbidden",
    [
        ("a.py", "Python", 'cur.execute("SELECT * FROM t WHERE id = %s", (uid,))', "CIA-SEC-SQLI-PY-FORMAT"),
        ("a.py", "Python", "cfg = yaml.load(fh, Loader=yaml.SafeLoader)", "CIA-SEC-DESER-YAML"),
        ("a.py", "Python", "cfg = yaml.safe_load(fh)", "CIA-SEC-DESER-YAML"),
        ("a.py", "Python", "DEBUG = True", "CIA-SEC-DEBUG-DJANGO"),  # not a settings module
        ("Startup.cs", "C#", "if (env.IsDevelopment()) {\n app.UseDeveloperExceptionPage();\n}", "CIA-SEC-DEBUG-DEVEXCEPTION"),
        ("A.java", "Java", 'Cipher c = Cipher.getInstance("AES/GCM/NoPadding");', "CIA-SEC-CRYPTO-WEAK-CIPHER"),
        ("a.js", "JavaScript", "const re = /x/; re.exec(input)", "CIA-SEC-CMDI-JS"),
        ("a.py", "Python", 'os.system("ls -la")', "CIA-SEC-CMDI-PY-SYSTEM"),
        ("a.py", "Python", "requests.get(url, verify=True)", "CIA-SEC-TLS-PY-VERIFY"),
        # SSRF: a constant URL (literal or bare config variable) must NOT be flagged by the pattern rule.
        ("a.py", "Python", 'requests.get("https://api.example.com/health")', "CIA-SEC-SSRF-PY"),
        ("a.py", "Python", "requests.get(API_URL)", "CIA-SEC-SSRF-PY"),
        ("a.js", "JavaScript", 'axios.get("https://api.example.com/health")', "CIA-SEC-SSRF-JS"),
        ("a.js", "JavaScript", 'fetch("/api/users")', "CIA-SEC-SSRF-JS"),
        ("A.cs", "C#", 'var r = WebRequest.Create("https://api.example.com");', "CIA-SEC-SSRF-CS"),
        # Auth/authz: safe look-alikes must NOT be flagged.
        ("auth.py", "Python", '    if password == os.environ["PW"]:', "CIA-SEC-AUTH-HARDCODED-CRED"),
        ("auth.py", "Python", '    if password == request.form["pw"]:', "CIA-SEC-AUTH-HARDCODED-CRED"),
        ("auth.py", "Python", '    if password == "":', "CIA-SEC-AUTH-HARDCODED-CRED"),
        ("views.py", "Python", "    permission_classes = [IsAuthenticated]", "CIA-SEC-AUTHZ-DRF-ALLOWANY"),
        ("Security.java", "Java", '        .antMatchers("/public/**").permitAll();', "CIA-SEC-AUTHZ-SPRING-WILDCARD-PERMITALL"),
        ("Ctrl.java", "Java", "    @PreAuthorize(\"hasRole('ADMIN')\")", "CIA-SEC-AUTHZ-PREAUTH-ALWAYS-TRUE"),
        # Privilege/permissions: safe look-alikes must NOT be flagged.
        ("views.py", "Python", "    user.is_staff = False", "CIA-SEC-PRIV-CLIENT-ROLE"),
        ("util.py", "Python", "    os.chmod(path, 0o640)", "CIA-SEC-PERM-WORLD-WRITABLE"),
        ("deploy.sh", "Shell", "chmod 750 /opt/app", "CIA-SEC-PERM-WORLD-WRITABLE"),
        ("Perms.java", "Java", "        f.setWritable(true, true);", "CIA-SEC-PERM-EVERYONE"),
        ("page.php", "PHP", 'echo htmlspecialchars($_GET["name"], ENT_QUOTES);', "CIA-SEC-XSS-PHP-ECHO"),
        ("app.js", "JavaScript", "el.textContent = userInput;", "CIA-SEC-XSS-RAW-HTML"),
        # DEBUG = True only matters in a Django settings module, so a non-settings file must not flag it.
        ("config.py", "Python", "DEBUG = True", "CIA-SEC-DEBUG-DJANGO"),
        # Go / Ruby safe look-alikes: argument-list exec and parameterised query must not flag.
        ("main.go", "Go", 'exec.Command("ping", "-c", "1", host)', "CIA-SEC-CMDI-GO"),
        ("client.go", "Go", 'http.Get("https://api.example.com/health")', "CIA-SEC-SSRF-GO"),
        ("svc.rb", "Ruby", 'system("ping", "-c", "1", host)', "CIA-SEC-CMDI-RUBY"),
        ("model.rb", "Ruby", 'User.where("name = ?", name)', "CIA-SEC-SQLI-RUBY"),
        ("Svc.kt", "Kotlin", 'ProcessBuilder(listOf("ping", "-c", "1", host)).start()', "CIA-SEC-CMDI-KOTLIN"),
        ("Dao.kt", "Kotlin", 'conn.prepareStatement("SELECT * FROM t WHERE id = ?")', "CIA-SEC-SQLI-KOTLIN"),
        ("main.rs", "Rust", 'Command::new("ping").arg("-c").arg("1").arg(host)', "CIA-SEC-CMDI-RUST"),
        ("http.rs", "Rust", 'reqwest::get("https://api.example.com/health")', "CIA-SEC-SSRF-RUST"),
        ("svc.c", "C", '    system("/bin/ls -la");', "CIA-SEC-CMDI-C"),
        ("log.c", "C", '    printf("%s", userInput);', "CIA-SEC-FORMAT-STRING-C"),
        ("log.c", "C", '    fprintf(stderr, "%s\\n", userInput);', "CIA-SEC-FORMAT-STRING-C"),
        ("buf.c", "C", "    strncpy(dst, src, n);", "CIA-SEC-DANGEROUS-FUNC-C"),
        ("Cmd.swift", "Swift", '    task.arguments = ["-c", "1", host]', "CIA-SEC-CMDI-SWIFT"),
        ("Net.swift", "Swift", 'let u = URL(string: "https://api.example.com/health")', "CIA-SEC-SSRF-SWIFT"),
        ("Cmd.scala", "Scala", 'new ProcessBuilder("ping", "-c", "1", host).start()', "CIA-SEC-CMDI-SCALA"),
        ("Dao.scala", "Scala", 'conn.prepareStatement("SELECT * FROM t WHERE id = ?")', "CIA-SEC-SQLI-SCALA"),
        ("app.dart", "Dart", "await Process.run('ping', ['-c', '1', host]);", "CIA-SEC-CMDI-DART"),
        ("db.dart", "Dart", "db.rawQuery('SELECT * FROM t WHERE id = ?', [id]);", "CIA-SEC-SQLI-DART"),
        ("net.dart", "Dart", "http.get(Uri.parse('https://api.example.com/health'));", "CIA-SEC-SSRF-DART"),
        ("svc.pl", "Perl", 'system("ping", "-c", "1", $host);', "CIA-SEC-CMDI-PERL"),
        ("dao.pl", "Perl", '$dbh->do("DELETE FROM t WHERE id = ?", undef, $id);', "CIA-SEC-SQLI-PERL"),
        ("cmd.ex", "Elixir", 'System.cmd("ping", ["-c", "1", host])', "CIA-SEC-CMDI-ELIXIR"),
        ("dao.ex", "Elixir", 'SQL.query(repo, "SELECT * FROM t WHERE id = $1", [id])', "CIA-SEC-SQLI-ELIXIR"),
        ("net.ex", "Elixir", 'HTTPoison.get("https://api.example.com/health")', "CIA-SEC-SSRF-ELIXIR"),
        ("Cmd.hs", "Haskell", 'callProcess "ping" ["-c", "1", host]', "CIA-SEC-CMDI-HASKELL"),
        ("Dao.hs", "Haskell", 'run conn "SELECT * FROM t WHERE n = ?" [toSql name]', "CIA-SEC-SQLI-HASKELL"),
        ("cmd.lua", "Lua", 'os.execute("ls -la /tmp")', "CIA-SEC-CMDI-LUA"),
        ("dao.lua", "Lua", 'conn:prepare("SELECT * FROM t WHERE id = ?")', "CIA-SEC-SQLI-LUA"),
        ("net.lua", "Lua", 'http.request("https://api.example.com/health")', "CIA-SEC-SSRF-LUA"),
        ("cmd.ps1", "PowerShell", 'Get-Content "C:\\logs\\app.log"', "CIA-SEC-CMDI-POWERSHELL"),
        ("net.ps1", "PowerShell", 'Invoke-WebRequest "https://api.example.com/health"', "CIA-SEC-SSRF-POWERSHELL"),
        ("build.groovy", "Groovy", '["ping", "-c", "1", host].execute()', "CIA-SEC-CMDI-GROOVY"),
        ("dao.groovy", "Groovy", 'sql.rows("SELECT * FROM t WHERE id = ?", [id])', "CIA-SEC-SQLI-GROOVY"),
        ("net.groovy", "Groovy", 'new URL("https://api.example.com/health").text', "CIA-SEC-SSRF-GROOVY"),
        # Strong hash / CSPRNG must NOT be flagged as weak.
        ("Hash.java", "Java", 'MessageDigest md = MessageDigest.getInstance("SHA-256");', "CIA-SEC-CRYPTO-WEAK-HASH-JAVA"),
        ("Hash.java", "Java", 'MessageDigest md = MessageDigest.getInstance("SHA-512", "SUN");', "CIA-SEC-CRYPTO-WEAK-HASH-JAVA"),
        ("Rng.java", "Java", 'int n = java.security.SecureRandom.getInstance("SHA1PRNG").nextInt(99);', "CIA-SEC-CRYPTO-WEAK-RANDOM-JAVA"),
        ("Rng.java", "Java", "SecureRandom sr = new SecureRandom(); int n = sr.nextInt();", "CIA-SEC-CRYPTO-WEAK-RANDOM-JAVA"),
    ],
)
def test_negative(rel, lang, code, forbidden):
    assert forbidden not in ids(rel, lang, code)


def test_dockerfile_procedural_checks():
    good = "FROM python:3.12-slim AS build\nRUN pip install x\nFROM build\nUSER app\n"
    assert not {"CIA-SEC-DOCKER-UNPINNED-BASE", "CIA-SEC-DOCKER-NO-USER"} & set(ids("Dockerfile", "Dockerfile", good))
    bad = "FROM ubuntu:latest\nADD https://example.org/tool.sh /tool.sh\nRUN curl -sSL https://example.org/i.sh | sh\nUSER root\n"
    got = set(ids("Dockerfile", "Dockerfile", bad))
    assert {"CIA-SEC-DOCKER-UNPINNED-BASE", "CIA-SEC-DOCKER-ADD-URL", "CIA-SEC-DOCKER-CURL-PIPE-SH", "CIA-SEC-DOCKER-USER-ROOT"} <= got
    assert "CIA-SEC-DOCKER-NO-USER" in ids("Dockerfile", "Dockerfile", "FROM node\nCMD [\"node\"]\n")
    assert "CIA-SEC-DOCKER-UNPINNED-BASE" not in ids("Dockerfile", "Dockerfile", "FROM node@sha256:" + "a" * 64 + "\nUSER node\n")


def test_rule_metadata_complete_and_verification_values_valid():
    allowed = {Verification.CONFIRMED, Verification.POTENTIAL, Verification.HEURISTIC}
    seen = set()
    for r in RULES:
        assert r.rule_id not in seen
        seen.add(r.rule_id)
        assert r.verification in allowed
        assert r.finding_class in {"secret", "vulnerability", "misconfiguration", "weakness"}
        assert r.description and r.remediation, r.rule_id
        if r.verification == Verification.CONFIRMED:
            # confirmed is reserved for facts visible in the matched text itself
            assert r.category in {"debug_exposure", "container"}, r.rule_id


def test_findings_carry_line_and_evidence():
    t = FileTask(1, "/dev/null", "a.py", "a.py", "Python", "source", 0, None, "utf-8", None, False)
    f = scan_text("x = 1\ny = 2\nrequests.get(u, verify=False)\n", None, t, CIASettings())
    v = [x for x in f if x.rule_id == "CIA-SEC-TLS-PY-VERIFY"][0]
    assert v.line == 3 and "verify=False" in v.evidence and v.cwe == "CWE-295"
