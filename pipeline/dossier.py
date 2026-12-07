"""Досье задачи: все, что нужно модели для решения и английского черновика, собранное кодом за один проход.

Досье содержит записи чейнджлога всех версий релиза, Jira, изменения подписей интерфейса по ключам (EN и RU рядом),
ключевые строки кода, факты сборки (что видно только в dev), подсказки правил и разделы английских страниц руководства,
где изменение, вероятнее всего, описывается. Страницы ищутся по словам задачи в обоих языках: заголовки RU и EN идут в
одном порядке, поэтому раздел, найденный по русским словам, берется из английской страницы под тем же номером.
"""

from __future__ import annotations

import json
import math
import posixpath
import re
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import docs as DOCS
from . import product as P
from .common import load_json, read_text

HEAD_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
CODE_HINT = re.compile(r"<[A-Z]\w+|label|title|placeholder|tooltip|disabled|required|route|path:|permission|authRule|"
                       r"navigate|onClick|filter|sort|default|max|min|t\(['\"`]", re.I)
DEV_WORDS = re.compile(r"\bdev\b|dev-|гейт|feature.?flag|только в dev|production|всех сборках", re.I)
SECTION_CHARS = 3500
MAX_UI = 30
MAX_CODE_LINES = 60
MAX_PAGES = 3


def terms(text: str) -> List[str]:
    return [w[:6] for w in re.findall(r"[^\W\d_]{3,}", text.casefold())]


# ---------------------------------------------------------------- страницы

class Page:
    """Страница руководства, разбитая на разделы по заголовкам."""

    def __init__(self, path: str, text: str):
        self.path, self.text = path, text
        self.lines = text.splitlines()
        heads = [i for i, l in enumerate(self.lines) if HEAD_RE.match(l)]
        starts = sorted(set([0, *heads, len(self.lines)]))
        self.sections = [(a, b) for a, b in zip(starts, starts[1:])]
        self.title = next((HEAD_RE.match(l).group(2) for l in self.lines if l.startswith("# ")), path)
        self.title = re.sub(r"\s*\{[^}]*\}\s*$", "", self.title)

    def outline(self, max_level: int = 3) -> List[str]:
        out = []
        for i, l in enumerate(self.lines):
            m = HEAD_RE.match(l)
            if m and len(m.group(1)) <= max_level:
                out.append(f"{i + 1}: {l.strip()}")
        return out[:30]

    def excerpt(self, n: int, focus: Optional[set] = None) -> Dict[str, Any]:
        a, b = self.sections[n]
        if sum(len(l) + 1 for l in self.lines[a:b]) > SECTION_CHARS:
            best = a
            if focus:
                best = max(range(a, b), key=lambda i: len(set(terms(self.lines[i])) & focus))
            lo, hi = best, best + 1
            while (lo > a or hi < b) and sum(len(l) + 1 for l in self.lines[max(a, lo - 1):min(b, hi + 1)]) <= SECTION_CHARS:
                lo, hi = max(a, lo - 1), min(b, hi + 1)
            a, b = lo, hi
        return {"from_line": a + 1, "text": "\n".join(self.lines[a:b])}


