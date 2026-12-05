"""Шаги пайплайна. Запуск - через pipeline/cli.py:

    python3 -m pipeline collect 2.3.0     # сбор, отбор по правилам, файл проверки review.md
    python3 -m pipeline agent 2.3.0       # агент: задания, проверка ответов, внесение правок (после проверки review.md)
    python3 -m pipeline compare 2.3.0     # сравнение с документацией техписа

Все результаты пишутся в output/<набор>/.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List

from . import changelog as CL
from . import compare_view as CV
from . import docs as DOCS
from . import i18n_extract as I18N
from . import import_graph as IG
from . import jira as JIRA
from . import product as P
from . import profile as PROF
from . import tree_diff as TD
from . import units as U
from .common import load_json, log, read_text, save_json, save_text
from .layout import Dataset


def component_versions(ds: Dataset) -> List[Dict[str, str]]:
    v = ds.versions
    pr = ds.profile
    return [{"variable": pr["ui_version_label"], "regex": pr["ui_version_regex"], "component": pr["ui_component"],
             "old": v["ui_old"], "new": v["ui_new"]}]


def step_collect(ds: Dataset) -> None:
    data = ds.data_dir
    old, new = ds.slot(P.SLOT_CODE_OLD), ds.slot(P.SLOT_CODE_NEW)
    lower, upper = ds.versions["ui_old"], ds.versions["ui_new"]

    log("1/5 ченджлог")
    cl = CL.collect(new / PROF.app_changelog(ds.profile), lower, upper)
    cl["source"] = ds.rel(cl["source"])
    save_json(data / "01_changelog.json", cl)

    log("2/5 дифф кода")
    code = TD.diff_trees(old, new, ds.rules, data / "code" / "patches")
    code["old_root"], code["new_root"] = ds.rel(old), ds.rel(new)
    save_json(data / "02_code_diff.json", code)

    log("3/5 граф импортов (старая и новая версия)")
    entry = ds.rules["attribution"]["entry_dirs"]
    r_old = IG.reachable_from(old, entry)
    r_new = IG.reachable_from(new, entry)
    save_json(data / "02_reachability.json", {
        "entry_dirs": entry,
        "old_count": len(r_old["files"]), "new_count": len(r_new["files"]),
        "unresolved_old": r_old["unresolved_internal"], "unresolved_new": r_new["unresolved_internal"],
        "files": sorted(set(r_old["files"]) | set(r_new["files"])),
        # что в новой версии видно только в отдельной сборке (dev): записи списка изменений могли устареть
        "build_gates_new": IG.build_gates(new, r_new["files"], ds.rules["visibility"].get("build_gate_regex", []),
                                          skip=lambda f: TD.categorize(f, ds.rules) in ds.rules["visibility"]["invisible_categories"]),
    })

    log("4/5 строки интерфейса")
    rows_old = I18N.extract_tree(old, ds.rules)
    rows_new = I18N.extract_tree(new, ds.rules)
    locs = ds.rules["i18n"]["diff_locales"]
    full = I18N.diff_strings(rows_old, rows_new, locs)
    tr = ds.rules["i18n"]["app_translations_dir"]
    full["app_locale_dirs"] = {"old": I18N.locale_dirs(old, tr), "new": I18N.locale_dirs(new, tr)}
    # где используются новые и измененные тексты (изменение 7: тексты только для другого продукта)
    new_values = {loc: {x["value"] for x in full["locales"][loc]["added"]} for loc in locs}
    changed_keys = {(c["locale"], c["file"], c["key"]) for c in full["changed_same_key"]}
    wanted = [r for r in rows_new if r["locale"] in locs and
              (r["value"] in new_values[r["locale"]] or (r["locale"], r["file"], r["key"]) in changed_keys)]
    save_json(data / "03_i18n_usage.json", I18N.key_usage(new, wanted, ds.rules))
    save_json(data / "03_i18n_rows.json", {"old": rows_old, "new": rows_new})
    save_json(data / "03_i18n_diff.json", full)

    log("5/5 Jira")
    issues = JIRA.load_files(ds.jira_files())
    save_json(data / "04_jira.json", issues)


STALE_QUOTES = "«»\"“”„'"


def stale_texts(ds: Dataset, i18n_full: Dict[str, Any], rows: Dict[str, Any], code: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Названия, которых больше нет в интерфейсе, но которые упоминает документация (правило Е3).

    Берутся все тексты, которые были в интерфейсе предыдущей версии и исчезли в новой (или у того же ключа стали
    другими). К задачам поиск не привязан: устаревшее название - ошибка независимо от того, какая задача его убрала.
    В документации текст ищется дословно и в кавычках. Для каждого названия указаны файлы старого кода, где оно
    использовалось, и их патчи: по ним видно, что стоит на его месте теперь.
    """
    lang_of = ds.rules["i18n"]["doc_lang_of_locale"]
    base = ds.slot(P.SLOT_DOCS_OLD)
    by_path = {f["path"]: f for f in code["files"]}
    new_values: Dict[str, set] = {}
    for r in rows["new"]:
        new_values.setdefault(r["locale"], set()).add(r["value"])
    out: List[Dict[str, Any]] = []
    for loc, lang in lang_of.items():
        cand: Dict[str, Dict[str, Any]] = {}
        for x in i18n_full["locales"].get(loc, {}).get("removed", []):
            cand.setdefault(x["value"], {"where": list(x["where"]), "replacement": None})
        for c in i18n_full.get("changed_same_key", []):
            if c["locale"] == loc and c["old"] not in new_values.get(loc, set()):
                e = cand.setdefault(c["old"], {"where": [], "replacement": None})
                e["where"].append(f"{c['file']}::{c['key']}")
                e["replacement"] = c["new"]             # у того же ключа: замена известна точно
        root = DOCS.docs_root(base, lang)
        pages = {str(p.relative_to(root)): (read_text(p) or "").splitlines() for p in sorted(root.rglob("*.md"))
                 if P.RELEASE_NOTES_DIR not in p.relative_to(root).parts}
        found: Dict[str, List[Dict[str, Any]]] = {}
        for text in sorted(cand):
            if not (4 <= len(text) <= 80) or "$t(" in text or "{{" in text:
                continue
            rx = re.compile("[" + re.escape(STALE_QUOTES) + "]" + re.escape(text) + "[" + re.escape(STALE_QUOTES) + "]")
            hits = [{"file": f, "line": n, "text": line.strip()[:240]}
                    for f, lines in pages.items() for n, line in enumerate(lines, 1) if rx.search(line)]
            if hits:
                found[text] = hits
        wanted = [{"file": w.split("::")[0], "key": w.split("::", 1)[1]} for t in found for w in cand[t]["where"]]
        usage = I18N.key_usage(ds.slot(P.SLOT_CODE_OLD), wanted, ds.rules) if wanted else {}
        for text, hits in found.items():
            used = sorted({p for w in cand[text]["where"] for p in usage.get(w, [])})
            paths = sorted({w.split("::")[0] for w in cand[text]["where"]} | set(used))
            files = [{"path": p, "patch": by_path[p].get("patch"), "category": by_path[p]["category"], "status": by_path[p]["status"]}
                     for p in paths if p in by_path]
            out.append({"lang": lang, "locale": loc, "text": text, "replacement": cand[text]["replacement"],
                        "where": cand[text]["where"][:5], "used_in": used, "files": files, "mentions": hits[:20]})
    return out


