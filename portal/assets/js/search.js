/* ==========================================================================
   Potter Portal — search.js
   Lightweight client-side search over data/search-index-<lang>.json
   (title + summary + keywords per page). Opens a results overlay from the
   sidebar search box. No dependencies; works offline once the index is cached.
   ========================================================================== */
(function () {
  "use strict";
  var lang = (document.documentElement.getAttribute("lang") || "pt").indexOf("en") === 0 ? "en" : "pt";
  var base = document.documentElement.getAttribute("data-base") || ".";
  var index = null;

  function load() {
    if (index) return Promise.resolve(index);
    return fetch(base + "/../data/search-index-" + lang + ".json")
      .then(function (r) { return r.ok ? r.json() : []; })
      .then(function (data) { index = data || []; return index; })
      .catch(function () { index = []; return index; });
  }

  function norm(s) { return (s || "").toLowerCase().normalize("NFD").replace(/[̀-ͯ]/g, ""); }

  function run(q, box) {
    var terms = norm(q).split(/\s+/).filter(Boolean);
    if (!terms.length) { box.innerHTML = ""; box.style.display = "none"; return; }
    var hits = [];
    for (var i = 0; i < index.length; i++) {
      var hay = norm(index[i].title + " " + (index[i].summary || "") + " " + (index[i].keywords || ""));
      var score = 0, ok = true;
      for (var t = 0; t < terms.length; t++) {
        var at = hay.indexOf(terms[t]);
        if (at < 0) { ok = false; break; }
        score += at === 0 ? 3 : 1;
        if (norm(index[i].title).indexOf(terms[t]) >= 0) score += 5;
      }
      if (ok) hits.push({ it: index[i], score: score });
    }
    hits.sort(function (a, b) { return b.score - a.score; });
    hits = hits.slice(0, 12);
    if (!hits.length) {
      box.innerHTML = '<div class="search-empty">' + (lang === "en" ? "No results" : "Sem resultados") + "</div>";
    } else {
      box.innerHTML = hits.map(function (h) {
        return '<a class="search-hit" href="' + h.it.url + '"><span class="sh-title">' + h.it.title + "</span>" +
          (h.it.summary ? '<span class="sh-sum">' + h.it.summary + "</span>" : "") + "</a>";
      }).join("");
    }
    box.style.display = "block";
  }

  function ready(fn) { if (document.readyState !== "loading") fn(); else document.addEventListener("DOMContentLoaded", fn); }
  ready(function () {
    var input = document.getElementById("nav-search-input");
    var box = document.getElementById("nav-search-results");
    if (!input || !box) return;
    var timer;
    input.addEventListener("input", function () {
      clearTimeout(timer);
      var q = input.value;
      timer = setTimeout(function () { load().then(function () { run(q, box); }); }, 120);
    });
    input.addEventListener("focus", function () { load(); });
    document.addEventListener("click", function (e) {
      if (!box.contains(e.target) && e.target !== input) box.style.display = "none";
    });
  });
})();
