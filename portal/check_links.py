#!/usr/bin/env python3
"""Portal integrity checker (plan Phase 8): internal links, i18n parity, a11y basics, secrets.

Checks the generated HTML under portal/{pt,en} and portal/index.html:
  - every relative href/src resolves to an existing file (ignoring #anchors and http(s)/mailto)
  - each page has <html lang>, a <title>, a skip link and the language-switch counterpart
  - no secret-shaped values leaked into the output
  - referenced local assets (css/js/.mmd/json) exist

Read-only. Exit 0 = clean, 1 = problems.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

PORTAL = Path(__file__).resolve().parent
HREF_RE = re.compile(r'(?:href|src)="([^"]+)"')
LANG_RE = re.compile(r'<html[^>]*\blang="([^"]+)"')
TITLE_RE = re.compile(r"<title>.*?</title>", re.S)
SECRET_RE = re.compile(r"(sk-ant-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)")


def is_external(url: str) -> bool:
    return url.startswith(("http://", "https://", "mailto:", "data:", "#", "//"))


def main() -> int:
    errors, checked_links = [], 0
    pages = sorted(PORTAL.glob("pt/*.html")) + sorted(PORTAL.glob("en/*.html")) + [PORTAL / "index.html"]
    for page in pages:
        html = page.read_text(encoding="utf-8")
        rel = page.relative_to(PORTAL)

        if page.name != "index.html" or page.parent != PORTAL:
            if not LANG_RE.search(html):
                errors.append(f"{rel}: missing <html lang>")
            if not TITLE_RE.search(html):
                errors.append(f"{rel}: missing <title>")
            if "skip-link" not in html:
                errors.append(f"{rel}: missing skip link")
            # language counterpart
            if page.parent.name in ("pt", "en"):
                other = "en" if page.parent.name == "pt" else "pt"
                if not (PORTAL / other / page.name).exists():
                    errors.append(f"{rel}: no {other}/ counterpart")

        if SECRET_RE.search(html):
            errors.append(f"{rel}: SECRET-SHAPED VALUE in output")

        for url in HREF_RE.findall(html):
            if is_external(url):
                continue
            target = url.split("#", 1)[0].split("?", 1)[0]
            if not target:
                continue
            resolved = (page.parent / target).resolve()
            checked_links += 1
            if not resolved.exists():
                errors.append(f"{rel}: broken link -> {url}")

    total = len(pages)
    print(f"pages checked: {total} | internal links checked: {checked_links}")
    if errors:
        print(f"\n✗ {len(errors)} problem(s):")
        for e in errors:
            print("  -", e)
        return 1
    print("\n✓ portal integrity OK (links resolve, i18n parity, a11y basics, no secrets)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