def add_named_guides(ds, base, units):
    """Дополнить карту страниц разделами, прямо названными в задаче или списке изменений."""
    titles = []
    for lang in ds.langs:
        root = DOCS.docs_root(base, lang)
        for folder in ds.profile["guide_dirs"]:
            for page in sorted((root / folder).glob("*.md")):
                heading = re.search(r"^# (.+)$", read_text(page) or "", re.M)
                if not heading:
                    continue
                title = re.split(r"\s*\{", heading[1])[0].strip()
                quoted = re.search(r'["«]([^"»]+)["»]', title)
                title = (quoted[1] if quoted else title).strip().casefold()
                if len(title) >= 5:
                    titles.append((title, page.relative_to(root).as_posix()))
    for unit in units:
        if unit["decision"]["class_draft"]["value"] == "Д9":
            continue
        issue = unit.get("jira") or {}
        words = "\n".join([issue.get("summary") or "", issue.get("description") or "",
                           *(e["text"] for e in unit["entries"] if e["_flags"].get("significant"))]).casefold()
        existing = {c["doc"] for c in unit["doc_candidates"]}
        for title, page in titles:
            pattern = r"(?<!\w)" + re.escape(title) + r"(?!\w)"
            if " " not in title:
                # Одно слово может быть обычным существительным. Учитываем список, кавычки и явное название раздела.
                pattern = (r'(?:^\s*[-*•]\s*|["«]|(?:раздел|страниц)\w*\s+)'
                           + re.escape(title) + r'(?!\w)')
            if page not in existing and re.search(pattern, words, re.M):
                unit["doc_candidates"].append({"doc": page, "why": ["название раздела в источнике: " + title]})
                existing.add(page)


