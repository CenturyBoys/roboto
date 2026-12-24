#!/usr/bin/env python3
"""Potter documentation portal — static site generator.

Build-time tool ONLY (it is documentation tooling, not part of the roboto
harness). It wraps the hand-authored content fragments in `portal/_content/<lang>/`
with the shared bilingual shell (header + sidebar + footer) and emits static
HTML into `portal/<lang>/`, plus the per-language search index. The output is
pure static HTML/CSS/JS suitable for GitHub Pages — no backend.

Usage:  python portal/build.py
"""
from __future__ import annotations

import html
import json
import re
from pathlib import Path

import diagrams as diag

ROOT = Path(__file__).resolve().parent
CONTENT = ROOT / "_content"

_AEM_RE = re.compile(r"\{\{AEM:([A-Z]+-\d{3})\}\}")
_DIAG_RE = re.compile(r"\{\{DIAG:([A-Z0-9-]+)\}\}")


def expand_placeholders(body: str, lang: str) -> str:
    """Expand {{AEM:ID}} → evidence chip link, {{DIAG:ID}} → embedded figure."""
    body = _AEM_RE.sub(
        lambda m: '<a class="id-chip" href="evidence-map.html#%s">%s</a>' % (m.group(1), m.group(1)),
        body)
    body = _DIAG_RE.sub(lambda m: diag.figure_html(m.group(1), lang), body)
    return body

REPO = "CenturyBoys/roboto"
COMMIT = "7589073"  # commit analysed (2026-12-23)

# ---- Navigation model (shared; titles per language) -------------------------
# Each page: slug, {pt,en} title. Sections group them in the sidebar.
NAV = [
    ("start", {"pt": "Início", "en": "Start"}, [
        ("index", {"pt": "Visão do portal", "en": "Portal home"}),
        ("overview", {"pt": "Visão geral", "en": "Overview"}),
    ]),
    ("arch", {"pt": "Arquitetura", "en": "Architecture"}, [
        ("architecture", {"pt": "Arquitetura", "en": "Architecture"}),
        ("execution-model", {"pt": "Modelo de execução", "en": "Execution model"}),
        ("persistence-observability", {"pt": "Persistência e observabilidade", "en": "Persistence & observability"}),
        ("diagrams", {"pt": "Catálogo de diagramas", "en": "Diagram catalog"}),
    ]),
    ("secdata", {"pt": "Segurança e dados", "en": "Security & data"}, [
        ("security-isolation", {"pt": "Segurança e isolamento", "en": "Security & isolation"}),
        ("credentials-data", {"pt": "Credenciais e dados", "en": "Credentials & data"}),
    ]),
    ("caps", {"pt": "Capacidades", "en": "Capabilities"}, [
        ("agents", {"pt": "Agentes", "en": "Agents"}),
        ("tools", {"pt": "Ferramentas", "en": "Tools"}),
        ("workflows", {"pt": "Fluxos de trabalho", "en": "Workflows"}),
        ("task-board", {"pt": "Board de tarefas", "en": "Task board"}),
        ("git-integration", {"pt": "Integração com Git", "en": "Git integration"}),
        ("failure-recovery", {"pt": "Falhas e recuperação", "en": "Failure & recovery"}),
    ]),
    ("ops", {"pt": "Operação", "en": "Operations"}, [
        ("configuration", {"pt": "Configuração", "en": "Configuration"}),
    ]),
    ("ref", {"pt": "Referência", "en": "Reference"}, [
        ("evidence-map", {"pt": "Architecture Evidence Map", "en": "Architecture Evidence Map"}),
        ("limitations", {"pt": "Limitações conhecidas", "en": "Known limitations"}),
        ("evolution", {"pt": "Análise e evolução", "en": "Analysis & evolution"}),
        ("glossary", {"pt": "Glossário", "en": "Glossary"}),
    ]),
]

STRINGS = {
    "pt": {
        "lang_html": "pt-BR", "brand": "Potter", "tagline": "Documentação técnica",
        "skip": "Pular para o conteúdo", "theme": "Alternar tema", "menu": "Menu",
        "toc": "Nesta página", "search": "Buscar…", "home": "Início",
        "footer": ("Documentação de engenharia reversa do harness <strong>roboto</strong> (Potter). "
                   "Gerada por análise do repositório em <code>" + COMMIT + "</code>. "
                   "Sem licença declarada no repositório — ver "),
        "footer_lim": "Limitações", "repo": "Repositório", "prev": "Anterior", "next": "Próximo",
        "disclaimer": ("Portal de documentação (estático). Descreve o comportamento comprovado no código; "
                       "cada afirmação é rastreável no Architecture Evidence Map."),
    },
    "en": {
        "lang_html": "en", "brand": "Potter", "tagline": "Technical documentation",
        "skip": "Skip to content", "theme": "Toggle theme", "menu": "Menu",
        "toc": "On this page", "search": "Search…", "home": "Home",
        "footer": ("Reverse-engineering documentation of the <strong>roboto</strong> harness (Potter). "
                   "Produced by analysing the repository at <code>" + COMMIT + "</code>. "
                   "No license declared in the repository — see "),
        "footer_lim": "Limitations", "repo": "Repository", "prev": "Previous", "next": "Next",
        "disclaimer": ("Documentation portal (static). It describes behavior proven in the code; "
                       "every claim is traceable in the Architecture Evidence Map."),
    },
}