class Library:
    """Страницы руководства обоих языков и вес слов (редкое слово значит больше)."""

    def __init__(self, result_dir: Path, guide_dirs: List[str]):
        self.pages: Dict[str, Dict[str, Page]] = {}
        for lang in ("rus", "eng"):
            root = result_dir / f"MD_{lang}" / "docs"
            for d in guide_dirs:
                for p in sorted((root / d).rglob("*.md")) if (root / d).is_dir() else []:
                    rel = p.relative_to(root).as_posix()
                    self.pages.setdefault(rel, {})[lang] = Page(rel, read_text(p) or "")
            for rel in [k for k, pp in self.pages.items() if lang in pp]:      # файлы, подключаемые в страницы: часть их текста
                for inc in DOCS.INCLUDE_RE.findall(self.pages[rel][lang].text):
                    q = posixpath.normpath(posixpath.join(posixpath.dirname(rel), inc))
                    if lang not in self.pages.get(q, {}) and (root / q).is_file():
                        self.pages.setdefault(q, {})[lang] = Page(q, read_text(root / q) or "")
        self.idf: Dict[str, Dict[str, float]] = {}
        for lang in ("rus", "eng"):
            df: Counter = Counter()
            n = 0
            for pp in self.pages.values():
                pg = pp.get(lang)
                if not pg:
                    continue
                for a, b in pg.sections:
                    n += 1
                    df.update(set(terms("\n".join(pg.lines[a:b]))))
            self.idf[lang] = {t: math.log((n + 1) / (c + 0.5)) for t, c in df.items()}

    def score(self, lang: str, page: Page, query: set) -> List[Tuple[float, int]]:
        idf = self.idf[lang]
        out = []
        for n, (a, b) in enumerate(page.sections):
            body = set(terms("\n".join(page.lines[a:b])))
            head = set(terms(page.lines[a])) if a < len(page.lines) else set()
            s = sum(idf.get(t, 0) for t in query & body) + sum(idf.get(t, 0) for t in query & head)
            out.append((s / (1 + len(body)) ** 0.15, n))
        return out

    def find(self, ru_query: set, en_query: set, boost: List[str]) -> List[Dict[str, Any]]:
        """Страницы и номера разделов, где вероятнее всего описано изменение."""
        ranked = []
        for path, pp in self.pages.items():
            if "eng" not in pp:
                continue
            per: Dict[int, float] = {}
            for lang, q in (("rus", ru_query), ("eng", en_query)):
                if pp.get(lang) and q:
                    for s, n in self.score(lang, pp[lang], q):
                        per[n] = per.get(n, 0) + s
            if not per:
                continue
            best = sorted(per.items(), key=lambda x: -x[1])
            total = best[0][1] + (3.0 if path in boost else 0)
            ranked.append((total, path, [n for n, s in best[:2] if s > 0] or [best[0][0]]))
        ranked.sort(key=lambda x: -x[0])
        top = [r for r in ranked if r[1] in boost][:2]
        top += [r for r in ranked if r not in top][:MAX_PAGES - len(top)]
        return [{"path": p, "sections": secs, "score": round(s, 2)} for s, p, secs in top if s > 0]


# ---------------------------------------------------------------- подписи интерфейса

def i18n_index(rows: List[Dict[str, Any]], locmap: Dict[str, str]) -> Dict[Tuple[str, str], Dict[str, str]]:
    out: Dict[Tuple[str, str], Dict[str, str]] = {}
    for r in rows:
        lang = locmap.get(r["locale"])
        if lang in ("rus", "eng"):
            out.setdefault((r["file"], r["key"]), {})[lang] = r["value"]
    return out


def clean(v: Optional[str]) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", v or "")).strip()


def ui_changes(files: List[str], old: Dict, new: Dict) -> List[Dict[str, str]]:
    """Подписи в файлах переводов задачи: добавленные, измененные, удаленные (по ключу, EN и RU рядом)."""
    fs = set(files)
    out = []
    for k in sorted(set(old) | set(new)):
        if k[0] not in fs:
            continue
        a, b = old.get(k, {}), new.get(k, {})
        if a == b:
            continue
        state = "added" if not a else "removed" if not b else "changed"
        row = {"key": k[1], "state": state, "en": clean(b.get("eng")), "ru": clean(b.get("rus"))}
        if state == "changed":
            row.update(en_old=clean(a.get("eng")), ru_old=clean(a.get("rus")))
        if state == "removed":
            row.update(en=clean(a.get("eng")), ru=clean(a.get("rus")))
        out.append({k2: v[:160] for k2, v in row.items() if v})
    return out[:MAX_UI]


