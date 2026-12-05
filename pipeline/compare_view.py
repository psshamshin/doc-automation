"""Сравнение трех документов с выравниванием строк по предыдущему релизу."""

from __future__ import annotations

import difflib
import html
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import docs as DOCS
from .common import read_text

PAIR_MIN = 0.45                  # насколько похожи строки, чтобы считать одну измененной версией другой
TOKEN_RE = re.compile(r"\s+|\w+|[^\w\s]", re.UNICODE)


def _words(old: str, new: str) -> Tuple[str, str]:
    """Две версии строки с выделенными изменившимися словами."""
    a, b = TOKEN_RE.findall(old), TOKEN_RE.findall(new)
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    oa: List[str] = []
    ob: List[str] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            oa.append(html.escape("".join(a[i1:i2])))
            ob.append(html.escape("".join(b[j1:j2])))
        else:
            oa.append(_marked(a[i1:i2]))
            ob.append(_marked(b[j1:j2]))
    return "".join(oa), "".join(ob)


def _marked(tokens: List[str]) -> str:
    """Выделяются слова, а не пробелы по краям: выравнивание таблиц не дает сплошных цветных полос."""
    idx = [k for k, t in enumerate(tokens) if t.strip()]
    if not idx:
        return html.escape("".join(tokens))
    lo, hi = idx[0], idx[-1] + 1
    return (html.escape("".join(tokens[:lo])) + "<mark>" + html.escape("".join(tokens[lo:hi])) + "</mark>"
            + html.escape("".join(tokens[hi:])))


def _side(base: List[str], other: Optional[List[str]]) -> Dict[str, Any]:
    """Что другая версия сделала с каждой строкой базы и что вставила перед ней."""
    n = len(base)
    state: List[Any] = [("eq", None, None)] * n      # (вид, строка другой версии, строка базы с выделением)
    ins: List[List[str]] = [[] for _ in range(n + 1)]
    if other is None:                                 # файла в этой версии нет
        return {"state": [("del", None, None)] * n, "ins": ins, "missing": True}
    sm = difflib.SequenceMatcher(None, base, other, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                state[i1 + k] = ("eq", html.escape(other[j1 + k]), None)
        elif tag == "delete":
            for i in range(i1, i2):
                state[i] = ("del", None, None)
        elif tag == "insert":
            ins[i1] += [html.escape(x) for x in other[j1:j2]]
        else:
            # строки заменяемого блока сопоставляются по похожести, а не по порядку: слова выделяются в нужной паре
            p = j1
            for i in range(i1, i2):
                best, bj = 0.0, None
                for j in range(p, j2):
                    sm2 = difflib.SequenceMatcher(None, base[i], other[j], autojunk=False)
                    if sm2.real_quick_ratio() > best and sm2.quick_ratio() > best:
                        r = sm2.ratio()
                        if r > best:
                            best, bj = r, j
                if bj is not None and best >= PAIR_MIN:
                    ins[i] += [html.escape(x) for x in other[p:bj]]
                    bo, ot = _words(base[i], other[bj])
                    state[i] = ("chg", ot, bo)
                    p = bj + 1
                else:
                    state[i] = ("del", None, None)
            ins[i2] += [html.escape(x) for x in other[p:j2]]
    return {"state": state, "ins": ins, "missing": False}


def _new_file_rows(gen: List[str], ref: List[str]) -> Dict[str, Any]:
    """Новый файл есть и у пайплайна, и у техписа: строки выравниваются друг по другу, похожие - в одну строку."""
    rows: List[List[Any]] = []
    stats = {"same": 0, "diff": 0, "gen": 0, "ref": 0}

    def put(g: Optional[str], r: Optional[str]) -> None:
        if g is not None and r is not None:
            if g == r:
                rows.append(["", html.escape(g), html.escape(r), "add", "add", 0])
                stats["same"] += 1
            else:
                gg, rr = _words(g, r)
                rows.append(["", gg, rr, "chg", "chg", 0])
                stats["diff"] += 1
        elif g is not None:
            rows.append(["", html.escape(g), "", "add", "pad", 0])
            stats["gen"] += 1
        else:
            rows.append(["", "", html.escape(r), "pad", "add", 0])
            stats["ref"] += 1

    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, gen, ref, autojunk=False).get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                put(gen[i1 + k], ref[j1 + k])
            continue
        p = j1
        for i in range(i1, i2):
            best, bj = 0.0, None
            for j in range(p, j2):
                r = difflib.SequenceMatcher(None, gen[i], ref[j], autojunk=False).ratio()
                if r > best:
                    best, bj = r, j
            if bj is not None and best >= PAIR_MIN:
                for j in range(p, bj):
                    put(None, ref[j])
                put(gen[i], ref[bj])
                p = bj + 1
            else:
                put(gen[i], None)
        for j in range(p, j2):
            put(None, ref[j])
    return {"rows": rows, "stats": stats, "gen_missing": False, "ref_missing": False, "base_missing": True}