def flat_pages(lang: str):
    out = []
    for _sec, _t, pages in NAV:
        for slug, titles in pages:
            out.append((slug, titles[lang]))
    return out


def sidebar_html(lang: str, active: str) -> str:
    parts = []
    for _sec, sectitle, pages in NAV:
        parts.append('<div class="nav-section"><div class="nav-title">%s</div>' % html.escape(sectitle[lang]))
        for slug, titles in pages:
            href = slug + ".html"
            cls = "nav-link active" if slug == active else "nav-link"
            parts.append('<a class="%s" href="%s">%s</a>' % (cls, href, html.escape(titles[lang])))
        parts.append("</div>")
    return "\n".join(parts)


def breadcrumb_html(lang: str, slug: str, title: str) -> str:
    s = STRINGS[lang]
    sec_title = ""
    for _sec, sectitle, pages in NAV:
        if any(p[0] == slug for p in pages):
            sec_title = sectitle[lang]
            break
    crumbs = ['<a href="index.html">%s</a>' % html.escape(s["home"])]
    if sec_title and slug not in ("index",):
        crumbs.append('<span class="sep">/</span><span>%s</span>' % html.escape(sec_title))
    if slug != "index":
        crumbs.append('<span class="sep">/</span><span>%s</span>' % html.escape(title))
    return " ".join(crumbs)


SHELL = """<!DOCTYPE html>
<html lang="{lang_html}" data-base="." data-root="{slug}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} — {brand} ⚡</title>
<meta name="description" content="{desc}">
<link rel="icon" type="image/svg+xml" href="../assets/favicon.svg">
<link rel="stylesheet" href="../assets/css/main.css">
<link rel="stylesheet" href="../assets/css/layout.css">
<link rel="stylesheet" href="../assets/css/components.css">
<link rel="stylesheet" href="../assets/css/diagrams.css">
<link rel="stylesheet" href="../assets/css/responsive.css">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&family=JetBrains+Mono:wght@400;600&display=swap" rel="stylesheet">
</head>
<body>
<a class="skip-link" href="#main">{skip}</a>
<header class="site-header">
  <button id="nav-toggle" class="nav-toggle" aria-label="{menu}" aria-expanded="false">☰</button>
  <a class="brand" href="index.html"><span class="bolt">⚡</span> {brand}</a>
  <div class="header-spacer"></div>
  <div class="header-actions">
    <div class="lang-switch" role="group" aria-label="Language">
      <a href="../pt/{slug}.html" class="{pt_active}" hreflang="pt">PT</a>
      <a href="../en/{slug}.html" class="{en_active}" hreflang="en">EN</a>
    </div>
    <button id="theme-toggle" class="icon-btn" aria-label="{theme}">◐</button>
    <a class="icon-btn" href="https://github.com/{repo}" target="_blank" rel="noopener" aria-label="{repo_label}">↗</a>
  </div>
</header>
<div id="sidebar-backdrop" class="sidebar-backdrop"></div>
<div class="layout">
  <nav id="sidebar" class="sidebar" aria-label="{brand}">
    <div class="nav-search">
      <input id="nav-search-input" type="search" placeholder="{search}" aria-label="{search}" autocomplete="off">
      <div id="nav-search-results" class="search-results" style="display:none"></div>
    </div>
    {sidebar}
  </nav>
  <main id="main" class="content">
    <div class="content-inner">
      <nav class="breadcrumbs" aria-label="breadcrumb">{breadcrumb}</nav>
      {body}
      <nav class="page-nav">{pagenav}</nav>
    </div>
  </main>
  <aside id="toc" class="toc" data-title="{toc}" aria-label="{toc}"></aside>
</div>
<footer class="site-footer">
  <div class="foot-grid">
    <div>{footer}<a href="limitations.html">{footer_lim}</a>.</div>
    <div><a href="https://github.com/{repo}" target="_blank" rel="noopener">{repo_label} ↗</a></div>
  </div>
</footer>
<script src="../assets/js/main.js"></script>
<script src="../assets/js/search.js"></script>
{extra_scripts}
</body>
</html>
"""


