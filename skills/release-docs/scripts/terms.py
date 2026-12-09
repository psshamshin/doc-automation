"""Подписи интерфейса новой версии: английская подпись -> русские варианты по тем же ключам локализации.

    terms.py "Alarm"            подписи, содержащие слово (без учета регистра)
    terms.py --exact "Delete"   только точное совпадение
    terms.py --ru "Тревога"     поиск по русской подписи

Первым идет русский вариант, который чаще встречается в русской документации.
"""

from __future__ import annotations

import sys

import _ws


def main(argv):
    exact, ru = "--exact" in argv, "--ru" in argv
    words = [a for a in argv if not a.startswith("--")]
    if not words:
        sys.exit(__doc__)
    ds = _ws.dataset()
    from pipeline import dossier as DOS
    from pipeline.common import load_json
    rows = load_json(ds.data_dir / "03_i18n_rows.json")
    new = DOS.i18n_index(rows["new"], ds.rules["i18n"]["doc_lang_of_locale"])
    ru_docs = "\n".join(p.read_text(encoding="utf-8", errors="replace") for p in (ds.result_dir / "MD_rus" / "docs").rglob("*.md"))
    pairs = DOS.term_pairs(new, ru_docs)
    q = " ".join(words).casefold()
    hits = []
    for en, rus in pairs.items():
        if en.startswith("$t(") or rus[0].startswith("$t("):
            continue
        hay = [r.casefold() for r in rus] if ru else [en.casefold()]
        if any((h == q) if exact else (q in h) for h in hay):
            hits.append((en, rus))
    hits.sort(key=lambda x: (len(x[0]), x[0]))
    for en, rus in hits[:40]:
        print(f"{en} -> {' | '.join(rus)}")
    if len(hits) > 40:
        print(f"... и еще {len(hits) - 40}: уточните запрос")
    if not hits:
        print("не найдено; поищите в файлах локализации sources/ (grep -rn)")


if __name__ == "__main__":
    main(sys.argv[1:])
