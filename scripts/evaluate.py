"""Оценка прогона по документации техписа: страницы, близость текста, покрытие release notes, затраты.

    python3 scripts/evaluate.py <папка прогона> --base <docs/src прошлого релиза> --reference <docs/src техписа> [--judge]

Страницы: какие страницы руководств поменял техпис и какие из них поменял пайплайн (по обоим языкам). Фрагменты: каждое
изменение техписа на странице и доля его новых слов в тексте, добавленном прогоном (покрыт от 0.3). Близость текста:
доля слов, добавленных техписом на странице, которые есть и в добавленном пайплайном тексте. Release notes: с --judge
модель-судья (DOC_JUDGE_MODEL, по умолчанию sonnet) отмечает, какие пункты техписа раскрыты в release notes прогона
(да, частично, нет). Затраты берутся из журналов прогона: нового потока (agent/runtime.json) или прежнего.
"""

from __future__ import annotations

import argparse
import difflib
import glob
import json
import os
import posixpath
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pipeline import llm as LLM          # noqa: E402

INCLUDE_RE = re.compile(r"""\{%\s*include\s+['"]([^'"]+)['"]""")
SKIP_PAGES = re.compile(r"(^|/)(\.pages|index\.md|0[1-4]0_[^/]*\.md)$|release-notes/|glossary", re.I)


def words(text: str) -> set:
    return {w[:6] for w in re.findall(r"[^\W\d_]{4,}", text.casefold())}


def added(a: str, b: str) -> str:
    out = []
    for l in difflib.unified_diff(a.splitlines(), b.splitlines(), lineterm="", n=0):
        if l.startswith("+") and not l.startswith("+++"):
            out.append(l[1:])
    return "\n".join(out)


def pages(root: Path, lang: str):
    d = root / f"MD_{lang}" / "docs"
    return {p.relative_to(d).as_posix(): p.read_text(encoding="utf-8", errors="replace") for p in d.rglob("*.md")} if d.is_dir() else {}


def page_metrics(base: Path, ref: Path, out: Path):
    res = {}
    for lang in ("rus", "eng"):
        b, r, o = pages(base, lang), pages(ref, lang), pages(out, lang)
        used = {posixpath.normpath(posixpath.join(posixpath.dirname(p), inc)) for p, text in b.items()
                for inc in INCLUDE_RE.findall(text)}
        ref_changed, our_changed, overlap = {}, {}, {}
        for p, text in b.items():
            if SKIP_PAGES.search(p) or (p.startswith("includes/") and p not in used):     # неподключенный файл не публикуется
                continue
            ra = added(text, r.get(p, text))
            oa = added(text, o.get(p, text))
            if len(words(ra)) >= 5:
                ref_changed[p] = ra
            if len(words(oa)) >= 3:
                our_changed[p] = oa
        for p, ra in ref_changed.items():
            if p in our_changed:
                rw = words(ra)
                overlap[p] = round(len(rw & words(our_changed[p])) / max(1, len(rw)), 2)
        hit = sorted(set(ref_changed) & set(our_changed))
        res[lang] = {"ref_pages": len(ref_changed), "our_pages": len(our_changed), "both": len(hit),
                     "recall": round(len(hit) / max(1, len(ref_changed)), 2),
                     "precision": round(len(hit) / max(1, len(our_changed)), 2),
                     "word_recall": round(sum(len(words(ref_changed[p]) & words(our_changed.get(p, ""))) for p in ref_changed)
                                          / max(1, sum(len(words(x)) for x in ref_changed.values())), 2),
                     "per_page": {p: overlap.get(p, 0.0) for p in sorted(ref_changed)},
                     "only_ours": sorted(set(our_changed) - set(ref_changed))}
    return res