def page_nav_html(lang: str, slug: str) -> str:
    s = STRINGS[lang]
    pages = flat_pages(lang)
    idx = next((i for i, p in enumerate(pages) if p[0] == slug), None)
    if idx is None:
        return ""
    out = []
    if idx > 0:
        ps, pt = pages[idx - 1]
        out.append('<a class="prev" href="%s.html"><span class="dir">%s</span><span class="ttl">%s</span></a>'
                   % (ps, html.escape(s["prev"]), html.escape(pt)))
    else:
        out.append("<span></span>")
    if idx < len(pages) - 1:
        ns, nt = pages[idx + 1]
        out.append('<a class="next" href="%s.html"><span class="dir">%s</span><span class="ttl">%s</span></a>'
                   % (ns, html.escape(s["next"]), html.escape(nt)))
    return "".join(out)


def strip_tags(s: str) -> str:
    return re.sub(r"<[^>]+>", " ", s)


def extract_desc(body: str) -> str:
    m = re.search(r"<p[^>]*>(.*?)</p>", body, re.S)
    txt = strip_tags(m.group(1)) if m else ""
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt[:155]


def build_lang(lang: str) -> list:
    s = STRINGS[lang]
    outdir = ROOT / lang
    outdir.mkdir(exist_ok=True)
    pages = flat_pages(lang)
    titles = dict(pages)
    index_entries = []
    for slug, title in pages:
        frag_path = CONTENT / lang / (slug + ".html")
        if not frag_path.exists():
            body = '<h1>%s</h1><p><em>(conteúdo pendente / content pending)</em></p>' % html.escape(title)
        else:
            body = frag_path.read_text(encoding="utf-8")
        body = expand_placeholders(body, lang)
        needs_diagrams = 'class="mermaid"' in body or "figure" in body
        needs_aem = slug == "evidence-map"
        extra = []
        if needs_diagrams:
            extra.append('<script src="https://cdn.jsdelivr.net/npm/mermaid@10.9.1/dist/mermaid.min.js"></script>')
            extra.append('<script src="../assets/js/diagrams.js"></script>')
        if needs_aem:
            extra.append('<script src="../assets/js/evidence-map.js"></script>')
        page = SHELL.format(
            lang_html=s["lang_html"], slug=slug, title=html.escape(title), brand=s["brand"],
            desc=html.escape(extract_desc(body) or s["disclaimer"]),
            skip=s["skip"], menu=s["menu"], theme=s["theme"], search=html.escape(s["search"]),
            repo=REPO, repo_label=s["repo"],
            pt_active="active" if lang == "pt" else "", en_active="active" if lang == "en" else "",
            sidebar=sidebar_html(lang, slug), breadcrumb=breadcrumb_html(lang, slug, title),
            body=body, pagenav=page_nav_html(lang, slug), toc=html.escape(s["toc"]),
            footer=s["footer"], footer_lim=s["footer_lim"],
            extra_scripts="\n".join(extra),
        )
        (outdir / (slug + ".html")).write_text(page, encoding="utf-8")
        index_entries.append({
            "title": title, "url": slug + ".html",
            "summary": extract_desc(body),
            "keywords": slug.replace("-", " "),
        })
    (ROOT / "data" / ("search-index-%s.json" % lang)).write_text(
        json.dumps(index_entries, ensure_ascii=False, indent=0), encoding="utf-8")
    return index_entries


def build_root_redirect():
    redirect = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<title>Potter ⚡ — Documentation</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" type="image/svg+xml" href="assets/favicon.svg">
<link rel="stylesheet" href="assets/css/main.css">
<script>
(function () {
  try {
    var pref = localStorage.getItem("potter-lang");
    if (!pref) pref = (navigator.language || "pt").toLowerCase().indexOf("en") === 0 ? "en" : "pt";
    location.replace(pref + "/index.html");
  } catch (e) { location.replace("pt/index.html"); }
})();
</script>
</head>
<body style="font-family:Inter,sans-serif;text-align:center;padding:4rem">
<p style="font-size:3rem;color:#ffd21e">⚡</p>
<h1>Potter — Documentation</h1>
<p>Choose a language / Escolha um idioma:</p>
<p><a href="pt/index.html">Português</a> · <a href="en/index.html">English</a></p>
</body>
</html>
"""
    (ROOT / "index.html").write_text(redirect, encoding="utf-8")


def main():
    (ROOT / "data").mkdir(exist_ok=True)
    for lang in ("pt", "en"):
        entries = build_lang(lang)
        print("built %s: %d pages" % (lang, len(entries)))
    build_root_redirect()
    print("root redirect written")


if __name__ == "__main__":
    main()
