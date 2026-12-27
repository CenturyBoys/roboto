# Contributing to the Potter documentation portal

This portal documents **proven behavior** of the `roboto` harness. Keep it faithful: document only what the
code supports, and keep the maturity (`IMPLEMENTED`/`CONFIGURABLE`/`PLANNED`/`PROPOSAL`) separate from the
evidence confidence (`CONFIRMED`/`PARTIAL`/`UNVERIFIED`).

## Golden rules

1. **Investigate before documenting.** Trace from real entry points; don't infer behavior from names.
2. **No invented line numbers, symbols or URLs.** Cite real files and symbols; source links pin to a commit.
3. **Don't modify the product.** This portal only touches `portal/` (and, optionally, `.github/workflows/portal.yml`).
4. **Never expose secret values.** Document variable *names* and mechanisms only. `validate.py` scans for leaks.
5. **Every important claim gets an Evidence Map record** and an `{{AEM:ID}}` chip on the page.

## Editing content

Pages are generated from fragments in `_content/{pt,en}/<slug>.html`. Edit the fragment, not the generated
`pt/<slug>.html`. Fragments are plain HTML and may use two placeholders:

- `{{AEM:ARCH-001}}` → an evidence chip linking to that record in the Evidence Map.
- `{{DIAG:DIAG-CONTAINER}}` → embeds the diagram (title, question, legend, toolbar, AEM chips).

Keep pt and en **equivalent in content**. English should read as natural technical prose (not machine
translation).

Then rebuild:

```bash
python3 build.py && python3 validate.py
```

## Adding an Evidence Map record

Edit `aem_data.py` and add a `rec(...)` call. Give it the next free ID in its category
(`ARCH/FLOW/AGENT/TOOL/SEC/DATA/INT/CFG/TEST/ADR`-NNN). Required: `id`, `name`, `description`, `status`,
`confidence`. Fill `files`, `symbols`, `config`, `tests`, `diagrams`, `pages`, `depends_on`, `related`,
`notes` as applicable. Never reuse an ID. Then:

```bash
python3 aem_data.py && python3 validate.py
```

`validate.py` enforces: unique/well-formed IDs, valid status/confidence, **referenced files and tests exist**,
references resolve, and no secret-shaped values. The schema is `data/evidence-map.schema.json`.

## Adding a diagram

Add a `D(...)` entry in `diagrams.py` (bilingual title/question/legend, Mermaid `code`, related AEM `refs`).
Follow the repo convention (`docs/convencao-diagramas.md`): short edge labels, detail in the legend, ≤ ~8 nodes.
Reference it from a page with `{{DIAG:ID}}`. Then:

```bash
python3 diagrams.py && python3 build.py
```

## Full regeneration + checks

```bash
python3 aem_data.py && python3 diagrams.py && python3 build.py && python3 validate.py && python3 check_links.py
```
