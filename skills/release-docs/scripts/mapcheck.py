"""Механическая проверка разметки.

    mapcheck.py code   карточки модулей: описание заполнено, упомянутые файлы кода и страницы документации существуют
    mapcheck.py doc    карта документации: упомянуты все страницы руководств, упомянутые страницы существуют

Пишет итог в work/code-map/check.md или work/doc-map-check.md и печатает его.
"""

from __future__ import annotations

import json
import re
import sys

import _ws

PATH_RE = re.compile(r"`([\w@./\-\[\]]+\.(?:tsx?|jsx?|json|sass|scss|css|md|ts))(?::\d+(?:-\d+)?)?`")


def code(ws, ds):
    sys.path.insert(0, str(ws / "tools"))
    from pipeline import codemap as CM
    from pipeline import product as P
    root = ws / "work" / "code-map"
    meta = json.loads((root / "meta.json").read_text(encoding="utf-8"))
    code_root = ds.slot(P.SLOT_CODE_NEW)
    docs = ws / "result" / "MD_eng" / "docs"
    import os
    names = {f for _, dirs, files in os.walk(code_root) if not dirs.__setitem__(slice(None), [d for d in dirs if d != "node_modules"])
             for f in files}
    problems, done = [], 0
    for name, state in meta["states"].items():
        card = root / "modules" / f"{CM.slug(name)}.md"
        text = card.read_text(encoding="utf-8") if card.is_file() else ""
        if CM.DESC_START not in text or CM.DESC_END not in text:
            problems.append(f"{name}: нет блока описания")
            continue
        raw = text.split(CM.DESC_START, 1)[1].split(CM.DESC_END, 1)[0].strip()
        if raw in ("", CM.TODO) or CM.CHANGED_NOTE in raw:
            problems.append(f"{name}: описание не {'написано' if state == 'new' else 'обновлено'}")
            continue
        if meta["kinds"].get(name) == "feature" and "**Назначение:**" not in raw:
            problems.append(f"{name}: нет строки «Назначение»")
        for p in PATH_RE.findall(raw):
            ok = (code_root / p).exists() or (code_root / name / p).exists() or (docs / p).exists() \
                or ("/" not in p and p in names) or any(code_root.glob(f"{name}/**/{p.split('/')[-1]}"))
            if not ok:
                problems.append(f"{name}: упомянут несуществующий файл `{p}`")
        done += 1
    readme = (root / "README.md").read_text(encoding="utf-8")
    features = readme.split(CM.DESC_START, 1)[1].split(CM.DESC_END, 1)[0].strip() if CM.DESC_START in readme else ""
    if features in ("", CM.TODO):
        problems.append("README.md: блок «Функции продукта» не написан")
    todo = sum(1 for s in meta["states"].values() if s != "kept")
    return root / "check.md", ["# Проверка разметки кода", "", f"Проверено описаний: {done} из {len(meta['states'])}. "
                               f"Модулей к разметке: {todo}.", "", "## Замечания", ""] + (
                               [f"- {x}" for x in problems] or ["Нет."]), not problems


def doc(ws, ds):
    from pipeline import mapstore

    dm = ws / "work" / "doc-map.md"
    if not dm.is_file():
        return ws / "work" / "doc-map-check.md", ["# Проверка карты документации", "", "Карты нет: work/doc-map.md."], False
    text = dm.read_text(encoding="utf-8")
    problems = mapstore.doc_problems(text, mapstore.doc_inventory(ds), ds.profile["guide_dirs"])
    return ws / "work" / "doc-map-check.md", ["# Проверка карты документации", "",
                                              "## Замечания", ""] + ([f"- {x}" for x in problems] or ["Нет."]), not problems


def main(argv):
    if not argv or argv[0] not in ("code", "doc"):
        sys.exit(__doc__)
    ws = _ws.root()
    ds = _ws.dataset()
    out, lines, passed = (code if argv[0] == "code" else doc)(ws, ds)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
