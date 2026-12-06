"""Проверка ответов агента и внесение правок.

Агент ничего не меняет в документации. Он возвращает правки как данные: страница, точный существующий
фрагмент, новый текст. Код проверяет каждую правку по реальным данным и только после этого вносит ее.
Ответ, не прошедший проверку, не вносится целиком.
"""

from __future__ import annotations

import difflib
import json
import posixpath
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .. import docs as DOCS
from .. import product as P
from ..checks import BRAND_RE
from ..common import load_json, read_text, save_text
from .tasks import allowed_pages, changelog_prefix, editorial_citations, unit_sources

STATUSES = ("done", "unknown")      # unknown: в источниках нет фактов, вывода нет, ничего не вносится
DECISIONS = ("doc", "rn", "langs", "screens", "skip")
VIRTUAL_SOURCES = ("changelog", "i18n", "jira")
MAX_EDIT_LINES = 30
MAX_FIND_CHARS = 2000
APPROX_RATIO = 0.96
RN_CATEGORIES = ("new", "change", "fix")
RN_MAX_CHARS = 200
FIX_WORDING_RE = re.compile(r"^\s*(Исправлен|Устранен|Устранена|Устранено)", re.I)
NEW_WORDING_RE = re.compile(r"^\s*(Добавлен|Появил)", re.I)
RN_DETAIL_RE = re.compile(r"\d+\s*(px|пикс)|\bpx\b|localStorage|sessionStorage", re.I)
VAR_RE = re.compile(r"\{\{\s*(\w+)\s*\}\}")
MD_LINK_RE = re.compile(r"\]\(([^)\s#]+\.md)(?:#[^)\s]*)?\)")
QUOTED_RE = re.compile(r"«([^»\n]{2,80})»|\"([^\"\n]{2,80})\"|“([^”\n]{2,80})”")


# ---------------------------------------------------------------- цитаты

def _norm(text: str) -> str:
    return " ".join((text or "").split())


def _norm_code(text: str) -> str:
    """Код из патча без знаков '+' и '-' в начале строк: агент цитирует его без них."""
    return _norm("\n".join(re.sub(r"^[+-](?![+-])", "", line) for line in (text or "").splitlines()))