def screen_labels(files: List[str], new: Dict, changed: List[Dict[str, str]], limit: int = 40) -> List[Dict[str, str]]:
    """Остальные подписи небольших файлов переводов задачи: как называются элементы того же экрана."""
    seen = {x["key"] for x in changed}
    out = []
    for f in files:
        keys = [k for k in new if k[0] == f]
        if not keys or len(keys) > 80:
            continue
        for k in sorted(keys):
            v = new[k]
            if k[1] not in seen and clean(v.get("eng")) and len(clean(v.get("eng"))) <= 80:
                out.append({"key": k[1], "en": clean(v.get("eng")), "ru": clean(v.get("rus"))})
    return out[:limit]


def term_pairs(new: Dict, ru_docs: str) -> Dict[str, List[str]]:
    """Словарь подписей EN -> варианты RU по одному ключу. Варианты упорядочены по тому, как часто они встречаются в
    русской документации: принятый в руководстве перевод идет первым."""
    out: Dict[str, set] = {}
    for v in new.values():
        en, ru = clean(v.get("eng")), clean(v.get("rus"))
        if en and ru and len(en) <= 80 and len(ru) <= 100 and "{" not in en:
            out.setdefault(en, set()).add(ru)
    low = ru_docs.casefold()
    return {en: sorted(rus, key=lambda r: (-low.count(r.casefold()), r))[:3] for en, rus in sorted(out.items())}


def pairs_for(pairs: Dict[str, List[str]], text: str, limit: int = 40) -> List[Dict[str, Any]]:
    hay = text.casefold()
    hits = [en for en in pairs if len(en) > 2 and re.search(r"(?<!\w)" + re.escape(en.casefold()) + r"(?!\w)", hay)]
    hits.sort(key=len, reverse=True)
    return [{"en": en, "ru": pairs[en][0], **({"other_variants": pairs[en][1:]} if len(pairs[en]) > 1 else {})} for en in hits[:limit]]


# ---------------------------------------------------------------- код

COMMENT_RE = re.compile(r"^\s*(//|/\*|\*|#)\s*\S+(\s+\S+){2,}")
NOISE_RE = re.compile(r"^\s*(import\b|export\s+\*|\}|\)|\]|;|//\s*eslint|/\*\s*eslint)|^\s*$")
FORMAT_RE = re.compile(r"JSON\.parse|typeof\s|\.test\(|[<>]=?\s*\d|===?\s*['\"\d]|\bdefault\b|\bmax\w*|\bmin\w*|"
                       r"\brequired\b|\bvalidat|\bconfig\b|\benv\b|import\.meta\.env|process\.env", re.I)


def _ident_words(line: str) -> set:
    """Слова идентификаторов строки кода: camelCase и snake_case разбиваются на части."""
    parts = re.findall(r"[A-Za-z][a-z]+|[A-Z]{2,}(?![a-z])|[а-яё]{3,}", line)
    return {w.casefold()[:6] for w in parts if len(w) >= 3}