def hunks(base: Path, ref: Path, out: Path, lang: str, threshold: float = 0.3):
    """Фрагменты изменений техписа и их покрытие прогоном: доля новых слов фрагмента, которые есть в тексте,
    добавленном прогоном на той же странице. Фрагмент покрыт при доле от threshold."""
    b, r, o = pages(base, lang), pages(ref, lang), pages(out, lang)
    used = {posixpath.normpath(posixpath.join(posixpath.dirname(p), inc)) for p, text in b.items()
            for inc in INCLUDE_RE.findall(text)}
    rows = []
    for p, text in sorted(b.items()):
        if SKIP_PAGES.search(p) or (p.startswith("includes/") and p not in used) or r.get(p, text) == text:
            continue
        a, rb = text.splitlines(), r[p].splitlines()
        ow = words(added(text, o.get(p, text)))
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, rb, autojunk=False).get_opcodes():
            if tag == "equal":
                continue
            aw = words("\n".join(rb[j1:j2])) - words("\n".join(a[i1:i2]))
            if len(aw) < 4:
                continue
            cov = round(len(aw & ow) / len(aw), 2)
            rows.append({"page": p, "line": i1 + 1, "coverage": cov, "text": " ".join("\n".join(rb[j1:j2]).split())[:160]})
    covered = [x for x in rows if x["coverage"] >= threshold]
    return {"total": len(rows), "covered": len(covered), "share": round(len(covered) / max(1, len(rows)), 2),
            "missed": [f"{x['page']}:{x['line']} {x['coverage']} {x['text']}" for x in rows if x["coverage"] < threshold]}


def rn_items(path: Path):
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    items, label = [], ""
    for line in text.splitlines():
        m = re.match(r"^- \*\*\[(.+?)\]\*\*:?\s*(.*)$", line.strip())
        if m:
            label = m.group(1)
            if m.group(2).strip():
                items.append(f"[{label}] {m.group(2).strip()}")
            continue
        m = re.match(r"^\s{2,}- (.+)$", line)
        if m:
            items.append(f"[{label}] {m.group(1).strip()}")
    return items


JUDGE = """You compare release notes of a software release. reference: items written by the technical writer. candidate:
items generated automatically. For every reference item decide whether the candidate covers the same user-facing change:
"yes" (same change and its essential condition), "partial" (same change, essential detail missing or vague), "no".
Give the numbers of the candidate items that match. Then count candidate items that state something wrong or unsupported
by any reference item only if they contradict the reference (not merely absent from it). Judge meaning, not wording."""


def judge(ref_items, our_items, work: Path):
    os.environ["DOC_MODEL"] = os.environ.get("DOC_JUDGE_MODEL", "sonnet")
    os.environ.setdefault("DOC_LLM", "claude")
    schema = {"type": "object", "properties": {
        "items": {"type": "array", "items": {"type": "object", "properties": {
            "n": {"type": "integer"}, "verdict": {"type": "string", "enum": ["yes", "partial", "no"]},
            "candidate": {"type": "array", "items": {"type": "integer"}}},
            "required": ["n", "verdict", "candidate"], "additionalProperties": False}},
        "contradictions": {"type": "array", "items": {"type": "string"}}},
        "required": ["items", "contradictions"], "additionalProperties": False}
    payload = {"reference": [{"n": i, "text": t} for i, t in enumerate(ref_items)],
               "candidate": [{"n": i, "text": t} for i, t in enumerate(our_items)]}
    ans = LLM.Client(work).ask("judge", JUDGE, payload, schema)
    v = {x["n"]: x["verdict"] for x in ans["items"]}
    used = {c for x in ans["items"] if x["verdict"] != "no" for c in x["candidate"]}
    return {"reference": len(ref_items), "candidate": len(our_items),
            "yes": sum(1 for x in v.values() if x == "yes"), "partial": sum(1 for x in v.values() if x == "partial"),
            "score": round((sum(1 for x in v.values() if x == "yes") + 0.5 * sum(1 for x in v.values() if x == "partial"))
                           / max(1, len(ref_items)), 2),
            "candidate_unmatched": len(our_items) - len(used), "contradictions": ans["contradictions"],
            "detail": [{"ref": ref_items[x["n"]], "verdict": x["verdict"],
                        "ours": [our_items[c] for c in x["candidate"] if 0 <= c < len(our_items)]} for x in ans["items"]
                       if 0 <= x["n"] < len(ref_items)]}


