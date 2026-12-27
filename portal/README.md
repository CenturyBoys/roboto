# Potter ⚡ — Documentation Portal

A **static, bilingual (pt-BR / en)** documentation portal for the `roboto`/Potter harness, built by
reverse-engineering the repository at commit `7589073`. It is designed for **GitHub Pages** and has **no
backend**.

This portal is **additive**: it lives under `portal/` and does **not** touch the existing MkDocs site
(`docs/` + `mkdocs.yml` + `.github/workflows/docs.yml`).

## What's here

```
portal/
├── index.html              # language redirect (pt/en) — Pages entry point
├── pt/  en/                # generated HTML pages (one per topic, per language)
├── _content/{pt,en}/       # hand-authored content fragments (source of the pages)
├── assets/css  assets/js   # design system + behavior (theme, nav, TOC, search, diagrams, AEM)
├── assets/diagrams/source  # versioned Mermaid (.mmd) sources
├── data/                   # evidence-map.json (AEM) + schema + search indexes + diagrams.json
├── build.py                # static generator: fragments → full HTML
├── diagrams.py             # diagram library → .mmd sources + embedded figures
├── aem_data.py             # Architecture Evidence Map data source → data/evidence-map.json
└── validate.py             # integrity checks (ids, files, tests, refs, secrets)
```

## Build (local)

Requires only Python 3 (no third-party packages for the build).

```bash
cd portal
python3 aem_data.py     # regenerate data/evidence-map.json
python3 diagrams.py     # regenerate .mmd sources + data/diagrams.json
python3 build.py        # regenerate pt/*.html and en/*.html + search indexes
python3 validate.py     # verify the Evidence Map and portal integrity
```

Preview locally with any static server, e.g.:

```bash
cd portal && python3 -m http.server 8000   # open http://localhost:8000/
```

The generated HTML is committed so GitHub Pages can serve it directly without a build step.

## Publish to GitHub Pages

All internal links are **relative**, so the portal works under a project-pages prefix
(`https://<owner>.github.io/<repo>/…`) without changes.

> ⚠ **One Pages site per repository.** The repo already deploys the **MkDocs** site to the `gh-pages`
> branch via `.github/workflows/docs.yml`. Publishing this portal to the same Pages environment is a
> **choice the maintainer must make** — the two would otherwise compete. For that reason the portal
> workflow (`.github/workflows/portal.yml`) is **manual** (`workflow_dispatch`) and does not run on push.

To publish the portal:

1. In **Settings → Pages**, set the source to **GitHub Actions**.
2. Run the **"portal (GitHub Pages)"** workflow manually (Actions tab → Run workflow).

(Leaving Pages on the `gh-pages` branch keeps the MkDocs site live and the portal unpublished — nothing
breaks either way.)

## External dependencies (CDN, pinned)

| Dependency | Version | Source | If unavailable |
|---|---|---|---|
| Mermaid | 10.9.1 | jsDelivr | Diagram `.mmd` source is shown as text; pages stay readable |
| Google Fonts (Inter, JetBrains Mono) | — | fonts.googleapis.com | Falls back to the system font stack |

No other runtime dependencies. All CSS/JS is local and framework-free.

## License

The upstream repository **declares no license** (no `LICENSE` file; no license field in `pyproject.toml`).
Therefore no license is asserted for this documentation — see `pt/limitations.html` / `en/limitations.html`.
No rights holder was invented.
