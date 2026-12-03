/* Minimal, dependency-free SVG charts. All labels are inserted as text nodes (never as HTML). */
(function () {
  "use strict";
  var NS = "http://www.w3.org/2000/svg";
  var SEVERITY_COLORS = { critical: "#7a1020", high: "#c0392b", medium: "#9a4f0f", low: "#2f6fb0", info: "#5c636a" };
  var PALETTE = ["#1f6feb", "#00a6a6", "#6f42c1", "#d9822b", "#2e7d32", "#c2185b", "#5d4037", "#455a64", "#7cb342", "#8e24aa"];

  function svgEl(name, attrs) {
    var e = document.createElementNS(NS, name);
    Object.keys(attrs || {}).forEach(function (k) { e.setAttribute(k, attrs[k]); });
    return e;
  }

  function fmt(n) { return (n || 0).toLocaleString(); }

  /**
   * Horizontal bar chart.
   * items: [{label, value, color?}]; opts: {max: number of bars, title: accessible title, unit}
   */
  function bar(container, items, opts) {
    opts = opts || {};
    while (container.firstChild) container.removeChild(container.firstChild);
    var data = (items || []).filter(function (d) { return d && d.value > 0; });
    if (opts.max && data.length > opts.max) {
      var rest = data.slice(opts.max).reduce(function (a, d) { return a + d.value; }, 0);
      data = data.slice(0, opts.max);
      data.push({ label: "Other", value: rest, color: "#adb5bd" });
    }
    if (!data.length) {
      var p = document.createElement("p");
      p.className = "chart-empty mb-0";
      p.textContent = opts.empty || "No data.";
      container.appendChild(p);
      return;
    }
    // Use the real container width so labels render at their nominal font size in narrow cards.
    var width = Math.max(300, Math.min(900, container.clientWidth || 640));
    var rowH = 26, labelW = Math.round(Math.min(170, width * 0.34)), valueW = 70, height = data.length * rowH + 8;
    var maxV = Math.max.apply(null, data.map(function (d) { return d.value; }));
    var svg = svgEl("svg", { viewBox: "0 0 " + width + " " + height, role: "img" });
    var title = svgEl("title", {});
    title.textContent = (opts.title || "Bar chart") + ": " + data.map(function (d) { return d.label + " " + fmt(d.value); }).join(", ");
    svg.appendChild(title);
    data.forEach(function (d, i) {
      var y = 4 + i * rowH;
      var w = Math.max(2, (width - labelW - valueW) * d.value / maxV);
      var lbl = svgEl("text", { x: labelW - 8, y: y + rowH / 2 + 4, "text-anchor": "end", "class": "bar-label" });
      var text = String(d.label);
      lbl.textContent = text.length > 24 ? text.slice(0, 23) + "…" : text;
      svg.appendChild(lbl);
      var rect = svgEl("rect", { x: labelW, y: y + 4, width: w, height: rowH - 8, rx: 3, fill: d.color || PALETTE[i % PALETTE.length] });
      var tip = svgEl("title", {});
      tip.textContent = text + ": " + fmt(d.value) + (opts.unit ? " " + opts.unit : "");
      rect.appendChild(tip);
      svg.appendChild(rect);
      var val = svgEl("text", { x: labelW + w + 6, y: y + rowH / 2 + 4, "class": "bar-value" });
      val.textContent = fmt(d.value);
      svg.appendChild(val);
    });
    container.appendChild(svg);
  }

  window.CIACharts = { bar: bar, SEVERITY_COLORS: SEVERITY_COLORS, PALETTE: PALETTE };
})();
