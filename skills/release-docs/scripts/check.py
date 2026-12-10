"""Проверка документации после правок.

    check.py [--coverage]

Пишет work/checks.md и work/screenshots.md и печатает итог:
- какие страницы изменены относительно прошлого релиза и есть ли та же правка во втором языке;
- ссылки, якоря, картинки, структура таблиц и разделов RU и EN (только новые проблемы, старые не в счет);
- буква «ё» в добавленных русских строках;
- названия интерфейса на измененных страницах: переименованные в релизе, которых нет в новой версии, неиспользуемые;
- скриншоты в измененных разделах, которые нужно проверить.
"""

from __future__ import annotations

import difflib
import shutil
import sys

import _ws
import page_decisions


def changed_pages(old_root, new_root):
    out = {}
    for p in sorted(new_root.rglob("*.md")):
        rel = p.relative_to(new_root).as_posix()
        q = old_root / rel
        a = q.read_text(encoding="utf-8", errors="replace").splitlines() if q.is_file() else []
        b = p.read_text(encoding="utf-8", errors="replace").splitlines()
        if a != b:
            added = [l for l in difflib.ndiff(a, b) if l.startswith("+ ")]
            removed = [l for l in difflib.ndiff(a, b) if l.startswith("- ")]
            out[rel] = {"added": [l[2:] for l in added], "removed": len(removed), "new": not q.is_file()}
    return out


def main():
    ws = _ws.root()
    ds = _ws.dataset()
    from pipeline import checks as CHK
    from pipeline import docs as DOCS
    from pipeline import product as P
    from pipeline.common import read_text, save_json, save_text
    old = {lang: DOCS.docs_root(ds.slot(P.SLOT_DOCS_OLD), lang) for lang in ds.langs}
    new = {lang: ds.result_dir / f"MD_{lang}" / "docs" for lang in ds.langs}
    ch = {lang: changed_pages(old[lang], new[lang]) for lang in ds.langs}
    L = ["# Проверка документации", "", "## Измененные страницы", ""]
    L += ["| Страница | " + " | ".join(ds.langs) + " |", "| --- | " + " | ".join("---" for _ in ds.langs) + " |"]
    issues = []
    for rel in sorted(set().union(*[set(x) for x in ch.values()])):
        cells = []
        for lang in ds.langs:
            c = ch[lang].get(rel)
            cells.append(f"+{len(c['added'])} -{c['removed']}" + (" (новая)" if c["new"] else "") if c else "нет правок")
        if any(rel not in ch[lang] for lang in ds.langs):
            issues.append(f"{rel}: правка есть не во всех языках")
        L.append(f"| `{rel}` | " + " | ".join(cells) + " |")
    L.append("")
    for rel, c in ch.get("rus", {}).items():
        yo = [l for l in c["added"] if "ё" in l or "Ё" in l]
        if yo:
            issues.append(f"{rel}: буква «ё» в добавленных строках: {len(yo)}")
    res = CHK.run_checks(ds)
    for key, title, _ in CHK.CHECKS:
        for it in res[key]["items"]:
            if it.get("new"):
                issues.append(f"{title}: " + ", ".join(f"{k}: {v}" for k, v in it.items() if k != "new"))
    L += ["## Замечания", ""] + ([f"- {x}" for x in issues] or ["Нет."]) + [""]
    coverage = []
    if "--coverage" in sys.argv:
        report = page_decisions.coverage(ws, new, ch)
        coverage = report["issues"]
        for name in ("log.md", "report.md"):
            if not (read_text(ws / "work" / name) or "").strip():
                coverage.append(f"нет work/{name}")
        for lang, root in new.items():
            release_notes = root / P.RELEASE_NOTES_DIR / ds.versions["release_notes_file"]
            if not (read_text(release_notes) or "").strip():
                coverage.append(f"{lang}: нет файла release notes {release_notes.name}")
        save_json(ws / "work" / "coverage.json", report)
        L += ["## Решения по связанным страницам", ""] + ([f"- {x}" for x in coverage] or [
            "По всем задачам прогона есть решения. Проверяющий сверяет полноту списка страниц и основания."
        ]) + [""]
    pages = set().union(*[set(x) for x in ch.values()]) - {p for p in set().union(*[set(x) for x in ch.values()]) if "release-notes" in p}
    names = CHK.name_findings(ds, pages)
    L += ["## Названия интерфейса на измененных страницах", "",
          "Проверь каждое: название могло смениться в релизе или устареть раньше. Исправь по подписям новой версии.", ""]
    L += [f"- [{x['lang']}] `{x['file']}`:{x['line']}: «{x['target']}»: {x['why']}" for x in names] or ["Нет."]
    L.append("")
    shots = CHK.screenshots_to_review(ds, None)
    save_text(ds.result_dir / "screenshots.md", CHK.render_screenshots(ds, shots))
    shutil.copy2(ds.result_dir / "screenshots.md", ws / "work" / "screenshots.md")
    L += [f"Скриншотов к проверке: {len(shots)}, список: work/screenshots.md", ""]
    save_text(ws / "work" / "checks.md", "\n".join(L))
    print("\n".join(L))
    if coverage:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