def code_lines(unit: Dict[str, Any], data_dir: Path, limit: int = MAX_CODE_LINES, per_file: int = 20) -> List[str]:
    """Самые содержательные строки патчей исходников задачи. Строка ценится, если это комментарий с пояснением,
    подпись или разметка интерфейса (CODE_HINT), условие, проверка или формат настройки (FORMAT_RE), и если ее
    идентификаторы совпадают со словами задачи (Jira, чейнджлог). Бюджет делится между всеми файлами задачи по кругу,
    чтобы файл с форматом настройки или правилом не терялся за первыми файлами."""
    files = [f for f in unit["files"] if f.get("relevant") and f.get("patch") and f["category"] == "source"]
    files.sort(key=lambda f: (not f.get("reachable_from_app"), f["path"]))
    jira = unit.get("jira") or {}
    task_words = _ident_words(" ".join([jira.get("summary") or "", jira.get("description") or ""] + [e["text"] for e in unit["entries"]]))
    task_words |= {w.casefold()[:6] for w in re.findall(r"[A-Za-z]{3,}", " ".join(e["text"] for e in unit["entries"]))}
    ranked: List[Tuple[str, List[str]]] = []
    for f in files[:24]:
        text = read_text(data_dir / "code" / f["patch"]) or ""
        scored = []
        for n, l in enumerate(text.splitlines()):
            if l[:1] not in "+-" or l.startswith(("+++", "---")):
                continue
            body = l[1:]
            if NOISE_RE.search(body) or len(body.strip()) < 6:
                continue
            s = (3 if COMMENT_RE.search(body) else 0) + (2 if CODE_HINT.search(body) else 0) + (2 if FORMAT_RE.search(body) else 0)
            s += min(3, len(_ident_words(body) & task_words))
            s += 0 if l[0] == "+" else -1                   # удаленные строки ценнее как контекст, чем как факт
            if s >= 2:
                scored.append((s, n, l.strip()[:180]))
        if scored:
            best = sorted(scored, key=lambda x: (-x[0], x[1]))[:per_file]
            ranked.append((f["path"], [l for _, _, l in sorted(best, key=lambda x: x[1])]))
    out: List[str] = []
    taken = {p: 0 for p, _ in ranked}
    while len(out) < limit and any(taken[p] < len(ls) for p, ls in ranked):
        for p, ls in ranked:                                # по кругу: по две строки из каждого файла за проход
            for l in ls[taken[p]:taken[p] + 2]:
                out.append((p, l))
            taken[p] = min(len(ls), taken[p] + 2)
    lines: List[str] = []
    for p, _ in ranked:                                     # вывод сгруппирован по файлам
        own = [l for q, l in out[:limit] if q == p]
        if own:
            lines += [f"{p}:"] + ["  " + l for l in own]
    return lines


# ---------------------------------------------------------------- досье

def undocumented(labels: List[Dict[str, Any]], en_docs: str, limit: int = 20) -> List[str]:
    """Короткие подписи экрана задачи (кнопки, поля, пункты), которых нет ни на одной странице руководства: признак
    элемента, который руководство еще не описывает. Сообщения, шаблоны и длинные фразы не берутся."""
    out: List[str] = []
    for x in labels:
        en = clean(x.get("en"))
        if not en or "{{" in en or "{" in en or en.endswith((".", "!", "?", ":")) or len(en.split()) > 5 or len(en) < 3:
            continue
        if en.casefold() not in en_docs and en not in out:
            out.append(en)
    return out[:limit]


def names_product(unit: Dict[str, Any], profile: Optional[Dict[str, Any]]) -> bool:
    """Название задачи в Jira или запись чейнджлога прямо называет продукт профиля (short, например «POINT 3»)."""
    short = (profile or {}).get("short", "")
    if not short:
        return False
    rx = re.compile(r"(?<![\w])" + r"\s*".join(re.escape(w) for w in short.split()) + r"(?![\w])", re.I)
    text = " ".join([((unit.get("jira") or {}).get("summary") or "")] + [e["text"] for e in unit["entries"]])
    return bool(rx.search(text))


def unconfirmed(unit: Dict[str, Any], profile: Optional[Dict[str, Any]] = None) -> bool:
    """Другой продукт не доказан: его назвала только Jira, а код задачи не найден, или задача прямо называет продукт
    профиля. Общий код (пакеты нескольких продуктов) часто меняется задачами с меткой другого продукта, а привязка
    файлов к задаче бывает неполной, поэтому такую задачу решает модель."""
    d = unit["decision"]["product"]
    return d["value"] == "other" and ((d["rule"] == "В2" and not any(f.get("relevant") for f in unit["files"]))
                                      or names_product(unit, profile))


