"""Задачи релиза.

    tasks.py list              список задач и оценка правилами
    tasks.py show <ID>         досье задачи: Jira, чейнджлог, подписи интерфейса, файлы, вероятные страницы
    tasks.py diff <ID> [--all] полный diff файлов задачи (по умолчанию без тестов и файлов других продуктов)
    tasks.py paths             где лежат источники
"""

from __future__ import annotations

import json
import sys

import _ws


def main(argv):
    if not argv or argv[0] not in ("list", "show", "diff", "paths"):
        sys.exit(__doc__)
    ws = _ws.root()
    if argv[0] == "list":
        print((ws / "work" / "tasks.md").read_text(encoding="utf-8"))
        return
    if argv[0] == "paths":
        ds = _ws.dataset()
        from pipeline import product as P
        for slot, name in ((P.SLOT_CODE_OLD, "код старой версии"), (P.SLOT_CODE_NEW, "код новой версии"),
                           (P.SLOT_DOCS_OLD, "документация прошлого релиза")):
            print(f"{name}: {ds.slot(slot).relative_to(ws)}")
        print(f"приложение продукта в коде: {ds.profile['app_dir']}")
        print("рабочая копия документации: result/MD_eng/docs, result/MD_rus/docs")
        return
    if len(argv) < 2:
        sys.exit(__doc__)
    uid = argv[1]
    if argv[0] == "show":
        f = _ws.task_file(ws, uid)
        if not f.is_file():
            sys.exit(f"задачи {uid} нет в work/tasks/")
        print(f.read_text(encoding="utf-8"))
        return
    units = json.loads((ws / "data" / "05_units.json").read_text(encoding="utf-8"))["units"]
    unit = next((u for u in units if u["id"] == uid), None)
    if unit is None:
        sys.exit(f"задачи {uid} нет в данных сбора")
    every = "--all" in argv
    shown = 0
    for f in unit["files"]:
        if not every and (not f.get("relevant") or f.get("category") == "test"):
            continue
        patch = ws / "data" / "code" / f["patch"] if f.get("patch") else None
        print(f"===== {f['path']} ({f.get('status', '')}, +{f.get('added_lines', 0)} -{f.get('removed_lines', 0)})")
        print(patch.read_text(encoding="utf-8", errors="replace") if patch and patch.is_file() else "(diff не сохранен: двоичный файл)")
        shown += 1
    if not shown:
        print("файлов продукта в задаче нет; все файлы: tasks.py diff " + uid + " --all")


if __name__ == "__main__":
    main(sys.argv[1:])