def step_classify(ds: Dataset) -> None:
    data = ds.data_dir
    cl = load_json(data / "01_changelog.json")
    code = load_json(data / "02_code_diff.json")
    reach_doc = load_json(data / "02_reachability.json")
    rows = load_json(data / "03_i18n_rows.json")
    i18n_full = load_json(data / "03_i18n_diff.json")
    jira = load_json(data / "04_jira.json")
    locs = ds.rules["i18n"]["diff_locales"]
    dirs = i18n_full.get("app_locale_dirs", {})
    locale_added = sorted(set(dirs.get("new", [])) - set(dirs.get("old", [])))

    units = U.build_units(cl, code, set(reach_doc["files"]), rows["old"], rows["new"],
                          lambda a, b: I18N.diff_strings(a, b, locs), locale_added, jira, ds.rules, ds.doc_map,
                          i18n_usage=load_json(data / "03_i18n_usage.json"))

    base = ds.slot(P.SLOT_DOCS_OLD)
    add_named_guides(ds, base, units)
    stale = stale_texts(ds, i18n_full, rows, code)

    # Д10: версии компонентов
    admin = []
    for cv in component_versions(ds):
        hits: Dict[str, List[Dict[str, Any]]] = {}
        for lang in ds.langs:
            root = DOCS.docs_root(base, lang)
            rx = re.compile(cv["regex"])                     # две группы: что перед версией и сама версия
            for p in sorted(root.rglob("*.md")):
                for i, line in enumerate((read_text(p) or "").splitlines(), 1):
                    m = rx.search(line)
                    if m:
                        cur = m.group(2)
                        hits.setdefault(lang, []).append({
                            "file": str(p.relative_to(root)), "line": i, "text": line.strip(), "current": cur,
                            "note": "ок, заменить на новое" if cur == cv["old"] else f"в базе {cur}, ожидалось {cv['old']} — расхождение языков"})
        admin.append({**cv, "doc_mentions": hits})

    unattr = U.unattributed_files(units, code)
    save_json(data / "05_units.json", {"release": ds.release, "units": units, "component_versions": admin,
                                      "unattributed_files": unattr})
    save_json(data / "05_stale_texts.json", stale)
    log(f"задач: {len(units)}, устаревших названий в документации: {len(stale)}")


def step_docs_index(ds: Dataset) -> None:
    idx = DOCS.index_docs(ds.slot(P.SLOT_DOCS_OLD), ds.langs)
    for d in idx.values():
        d["root"] = ds.rel(d["root"])
    save_json(ds.data_dir / "06_docs_index.json", idx)
    log("оглавление документации готово")


def step_workspace(ds: Dataset, force: bool) -> None:
    out = ds.result_dir
    made = DOCS.prepare_workspace(ds.slot(P.SLOT_DOCS_OLD), out, ds.langs, force=force)
    for m in made:
        log(f"рабочая копия документации: {m}")
    tpl = out / "screenshots.md"
    if force or not tpl.exists():
        save_text(tpl, "# Скриншоты к снятию\n\n| Файл доки | Картинка | Действие | Что снять | Задача | Языки |\n| --- | --- | --- | --- | --- | --- |\n")
    rep = out / "trace.md"
    if force or not rep.exists():
        save_text(rep, "# Трассировка: задача → правка\n\n| Задача | Язык | Файл | Что изменено | Правила |\n| --- | --- | --- | --- | --- |\n")


