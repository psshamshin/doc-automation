"""Собирает файлы release notes на двух языках из work/release-notes.json.

    rn.py

Формат входного файла: references/release-notes.md. Структура файла (заголовок, таблица версий, разделы) берется
из release notes прошлого релиза, файл добавляется в навигацию .pages. Повторный запуск пересобирает файлы.
"""

from __future__ import annotations

import json
import sys

import _ws


def main():
    ws = _ws.root()
    src = ws / "work" / "release-notes.json"
    if not src.is_file():
        sys.exit("нет work/release-notes.json: составьте его по references/release-notes.md")
    data = json.loads(src.read_text(encoding="utf-8"))
    ds = _ws.dataset()
    from pipeline import draft as DRAFT
    from pipeline import product as P
    from pipeline.common import load_json
    units = load_json(ds.data_dir / "05_units.json")["units"]
    index = load_json(ds.data_dir / "06_docs_index.json")
    known = {u["id"] for u in units}
    ru_titles = DRAFT.page_titles(index, "rus")
    general = P.RN_TITLES["rus"]["general"]
    lines, problems = {}, []
    for n, row in enumerate(data.get("lines", []), 1):
        ids = [i for i in row.get("ids", []) if i in known]
        if not ids:
            problems.append(f"строка {n}: нет известных ID задач ({row.get('ids')})")
            continue
        if row.get("category") not in P.RN_CATEGORIES:
            problems.append(f"строка {n}: category должна быть одной из {', '.join(P.RN_CATEGORIES)}")
            continue
        if not row.get("en", "").strip() or not row.get("ru", "").strip():
            problems.append(f"строка {n}: нужны en и ru")
            continue
        title = ru_titles.get(row.get("section", ""), general)
        section = title if title.startswith("Раздел ") else general
        for uid in ids:
            if uid in lines:
                problems.append(f"строка {n}: задача {uid} уже есть в другой строке; объедините строки")
            lines.setdefault(uid, {"ru": row["ru"].strip(), "en": row["en"].strip(), "category": row["category"],
                                   "section": section})
    if problems:
        sys.exit("ошибки в work/release-notes.json:\n  " + "\n  ".join(problems))
    written = DRAFT.write_release_notes(ds, units, {k: "rn" for k in lines}, index, lines)
    for w in written:
        print(f"записано: {w}")


if __name__ == "__main__":
    main()
