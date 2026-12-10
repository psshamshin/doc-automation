"""Рабочая папка навыка release-docs: подготовка, запуск агента, аудит доступа.

Рабочая папка самодостаточна: копии разрешенных источников (sources/), данные сбора (data/), рабочая копия
документации (result/), навыки и настройки агента (.claude/), пакет pipeline для скриптов навыка (tools/).
Агент работает в песочнице Claude Code: читать он может только рабочую папку и системные каталоги.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import codemap as CM
from . import dossier as DOS
from . import llm as LLM
from . import mapstore as MAP
from . import reviews as REV
from . import product as P
from .common import ROOT, load_json, log, read_text, save_json, save_text
from .layout import Dataset, DatasetError

SKILLS_DIR = ROOT / "skills"
MAIN_SKILL = "release-docs"
GLOB_CHARS = re.compile(r"[\[\]{}*?!]")
CLAUDE_HIDDEN_DENY = ("file-history", "todos", "plans")      # в каталоге ~/.claude: копии файлов и планы других сессий
HIDDEN_DENY = (".codex", ".cursor", ".Trash")                 # история других агентов и корзина

WORKSPACE_GUIDE = """# Рабочая папка документации релиза: {title} {release}

Здесь готовится документация релиза. Прочитай `skills/release-docs/SKILL.md` и используй его инструкции.
Все команды навыка запускаются из этой рабочей папки.

- Документацию правишь в `result/`, источники в `sources/` только читаешь.
- Документации техписа к этому релизу здесь нет, искать ее за пределами папки не нужно.
"""


# ---------------------------------------------------------------- копии и доступ

def clone(src: Path, dst: Path) -> None:
    """Копия каталога или файла. На APFS и btrfs копия мгновенная и не занимает места (clonefile, reflink)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        shutil.rmtree(dst) if dst.is_dir() else dst.unlink()
    cmd = ["cp", "-cR", str(src), str(dst)] if sys.platform == "darwin" else ["cp", "-R", "--reflink=auto", str(src), str(dst)]
    if subprocess.run(cmd, capture_output=True).returncode != 0:
        shutil.copytree(src, dst) if src.is_dir() else shutil.copy2(src, dst)


