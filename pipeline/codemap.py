"""Разметка кода продукта: модули, экраны, подписи интерфейса, связи и страницы документации.

Строится один раз на рабочую папку по новой версии кода. Досье задачи ссылается на карточки затронутых модулей,
поэтому агент получает полную картину модуля (где он на экране, какие подписи, кто его использует, где он описан в
документации), а не выдержки из diff.

Модуль - каталог кода с одной функцией: для слоев вида pages/features/entities/widgets/shared это каталог сразу под
слоем, иначе корень пакета. Экран - маршрут приложения: путь, компонент страницы, права. Модуль относится к экрану,
если он достижим по импортам из компонента страницы. Документация связывается с модулем по подписям интерфейса,
которые есть на странице документации.
"""

from __future__ import annotations

import re
from collections import Counter, deque
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from . import import_graph as IG
from .common import read_text

LAYERS = {"app", "pages", "widgets", "features", "entities", "shared", "processes", "components", "containers",
          "modules", "views", "screens", "layouts"}
ROUTE_TAG = re.compile(r"<(\w*Route)\b((?:[^<>]|=\{<[^>]*>\})*?)/?>", re.S)
ATTR_EXPR = re.compile(r"(\w+)=\{([^{}]*)\}")
ATTR_STR = re.compile(r"""(\w+)=["']([^"']*)["']""")
IMPORT_RE = re.compile(r"""import\s+(?:type\s+)?([\w$]+)?\s*,?\s*(?:\{([^}]*)\})?\s*from\s*['"]([^'"]+)['"]""", re.S)
LAZY_RE = re.compile(r"""(?:const|let)\s+(\w+)\s*=\s*(?:React\.)?lazy\(\s*\(\)\s*=>\s*import\(\s*['"]([^'"]+)['"]""")
ENV_RE = re.compile(r"(?:import\.meta\.env|process\.env)\.([A-Z][A-Z0-9_]+)|\b(__[A-Z][A-Z0-9_]+__)\b")
API_RE = re.compile(r"""['"`](/api/[^'"`\s]{2,80})['"`]""")
TEST_RE = re.compile(r"(\.test\.|\.spec\.|/__tests__/|/tests?/|/mocks?/|\.stories\.)")
MAX_LABELS = 80


def module_of(rel: str) -> str:
    parts = rel.split("/")
    for i in range(1, len(parts) - 1):
        if parts[i] in LAYERS:
            return "/".join(parts[:i + 2]) if len(parts) > i + 2 else "/".join(parts[:i + 1])
    return "/".join(parts[:2]) if len(parts) > 2 else rel


def split_large(files: List[str], limit: int = 40) -> Dict[str, str]:
    """Файл -> модуль. Модуль больше limit файлов делится по подкаталогам (пакет из нескольких страниц)."""
    mod = {f: module_of(f) for f in files}
    sizes = Counter(mod.values())
    for f, m in list(mod.items()):
        if sizes[m] > limit:
            rest = f[len(m) + 1:].split("/")
            if len(rest) > 1:
                mod[f] = m + "/" + rest[0]
    return mod


def slug(module: str) -> str:
    return module.replace("/", "__")


# ---------------------------------------------------------------- граф импортов

def _is_barrel(p: Path) -> bool:
    return p.stem == "index"