def costs(run: Path):
    rt = run / "agent" / "runtime.json"
    if rt.is_file():
        d = json.loads(rt.read_text())
        return {"flow": "run", "minutes": round(d["seconds"] / 60, 1), "calls": d["llm"]["calls"], "input_tokens": d["llm"]["input"],
                "output_tokens": d["llm"]["output"], "cost_usd": d["llm"]["cost_usd"], "model": f"{d['backend']} {d['model']}"}
    out = {"flow": "legacy"}
    if (run / "runtime.json").is_file():
        d = json.loads((run / "runtime.json").read_text())
        out.update(minutes=round(d["seconds"] / 60, 1), model=d.get("model", ""))
    calls = 0
    for m in glob.glob(str(run / "facts/runs/*/measurement.json")):
        calls += json.loads(Path(m).read_text()).get("calls", 1)
    for f in glob.glob(str(run / "**/model_calls.jsonl"), recursive=True):
        calls += sum(1 for l in Path(f).read_text().splitlines() if l.strip())
    out.update(calls=calls, input_tokens=None, output_tokens=None, cost_usd=None)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run")
    ap.add_argument("--base", required=True, help="docs/src прошлого релиза (с папками MD_rus, MD_eng)")
    ap.add_argument("--reference", required=True, help="docs/src техписа")
    ap.add_argument("--judge", action="store_true")
    a = ap.parse_args()
    run = Path(a.run).expanduser().resolve()
    base, ref, out = Path(a.base).expanduser(), Path(a.reference).expanduser(), run / "result"
    rep = {"run": str(run), "costs": costs(run), "pages": page_metrics(base, ref, out),
           "hunks": {lang: hunks(base, ref, out, lang) for lang in ("eng", "rus")}}
    rn = sorted((out / "MD_rus/docs/release-notes").glob("3*.md")) if (out / "MD_rus/docs/release-notes").is_dir() else []
    ref_rn = ref / "MD_rus/docs/release-notes"
    name = None
    for p in sorted(ref_rn.glob("*.md")):
        if not (base / "MD_rus/docs/release-notes" / p.name).is_file() or p.read_text() != (base / "MD_rus/docs/release-notes" / p.name).read_text():
            name = p.name
    if name and a.judge:
        rep["release_notes"] = judge(rn_items(ref_rn / name), rn_items(out / "MD_rus/docs/release-notes" / name), run / "eval")
    (run / "eval").mkdir(exist_ok=True)
    (run / "eval" / "evaluation.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    c, pr = rep["costs"], rep["pages"]
    print(f"{run.name}: {c.get('minutes')} мин, вызовов {c.get('calls')}, токены {c.get('input_tokens')}+{c.get('output_tokens')}, ${c.get('cost_usd')}")
    for lang in ("rus", "eng"):
        x = pr[lang]
        print(f"  {lang}: страниц техписа {x['ref_pages']}, задето {x['both']} (recall {x['recall']}), наших {x['our_pages']} "
              f"(precision {x['precision']}), слова техписа в нашем тексте {x['word_recall']}")
    for lang in ("eng", "rus"):
        h = rep["hunks"][lang]
        print(f"  {lang}: фрагментов техписа {h['total']}, покрыто {h['covered']} ({h['share']})")
    if "release_notes" in rep:
        r = rep["release_notes"]
        print(f"  RN: пунктов техписа {r['reference']}, да {r['yes']}, частично {r['partial']}, оценка {r['score']}; "
              f"наших пунктов {r['candidate']}, без пары {r['candidate_unmatched']}, противоречий {len(r['contradictions'])}")


if __name__ == "__main__":
    main()