def encoded(path: Path) -> str:
    """Имя каталога, под которым Claude Code хранит данные сессий проекта (журналы, временные файлы)."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(path))


def _rule(path: Path) -> str:
    p = GLOB_CHARS.sub("?", str(path))
    return f"Read(/{p}/**)" if path.is_dir() else f"Read(/{p})"


def deny_rules(ws: Path, home: Optional[Path] = None, tmp_roots: Optional[List[Path]] = None) -> List[str]:
    """Запреты чтения для песочницы: вся домашняя папка, кроме пути к рабочей папке, служебных каталогов инструментов
    и истории других сессий. Список строится от рабочей папки, а не от известных мест документации техписа: так
    закрыты и копии, о которых никто не помнит."""
    ws = ws.resolve()
    home = (home or Path.home()).resolve()
    rules: List[str] = []
    if home != ws and home not in ws.parents:
        rules.append(_rule(home))
    else:
        node = ws
        while node != home:
            parent = node.parent
            for e in sorted(parent.iterdir()):
                if e == node or (parent == home and e.name.startswith(".")):
                    continue
                rules.append(_rule(e))
            node = parent
        for name in HIDDEN_DENY:
            if (home / name).exists():
                rules.append(_rule(home / name))
        projects = home / ".claude" / "projects"
        if projects.is_dir():
            rules += [_rule(e) for e in sorted(projects.iterdir()) if e.name != encoded(ws)]
        rules += [_rule(home / ".claude" / n) for n in CLAUDE_HIDDEN_DENY if (home / ".claude" / n).exists()]
    for root in tmp_roots if tmp_roots is not None else sorted(Path("/private/tmp").glob("claude-*")):
        if root.is_dir() and root not in ws.parents:
            rules += [_rule(e) for e in sorted(root.iterdir()) if e.name != encoded(ws) and e not in ws.parents and e != ws]
    if Path("/Volumes").is_dir():
        rules.append(_rule(Path("/Volumes")))
    return rules


def agent_settings(ws: Path) -> Dict[str, Any]:
    return {"permissions": {"deny": deny_rules(ws)},
            "sandbox": {"enabled": True, "autoAllowBashIfSandboxed": True, "allowUnsandboxedCommands": False}}


# ---------------------------------------------------------------- досье задачи в Markdown

def _table(rows: List[List[str]], head: List[str]) -> List[str]:
    def cell(x: Any) -> str:
        return str(x).replace("|", "\\|").replace("\n", " ")
    return ["| " + " | ".join(head) + " |", "| " + " | ".join("---" for _ in head) + " |"] + \
        ["| " + " | ".join(cell(c) for c in r) + " |" for r in rows] + [""]


def task_md(unit: Dict[str, Any], d: Optional[Dict[str, Any]], skipped: Optional[str], titles: Dict[str, str],
            cm: Optional[Dict[str, Any]] = None) -> str:
    jira = unit.get("jira") or {}
    L = [f"# {unit['id']}: {jira.get('summary') or ''}".rstrip(": "), ""]
    L.append(f"Версии чейнджлога: {', '.join(unit.get('versions') or [])}.")
    L.append(f"Оценка правилами: {'отброшено, ' + skipped if skipped else d['rules'] if d else '-'}.")
    L.append("Оценка правилами только подсказка: решение принимается по коду.")
    L.append("")
    if jira:
        L += ["## Jira", "", (jira.get("summary") or "").strip(), ""]
        for field, name in (("labels", "Метки"), ("components", "Компоненты"), ("fix_versions", "Версии исправления")):
            values = jira.get(field)
            if isinstance(values, list) and values:
                L.append(f"- {name}: {', '.join(map(str, values))}")
            elif isinstance(values, str) and values.strip():
                L.append(f"- {name}: {values.strip()}")
        conflict = unit.get("decision", {}).get("product", {}).get("jira_conflict")
        if conflict:
            L += [f"- Jira указывает другой продукт ({conflict}). Сверьте применимость каждого факта по коду."]
        L.append("")
        if (jira.get("description") or "").strip():
            L += [jira["description"].strip()[:3000], ""]
    L += ["## Чейнджлог", ""]
    for e in unit["entries"]:
        flags = e.get("_flags") or {}
        note = "" if flags.get("significant") else " (другой продукт)" if flags.get("other_product") else \
            " (тест)" if flags.get("test") else " (техническая)"
        L.append(f"- {e['version']}, {e['section']}: {e['text']}{note}")
    L.append("")
    if d and d.get("final_build"):
        L += ["## Что доходит до сборки", "", d["final_build"], ""]
    if d and d["ui_labels"]:
        L += ["## Подписи интерфейса, измененные в задаче", ""]
        L += _table([[x.get("key", ""), x.get("state", ""), x.get("en_old", ""), x.get("en", ""), x.get("ru_old", ""), x.get("ru", "")]
                     for x in d["ui_labels"]], ["Ключ", "Изменение", "EN было", "EN", "RU было", "RU"])
    if d and d["screen_labels"]:
        L += ["## Другие подписи того же экрана", ""]
        L += _table([[x["key"], x["en"], x.get("ru", "")] for x in d["screen_labels"]], ["Ключ", "EN", "RU"])
    if d and d.get("undocumented_labels"):
        L += ["Подписи экрана, которых нет в английской документации: " + "; ".join(f'"{x}"' for x in d["undocumented_labels"]), ""]
    files = unit.get("files") or []
    if files:
        L += ["## Измененные файлы", "", "Полный diff: `scripts/tasks.py diff " + unit["id"] + "`.", ""]
        L += _table([[f["path"], f.get("status", ""), f"+{f.get('added_lines', 0)} -{f.get('removed_lines', 0)}",
                      f.get("category", ""), "да" if f.get("reachable_from_app") else "нет", "да" if f.get("relevant") else "нет"]
                     for f in files], ["Файл", "Статус", "Строки", "Тип", "Подключен в приложении", "Относится к продукту"])
    if cm:
        L += CM.task_section([f["path"] for f in files if f.get("relevant")] or [f["path"] for f in files], cm)
    if d and d["code"]:
        L += ["## Ключевые строки кода", "", "```", *d["code"], "```", ""]
    if d and d["pages"]:
        L += ["## Где изменение вероятнее всего описано (поиск по словам)", ""]
        L += [f"- `{p['page']}` ({titles.get(p['page'], '')})" for p in d["pages"]] + [""]
    if d and d.get("related"):
        L += ["## Связанные задачи", ""] + [f"- {r['id']} ({r['version']}): {r['summary']}" for r in d["related"]] + [""]
    return "\n".join(L).rstrip() + "\n"


def release_md(ds: Dataset, units: List[Dict[str, Any]], tasks: List[str], skipped: Dict[str, str], D: Dict[str, Any],
               edits: List[Dict[str, Any]], stale: List[Dict[str, Any]], only: List[str]) -> str:
    v = ds.versions
    L = [f"# Релиз {ds.profile['title']} {v['release']}", ""]
    L += _table([["Продукт", ds.profile["title"]], ["Новый релиз", v["release"]], ["Дата", v.get("release_date") or "неизвестна"],
                 ["Интерфейс", f"{v['ui_old']} -> {v['ui_new']}"], ["Документация прошлого релиза", v.get("docs_base_version") or "-"],
                 ["Языки документации", ", ".join(ds.langs)], ["Руководства", ", ".join(ds.profile["guide_dirs"])],
                 ["Задач в работе", str(len(tasks))], ["Отброшено правилами", str(len(skipped))]], ["Что", "Значение"])
    if only:
        L += [f"Тестовый прогон: в работе только задачи {', '.join(only)}. Остальные задачи релиза не разбираются.", ""]
    if edits:
        L += ["## Что уже сделал код", ""]
        L += [f"- [{e['lang']}] `{e['file']}`: {e['variable']} {e['old']} -> {e['new']}" for e in edits] + [""]
    if D.get("deploy_config"):
        L += ["## Изменения параметров сборки приложения", "",
              "Заказчик получает готовую сборку: параметры описываются через результат для пользователя, а не как параметры.", ""]
        L += [f"- {x}" for x in D["deploy_config"]] + [""]
    from . import draft as DRAFT
    jira_path = ds.data_dir / "04_jira.json"
    extra = DRAFT.jira_extra(load_json(jira_path), load_json(ds.data_dir / "05_units.json")["units"]) if jira_path.is_file() else []
    if extra:
        L += ["## Задачи Jira, которых нет в чейнджлоге", "",
              "Изменения этих задач могли попасть в код без записи в чейнджлоге: проверь по коду, видны ли они пользователю.", ""]
        L += [f"- {x['key']}: {x['summary']}" for x in extra[:60]] + [""]
    if stale:
        L += ["## Тексты интерфейса, которые есть в документации, но исчезли из новой версии", "",
              "Проверь эти места: название могло смениться или элемент удален.", ""]
        L += [f"- {json.dumps(x, ensure_ascii=False)[:300]}" for x in stale[:40]] + [""]
    return "\n".join(L).rstrip() + "\n"


def tasks_md(units: List[Dict[str, Any]], tasks: Dict[str, Any], skipped: Dict[str, str], titles: Dict[str, str]) -> str:
    L = ["# Задачи релиза", "", "Подробно: `scripts/tasks.py show <ID>`. Оценка правилами только подсказка.", ""]
    rows = []
    for u in units:
        if u["id"] not in tasks:
            continue
        d = tasks[u["id"]]
        pages = ", ".join(p["page"] for p in d["pages"][:2])
        rows.append([u["id"], ", ".join(u.get("versions") or []), ((u.get("jira") or {}).get("summary") or
                     (u["entries"][0]["text"] if u["entries"] else ""))[:120], d["rules"][:110], pages])
    L += _table(rows, ["Задача", "Версии", "Суть", "Оценка правилами", "Вероятные страницы"])
    gone = [[u["id"], ((u.get("jira") or {}).get("summary") or (u["entries"][0]["text"] if u["entries"] else ""))[:120], skipped[u["id"]][:160]]
            for u in units if u["id"] in skipped]
    if gone:
        L += ["## Отброшено правилами", "", "Просмотри: если изменение видно пользователю продукта, разбери задачу.", ""]
        L += _table(gone, ["Задача", "Суть", "Почему"])
    return "\n".join(L).rstrip() + "\n"


# ---------------------------------------------------------------- подготовка

def build_code_map(ds: Dataset, ws: Path, store: MAP.Store) -> Dict[str, Any]:
    """Факты о коде новой версии и описания из сохраненной разметки репозитория (если он уже размечался)."""
    reach = load_json(ds.data_dir / "02_reachability.json")
    rows = load_json(ds.data_dir / "03_i18n_rows.json")
    docs = {}
    for lang in ds.langs:
        root = ds.result_dir / f"MD_{lang}" / "docs"
        docs[lang] = {q.relative_to(root).as_posix(): read_text(q) or "" for d in ds.profile["guide_dirs"]
                      for q in sorted((root / d).rglob("*.md"))}
    cm = CM.build(ds.slot(P.SLOT_CODE_OLD), ds.slot(P.SLOT_CODE_NEW), ds.profile["app_dir"], reach["entry_dirs"], rows["new"],
                  ds.rules["i18n"]["doc_lang_of_locale"], load_json(ds.data_dir / "03_i18n_usage.json"), docs,
                  reach.get("build_gates_new", []))
    repo = CM.repo_id(ds.slot(P.SLOT_CODE_NEW))
    app, version = ds.profile["app_dir"], ds.versions["ui_new"]
    stored = store.find("code", version, repo=repo, app=app) or {}
    draft = store.find("code-draft", version, repo=repo, app=app) if not stored else None
    if draft and draft["version"] != version:
        draft = None
    if draft:
        stored = draft
    root = ds.slot(P.SLOT_CODE_NEW)
    inventory = MAP.code_inventory(cm, root)
    previous = stored.get("inventory", {})
    if previous and stored.get("inventory_version", 1) < MAP.CODE_INVENTORY_VERSION:
        legacy = MAP.code_inventory(cm, root, legacy=True)
        previous = {name: inventory[name] if old == legacy.get(name) else old for name, old in previous.items()}
    changes = MAP.delta(previous, inventory)
    changed = set(changes["changed"])
    meta = {"repo": repo, "app": app, "version": version, "product": ds.profile["name"],
            "stored_version": stored.get("version"), "inventory": inventory, "changes": changes,
            "inventory_version": MAP.CODE_INVENTORY_VERSION,
            "review_all": bool(draft),
            "verified": bool(not draft and stored.get("overview") and not any(changes.values())
                             and all(stored.get("descriptions", {}).get(name) for name in inventory)), "rounds": []}
    meta["review_reused"] = meta["verified"]
    states = CM.write_map(cm, ws / "work" / "code-map", f"{ds.profile['title']} {ds.versions['ui_new']}", meta,
                          stored, changed)
    save_json(ds.data_dir / "code_map.json", cm)
    log(f"разметка кода: модулей {len(states)}, к разметке {sum(1 for s in states.values() if s != 'kept')}, "
        f"сохраненная разметка: {stored.get('version') or 'нет'}")
    return cm


def prepare_doc_map(ds: Dataset, work: Path, store: MAP.Store) -> None:
    version = ds.versions.get("docs_base_version") or "unknown"
    scope = {"guides": ds.profile["guide_dirs"]}
    stored = store.find("docs", version, **scope) or {}
    inventory = MAP.doc_inventory(ds)
    changes = MAP.delta(stored.get("inventory", {}), inventory)
    draft = store.root / "docs-draft" / f"{version}.md"
    if stored:
        save_text(work / "doc-map.md", stored["text"])
    else:
        legacy = ds.base / "knowledge" / "products" / f"{ds.profile['name']}.doc-map.md"
        for source in (draft, legacy):
            if source.is_file():
                shutil.copy2(source, work / "doc-map.md")
                break
    save_json(work / "doc-map.meta.json", dict(scope, inventory=inventory, version=version,
                                               product=ds.profile["name"], stored_version=stored.get("version"),
                                               review_all=not stored and draft.is_file(),
                                               verified=bool(stored) and not any(changes.values()),
                                               review_reused=bool(stored) and not any(changes.values())))
    lines = ["# Изменения исходной документации для карты", "", f"Базовая документация {version}."]
    if stored:
        lines += [f"Сохраненная карта от версии {stored['version']}."]
    else:
        lines += ["Проверенной карты в хранилище нет. Нужна полная сверка документации."]
    for key, label in (("added", "Добавлены"), ("changed", "Изменены"), ("removed", "Удалены")):
        lines += ["", f"## {label}", ""] + [f"- `{p}`" for p in changes[key]]
    save_text(work / "doc-map-changes.md", "\n".join(lines) + "\n")


def prepare(dataset: Optional[str], ws: Path, only: Optional[List[str]] = None, force: bool = False,
            product: Optional[str] = None, release: Optional[str] = None) -> Dataset:
    ws = ws.expanduser().resolve()
    if ws.exists() and any(ws.iterdir()) and not force:
        raise DatasetError(f"папка {ws} не пуста: укажите новую или добавьте --force")
    src = Dataset(dataset, out=str(ws / "_probe"), product=product, release=release)
    src_root = src.dir.resolve()
    if src_root in ws.parents or ws == src_root:
        raise DatasetError("рабочая папка не может лежать внутри набора данных")
    if ws in src_root.parents:
        raise DatasetError("набор данных не может лежать внутри рабочей папки")
    if ws.exists() and force:
        shutil.rmtree(ws)
    sources = ws / "sources"
    for slot in (P.SLOT_CODE_OLD, P.SLOT_CODE_NEW, P.SLOT_DOCS_OLD):
        p = src.slot(slot).resolve()
        clone(p, sources / p.relative_to(src_root))
    for f in src.jira_files() + [x for x in sorted(src.dir.iterdir()) if x.is_file()]:   # файлы набора: Jira, dataset.json и
        if f.is_file() and f.suffix.lower() not in (".zip", ".gz", ".tgz", ".tar"):  # то, на что он ссылается; не архивы
            clone(f, sources / f.resolve().relative_to(src_root))
    save_json(sources / P.DATASET_FILE, dict(src.overrides, product=src.profile["name"], release=src.release))

    ds = Dataset(str(sources), out=str(ws))
    from . import run as RUN
    RUN.collect(ds)

    all_units = load_json(ds.data_dir / "05_units.json")["units"]
    store = MAP.Store(ds.base, ds.profile["name"])
    cm = build_code_map(ds, ws, store)
    D = DOS.build(ds, all_units)
    units, tasks, skipped = all_units, D["tasks"], D["skipped"]
    if only:
        units = [u for u in units if u["id"] in only]
        tasks = {k: x for k, x in tasks.items() if k in only}
        skipped = {k: x for k, x in skipped.items() if k in only}
    from . import draft as DRAFT
    titles = DRAFT.page_titles(load_json(ds.data_dir / "06_docs_index.json"), "eng")
    work = ws / "work"
    for u in units:
        save_text(work / "tasks" / f"{u['id'].replace(':', '_').replace('#', '_')}.md",
                  task_md(u, tasks.get(u["id"]), skipped.get(u["id"]), titles, cm))
    save_text(work / "tasks.md", tasks_md(units, tasks, skipped, titles))
    save_text(work / "release.md", release_md(ds, units, list(tasks), skipped, D, load_json(ds.data_dir / "07_code_edits.json"),
                                              load_json(ds.data_dir / "05_stale_texts.json"), only or []))
    save_json(ds.data_dir / "skill_tasks.json", {"tasks": [u["id"] for u in units], "plan_version": 2})
    prepare_doc_map(ds, work, store)
    save_json(ds.data_dir / "skill_run.json", {"source": str(src_root), "tasks": only or []})
    (work / "review").mkdir(parents=True, exist_ok=True)
    (work / "decisions").mkdir(exist_ok=True)

    install(ws, ds)
    log(f"рабочая папка: {ws} (задач {len(tasks)}, отброшено правилами {len(skipped)})")
    return ds


def install(ws: Path, ds: Dataset) -> None:
    """Пакет для скриптов, навыки, агенты и настройки доступа. При продолжении работы в папке обновляются из проекта."""
    tools, claude = ws / "tools", ws / ".claude"
    for d in (tools / "pipeline", tools / "knowledge", ws / "skills", claude / "skills", claude / "agents"):
        shutil.rmtree(d, ignore_errors=True)
    shutil.copytree(ROOT / "pipeline", tools / "pipeline", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(ROOT / "knowledge", tools / "knowledge",
                    ignore=shutil.ignore_patterns("repos", "maps", "*.doc-map.*"))
    for skill in sorted(SKILLS_DIR.iterdir()):
        if (skill / "SKILL.md").is_file():
            shared = ws / "skills" / skill.name
            shutil.copytree(skill, shared, ignore=shutil.ignore_patterns("__pycache__", "agents"))
            shutil.copytree(shared, claude / "skills" / skill.name)
        for agent in sorted((skill / "agents").glob("*.md")) if (skill / "agents").is_dir() else []:
            (claude / "agents").mkdir(parents=True, exist_ok=True)
            shutil.copy2(agent, claude / "agents" / agent.name)
    save_json(claude / "settings.json", agent_settings(ws))
    guide = WORKSPACE_GUIDE.format(title=ds.profile["title"], release=ds.release)
    save_text(ws / "CLAUDE.md", guide)
    save_text(ws / "AGENTS.md", guide)


# ---------------------------------------------------------------- этапы работы агента

HEADLESS = (" Работа идет без участия человека: вопросы не задавай, записывай их в отчет. Раунды проверки запускает "
            "команда подготовки отдельными сессиями, сам проверяющих не запускай.")
PROMPTS = {
    "map": "Выполни навык repo-map в этой рабочей папке: опиши все модули из списка «К разметке» в work/code-map/status.md "
           "и блок «Функции продукта» в work/code-map/README.md, затем запусти mapcheck.py code и исправь найденное.",
    "map-continue": "Продолжи разметку кода навыком repo-map: осталось {n} модулей без описания (список: mapcheck.py code). "
                    "Опиши их все и блок «Функции продукта»; помощников, если запускаешь, дождись до конца своей работы.",
    "doc-map": "Выполни навык doc-map: прочитай work/doc-map-changes.md и создай или обнови work/doc-map.md. "
               "Затем запусти mapcheck.py doc и исправь найденное.",
    "docs": "Подготовь документацию релиза в этой рабочей папке навыком release-docs: выполни все шаги навыка до итогового "
            "отчета work/report.md. Статус карт и замечания к ним смотри в work/ и сверяй выводы с исходниками.",
}
REVIEWS = {
    "map": ("map-reviewer", "skills/repo-map/references/verify.md", "mapcheck.py code"),
    "doc-map": ("map-reviewer", "skills/doc-map/references/verify.md", "mapcheck.py doc"),
    "docs": ("doc-reviewer", "skills/release-docs/references/review.md", "rn.py и check.py --coverage"),
}


def maps_pass_checks(ws: Path, kind: str) -> bool:
    script = SKILLS_DIR / MAIN_SKILL / "scripts" / "mapcheck.py"
    result = subprocess.run([sys.executable, str(script), kind], cwd=ws, stdout=subprocess.DEVNULL)
    return result.returncode == 0


def audit(ws: Path, session: Path) -> Dict[str, Any]:
    """Что агент делал: инструменты, обращения за пределы рабочей папки, отказы доступа, затраты."""
    ws_s = str(ws.resolve())
    tools: Dict[str, int] = {}
    outside, denied = set(), []
    result: Dict[str, Any] = {}
    path_re = re.compile(r"(/(?:Users|Volumes|private|tmp|home)/[^\s\"'`|;>)]+)")
    for line in (read_text(session) or "").splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == "result":
            result = ev
        msg = ev.get("message") or {}
        content = msg.get("content") if isinstance(msg, dict) else None
        for c in content if isinstance(content, list) else []:
            if not isinstance(c, dict):
                continue
            if c.get("type") == "tool_use":
                tools[c["name"]] = tools.get(c["name"], 0) + 1
                for p in path_re.findall(json.dumps(c.get("input"), ensure_ascii=False)):
                    if not p.startswith(ws_s):
                        outside.add(p[:200])
            if c.get("type") == "tool_result":
                body = json.dumps(c.get("content"), ensure_ascii=False)
                if "Operation not permitted" in body or "denied by your permission" in body:
                    denied.append(body[:300])
    usage = result.get("usage") or {}
    return {"seconds": round((result.get("duration_ms") or 0) / 1000), "turns": result.get("num_turns") or 0,
            "cost_usd": result.get("total_cost_usd") or 0, "is_error": result.get("is_error"), "result": (result.get("result") or "")[:2000],
            "input_tokens": (usage.get("input_tokens") or 0) + (usage.get("cache_read_input_tokens") or 0) + (usage.get("cache_creation_input_tokens") or 0),
            "output_tokens": usage.get("output_tokens") or 0, "tools": tools, "outside_paths": sorted(outside),
            "access_denied": denied[:50], "permission_denials": result.get("permission_denials") or []}


class Runner:
    """Этапы работы агента отдельными сессиями. Пройденные этапы записаны в agent/stages.json: после остановки
    (лимит модели) повторный запуск продолжает со следующего этапа."""

    def __init__(self, ws: Path, model: str, only: List[str], max_rounds: int = 3):
        self.ws, self.model, self.only, self.max_rounds = ws.resolve(), model, only, max_rounds
        self.dir = self.ws / "agent"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.state = load_json(self.dir / "stages.json") if (self.dir / "stages.json").is_file() else {"done": [], "sessions": {}}

    def _save(self) -> None:
        save_json(self.dir / "stages.json", self.state)

    def session(self, name: str, text: str, agent: Optional[str] = None) -> Dict[str, Any]:
        if name in self.state["done"]:
            return self.state["sessions"].get(name, {})
        text += HEADLESS if agent is None else " Работа идет без участия человека."
        if self.only and agent is None:
            text += f" Это тестовый прогон: задачи релиза только {', '.join(self.only)}."
        cmd = ["claude", "-p", text, "--model", self.model, "--permission-mode", "acceptEdits", "--permission-prompts", "none",
               "--allowedTools", "Skill", "Agent", "TodoWrite", "Read", "Edit", "Write", "Bash",
               "--strict-mcp-config", "--output-format", "stream-json", "--verbose"] + (["--agent", agent] if agent else [])
        log(f"этап {name}: {agent or 'основной агент'}, {self.model}")
        t0 = time.time()
        path = self.dir / f"{name}.jsonl"
        with open(path, "w", encoding="utf-8") as out, open(self.dir / f"{name}.err", "w", encoding="utf-8") as err:
            code = subprocess.run(cmd, cwd=self.ws, stdout=out, stderr=err, stdin=subprocess.DEVNULL,
                                  env={**os.environ, "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                                       "CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "0"}).returncode   # ждать помощников
        rep = audit(self.ws, path)
        rep.update(exit_code=code, wall_seconds=round(time.time() - t0))
        self.state["sessions"][name] = {k: rep[k] for k in ("wall_seconds", "turns", "cost_usd", "input_tokens", "output_tokens",
                                                            "tools", "outside_paths", "exit_code", "is_error")}
        self._save()
        if rep["is_error"] and LLM.LIMIT_RE.search(rep["result"] + (read_text(self.dir / f"{name}.err") or "")):
            raise LLM.LimitError(rep["result"][:200])
        if code != 0 and not rep["turns"]:
            raise DatasetError(f"этап {name} не выполнен (код {code}): {self.dir / (name + '.err')}")
        self.state["done"].append(name)
        self._save()
        log(f"этап {name}: {rep['wall_seconds']} с, ходов {rep['turns']}, ${rep['cost_usd']}")
        return rep

    def rounds(self, kind: str, force: bool = False) -> bool:
        current = REV.state(self.ws, kind)
        needs_baseline = kind == "docs" and (self.ws / "work/review-targets.json").is_file() \
            and not REV.has_snapshot(self.ws, current)
        if REV.clean(self.ws, kind) and not (force or needs_baseline):
            return True
        agent, rules, check = REVIEWS[kind]
        root = REV.directory(self.ws, kind)
        root.mkdir(parents=True, exist_ok=True)
        relative = root.relative_to(self.ws).as_posix()
        for n in range(current["round"] + 1, current["round"] + self.max_rounds + 1):
            receipt = f"{relative}/fix-{n-1}.json"
            receipt_instruction = (f" Запиши {receipt} в формате из references/review-rounds.md. "
                                   "Подтверди только фактически внесенные исправления и перечисли все "
                                   "затронутые файлы результата, включая EN и RU и обновленные release notes.")
            if current["pending"]:
                planned_docs = kind == "docs" and (self.ws / "work/decisions").is_dir()
                instructions = ("Правь записи групп через plan.py record --replace и черновики в work/page-drafts. "
                                "Журнал и release notes пересоберет оркестратор." if planned_docs
                                else f"Журнал проверки ведет рецензент. Затем запусти {check}.")
                self.session(f"fix-v2-{kind}-{n-1}",
                             f"Исправь открытые замечания из {relative}/round-{n-1}.md по источникам. "
                             f"{instructions}" + (receipt_instruction if kind == "docs" and
                                                   REV.has_snapshot(self.ws, current) else ""))
                if planned_docs:
                    self.publish_planned_docs()
                    if self.coverage()["issues"]:
                        raise DatasetError("исправления не прошли проверку покрытия, подробности в work/coverage.json")
            recheck = ""
            if kind == "docs":
                scope_file = f"{relative}/round-{n}-scope.json"
                scope = REV.prepare_docs(self.ws, n)
                if scope["issues"]:
                    self.session(f"fix-scope-docs-{n}", f"Сверь замечания к объему проверки в {scope_file}."
                                 + receipt_instruction)
                    scope = REV.prepare_docs(self.ws, n)
                    if scope["issues"]:
                        raise DatasetError(f"объем проверки не подтвержден, подробности в {scope_file}")
                if not scope["full"] and not scope["fixed"]:
                    return not current["pending"] and not current.get("error")
                recheck = (f" Объем проверки в {scope_file}. При full=false проверяй только отмеченные исправления "
                           "из fixed по changes и targets. Соседние шаги читай для контекста исправления. "
                           "Закрывай только ID из fixed.")
            self.session(f"review-v2-{kind}-{n}",
                         f"Раунд {n} по {rules}. Следуй формату skills/release-docs/references/review-rounds.md. "
                         f"Открытые замечания из всех раундов в {relative}/pending.json, если файл существует. "
                         f"Запиши JSON в {relative}/round-{n}.json. Если проверил часть замечаний, явно закрой только "
                         "подтвержденные. Замечания с прежними ID в new не повторяй." + recheck, agent=agent)
            current = REV.record(self.ws, kind, n)
            k = None if current["error"] else len(current["pending"])
            self.state.setdefault("rounds", {}).setdefault(kind, {})[str(n)] = k
            self._save()
            log(f"проверка {kind}, раунд {n}: замечаний {k if k is not None else current['error']}")
            if k == 0:
                return True
        return False

    def coverage(self) -> Dict[str, Any]:
        path = self.ws / "work/coverage.json"
        path.unlink(missing_ok=True)
        script = SKILLS_DIR / MAIN_SKILL / "scripts/check.py"
        result = subprocess.run([sys.executable, str(script), "--coverage"], cwd=self.ws, stdout=subprocess.DEVNULL)
        if not path.is_file():
            raise DatasetError("проверка покрытия не записала work/coverage.json")
        report = load_json(path)
        if result.returncode != int(bool(report["issues"])):
            raise DatasetError(f"проверка покрытия завершилась с кодом {result.returncode}")
        return report

    def complete_docs(self) -> None:
        """Дорабатывает все пропуски отдельными порциями, выход с ошибкой при остановке прогресса."""
        if (self.ws / "work/decisions").is_dir():
            self.complete_planned_docs()
            return
        self.session("docs", PROMPTS["docs"])
        index = sum(key.startswith("docs-repair-") for key in self.state["done"])
        report = self.coverage()
        while report["issues"]:
            progress = (len(report["missing"]), len(report["issues"]))
            missing = report["missing"]
            batches = [missing[i:i + 8] for i in range(0, len(missing), 8)] or [[]]
            self.state["docs_review_required"] = True
            self._save()
            for ids in batches:
                index += 1
                scope = f"Без решения остались: {', '.join(ids)}." if ids else "Исправь оставшиеся ошибки покрытия."
                self.session(f"docs-repair-{index}", f"{scope} Продолжи навык release-docs по work/checks.md и "
                             "work/coverage.json. Доведи выбранные задачи до документированного решения по источникам. "
                             "Сохрани подтвержденные правки, журнал и решения прежних групп. Обнови release notes обоих "
                             "языков и итоговый отчет. Вопросы без подтверждения оставь открытыми.")
            report = self.coverage()
            if (len(report["missing"]), len(report["issues"])) >= progress:
                raise DatasetError("прогон не завершен: проверка покрытия не продвинулась. "
                                   "Открытые задачи и причины в work/checks.md и work/coverage.json")

    def planned(self, command: str) -> Dict[str, Any]:
        script = SKILLS_DIR / MAIN_SKILL / "scripts/plan.py"
        status_path = self.ws / "work/plan-status.json"
        status_path.unlink(missing_ok=True)
        result = subprocess.run([sys.executable, str(script), command], cwd=self.ws, capture_output=True, text=True)
        if status_path.is_file() and (result.returncode == 0 or command == "collect"):
            status = load_json(status_path)
            if result.returncode == int(bool(status["issues"])):
                return status
        raise DatasetError(f"план правок ({command}): {result.stderr.strip() or result.stdout.strip()}")

    def complete_planned_docs(self) -> None:
        self.session("docs-plan", "Выполни этап разбора задач по skills/release-docs/SKILL.md. "
                     "Сохраняй решения через plan.py record. Рабочие руководства будут собраны позже.")
        status = self.planned("collect")
        index = sum(stage.startswith("docs-plan-repair-") for stage in self.state["done"])
        while status["issues"]:
            progress = (len(status["missing"]), len(status["issues"]))
            missing = status["missing"]
            for start in range(0, max(1, len(missing)), 8):
                ids = missing[start:start + 8]
                index += 1
                self.session(f"docs-plan-repair-{index}",
                             f"Разбери задачи {', '.join(ids) or 'с ошибками из work/plan-status.json'}. "
                             "Используй навык release-docs и plan.py record для сохранения решений. "
                             "Правки страниц начнутся после заполнения плана.")
            status = self.planned("collect")
            if (len(status["missing"]), len(status["issues"])) >= progress:
                raise DatasetError("разбор задач остановился. Открытые задачи и ошибки в work/plan-status.json")

        candidates = self.ws / "work/scenario-candidates.json"
        links = self.ws / "work/scenario-links.json"
        if candidates.is_file() and len(load_json(candidates)) > 1:
            self.session("docs-scenarios", "Прочитай work/scenario-candidates.json. Сведи эквивалентные "
                         "пользовательские сценарии до написания текста. Разные действия и результаты оставь "
                         "отдельными. Запиши work/scenario-links.json по references/page-decisions.md навыка "
                         "release-docs. При отсутствии совпадений запиши пустой объект. Правки страниц здесь не нужны.")
            if not links.is_file():
                raise DatasetError("сверка сценариев не записала work/scenario-links.json")
            status = self.planned("collect")
            if status["issues"]:
                raise DatasetError("сверка сценариев не прошла проверку. Причины в work/plan-status.json")

        self.session("docs-assemble", "Выполни сборку страниц по work/page-plan.json и разделам 4–5 "
                     "skills/release-docs/SKILL.md. Сохрани черновики EN и RU в work/page-drafts/ и напиши work/report.md.")
        self.publish_planned_docs()
        report = self.coverage()
        index = sum(stage.startswith("docs-assembly-repair-") for stage in self.state["done"])
        while report["issues"]:
            index += 1
            self.state["docs_review_required"] = True
            self._save()
            self.session(f"docs-assembly-repair-{index}",
                         "Исправь конкретные пункты work/coverage.json через записи групп и черновики страниц "
                         "по skills/release-docs/SKILL.md. Уточни work/report.md.")
            self.publish_planned_docs()
            updated = self.coverage()
            if len(updated["issues"]) >= len(report["issues"]):
                raise DatasetError("проверка результата не продвинулась. Открытые вопросы в work/coverage.json")
            report = updated

    def publish_planned_docs(self) -> None:
        status_path = self.ws / "work/draft-status.json"
        index = sum(stage.startswith("docs-draft-repair-") for stage in self.state["done"])
        previous = None
        while True:
            status_path.unlink(missing_ok=True)
            try:
                self.planned("publish")
                return
            except DatasetError:
                missing = load_json(status_path)["missing"] if status_path.is_file() else []
                if not missing or (previous is not None and len(missing) >= previous):
                    raise
            previous = len(missing)
            index += 1
            self.session(f"docs-draft-repair-{index}",
                         "Дособери черновики из work/draft-status.json по work/page-plan.json. "
                         "Сохрани предыдущие готовые черновики и уточни отчет.")

    def run(self) -> None:
        work = self.ws / "work"
        meta_path = work / "code-map" / "meta.json"
        meta = load_json(meta_path)
        code_ready = maps_pass_checks(self.ws, "code")
        if not (meta.get("verified") and (meta.get("review_reused") or REV.clean(self.ws, "map"))) or not code_ready:
            if not (meta.get("review_all") and code_ready):
                self.session("map", PROMPTS["map"])
                for k in range(1, 4):
                    left = CM.undescribed(work / "code-map")
                    if not left:
                        break
                    log(f"разметка кода: без описания {len(left)}")
                    self.session(f"map-continue-{k}", PROMPTS["map-continue"].format(n=len(left)))
            meta = load_json(meta_path)
            meta["verified"] = self.rounds("map", force=not code_ready) and maps_pass_checks(self.ws, "code")
            meta["review_reused"] = False
            meta["rounds"] = self.state.get("rounds", {}).get("map", {})
            save_json(meta_path, meta)
        dm_meta = load_json(work / "doc-map.meta.json") if (work / "doc-map.meta.json").is_file() else {}
        doc_ready = maps_pass_checks(self.ws, "doc")
        if not (dm_meta.get("verified") and (dm_meta.get("review_reused") or REV.clean(self.ws, "doc-map"))) or not doc_ready:
            if not (dm_meta.get("review_all") and doc_ready):
                self.session("doc-map", PROMPTS["doc-map"])
            ok = self.rounds("doc-map", force=not doc_ready)
            ok = ok and maps_pass_checks(self.ws, "doc")
            dm_meta.update(verified=ok, review_reused=False, rounds=self.state.get("rounds", {}).get("doc-map", {}))
            save_json(work / "doc-map.meta.json", dm_meta)
        self.complete_docs()
        if not self.rounds("docs", force=self.state.get("docs_review_required", False)):
            raise DatasetError("прогон не завершен: остались замечания рецензента в work/review/rounds/")
        if self.coverage()["issues"]:
            raise DatasetError("прогон не завершен: после рецензии остались ошибки покрытия в work/checks.md")
        self.state["docs_review_required"] = False
        self._save()

    def totals(self) -> Dict[str, Any]:
        s = self.state["sessions"].values()
        tools: Dict[str, int] = {}
        for x in s:
            for k, v in (x.get("tools") or {}).items():
                tools[k] = tools.get(k, 0) + v
        return {"seconds": sum(x.get("wall_seconds", 0) for x in s), "turns": sum(x.get("turns", 0) for x in s),
                "cost_usd": round(sum(x.get("cost_usd", 0) for x in s), 2), "input_tokens": sum(x.get("input_tokens", 0) for x in s),
                "output_tokens": sum(x.get("output_tokens", 0) for x in s), "tools": tools,
                "outside_paths": sorted({p for x in s for p in x.get("outside_paths", [])}),
                "rounds": self.state.get("rounds", {}), "stages": list(self.state["sessions"])}


def save_maps(ws: Path, ds: Dataset) -> List[str]:
    """Публикует проверенные карты этого продукта и версий из рабочей папки."""
    saved = []
    work = ws / "work"
    code = work / "code-map"
    product = ds.profile["name"]
    store = MAP.Store(ds.base, product)
    meta = load_json(code / "meta.json")
    if (meta.get("product") == product and meta["version"] == ds.versions["ui_new"]
            and (meta.get("review_reused") or REV.clean(ws, "map")) and maps_pass_checks(ws, "code")):
        overview = CM.read_desc(read_text(code / "README.md"))
        descriptions = {name: CM.read_desc(read_text(code / "modules" / f"{CM.slug(name)}.md"))
                        for name in meta["inventory"]}
        if overview and all(descriptions.values()):
            entry = {k: meta[k] for k in ("repo", "app", "inventory")}
            entry["inventory_version"] = meta.get("inventory_version", 1)
            saved.append(str(store.save("code", meta["version"], dict(entry, overview=overview, descriptions=descriptions))))
    dm_meta = load_json(work / "doc-map.meta.json") if (work / "doc-map.meta.json").is_file() else {}
    version = ds.versions.get("docs_base_version") or "unknown"
    doc_text = read_text(work / "doc-map.md")
    if (dm_meta.get("product") == product and dm_meta["version"] == version and doc_text
            and (dm_meta.get("review_reused") or REV.clean(ws, "doc-map"))
            and maps_pass_checks(ws, "doc")):
        entry = {k: dm_meta[k] for k in ("guides", "inventory")}
        saved.append(str(store.save("docs", version, dict(entry, text=doc_text))))
    return saved


def finish(ws: Path) -> None:
    """После агента: проверки документации, список скриншотов, сохранение проверенной разметки."""
    from . import checks as CHK
    ds = Dataset(str(ws / "sources"), out=str(ws))
    CHK.write_all(ds)
    for s in save_maps(ws, ds):
        log(f"разметка сохранена: {s}")


def cmd_skill(dataset: Optional[str], args) -> None:
    if not args.out:
        raise DatasetError("укажите рабочую папку: --out <папка>")
    ws = Path(args.out).expanduser().resolve()
    only = [x.strip() for x in (args.tasks or "").split(",") if x.strip()]
    if args.save_maps:
        if not (ws / "work" / "code-map" / "meta.json").is_file():
            raise DatasetError("для сохранения карт укажите подготовленную рабочую папку")
        saved = save_maps(ws, Dataset(str(ws / "sources"), out=str(ws)))
        if not saved:
            raise DatasetError("в рабочей папке нет проверенных карт для сохранения")
        for path in saved:
            log(f"разметка сохранена: {path}")
        return
    if (ws / "work" / "tasks.md").is_file() and (ws / "tools" / "pipeline").is_dir() and not args.force:
        ds = Dataset(str(ws / "sources"), out=str(ws))
        run_meta = ds.data_dir / "skill_run.json"
        selection = load_json(run_meta) if run_meta.is_file() else {"tasks": only}
        source = (Path(dataset) if Path(dataset).is_dir() else ds.base / P.INPUT_DIR / dataset) if dataset else None
        if ((args.product and args.product != ds.profile["name"]) or (args.release and args.release != ds.release)
                or (source and selection.get("source") and str(source.resolve()) != selection["source"])
                or (args.tasks is not None and only != selection["tasks"])):
            raise DatasetError("рабочая папка подготовлена для другого набора, продукта, релиза или списка задач; "
                               "укажите новую папку --out")
        only = selection["tasks"]
        log(f"рабочая папка уже подготовлена, навыки и скрипты обновлены: {ws}")
        install(ws, ds)
    else:
        prepare(dataset, ws, only, force=args.force, product=args.product, release=args.release)
    if args.prepare_only:
        log(f"откройте {ws} в агенте и попросите подготовить релиз по skills/release-docs/SKILL.md")
        return
    runner = Runner(ws, args.model, only)
    try:
        runner.run()
    except LLM.LimitError as e:
        raise DatasetError(f"исчерпан лимит модели ({e}). Запустите ту же команду после сброса лимита: пройденные этапы "
                           f"не повторяются (agent/stages.json)")
    finally:
        save_json(ws / "agent" / "audit.json", runner.totals())
    finish(ws)
    tot = runner.totals()
    save_json(ws / "agent" / "runtime.json", {"seconds": tot["seconds"], "backend": "claude", "model": args.model,
                                              "llm": {"calls": tot["turns"], "input": tot["input_tokens"],
                                                      "output": tot["output_tokens"], "cost_usd": tot["cost_usd"]}})
    log(f"агент: {tot['seconds']} с, ходов {tot['turns']}, ${tot['cost_usd']}, раунды проверки {tot['rounds']}")
    if tot["outside_paths"]:
        log(f"обращения за пределы рабочей папки: {len(tot['outside_paths'])} (agent/audit.json)")
    log(f"итог агента: {ws / 'work' / 'report.md'}")
