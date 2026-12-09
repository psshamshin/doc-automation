"""Поиск подписей интерфейса новой версии и терминов старого руководства."""
from __future__ import annotations

import argparse
from collections import defaultdict
from pathlib import Path
import re

import _ws


def locale_file(file, locale):
    """Общий идентификатор файла для деревьев translations/en и translations/ru."""
    parts = file.split("/")
    for i in range(1, len(parts) - 1):
        if parts[i - 1] in {"i18n", "locale", "locales", "translations"} and parts[i] == locale:
            return "/".join(parts[:i] + parts[i + 1:])
    return file


def ui_labels(rows, locmap, matches, lang, file_filter):
    groups = defaultdict(lambda: defaultdict(set))
    for row in rows:
        file = row["file"]
        language = locmap.get(row["locale"])
        value = row["value"].strip()
        if language in {"eng", "rus"} and value and not value.startswith("$t("):
            groups[(locale_file(file, row["locale"]), row["key"])][language].add((value, file))
    for (_, key), pair in sorted(groups.items()):
        if not any(file_filter in file for rows in pair.values() for _, file in rows):
            continue
        if not any(matches(value) for value, _ in pair[lang]):
            continue
        en = " | ".join(f"{value} [{file}#{key}]" for value, file in sorted(pair["eng"]))
        ru = " | ".join(f"{value} [{file}#{key}]" for value, file in sorted(pair["rus"]))
        yield f"{en or '(EN не найден)'} -> {ru or '(RU не найден)'}"


def glossary_labels(root, matches, file_filter):
    for path in sorted(root.rglob("*.md")):
        rel = path.relative_to(root).as_posix()
        if file_filter not in rel:
            continue
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        heading = next((line for line in lines if line.startswith("# ")), "")
        if not re.search(r"glossary|глоссар|термины и определения|список терминов", rel + " " + heading, re.I):
            continue
        for number, line in enumerate(lines, 1):
            if not line.lstrip().startswith("|"):
                continue
            cells = re.split(r"(?<!\\)\|", line.strip().strip("|"), maxsplit=1)
            if len(cells) != 2:
                continue
            term, description = (cell.strip() for cell in cells)
            term = term.strip("*` ")
            if term and any(x.isalnum() for x in term) and term.casefold() not in {"term", "термин"} and matches(term):
                yield f"{rel}:{number}: {term} - {description}"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("text", nargs="+")
    parser.add_argument("--exact", action="store_true", help="совпадение целиком, без учета регистра")
    parser.add_argument("--ru", action="store_true", help="искать по русской версии")
    parser.add_argument("--glossary", action="store_true", help="искать термин в документации прошлого релиза")
    parser.add_argument("--file", default="", help="часть пути к файлу или модулю")
    args = parser.parse_args(argv)
    lang = "rus" if args.ru else "eng"
    query = " ".join(args.text).casefold()

    def matches(value):
        return value.casefold() == query if args.exact else query in value.casefold()

    ds = _ws.dataset()
    from pipeline import docs, product
    from pipeline.common import load_json

    if args.glossary:
        root = docs.docs_root(ds.slot(product.SLOT_DOCS_OLD), lang)
        hits = list(glossary_labels(root, matches, args.file))
    else:
        rows = load_json(ds.data_dir / "03_i18n_rows.json")
        hits = list(ui_labels(rows["new"], ds.rules["i18n"]["doc_lang_of_locale"], matches, lang, args.file))
    for line in hits[:40]:
        print(line)
    if len(hits) > 40:
        print(f"... и еще {len(hits) - 40}: уточните запрос")
    if not hits:
        print("Не найдено. Уточните подпись, термин или путь к файлу.")


if __name__ == "__main__":
    main()
