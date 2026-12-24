#!/usr/bin/env python3
"""Validate the Architecture Evidence Map and portal integrity (§6.7, §8).

Checks, against the real repository:
  - unique, well-formed IDs; valid category prefixes; valid status/confidence
  - referenced source files/dirs exist in the repo
  - referenced test files exist
  - depends_on / related point to existing records
  - page hrefs resolve to generated pages (if portal was built)
  - diagram ids referenced by records exist as .mmd sources
  - no obvious secret-looking values leaked into the data

Exit code 0 = all green; 1 = problems found. Read-only.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

PORTAL = Path(__file__).resolve().parent
REPO = PORTAL.parent

CATS = {"ARCH", "FLOW", "AGENT", "TOOL", "SEC", "DATA", "INT", "CFG", "TEST", "ADR"}
STATUS = {"IMPLEMENTED", "CONFIGURABLE", "PLANNED", "PROPOSAL"}
CONF = {"CONFIRMED", "PARTIAL", "UNVERIFIED"}
ID_RE = re.compile(r"^(ARCH|FLOW|AGENT|TOOL|SEC|DATA|INT|CFG|TEST|ADR)-\d{3}$")
# crude secret sniffers (value shapes we must never embed)
SECRET_RE = re.compile(r"(sk-ant-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{10,})")


def main() -> int:
    errors, warnings = [], []
    data = json.loads((PORTAL / "data" / "evidence-map.json").read_text(encoding="utf-8"))
    records = data["records"]
    ids = set()

    # diagram sources present
    diag_dir = PORTAL / "assets" / "diagrams" / "source"
    diag_ids = set()
    if diag_dir.exists():
        for f in diag_dir.glob("*.mmd"):
            diag_ids.add(f.stem)

    for rec in records:
        rid = rec.get("id", "")
        if not ID_RE.match(rid):
            errors.append(f"malformed id: {rid!r}")
        if rid in ids:
            errors.append(f"duplicate id: {rid}")
        ids.add(rid)
        if rec.get("status") not in STATUS:
            errors.append(f"{rid}: bad status {rec.get('status')!r}")
        if rec.get("confidence") not in CONF:
            errors.append(f"{rid}: bad confidence {rec.get('confidence')!r}")
        cited_text = []
        for f in rec.get("files", []):
            p = REPO / f
            if not p.exists():
                errors.append(f"{rid}: missing file {f}")
                continue
            if p.is_file():
                try:
                    cited_text.append(p.read_text(encoding="utf-8", errors="ignore"))
                except OSError:
                    pass
            elif p.is_dir():
                # a directory citation (e.g. web/ui/) vouches for symbols within it
                for sub in p.rglob("*"):
                    if sub.is_file() and sub.suffix in {".py", ".ts", ".tsx", ".sql", ".sh", ".json", ".md", ".mmd"} and "node_modules" not in str(sub):
                        try:
                            cited_text.append(sub.read_text(encoding="utf-8", errors="ignore"))
                        except OSError:
                            pass
        blob_text = "\n".join(cited_text)
        for sym in rec.get("symbols", []):
            # F1 (per review): the cited symbol must actually appear in a cited file.
            if blob_text and sym not in blob_text:
                errors.append(f"{rid}: symbol {sym!r} not found in any cited file")
        for t in rec.get("tests", []):
            if not (REPO / t).exists():
                errors.append(f"{rid}: missing test {t}")
        for d in rec.get("diagrams", []):
            if diag_ids and d not in diag_ids:
                warnings.append(f"{rid}: diagram {d} has no .mmd source yet")
        blob = json.dumps(rec, ensure_ascii=False)
        m = SECRET_RE.search(blob)
        if m:
            errors.append(f"{rid}: possible secret-shaped value: {m.group(0)[:12]}…")

    # referential integrity
    for rec in records:
        for ref in rec.get("depends_on", []) + rec.get("related", []):
            if ref not in ids:
                errors.append(f"{rec['id']}: dangling reference {ref}")

    # page hrefs (only if built)
    for lang in ("pt", "en"):
        langdir = PORTAL / lang
        if not langdir.exists():
            continue
        for rec in records:
            for pg in rec.get("pages", []):
                href = pg.get("href", "")
                if href and not (langdir / href).exists():
                    warnings.append(f"{rec['id']}: page {href} not built in {lang}/")

    print(f"records: {len(records)} | unique ids: {len(ids)}")
    cats = {}
    for rid in ids:
        cats[rid.split('-')[0]] = cats.get(rid.split('-')[0], 0) + 1
    print("by category:", ", ".join(f"{k}={v}" for k, v in sorted(cats.items())))
    if warnings:
        print(f"\n⚠ {len(warnings)} warning(s):")
        for w in warnings:
            print("  -", w)
    if errors:
        print(f"\n✗ {len(errors)} error(s):")
        for e in errors:
            print("  -", e)
        return 1
    print("\n✓ evidence map valid (ids unique, files/tests exist, refs resolve)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
