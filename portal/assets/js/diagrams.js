/* ==========================================================================
   Potter Portal — diagrams.js
   Renders Mermaid figures and wires per-figure controls: zoom, pan,
   fullscreen, download SVG. Mermaid is pinned via CDN (see <script> in each
   page). Respects prefers-reduced-motion (Mermaid has no animation anyway).
   Every .figure already carries a textual caption in the HTML (a11y).
   ========================================================================== */
(function () {
  "use strict";

  function themeVar(name, fallback) {
    var v = getComputedStyle(document.documentElement).getPropertyValue(name);
    return (v && v.trim()) || fallback;
  }

  function initMermaid() {
    if (typeof window.mermaid === "undefined") {
      // CDN unavailable → leave the raw diagram source visible (it stays readable text).
      var blocks = document.querySelectorAll(".mermaid");
      for (var i = 0; i < blocks.length; i++) {
        var note = document.createElement("div");
        note.className = "mermaid-error";
        note.textContent = "(Mermaid não pôde ser carregado do CDN — o código-fonte do diagrama está acima. / Mermaid CDN unavailable — diagram source shown above.)";
        blocks[i].parentNode.insertBefore(note, blocks[i].nextSibling);
      }
      return;
    }
    var dark = document.documentElement.getAttribute("data-theme") !== "light";
    window.mermaid.initialize({
      startOnLoad: false,
      securityLevel: "strict",
      theme: "base",
      themeVariables: {
        fontFamily: themeVar("--font-sans", "Inter, sans-serif"),
        primaryColor: dark ? "#1d212b" : "#f2f3f6",
        primaryBorderColor: themeVar("--border-strong", "#363b48"),
        primaryTextColor: dark ? "#e7e9ee" : "#1a1d24",
        lineColor: dark ? "#8b909c" : "#6b7280",
        secondaryColor: "#241f00",
        tertiaryColor: dark ? "#141720" : "#ffffff",
        noteBkgColor: "#241f00",
        noteTextColor: themeVar("--accent", "#ffd21e")
      }
    });
    try {
      window.mermaid.run({ querySelector: ".figure .mermaid" });
    } catch (e) {
      try { window.mermaid.init(undefined, document.querySelectorAll(".figure .mermaid")); } catch (e2) {}
    }
  }

  /* ---- Per-figure controls ---- */
  function wireControls() {
    var figures = document.querySelectorAll(".figure");
    for (var i = 0; i < figures.length; i++) wireFigure(figures[i]);
  }

  function wireFigure(fig) {
    var body = fig.querySelector(".fig-body");
    var toolbar = fig.querySelector(".fig-toolbar");
    if (!body || !toolbar) return;
    var scale = 1;
    function apply() {
      var svg = body.querySelector("svg");
      if (svg) { svg.style.transformOrigin = "center top"; svg.style.transform = "scale(" + scale + ")"; }
    }
    toolbar.addEventListener("click", function (e) {
      var btn = e.target.closest("button"); if (!btn) return;
      var act = btn.getAttribute("data-act");
      if (act === "zoom-in") { scale = Math.min(scale + 0.2, 3); apply(); }
      else if (act === "zoom-out") { scale = Math.max(scale - 0.2, 0.4); apply(); }
      else if (act === "reset") { scale = 1; apply(); }
      else if (act === "fullscreen") { toggleFullscreen(fig); }
      else if (act === "svg") { downloadSvg(fig); }
    });
  }

  function toggleFullscreen(fig) {
    if (fig.classList.contains("fig-fullscreen")) {
      fig.classList.remove("fig-fullscreen");
      document.body.style.overflow = "";
    } else {
      fig.classList.add("fig-fullscreen");
      document.body.style.overflow = "hidden";
      var onKey = function (e) { if (e.key === "Escape") { fig.classList.remove("fig-fullscreen"); document.body.style.overflow = ""; document.removeEventListener("keydown", onKey); } };
      document.addEventListener("keydown", onKey);
    }
  }

  function downloadSvg(fig) {
    var svg = fig.querySelector("svg"); if (!svg) return;
    var title = (fig.getAttribute("data-id") || "diagram");
    var src = new XMLSerializer().serializeToString(svg);
    var blob = new Blob(['<?xml version="1.0" encoding="UTF-8"?>\n' + src], { type: "image/svg+xml" });
    var a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = title + ".svg";
    document.body.appendChild(a); a.click(); document.body.removeChild(a);
    setTimeout(function () { URL.revokeObjectURL(a.href); }, 1000);
  }

  function ready(fn) { if (document.readyState !== "loading") fn(); else document.addEventListener("DOMContentLoaded", fn); }
  ready(function () { initMermaid(); setTimeout(wireControls, 300); });

  // Re-render on theme change (observe data-theme attribute).
  var mo = new MutationObserver(function () {
    document.querySelectorAll(".figure .mermaid").forEach(function (m) { m.removeAttribute("data-processed"); });
    initMermaid(); setTimeout(wireControls, 300);
  });
  mo.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
})();
