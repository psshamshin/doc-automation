"""Команды проекта.

    python3 -m pipeline skill <набор> --out <папка>             рабочая папка навыка release-docs и работа агента
    python3 -m pipeline compare --out <папка> --reference <док> сравнение результата с документацией техписа
    python3 -m pipeline versions <набор>                        какие версии определились
    python3 -m pipeline learn <набор>                           записать релизы из документации в базу знаний

<набор> - папка с данными: код двух версий, документация прошлого релиза, выгрузка Jira.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
import time
from typing import List, Optional

from . import llm as LLM
from . import product as P
from . import releases as R
from . import run as RUN
from .common import log
from .layout import Dataset, DatasetError


def cmd_compare(ds: Dataset, args) -> None:
    if args.reference or not ds.has(P.SLOT_DOCS_REFERENCE):
        if not ds.use_reference(args.reference):
            raise DatasetError("сравнивать не с чем: документации нового релиза от техписа нет ни во входных данных, "
                               "ни в папках: " + ", ".join(str(d) for d in ds.reference_candidates()) +
                               ". Укажите ее: compare --reference <папка>")
    RUN.step_reference(ds)
    RUN.step_compare(ds)


def cmd_versions(ds: Dataset, args) -> None:
    v = ds.versions
    print(f"набор данных:                    {ds.name}")
    print(f"продукт:                         {ds.profile['title']} (knowledge/products/{ds.profile['name']}.json)")
    for slot in (P.SLOT_CODE_OLD, P.SLOT_CODE_NEW, P.SLOT_DOCS_OLD, P.SLOT_DOCS_REFERENCE):
        if ds.has(slot):
            print(f"  {P.SLOTS[slot].split(',')[0]}: {ds.rel(ds.slot(slot))}")
    print(f"  файлов Jira: {len(ds.jira_files())}")
    print(f"новый релиз:                     {v['release']}  ({v['release_source']})")
    print(f"дата релиза:                     {v['release_date'] or 'неизвестна'}")
    print(f"документация предыдущего релиза: {v['docs_base_version']}")
    print(f"интерфейс:                       {v['ui_old']} -> {v['ui_new']}")
    print(f"файл release notes:              {v['release_notes_file']} (образец: {v['previous_release_notes_file']})")
    for n in v["notes"]:
        print(f"внимание: {n}")


def cmd_learn(ds: Dataset, args) -> None:
    entries = [{"release": r["version"], "ui": r["components"].get(ds.profile["ui_component"]), "date": r["date"],
                "components": r["components"]} for r in R.docs_releases(ds.slot(P.SLOT_DOCS_OLD))]
    changed = R.remember(ds.knowledge_path, entries, ds.profile["name"])
    for c in changed:
        log(f"база знаний: {c}")
    log(f"база знаний: {ds.knowledge_path} ({'изменений: ' + str(len(changed)) if changed else 'без изменений'})")


COMMANDS = {"compare": cmd_compare, "versions": cmd_versions, "learn": cmd_learn}


def dataset_for(args) -> Dataset:
    """Набор данных команды. Для рабочей папки навыка (--out с sources/ и work/) набор - ее sources/."""
    out = Path(args.out).expanduser() if args.out else None
    if not args.dataset and out and (out / "sources").is_dir() and (out / "work").is_dir():
        return Dataset(str(out / "sources"), out=str(out))
    return Dataset(args.dataset, out=args.out, release=args.release, product=args.product)


def main(argv: Optional[List[str]] = None) -> None:
    ap = argparse.ArgumentParser(prog="python3 -m pipeline", description="Документация релиза продуктов VisionLabs: "
                                 "рабочая папка навыка release-docs, агент, сравнение с документацией техписа")
    ap.add_argument("command", choices=["skill"] + list(COMMANDS))
    ap.add_argument("dataset", nargs="?", help="папка с данными (для compare по рабочей папке не нужна)")
    ap.add_argument("--out", help="рабочая папка")
    ap.add_argument("--release", help="версия нового релиза, если она не определилась сама")
    ap.add_argument("--product", help="имя профиля продукта из knowledge/products")
    ap.add_argument("--force", action="store_true", help="skill: подготовить рабочую папку заново (стирает ее содержимое)")
    ap.add_argument("--tasks", help="skill: только эти задачи через запятую (пробный прогон)")
    ap.add_argument("--prepare-only", action="store_true", help="skill: только подготовить рабочую папку, агента не запускать")
    ap.add_argument("--save-maps", action="store_true", help="skill: сохранить проверенные карты из готовой рабочей папки")
    ap.add_argument("--model", default="sonnet", help="skill: модель агента (по умолчанию sonnet)")
    ap.add_argument("--reference", help="compare: папка с документацией техписа")
    args = ap.parse_args(argv)
    t0 = time.time()
    try:
        if args.command == "skill":
            from . import skillrun
            skillrun.cmd_skill(args.dataset, args)
        else:
            ds = dataset_for(args)
            for a in ds.unpacked:
                log(f"распакован архив: {a}")
            COMMANDS[args.command](ds, args)
    except DatasetError as e:
        print(f"ошибка: {e}", file=sys.stderr)
        raise SystemExit(2)
    except LLM.LimitError as e:
        print(f"ошибка: исчерпан лимит модели ({e})", file=sys.stderr)
        raise SystemExit(3)
    if args.command != "versions":
        log(f"готово за {time.time() - t0:.1f} с")


if __name__ == "__main__":
    main()
