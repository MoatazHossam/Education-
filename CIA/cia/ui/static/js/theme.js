/* CIA dashboard colour-theme picker.
   Loaded from <head> (before paint) so the saved theme applies with no flash.
   Must be an external file: the dashboard CSP is `script-src 'self'` (no inline scripts).
   Themes: light (default), dark, high-contrast. Bootstrap components follow data-bs-theme. */
(function () {
  var THEMES = ["light", "teal", "dark", "high-contrast"];
  var root = document.documentElement;

  function resolve(t) {
    if (THEMES.indexOf(t) >= 0) return t;
    return (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches) ? "dark" : "light";
  }
  function apply(t, persist) {
    root.setAttribute("data-theme", t);
    root.setAttribute("data-bs-theme", t === "dark" ? "dark" : "light");
    if (persist) { try { localStorage.setItem("cia-theme", t); } catch (e) {} }
  }

  // 1) Apply immediately, before first paint.
  var saved;
  try { saved = localStorage.getItem("cia-theme"); } catch (e) { saved = null; }
  apply(resolve(saved), false);

  // 2) Wire the navbar picker once the DOM is ready.
  function mark() {
    var cur = root.getAttribute("data-theme") || "light";
    var opts = document.querySelectorAll(".cia-theme-opt");
    for (var i = 0; i < opts.length; i++) {
      var on = opts[i].getAttribute("data-theme-value") === cur;
      opts[i].classList.toggle("active", on);
      if (on) { opts[i].setAttribute("aria-current", "true"); } else { opts[i].removeAttribute("aria-current"); }
    }
  }
  function wire() {
    var opts = document.querySelectorAll(".cia-theme-opt");
    for (var i = 0; i < opts.length; i++) {
      (function (btn) {
        btn.addEventListener("click", function () { apply(btn.getAttribute("data-theme-value"), true); mark(); });
      })(opts[i]);
    }
    mark();
  }
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", wire);
  } else {
    wire();
  }
})();
