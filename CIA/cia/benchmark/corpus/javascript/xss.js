// Benchmark corpus — cross-site scripting (CWE-79).

function vulnInnerHtml(el, userInput) {
  el.innerHTML = userInput;                 // BENCH-VULN: xss cwe=CWE-79
}

function vulnDocWrite() {
  document.write(location.hash);            // BENCH-VULN: xss cwe=CWE-79
}

function render(data) {
  return <div dangerouslySetInnerHTML={{ __html: data }} />;  // BENCH-VULN: xss cwe=CWE-79
}

function safeTextContent(el, userInput) {
  el.textContent = userInput;               // BENCH-SAFE: xss
}

module.exports = { vulnInnerHtml, vulnDocWrite, render, safeTextContent };