def file_rows(base: Optional[str], gen: Optional[str], ref: Optional[str]) -> Dict[str, Any]:
    """Строки таблицы: [база, пайплайн, техпис, вид пайплайна, вид техписа, номер строки базы]."""
    if base is None and gen is not None and ref is not None:
        return _new_file_rows(gen.splitlines(), ref.splitlines())
    b = (base or "").splitlines()
    g = _side(b, gen.splitlines() if gen is not None else None)
    r = _side(b, ref.splitlines() if ref is not None else None)
    if base is None:            # нового файла в базе нет: все строки - вставки
        g["missing"] = gen is None
        r["missing"] = ref is None
    rows: List[List[Any]] = []
    stats = {"same": 0, "diff": 0, "gen": 0, "ref": 0}

    def count(gk: str, rk: str, gt, rt) -> None:
        if gk == "eq" and rk == "eq":
            return
        if gk != "eq" and rk != "eq":
            stats["same" if (gk == rk and gt == rt) else "diff"] += 1
        elif gk != "eq":
            stats["gen"] += 1
        else:
            stats["ref"] += 1

    for i in range(len(b) + 1):
        gi, ri = g["ins"][i], r["ins"][i]
        for k in range(max(len(gi), len(ri))):
            gt = gi[k] if k < len(gi) else None
            rt = ri[k] if k < len(ri) else None
            gk, rk = ("add" if gt is not None else "eq"), ("add" if rt is not None else "eq")
            count(gk, rk, gt, rt)
            rows.append(["", gt or "", rt or "", gk if gt is not None else "pad", rk if rt is not None else "pad", 0])
        if i < len(b):
            gk, gt, gb = g["state"][i]
            rk, rt, rb = r["state"][i]
            count(gk, rk, gt, rt)
            rows.append([gb or rb or html.escape(b[i]), gt or "", rt or "", gk, rk, i + 1])
    return {"rows": rows, "stats": stats, "gen_missing": g["missing"] and gen is None, "ref_missing": r["missing"] and ref is None,
            "base_missing": base is None}


def build_data(base_repo: Path, result_dir: Path, ref_repo: Path, langs: List[str]) -> Dict[str, Any]:
    data: Dict[str, Any] = {}
    for lang in langs:
        tb = DOCS._text_files(DOCS.docs_root(base_repo, lang))
        tg = DOCS._text_files(DOCS.workspace_root(result_dir, lang))
        tr = DOCS._text_files(DOCS.docs_root(ref_repo, lang))
        files = []
        for rel in sorted(set(tb) | set(tg) | set(tr)):
            b = read_text(tb[rel]) if rel in tb else None
            g = read_text(tg[rel]) if rel in tg else None
            r = read_text(tr[rel]) if rel in tr else None
            if g is None and rel in tb and rel not in tg:
                g = None
            gen_changed, ref_changed = g != b, r != b
            if not gen_changed and not ref_changed:
                continue
            fr = file_rows(b, g, r)
            kind = "both" if gen_changed and ref_changed else "gen" if gen_changed else "ref"
            files.append({"path": rel, "kind": kind, **fr})
        data[lang] = files
    return data


def render_page(data: Dict[str, Any], title: str) -> str:
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return Path(__file__).with_name("comparison.html").read_text(encoding="utf-8").replace("__TITLE__", html.escape(title)).replace("__DATA__", payload)