def step_reference(ds: Dataset) -> None:
    v = ds.versions
    d = DOCS.diff_docs(ds.slot(P.SLOT_DOCS_OLD), ds.slot(P.SLOT_DOCS_REFERENCE), ds.langs,
                       f"docs {v['docs_base_version']}", f"docs {ds.release}")
    DOCS.write_diff(d, ds.run_dir / P.OUT_REFERENCE, "reference_diff", f"Что техпис изменил в документации {ds.release}")
    log(f"изменения техписа: {ds.run_dir / P.OUT_REFERENCE}")


def step_compare(ds: Dataset) -> None:
    run, base, eta = ds.run_dir, ds.slot(P.SLOT_DOCS_OLD), ds.slot(P.SLOT_DOCS_REFERENCE)
    ws = ds.result_dir
    gen = DOCS.diff_docs(base, ws, ds.langs, "base", "generated", new_root_fn=DOCS.workspace_root)
    etd = DOCS.diff_docs(base, eta, ds.langs, "base", "reference")
    vs = DOCS.diff_docs(eta, ws, ds.langs, "reference", "generated", new_root_fn=DOCS.workspace_root)
    out_dir = run / P.OUT_COMPARE
    DOCS.write_diff(gen, out_dir, "generated_vs_base", "Что изменил пайплайн")
    DOCS.write_diff(vs, out_dir, "generated_vs_reference", "Чем результат отличается от документации техписа")

    L = [f"# Сравнение с документацией техписа {ds.release}\n"]
    summary: Dict[str, Any] = {}
    for lang in ds.langs:
        g = {f["path"] for f in gen["langs"][lang]["files"]}
        e = {f["path"] for f in etd["langs"][lang]["files"]}
        both, only_g, only_e = sorted(g & e), sorted(g - e), sorted(e - g)
        shots_path = ds.data_dir / "05_doc_checks.json"
        todo = [f"{x['file']}:{x['line']}" for x in (load_json(shots_path).get("screenshots", []) if shots_path.is_file() else [])
                if x["lang"] == lang]
        summary[lang] = {"both": both, "only_generated": only_g, "only_reference": only_e, "screenshot_todo": todo,
                         "reference_images_changed": [i["path"] for i in etd["langs"][lang]["images"]]}
        L.append(f"## {lang}\n")
        L.append(f"- Файлы, измененные и пайплайном, и техписом: {len(both)}: " + ", ".join(f"`{p}`" for p in both))
        L.append(f"- Только пайплайн: {len(only_g)}: " + ", ".join(f"`{p}`" for p in only_g))
        L.append(f"- Только техпис: {len(only_e)}: " + ", ".join(f"`{p}`" for p in only_e))
        L.append(f"- Скриншотов к проверке: {len(todo)}; картинок, замененных техписом: {len(summary[lang]['reference_images_changed'])}")
        L.append("")
    data = CV.build_data(base, ws, eta, ds.langs)
    from . import provenance
    records = provenance.write(ds)
    for lang, files in data.items():
        for f in files:
            page = f"docs/MD_{lang}/docs/{f['path']}"
            f["sources"] = [{"id": r["id"], "task": r["task"], "title": r["title"],
                             "start": (r["target"] or {}).get("start")}
                            for r in records if r["page"] == page]
    save_text(out_dir / "compare.html", CV.render_page(data, f"{ds.profile['title']} · релиз {ds.release}"))
    L.append("Страница сравнения в три колонки (было, техпис, стало): `compare.html`. "
             "Оценку качества текста ставят техпис и ПМ.\n")
    save_json(out_dir / "compare.json", summary)
    save_text(out_dir / "compare.md", "\n".join(L))
    log(f"сравнение: {out_dir / 'compare.html'}")