def graph(root: Path, entry_dirs: List[str]) -> Tuple[IG.Resolver, Dict[str, Set[str]]]:
    """Файлы, достижимые из приложения, и их импорты (пути относительно root). Именованный импорт из индексного файла
    пакета ведет к файлу, где имя определено: иначе один импорт тянет весь пакет и экраны модулей размываются."""
    root = root.resolve()
    res = IG.Resolver(root)
    edges: Dict[str, Set[str]] = {}
    queue: deque = deque()
    for ed in entry_dirs:
        d = root / ed
        if d.is_dir():
            queue.extend(p.resolve() for p in d.rglob("*") if p.is_file() and p.suffix in IG.CODE_EXT and "node_modules" not in p.parts)
    while queue:
        f = queue.popleft()
        rel = f.relative_to(root).as_posix()
        if rel in edges:
            continue
        edges[rel] = set()
        if f.suffix not in IG.CODE_EXT:
            continue
        src = IG.strip_comments(read_text(f) or "")
        targets: List[Path] = []
        named = set()
        for m in IMPORT_RE.finditer(src):
            tgt = res.resolve(m.group(3), f)
            names = [b.split(" as ")[0].strip() for b in (m.group(2) or "").split(",") if b.strip()]
            names = [n.replace("type ", "").strip() for n in names if n and not n.startswith("type ")]
            if tgt is None:
                continue
            named.add(m.group(3))
            if _is_barrel(tgt) and names and not m.group(1):
                for n in names:
                    d = _exported(res, root, tgt, n)
                    targets.append(d if d is not None else tgt)
            else:
                targets.append(tgt)
        for spec in IG.specs_of(src):
            if spec in named:
                continue
            tgt = res.resolve(spec, f)
            if tgt is not None:
                targets.append(tgt)
        for tgt in targets:
            if root not in tgt.parents:
                continue
            t = tgt.relative_to(root).as_posix()
            edges[rel].add(t)
            if t not in edges:
                queue.append(tgt)
    return res, edges


def closure(start: str, edges: Dict[str, Set[str]], limit: int = 4000, stop: Optional[Set[str]] = None) -> Set[str]:
    seen, queue = set(), deque([start])
    while queue and len(seen) < limit:
        f = queue.popleft()
        if f in seen or (stop and f in stop and f != start):
            continue
        seen.add(f)
        queue.extend(edges.get(f, ()))
    return seen


SHELL = "каркас приложения (все экраны)"
I18N_RE = re.compile(r"(^|/)(i18n|translations|locales?)(/|\.|$)")


# ---------------------------------------------------------------- экраны

def route_constants(root: Path, app_dir: str) -> Dict[str, str]:
    """routes.a.b -> '/path' из файлов routes.* приложения (вложенный объект строк)."""
    out: Dict[str, str] = {}
    for f in sorted((root / app_dir).rglob("routes.*")):
        if f.suffix not in IG.CODE_EXT:
            continue
        text = IG.strip_comments(read_text(f) or "")
        m = re.search(r"export\s+const\s+(\w+)\s*=\s*\{", text)
        if not m:
            continue
        stack = [m.group(1)]
        for tok in re.finditer(r"(\w+)\s*:\s*\{|(\w+)\s*:\s*['\"`]([^'\"`]+)['\"`]|\}", text[m.end():]):
            if tok.group(1):
                stack.append(tok.group(1))
            elif tok.group(2):
                out[".".join(stack + [tok.group(2)])] = tok.group(3)
            else:
                stack.pop()
                if not stack:
                    break
    return out


_TEXT: Dict[Path, str] = {}


def _code(f: Path) -> str:
    if f not in _TEXT:
        _TEXT[f] = IG.strip_comments(read_text(f) or "")
    return _TEXT[f]


def _exported(res: IG.Resolver, root: Path, f: Path, name: str, depth: int = 0) -> Optional[Path]:
    """Файл, где определен экспорт name: идет по реэкспортам index-файлов."""
    if depth > 5 or f is None:
        return f
    text = _code(f)
    if re.search(r"export\s+(?:default\s+)?(?:async\s+)?(?:function|const|class|let)\s+" + re.escape(name) + r"\b", text):
        return f
    for m in re.finditer(r"export\s*\{([^}]*)\}\s*from\s*['\"]([^'\"]+)['\"]", text):
        names = [x.strip().split(" as ") for x in m.group(1).split(",") if x.strip()]
        for parts in names:
            if parts[-1].strip() == name:
                tgt = res.resolve(m.group(2), f)
                inner = parts[0].strip()
                return _exported(res, root, tgt, name if inner == "default" else inner, depth + 1) if tgt else f
    for m in re.finditer(r"export\s*\*\s*from\s*['\"]([^'\"]+)['\"]", text):
        tgt = res.resolve(m.group(1), f)
        if tgt:
            found = _exported(res, root, tgt, name, depth + 1)
            if found and found != tgt or (found and re.search(r"\b" + re.escape(name) + r"\b", _code(found))):
                return found
    return f