def prefilter(unit: Dict[str, Any], profile: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """Причина отбросить задачу без модели или None. Только надежные случаи."""
    d = unit["decision"]
    reach = any(f.get("relevant") and f.get("reachable_from_app") and f["category"] == "source" for f in unit["files"])
    if d["product"]["value"] == "other" and not reach and not unconfirmed(unit, profile):
        return f"другой продукт ({d['product']['rule']}: {'; '.join(d['product']['reasons'])[:160]})"
    if d["visibility"]["value"] == "not_visible" and d["visibility"]["rule"] == "Г4":
        return f"не видно пользователю (Г4: {'; '.join(d['visibility']['reasons'])[:160]})"
    return None


def related(uid: str, units: List[Dict[str, Any]], limit: int = 4) -> List[Dict[str, str]]:
    """Другие задачи релиза про то же: общие файлы кода или теги записей. Помогают понять итоговое состояние функции
    (например, задача, которая снимает ограничение сборки) и не описывать одно изменение дважды."""
    me = next(u for u in units if u["id"] == uid)
    files = {f["path"] for f in me["files"] if f.get("relevant") and f["category"] in ("source", "i18n")}
    df = Counter(t for u in units for t in {t for e in u["entries"] for t in e["tags"]})
    common_tags = {t for t, c in df.items() if c > max(3, 0.15 * len(units))}    # теги пакетов и продукта ничего не связывают
    tags = {t for e in me["entries"] for t in e["tags"]} - common_tags
    scored = []
    for u in units:
        if u["id"] == uid:
            continue
        common = len(files & {f["path"] for f in u["files"] if f.get("relevant")}) + 2 * len(tags & {t for e in u["entries"] for t in e["tags"]})
        if common >= 2:
            text = ((u.get("jira") or {}).get("summary") or (u["entries"][0]["text"] if u["entries"] else ""))[:160]
            scored.append((common, u["id"], text, max((e["version"] for e in u["entries"]), default="")))
    scored.sort(key=lambda x: -x[0])
    return [{"id": i, "version": v, "summary": t} for _, i, t, v in scored[:limit]]


PKG_SKIP = {"name", "version", "private", "dependencies", "devDependencies", "peerDependencies", "optionalDependencies",
            "scripts", "resolutions", "overrides", "engines"}


def _env(app: Path) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for p in sorted(app.glob(".env*")) if app.is_dir() else []:
        for line in (read_text(p) or "").splitlines():
            m = re.match(r"\s*(?:export\s+)?([A-Za-z_][\w.]*)\s*=\s*(.*?)\s*$", line)
            if m and not line.lstrip().startswith("#"):
                out[f"{p.name} {m.group(1)}"] = m.group(2).strip("'\"")
    return out


def _package(app: Path) -> Dict[str, str]:
    try:
        d = json.loads(read_text(app / "package.json") or "{}")
    except ValueError:
        return {}
    return {f"package.json {k}": json.dumps(v, ensure_ascii=False, separators=(",", ":"))
            for k, v in d.items() if k not in PKG_SKIP} if isinstance(d, dict) else {}


def deploy_config(old_root: Path, new_root: Path, app_dir: str, limit: int = 30) -> List[str]:
    """Что изменилось в параметрах сборки приложения между версиями: переменные .env исходников и собственные поля
    package.json приложения (без зависимостей и скриптов). Это параметры, с которыми собирается поставка: название,
    логотипы, языки интерфейса, включенные функции. Клиент их не задает (он получает готовую сборку), поэтому для
    документации важно их действие для пользователя, а не сами параметры. Код задач их часто не упоминает."""
    out = []
    for read in (_env, _package):
        a, b = read(old_root / app_dir), read(new_root / app_dir)
        for k in sorted(set(a) | set(b)):
            if a.get(k) == b.get(k):
                continue
            va, vb = (a.get(k) or "")[:120], (b.get(k) or "")[:120]
            out.append(f"added {k} = {vb}" if k not in a else f"removed {k} (was {va})" if k not in b
                       else f"changed {k}: {va} -> {vb}")
    return out[:limit]


def build(ds, units: List[Dict[str, Any]]) -> Dict[str, Any]:
    data = ds.data_dir
    locmap = ds.rules["i18n"]["doc_lang_of_locale"]
    rows = load_json(data / "03_i18n_rows.json")
    old, new = i18n_index(rows["old"], locmap), i18n_index(rows["new"], locmap)
    gates = load_json(data / "02_reachability.json").get("build_gates_new", [])
    lib = Library(ds.result_dir, ds.profile["guide_dirs"])
    tasks, skipped = {}, {}
    for u in units:
        why = prefilter(u, ds.profile)
        if why:
            skipped[u["id"]] = why
            continue
        files = [f["path"] for f in u["files"] if f.get("relevant")]
        ui = ui_changes(files, old, new)
        screen = screen_labels(sorted({f["path"] for f in u["files"] if f.get("relevant") and f["category"] == "i18n"}), new, ui)
        jira = u.get("jira") or {}
        entries = [{"version": e["version"], "section": e["section"], "text": e["text"],
                    "note": "" if e["_flags"].get("significant") else
                    ("другой продукт" if e["_flags"]["other_product"] else "тест" if e["_flags"]["test"] else "техническая")}
                   for e in u["entries"]]
        ru_text = " ".join([jira.get("summary") or ""] + [e["text"] for e in u["entries"]] + [x.get("ru", "") for x in ui])
        en_text = " ".join([jira.get("summary") or ""] + [e["text"] for e in u["entries"]] + [x.get("en", "") for x in ui])
        boost = [c["doc"] for c in u["doc_candidates"]]
        found = lib.find(set(terms(ru_text)), set(terms(en_text)), boost)
        d = u["decision"]
        dossier = {
            "id": u["id"],
            "jira": {"summary": jira.get("summary") or "", "description": (jira.get("description") or "")[:1500]},
            "changelog": entries,
            "ui_labels": ui,
            "screen_labels": screen,
            "code": code_lines(u, data),
            "code_files": {"changed": len(files),
                           "used_by_app": sum(1 for f in u["files"] if f.get("relevant") and f.get("reachable_from_app"))},
            "rules": ("product: not confirmed (rules point to another product, but the evidence is weak: the task names this "
                      "product or its code was not found; it may change code shared by several products: decide by whether "
                      "this product has the feature); "
                      if unconfirmed(u, ds.profile) else
                      f"product: {'this product' if d['product']['value'] == 'point2' else d['product']['value']} ({d['product']['rule']}); ")
                     + f"visibility: {d['visibility']['value']} "
                     f"({d['visibility']['rule']}: {'; '.join(d['visibility']['reasons'])[:140]})",
            "pages": [{"page": f["path"], "sections": f["sections"]} for f in found],
        }
        if any(DEV_WORDS.search(e["text"]) for e in u["entries"]):
            dossier["final_build"] = ("only these places are dev-only in the final code: " +
                                      "; ".join(f"{g['path']}:{g['line']} {g['code'][:160]}" for g in gates[:10])
                                      if gates else "the final code has no dev-only conditions: everything is in the release build")
        tasks[u["id"]] = dossier
    en_docs = " ".join(" ".join(pp["eng"].text.split()) for pp in lib.pages.values() if "eng" in pp).casefold()
    for uid, d in tasks.items():
        d["related"] = related(uid, units)
        d["undocumented_labels"] = undocumented(d["ui_labels"] + d["screen_labels"], en_docs)
    ru_docs = "\n".join(pp["rus"].text for pp in lib.pages.values() if "rus" in pp)
    config = deploy_config(ds.slot(P.SLOT_CODE_OLD), ds.slot(P.SLOT_CODE_NEW), ds.profile["app_dir"]) \
        if ds.has(P.SLOT_CODE_OLD) and ds.has(P.SLOT_CODE_NEW) else []
    return {"tasks": tasks, "skipped": skipped, "library": lib, "terms": term_pairs(new, ru_docs), "deploy_config": config}


def page_payload(lib: Library, refs: Dict[str, set], focus: Dict[str, set]) -> Dict[str, Any]:
    """Английские разделы страниц для пакета задач: каждая страница один раз, с оглавлением."""
    out = {}
    for path, secs in sorted(refs.items()):
        pg = lib.pages[path]["eng"]
        out[path] = {"title": pg.title, "outline": pg.outline(),
                     "excerpts": [pg.excerpt(n, focus.get(path)) for n in sorted(secs) if n < len(pg.sections)]}
    return out
