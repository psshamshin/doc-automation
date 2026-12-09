"""Механический индекс документации для карты: страницы, заголовки, якоря, картинки, подключаемые файлы, ссылки между
страницами, термины глоссария. Печатает Markdown.

    docindex.py > work/doc-index.md
"""

from __future__ import annotations

import posixpath
import re
import sys

import _ws

HEAD_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
IMG_RE = re.compile(r"!\[[^\]]*\]\(([^)\s]+)")
LINK_RE = re.compile(r"(?<!!)\[[^\]]*\]\((?!https?:|mailto:|#)([^)\s#]+)")
INCLUDE_RE = re.compile(r"""\{%\s*include\s+['"]([^'"]+)['"]""")


def page_info(text: str):
    heads, anchors = [], []
    for line in text.splitlines():
        m = HEAD_RE.match(line)
        if m:
            heads.append((len(m.group(1)), m.group(2)))
            anchors += re.findall(r"\{#([\w-]+)\}", line)
    return heads, anchors, IMG_RE.findall(text), LINK_RE.findall(text), INCLUDE_RE.findall(text)


def glossary(text: str):
    out = []
    for line in text.splitlines():
        cells = [c.strip(" *") for c in line.strip().strip("|").split("|")]
        if line.lstrip().startswith("|") and len(cells) >= 2 and cells[0] and not set(cells[0]) <= set("-:= +"):
            out.append(cells[0])
    return out[1:] if out else out


def main():
    ds = _ws.dataset()
    L = ["# Индекс документации", "", f"Продукт: {ds.profile['title']}. Руководства: {', '.join(ds.profile['guide_dirs'])}.", ""]
    roots = {lang: ds.result_dir / f"MD_{lang}" / "docs" for lang in ds.langs}
    ru, en = roots.get("rus"), roots.get("eng")
    base = en if en and en.is_dir() else ru
    nav = base / ".pages"
    if nav.is_file():
        L += ["## Навигация верхнего уровня", "", "```", nav.read_text(encoding="utf-8").strip(), "```", ""]
    dirs = sorted({p.relative_to(base).parts[0] for p in base.rglob("*.md") if len(p.relative_to(base).parts) > 1})
    terms = {}
    for d in [""] + dirs:
        pages = sorted(base.glob("*.md")) if d == "" else sorted((base / d).rglob("*.md"))
        if d == "release-notes":
            L += ["## release-notes", "", "Файлы: " + ", ".join(p.name for p in pages), ""]
            continue
        L += [f"## {d or 'корень'}", ""]
        if d and (base / d / ".pages").is_file():
            L += ["Порядок: " + " ".join((base / d / ".pages").read_text(encoding="utf-8").split()), ""]
        for p in pages:
            rel = p.relative_to(base).as_posix()
            text = p.read_text(encoding="utf-8", errors="replace")
            heads, anchors, imgs, links, incs = page_info(text)
            other = {}
            for lang, r in roots.items():
                q = r / rel
                if q.is_file() and r != base:
                    h = next((t for lv, t in page_info(q.read_text(encoding="utf-8", errors="replace"))[0] if lv == 1), "")
                    other[lang] = h
            title = next((t for lv, t in heads if lv == 1), "")
            L.append(f"### {rel}")
            L.append(f"- Заголовок: {title}" + "".join(f"; {lang}: {t}" for lang, t in other.items()))
            sub = [("  " * (lv - 2)) + t for lv, t in heads if 2 <= lv <= 3]
            if sub:
                L.append("- Разделы: " + " / ".join(s.strip() for s in sub[:25]) + (" / ..." if len(sub) > 25 else ""))
            if anchors:
                L.append("- Якоря: " + ", ".join(anchors[:30]))
            if imgs:
                L.append(f"- Картинок: {len(imgs)}")
            if incs:
                L.append("- Подключает: " + ", ".join(incs))
            targets = sorted({posixpath.normpath(posixpath.join(posixpath.dirname(rel), x)) for x in links if x.endswith(".md") or "/" in x})
            if targets:
                L.append("- Ссылается на: " + ", ".join(targets[:20]))
            if "lossar" in rel:
                terms[rel] = glossary(text)
            L.append("")
    for rel, ts in terms.items():
        L += [f"## Термины глоссария: {rel}", "", ", ".join(ts), ""]
    print("\n".join(L))


if __name__ == "__main__":
    main()
