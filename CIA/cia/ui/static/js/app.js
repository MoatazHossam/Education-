/* CIA dashboard client. Data from the API is always inserted as text (textContent / text nodes). */
(function () {
  "use strict";

  var TOKEN = (document.querySelector('meta[name="cia-token"]') || {}).content || "";
  var BODY = document.body;
  var PAGE = BODY.dataset.page;
  var RUN = BODY.dataset.runId;
  var UID = BODY.dataset.uid;

  // ------------------------------------------------------------------ helpers
  function el(tag, props) {
    var e = document.createElement(tag);
    props = props || {};
    Object.keys(props).forEach(function (k) {
      var v = props[k];
      if (v === undefined || v === null) return;
      if (k === "text") e.textContent = String(v);
      else if (k === "cls") e.className = v;
      else if (k === "on") Object.keys(v).forEach(function (ev) { e.addEventListener(ev, v[ev]); });
      else e.setAttribute(k, v);
    });
    for (var i = 2; i < arguments.length; i++) append(e, arguments[i]);
    return e;
  }
  function append(parent) {
    for (var i = 1; i < arguments.length; i++) {
      var child = arguments[i];
      if (child === undefined || child === null || child === false) continue;
      if (Array.isArray(child)) { child.forEach(function (c) { append(parent, c); }); continue; }
      parent.appendChild(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return parent;
  }
  function clear(node) { while (node && node.firstChild) node.removeChild(node.firstChild); return node; }
  function $(id) { return document.getElementById(id); }
  function fmtNum(n) { return n === null || n === undefined ? "–" : Number(n).toLocaleString(); }
  function fmtBytes(b) {
    if (b === null || b === undefined) return "–";
    var u = ["B", "KB", "MB", "GB", "TB"], i = 0, v = Number(b);
    while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
    return (i ? v.toFixed(1) : v) + " " + u[i];
  }
  function fmtDuration(s) {
    if (s === null || s === undefined) return "–";
    s = Math.round(s);
    var h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
    return (h ? h + "h " : "") + (h || m ? m + "m " : "") + sec + "s";
  }
  function toast(msg, isError) {
    var area = $("toast-area");
    if (!area) return;
    var t = el("div", { cls: "cia-toast" + (isError ? " error" : ""), role: isError ? "alert" : "status", text: msg });
    area.appendChild(t);
    setTimeout(function () { if (t.parentNode) t.parentNode.removeChild(t); }, isError ? 9000 : 5000);
  }
  function api(method, url, body) {
    var opts = { method: method, headers: { "Accept": "application/json" } };
    if (method !== "GET") opts.headers["X-CIA-Token"] = TOKEN;
    if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
    return fetch(url, opts).then(function (r) {
      return r.text().then(function (txt) {
        var data = null;
        try { data = txt ? JSON.parse(txt) : null; } catch (e) { data = { detail: txt }; }
        if (!r.ok) { var err = new Error((data && data.detail) || ("HTTP " + r.status)); err.status = r.status; throw err; }
        return data;
      });
    });
  }
  function sevBadge(sev) { return el("span", { cls: "sev sev-" + (sev || "info"), text: sev === "info" ? "info" : (sev || "–") }); }
  function basisBadge(basis) {
    var labels = { observed: "Observed", static_analysis: "Static analysis", ai_interpretation: "AI interpretation", hypothesis: "Hypothesis", recommendation: "Recommendation" };
    return el("span", { cls: "basis basis-" + (basis || "hypothesis"), text: labels[basis] || basis || "unknown" });
  }
  // Evidence tier for a security finding: data-flow (reachability-backed) vs pattern (rule match only).
  function tierBadge(basis) {
    if (!basis) return null;
    var labels = { dataflow: "data-flow", pattern: "pattern" };
    var titles = {
      dataflow: "Backed by data-flow / taint reachability: a value was traced from a request source into a sink.",
      pattern: "Pattern-rule match: a suspicious construct was seen; no data-flow was traced."
    };
    return el("span", { cls: "tier tier-" + basis, text: labels[basis] || basis, title: titles[basis] || "" });
  }
  function evidenceLink(path, line) {
    if (!path) return el("span", { cls: "text-body-secondary", text: "–" });
    var href = "/runs/" + encodeURIComponent(RUN) + "/evidence?path=" + encodeURIComponent(path) + (line ? "&line=" + line : "");
    return el("a", { href: href, cls: "font-monospace small text-break-all", text: path + (line ? ":" + line : "") });
  }
  function dlRow(dl, label, value) {
    append(dl, el("dt", { cls: "col-5 text-body-secondary fw-normal", text: label }));
    append(dl, el("dd", { cls: "col-7 text-break" }, value === null || value === undefined || value === "" ? "–" : value));
  }
  function sevSummary(counts) {
    var order = ["critical", "high", "medium", "low", "info"];
    var wrap = el("div", { cls: "d-flex flex-wrap gap-1" });
    var any = false;
    order.forEach(function (s) { if (counts && counts[s]) { any = true; append(wrap, el("span", { cls: "sev sev-" + s, title: s, text: s[0].toUpperCase() + " " + counts[s] })); } });
    if (!any) append(wrap, el("span", { cls: "small text-body-secondary", text: "none recorded" }));
    return wrap;
  }

  // --------------------------------------------------------------------- home
  function initHome() {
    var form = $("start-form"), status = $("start-status");
    $("btn-dialog").addEventListener("click", function () {
      var b = $("btn-dialog");
      b.disabled = true; status.textContent = "Waiting for the file dialog…";
      api("POST", "/api/browse/dialog").then(function (d) {
        if (d.path) { $("source-path").value = d.path; $("upload-id").value = ""; status.textContent = ""; }
        else status.textContent = d.error || "No file selected.";
      }).catch(function (e) { status.textContent = e.message; }).finally(function () { b.disabled = false; });
    });
    // server-side folder browser
    var current = null;
    var DEFAULT_KEY = "cia.browser.defaultPath";
    function getDefaultDir() { try { return localStorage.getItem(DEFAULT_KEY) || ""; } catch (e) { return ""; } }
    function renderDefaultNote() {
      var note = $("browser-default-note"), clear = $("browser-clear-default"), d = getDefaultDir();
      if (d) { note.textContent = "Opens here by default: " + d; clear.classList.remove("d-none"); }
      else { note.textContent = "No default folder yet — open a folder and press \u201cSet as default\u201d to start here next time."; clear.classList.add("d-none"); }
    }
    function browse(path, fallbackHome) {
      api("GET", "/api/browse" + (path ? "?path=" + encodeURIComponent(path) : "")).then(function (d) {
        current = d;
        $("browser-path").textContent = d.path;
        var drives = clear($("browser-drives"));
        (d.drives || []).forEach(function (dr) { append(drives, el("option", { value: dr, text: dr })); });
        var list = clear($("browser-list"));
        if (!d.entries.length) append(list, el("li", { cls: "list-group-item small text-body-secondary", text: "No folders or .zip files here." }));
        d.entries.forEach(function (e) {
          var btn = el("button", { type: "button", cls: "btn btn-link btn-sm p-0 text-start text-decoration-none" }, (e.type === "dir" ? "📁 " : "🗜️ ") + e.name);
          btn.addEventListener("click", function () {
            if (e.type === "dir") browse(e.path);
            else { $("source-path").value = e.path; $("upload-id").value = ""; toast("Selected " + e.name); }
          });
          var li = el("li", { cls: "list-group-item d-flex justify-content-between align-items-center" }, btn);
          if (e.type === "dir") {
            var use = el("button", { type: "button", cls: "btn btn-outline-secondary btn-sm py-0", text: "Use folder", title: "Analyse this already-extracted folder" });
            use.addEventListener("click", function () { $("source-path").value = e.path; $("upload-id").value = ""; toast("Selected folder " + e.name); });
            append(li, use);
          } else append(li, el("span", { cls: "small text-body-secondary", text: fmtBytes(e.size_bytes) }));
          append(list, li);
        });
      }).catch(function (e) {
        if (fallbackHome && path) { browse(""); toast("Default folder not found; showing your home folder.", true); }
        else toast(e.message, true);
      });
    }
    renderDefaultNote();
    $("browser-panel").addEventListener("show.bs.collapse", function () { if (!current) browse(getDefaultDir(), true); });
    $("browser-up").addEventListener("click", function () { if (current && current.parent) browse(current.parent); });
    $("browser-drives").addEventListener("change", function (ev) { browse(ev.target.value); });
    $("browser-set-default").addEventListener("click", function () {
      if (!current || !current.path) { toast("Open a folder in the list first.", true); return; }
      try { localStorage.setItem(DEFAULT_KEY, current.path); } catch (e) { toast("This browser would not save the default folder.", true); return; }
      renderDefaultNote(); toast("Default folder set: " + current.path);
    });
    $("browser-clear-default").addEventListener("click", function () {
      try { localStorage.removeItem(DEFAULT_KEY); } catch (e) { /* ignore */ }
      renderDefaultNote(); toast("Default folder cleared.");
    });

    // drag and drop upload (raw streaming PUT, with progress)
    var dz = $("dropzone"), fileInput = $("file-input");
    function upload(file) {
      if (!file) return;
      if (!/\.zip$/i.test(file.name)) { toast("Only .zip archives can be uploaded.", true); return; }
      var bar = $("upload-progress"), inner = bar.querySelector(".progress-bar"), st = $("upload-status");
      bar.classList.remove("d-none"); st.textContent = "Uploading " + file.name + " (" + fmtBytes(file.size) + ")…";
      var xhr = new XMLHttpRequest();
      xhr.open("PUT", "/api/uploads?filename=" + encodeURIComponent(file.name));
      xhr.setRequestHeader("X-CIA-Token", TOKEN);
      xhr.setRequestHeader("Content-Type", "application/zip");
      xhr.upload.onprogress = function (ev) {
        if (ev.lengthComputable) { var p = Math.round(100 * ev.loaded / ev.total); inner.style.width = p + "%"; bar.setAttribute("aria-valuenow", p); }
      };
      xhr.onload = function () {
        var d = {}; try { d = JSON.parse(xhr.responseText); } catch (e) { d = {}; }
        if (xhr.status >= 200 && xhr.status < 300) {
          $("upload-id").value = d.upload_id; $("source-path").value = "";
          st.textContent = "Uploaded " + file.name + " – ready to start.";
        } else { st.textContent = "Upload failed: " + (d.detail || xhr.status); }
      };
      xhr.onerror = function () { st.textContent = "Upload failed (connection error)."; };
      xhr.send(file);
    }
    ["dragenter", "dragover"].forEach(function (n) { dz.addEventListener(n, function (ev) { ev.preventDefault(); dz.classList.add("dragover"); }); });
    ["dragleave", "drop"].forEach(function (n) { dz.addEventListener(n, function (ev) { ev.preventDefault(); dz.classList.remove("dragover"); }); });
    dz.addEventListener("drop", function (ev) { if (ev.dataTransfer && ev.dataTransfer.files.length) upload(ev.dataTransfer.files[0]); });
    dz.addEventListener("click", function () { fileInput.click(); });
    dz.addEventListener("keydown", function (ev) { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); fileInput.click(); } });
    fileInput.addEventListener("change", function () { if (fileInput.files.length) upload(fileInput.files[0]); });

    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      var body = { workspace: $("workspace").value || null, label: $("label").value || null };
      if ($("upload-id").value) body.upload_id = $("upload-id").value;
      else if ($("source-path").value.trim()) body.source_path = $("source-path").value.trim();
      else { status.textContent = "Select a ZIP archive or folder first."; $("source-path").focus(); return; }
      $("btn-start").disabled = true; status.textContent = "Starting…";
      api("POST", "/api/runs", body).then(function (d) { window.location.href = d.url; })
        .catch(function (e) { status.textContent = e.message; $("btn-start").disabled = false; });
    });

    // Previous analyses: the first page is server-rendered; the rest load on scroll
    // so the list can page through every run, not only the latest 50.
    var tbody = $("runs-tbody"), scroll = $("runs-scroll"), moreEl = $("runs-more");
    var total = scroll ? (parseInt(scroll.getAttribute("data-total"), 10) || 0) : 0;
    var pageSize = scroll ? (parseInt(scroll.getAttribute("data-page-size"), 10) || 50) : 50;
    var loading = false, done = false;
    function shownCount() { return tbody ? tbody.querySelectorAll("tr").length : 0; }
    function runRow(r) {
      var runCell = el("td", {}, el("a", { href: "/runs/" + encodeURIComponent(r.id), cls: "font-monospace small", text: r.id }));
      if (r.label) append(runCell, el("div", { cls: "small text-body-secondary", text: r.label }));
      var cov = r.complete === true ? el("span", { cls: "text-success", text: "complete" })
        : r.complete === false ? el("span", { cls: "text-warning-emphasis", text: "incomplete" })
          : document.createTextNode("–");
      return el("tr", {},
        runCell,
        el("td", {}, el("span", { cls: "badge status-badge status-" + r.status, text: r.status })),
        el("td", { cls: "small" }, cov),
        el("td", { cls: "small text-break" }, r.source_filename || r.source || "–",
          el("div", { cls: "text-body-secondary", text: (r.created_at || "").slice(0, 16) })),
        el("td", { cls: "text-end" }, el("button", {
          type: "button", cls: "btn btn-sm btn-outline-danger btn-del-run", "data-run": r.id,
          "aria-label": "Delete run " + r.id, text: "Delete"
        })));
    }
    function updateMore() {
      if (!moreEl) return;
      var n = shownCount();
      moreEl.textContent = (done || n >= total) ? (n ? "All " + n + " shown." : "") : "Showing " + n + " of " + total + " — scroll for more.";
    }
    function loadMore() {
      if (loading || done || !tbody) return;
      if (shownCount() >= total) { done = true; updateMore(); return; }
      loading = true;
      if (moreEl) moreEl.textContent = "Loading…";
      api("GET", "/api/runs?limit=" + pageSize + "&offset=" + shownCount()).then(function (d) {
        var rows = (d && d.runs) || [];
        rows.forEach(function (r) { append(tbody, runRow(r)); });
        if (d && typeof d.total === "number") total = d.total;
        if (!rows.length || shownCount() >= total) done = true;
        loading = false;
        updateMore();
      }).catch(function (e) { loading = false; toast(e.message, true); updateMore(); });
    }
    if (scroll) {
      scroll.addEventListener("scroll", function () {
        if (scroll.scrollTop + scroll.clientHeight >= scroll.scrollHeight - 80) loadMore();
      });
      updateMore();
      // If the first page doesn't fill the scroll area there is no scrollbar to pull more, so keep loading.
      (function fill() {
        if (done || loading || !scroll) return;
        if (scroll.scrollHeight <= scroll.clientHeight && shownCount() < total) { loadMore(); setTimeout(fill, 300); }
      })();
    }

    // Delete a previous run (event-delegated so rows loaded on scroll work too).
    if (tbody) tbody.addEventListener("click", function (ev) {
      var btn = ev.target && ev.target.closest ? ev.target.closest(".btn-del-run") : null;
      if (!btn) return;
      var id = btn.getAttribute("data-run");
      if (!window.confirm("Delete run " + id + "?\n\nThis permanently removes its findings, reports and extracted files. It cannot be undone.")) return;
      btn.disabled = true;
      api("DELETE", "/api/runs/" + encodeURIComponent(id)).then(function () {
        toast("Deleted run " + id + ".");
        var row = btn.closest("tr");
        if (row && row.parentNode) row.parentNode.removeChild(row);
        if (total > 0) total -= 1;
        if (!tbody.querySelector("tr")) { window.location.reload(); return; }
        done = shownCount() >= total;
        updateMore();
        if (scroll && scroll.scrollHeight <= scroll.clientHeight && shownCount() < total) loadMore();
      }).catch(function (e) { toast(e.message, true); btn.disabled = false; });
    });
  }

  // ---------------------------------------------------------------- run page
  function renderCoverage(cov) {
    var dl = clear($("coverage-list"));
    var banner = $("coverage-banner");
    if (!cov) { dlRow(dl, "Status", "available when the run finishes"); return; }
    banner.classList.remove("d-none", "alert-success", "alert-warning");
    banner.classList.add(cov.complete ? "alert-success" : "alert-warning");
    clear(banner);
    append(banner, el("strong", { text: cov.banner }));
    var unmet = (cov.conditions || []).filter(function (c) { return !c.satisfied; });
    if (unmet.length) {
      var ul = el("ul", { cls: "mb-0 mt-1 small" });
      unmet.forEach(function (c) { append(ul, el("li", { text: c.condition + ": " + c.detail })); });
      append(banner, ul);
    }
    dlRow(dl, "Files discovered", fmtNum(cov.files_discovered));
    dlRow(dl, "Files inventoried", fmtNum(cov.files_inventoried) + " (" + (cov.inventory_coverage_pct === null ? "–" : cov.inventory_coverage_pct + "%") + ")");
    dlRow(dl, "Extracted files", fmtNum(cov.total_extracted_files));
    dlRow(dl, "Eligible for analysis", fmtNum(cov.eligible_files));
    dlRow(dl, "Fully analysed", fmtNum(cov.fully_analyzed) + " (" + (cov.content_analysis_coverage_pct === null ? "–" : cov.content_analysis_coverage_pct + "%") + ")");
    dlRow(dl, "Partially analysed", fmtNum(cov.partially_analyzed));
    dlRow(dl, "Metadata only", fmtNum(cov.metadata_only));
    dlRow(dl, "Excluded by policy", fmtNum(cov.excluded));
    dlRow(dl, "Failed", fmtNum(cov.failed));
    dlRow(dl, "Pending", fmtNum(cov.pending));
    var pd = cov.project_discovery_coverage || {};
    dlRow(dl, "Project discovery coverage", pd.measurable ? pd.coverage + "%" : "not measurable (no ground truth)");
  }

  function initRun() {
    var timer = null;
    function phaseNode(p) {
      var li = document.querySelector('.phase-item[data-phase="' + p.phase + '"]');
      if (!li) { li = el("li", { cls: "phase-item", "data-phase": p.phase }); $("phase-list").appendChild(li); }
      clear(li);
      var head = el("div", { cls: "phase-head" },
        el("span", { cls: "phase-label", text: p.label }),
        el("span", { cls: "badge status-badge status-" + p.status, text: p.status }));
      var meta = [];
      if (p.items_total !== null && p.items_total !== undefined) meta.push(fmtNum(p.items_done) + " / " + fmtNum(p.items_total));
      else if (p.items_done) meta.push(fmtNum(p.items_done) + " done");
      if (p.bytes_total) meta.push(fmtBytes(p.bytes_done) + " / " + fmtBytes(p.bytes_total));
      if (p.warnings) meta.push(p.warnings + " warnings");
      if (p.errors) meta.push(p.errors + " errors");
      if (p.status === "running" && p.eta_seconds !== null && p.eta_seconds !== undefined) meta.push("ETA " + fmtDuration(p.eta_seconds));
      append(head, el("span", { cls: "phase-meta ms-auto", text: meta.join(" · ") }));
      append(li, head);
      if (p.status === "running" || (p.percent !== null && p.status !== "pending" && p.status !== "skipped")) {
        var pct = p.percent === null ? 0 : p.percent;
        var bar = el("div", { cls: "progress", role: "progressbar", "aria-label": p.label + " progress", "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": String(pct) },
          el("div", { cls: "progress-bar" + (p.status === "running" ? " progress-bar-striped progress-bar-animated" : "") + (p.status === "failed" ? " bg-danger" : ""), style: "width:" + pct + "%" }));
        append(li, bar);
      }
      if (p.message) append(li, el("div", { cls: "phase-meta text-break", text: p.message }));
    }
    function tick() {
      api("GET", "/api/runs/" + encodeURIComponent(RUN) + "/progress").then(function (d) {
        $("kpi-overall").textContent = d.overall_percent + "%";
        $("kpi-phase").textContent = d.current ? d.current.label : (d.finished ? "finished" : (d.status || "–"));
        var eta = d.current ? (d.current.eta_seconds !== null && d.current.eta_seconds !== undefined ? "ETA " + fmtDuration(d.current.eta_seconds) : "ETA not shown: " + (d.current.eta_reason || "–")) : "ETA: –";
        $("kpi-eta").textContent = eta;
        $("kpi-files").textContent = d.files.processed === null ? "–" : fmtNum(d.files.processed) + " / " + (d.files.remaining === null ? "?" : fmtNum(d.files.remaining));
        $("kpi-files-scope").textContent = d.files.scope ? "in " + d.files.scope : "no phase running";
        $("kpi-issues").textContent = fmtNum(d.errors) + " / " + fmtNum(d.warnings);
        var r = d.resources || {};
        $("kpi-res").textContent = "CPU " + (r.cpu_percent === undefined ? "–" : r.cpu_percent + "%") + " · RAM " + (r.ram_used_percent === undefined ? "–" : r.ram_used_percent + "%") + (r.process_rss_bytes ? " · worker " + fmtBytes(r.process_rss_bytes) : "");
        d.phases.forEach(phaseNode);
        var ev = clear($("event-list"));
        if (!d.recent_events.length) append(ev, el("li", { cls: "text-body-secondary", text: "None so far." }));
        d.recent_events.forEach(function (e) {
          append(ev, el("li", {}, el("span", { cls: "badge " + (e.level === "error" ? "text-bg-danger" : "text-bg-warning"), text: e.level }), " ",
            el("span", { cls: "text-body-secondary", text: "[" + (e.phase || "-") + "] " }), e.message, e.path ? el("div", { cls: "font-monospace text-body-secondary", text: e.path }) : null));
        });
        var badge = $("run-status-badge");
        if (badge) { badge.textContent = d.status; badge.className = "ms-auto badge status-badge status-" + d.status; }
        if (d.error) { $("run-error").classList.remove("d-none"); $("run-error").textContent = d.error; } else $("run-error").classList.add("d-none");
        $("btn-cancel").disabled = d.finished || d.cancel_requested;
        $("btn-resume").disabled = !d.finished || d.status === "completed";
        renderCoverage(d.coverage);
        if (d.finished && timer) { clearInterval(timer); timer = null; }
      }).catch(function (e) { toast("Progress update failed: " + e.message, true); });
    }
    $("btn-cancel").addEventListener("click", function () {
      if (!window.confirm("Cancel this analysis? It stops after the current unit of work and can be resumed later.")) return;
      api("POST", "/api/runs/" + encodeURIComponent(RUN) + "/cancel").then(function (d) { toast(d.message); tick(); }).catch(function (e) { toast(e.message, true); });
    });
    $("btn-resume").addEventListener("click", function () {
      api("POST", "/api/runs/" + encodeURIComponent(RUN) + "/resume").then(function () {
        toast("Analysis resumed."); if (!timer) timer = setInterval(tick, 2000); tick();
      }).catch(function (e) { toast(e.message, true); });
    });
    tick();
    timer = setInterval(tick, 2000);
  }

  // ----------------------------------------------------------- projects page
  function initProjects() {
    var all = null;
    function render() {
      var q = $("pf-q").value.trim().toLowerCase(), kind = $("pf-kind").value, lang = $("pf-lang").value;
      var rows = all.projects.filter(function (p) {
        if (kind && p.kind !== kind) return false;
        if (lang && p.primary_language !== lang) return false;
        if (q && (p.uid + " " + p.name + " " + p.root_path + " " + (p.primary_language || "")).toLowerCase().indexOf(q) === -1) return false;
        return true;
      });
      $("project-count").textContent = rows.length + " of " + all.total + " projects";
      var tb = clear($("project-rows"));
      if (!rows.length) append(tb, el("tr", {}, el("td", { colspan: "9", cls: "text-body-secondary", text: all.total ? "No project matches the filters." : "No projects discovered (yet)." })));
      rows.forEach(function (p) {
        var link = el("a", { href: "/runs/" + encodeURIComponent(RUN) + "/projects/" + encodeURIComponent(p.uid), text: p.name });
        append(tb, el("tr", {},
          el("td", { cls: "font-monospace small", text: p.uid }),
          el("td", {}, link, el("div", { cls: "small text-body-secondary font-monospace text-break", text: p.root_path || "(archive root)" }),
            p.relationship_note ? el("div", { cls: "small text-body-secondary", text: p.relationship_note }) : null),
          el("td", { cls: "small", text: p.kind }),
          el("td", { cls: "small", text: [p.primary_language].concat(p.ecosystems || []).filter(Boolean).join(", ") || "–" }),
          el("td", { cls: "text-end", text: fmtNum(p.file_count) }),
          el("td", { cls: "text-end", text: fmtNum(p.code_lines || p.total_lines) }),
          el("td", {}, sevSummary(p.security)),
          el("td", {}, sevSummary(p.quality)),
          el("td", { cls: "small", text: p.confidence })));
      });
    }
    api("GET", "/api/runs/" + encodeURIComponent(RUN) + "/projects").then(function (d) {
      all = d;
      d.kinds.forEach(function (k) { append($("pf-kind"), el("option", { value: k, text: k })); });
      d.languages.forEach(function (k) { append($("pf-lang"), el("option", { value: k, text: k })); });
      render();
    }).catch(function (e) { toast(e.message, true); });
    ["pf-q", "pf-kind", "pf-lang"].forEach(function (id) { $(id).addEventListener("input", function () { if (all) render(); }); });
    $("project-filters").addEventListener("submit", function (ev) { ev.preventDefault(); });
  }

  // ------------------------------------------------------------ project page
  function diagramSlug(t) {
    var s = (t || "diagram").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 60);
    return s || "diagram";
  }
  function fitSvgNatural(svg) {
    // Mermaid caps the SVG at the container width (max-width:100%), which shrinks a wide
    // ER/architecture diagram to an unreadable strip. Pin it to its intrinsic size from the
    // viewBox so the scrollable box shows it full-size; it stays vector, so browser zoom is crisp.
    var vb = (svg.getAttribute("viewBox") || "").split(/[ ,]+/);
    if (vb.length === 4) {
      var w = parseFloat(vb[2]), h = parseFloat(vb[3]);
      if (w > 0 && h > 0) {
        svg.setAttribute("width", w);
        svg.setAttribute("height", h);
        svg.style.maxWidth = "none";
        svg.style.width = w + "px";
        svg.style.height = h + "px";
      }
    }
  }
  function svgBlobUrl(svg) {
    var s = new XMLSerializer().serializeToString(svg);
    if (s.indexOf("xmlns=") === -1) s = s.replace("<svg", '<svg xmlns="http://www.w3.org/2000/svg"');
    return URL.createObjectURL(new Blob(['<?xml version="1.0" encoding="UTF-8"?>\n' + s], { type: "image/svg+xml;charset=utf-8" }));
  }
  function addDiagramTools(bar, svg, title) {
    var open = el("button", { type: "button", cls: "btn btn-sm btn-outline-secondary", text: "Open full size", title: "Open the diagram as a vector SVG in a new tab, where you can zoom in freely" });
    open.addEventListener("click", function () {
      var u = svgBlobUrl(svg);
      if (!window.open(u, "_blank")) toast("Your browser blocked the pop-up; use Download SVG instead.", true);
      setTimeout(function () { URL.revokeObjectURL(u); }, 60000);
    });
    var dl = el("button", { type: "button", cls: "btn btn-sm btn-outline-secondary", text: "Download SVG", title: "Save the diagram as a vector SVG file you can open and zoom in any viewer" });
    dl.addEventListener("click", function () {
      var u = svgBlobUrl(svg), a = el("a", { href: u, download: diagramSlug(title) + ".svg" });
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(function () { URL.revokeObjectURL(u); }, 10000);
    });
    append(bar, open, dl);
  }
  function renderMermaid(container, diagrams) {
    clear(container);
    if (!diagrams || !diagrams.length) { append(container, el("p", { cls: "small text-body-secondary mb-0", text: "No diagrams recorded for this project (architecture analysis may not have run, or evidence was insufficient)." })); return; }
    var hasMermaid = typeof window.mermaid !== "undefined";
    if (hasMermaid) { try { window.mermaid.initialize({ startOnLoad: false, securityLevel: "strict", theme: "neutral" }); } catch (e) { hasMermaid = false; } }
    diagrams.forEach(function (d, i) {
      var box = el("div", { cls: "mermaid-box mb-2" });
      var bar = el("div", { cls: "d-flex gap-2 mb-1 flex-wrap" });
      var src = el("details", {}, el("summary", { cls: "small", text: "Mermaid source" }), el("pre", { cls: "small mb-0", text: d.mermaid }));
      append(container, el("div", { cls: "mb-3" }, el("h3", { cls: "h6", text: d.title }), d.note ? el("p", { cls: "small text-body-secondary mb-1", text: d.note }) : null, bar, box, src));
      if (!hasMermaid) { append(box, el("pre", { cls: "small mb-0", text: d.mermaid })); return; }
      window.mermaid.render("cia-diagram-" + i, d.mermaid).then(function (out) {
        // Mermaid (securityLevel strict) returns sanitised SVG; it is parsed as XML and imported, not assigned via innerHTML.
        var doc = new DOMParser().parseFromString(out.svg, "image/svg+xml");
        if (doc.documentElement && doc.documentElement.nodeName.toLowerCase() === "svg") {
          var svg = document.importNode(doc.documentElement, true);
          fitSvgNatural(svg);
          box.appendChild(svg);
          addDiagramTools(bar, svg, d.title);
        } else append(box, el("pre", { cls: "small mb-0", text: d.mermaid }));
      }).catch(function (err) {
        append(box, el("div", { cls: "small text-danger", text: "Diagram could not be rendered: " + (err && err.message ? err.message : err) }));
        append(box, el("pre", { cls: "small mb-0", text: d.mermaid }));
      });
    });
  }

  function renderKV(container, obj) {
    clear(container);
    if (!obj || typeof obj !== "object" || !Object.keys(obj).length) { append(container, el("p", { cls: "text-body-secondary mb-0", text: "Not available." })); return; }
    var dl = el("dl", { cls: "row mb-0" });
    Object.keys(obj).forEach(function (k) {
      var v = obj[k];
      var shown = (v !== null && typeof v === "object") ? JSON.stringify(v) : v;
      if (typeof shown === "string" && shown.length > 300) shown = shown.slice(0, 300) + "…";
      dlRow(dl, k.replace(/_/g, " "), shown);
    });
    append(container, dl);
  }

  function initProject() {
    api("GET", "/api/runs/" + encodeURIComponent(RUN) + "/projects/" + encodeURIComponent(UID)).then(function (p) {
      $("p-title").textContent = p.uid + " · " + p.name;
      $("p-sub").textContent = (p.root_path || "(archive root)") + " · " + p.kind + (p.relationship_note ? " · " + p.relationship_note : "");
      var desc = clear($("p-desc"));
      if (p.stated_description) append(desc, el("blockquote", { cls: "border-start border-3 ps-2 mb-1", text: p.stated_description }), el("div", { cls: "small text-body-secondary" }, basisBadge("observed"), " quoted from ", el("span", { cls: "font-monospace", text: p.description_source || "?" })));
      else append(desc, el("p", { cls: "text-body-secondary mb-0", text: "No stated purpose found (no README paragraph or manifest description). CIA does not invent one; evidence is insufficient." }));
      var f = clear($("p-facts"));
      dlRow(f, "Manifest name / version", [p.manifest_name, p.manifest_version].filter(Boolean).join(" ") || null);
      dlRow(f, "Ecosystems", (p.ecosystems || []).join(", "));
      dlRow(f, "Markers", (p.markers || []).slice(0, 8).map(function (m) { return m.marker; }).join(", "));
      dlRow(f, "Git repository", p.is_git_repo ? ((p.git && p.git.branch ? "branch " + p.git.branch : "yes") + (p.git && p.git.head_commit ? " @ " + p.git.head_commit.slice(0, 10) : "")) : "no");
      dlRow(f, "Last recorded activity", p.last_activity ? p.last_activity + " (" + (p.last_activity_source || "") + ")" : null);
      dlRow(f, "Parent project", p.parent_uid);
      dlRow(f, "Child projects", (p.children || []).join(", "));
      dlRow(f, "Discovery confidence", p.confidence);

      var st = clear($("p-stats"));
      dlRow(st, "Files", fmtNum(p.file_count));
      dlRow(st, "Source files", fmtNum(p.source_file_count));
      dlRow(st, "Test files", fmtNum(p.test_file_count));
      dlRow(st, "Total lines", fmtNum(p.total_lines));
      dlRow(st, "Code lines", fmtNum(p.code_lines));
      dlRow(st, "Size", fmtBytes(p.total_bytes));

      var lc = clear($("p-languages"));
      window.CIACharts.bar(lc, (p.languages || []).map(function (l) { return { label: l.language, value: l.code_lines || l.lines }; }), { max: 8, title: "Languages", empty: "No language data." });

      var pf = clear($("p-findings"));
      append(pf, el("div", { cls: "small fw-semibold", text: "Security" }), sevSummary(p.security), el("div", { cls: "small fw-semibold mt-2", text: "Quality" }), sevSummary(p.quality));
      $("p-findings-link").href = "/runs/" + encodeURIComponent(RUN) + "/findings?project=" + encodeURIComponent(p.uid);

      var qbox = clear($("p-quality"));
      append(qbox, el("div", { cls: "fw-semibold", text: "Quality summary" }));
      var q1 = el("div"); renderKV(q1, p.quality_summary); append(qbox, q1);
      append(qbox, el("div", { cls: "fw-semibold mt-2", text: "Risk summary" }));
      var q2 = el("div"); renderKV(q2, p.risk_summary); append(qbox, q2);

      var ins = clear($("p-insights"));
      if (!p.insights.length) append(ins, el("li", { cls: "text-body-secondary small", text: "No insights recorded." }));
      p.insights.forEach(function (i) {
        var ev = el("div", { cls: "small" });
        (i.evidence || []).slice(0, 5).forEach(function (e) {
          if (e && typeof e === "object" && e.path) append(ev, evidenceLink(e.path, e.line), " ");
          else if (e) append(ev, el("span", { cls: "text-body-secondary", text: String(typeof e === "object" ? JSON.stringify(e) : e) + " " }));
        });
        append(ins, el("li", { cls: "mb-2" }, basisBadge(i.basis), " ", el("span", { cls: "small text-body-secondary", text: i.category + " · confidence " + i.confidence }), el("div", { text: i.statement }), ev));
      });

      renderMermaid($("p-diagrams"), p.diagrams);

      var cc = clear($("p-comp-counts"));
      Object.keys(p.component_counts || {}).sort().forEach(function (k) { append(cc, el("span", { cls: "badge text-bg-light border me-1", text: k + ": " + p.component_counts[k] })); });
      var tb = clear($("p-components"));
      if (!p.components.length) append(tb, el("tr", {}, el("td", { colspan: "3", cls: "text-body-secondary small", text: "No endpoints, integrations, tables or entry points recorded." })));
      p.components.forEach(function (c) {
        append(tb, el("tr", {}, el("td", { cls: "small", text: c.kind }), el("td", { cls: "small text-break", text: c.name + (c.detail ? " – " + c.detail : "") }), el("td", {}, evidenceLink(c.path, c.line))));
      });

      var rec = clear($("p-recs"));
      if (!p.recommendations.length) append(rec, el("li", { cls: "text-body-secondary small", text: "No recommendations recorded." }));
      p.recommendations.forEach(function (r) {
        append(rec, el("li", { cls: "mb-1" }, el("span", { cls: "badge text-bg-secondary me-1", text: "P" + r.priority }), el("strong", { text: r.title }), el("div", { cls: "small", text: r.rationale })));
      });

      var dep = clear($("p-deps"));
      if (!p.dependencies.length) append(dep, el("p", { cls: "text-body-secondary mb-0", text: "No dependencies recorded." }));
      else {
        var t = el("table", { cls: "table table-sm mb-0" }, el("thead", {}, el("tr", {}, el("th", { scope: "col", text: "Package" }), el("th", { scope: "col", text: "Version" }), el("th", { scope: "col", text: "Pinned" }))));
        var body = el("tbody");
        p.dependencies.slice(0, 60).forEach(function (d) {
          append(body, el("tr", {}, el("td", { cls: "text-break", text: d.ecosystem + ": " + d.name + (d.is_dev ? " (dev)" : "") }), el("td", { text: d.resolved_version || d.version_spec || "–" }), el("td", { text: d.is_pinned ? "yes" : "no" })));
        });
        append(t, body); append(dep, t);
        if (p.dependencies.length > 60) append(dep, el("div", { cls: "text-body-secondary", text: (p.dependencies.length - 60) + " more in the XLSX/JSON reports." }));
      }
    }).catch(function (e) { toast(e.message, true); $("p-title").textContent = "Project not found"; });
  }

  // ------------------------------------------------------------ findings page
  function initFindings() {
    var state = { type: "security", page: 1, pageSize: 50, triage: { active: false, baseline_run: "", new_only: false, suppress: "" } };
    var params = new URLSearchParams(window.location.search);
    if (params.get("project")) $("ff-project").value = params.get("project");
    if (params.get("severity")) $("ff-sev").value = params.get("severity");
    if (params.get("type") === "quality") state.type = "quality";
    function query() {
      var p = new URLSearchParams({ type: state.type });
      if ($("ff-q").value.trim()) p.set("q", $("ff-q").value.trim());
      if ($("ff-project").value.trim()) p.set("project", $("ff-project").value.trim());
      if ($("ff-file").value.trim()) p.set("file", $("ff-file").value.trim());
      if ($("ff-sev").value) p.set("severity", $("ff-sev").value);
      return p;
    }
    function head() {
      var tr = el("tr");
      var cols = state.type === "security"
        ? ["ID", "Severity", "Finding", "Evidence · confidence", "Location", "Project", "Scanner"]
        : ["ID", "Severity", "Finding", "Basis / metric", "Location", "Project", "Tool"];
      cols.forEach(function (c) { append(tr, el("th", { scope: "col", text: c })); });
      append(clear($("finding-head")), tr);
    }
    function load() {
      head();
      var p = query(); p.set("page", state.page); p.set("page_size", state.pageSize);
      if (state.type === "security" && state.triage.active) {
        if (state.triage.baseline_run) p.set("baseline_run", state.triage.baseline_run);
        if (state.triage.new_only) p.set("new_only", "true");
        if (state.triage.suppress.trim()) p.set("suppress", state.triage.suppress);
      }
      $("btn-export").href = "/api/runs/" + encodeURIComponent(RUN) + "/findings.csv?" + query().toString();
      api("GET", "/api/runs/" + encodeURIComponent(RUN) + "/findings?" + p.toString()).then(function (d) {
        var sum = clear($("sev-summary"));
        ["critical", "high", "medium", "low", "info"].forEach(function (s) { append(sum, el("span", { cls: "sev sev-" + s, text: s + ": " + fmtNum((d.severity_counts || {})[s] || 0) })); });
        var tb = clear($("finding-rows"));
        if (!d.items.length) append(tb, el("tr", {}, el("td", { colspan: "7", cls: "text-body-secondary", text: "No findings match. (No findings does not prove the absence of issues.)" })));
        d.items.forEach(function (f) {
          var main = el("td", {}, el("div", { cls: "fw-semibold text-break", text: f.title }), el("div", { cls: "small text-body-secondary font-monospace", text: f.rule_id + (f.cwe ? " · " + f.cwe : "") }));
          if (f.evidence) append(main, el("code", { cls: "d-block small text-break", text: f.evidence }));
          var sfx = f.suggested_fix;
          if (sfx && sfx.summary) {
            append(main, el("div", { cls: "small mt-1" }, el("span", { cls: "fw-semibold", text: "Suggested fix: " }), el("span", { text: sfx.summary })));
            var ex = sfx.example;
            if (ex && (ex.before || ex.after)) {
              var det = el("details", { cls: "small" }, el("summary", { cls: "text-body-secondary", style: "cursor:pointer", text: "example" }));
              if (ex.before) append(det, el("div", {}, el("span", { cls: "text-body-secondary", text: "avoid: " }), el("code", { text: ex.before })));
              if (ex.after) append(det, el("div", {}, el("span", { cls: "text-body-secondary", text: "prefer: " }), el("code", { text: ex.after })));
              append(main, det);
            }
          } else if (f.remediation) {
            append(main, el("div", { cls: "small", text: "Remediation: " + f.remediation }));
          }
          var col4;
          if (state.type === "security") {
            col4 = el("td", { cls: "small" });
            var tier = tierBadge(f.analysis_basis);
            if (tier) append(col4, tier, " ");
            append(col4, el("span", { text: (f.verification_status || "").replace(/_/g, " ") + " · " + f.confidence }));
          } else {
            col4 = el("td", { cls: "small", text: f.basis + (f.metric_name ? " · " + f.metric_name + "=" + f.metric_value + (f.threshold !== null && f.threshold !== undefined ? " (limit " + f.threshold + ")" : "") : "") });
          }
          append(tb, el("tr", {}, el("td", { cls: "font-monospace small", text: f.uid || "–" }), el("td", {}, sevBadge(f.severity)), main, col4,
            el("td", {}, evidenceLink(f.path, f.line)), el("td", { cls: "small", text: f.project_uid || "–" }), el("td", { cls: "small", text: f.scanner || f.tool || "–" })));
        });
        var pages = Math.max(1, Math.ceil(d.total / d.page_size));
        $("pg-info").textContent = "Page " + d.page + " of " + pages + " · " + fmtNum(d.total) + " findings";
        $("pg-prev").disabled = d.page <= 1; $("pg-next").disabled = d.page >= pages;
        var tc = $("tri-counts");
        if (tc) tc.textContent = d.triage
          ? ("shown " + d.triage.shown + " · suppressed " + d.triage.suppressed + " · baselined " + d.triage.baselined + " · total " + d.triage.total)
          : "";
      }).catch(function (e) { toast(e.message, true); });
    }
    function setType(t) {
      state.type = t; state.page = 1;
      ["security", "quality"].forEach(function (x) { var b = $("tab-" + x); b.classList.toggle("active", x === t); b.setAttribute("aria-selected", x === t ? "true" : "false"); });
      load();
    }
    $("tab-security").addEventListener("click", function () { setType("security"); });
    $("tab-quality").addEventListener("click", function () { setType("quality"); });
    var deb = null;
    ["ff-q", "ff-project", "ff-file", "ff-sev"].forEach(function (id) {
      $(id).addEventListener("input", function () { clearTimeout(deb); deb = setTimeout(function () { state.page = 1; load(); }, 300); });
    });
    $("finding-filters").addEventListener("submit", function (ev) { ev.preventDefault(); state.page = 1; load(); });
    $("pg-prev").addEventListener("click", function () { if (state.page > 1) { state.page--; load(); } });
    $("pg-next").addEventListener("click", function () { state.page++; load(); });
    if ($("tri-apply")) {
      $("tri-apply").addEventListener("click", function () {
        if (state.type !== "security") { setType("security"); }
        state.triage = {
          active: true,
          baseline_run: $("tri-baseline").value,
          new_only: $("tri-newonly").checked,
          suppress: $("tri-suppress").value,
        };
        state.page = 1; load();
      });
      $("tri-clear").addEventListener("click", function () {
        state.triage = { active: false, baseline_run: "", new_only: false, suppress: "" };
        $("tri-baseline").value = ""; $("tri-newonly").checked = false; $("tri-suppress").value = "";
        state.page = 1; load();
      });
    }
    setType(state.type);
  }

  // ----------------------------------------------------------- portfolio page
  function kpi(label, value, note) {
    return el("div", { cls: "col-6 col-md-4 col-xl-2" }, el("div", { cls: "card kpi h-100" }, el("div", { cls: "card-body" },
      el("div", { cls: "kpi-label", text: label }), el("div", { cls: "kpi-value", text: value }), note ? el("div", { cls: "small text-body-secondary", text: note }) : null)));
  }
  function initPortfolio() {
    api("GET", "/api/runs/" + encodeURIComponent(RUN) + "/portfolio").then(function (d) {
      var cov = d.coverage;
      if (cov) {
        var b = $("pf-banner"); b.classList.remove("d-none"); b.classList.add(cov.complete ? "alert-success" : "alert-warning"); b.textContent = cov.banner;
      }
      var k = clear($("pf-kpis"));
      append(k, kpi("Projects", fmtNum(d.project_count)));
      append(k, kpi("Files", fmtNum(d.files_total)));
      append(k, kpi("Languages", fmtNum(d.languages.length)));
      append(k, kpi("Security findings", fmtNum(d.security.total), (d.security.by_severity.critical || 0) + " critical"));
      if (d.risk) append(k, kpi("Portfolio risk", (d.risk.portfolio_risk_index || 0) + " (" + d.risk.band + ")", "heuristic 0–100 · " + fmtNum(d.risk.projects_at_risk) + " project(s) high+"));
      append(k, kpi("Quality findings", fmtNum(d.quality.total)));
      append(k, kpi("Content coverage", cov && cov.content_analysis_coverage_pct !== null ? cov.content_analysis_coverage_pct + "%" : "–", "fully analysed / eligible"));
      window.CIACharts.bar($("chart-lang"), d.languages.map(function (l) { return { label: l.language, value: l.code_lines || l.lines }; }), { max: 12, title: "Languages by code lines" });
      window.CIACharts.bar($("chart-kind"), Object.keys(d.project_kinds).map(function (x) { return { label: x, value: d.project_kinds[x] }; }), { title: "Projects by kind" });
      window.CIACharts.bar($("chart-sec"), ["critical", "high", "medium", "low", "info"].map(function (s) { return { label: s, value: d.security.by_severity[s] || 0, color: window.CIACharts.SEVERITY_COLORS[s] }; }), { title: "Security findings by severity", empty: "No security findings recorded." });
      $("sec-note").textContent = d.security.note;
      window.CIACharts.bar($("chart-q"), Object.keys(d.quality.by_category).map(function (x) { return { label: x, value: d.quality.by_category[x] }; }).sort(function (a, b) { return b.value - a.value; }), { max: 10, title: "Quality findings by category", empty: "No quality findings recorded." });
      var ds = clear($("dup-summary"));
      var dk = Object.keys(d.duplicates || {});
      append(ds, dk.length ? dk.map(function (x) { return x + ": " + fmtNum(d.duplicates[x]); }).join(" · ") : "No duplicate candidates recorded.");
      var sr = clear($("sim-rows"));
      if (!d.similar_projects.length) append(sr, el("tr", {}, el("td", { colspan: "4", cls: "text-body-secondary small", text: "No similar-project pairs recorded." })));
      d.similar_projects.forEach(function (s) {
        append(sr, el("tr", {}, el("td", { cls: "small", text: s.a + " " + (s.a_name || "") }), el("td", { cls: "small", text: s.b + " " + (s.b_name || "") }),
          el("td", { cls: "text-end", text: s.combined }), el("td", { cls: "small", text: (s.classification || "–") + " (" + s.confidence + ")" })));
      });
      var dsum = clear($("dep-summary"));
      append(dsum, Object.keys(d.dependencies.by_ecosystem).map(function (e) { return e + ": " + fmtNum(d.dependencies.by_ecosystem[e]); }).join(" · ") || "No dependencies recorded.",
        el("div", { text: "Direct dependencies without a pinned version: " + fmtNum(d.dependencies.direct_unpinned) }));
      window.CIACharts.bar($("chart-dep"), d.dependencies.most_shared.map(function (x) { return { label: x.name, value: x.projects }; }), { max: 12, title: "Most shared dependencies (projects using them)", unit: "projects", empty: "" });
    }).catch(function (e) { toast(e.message, true); });
    api("GET", "/api/runs/" + encodeURIComponent(RUN) + "/risk-trend").then(function (t) {
      var s = t.series || [];
      window.CIACharts.bar($("chart-risk"), s.map(function (p) { return { label: (p.created_at || "").slice(0, 10), value: p.portfolio_risk_index }; }), { max: 20, title: "Portfolio risk index by run", empty: "No completed runs to trend yet." });
      var note = "";
      if (s.length) {
        var last = s[s.length - 1];
        note = "Latest: " + last.portfolio_risk_index + " (" + last.band + ") · " + s.length + " run(s) tracked";
        if (s.length > 1) { var delta = last.portfolio_risk_index - s[s.length - 2].portfolio_risk_index; note += " · " + (delta > 0 ? "▲ worsened" : delta < 0 ? "▼ improved" : "unchanged") + " vs previous"; }
      }
      $("risk-note").textContent = note || t.note;
    }).catch(function () {});
  }

  // ------------------------------------------------------------- reports page
  function initReports() {
    var poll = null;
    function load() {
      api("GET", "/api/runs/" + encodeURIComponent(RUN) + "/reports").then(function (d) {
        var tb = clear($("report-rows"));
        if (!d.reports.length) append(tb, el("tr", {}, el("td", { colspan: "6", cls: "text-body-secondary", text: "No reports generated yet." })));
        d.reports.forEach(function (r) {
          var actions = el("td", { cls: "text-nowrap" }, el("a", { cls: "btn btn-sm btn-outline-primary py-0", href: r.download_url, text: "Download" }));
          if (r.kind === "pdf" || r.kind === "html") append(actions, " ", el("a", { cls: "btn btn-sm btn-outline-secondary py-0", href: r.download_url + "?inline=1", target: "_blank", rel: "noopener", text: "View" }));
          append(tb, el("tr", {}, el("td", { cls: "small", text: r.kind }), el("td", { cls: "small text-break", text: r.filename + (r.status !== "ok" ? " (" + r.status + ")" : "") }),
            el("td", { cls: "text-end small", text: fmtBytes(r.size_bytes) }), el("td", { cls: "small", text: r.coverage_complete ? "complete" : "INCOMPLETE" }),
            el("td", { cls: "small", text: (r.created_at || "").slice(0, 16) }), actions));
        });
        var job = d.job || {};
        $("gen-status").textContent = job.state === "running" ? "Generating…" : job.state === "failed" ? "Last generation failed (see " + (job.log || "the log") + ")." : job.state === "completed" ? "Last generation completed." : "";
        $("btn-generate").disabled = job.state === "running";
        if (job.state !== "running" && poll) { clearInterval(poll); poll = null; }
      }).catch(function (e) { toast(e.message, true); });
    }
    $("btn-generate").addEventListener("click", function () {
      var fmts = Array.prototype.slice.call(document.querySelectorAll("#fmt-boxes input:checked")).map(function (i) { return i.value; });
      if (!fmts.length) { toast("Choose at least one format.", true); return; }
      api("POST", "/api/runs/" + encodeURIComponent(RUN) + "/reports", { formats: fmts }).then(function () {
        toast("Report generation started."); if (!poll) poll = setInterval(load, 3000); load();
      }).catch(function (e) { toast(e.message, true); });
    });
    var other = $("cmp-other");
    function updCmp() { $("btn-compare").href = "/compare?a=" + encodeURIComponent(other.value || "") + "&b=" + encodeURIComponent(RUN); }
    if (other) { other.addEventListener("change", updCmp); updCmp(); }
    load();
  }

  // ---------------------------------------------------------------- d365 page
  function initD365() {
    api("GET", "/api/runs/" + encodeURIComponent(RUN) + "/d365").then(function (d) {
      if (!d.available) { var e = $("d365-empty"); e.classList.remove("d-none"); e.textContent = d.reason; return; }
      var s = d.section || {};
      $("d365-content").classList.remove("d-none");
      var sum = clear($("d365-summary"));
      append(sum, el("h2", { cls: "h5", text: s.title || "Dynamics 365 F&O" }));
      (s.summary || []).forEach(function (p) { append(sum, el("p", { text: p })); });
      var k = clear($("d365-kpis"));
      (s.kpis || []).forEach(function (x) { append(k, kpi(x.label, typeof x.value === "number" ? fmtNum(x.value) : String(x.value))); });
      var tables = clear($("d365-tables"));
      (s.tables || []).forEach(function (t) {
        var card = el("section", { cls: "card shadow-sm mb-3" });
        var body = el("div", { cls: "card-body" }, el("h3", { cls: "h6", text: t.title }));
        if (t.note) append(body, el("p", { cls: "small text-body-secondary", text: t.note }));
        var table = el("table", { cls: "table table-sm mb-0" });
        var tr = el("tr");
        (t.columns || []).forEach(function (c) { append(tr, el("th", { scope: "col", text: c })); });
        append(table, el("thead", {}, tr));
        var tb = el("tbody");
        (t.rows || []).slice(0, 500).forEach(function (r) {
          var row = el("tr");
          (r || []).forEach(function (c) { append(row, el("td", { cls: "small text-break", text: c === null || c === undefined ? "" : (typeof c === "object" ? JSON.stringify(c) : String(c)) })); });
          append(tb, row);
        });
        append(table, tb);
        append(body, el("div", { cls: "table-responsive" }, table));
        if ((t.rows || []).length > 500) append(body, el("div", { cls: "small text-body-secondary", text: "Showing 500 of " + t.rows.length + " rows; see the D365 reports for all." }));
        append(card, body); append(tables, card);
      });
      var lim = clear($("d365-limitations"));
      (s.limitations || []).forEach(function (l) { append(lim, el("li", { text: l })); });
    }).catch(function (e) { toast(e.message, true); });
  }

  // ------------------------------------------------------------ evidence page
  function initEvidence() {
    var p = new URLSearchParams(window.location.search);
    var path = p.get("path") || "", line = p.get("line");
    $("ev-path").textContent = path + (line ? ":" + line : "");
    var q = new URLSearchParams({ path: path }); if (line) q.set("line", line);
    api("GET", "/api/runs/" + encodeURIComponent(RUN) + "/evidence?" + q.toString()).then(function (d) {
      var pre = clear($("ev-code"));
      d.lines.forEach(function (l) {
        append(pre, el("div", { cls: "ln" + (l.highlight ? " hl" : "") + (l.masked ? " masked" : "") }, el("span", { cls: "n", text: l.n }), el("span", { cls: "t", text: l.text })));
      });
      if (d.truncated) append(pre, el("div", { cls: "ln" }, el("span", { cls: "n", text: "…" }), el("span", { cls: "t", text: "file truncated for display" })));
      var hl = pre.querySelector(".hl"); if (hl) hl.scrollIntoView({ block: "center" });
    }).catch(function (e) { var x = $("ev-error"); x.classList.remove("d-none"); x.textContent = e.message; });
  }

  // ------------------------------------------------------------- compare page
  var COV_LABELS = {
    files_discovered: "Files discovered", files_inventoried: "Files inventoried", inventory_coverage_pct: "Inventory coverage (%)",
    eligible_files: "Files eligible for analysis", fully_analyzed: "Fully analysed", partially_analyzed: "Partially analysed",
    metadata_only: "Metadata only", excluded: "Excluded by policy", failed: "Failed", pending: "Pending",
    content_analysis_coverage_pct: "Content coverage (%)", content_analysis_coverage_incl_partial_pct: "Content coverage incl. partial (%)",
    complete: "Coverage complete"
  };
  // Change cell: worse = an increase is bad (findings), better = an increase is good, otherwise neutral.
  function changeCell(d, mode) {
    if (d === null || d === undefined) return el("span", { cls: "text-body-secondary", text: "–" });
    if (d === 0) return el("span", { cls: "text-body-secondary", text: "0" });
    var good = mode === "worse" ? d < 0 : mode === "better" ? d > 0 : null;
    var cls = good === null ? "fw-semibold" : good ? "fw-semibold text-success" : "fw-semibold text-danger";
    return el("span", { cls: cls, text: (d > 0 ? "+" : "−") + fmtNum(Math.abs(d)) });
  }
  function cmpTable(cols, rows, emptyText) {
    if (!rows.length) return el("p", { cls: "small text-body-secondary mb-0", text: emptyText || "No changes." });
    var head = el("tr");
    cols.forEach(function (c) { append(head, el("th", { scope: "col", text: c })); });
    var tb = el("tbody");
    rows.forEach(function (r) {
      var tr = el("tr");
      r.forEach(function (v) {
        var td = el("td", { cls: "text-break" });
        if (v instanceof Node) append(td, v); else td.textContent = v === null || v === undefined || v === "" ? "–" : String(v);
        append(tr, td);
      });
      append(tb, tr);
    });
    return el("div", { cls: "table-responsive" }, el("table", { cls: "table table-sm align-middle mb-0" }, el("thead", {}, head), tb));
  }
  function cmpCard(title, note) {
    var body = el("div", { cls: "card-body" }, el("h2", { cls: "h6", text: title }));
    if (note) append(body, el("p", { cls: "small text-body-secondary", text: note }));
    return { card: el("section", { cls: "card shadow-sm mb-3" }, body), body: body };
  }
  function findingsBlock(body, f, worseLabel) {
    append(body, cmpTable(["Run A", "Run B", "Change", "New in B", "Resolved in B", "Unchanged"],
      [[fmtNum(f.count_a), fmtNum(f.count_b), changeCell(f.count_b - f.count_a, "worse"),
        el("span", { cls: f.new_count ? "text-danger fw-semibold" : "", text: fmtNum(f.new_count) }),
        el("span", { cls: f.resolved_count ? "text-success fw-semibold" : "", text: fmtNum(f.resolved_count) }), fmtNum(f.unchanged_count)]]));
    var rows = [];
    (f.new || []).forEach(function (x) { rows.push([el("span", { cls: "badge text-bg-danger", text: "new" }), sevBadge(x.severity), el("span", { cls: "text-nowrap", text: x.rule_id }), x.title,
      el("span", { cls: "font-monospace small", text: (x.path || "") + (x.line ? ":" + x.line : "") })]); });
    (f.resolved || []).forEach(function (x) { rows.push([el("span", { cls: "badge text-bg-success", text: "resolved" }), sevBadge(x.severity), el("span", { cls: "text-nowrap", text: x.rule_id }), x.title,
      el("span", { cls: "font-monospace small", text: (x.path || "") + (x.line ? ":" + x.line : "") })]); });
    if (rows.length) {
      append(body, el("h3", { cls: "h6 mt-3 small text-uppercase text-body-secondary", text: worseLabel }));
      append(body, cmpTable(["Status", "Severity", "Rule", "Finding", "Evidence (path:line)"], rows.slice(0, 500)));
      if (rows.length > 500) append(body, el("p", { cls: "small text-body-secondary mt-2", text: "Showing 500 of " + rows.length + "; the full list is in the comparison JSON (cia compare)." }));
    }
  }
  function renderCompare(container, data) {
    clear(container);
    var c = data.comparison || {};
    var a = c.run_a || {}, b = c.run_b || {};
    // runs
    var runs = cmpCard("Runs", c.same_archive ? "Both runs analysed the same archive (same SHA-256)." :
      "Different archives, or a folder was analysed (a folder has no archive SHA-256 to compare).");
    append(runs.body, cmpTable(["", "Run A (baseline)", "Run B (newer)"], [
      ["Analysis ID", a.analysis_id, b.analysis_id], ["Archive or folder", a.archive_filename, b.archive_filename],
      ["Status", a.status, b.status], ["Finished", a.finished_at, b.finished_at], ["Label", a.label, b.label]]));
    append(container, runs.card);
    // coverage
    var cov = cmpCard("Coverage");
    var covRows = [];
    Object.keys(c.coverage || {}).forEach(function (k) {
      var v = c.coverage[k];
      if (k === "complete") covRows.push([COV_LABELS[k], v.a ? "COMPLETE" : "INCOMPLETE", v.b ? "COMPLETE" : "INCOMPLETE", v.a === v.b ? el("span", { cls: "text-body-secondary", text: "same" }) : el("span", { cls: v.b ? "text-success fw-semibold" : "text-danger fw-semibold", text: v.b ? "now complete" : "no longer complete" })]);
      else covRows.push([COV_LABELS[k] || k.replace(/_/g, " "), fmtNum(v.a), fmtNum(v.b), changeCell(v.delta, (k === "failed" || k === "pending") ? "worse" : null)]);
    });
    append(cov.body, cmpTable(["Measure", "Run A", "Run B", "Change"], covRows));
    append(container, cov.card);
    // D365
    if (c.d365) {
      var d = cmpCard("Dynamics 365 F&O", "Findings are matched by rule, element, path, line and message: a finding whose line moved counts as resolved + new.");
      append(d.body, cmpTable(["Measure", "Run A", "Run B", "Change"], [
        ["Metadata elements", fmtNum(c.d365.elements.a), fmtNum(c.d365.elements.b), changeCell(c.d365.elements.delta)],
        ["Models", fmtNum(c.d365.models.a), fmtNum(c.d365.models.b), changeCell(c.d365.models.delta)]]));
      append(d.body, el("h3", { cls: "h6 mt-3 small text-uppercase text-body-secondary", text: "D365 findings" }));
      findingsBlock(d.body, (c.findings || {}).d365 || { count_a: 0, count_b: 0, new_count: 0, resolved_count: 0, unchanged_count: 0 }, "New and resolved D365 findings");
      if ((c.d365.by_rule || []).length) {
        append(d.body, el("h3", { cls: "h6 mt-3 small text-uppercase text-body-secondary", text: "By rule" }));
        append(d.body, cmpTable(["Rule", "Run A", "Run B", "Change"], c.d365.by_rule.map(function (r) { return [r.rule_id, fmtNum(r.a), fmtNum(r.b), changeCell(r.delta, "worse")]; })));
      }
      append(container, d.card);
    }
    // security and quality findings
    [["security", "Security findings"], ["quality", "Quality findings"]].forEach(function (p) {
      var f = (c.findings || {})[p[0]];
      if (!f) return;
      var s = cmpCard(p[1]);
      findingsBlock(s.body, f, "New and resolved " + p[1].toLowerCase());
      append(container, s.card);
    });
    // projects
    var pr = c.projects || {};
    var pc = cmpCard("Projects", "Run A: " + fmtNum(pr.count_a) + " · Run B: " + fmtNum(pr.count_b) + " · unchanged: " + fmtNum(pr.unchanged));
    var prow = [];
    (pr.added || []).forEach(function (p) { prow.push([el("span", { cls: "badge text-bg-success", text: "added" }), p.name, p.root_path, p.kind]); });
    (pr.removed || []).forEach(function (p) { prow.push([el("span", { cls: "badge text-bg-danger", text: "removed" }), p.name, p.root_path, p.kind]); });
    (pr.changed || []).forEach(function (p) {
      prow.push([el("span", { cls: "badge text-bg-secondary", text: "changed" }), p.name_b, p.root_path,
        Object.keys(p.changes || {}).map(function (k) { return k.replace(/_/g, " ") + ": " + p.changes[k].a + " → " + p.changes[k].b; }).join("; ")]);
    });
    append(pc.body, cmpTable(["Change", "Project", "Root", "Details"], prow));
    append(container, pc.card);
    // dependencies
    var dep = c.dependencies || {};
    var dc = cmpCard("Direct dependencies");
    var drow = [];
    (dep.added || []).forEach(function (x) { drow.push([el("span", { cls: "badge text-bg-success", text: "added" }), x.ecosystem, x.name, (x.versions || []).join(", ")]); });
    (dep.removed || []).forEach(function (x) { drow.push([el("span", { cls: "badge text-bg-danger", text: "removed" }), x.ecosystem, x.name, (x.versions || []).join(", ")]); });
    (dep.version_changed || []).forEach(function (x) { drow.push([el("span", { cls: "badge text-bg-secondary", text: "version" }), x.ecosystem, x.name, (x.a || []).join(", ") + " → " + (x.b || []).join(", ")]); });
    append(dc.body, cmpTable(["Change", "Ecosystem", "Name", "Versions"], drow));
    append(container, dc.card);
    // languages
    var lc = cmpCard("Languages");
    append(lc.body, cmpTable(["Language", "Files A", "Files B", "Code lines A", "Code lines B", "Change"],
      (c.languages || []).map(function (l) { return [l.language, fmtNum(l.files_a), fmtNum(l.files_b), fmtNum(l.code_lines_a), fmtNum(l.code_lines_b), changeCell(l.code_lines_delta)]; }), "No language data."));
    append(container, lc.card);
    if (c.method) append(container, el("p", { cls: "small text-body-secondary", text: c.method }));
  }
  function initCompare() {
    var p = new URLSearchParams(window.location.search);
    if (p.get("a")) $("cmp-a").value = p.get("a");
    if (p.get("b")) $("cmp-b").value = p.get("b");
    function run() {
      var a = $("cmp-a").value, b = $("cmp-b").value, err = $("cmp-error");
      err.classList.add("d-none");
      if (!a || !b) return;
      if (a === b) { err.classList.remove("d-none"); err.textContent = "Choose two different runs."; return; }
      api("GET", "/api/compare?a=" + encodeURIComponent(a) + "&b=" + encodeURIComponent(b)).then(function (d) { renderCompare($("cmp-result"), d); })
        .catch(function (e) { err.classList.remove("d-none"); err.textContent = e.message; });
    }
    $("cmp-form").addEventListener("submit", function (ev) { ev.preventDefault(); run(); });
    if (p.get("a") && p.get("b")) run();
  }

  // ----------------------------------------------------------- coverage page
  function initCoverage() {
    function statusBadge(st) {
      var map = { covered: "text-bg-success", partial: "text-bg-warning", none: "text-bg-secondary" };
      return el("span", { cls: "badge " + (map[st] || "text-bg-secondary"), text: st });
    }
    api("GET", "/api/coverage").then(function (d) {
      var sv = d.standard_versions || {};
      $("cov-versions").textContent = "CWE Top 25 " + (sv.cwe_top25 || "") + " · OWASP Top 10 " + (sv.owasp_top10 || "") + " · catalog " + d.catalog_cwe_count + " CWEs";
      if (d.disclaimer) $("cov-disclaimer").textContent = d.disclaimer;
      var sum = clear($("cov-summary")), c = d.summary.cwe_top25, o = d.summary.owasp_top10;
      append(sum, el("span", { cls: "badge text-bg-secondary", text: "CWE Top 25 — covered " + c.covered + " · partial " + c.partial + " · out of scope " + c.none }));
      append(sum, el("span", { cls: "badge text-bg-secondary", text: "OWASP Top 10 — covered " + o.covered + " · partial " + o.partial + " · none " + o.none }));
      var cb = clear($("cov-cwe-rows"));
      d.cwe_top25.forEach(function (r) {
        var det = (r.detectors || []).join(", ") || r.note || "—";
        append(cb, el("tr", {}, el("td", { cls: "small", text: r.rank }), el("td", { cls: "font-monospace small", text: r.cwe }),
          el("td", { text: r.name }), el("td", {}, statusBadge(r.status)), el("td", { cls: "small text-break", text: det })));
      });
      var ob = clear($("cov-owasp-rows"));
      d.owasp_top10.forEach(function (r) {
        var det = (r.detectors || []).join(", ") || r.note || "—";
        append(ob, el("tr", {}, el("td", { cls: "font-monospace small", text: r.id }), el("td", { text: r.name }),
          el("td", {}, statusBadge(r.status)), el("td", { cls: "small text-break", text: det })));
      });
    }).catch(function (e) { toast(e.message, true); });
  }

  // ------------------------------------------------------ dependency & impact map (D365, Cytoscape)
  var DM_KIND_COLOR = { custom: "#1d6f42", standard: "#51607a", external: "#9aa6b2", unknown: "#b5890b" };
  var DM_RISK_RING = { high: "#c0392b", medium: "#e08e0b", low: "#aab4bf", none: "#dfe5ec" };

  function initDepMap() {
    loadProcessRisk();
    loadHotspots();
    $("dm-blast-go").addEventListener("click", function () { loadBlastRadius($("dm-blast-input").value.trim()); });
    $("dm-blast-input").addEventListener("keydown", function (ev) { if (ev.key === "Enter") { ev.preventDefault(); loadBlastRadius(this.value.trim()); } });
    $("dm-el-back").addEventListener("click", function () {
      if (dmElCy) { dmElCy.destroy(); dmElCy = null; }
      $("dm-el-view").classList.add("d-none");
      $("dm-pkg-view").classList.remove("d-none");
    });
    api("GET", "/api/runs/" + encodeURIComponent(RUN) + "/d365/graph").then(function (d) {
      if (!d.available) { var e = $("dm-empty"); e.classList.remove("d-none"); e.textContent = d.reason; return; }
      var g = d.graph || {};
      $("dm-content").classList.remove("d-none");
      var leg = clear($("dm-legend"));
      Object.keys(g.legend || {}).forEach(function (k) {
        if (!(k in DM_KIND_COLOR)) return;
        append(leg, el("li", { cls: "mb-1 d-flex align-items-start gap-2" },
          el("span", { cls: "dm-swatch", style: "background:" + DM_KIND_COLOR[k] }),
          el("span", { cls: "small", text: g.legend[k] })));
      });
      append(leg, el("li", { cls: "mt-2 small text-body-secondary", text: "A red ring marks higher static risk; a dashed edge points to a package outside the archive. Arrow A → B means A depends on B." }));
      var lim = clear($("dm-limitations"));
      (g.limitations || []).forEach(function (l) { append(lim, el("li", { text: l })); });
      var st = g.stats || {};
      $("dm-stats").textContent = (st.packages || 0) + " packages · " + (st.edges || 0) + " dependencies";
      if (typeof window.cytoscape === "undefined") { toast("The graph library did not load.", true); return; }
      if (!(g.nodes || []).length) { $("dm-stats").textContent += " — nothing to draw"; return; }
      renderDepGraph(g);
    }).catch(function (e) { toast(e.message, true); });
  }

  function renderDepGraph(g) {
    var els = [];
    (g.nodes || []).forEach(function (n) { els.push({ data: n.data }); });
    (g.edges || []).forEach(function (e) { els.push({ data: e.data }); });
    var cy = window.cytoscape({
      container: $("dm-cy"), elements: els, wheelSensitivity: 0.2,
      style: [
        { selector: "node", style: {
          "label": "data(label)", "font-size": 9, "text-wrap": "wrap", "text-max-width": 110,
          "text-valign": "center", "color": "#fff", "text-outline-width": 1.2, "text-outline-color": "#2b3440",
          "background-color": function (n) { return DM_KIND_COLOR[n.data("kind")] || "#51607a"; },
          "border-color": function (n) { return DM_RISK_RING[n.data("risk_band")] || "#dfe5ec"; },
          "border-width": function (n) { var b = n.data("risk_band"); return b === "high" ? 6 : b === "medium" ? 4 : 2; },
          "width": function (n) { return 26 + Math.min(42, (n.data("model_count") || 1) * 6); },
          "height": function (n) { return 26 + Math.min(42, (n.data("model_count") || 1) * 6); },
          "shape": function (n) { return n.data("in_archive") ? "ellipse" : "round-rectangle"; }
        } },
        { selector: "edge", style: {
          "width": 1.2, "line-color": "#b7c0cb", "target-arrow-color": "#b7c0cb", "target-arrow-shape": "triangle",
          "curve-style": "bezier", "arrow-scale": 0.8,
          "line-style": function (e) { return e.data("external") ? "dashed" : "solid"; }
        } },
        { selector: ".dim", style: { "opacity": 0.1 } },
        { selector: "node.sel", style: { "border-color": "#0d6efd", "border-width": 6 } },
        { selector: "edge.path", style: { "line-color": "#0d6efd", "target-arrow-color": "#0d6efd", "width": 2.4, "opacity": 1 } }
      ],
      layout: { name: "cose", animate: false, nodeRepulsion: 9000, idealEdgeLength: 90, padding: 20 }
    });

    function direction() { return $("dm-dir-up").checked ? "up" : ($("dm-dir-both").checked ? "both" : "down"); }
    function resetHl() { cy.elements().removeClass("dim sel path"); }
    function describe(node, d) {
      var data = node.data();
      $("dm-sel-title").textContent = data.label;
      var body = clear($("dm-sel-body"));
      append(body, el("div", { cls: "small mb-1", text: "Type: " + data.kind + (data.publisher ? " · " + data.publisher : "") }));
      append(body, el("div", { cls: "small mb-1", text: "Risk: " + (data.findings || 0) + " static finding(s)" + (data.findings ? " — band " + data.risk_band : "") }));
      append(body, el("div", { cls: "small mb-1", text: "Depends on " + node.outgoers("node").length + " · Depended on by " + node.incomers("node").length }));
      var affected = (d === "up") ? node.predecessors("node")
        : (d === "both") ? node.predecessors("node").union(node.successors("node")) : node.successors("node");
      append(body, el("div", { cls: "small fw-semibold mt-2", text: (d === "up" ? "Could be affected by a change here (" : d === "both" ? "Connected both ways (" : "This package pulls in (") + affected.length + "):" }));
      var ul = el("ul", { cls: "small mb-0 dm-afflist" });
      affected.slice(0, 60).forEach(function (m) { append(ul, el("li", { text: m.data("label") })); });
      if (!affected.length) append(ul, el("li", { cls: "text-body-secondary", text: "none recorded" }));
      append(body, ul);
      if (data.in_archive) {
        append(body, el("div", { cls: "mt-2" }, el("button", { cls: "btn btn-sm btn-primary", text: "Drill into elements \u2192",
          on: { click: function () { dmDrillInto(data.label); } } })));
      } else {
        append(body, el("div", { cls: "small text-body-secondary mt-2", text: "Referenced package — not in this archive, so no elements to drill into." }));
      }
    }
    function selectNode(node) {
      resetHl();
      var d = direction(), set = node;
      if (d === "down" || d === "both") set = set.union(node.successors());
      if (d === "up" || d === "both") set = set.union(node.predecessors());
      cy.elements().addClass("dim");
      set.removeClass("dim");
      set.edges().addClass("path");
      node.addClass("sel");
      describe(node, d);
    }
    cy.on("tap", "node", function (ev) { selectNode(ev.target); });
    cy.on("tap", function (ev) {
      if (ev.target !== cy) return;
      resetHl();
      $("dm-sel-title").textContent = "Select a package";
      clear($("dm-sel-body")).textContent = "Click a node to see what it depends on, what depends on it, and its risk.";
    });
    $("dm-fit").addEventListener("click", function () { resetHl(); cy.fit(undefined, 30); });
    $("dm-search").addEventListener("input", function () {
      var q = this.value.trim().toLowerCase();
      resetHl();
      if (!q) return;
      cy.elements().addClass("dim");
      cy.nodes().filter(function (n) { return n.data("label").toLowerCase().indexOf(q) >= 0; }).removeClass("dim");
    });
    function applyFilters() {
      var customOnly = $("dm-custom-only").checked, riskOnly = $("dm-risk-only").checked;
      cy.batch(function () {
        cy.nodes().forEach(function (n) {
          var b = n.data("risk_band");
          var hide = (customOnly && n.data("kind") !== "custom") || (riskOnly && b !== "high" && b !== "medium");
          n.style("display", hide ? "none" : "element");
        });
      });
    }
    $("dm-custom-only").addEventListener("change", applyFilters);
    $("dm-risk-only").addEventListener("change", applyFilters);
    ["dm-dir-up", "dm-dir-down", "dm-dir-both"].forEach(function (id) {
      $(id).addEventListener("change", function () { var s = cy.$("node.sel"); if (s.length) selectNode(s); });
    });
  }

  function dmBandBadge(band) {
    var cls = band === "high" ? "text-bg-danger" : band === "medium" ? "text-bg-warning" : band === "low" ? "text-bg-secondary" : "text-bg-light border";
    return el("span", { cls: "badge " + cls, text: band === "none" ? "no findings" : band + " risk" });
  }

  function dmProcCard(p) {
    var body = el("div", { cls: "card-body" });
    var head = el("div", { cls: "d-flex align-items-center gap-2 mb-1" });
    append(head, el("h3", { cls: "h6 mb-0 me-auto text-break", text: p.process }));
    append(head, dmBandBadge(p.risk_band));
    append(body, head);
    var sev = p.severity || {};
    append(body, el("div", { cls: "small text-body-secondary mb-2", text:
      p.components_with_findings + " of " + p.component_count + " components with findings · " + (p.findings || 0) + " finding(s)" +
      (sev.critical ? " · " + sev.critical + " critical" : "") + (sev.high ? " · " + sev.high + " high" : "") +
      (sev.medium ? " · " + sev.medium + " medium" : "") }));
    var withF = (p.components || []).filter(function (c) { return c.findings; });
    var table = el("table", { cls: "table table-sm mb-0" });
    var tr = el("tr");
    ["Component", "Role", "Type", "Findings", "Risk"].forEach(function (h) { append(tr, el("th", { scope: "col", cls: "small", text: h })); });
    append(table, el("thead", {}, tr));
    var tb = el("tbody");
    (withF.length ? withF : (p.components || []).slice(0, 5)).forEach(function (c) {
      var row = el("tr");
      append(row, el("td", { cls: "small text-break", text: c.name }));
      append(row, el("td", { cls: "small", text: c.role || "—" }));
      append(row, el("td", { cls: "small", text: c.type || "" }));
      append(row, el("td", { cls: "small", text: String(c.findings || 0) }));
      append(row, el("td", {}, dmBandBadge(c.risk_band)));
      append(tb, row);
      if (c.findings && c.top_rules && c.top_rules.length) {
        append(tb, el("tr", {}, el("td", { cls: "small text-body-secondary", colspan: "5", text: "rules: " + c.top_rules.join(", ") })));
      }
    });
    append(table, tb);
    append(body, el("div", { cls: "table-responsive dm-afflist", style: "max-height:32vh" }, table));
    if (p.components_truncated) append(body, el("div", { cls: "small text-body-secondary mt-1", text: "+" + p.components_truncated + " more components not shown." }));
    if (!withF.length) append(body, el("div", { cls: "small text-body-secondary mt-1", text: "No static finding on a mapped component (not a guarantee it is safe)." }));
    return el("div", { cls: "col-lg-6" }, el("section", { cls: "card shadow-sm h-100" }, body));
  }

  function loadProcessRisk() {
    api("GET", "/api/runs/" + encodeURIComponent(RUN) + "/d365/process-risk").then(function (d) {
      if (!d.available) return;  // optional lens; the graph above still shows
      var pr = d.process_risk || {};
      $("dm-proc").classList.remove("d-none");
      var st = pr.stats || {};
      $("dm-proc-stats").textContent = (st.processes_with_risk || 0) + " of " + (st.processes || 0) +
        " processes carry static findings · " + (st.components_with_findings || 0) + "/" + (st.components || 0) + " mapped components";
      var lim = clear($("dm-proc-limitations"));
      (pr.limitations || []).forEach(function (l) { append(lim, el("li", { text: l })); });
      function draw() {
        var riskOnly = $("dm-proc-risk-only").checked;
        var list = clear($("dm-proc-list"));
        var shown = 0;
        (pr.processes || []).forEach(function (p) { if (riskOnly && !p.findings) return; shown++; append(list, dmProcCard(p)); });
        if (!shown) append(list, el("div", { cls: "col-12 small text-body-secondary",
          text: riskOnly ? "No mapped process carries a static finding. Untick the filter to see all mapped processes." : "No processes were mapped." }));
      }
      $("dm-proc-risk-only").addEventListener("change", draw);
      draw();
    }).catch(function () { /* process risk is optional; never break the map page */ });
  }

  // ------------------------------------------------------ impact hotspots & blast radius (whole run)
  function dmHotRow(h) {
    var tr = el("tr", { cls: "dm-hot-row", role: "button", tabindex: "0", title: "Trace blast radius" });
    var name = el("td", { cls: "text-break" });
    append(name, el("div", { cls: "fw-semibold", text: h.name }));
    append(name, el("div", { cls: "text-body-secondary", text: (h.etype || "") + (h.is_extension ? " · extension" : "") +
      (h.packages && h.packages.length ? " · " + h.packages.join(", ") : "") }));
    append(tr, name);
    append(tr, el("td", { cls: "text-end fw-semibold", text: String(h.fan_in) }));
    append(tr, el("td", {}, dmBandBadge(h.risk_band)));
    function go() { $("dm-blast-input").value = h.name; loadBlastRadius(h.name, (h.packages || [])[0]); }
    tr.addEventListener("click", go);
    tr.addEventListener("keydown", function (ev) { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); go(); } });
    return tr;
  }

  function loadHotspots() {
    api("GET", "/api/runs/" + encodeURIComponent(RUN) + "/d365/hotspots").then(function (d) {
      if (!d.available) return;  // optional lens; the graph above still shows
      var h = d.hotspots || {};
      $("dm-impact").classList.remove("d-none");
      var st = h.stats || {};
      $("dm-hot-stats").textContent = "top " + (st.shown || 0) + " of " + (st.ranked || 0) + " · widest fan-in " + (st.max_fan_in || 0);
      var rows = clear($("dm-hot-rows"));
      (h.hotspots || []).forEach(function (hs) { append(rows, dmHotRow(hs)); });
      if (!(h.hotspots || []).length) append(rows, el("tr", {}, el("td", { colspan: "3", cls: "text-body-secondary", text: "No references between elements were recorded." })));
      var lim = clear($("dm-impact-limitations"));
      (h.limitations || []).forEach(function (l) { append(lim, el("li", { text: l })); });
    }).catch(function () { /* hotspots are optional; never break the map page */ });
  }

  function dmChip(text, band) {
    var cls = band === "high" ? "text-bg-danger" : band === "medium" ? "text-bg-warning" : "text-bg-light border";
    return el("span", { cls: "badge rounded-pill me-1 mb-1 " + cls, text: text });
  }

  function renderBlast(b) {
    var host = clear($("dm-blast"));
    host.classList.remove("text-body-secondary");
    var t = b.target || {};
    var head = el("div", { cls: "d-flex align-items-center gap-2 mb-1" });
    append(head, el("h4", { cls: "h6 mb-0 me-auto text-break", text: t.name }));
    append(head, dmBandBadge(t.risk_band));
    append(host, head);
    append(host, el("div", { cls: "small text-body-secondary mb-2", text:
      (t.etype || "?") + (t.is_extension ? " · extension" : "") + " · " + (t.package || "") +
      (t.in_archive ? "" : " · outside archive") + (t.findings ? " · " + t.findings + " finding(s) on it" : "") }));

    if (!t.total_dependents) {
      append(host, el("div", { cls: "alert alert-success py-2 small mb-0", text: "Nothing in this run declares a reference to " + t.name + ", so no downstream impact was found. (A change could still affect it through references not captured in metadata.)" }));
      return;
    }

    var risk = b.risk || {};
    append(host, el("div", { cls: "mb-2" },
      el("span", { cls: "fs-5 fw-semibold", text: String(t.total_dependents) }),
      el("span", { cls: "small text-body-secondary", text: " artifacts may be affected (" + t.direct_dependents + " directly) across " + (b.by_package || []).length + " package(s) · " + (risk.affected_with_findings || 0) + " carry static findings" })));

    // by-package breakdown
    var bp = el("div", { cls: "mb-2" });
    (b.by_package || []).forEach(function (p) {
      var row = el("div", { cls: "d-flex align-items-center gap-2 small mb-1" });
      append(row, el("span", { cls: "text-break", style: "min-width:10rem", text: p.package }));
      var barWrap = el("div", { cls: "flex-grow-1 bg-body-tertiary rounded", style: "height:8px;overflow:hidden" });
      var pct = Math.max(4, Math.round((p.count / t.total_dependents) * 100));
      append(barWrap, el("div", { cls: "bg-primary", style: "height:8px;width:" + pct + "%" }));
      append(row, barWrap);
      append(row, el("span", { cls: "text-body-secondary", style: "min-width:7rem", text: p.count + (p.with_findings ? " · " + p.with_findings + " risky" : "") }));
      append(bp, row);
    });
    append(host, bp);

    // touched processes + integrations
    if ((b.processes || []).length) {
      var pc = el("div", { cls: "mb-2" }, el("div", { cls: "small fw-semibold", text: "Business processes touched:" }));
      var pch = el("div");
      b.processes.forEach(function (p) { append(pch, dmChip(p.process + " (" + p.components.length + ")", "medium")); });
      append(pc, pch); append(host, pc);
    }
    if ((b.integrations || []).length) {
      var ic = el("div", { cls: "mb-2" }, el("div", { cls: "small fw-semibold", text: "Integrations touched:" }));
      var ich = el("div");
      b.integrations.forEach(function (i) { append(ich, dmChip((i.name || "integration") + (i.direction ? " · " + i.direction : ""), "high")); });
      append(ic, ich); append(host, ic);
    }

    // affected elements table
    var table = el("table", { cls: "table table-sm small mb-0" });
    var hr = el("tr");
    ["Element", "Package", "Type", "Hops", "Risk"].forEach(function (c) { append(hr, el("th", { scope: "col", text: c })); });
    append(table, el("thead", {}, hr));
    var tb = el("tbody");
    (b.elements || []).forEach(function (e) {
      var row = el("tr");
      append(row, el("td", { cls: "text-break", text: e.name + (e.in_archive ? "" : " *") }));
      append(row, el("td", { cls: "text-break", text: e.package }));
      append(row, el("td", { text: e.etype || "" }));
      append(row, el("td", { text: String(e.depth) }));
      append(row, el("td", {}, dmBandBadge(e.risk_band)));
      append(tb, row);
    });
    append(table, tb);
    append(host, el("div", { cls: "table-responsive dm-afflist", style: "max-height:36vh" }, table));
    if (b.elements_truncated) append(host, el("div", { cls: "small text-body-secondary mt-1", text: "+" + b.elements_truncated + " more affected elements not shown." }));
    append(host, el("div", { cls: "small text-body-secondary mt-1", text: "Hops = reference steps from the element. An element marked * is referenced but not present in this archive." }));
  }

  function loadBlastRadius(element, pkg) {
    if (!element) return;
    var url = "/api/runs/" + encodeURIComponent(RUN) + "/d365/blast-radius?element=" + encodeURIComponent(element);
    if (pkg) url += "&package=" + encodeURIComponent(pkg);
    var host = clear($("dm-blast"));
    host.classList.remove("text-body-secondary");
    append(host, el("div", { cls: "text-body-secondary small", text: "Tracing " + element + "…" }));
    api("GET", url).then(function (d) {
      if (!d.available) {
        var h = clear($("dm-blast")); h.classList.add("text-body-secondary");
        append(h, el("div", { cls: "small", text: d.reason || "No impact information for this element." }));
        return;
      }
      renderBlast(d.blast || {});
    }).catch(function (e) { toast(e.message, true); });
  }

  // ------------------------------------------------------ element-level drill-down (one package)
  var dmElCy = null;

  function dmElemColor(etype) {
    var t = (etype || "").toLowerCase();
    if (t.indexOf("axsecurity") === 0) return "#7d3cb5";
    if (t.indexOf("axform") === 0 || t.indexOf("axmenu") === 0 || t.indexOf("axtile") === 0 || t.indexOf("axreport") === 0) return "#1f6feb";
    if (t === "axclass") return "#b5890b";
    if (t.indexOf("axtable") === 0 || t.indexOf("axview") === 0 || t.indexOf("axquery") === 0 || t.indexOf("axdata") === 0 ||
        t.indexOf("axedt") === 0 || t.indexOf("axenum") === 0 || t.indexOf("axmap") === 0) return "#1d6f42";
    return "#51607a";
  }

  function dmDrillInto(pkg) {
    api("GET", "/api/runs/" + encodeURIComponent(RUN) + "/d365/graph/elements?package=" + encodeURIComponent(pkg)).then(function (d) {
      if (!d.available) { toast(d.reason || "No elements for this package.", true); return; }
      var g = d.graph || {};
      $("dm-pkg-view").classList.add("d-none");
      $("dm-el-view").classList.remove("d-none");
      $("dm-el-title").textContent = "Elements of " + pkg;
      var st = g.stats || {};
      var elemText = (st.truncated && st.total_in_package && st.total_in_package > st.elements)
        ? (st.elements || 0) + " of " + st.total_in_package + " elements (most-connected shown)"
        : (st.elements || 0) + " elements";
      $("dm-el-stats").textContent = elemText + " · " + (st.edges || 0) + " references";
      var leg = clear($("dm-el-legend"));
      [["Data (table/view/EDT/enum)", "#1d6f42"], ["Code (class)", "#b5890b"], ["UI (form/menu/report)", "#1f6feb"],
       ["Security", "#7d3cb5"], ["Other / outside package", "#51607a"]].forEach(function (p) {
        append(leg, el("li", { cls: "mb-1 d-flex align-items-start gap-2" },
          el("span", { cls: "dm-swatch", style: "background:" + p[1] }), el("span", { cls: "small", text: p[0] })));
      });
      append(leg, el("li", { cls: "mt-2 small text-body-secondary", text: "A red ring marks a static finding; a diamond is an extension; a dashed edge points outside the package. Arrow A → B means A references B." }));
      var lim = clear($("dm-el-limitations"));
      (g.limitations || []).forEach(function (l) { append(lim, el("li", { text: l })); });
      if (typeof window.cytoscape === "undefined") { toast("The graph library did not load.", true); return; }
      renderElementGraph(g);
    }).catch(function (e) { toast(e.message, true); });
  }

  function renderElementGraph(g) {
    if (dmElCy) { dmElCy.destroy(); dmElCy = null; }
    var els = [];
    var ids = {};
    (g.nodes || []).forEach(function (n) { ids[n.data.id] = true; els.push({ data: n.data }); });
    // Guard: an edge whose endpoints are not both nodes makes Cytoscape throw and the whole graph
    // renders blank, so drop any dangling edge rather than trust the payload.
    (g.edges || []).forEach(function (e) { if (ids[e.data.source] && ids[e.data.target]) els.push({ data: e.data }); });
    var cy = window.cytoscape({
      container: $("dm-el-cy"), elements: els, wheelSensitivity: 0.2,
      style: [
        { selector: "node", style: {
          "label": "data(label)", "font-size": 8, "text-wrap": "wrap", "text-max-width": 100,
          "text-valign": "center", "color": "#fff", "text-outline-width": 1.2, "text-outline-color": "#2b3440",
          "background-color": function (n) { return n.data("in_package") ? dmElemColor(n.data("etype")) : "#9aa6b2"; },
          "border-color": function (n) { return DM_RISK_RING[n.data("risk_band")] || "#dfe5ec"; },
          "border-width": function (n) { var b = n.data("risk_band"); return b === "high" ? 6 : b === "medium" ? 4 : 2; },
          "width": 24, "height": 24,
          "shape": function (n) { return !n.data("in_package") ? "round-rectangle" : (n.data("is_extension") ? "diamond" : "ellipse"); }
        } },
        { selector: "edge", style: {
          "width": 1, "line-color": "#b7c0cb", "target-arrow-color": "#b7c0cb", "target-arrow-shape": "triangle",
          "curve-style": "bezier", "arrow-scale": 0.7,
          "line-style": function (e) { return e.data("external") ? "dashed" : "solid"; }
        } },
        { selector: ".dim", style: { "opacity": 0.1 } },
        { selector: "node.sel", style: { "border-color": "#0d6efd", "border-width": 6 } },
        { selector: "edge.path", style: { "line-color": "#0d6efd", "target-arrow-color": "#0d6efd", "width": 2.2, "opacity": 1 } }
      ],
      layout: { name: "cose", animate: false, nodeRepulsion: 8000, idealEdgeLength: 70, padding: 20 }
    });
    dmElCy = cy;

    function direction() { return $("dm-el-dir-up").checked ? "up" : ($("dm-el-dir-both").checked ? "both" : "down"); }
    function resetHl() { cy.elements().removeClass("dim sel path"); }
    function describe(node, d) {
      var data = node.data();
      $("dm-el-sel-title").textContent = data.label;
      var body = clear($("dm-el-sel-body"));
      append(body, el("div", { cls: "small mb-1", text: "Type: " + (data.etype || "?") +
        (data.is_extension ? " (extension" + (data.extends ? " of " + data.extends : "") + ")" : "") + (data.in_package ? "" : " · outside package") }));
      append(body, el("div", { cls: "small mb-1", text: "Risk: " + (data.findings || 0) + " static finding(s)" + (data.findings ? " — band " + data.risk_band : "") }));
      if (data.top_rules && data.top_rules.length) append(body, el("div", { cls: "small text-body-secondary mb-1", text: "rules: " + data.top_rules.join(", ") }));
      if (data.path) append(body, el("div", { cls: "small text-body-secondary mb-1 text-break", text: data.path + (data.line ? ":" + data.line : "") }));
      append(body, el("div", { cls: "small mb-1", text: "References " + node.outgoers("node").length + " · Referenced by " + node.incomers("node").length }));
      var affected = (d === "up") ? node.predecessors("node") : (d === "both") ? node.predecessors("node").union(node.successors("node")) : node.successors("node");
      append(body, el("div", { cls: "small fw-semibold mt-2", text: (d === "up" ? "Could be affected by a change here (" : d === "both" ? "Connected both ways (" : "This element references (") + affected.length + "):" }));
      var ul = el("ul", { cls: "small mb-0 dm-afflist" });
      affected.slice(0, 60).forEach(function (m) { append(ul, el("li", { text: m.data("label") })); });
      if (!affected.length) append(ul, el("li", { cls: "text-body-secondary", text: "none recorded" }));
      append(body, ul);
    }
    function selectNode(node) {
      resetHl();
      var d = direction(), set = node;
      if (d === "down" || d === "both") set = set.union(node.successors());
      if (d === "up" || d === "both") set = set.union(node.predecessors());
      cy.elements().addClass("dim");
      set.removeClass("dim");
      set.edges().addClass("path");
      node.addClass("sel");
      describe(node, d);
    }
    cy.on("tap", "node", function (ev) { selectNode(ev.target); });
    cy.on("tap", function (ev) {
      if (ev.target !== cy) return;
      resetHl();
      $("dm-el-sel-title").textContent = "Select an element";
      clear($("dm-el-sel-body")).textContent = "Click an element to see its references and its risk.";
    });
    $("dm-el-fit").onclick = function () { resetHl(); cy.fit(undefined, 30); };
    $("dm-el-search").oninput = function () {
      var q = this.value.trim().toLowerCase();
      resetHl();
      if (!q) return;
      cy.elements().addClass("dim");
      cy.nodes().filter(function (n) { return n.data("label").toLowerCase().indexOf(q) >= 0; }).removeClass("dim");
    };
    $("dm-el-risk-only").onchange = function () {
      var riskOnly = this.checked;
      cy.batch(function () { cy.nodes().forEach(function (n) {
        var b = n.data("risk_band");
        n.style("display", (riskOnly && b !== "high" && b !== "medium") ? "none" : "element");
      }); });
    };
    ["dm-el-dir-up", "dm-el-dir-down", "dm-el-dir-both"].forEach(function (id) {
      $(id).onchange = function () { var s = cy.$("node.sel"); if (s.length) selectNode(s); };
    });
  }

  // ---- Code Dependency Map (general, language-agnostic) --------------------------------------
  var CM_LANG_COLOR = {
    python: "#3572A5", javascript: "#f1c40f", typescript: "#2b7489", java: "#b07219",
    csharp: "#68217a", "c#": "#68217a", c: "#555555", "c++": "#6f4e9c", cpp: "#6f4e9c",
    php: "#4F5D95", go: "#00ADD8", ruby: "#cc342d", rust: "#dea584", kotlin: "#A97BFF",
    swift: "#F05138", scala: "#c22d40", "x++": "#7a4f9c"
  };
  function cmColor(lang) { return CM_LANG_COLOR[(lang || "").toLowerCase()] || "#51607a"; }

  function initCodeMap() {
    loadCodeHotspots();
    $("cm-blast-go").addEventListener("click", function () { loadCodeBlast($("cm-blast-input").value.trim()); });
    $("cm-blast-input").addEventListener("keydown", function (ev) { if (ev.key === "Enter") { ev.preventDefault(); loadCodeBlast(this.value.trim()); } });
    ["cm-drill-sort-line", "cm-drill-sort-cx", "cm-drill-sort-risk"].forEach(function (id) {
      $(id).addEventListener("change", renderFileDrill);
    });
    $("cm-drill-close").addEventListener("click", function () { $("cm-drill").classList.add("d-none"); CM_DRILL = null; });
    api("GET", "/api/runs/" + encodeURIComponent(RUN) + "/code/graph").then(function (d) {
      if (!d.available) { var e = $("cm-empty"); e.classList.remove("d-none"); e.textContent = d.reason; return; }
      var g = d.graph || {};
      $("cm-content").classList.remove("d-none");
      var leg = clear($("cm-legend"));
      var langs = g.legend || {};
      Object.keys(langs).forEach(function (k) {
        append(leg, el("li", { cls: "mb-1 d-flex align-items-center gap-2" },
          el("span", { cls: "dm-swatch", style: "background:" + cmColor(k) }),
          el("span", { cls: "small", text: k + " (" + langs[k] + ")" })));
      });
      append(leg, el("li", { cls: "mt-2 small text-body-secondary", text: "A red ring marks higher static risk; node size grows with how connected the file is. Arrow A → B means A imports B (A depends on B)." }));
      var lim = clear($("cm-limitations"));
      (g.limitations || []).forEach(function (l) { append(lim, el("li", { text: l })); });
      var st = g.stats || {};
      var shown = (st.truncated && st.total_nodes > st.nodes_shown) ? (st.nodes_shown + " of " + st.total_nodes + " connected files (most-connected shown)") : ((st.nodes_shown || 0) + " files");
      $("cm-stats").textContent = shown + " · " + (st.edges || 0) + " imports" + (st.isolated ? " · " + st.isolated + " isolated (not drawn)" : "");
      if (typeof window.cytoscape === "undefined") { toast("The graph library did not load.", true); return; }
      if (!(g.nodes || []).length) { $("cm-stats").textContent += " — nothing to draw"; return; }
      renderCodeGraph(g);
    }).catch(function (e) { toast(e.message, true); });
  }

  function renderCodeGraph(g) {
    var els = [];
    var ids = {};
    (g.nodes || []).forEach(function (n) { ids[n.data.id] = true; els.push({ data: n.data }); });
    (g.edges || []).forEach(function (e) { if (ids[e.data.source] && ids[e.data.target]) els.push({ data: e.data }); });
    var cy = window.cytoscape({
      container: $("cm-cy"), elements: els, wheelSensitivity: 0.2,
      style: [
        { selector: "node", style: {
          "label": "data(label)", "font-size": 8, "text-wrap": "wrap", "text-max-width": 110,
          "text-valign": "center", "color": "#fff", "text-outline-width": 1.2, "text-outline-color": "#2b3440",
          "background-color": function (n) { return cmColor(n.data("language")); },
          "border-color": function (n) { return DM_RISK_RING[n.data("risk_band")] || "#dfe5ec"; },
          "border-width": function (n) { var b = n.data("risk_band"); return b === "high" ? 6 : b === "medium" ? 4 : 2; },
          "width": function (n) { return 22 + Math.min(44, (n.data("degree") || 1) * 3); },
          "height": function (n) { return 22 + Math.min(44, (n.data("degree") || 1) * 3); },
          "shape": function (n) { return n.data("is_vendor") ? "round-rectangle" : "ellipse"; }
        } },
        { selector: "edge", style: {
          "width": 1.2, "line-color": "#b7c0cb", "target-arrow-color": "#b7c0cb", "target-arrow-shape": "triangle",
          "curve-style": "bezier", "arrow-scale": 0.8
        } },
        { selector: ".dim", style: { "opacity": 0.1 } },
        { selector: "node.sel", style: { "border-color": "#0d6efd", "border-width": 6 } },
        { selector: "edge.path", style: { "line-color": "#0d6efd", "target-arrow-color": "#0d6efd", "width": 2.4, "opacity": 1 } }
      ],
      layout: { name: "cose", animate: false, nodeRepulsion: 9000, idealEdgeLength: 90, padding: 20 }
    });

    function direction() { return $("cm-dir-up").checked ? "up" : ($("cm-dir-both").checked ? "both" : "down"); }
    function resetHl() { cy.elements().removeClass("dim sel path"); }
    function describe(node, d) {
      var data = node.data();
      $("cm-sel-title").textContent = data.label;
      var body = clear($("cm-sel-body"));
      append(body, el("div", { cls: "small text-break mb-1", text: data.path }));
      append(body, el("div", { cls: "small mb-1", text: "Language: " + data.language + " · " + (data.loc || 0) + " LOC" + (data.is_test ? " · test" : "") + (data.is_vendor ? " · vendor/generated" : "") }));
      append(body, el("div", { cls: "small mb-1", text: "Risk: " + (data.findings || 0) + " static finding(s)" + (data.findings ? " — band " + data.risk_band : "") }));
      append(body, el("div", { cls: "small mb-1", text: "Imports " + node.outgoers("node").length + " · Imported by " + node.incomers("node").length + (data.external_imports ? " · " + data.external_imports + " external import(s)" : "") }));
      var affected = (d === "up") ? node.predecessors("node")
        : (d === "both") ? node.predecessors("node").union(node.successors("node")) : node.successors("node");
      append(body, el("div", { cls: "small fw-semibold mt-2", text: (d === "up" ? "Could be affected by a change here (" : d === "both" ? "Connected both ways (" : "This file imports (") + affected.length + "):" }));
      var ul = el("ul", { cls: "small mb-0 dm-afflist" });
      affected.slice(0, 60).forEach(function (m) { append(ul, el("li", { text: m.data("label") })); });
      if (!affected.length) append(ul, el("li", { cls: "text-body-secondary", text: "none recorded" }));
      append(body, ul);
      var btn = el("button", { cls: "btn btn-sm btn-outline-primary mt-2", type: "button", text: "Inspect functions & classes ▸" });
      btn.addEventListener("click", function () { loadFileDrill(data.id, data.label); });
      append(body, btn);
    }
    function selectNode(node) {
      resetHl();
      var d = direction(), set = node;
      if (d === "down" || d === "both") set = set.union(node.successors());
      if (d === "up" || d === "both") set = set.union(node.predecessors());
      cy.elements().addClass("dim");
      set.removeClass("dim");
      set.edges().addClass("path");
      node.addClass("sel");
      describe(node, d);
    }
    cy.on("tap", "node", function (ev) { selectNode(ev.target); });
    cy.on("tap", function (ev) {
      if (ev.target !== cy) return;
      resetHl();
      $("cm-sel-title").textContent = "Select a file";
      clear($("cm-sel-body")).textContent = "Click a node to see what it imports, what imports it, and its risk.";
    });
    $("cm-fit").addEventListener("click", function () { resetHl(); cy.fit(undefined, 30); });
    $("cm-search").addEventListener("input", function () {
      var q = this.value.trim().toLowerCase();
      resetHl();
      if (!q) return;
      cy.elements().addClass("dim");
      cy.nodes().filter(function (n) { return (n.data("label") + " " + n.data("path")).toLowerCase().indexOf(q) >= 0; }).removeClass("dim");
    });
    function applyFilters() {
      var riskOnly = $("cm-risk-only").checked, hideTests = $("cm-hide-tests").checked;
      cy.batch(function () {
        cy.nodes().forEach(function (n) {
          var b = n.data("risk_band");
          var hide = (riskOnly && b !== "high" && b !== "medium") || (hideTests && n.data("is_test"));
          n.style("display", hide ? "none" : "element");
        });
      });
    }
    $("cm-risk-only").addEventListener("change", applyFilters);
    $("cm-hide-tests").addEventListener("change", applyFilters);
    ["cm-dir-up", "cm-dir-down", "cm-dir-both"].forEach(function (id) {
      $(id).addEventListener("change", function () { var s = cy.$("node.sel"); if (s.length) selectNode(s); });
    });
  }

  function codeHotRow(h) {
    var tr = el("tr", { cls: "dm-hot-row", role: "button", tabindex: "0", title: "Trace blast radius" });
    var name = el("td", { cls: "text-break" });
    append(name, el("div", { cls: "fw-semibold", text: h.label }));
    append(name, el("div", { cls: "text-body-secondary", text: h.file + " · " + h.language }));
    append(tr, name);
    append(tr, el("td", { cls: "text-end fw-semibold", text: String(h.fan_in) }));
    append(tr, el("td", {}, dmBandBadge(h.risk_band)));
    function go() { $("cm-blast-input").value = h.file; loadCodeBlast(h.file); }
    tr.addEventListener("click", go);
    tr.addEventListener("keydown", function (ev) { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); go(); } });
    return tr;
  }

  function loadCodeHotspots() {
    api("GET", "/api/runs/" + encodeURIComponent(RUN) + "/code/hotspots").then(function (d) {
      if (!d.available) return;  // optional lens; the graph above still shows
      var h = d.hotspots || {};
      $("cm-impact").classList.remove("d-none");
      var st = h.stats || {};
      $("cm-hot-stats").textContent = "top " + (st.shown || 0) + " of " + (st.ranked || 0) + " · widest fan-in " + (st.max_fan_in || 0);
      var rows = clear($("cm-hot-rows"));
      (h.hotspots || []).forEach(function (hs) { append(rows, codeHotRow(hs)); });
      if (!(h.hotspots || []).length) append(rows, el("tr", {}, el("td", { colspan: "3", cls: "text-body-secondary", text: "No import dependencies between files were resolved." })));
      var lim = clear($("cm-impact-limitations"));
      (h.limitations || []).forEach(function (l) { append(lim, el("li", { text: l })); });
    }).catch(function () { /* hotspots are optional; never break the map page */ });
  }

  function renderCodeBlast(b) {
    var host = clear($("cm-blast"));
    host.classList.remove("text-body-secondary");
    var t = b.target || {};
    var head = el("div", { cls: "d-flex align-items-center gap-2 mb-1" });
    append(head, el("h4", { cls: "h6 mb-0 me-auto text-break", text: t.label }));
    append(head, dmBandBadge(t.risk_band));
    append(host, head);
    append(host, el("div", { cls: "small text-body-secondary mb-2 text-break", text:
      t.file + " · " + (t.language || "?") + (t.findings ? " · " + t.findings + " finding(s) on it" : "") }));

    if (!t.total_dependents) {
      append(host, el("div", { cls: "alert alert-success py-2 small mb-0", text: "Nothing in this run imports " + t.label + ", so no downstream impact was found. (A change could still affect it through wiring not captured as a static import.)" }));
      return;
    }

    var risk = b.risk || {};
    append(host, el("div", { cls: "mb-2" },
      el("span", { cls: "fs-5 fw-semibold", text: String(t.total_dependents) }),
      el("span", { cls: "small text-body-secondary", text: " files may be affected (" + t.direct_dependents + " directly) across " + (b.by_dir || []).length + " folder(s) · " + (risk.affected_with_findings || 0) + " carry static findings" })));

    var bp = el("div", { cls: "mb-2" });
    (b.by_dir || []).forEach(function (p) {
      var row = el("div", { cls: "d-flex align-items-center gap-2 small mb-1" });
      append(row, el("span", { cls: "text-break", style: "min-width:10rem", text: p.dir }));
      var barWrap = el("div", { cls: "flex-grow-1 bg-body-tertiary rounded", style: "height:8px;overflow:hidden" });
      var pct = Math.max(4, Math.round((p.count / t.total_dependents) * 100));
      append(barWrap, el("div", { cls: "bg-primary", style: "height:8px;width:" + pct + "%" }));
      append(row, barWrap);
      append(row, el("span", { cls: "text-body-secondary", style: "min-width:7rem", text: p.count + (p.with_findings ? " · " + p.with_findings + " risky" : "") }));
      append(bp, row);
    });
    append(host, bp);

    var table = el("table", { cls: "table table-sm small mb-0" });
    var hr = el("tr");
    ["File", "Folder", "Lang", "Hops", "Risk"].forEach(function (c) { append(hr, el("th", { scope: "col", text: c })); });
    append(table, el("thead", {}, hr));
    var tb = el("tbody");
    (b.files || []).forEach(function (e) {
      var row = el("tr");
      append(row, el("td", { cls: "text-break", text: e.label }));
      append(row, el("td", { cls: "text-break", text: e.dir }));
      append(row, el("td", { text: e.language || "" }));
      append(row, el("td", { text: String(e.depth) }));
      append(row, el("td", {}, dmBandBadge(e.risk_band)));
      append(tb, row);
    });
    append(table, tb);
    append(host, el("div", { cls: "table-responsive dm-afflist", style: "max-height:36vh" }, table));
    if (b.files_truncated) append(host, el("div", { cls: "small text-body-secondary mt-1", text: "+" + b.files_truncated + " more affected files not shown." }));
    append(host, el("div", { cls: "small text-body-secondary mt-1", text: "Hops = import steps from the file you traced." }));
  }

  function loadCodeBlast(file) {
    if (!file) return;
    var host = clear($("cm-blast"));
    host.classList.remove("text-body-secondary");
    append(host, el("div", { cls: "text-body-secondary small", text: "Tracing " + file + "…" }));
    api("GET", "/api/runs/" + encodeURIComponent(RUN) + "/code/blast-radius?file=" + encodeURIComponent(file)).then(function (d) {
      if (!d.available) {
        var h = clear($("cm-blast")); h.classList.add("text-body-secondary");
        append(h, el("div", { cls: "small", text: d.reason || "No impact information for this file." }));
        return;
      }
      renderCodeBlast(d.blast || {});
    }).catch(function (e) { toast(e.message, true); });
  }

  // ------------------------------------------------------ Code Map: symbol-level drill-down (one file)
  var CM_DRILL = null;

  function cmKindBadge(kind) {
    var k = (kind || "").toLowerCase();
    var cls = (k === "class" || k === "interface" || k === "struct" || k === "trait" || k === "enum") ? "text-bg-primary"
      : (k === "namespace" || k === "module") ? "text-bg-secondary"
      : (k === "method") ? "text-bg-info" : "text-bg-light border";
    return el("span", { cls: "badge rounded-pill " + cls, text: kind || "?" });
  }

  function cmDrillRow(sym, indent) {
    var tr = el("tr");
    var name = el("td", { cls: "text-break" });
    if (indent && sym.depth) name.style.paddingLeft = "1.5rem";
    append(name, el("span", { cls: sym.is_container ? "fw-semibold" : "", text: sym.name || "(anonymous)" }));
    if (sym.qualified_name && sym.qualified_name !== sym.name) name.title = sym.qualified_name;
    append(tr, name);
    append(tr, el("td", {}, cmKindBadge(sym.kind)));
    var lines = (sym.line_start != null) ? (sym.line_start + (sym.line_end && sym.line_end !== sym.line_start ? "–" + sym.line_end : "")) : "—";
    append(tr, el("td", { cls: "text-end text-body-secondary", text: lines }));
    append(tr, el("td", { cls: "text-end" + (sym.complexity >= 10 ? " fw-semibold text-danger" : ""), text: sym.complexity != null ? String(sym.complexity) : "—" }));
    append(tr, el("td", { cls: "text-end text-body-secondary", text: sym.params != null ? String(sym.params) : "—" }));
    append(tr, el("td", {}, sym.findings ? dmBandBadge(sym.risk_band) : el("span", { cls: "text-body-secondary small", text: "—" })));
    return tr;
  }

  function renderFileDrill() {
    var d = CM_DRILL; if (!d) return;
    var f = d.file || {};
    $("cm-drill-sub").textContent = f.path + " · " + f.language;
    var sum = clear($("cm-drill-summary"));
    function chip(label, val) { append(sum, el("span", {}, el("span", { cls: "fw-semibold", text: String(val) }), el("span", { cls: "text-body-secondary", text: " " + label }))); }
    chip("symbols", f.symbols || 0);
    chip("classes", f.containers || 0);
    chip("functions", (f.functions || 0) + (f.methods || 0));
    chip("max complexity", f.max_complexity || 0);
    chip("findings", f.findings_total || 0);
    if (d.module_findings) append(sum, el("span", { cls: "text-body-secondary", text: "(" + d.module_findings + " outside any symbol)" }));

    var sort = $("cm-drill-sort-cx").checked ? "cx" : $("cm-drill-sort-risk").checked ? "risk" : "line";
    var list = (d.symbols || []).slice();
    var indent = (sort === "line");
    if (sort === "cx") list.sort(function (a, b) { return (b.complexity || 0) - (a.complexity || 0); });
    else if (sort === "risk") list.sort(function (a, b) { return (b.findings || 0) - (a.findings || 0) || (b.complexity || 0) - (a.complexity || 0); });

    var rows = clear($("cm-drill-rows"));
    list.forEach(function (s) { append(rows, cmDrillRow(s, indent)); });
    if (!list.length) append(rows, el("tr", {}, el("td", { colspan: "6", cls: "text-body-secondary", text: "No symbols." })));
    var lim = clear($("cm-drill-limitations"));
    (d.limitations || []).forEach(function (l) { append(lim, el("li", { text: l })); });
  }

  function loadFileDrill(fileId, label) {
    if (fileId == null) return;
    var sec = $("cm-drill");
    sec.classList.remove("d-none");
    $("cm-drill-sub").textContent = "Loading " + (label || "") + "…";
    clear($("cm-drill-rows")); clear($("cm-drill-summary"));
    sec.scrollIntoView({ behavior: "smooth", block: "start" });
    api("GET", "/api/runs/" + encodeURIComponent(RUN) + "/code/file-symbols?file_id=" + encodeURIComponent(fileId)).then(function (d) {
      if (!d.available) {
        CM_DRILL = null;
        $("cm-drill-sub").textContent = (label || "") + " — " + (d.reason || "no symbols to show");
        clear($("cm-drill-rows")); clear($("cm-drill-summary")); clear($("cm-drill-limitations"));
        return;
      }
      CM_DRILL = d.drill || null;
      renderFileDrill();
    }).catch(function (e) { toast(e.message, true); });
  }

  var INIT = { home: initHome, run: initRun, projects: initProjects, project: initProject, findings: initFindings, portfolio: initPortfolio,
    reports: initReports, d365: initD365, depmap: initDepMap, codemap: initCodeMap, evidence: initEvidence, compare: initCompare, coverage: initCoverage };
  if (INIT[PAGE]) INIT[PAGE]();
})();
