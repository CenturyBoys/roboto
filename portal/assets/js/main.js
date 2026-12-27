/* ==========================================================================
   Potter Portal — main.js
   Theme persistence, mobile sidebar drawer, in-page TOC + scroll-spy,
   active sidebar link. No framework; progressive enhancement only.
   ========================================================================== */
(function () {
  "use strict";

  /* ---- Theme (dark default, persisted) ---- */
  var THEME_KEY = "potter-theme";
  function applyTheme(t) {
    if (t === "light") document.documentElement.setAttribute("data-theme", "light");
    else document.documentElement.removeAttribute("data-theme");
  }
  try { applyTheme(localStorage.getItem(THEME_KEY) || "dark"); } catch (e) {}

  function initTheme() {
    var btn = document.getElementById("theme-toggle");
    if (!btn) return;
    btn.addEventListener("click", function () {
      var cur = document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";
      var next = cur === "light" ? "dark" : "light";
      applyTheme(next);
      try { localStorage.setItem(THEME_KEY, next); } catch (e) {}
      btn.setAttribute("aria-label", next === "light" ? "Tema escuro" : "Tema claro");
    });
  }

  /* ---- Language preference (persisted; used by lang switch) ---- */
  try {
    var htmlLang = document.documentElement.getAttribute("lang");
    if (htmlLang) localStorage.setItem("potter-lang", htmlLang.indexOf("en") === 0 ? "en" : "pt");
  } catch (e) {}

  /* ---- Mobile sidebar drawer ---- */
  function initDrawer() {
    var toggle = document.getElementById("nav-toggle");
    var sidebar = document.getElementById("sidebar");
    var backdrop = document.getElementById("sidebar-backdrop");
    if (!toggle || !sidebar) return;
    function open() { sidebar.classList.add("open"); if (backdrop) backdrop.classList.add("open"); toggle.setAttribute("aria-expanded", "true"); }
    function close() { sidebar.classList.remove("open"); if (backdrop) backdrop.classList.remove("open"); toggle.setAttribute("aria-expanded", "false"); }
    toggle.addEventListener("click", function () { sidebar.classList.contains("open") ? close() : open(); });
    if (backdrop) backdrop.addEventListener("click", close);
    document.addEventListener("keydown", function (e) { if (e.key === "Escape") close(); });
  }

  /* ---- Active sidebar link ---- */
  function markActiveLink() {
    var here = location.pathname.split("/").pop() || "index.html";
    var links = document.querySelectorAll(".sidebar .nav-link");
    for (var i = 0; i < links.length; i++) {
      var href = (links[i].getAttribute("href") || "").split("/").pop();
      if (href === here) {
        links[i].classList.add("active");
        links[i].setAttribute("aria-current", "page");
      }
    }
  }

  /* ---- In-page TOC + scroll-spy ---- */
  function buildTOC() {
    var toc = document.getElementById("toc");
    var content = document.querySelector(".content-inner");
    if (!toc || !content) return;
    var heads = content.querySelectorAll("h2, h3");
    if (heads.length < 2) { toc.style.display = "none"; return; }
    var title = toc.getAttribute("data-title") || "On this page";
    var html = '<div class="toc-title">' + title + "</div>";
    var ids = [];
    for (var i = 0; i < heads.length; i++) {
      var h = heads[i];
      if (!h.id) h.id = h.textContent.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "sec-" + i;
      ids.push(h.id);
      var lvl = h.tagName === "H3" ? " lvl-3" : "";
      html += '<a class="toc-link' + lvl + '" href="#' + h.id + '">' + h.textContent + "</a>";
    }
    toc.innerHTML = html;

    var tocLinks = toc.querySelectorAll(".toc-link");
    function spy() {
      var pos = window.scrollY + 120;
      var current = ids[0];
      for (var i = 0; i < heads.length; i++) {
        if (heads[i].offsetTop <= pos) current = ids[i];
      }
      for (var j = 0; j < tocLinks.length; j++) {
        tocLinks[j].classList.toggle("active", tocLinks[j].getAttribute("href") === "#" + current);
      }
    }
    var ticking = false;
    window.addEventListener("scroll", function () {
      if (!ticking) { window.requestAnimationFrame(function () { spy(); ticking = false; }); ticking = true; }
    });
    spy();
  }

  function ready(fn) {
    if (document.readyState !== "loading") fn();
    else document.addEventListener("DOMContentLoaded", fn);
  }
  ready(function () {
    initTheme();
    initDrawer();
    markActiveLink();
    buildTOC();
  });
})();