def _approx_in(nq: str, nt: str) -> bool:
    """Цитата с опечаткой в одну-две буквы: ищется по трем коротким опорным кускам, затем сверяется целиком."""
    n = len(nq)
    if n < 40:
        return False
    for pos in (0, n // 2 - 7, n - 15):
        anchor, start, seen = nq[pos:pos + 15], 0, 0
        while seen < 20:
            i = nt.find(anchor, start)
            if i < 0:
                break
            win = nt[max(0, i - pos): max(0, i - pos) + n + 2]
            if difflib.SequenceMatcher(None, nq, win, autojunk=False).ratio() >= APPROX_RATIO:
                return True
            start, seen = i + 1, seen + 1
    return False


def quote_found(quote: str, text: str, code: bool = False) -> str:
    """'exact' - цитата есть буква в букву (регистр не важен); 'lines' - каждая ее строка есть в тексте (пропущена
    служебная строка между ними); 'approx' - различие в одну-две буквы; '' - нет. Выдуманная фраза не проходит."""
    conv = _norm_code if code else _norm
    nq, nt = conv(quote).lower(), conv(text).lower()
    if nq in nt or _norm(quote).lower() in _norm(text).lower():
        return "exact"
    lines = [x for x in (conv(l).lower() for l in quote.splitlines()) if len(x) >= 3]
    if len(lines) > 1 and all(x in nt for x in lines):
        return "lines"
    return "approx" if _approx_in(nq, nt) else ""


def _virtual_text(u: Dict[str, Any], source: str) -> str:
    if source == "changelog":
        return " \n ".join(e["text"] for e in u["entries"])
    if source == "i18n":
        i = u["i18n"]
        vals = [x["value"] for x in i["added"] + i["removed"]] + [y for c in i["changed"] for y in (c["old"], c["new"])]
        return " \n ".join(vals)
    j = u.get("jira") or {}
    return f"{j.get('summary') or ''} \n {j.get('description') or ''}"


def _ui_vocabulary(ds) -> Dict[str, set]:
    """Все тексты интерфейса новой версии по языкам документации."""
    if not hasattr(ds, "_vocab"):
        lang_of = ds.rules["i18n"]["doc_lang_of_locale"]
        vocab: Dict[str, set] = {lang: set() for lang in lang_of.values()}
        for r in load_json(ds.data_dir / "03_i18n_rows.json")["new"]:
            if lang_of.get(r["locale"]):
                vocab[lang_of[r["locale"]]].add(_norm(r["value"]))
        ds._vocab = vocab
    return ds._vocab


# ---------------------------------------------------------------- форма правки

def _line_key(line: str) -> str:
    """Строка без различий, которые агент вносит случайно: пробелы по краям и подряд, длинное и короткое тире."""
    return " ".join(line.replace("\u2014", "-").replace("\u2013", "-").split())


def locate(text: str, find: str) -> Optional[str]:
    """Фрагмент страницы, который агент имел в виду, если дословно его нет: те же строки с точностью до пробелов и тире.

    Возвращает настоящий текст страницы, если такой блок строк ровно один; иначе None.
    """
    want = [_line_key(l) for l in find.strip("\n").split("\n")]
    if not any(want):
        return None
    lines = text.split("\n")
    keys = [_line_key(l) for l in lines]
    hits = [i for i in range(len(keys) - len(want) + 1) if keys[i:i + len(want)] == want]
    return "\n".join(lines[hits[0]:hits[0] + len(want)]) if len(hits) == 1 else None


def repair_escaped_lines(text: str, find: str, replace: str) -> Tuple[str, str]:
    """Recover a double-encoded edit only when its decoded anchor matches uniquely."""
    if "\\n" not in find or "\n" in find + replace or find in text:
        return find, replace
    escaped_newline = re.compile(r"(?<!\\)\\n")
    decoded = escaped_newline.sub("\n", find)
    if text.count(decoded) == 1:
        return decoded, escaped_newline.sub("\n", replace)
    return find, replace


def keep_unchanged(find: str, new: str) -> str:
    """Строки, которые правка не меняет по смыслу, остаются как были на странице (пробелы, тире): правка не шумит."""
    a, b = find.split("\n"), new.split("\n")
    out: List[str] = []
    ops = difflib.SequenceMatcher(None, [_line_key(x) for x in a], [_line_key(x) for x in b], autojunk=False).get_opcodes()
    for tag, i1, i2, j1, j2 in ops:
        out += a[i1:i2] if tag == "equal" else b[j1:j2]
    return "\n".join(out)


TERM_DASH_RE = re.compile(r'(["\u00bb\u201d]) - ')


def match_dash_style(page: str, find: str, new: str) -> str:
    """Новые строки в стиле страницы: если на ней «термин» - определение пишется длинным тире, агентский дефис заменяется им."""
    if len(re.findall(r'["\u00bb\u201d] \u2014 ', page)) < 3:
        return new
    old = {_line_key(l) for l in find.split("\n")}
    return "\n".join(l if _line_key(l) in old else TERM_DASH_RE.sub("\\1 \u2014 ", l) for l in new.split("\n"))


GRID_BORDER = re.compile(r"\+(?:[-=]+\+)+")


def broken_grid_rows(text):
    """Count malformed rows between grid-table borders on a composed page."""
    errors = 0
    between = None
    for line in text.splitlines():
        row = line.strip()
        if GRID_BORDER.fullmatch(row):
            errors += between or 0
            between = 0
        elif not row:
            between = None
        elif between is not None and (not row.startswith("|") or not row.endswith("|")):
            between += 1
    return errors


def enclosing_grid(text, find):
    """Return the preceding grid border for an edit inside a contiguous table."""
    offset = text.find(find)
    if offset < 0:
        return ""
    before = text[:offset].splitlines()
    for line in reversed(before):
        stripped = line.strip()
        if GRID_BORDER.fullmatch(stripped):
            return stripped
        if not stripped.startswith("|"):
            break
    return ""


def fit_table(find: str, new: str, border: str = "") -> Tuple[str, Optional[str]]:
    """Правка таблицы с рамкой: строки подгоняются под ширину рамки, а если не помещаются или колонки сдвинуты, правка отклоняется.

    Возвращает (текст, причина отказа). Подгонка - только пробелы перед последней вертикальной чертой.
    """
    is_row = lambda l: l.lstrip().startswith(("|", "+"))
    rows = [l.rstrip() for l in find.split("\n") if is_row(l)]
    borders = [line.strip() for line in rows if GRID_BORDER.fullmatch(line.strip())]
    if border:
        borders.append(border)
    if not borders:
        return new, None  # Markdown pipe tables have no fixed column width.
    widths = {len(line) for line in borders}
    if len(widths) != 1:
        return new, None
    w = widths.pop()
    joints = {i for line in borders for i, char in enumerate(line) if char == "+"}
    out = []
    for line in new.split("\n"):
        cut = line.rstrip()
        if cut.startswith("|") and cut.endswith("|") and len(cut) != w:
            body = cut[:-1].rstrip()
            if len(body) <= w - 1:
                line = body + " " * (w - 1 - len(body)) + "|"
        out.append(line)
    fixed = "\n".join(out)
    for line in fixed.split("\n"):
        if not is_row(line):
            continue
        cut = line.rstrip()
        if len(cut) != w:
            return fixed, f"строка таблицы не помещается в рамку ({len(cut)} вместо {w}): сократи текст в ячейке"
        if cut.startswith("|") and joints and any(i not in joints for i, c in enumerate(cut) if c == "|"):
            return fixed, "колонки таблицы сдвинуты: вертикальные черты должны стоять под границами колонок"
    return fixed, None


# ---------------------------------------------------------------- документация в памяти

class Docs:
    """Принятая копия документации (result/): правки проверяются и вносятся по одной, каждая видит результат прошлой."""

    def __init__(self, ds):
        self.ds, self.cache, self.dirty = ds, {}, set()

    def path(self, f: str) -> Path:
        return self.ds.result_dir / f[len("docs/"):]

    def text(self, f: str) -> Optional[str]:
        if f not in self.cache:
            self.cache[f] = read_text(self.path(f))
        return self.cache[f]

    def put(self, f: str, text: str) -> None:
        self.cache[f] = text
        self.dirty.add(f)

    def variables(self) -> set:
        """Переменные документации, которые уже используются где-то на страницах (по обоим языкам)."""
        if not hasattr(self, "_vars"):
            self._vars = {m for p in self.ds.result_dir.rglob("*.md") for m in VAR_RE.findall(read_text(p) or "")}
        return self._vars

    def page_exists(self, page: str, target: str) -> bool:
        """Страница по относительной ссылке из страницы page (путь вида docs/MD_rus/docs/...)."""
        root = "/".join(page.split("/")[:3]) + "/"
        rel = posixpath.normpath(posixpath.join(posixpath.dirname(page[len(root):]), target))
        return not rel.startswith("..") and self.path(root + rel).is_file()

    def save(self) -> None:
        for f in sorted(self.dirty):
            save_text(self.path(f), self.cache[f] or "")
        self.dirty.clear()


# ---------------------------------------------------------------- проверка ответа

def _lenient_json(raw: str) -> Optional[Any]:
    """Частые огрехи моделей: ответ в блоке ```json, лишняя запятая перед } или ]. Содержание не меняется."""
    t = raw.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", t, flags=re.S)
    if m:
        t = m.group(1)
    t = re.sub(r",(\s*[}\]])", r"\1", t)
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        return None


def check_answer(path: Path, item: Dict[str, Any]) -> Dict[str, Any]:
    """Формальная проверка: файл есть, это JSON, обязательные поля на месте."""
    raw = read_text(path)
    if raw is None:
        return {"ok": False, "missing": True, "error": "ответа нет"}
    try:
        a = json.loads(raw)
    except json.JSONDecodeError as e:
        fixed = _lenient_json(raw)
        if fixed is None:
            return {"ok": False, "error": f"ответ не является JSON: {e}"}
        a = fixed
    if not isinstance(a, dict):
        return {"ok": False, "error": "ответ должен быть объектом JSON"}
    if item["kind"] == "release_notes":
        a.setdefault("status", "done")
        a.setdefault("summary", "")
    miss = [k for k in ("status", "summary") if k not in a]
    if miss:
        return {"ok": False, "error": "в ответе нет полей: " + ", ".join(miss)}
    if a["status"] not in STATUSES:
        return {"ok": False, "error": f"status должен быть done или unknown, получено: {a['status']}"}
    if item["kind"] == "decide" and a["status"] == "done" and a.get("decision") not in DECISIONS:
        return {"ok": False, "error": "для задания decide нужно поле decision: " + ", ".join(DECISIONS)}
    return {"ok": True, "answer": a}


def verify_answer(ds, u: Dict[str, Any], kind: str, answer: Dict[str, Any], docs: Docs, conf: Dict[str, Any], item_id: str) -> Dict[str, Any]:
    """Сверяет ответ с реальными данными: каждая правка проверяется отдельно, плохая правка не губит остальные.

    Правка принимается, если: страница входит в страницы задачи; заменяемый фрагмент есть на ней ровно один раз;
    новый текст не длиннее MAX_EDIT_LINES строк, без комментариев и меток скриншотов; названия в кавычках существуют в
    интерфейсе; есть дословная цитата из источников задачи. Правки проверяются по порядку на копии страницы:
    вторая видит результат первой. Решение (для decide) принимается, если подтверждено цитатой.

    Возвращает: ops - принятые правки; bad - отклоненные правки с причинами; decision_problems - причины, по которым
    решение не принято; notes - замечания (шаги ссылаются на файлы вне источников): на прием не влияют.
    """
    approx: List[str] = []
    sources, pages = unit_sources(ds, u), allowed_pages(ds, u)
    # Префиксы, видимые модели, допустимы только для соответствующего источника.
    strings = u["i18n"]
    formatted_sources = {"i18n": "\n".join(
        [f"добавлен [{x['locale']}]: «{x['value']}»" for x in strings["added"]] +
        [f"удален [{x['locale']}]: «{x['value']}»" for x in strings["removed"]] +
        [f"изменен [{x['locale']}]: «{x['old']}» -> «{x['new']}»" for x in strings["changed"]]),
        "changelog": "\n".join(f"[{e['section']}] [{']['.join(e['tags'])}] {e['text']}" for e in u["entries"])}
    known = _norm(" \n ".join(_virtual_text(u, k) for k in VIRTUAL_SOURCES))

    def found(quote: str, text: str, code: bool = False) -> bool:
        how = quote_found(quote, text, code)
        if how == "approx":
            approx.append(quote[:60])
        return bool(how)

    def in_source(src: str, quote: str) -> Optional[bool]:
        if src in VIRTUAL_SOURCES:
            return found(quote, _virtual_text(u, src)) or bool(found(quote, formatted_sources.get(src, "")))
        if src in sources:
            return found(quote, read_text(sources[src]) or "", code=True)
        if src in pages:
            return found(quote, read_text(docs.path(src)) or "")
        inside = [p for k, p in sources.items() if k.startswith(src.rstrip("/") + "/")]
        return any(found(quote, read_text(p) or "", code=True) for p in inside) if inside else None

    references = {f"E{n}": ev for n, ev in enumerate(editorial_citations(u), 1)}

    def checked_evidence(evs: Any):
        if not isinstance(evs, list) or not evs:
            return ["нет подтверждения"], []
        problems, citations = [], []
        for n, ev in enumerate(evs, 1):
            if isinstance(ev, dict) and isinstance(ev.get("ref"), str):
                ev = references.get(ev["ref"])
            if not isinstance(ev, dict) or not ev.get("source") or not ev.get("quote"):
                problems.append(f"подтверждение {n}: нужны поля source и quote или известная ссылка ref")
                continue
            raw, src = str(ev["quote"]), str(ev["source"]).strip("`")
            if src == "changelog":
                for entry in u["entries"]:
                    prefix = changelog_prefix(entry)
                    if raw.startswith(prefix) and raw[len(prefix):] in entry["text"]:
                        raw = raw[len(prefix):]
                        break
            if len(_norm(raw)) < 3:
                problems.append(f"подтверждение {n}: цитата слишком короткая")
                continue
            ok = in_source(src, raw)
            if ok is None:
                problems.append(f"подтверждение {n}: источник не входит в разрешенные для этой задачи: {src}")
            elif not ok:
                problems.append(f"подтверждение {n}: цитаты нет в источнике {src}: «{_norm(raw)[:80]}»")
            else:
                citations.append({"source": src, "quote": raw})
        return problems, citations

    notes: List[str] = []
    steps = answer.get("steps")
    if not isinstance(steps, list) or not steps:
        notes.append("шаги: нет списка steps")
    else:
        own = (f"tasks/{item_id}.md", "AGENTS.md", "progress.md")
        for n, st in enumerate(steps, 1):
            src = str(st.get("source", "")).strip("`") if isinstance(st, dict) else ""
            if src and src not in VIRTUAL_SOURCES and src not in sources and src not in pages and src not in own \
                    and not any(k.startswith(src.rstrip("/") + "/") for k in sources):
                notes.append(f"шаг {n}: открыт файл вне источников задачи: {src}")
    decision_problems, decision_evidence = checked_evidence(answer.get("evidence")) if kind == "decide" else ([], [])

    ops: List[Dict[str, Any]] = []
    bad: List[Dict[str, Any]] = []
    staged: Dict[str, str] = {}
    edits = answer.get("edits") or []
    if not isinstance(edits, list):
        bad.append({"n": 0, "file": "", "what": "", "problems": ["edits должен быть списком"]})
        edits = []
    for n, e in enumerate(edits, 1):
        entry = {"n": n, "file": str(e.get("file", "")) if isinstance(e, dict) else "", "what": str(e.get("what", ""))[:80] if isinstance(e, dict) else "",
                 "problems": []}
        probs = entry["problems"]
        if not isinstance(e, dict) or not all(isinstance(e.get(k), str) and e.get(k) for k in ("file", "find", "what")) \
                or not isinstance(e.get("replace"), str):
            probs.append("нужны поля file, find, replace, what")
            bad.append(entry)
            continue
        f = entry["file"] = e["file"].strip("`")
        text = staged.get(f, docs.text(f)) if f in pages else None
        find, new = e["find"], e["replace"]
        if f not in pages:
            probs.append("страница не входит в страницы задания")
        elif text is None:
            probs.append("страницы нет")
        else:
            find, new = repair_escaped_lines(text, find, new)
            count = text.count(find)
            if count == 0:
                real = locate(text, find)
                if real is not None:
                    find, count = real, text.count(real)       # те же строки с точностью до пробелов и тире
            if count == 0:
                probs.append(f"фрагмента find нет на странице дословно: «{_norm(find)[:70]}»")
            elif count > 1:
                probs.append(f"фрагмент find встречается на странице {count} раза: возьми более длинный фрагмент")
            elif find in new and new != find and new in text:
                probs.append("эта вставка уже есть у указанного фрагмента")
            elif find == new:
                probs.append("новый текст совпадает со старым")
            if len(find) > MAX_FIND_CHARS or len(new.splitlines()) > MAX_EDIT_LINES:
                probs.append(f"правка слишком большая (не больше {MAX_EDIT_LINES} строк нового текста): раздели на несколько")
            if "SCREENSHOT-TODO" in new:
                probs.append("метки скриншотов не ставятся: скриншоты к проверке определяет код")
            if "<!--" in new and "<!--" not in find:
                probs.append("в новом тексте комментарий: вопросы и пояснения пишутся в ответе, а не в документации")
            new, wide = fit_table(find, new, enclosing_grid(text, find))
            if wide:
                probs.append(wide)
            if kind == "checks" and BRAND_RE.search(find) and not BRAND_RE.search(new):
                values = DOCS.ci_variables(ds.slot(P.SLOT_DOCS_OLD))
                if _norm(VAR_RE.sub(lambda m: values.get(m.group(1), m.group(0)), new)) != _norm(find):
                    probs.append("замена названия продукта переменной допустима, только если после подстановки значения текст остается тем же слово в слово")
            for var in sorted(set(VAR_RE.findall(new)) - set(VAR_RE.findall(find))):
                if var not in docs.variables():
                    probs.append(f"переменной {{{{ {var} }}}} нет ни на одной странице документации")
            for target in sorted(set(MD_LINK_RE.findall(new)) - set(MD_LINK_RE.findall(find))):
                if not target.startswith(("http://", "https://")) and not docs.page_exists(f, target):
                    probs.append(f"ссылка на несуществующую страницу: {target}")
            m = re.search(r"MD_(\w+)/", f)
            vocab = _ui_vocabulary(ds).get(m.group(1) if m else "", set())
            page_norm = _norm(text)
            exact = {v.lower(): v for v in vocab}
            for line in new.splitlines():
                for t in QUOTED_RE.findall(line):
                    raw = next(x for x in t if x)
                    term = _norm(raw)
                    if term in vocab or term in page_norm or term in known or "{{" in term:
                        continue                           # с переменной документации - не название элемента интерфейса
                    if term.lower() in exact:              # то же название другим регистром: берется написание интерфейса
                        new = new.replace(raw, exact[term.lower()])
                        continue
                    probs.append(f"названия «{term}» нет ни в текстах интерфейса новой версии, ни на странице, ни в записях задачи")
        evidence_errors, citations = checked_evidence(e.get("evidence"))
        probs += evidence_errors
        if probs:
            bad.append(entry)
            continue
        new = match_dash_style(text, find, keep_unchanged(find, new))
        if new == find:
            bad.append(dict(entry, problems=["после сохранения исходного форматирования правка ничего не меняет"]))
            continue
        proposed = text.replace(find, new, 1)
        if broken_grid_rows(proposed) > broken_grid_rows(text):
            bad.append(dict(entry, problems=["правка нарушает границы строк таблицы на готовой странице"]))
            continue
        staged[f] = proposed
        ops.append({"file": f, "find": find, "replace": new, "what": e["what"], "evidence": citations})
    if kind in ("write_doc", "decide", "stale"):             # Ж1: правка RU без той же правки EN не закончена
        done = {o["file"] for o in ops} | {b["file"] for b in bad}
        for f in sorted({o["file"] for o in ops if "/MD_rus/" in o["file"]}):
            en = f.replace("/MD_rus/", "/MD_eng/")
            base = DOCS.docs_root(ds.slot(P.SLOT_DOCS_OLD), "eng") / en[len("docs/MD_eng/docs/"):]
            untouched = staged.get(en, docs.text(en)) == read_text(base)     # английскую страницу в этом релизе еще не правили
            if en in pages and en not in done and untouched:
                bad.append({"n": "EN", "file": en, "what": "нет правки английской страницы",
                            "problems": [f"страница RU изменена, а {en} нет: дай те же по смыслу правки EN (названия из текстов интерфейса EN)"]})
    if u.get("_fact") and kind in ("write_doc", "decide"):
        # Publish bilingual edits to a page together. A retry gets both originals.
        paths = set(staged)
        for file in sorted(paths):
            other = file.replace("/MD_rus/", "/MD_eng/") if "/MD_rus/" in file else file.replace("/MD_eng/", "/MD_rus/")
            if other in pages and other not in paths:
                bad.append({"n": "RU/EN", "file": file, "what": "перевод", "problems":
                            ["повтори правку для обеих языковых версий этой страницы"]})
                staged.pop(file)
                ops = [op for op in ops if op["file"] != file]
    problems = [f"решение: {p}" for p in decision_problems] + \
               [f"правка {b['n']} ({b['file']}, «{b['what']}»): {p}" for b in bad for p in b["problems"]]
    return {"problems": problems, "ops": ops, "bad": bad, "staged": staged, "approx": approx, "notes": notes,
            "decision_problems": decision_problems, "decision_evidence": decision_evidence}


def rename_pairs(find: str, new: str) -> List[tuple]:
    """Названия в кавычках, которые правка заменила похожими: («Картотека», «Картотека и списки»). Удаленные без пары не входят."""
    terms = lambda t: {_norm(next(x for x in m if x)) for m in QUOTED_RE.findall(t)}
    old, fresh = terms(find), terms(new)
    gone, added = old - fresh, fresh - old
    out = []
    for g in sorted(gone):
        best = max(sorted(added), key=lambda a: difflib.SequenceMatcher(None, g.lower(), a.lower()).ratio(), default=None)
        if best and (g.lower() in best.lower() or best.lower() in g.lower()
                     or difflib.SequenceMatcher(None, g.lower(), best.lower()).ratio() >= 0.6):
            out.append((g, best))
    return out


def apply_ops(ds, docs: Docs, uid: str, verified: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Вносит проверенные правки в result/ и записывает их в trace.md."""
    for f, text in verified["staged"].items():
        docs.put(f, text)
    trace = ds.result_dir / "trace.md"
    t_text = read_text(trace) or ""
    for op in verified["ops"]:
        m = re.match(r"docs/MD_(\w+)/docs/(.+)$", op["file"])
        lang, page = (m.group(1), m.group(2)) if m else ("", op["file"])
        t_text += f"| {uid} | {lang} | {page} | {op['what'].replace('|', '/')} | агент, проверено кодом |\n"
    save_text(trace, t_text)
    return verified["ops"]


def verify_rn(answer: Dict[str, Any], expected: List[str]) -> Dict[str, Any]:
    """Release notes: строки проверяются по задачам. Хорошая строка принимается, плохая или отсутствующая - нет.

    У каждой ожидаемой задачи должна быть одна строка RU и EN либо причина в no_line. Строки задач, которых нет среди
    ожидаемых, игнорируются. Возвращает lines (принятые), skipped (задачи без строки с причиной), problems (по задачам).
    """
    problems: Dict[str, List[str]] = {}
    lines: Dict[str, Dict[str, str]] = {}
    for n, x in enumerate(answer.get("lines") or [], 1):
        if not isinstance(x, dict) or not x.get("task"):
            problems.setdefault(f"строка {n}", []).append("нужны поля task, ru, en")
            continue
        uid = str(x["task"])
        if uid in lines:
            continue                                  # лишние строки одной задачи игнорируются: берется первая
        row = {"ru": str(x.get("ru") or "").strip(), "en": str(x.get("en") or "").strip(), "section": str(x.get("section") or "").strip(),
               "category": str(x.get("category") or "").strip()}
        bad = []
        if row["category"] not in RN_CATEGORIES:
            bad.append("нужно поле category: new (новая возможность), change (изменение) или fix (исправленная ошибка)")
        elif FIX_WORDING_RE.match(row["ru"]) and row["category"] != "fix":
            bad.append("строка описывает исправление ошибки, а раздел не fix: исправления идут только в «Исправленные ошибки»")
        elif row["category"] == "fix" and NEW_WORDING_RE.match(row["ru"]):
            bad.append("строка описывает новую возможность, а раздел fix: выбери new или переформулируй как исправление")
        for lang in ("ru", "en"):
            t = row[lang]
            if not t or "\n" in t:
                bad.append(f"формулировка {lang} пустая или в несколько строк")
            if "`" in t or "<!--" in t or re.search(r"\b[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]+)+\b", t):
                bad.append(f"в формулировке {lang} осталось имя из кода или служебная пометка")
            if len(t) > RN_MAX_CHARS:
                bad.append(f"формулировка {lang} длиннее {RN_MAX_CHARS} знаков: оставь, что изменилось для пользователя, без подробностей")
            if RN_DETAIL_RE.search(t):
                bad.append(f"в формулировке {lang} технические подробности (пиксели, ширина окна, хранилище браузера): опиши, что изменилось для пользователя")
        if not re.search(r"[А-Яа-я]", row["ru"]) or re.search(r"[А-Яа-я]", row["en"]):
            bad.append("формулировки перепутаны по языкам или не переведены")
        if bad:
            problems[uid] = bad
        else:
            lines[uid] = row
            related = x.get("also_tasks", [])
            if isinstance(related, list):
                for other in related:
                    if isinstance(other, str) and other in expected and uid in expected:
                        lines.setdefault(other, row)
    skipped: Dict[str, str] = {}                  # отказ от строки не принимается: решение по задаче уже принято
    for uid in expected:
        if uid not in lines and uid not in problems:
            problems[uid] = ["строки нет: решение по задаче уже принято (в release notes), строка обязательна"]
    return {"problems": {u: p for u, p in problems.items() if u in expected or u.startswith(("строка", "no_line"))},
            "lines": {u: r for u, r in lines.items() if u in expected},
            "skipped": {u: w for u, w in skipped.items() if u in expected}}
