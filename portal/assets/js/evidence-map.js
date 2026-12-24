/* ==========================================================================
   Potter Portal — evidence-map.js
   The Architecture Evidence Map (AEM) application: loads data/evidence-map.json,
   renders a filterable/searchable catalog, a detail drawer per record, and a
   navigable dependency graph. Language-aware (reads <html lang>). The data file
   is the single source; this script is pure presentation (§6.7).
   ========================================================================== */
(function () {
  "use strict";
  var lang = (document.documentElement.getAttribute("lang") || "pt").indexOf("en") === 0 ? "en" : "pt";
  var base = document.documentElement.getAttribute("data-base") || ".";

  var T = {
    pt: {
      search: "Buscar por ID, nome ou descrição…", all: "Todos", count: function (n, t) { return n + " de " + t + " registros"; },
      category: "Categoria", status: "Status", confidence: "Confiança", impl: "Implementação", symbols: "Símbolos",
      config: "Configuração", tests: "Testes", diagrams: "Diagramas", pages: "Páginas", deps: "Dependências",
      rels: "Relações", notes: "Observações / limitações", verified: "Verificado em", files: "Arquivos", none: "—",
      close: "Fechar", graph: "Grafo de dependências", openRec: "Abrir registro", noev: "Lacuna de evidência"
    },
    en: {
      search: "Search by ID, name or description…", all: "All", count: function (n, t) { return n + " of " + t + " records"; },
      category: "Category", status: "Status", confidence: "Confidence", impl: "Implementation", symbols: "Symbols",
      config: "Configuration", tests: "Tests", diagrams: "Diagrams", pages: "Pages", deps: "Dependencies",
      rels: "Relationships", notes: "Notes / limitations", verified: "Verified on", files: "Files", none: "—",
      close: "Close", graph: "Dependency graph", openRec: "Open record", noev: "Evidence gap"
    }
  }[lang];

  var CATS = {
    ARCH: { pt: "Componente", en: "Component" }, FLOW: { pt: "Workflow", en: "Workflow" },
    AGENT: { pt: "Agente", en: "Agent" }, TOOL: { pt: "Ferramenta", en: "Tool" },
    SEC: { pt: "Segurança", en: "Security" }, DATA: { pt: "Dados", en: "Data" },
    INT: { pt: "Integração", en: "Integration" }, CFG: { pt: "Configuração", en: "Configuration" },
    TEST: { pt: "Teste", en: "Test" }, ADR: { pt: "Decisão", en: "Decision" }
  };
  function catLabel(id) { var p = id.split("-")[0]; return (CATS[p] && CATS[p][lang]) || p; }

  var state = { data: null, byId: {}, q: "", cat: "", status: "", conf: "" };

  function el(tag, cls, html) { var e = document.createElement(tag); if (cls) e.className = cls; if (html != null) e.innerHTML = html; return e; }
  function esc(s) { return (s || "").replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); }

  function statusBadge(s) { var k = (s || "").toLowerCase(); return '<span class="badge st-' + k + '">' + esc(s) + "</span>"; }
  function confBadge(c) { var k = (c || "").toLowerCase(); return '<span class="badge cf cf-' + k + '">' + esc(c) + "</span>"; }

  function fileLink(f) {
    var repo = state.data.meta.repo, sha = state.data.meta.commit;
    var url = "https://github.com/" + repo + "/blob/" + sha + "/" + f;
    return '<a href="' + url + '" target="_blank" rel="noopener"><code>' + esc(f) + "</code></a>";
  }

  function matches(rec) {
    if (state.cat && rec.id.split("-")[0] !== state.cat) return false;
    if (state.status && rec.status !== state.status) return false;
    if (state.conf && rec.confidence !== state.conf) return false;
    if (state.q) {
      var q = state.q.toLowerCase();
      var hay = (rec.id + " " + rec.name + " " + (rec.description || "") + " " + (rec.symbols || []).join(" ")).toLowerCase();
      if (hay.indexOf(q) < 0) return false;
    }
    return true;
  }

  function renderList() {
    var list = document.getElementById("aem-list");
    var countEl = document.getElementById("aem-count");
    if (!list) return;
    var recs = state.data.records.filter(matches);
    countEl.textContent = T.count(recs.length, state.data.records.length);
    list.innerHTML = "";
    recs.forEach(function (rec) {
      var card = el("div", "aem-card");
      card.setAttribute("tabindex", "0");
      card.setAttribute("role", "button");
      card.innerHTML =
        '<div class="aem-head"><span class="id-chip">' + esc(rec.id) + '</span>' +
        '<span class="aem-name">' + esc(rec.name) + "</span></div>" +
        '<div class="aem-desc">' + esc(rec.description || "") + "</div>" +
        '<div class="aem-meta">' + statusBadge(rec.status) + confBadge(rec.confidence) +
        '<span class="pill">' + catLabel(rec.id) + "</span></div>";
      card.addEventListener("click", function () { openDrawer(rec.id); });
      card.addEventListener("keydown", function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openDrawer(rec.id); } });
      list.appendChild(card);
    });
  }

  function listBlock(label, items, render) {
    if (!items || !items.length) return "<dt>" + label + "</dt><dd>" + T.none + "</dd>";
    return "<dt>" + label + "</dt><dd><ul>" + items.map(function (x) { return "<li>" + render(x) + "</li>"; }).join("") + "</ul></dd>";
  }

  function openDrawer(id) {
    var rec = state.byId[id]; if (!rec) return;
    var drawer = document.getElementById("aem-drawer");
    var backdrop = document.getElementById("drawer-backdrop");
    var html =
      '<button class="icon-btn drawer-close" aria-label="' + T.close + '">✕</button>' +
      '<div class="aem-head" style="margin-bottom:.4rem"><span class="id-chip">' + esc(rec.id) + "</span>" +
      statusBadge(rec.status) + confBadge(rec.confidence) + "</div>" +
      "<h3>" + esc(rec.name) + "</h3>" +
      "<p>" + esc(rec.description || "") + "</p>" +
      "<dl>" +
      "<dt>" + T.category + "</dt><dd>" + catLabel(rec.id) + "</dd>" +
      listBlock(T.files, rec.files, fileLink) +
      listBlock(T.symbols, rec.symbols, function (s) { return "<code>" + esc(s) + "</code>"; }) +
      listBlock(T.config, rec.config, function (c) { return "<code>" + esc(c) + "</code>"; }) +
      listBlock(T.tests, rec.tests, function (t) { return "<code>" + esc(t) + "</code>"; }) +
      listBlock(T.diagrams, rec.diagrams, function (d) { return esc(d); }) +
      listBlock(T.pages, rec.pages, function (p) { return '<a href="' + base + "/" + esc(p.href) + '">' + esc(p.label) + "</a>"; }) +
      listBlock(T.deps, rec.depends_on, function (d) { return '<span class="rel-link" data-rec="' + esc(d) + '">' + esc(d) + " · " + esc((state.byId[d] || {}).name || "?") + "</span>"; }) +
      listBlock(T.rels, rec.related, function (d) { return '<span class="rel-link" data-rec="' + esc(d) + '">' + esc(d) + " · " + esc((state.byId[d] || {}).name || "?") + "</span>"; }) +
      "<dt>" + T.notes + "</dt><dd>" + (rec.notes ? esc(rec.notes) : T.none) + "</dd>" +
      "<dt>" + T.verified + "</dt><dd>" + esc(rec.verified_on || state.data.meta.verified_on) + "</dd>" +
      "</dl>";
    drawer.innerHTML = html;
    drawer.classList.add("open");
    if (backdrop) backdrop.classList.add("open");
    drawer.querySelector(".drawer-close").addEventListener("click", closeDrawer);
    drawer.querySelectorAll(".rel-link").forEach(function (l) {
      l.addEventListener("click", function () { openDrawer(l.getAttribute("data-rec")); });
    });
    drawer.scrollTop = 0;
    location.hash = id;
  }
  function closeDrawer() {
    var drawer = document.getElementById("aem-drawer");
    var backdrop = document.getElementById("drawer-backdrop");
    drawer.classList.remove("open");
    if (backdrop) backdrop.classList.remove("open");
    if (location.hash) history.replaceState(null, "", location.pathname + location.search);
  }

  /* ---- Filters UI ---- */
  function buildFilters() {
    wirePills("filter-cat", function (v) { state.cat = v; renderList(); });
    wirePills("filter-status", function (v) { state.status = v; renderList(); });
    wirePills("filter-conf", function (v) { state.conf = v; renderList(); });
    var input = document.getElementById("aem-search");
    if (input) { input.placeholder = T.search; input.addEventListener("input", function () { state.q = input.value; renderList(); }); }
  }
  function wirePills(groupId, cb) {
    var group = document.getElementById(groupId); if (!group) return;
    group.addEventListener("click", function (e) {
      var pill = e.target.closest(".pill"); if (!pill) return;
      group.querySelectorAll(".pill").forEach(function (p) { p.setAttribute("aria-pressed", "false"); });
      pill.setAttribute("aria-pressed", "true");
      cb(pill.getAttribute("data-val") || "");
    });
  }

  /* ---- Dependency graph (circular layout, SVG, clickable) ---- */
  function buildGraph() {
    var svg = document.getElementById("aem-graph"); if (!svg) return;
    var recs = state.data.records;
    var edges = [];
    recs.forEach(function (r) { (r.depends_on || []).forEach(function (d) { if (state.byId[d]) edges.push([r.id, d]); }); });
    var W = 760, H = 620, cx = W / 2, cy = H / 2, R = Math.min(W, H) / 2 - 70;
    var n = recs.length, pos = {};
    recs.forEach(function (r, i) {
      var a = (i / n) * Math.PI * 2 - Math.PI / 2;
      pos[r.id] = { x: cx + R * Math.cos(a), y: cy + R * Math.sin(a) };
    });
    var colors = { ARCH: "#58a6ff", FLOW: "#a371f7", AGENT: "#3fb950", TOOL: "#56d4dd", SEC: "#f85149", DATA: "#d29922", INT: "#ff7b72", CFG: "#8b949e", TEST: "#7ee787", ADR: "#ffd21e" };
    var parts = ['<svg viewBox="0 0 ' + W + " " + H + '" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="' + T.graph + '">'];
    parts.push('<defs><marker id="arrow" markerWidth="8" markerHeight="8" refX="7" refY="3" orient="auto"><path d="M0,0 L7,3 L0,6 Z" fill="#8b909c"/></marker></defs>');
    edges.forEach(function (e) {
      var a = pos[e[0]], b = pos[e[1]]; if (!a || !b) return;
      parts.push('<line x1="' + a.x.toFixed(1) + '" y1="' + a.y.toFixed(1) + '" x2="' + b.x.toFixed(1) + '" y2="' + b.y.toFixed(1) + '" stroke="#3a3f4b" stroke-width="1" marker-end="url(#arrow)" opacity="0.55"/>');
    });
    recs.forEach(function (r) {
      var p = pos[r.id], c = colors[r.id.split("-")[0]] || "#8b909c";
      parts.push('<g class="aem-node" data-rec="' + r.id + '" style="cursor:pointer">' +
        '<circle cx="' + p.x.toFixed(1) + '" cy="' + p.y.toFixed(1) + '" r="6" fill="' + c + '"><title>' + esc(r.id + " · " + r.name) + "</title></circle>" +
        '<text x="' + p.x.toFixed(1) + '" y="' + (p.y - 10).toFixed(1) + '" font-size="9" fill="#c8ccd4" text-anchor="middle">' + esc(r.id) + "</text></g>");
    });
    parts.push("</svg>");
    svg.innerHTML = parts.join("");
    svg.querySelectorAll(".aem-node").forEach(function (g) {
      g.addEventListener("click", function () { openDrawer(g.getAttribute("data-rec")); });
    });
  }

  function ready(fn) { if (document.readyState !== "loading") fn(); else document.addEventListener("DOMContentLoaded", fn); }
  ready(function () {
    var mount = document.getElementById("aem-list");
    if (!mount) return; // not the AEM page
    fetch(base + "/../data/evidence-map.json").then(function (r) { return r.json(); }).then(function (data) {
      state.data = data;
      data.records.forEach(function (r) { state.byId[r.id] = r; });
      buildFilters();
      renderList();
      buildGraph();
      if (location.hash && state.byId[location.hash.slice(1)]) openDrawer(location.hash.slice(1));
      var bd = document.getElementById("drawer-backdrop");
      if (bd) bd.addEventListener("click", closeDrawer);
      document.addEventListener("keydown", function (e) { if (e.key === "Escape") closeDrawer(); });
    }).catch(function (e) {
      mount.innerHTML = '<p class="mermaid-error">Falha ao carregar evidence-map.json / Failed to load evidence-map.json</p>';
    });
  });
})();