def screens(root: Path, app_dir: str, res: IG.Resolver, edges: Dict[str, Set[str]], gates: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    root = root.resolve()
    consts = route_constants(root, app_dir)
    gate_lines = {(g["path"], g["line"]) for g in gates}
    out = []
    for rel in sorted(edges):
        if not rel.startswith(app_dir + "/") or Path(rel).suffix not in IG.CODE_EXT or TEST_RE.search(rel):
            continue
        raw = read_text(root / rel) or ""
        if "Route" not in raw:
            continue
        text = re.sub(r"\{/\*.*?\*/\}", lambda m: "\n" * m.group().count("\n"), raw, flags=re.S)
        imports: Dict[str, Tuple[str, str]] = {}
        for m in IMPORT_RE.finditer(text):
            if m.group(1):
                imports[m.group(1)] = (m.group(3), "default")
            for part in (m.group(2) or "").split(","):
                bits = [b.strip() for b in part.split(" as ") if b.strip()]
                if bits:
                    imports[bits[-1]] = (m.group(3), bits[0])
        for m in LAZY_RE.finditer(text):
            imports[m.group(1)] = (m.group(2), "default")
        for m in ROUTE_TAG.finditer(text):
            attrs = dict(ATTR_STR.findall(m.group(2)))
            attrs.update({k: v.strip() for k, v in ATTR_EXPR.findall(m.group(2))})
            el = re.search(r"element=\{<\s*(\w+)", m.group(2))
            comp = attrs.get("component") or attrs.get("Component") or (el.group(1) if el else "")
            path = attrs.get("path", "")
            if not path or not comp:
                continue
            path = consts.get(path, path)
            line = text[:m.start()].count("\n") + 1
            before = text[max(0, m.start() - 200):m.start()]
            dev = bool(re.search(r"env\.DEV\s*&&\s*\(?\s*$", before)) or any((rel, l) in gate_lines for l in range(line - 2, line + 1))
            names = [comp.split(".")[0]]
            if names[0] not in imports:                                # компонент объявлен в том же файле:
                body = re.search(r"(?:function\s+|const\s+)" + re.escape(names[0]) + r"\b(.*?)(?=\n(?:function|const|export|class)\s|\Z)",
                                 text, re.S)                           # точки входа - компоненты из его тела
                names = [n for n in re.findall(r"<([A-Z]\w*)", body.group(1))] if body else []
            entries = []
            for n in names:
                if n not in imports:
                    continue
                spec, orig = imports[n]
                tgt = res.resolve(spec, root / rel)
                if tgt:
                    found = _exported(res, root, tgt, n if orig == "default" else orig)
                    if found and root in found.parents:
                        entries.append(found.relative_to(root).as_posix())
            out.append({"path": path, "component": comp, "file": entries[0] if entries else None, "entries": entries,
                        "router": f"{rel}:{line}", "auth": attrs.get("authRule", ""), "dev_only": dev})
    return out


# ---------------------------------------------------------------- подписи и документация

def label_ok(v: str) -> bool:
    return bool(v) and 3 <= len(v) <= 80 and not v.startswith("$t(") and "{{" not in v and len(v.split()) <= 8


def doc_hits(labels: List[str], pages: Dict[str, str], top: int = 4) -> List[Dict[str, Any]]:
    """Страницы документации, где встречаются подписи модуля: по числу разных подписей."""
    scored = []
    for page, text in pages.items():
        hit = [l for l in labels if re.search(r"(?<!\w)" + re.escape(l) + r"(?!\w)", text)]
        long_hit = any(len(l.split()) >= 2 for l in hit)
        if len(hit) >= 2 or long_hit:
            scored.append({"page": page, "labels": hit[:8], "count": len(hit)})
    scored.sort(key=lambda x: -x["count"])
    return scored[:top]


def build(old_root: Path, new_root: Path, app_dir: str, entry_dirs: List[str], i18n_rows: List[Dict[str, str]],
          locmap: Dict[str, str], usage: Dict[str, List[str]], docs: Dict[str, Dict[str, str]],
          gates: List[Dict[str, Any]]) -> Dict[str, Any]:
    new_root = new_root.resolve()
    res, edges = graph(new_root, entry_dirs)
    files = sorted(f for f in edges if not TEST_RE.search(f))
    mod_of = split_large(files)

    def module(f: str) -> str:
        return mod_of.get(f) or module_of(f)
    mods: Dict[str, Dict[str, Any]] = {}
    for f in files:
        m = mods.setdefault(module(f), {"files": [], "imports": set(), "used_by": set(), "env": set(), "api": set()})
        m["files"].append(f)
    for f in files:
        a = module(f)
        for t in edges[f]:
            b = module(t)
            if b != a and b in mods:
                mods[a]["imports"].add(b)
                mods[b]["used_by"].add(a)
        if Path(f).suffix in IG.CODE_EXT:
            text = read_text(new_root / f) or ""
            for e in ENV_RE.findall(text):
                mods[a]["env"].add(e[0] or e[1])
            mods[a]["api"].update(API_RE.findall(text))
    # подписи: определенные в модуле и используемые его файлами
    values: Dict[Tuple[str, str], Dict[str, str]] = {}
    for r in i18n_rows:
        lang = locmap.get(r["locale"])
        if lang in ("rus", "eng"):
            values.setdefault((r["file"], r["key"]), {})[lang] = r["value"]
    defined: Dict[str, Set[Tuple[str, str]]] = {}
    for k in values:
        m = module(k[0])
        if m in mods:
            defined.setdefault(m, set()).add(k)
    used: Dict[str, Set[Tuple[str, str]]] = {}
    for ref, users in usage.items():
        file, _, key = ref.partition("::")
        for u in users:
            m = module(u)
            if m in mods and (file, key) in values:
                used.setdefault(m, set()).add((file, key))
    sc = screens(new_root, app_dir, res, edges, gates)
    on_screen: Dict[str, List[str]] = {}
    for s in sc:
        s["module"] = module(s["file"]) if s["file"] else ""
        reach: Set[str] = set()
        for e in s["entries"]:
            if e in edges:
                reach |= closure(e, edges)
        for m in sorted({module(f) for f in reach}):
            on_screen.setdefault(m, [])
            if s["path"] not in on_screen[m]:
                on_screen[m].append(s["path"])
    # каркас: то, что приложение показывает вокруг страниц (навигация, тема, язык), без самих страниц
    routers = {s["router"].rsplit(":", 1)[0] for s in sc}
    stop = routers | {e for s in sc for e in s["entries"]} | {f for f in edges if I18N_RE.search(f)}
    shell: Set[str] = set()
    for f in edges:
        if f.startswith(app_dir + "/") and f not in stop and "/app/" in f and not TEST_RE.search(f) and not I18N_RE.search(f):
            shell |= closure(f, edges, stop=stop)
    for m in sorted({module(f) for f in shell}):
        on_screen.setdefault(m, [])
        if SHELL not in on_screen[m]:
            on_screen[m].insert(0, SHELL)
    en_pages, ru_pages = docs.get("eng", {}), docs.get("rus", {})
    out_mods = {}
    for name, m in sorted(mods.items()):
        keys = sorted(defined.get(name, set()) | used.get(name, set()))
        labels = [{"file": k[0], "key": k[1], "en": values[k].get("eng", ""), "ru": values[k].get("rus", ""),
                   "own": k in defined.get(name, set())} for k in keys]
        en_l = sorted({l["en"] for l in labels if label_ok(l["en"])}, key=len, reverse=True)
        ru_l = sorted({l["ru"] for l in labels if label_ok(l["ru"])}, key=len, reverse=True)
        out_mods[name] = {
            "files": m["files"], "new": not (old_root / name).exists(), "imports": sorted(m["imports"]),
            "used_by": sorted(m["used_by"]), "env": sorted(m["env"]), "api": sorted(m["api"])[:30],
            "screens": on_screen.get(name, []), "labels": labels,
            "docs_eng": doc_hits(en_l, en_pages), "docs_rus": doc_hits(ru_l, ru_pages),
        }
    return {"app_dir": app_dir, "screens": sc, "modules": out_mods, "file_module": mod_of}


# ---------------------------------------------------------------- Markdown и хранение

DESC_START, DESC_END = "<!-- описание: начало -->", "<!-- описание: конец -->"
TODO = "(не размечено)"
CHANGED_NOTE = "> Модуль изменился в этом релизе: сверь описание с кодом и обнови его."


def _cell(x: Any) -> str:
    return str(x).replace("|", "\\|").replace("\n", " ")


def _screens_text(paths: List[str], limit: int = 6) -> str:
    if not paths:
        return "-"
    if len(paths) > limit:
        return f"общий модуль: {len(paths)} экранов ({', '.join(paths[:3])}, ...)"
    return ", ".join(paths)


def _docs_text(hits: List[Dict[str, Any]]) -> str:
    return ", ".join(f"{h['page']} ({h['count']})" for h in hits) or "-"


def card_path(name: str) -> str:
    return f"work/code-map/modules/{slug(name)}.md"


def kinds(cm: Dict[str, Any]) -> Dict[str, str]:
    """feature - модуль со своими подписями или страница экрана: описывается подробно; service - служебный."""
    entry = {s["module"] for s in cm["screens"] if s.get("module")}
    return {n: "feature" if n in entry or any(l["own"] for l in m["labels"]) else "service" for n, m in cm["modules"].items()}


def read_desc(text: Optional[str]) -> Optional[str]:
    if not text or DESC_START not in text or DESC_END not in text:
        return None
    body = text.split(DESC_START, 1)[1].split(DESC_END, 1)[0].strip()
    body = body.replace(CHANGED_NOTE, "").strip()
    return body if body and body != TODO else None


def module_md(name: str, m: Dict[str, Any], desc: str, kind: str) -> str:
    L = [f"# Модуль `{name}`", "", f"Тип: {'функциональный' if kind == 'feature' else 'служебный'}.", "",
         "## Описание", "", DESC_START, desc, DESC_END, "",
         "## Факты (собраны кодом, не правятся)", ""]
    L.append(f"- Новый в этой версии: {'да' if m['new'] else 'нет'}")
    L.append(f"- Экраны: {_screens_text(m['screens'], 12)}")
    if m["imports"]:
        L.append("- Использует модули: " + ", ".join(f"`{x}`" for x in m["imports"][:30]))
    if m["used_by"]:
        L.append("- Используется в модулях: " + ", ".join(f"`{x}`" for x in m["used_by"][:30]))
    if m["env"]:
        L.append("- Переменные окружения и флаги: " + ", ".join(f"`{x}`" for x in m["env"]))
    if m["api"]:
        L.append("- Адреса API: " + ", ".join(f"`{x}`" for x in m["api"]))
    L.append("")
    for lang, key in (("EN", "docs_eng"), ("RU", "docs_rus")):
        if m[key]:
            L += [f"### Документация {lang}: страницы с подписями модуля", ""]
            L += [f"- `{h['page']}`: {h['count']} подписей: " + "; ".join(f'"{x}"' for x in h["labels"]) for h in m[key]] + [""]
    own = [l for l in m["labels"] if l["own"]]
    other = [l for l in m["labels"] if not l["own"]]
    for head, rows in (("Подписи, определенные в модуле", own), ("Подписи других модулей, которые использует модуль", other)):
        if rows:
            L += [f"### {head}", "", "| Ключ | EN | RU |", "| --- | --- | --- |"]
            L += [f"| {_cell(l['key'])} | {_cell(l['en'])} | {_cell(l['ru'])} |" for l in rows[:MAX_LABELS]]
            if len(rows) > MAX_LABELS:
                L.append(f"| ... | еще {len(rows) - MAX_LABELS} | |")
            L.append("")
    L += ["### Файлы", ""] + [f"- `{f}`" for f in m["files"]]
    return "\n".join(L).rstrip() + "\n"


def overview_md(cm: Dict[str, Any], title: str, kind: Dict[str, str]) -> str:
    L = [f"# Карта кода: {title}", "",
         "Построена по новой версии кода. Модуль - каталог с одной функцией, карточка: `work/code-map/modules/<путь модуля, / заменен на __>.md`.",
         "Экраны модуля - маршруты, с которых он достижим по импортам. Документация - страницы, где встречаются подписи модуля.", "",
         "## Функции продукта", "", DESC_START, cm.get("features_desc") or TODO, DESC_END, ""]
    L += ["## Экраны", "", "| Путь | Компонент | Модуль | Права | Только для разработки | Где задан |", "| --- | --- | --- | --- | --- | --- |"]
    for s in cm["screens"]:
        L.append(f"| `{s['path']}` | {s['component']} | `{s.get('module') or '-'}` | {s['auth'] or '-'} | "
                 f"{'да' if s['dev_only'] else 'нет'} | {s['router']} |")
    L += ["", "## Модули", "", "| Модуль | Тип | Новый | Файлов | Экраны | Документация EN (подписей) |", "| --- | --- | --- | --- | --- | --- |"]
    for name, m in cm["modules"].items():
        L.append(f"| `{name}` | {'функц.' if kind[name] == 'feature' else 'служ.'} | {'да' if m['new'] else ''} | {len(m['files'])} | "
                 f"{_cell(_screens_text(m['screens'], 3))} | {_cell(_docs_text(m['docs_eng']))} |")
    rev: Dict[str, List[str]] = {}
    for name, m in cm["modules"].items():
        for h in m["docs_eng"]:
            rev.setdefault(h["page"], []).append(name)
    L += ["", "## Страницы документации и модули", ""]
    L += [f"- `{p}`: " + ", ".join(f"`{x}`" for x in sorted(ms)) for p, ms in sorted(rev.items())]
    env: Dict[str, List[str]] = {}
    for name, m in cm["modules"].items():
        for e in m["env"]:
            env.setdefault(e, []).append(name)
    if env:
        L += ["", "## Переменные окружения и флаги сборки", ""]
        L += [f"- `{e}`: " + ", ".join(f"`{x}`" for x in ms) for e, ms in sorted(env.items())]
    return "\n".join(L).rstrip() + "\n"


def write_map(cm: Dict[str, Any], out: Path, title: str, meta: Dict[str, Any], stored: Optional[Dict[str, Any]],
              changed: Set[str]) -> Dict[str, Any]:
    """Пишет карту в out: обзор, карточки, состояние. Описания из сохраненной разметки переносятся: для модулей без
    изменений как есть, для измененных с пометкой сверить. Возвращает состояние модулей."""
    kind = kinds(cm)
    old_features = stored.get("overview") if stored else None
    descriptions = stored.get("descriptions", {}) if stored else {}
    cm["features_desc"] = old_features
    (out / "modules").mkdir(parents=True, exist_ok=True)
    states: Dict[str, str] = {}
    for name, m in cm["modules"].items():
        old = descriptions.get(name)
        if old and name not in changed:
            states[name], desc = "kept", old
        elif old:
            states[name], desc = "changed", CHANGED_NOTE + "\n\n" + old
        else:
            states[name], desc = "new", TODO
        (out / "modules" / f"{slug(name)}.md").write_text(module_md(name, m, desc, kind[name]), encoding="utf-8")
    (out / "README.md").write_text(overview_md(cm, title, kind), encoding="utf-8")
    todo = [n for n, s in states.items() if s != "kept"]
    L = [f"# Разметка кода: состояние", "",
         f"Репозиторий `{meta['repo']}`, приложение `{meta['app']}`, версия {meta['version']}. "
         f"Сохраненная разметка: {meta.get('stored_version') or 'нет, репозиторий размечается впервые'}.", "",
         f"- Разметить (новые модули): {sum(1 for s in states.values() if s == 'new')}",
         f"- Обновить (изменились в релизе): {sum(1 for s in states.values() if s == 'changed')}",
         f"- Перенесены без изменений: {sum(1 for s in states.values() if s == 'kept')}",
         f"- Обзор «Функции продукта»: {'есть' if old_features else 'написать'}", ""]
    if meta.get("review_all"):
        L += ["Черновые описания перенесены для этой версии. Смысловой сверке подлежат все карточки и обзор.", ""]
    if todo:
        L += ["## К разметке", "", "| Карточка | Тип | Состояние | Экраны |", "| --- | --- | --- | --- |"]
        for n in sorted(todo, key=lambda x: (kind[x] != "feature", x)):
            L.append(f"| `{card_path(n)}` | {'функц.' if kind[n] == 'feature' else 'служ.'} | "
                     f"{'новый' if states[n] == 'new' else 'изменился'} | {_cell(_screens_text(cm['modules'][n]['screens'], 3))} |")
    removed = meta.get("changes", {}).get("removed", [])
    if removed:
        L += ["", "## Удаленные модули", ""] + [f"- `{name}`" for name in removed]
        L += ["", "Сверь, остались ли эти функции в обзоре продукта и где они теперь реализованы."]
    (out / "status.md").write_text("\n".join(L).rstrip() + "\n", encoding="utf-8")
    (out / "meta.json").write_text(__import__("json").dumps(dict(meta, states=states, kinds=kind), ensure_ascii=False, indent=1),
                                   encoding="utf-8")
    return states


def undescribed(out: Path) -> List[str]:
    """Модули к разметке, у которых описание не написано или не обновлено после изменения."""
    import json
    meta = json.loads(read_text(out / "meta.json") or "{}")
    left = []
    for name, state in (meta.get("states") or {}).items():
        if state == "kept":
            continue
        text = read_text(out / "modules" / f"{slug(name)}.md") or ""
        raw = text.split(DESC_START, 1)[1].split(DESC_END, 1)[0].strip() if DESC_START in text and DESC_END in text else ""
        if raw in ("", TODO) or CHANGED_NOTE in raw:
            left.append(name)
    readme = read_text(out / "README.md") or ""
    if DESC_START in readme and readme.split(DESC_START, 1)[1].split(DESC_END, 1)[0].strip() in ("", TODO):
        left.append("README.md")
    return left


def task_section(files: List[str], cm: Dict[str, Any]) -> List[str]:
    """Раздел досье задачи: модули затронутых файлов со ссылками на карточки."""
    fm = cm.get("file_module") or {}
    mods = Counter(fm.get(f) or module_of(f) for f in files)
    rows = []
    for name, n in mods.most_common():
        m = cm["modules"].get(name)
        if not m:
            continue
        rows.append(f"| `{card_path(name)}` | {n} | {'да' if m['new'] else 'нет'} | {_cell(_screens_text(m['screens'], 4))} | "
                    f"{_cell(_docs_text(m['docs_eng']))} |")
    if not rows:
        return []
    return ["## Где это в продукте", "",
            "Карточки модулей задачи: описание модуля, подписи, экраны, связанные модули и страницы документации. Прочитай их.", "",
            "| Карточка модуля | Файлов задачи | Новый модуль | Экраны | Документация EN (подписей) |",
            "| --- | --- | --- | --- | --- |", *rows, ""]


def repo_id(root: Path) -> str:
    """Имя репозитория: name корневого package.json, иначе имя папки без версии."""
    import json
    try:
        name = json.loads(read_text(root / "package.json") or "{}").get("name") or ""
    except ValueError:
        name = ""
    name = name or re.sub(r"[@_-]?v?\d+(\.\d+)+.*$", "", root.name)
    return re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-").lower() or "repo"
