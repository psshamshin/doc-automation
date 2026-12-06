"""Запуск агента: рабочая папка, очередь заданий, повторная попытка, журнал.

Порядок для каждого задания:
1. агент отвечает файлом в answers/;
2. код проверяет ответ; прошел - правки внесены;
3. не прошел - готовится повторное задание с причинами (одна попытка); снова не прошел - ничего не вносится.
Человек в этом не участвует: он смотрит только первичный review.md и итоговый журнал.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .. import checks as CHK
from .. import draft as DRAFT
from .. import product as P
from .. import validation as V
from .. import releases
from ..common import ROOT, load_json, log, read_text, save_json, save_text
from .tasks import (CHECKS_ID, PROMPTS, checks_unit, STALE_ID, agent_cmd, build_queue, render_task, stale_unit, unit_dir, allowed_pages, unit_sources,
                    workspace, index_of, page_plan, release_groups, editorial_citations)
from .verify import _ui_vocabulary, Docs, apply_ops, check_answer, rename_pairs, verify_answer, verify_rn

CMD_TRIES = 3                      # запусков команды агента на одно задание при сбое запуска

NAMES = {"done": "принято", "unknown": "агент не нашел фактов", "rejected": "отклонено, нужна повторная попытка",
         "partial": "принято частично, часть правок отклонена", "no_edits": "без правок: агент не предложил ни одной", "dropped": "не внесено: отклонено дважды", "prepared": "ждет агента", "waiting": "ждет решений по задачам"}


def _digest(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def sync_docs(ds) -> None:
    """Копия документации в папке агента всегда равна принятому результату: агент видит правки прошлых заданий."""
    dst = workspace(ds) / "docs"
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(ds.result_dir, dst, ignore=shutil.ignore_patterns(".DS_Store"))


def write_task(ds, rec: Dict[str, Any], prompts: Dict[str, str], units_by_id: Dict[str, Any]) -> None:
    """Файл задания и его источники в папке агента."""
    w = workspace(ds)
    if rec["unit"] == "AUTO":
        return                                       # правки внес код: задания нет
    save_text(w / "tasks" / f"{rec['id']}.md", prompts[rec["id"]])
    if rec["unit"] and rec["unit"] in units_by_id:
        for dst, src in unit_sources(ds, units_by_id[rec["unit"]]).items():
            (w / dst).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, w / dst)


def write_terminology(ds, w) -> None:
    labels = {}
    rows_path = ds.data_dir / "03_i18n_rows.json"
    if rows_path.is_file():
        for row in load_json(rows_path)["new"]:
            language = ds.rules["i18n"]["doc_lang_of_locale"].get(row["locale"])
            if language in ("eng", "rus"):
                labels.setdefault((row["file"], row["key"]), {})[language] = row["value"]
    pairs = sorted({(pair["eng"], pair["rus"]) for pair in labels.values() if set(pair) == {"eng", "rus"}})
    save_json(w / "ui_terms.json", pairs)
    glossary = {}
    for lang in ds.langs:
        root = ds.result_dir / f"MD_{lang}/docs"
        for file in sorted(root.rglob("*.md")):
            content = read_text(file) or ""
            heading = next((line for line in content.splitlines() if line.startswith("# ")), "").casefold()
            if "glossary" in heading or "глоссарий" in heading:
                glossary.setdefault(lang, set()).update(
                    cells[1].strip() for line in content.splitlines() if (cells := line.split("|"))[0] == ""
                    and len(cells) >= 3 and re.search(r"[^\W_]", cells[1]))
    save_json(w / "doc_terms.json", {lang: sorted(terms) for lang, terms in glossary.items()})


def refresh_workspace(ds, recs: List[Dict[str, Any]], prompts: Dict[str, str], units_by_id: Dict[str, Any], translation: bool = False) -> None:
    """Собирает папку агента заново: документация, задания, источники. Ответы и progress.md сохраняются."""
    w = workspace(ds)
    for sub in ("docs", "tasks", "sources"):
        if (w / sub).exists():
            shutil.rmtree(w / sub)
    sync_docs(ds)
    if translation:
        write_terminology(ds, w)
    (w / "answers").mkdir(parents=True, exist_ok=True)
    if not (w / "progress.md").exists():
        save_text(w / "progress.md", "# Ход работы агента\n\nАгент дописывает сюда строку в начале и в конце каждого задания и на каждом шаге.\n\n")
    for r in recs:
        write_task(ds, r, prompts, units_by_id)
    todo = "\n".join(f"{n}. `tasks/{r['id']}.md`" for n, r in enumerate([r for r in recs if r["status"] == "prepared"], 1)) \
        or "Заданий, ждущих ответа, нет."
    save_text(w / "AGENTS.md", (read_text(PROMPTS / "workspace_agents.md") or "")
              .replace("{{RELEASE}}", ds.versions["release"]).replace("{{PRODUCT_TITLE}}", ds.profile["title"])
              .replace("{{PRODUCT}}", ds.profile["short"]).replace("{{TASKS}}", todo))


def run_cmd(ds, rec: Dict[str, Any], prompt: str, cmd: List[str], timeout: int) -> Optional[str]:
    """Запускает агента в его папке. Возвращает текст ошибки или None."""
    try:
        res = subprocess.run(cmd, input=prompt, text=True, capture_output=True, cwd=str(workspace(ds)), timeout=timeout)
    except subprocess.TimeoutExpired:
        return f"агент не уложился в {timeout} с"
    except FileNotFoundError:
        return f"команда агента не найдена: {cmd[0]}"
    save_text(ds.agent_dir / "logs" / f"{rec['id']}.log", (res.stdout or "") + ("\n--- stderr ---\n" + res.stderr if res.stderr else ""))
    return f"агент завершился с кодом {res.returncode}, см. logs/{rec['id']}.log" if res.returncode else None


def run(ds, units: List[Dict[str, Any]], conf: Dict[str, Any], decisions: Dict[str, str], index: Dict[str, Any],
        stale: List[Dict[str, Any]], *, dry_run: bool, cmd: Optional[str], redo: bool, timeout: int) -> Dict[str, Any]:
    """Готовит задания, проверяет ответы, вносит принятые правки. Принятый ответ повторно не вносится."""
    by_id = {u["id"]: u for u in units}
    if stale_unit(ds, stale, units):
        by_id[STALE_ID] = stale_unit(ds, stale, units)
    command = agent_cmd(cmd)
    launch = bool(command) and not dry_run
    translation = launch and Path(command[-1]).name == "gpt_agent.py"
    w = workspace(ds)
    qpath = ds.agent_dir / "queue.json"
    prev_q = load_json(qpath) if qpath.is_file() else {}
    prev = {i["id"]: i for i in prev_q.get("items", [])}
    docs, final = Docs(ds), dict(decisions)
    ds._page_plan = page_plan(units, decisions)
    save_json(ds.agent_dir / "page_plan.json", ds._page_plan)
    queue = build_queue(units, decisions, bool(stale))
    recs: List[Dict[str, Any]] = []
    prompts: Dict[str, str] = {}
    errors: Dict[str, str] = {}
    seconds: Dict[str, int] = {}

    def new_rec(base: Dict[str, Any], **extra) -> Dict[str, Any]:
        r = {"id": base["id"], "unit": base["unit"], "kind": base["kind"], "status": "prepared", "note": "", "problems": [],
             "applied": [], "decision": None, "steps": [], "questions": [], "summary": "", "approx": [], "answer_sha": None}
        r.update(extra)
        prompts[r["id"]] = render_task(ds, r, by_id, conf, final)
        return r

    def answer_of(rec) -> Path:
        return w / "answers" / f"{rec['id']}.json"

    def obtain(rec) -> None:
        """В режиме запуска агент вызывается, если ответа еще нет."""
        path = answer_of(rec)
        if redo and path.exists():
            path.unlink()
        if launch and not path.exists():
            log(f"агент: {rec['id']}")
            if rec.get("retry_of") or rec["kind"] == "checks":
                docs.save()
                sync_docs(ds)
                prompts[rec["id"]] = render_task(ds, rec, by_id, conf, final)
            write_task(ds, rec, prompts, by_id)
            t0 = time.time()
            err = None
            for n in range(CMD_TRIES):                # сбой запуска (сеть, лимит) - не ошибка ответа: пробуем снова с паузой
                err = run_cmd(ds, rec, prompts[rec["id"]], command, timeout)
                if not err or answer_of(rec).exists():
                    break
                if n < CMD_TRIES - 1:
                    pause = int(os.environ.get("DOC_AGENT_PAUSE", "30")) * (n + 1)      # в тестах 0
                    log(f"агент не отработал ({err}); повтор через {pause} с")
                    time.sleep(pause)
            seconds[rec["id"]] = int(time.time() - t0)
            first = answer_of({"id": rec["retry_of"]}) if rec.get("retry_of") else None
            if not path.exists() and first is not None and first.is_file() and _digest(first) != rec.get("first_sha"):
                shutil.copyfile(first, path)          # агент записал повторный ответ в файл первой попытки
                log(f"{rec['id']}: ответ записан в файл первой попытки, принят как повторный")
            if err:
                errors[rec["id"]] = err
            elif not path.exists():
                errors[rec["id"]] = "агент завершился, но не записал файл ответа"

    def finish(rec, check: Dict[str, Any], verified: Optional[Dict[str, Any]] = None) -> None:
        a = check.get("answer") or {}
        rec.update(summary=str(a.get("summary", ""))[:300], questions=[str(x) for x in (a.get("questions") or [])][:8],
                   steps=[f"{s.get('source')}: {s.get('found')}" for s in (a.get("steps") or []) if isinstance(s, dict)][:30])

    def evaluate(rec, base: Optional[Dict[str, Any]] = None) -> None:
        """Определяет состояние задания по файлу ответа. Задание release_notes проверяется отдельно."""
        path = answer_of(rec)
        old = prev.get(rec["id"], {})
        if rec["kind"] != "release_notes" and path.is_file() and old.get("answer_sha") == _digest(path) \
                and old.get("status") in ("done", "unknown", "dropped", "partial", "no_edits") and not redo:
            rec.update({k: old[k] for k in ("status", "note", "problems", "applied", "decision", "steps", "questions",
                                            "summary", "approx", "seconds", "renames", "decision_evidence", "user_change", "doc_pages") if k in old})
            rec["answer_sha"] = old["answer_sha"]
            return
        if rec["kind"] == "write_doc" and not allowed_pages(ds, by_id[rec["unit"]]):
            rec.update(status="unknown", note="у задачи нет страниц документации, которые можно править")
            return
        obtain(rec)
        chk = check_answer(path, rec)
        rec["answer_sha"] = _digest(path) if path.is_file() else None
        if chk.get("missing"):
            if rec["id"] in errors:
                rec.update(status="rejected", problems=[errors[rec["id"]]], note=errors[rec["id"]])
            return
        if not chk["ok"]:
            rec.update(status="rejected", problems=[chk["error"]], note=chk["error"])
            return
        finish(rec, chk)
        a = chk["answer"]
        if rec["kind"] == "release_notes":
            rec["_answer"] = a
            return
        if a["status"] == "unknown" and not a.get("edits"):
            rec.update(status="unknown", note=rec["summary"])
            return
        v = verify_answer(ds, by_id[rec["unit"]], rec["kind"], a, docs, conf, rec["id"])
        ops = apply_ops(ds, docs, rec["unit"], v) if v["ops"] else []
        rec.update(applied=[{k: o[k] for k in ("file", "what", "find", "replace", "evidence")} for o in ops], approx=v["approx"], notes=v["notes"][:10],
                   renames=[{"unit": rec["unit"], "lang": re.sub(r"^docs/MD_(\w+)/.*$", r"\1", o["file"]), "old": a, "new": b}
                            for o in ops for a, b in rename_pairs(o["find"], o["replace"])])
        if rec["kind"] == "decide" and not v["decision_problems"] and a["status"] == "done":
            rec["decision"] = a.get("decision")
            rec["decision_evidence"] = v["decision_evidence"]
            change = a.get("user_change")
            if isinstance(change, str):
                rec["user_change"] = change.strip()
            proposed = a.get("doc_pages")
            if isinstance(proposed, list):
                rec["doc_pages"] = [page for page in proposed if isinstance(page, str)]
        if v["problems"]:
            rec.update(status="partial" if ops else "rejected", problems=v["problems"],
                       note="; ".join(v["problems"][:2]) + (f"; и еще: {len(v['problems']) - 2}" if len(v["problems"]) > 2 else ""))
        elif rec["kind"] == "write_doc" and a["status"] == "done" and not ops:
            rec.update(status="no_edits", note=rec["summary"])          # проверить вручную: задача видимая, а правок нет
        else:
            rec.update(status=a["status"], note=rec["summary"])

    def attempt(base: Dict[str, Any], rn: bool = False) -> List[Dict[str, Any]]:
        """Первая попытка и, если ответ отклонен, одна повторная. Возвращает записи заданий."""
        r1 = new_rec(base)
        (evaluate_rn if rn else evaluate)(r1)
        out = [r1]
        empty_confirmed = (
            translation and base["kind"] == "write_doc" and r1["status"] == "no_edits"
            and bool(editorial_citations(by_id[base["unit"]]))
        )
        if r1["status"] in ("rejected", "partial") or empty_confirmed:
            problems = r1["problems"]
            if empty_confirmed:
                problems = ["Факт подтвержден, но правок нет. Повтори попытку с ближайшим подходящим фрагментом. "
                            "Если изменение уже полностью описано или точное место установить нельзя, объясни причину."]
            r2 = new_rec({**base, "id": base["id"] + "__retry"}, retry_of=base["id"], problems_before=problems,
                         pending_units=r1.get("pending_units"),
                         first_sha=r1.get("answer_sha"))
            (evaluate_rn if rn else evaluate)(r2)
            if r2["status"] == "rejected":
                r2["status"] = "dropped"
            out.append(r2)
        return out

    def leaf(rs: List[Dict[str, Any]]) -> Dict[str, Any]:
        return rs[-1]

    if launch:                                    # агент запускается в своей папке: она должна быть собрана до запуска
        refresh_workspace(ds, [new_rec(b) for b in queue], prompts, by_id, translation)

    # --- решения и правки по задачам, затем устаревшие названия
    pending_decide = False
    for base in [b for b in queue if b["kind"] != "release_notes"]:
        rs = attempt(base)
        recs += rs
        last = leaf(rs)
        if base["kind"] == "decide":
            if last["status"] == "prepared":
                pending_decide = True
            elif last["status"] == "done" and last.get("decision"):
                uid = base["unit"]
                by_id[uid]["_decision_change"] = last.get("user_change", "")
                by_id[uid]["_decision_evidence"] = last.get("decision_evidence", [])
                allowed = set(allowed_pages(ds, by_id[uid]))
                by_id[uid]["_decision_pages"] = list(dict.fromkeys(
                    page for page in last.get("doc_pages", []) if f"docs/MD_eng/docs/{page}" in allowed
                ))[:3]
                row = by_id[uid].get("_fact", {})
                final[uid] = last["decision"]
                if row.get("rn") == "include" and final[uid] in ("screens", "skip"):
                    final[uid] = "rn"
                elif row.get("rn") == "review" and final[uid] in ("doc", "langs", "rn"):
                    row.update(rn="include", claim="", quote="")

    for uid, unit in by_id.items():
        if final.get(uid) == "agent" and unit.get("_fact", {}).get("rn") == "include" and not pending_decide:
            final[uid] = "rn"

    # --- решение агента «править документацию»: задание на правку создается сразу, а не при следующем запуске
    for u in units:
        decided_here = [r for r in recs if r["unit"] == u["id"] and r["kind"] == "decide"]
        if decisions.get(u["id"]) == "agent" and final.get(u["id"]) in ("doc", "langs") \
                and not any(r["applied"] for r in decided_here):          # правки могли прийти уже в ответе decide
            base = {"id": f"{unit_dir(u['id'])}__write_doc", "unit": u["id"], "kind": "write_doc"}
            recs += attempt(base)

    # --- проверки документации после всех правок: исправляется то, что появилось в этом релизе или лежит на правленных страницах
    docs.save()
    touched = {re.sub(r"^docs/MD_\w+/docs/", "", a["file"]) for r in recs for a in r["applied"] if a["file"].startswith("docs/")}
    if not pending_decide and any(r["kind"] in ("write_doc", "stale") for r in recs):
        renames = [x for r in recs if r["kind"] != "checks" for x in r.get("renames", [])]
        release_pages = touched | {c["doc"] for u in units if final.get(u["id"], "skip") != "skip" for c in u["doc_candidates"]}
        fixes = CHK.findings_to_fix(CHK.run_checks(ds), touched, CHK.rename_findings(ds, renames),
                                    CHK.outdated_names(ds, release_pages, _ui_vocabulary(ds)),
                                    CHK.dead_names(ds, release_pages, _ui_vocabulary(ds)))
        auto = CHK.apply_auto_names(ds, docs, fixes)          # однозначные замены названий вносит код
        if auto:
            rows = []
            for a in auto:
                m = re.match(r"^docs/MD_(\w+)/docs/(.+)$", a["file"])
                rows.append(f"| (код) | {m.group(1)} | {m.group(2)} | {a['what']} | К6 |\n")
            trace = ds.result_dir / "trace.md"
            save_text(trace, (read_text(trace) or "") + "".join(rows))
            prompts["auto_names"] = ""
            recs.append({"id": "auto_names", "unit": "AUTO", "kind": "checks", "status": "done", "note": "названия заменены кодом",
                         "problems": [], "applied": auto, "decision": None, "steps": [], "questions": [], "summary": "",
                         "approx": [], "answer_sha": None, "seconds": None})
            fixes = [x for x in fixes if not x.get("auto")]
        cu = checks_unit(fixes)
        if cu:
            by_id[CHECKS_ID] = cu
            recs += attempt({"id": "checks_fix", "unit": CHECKS_ID, "kind": "checks"})
        else:                                     # находок нет (в том числе после исправления): прежние записи сохраняются в журнале
            for i in ("checks_fix", "checks_fix__retry"):
                if i in prev:
                    recs.append(prev[i])
                    prompts[i] = read_text(w / "tasks" / f"{i}.md") or ""      # задание прошлого запуска: заново его не строим

    docs.save()

    # --- release notes: после решений по всем спорным задачам
    rn_lines: Dict[str, Dict[str, str]] = {}
    rn_skipped: Dict[str, str] = {}

    def evaluate_rn(rec) -> None:
        """Строки принимаются по задачам; принятые копятся между попытками, release notes собираются из них."""
        if pending_decide:
            rec["status"] = "waiting"
            return
        evaluate(rec)
        a = rec.pop("_answer", None)
        if rec["status"] == "rejected" or a is None:
            return
        expected = [u["id"] for u in units if final.get(u["id"]) in ("doc", "rn", "langs")
                    and u.get("_fact", {}).get("rn", "include") == "include"
                    and u["id"] not in rn_lines and u["id"] not in rn_skipped]
        groups = release_groups(by_id, {uid: final[uid] for uid in expected})
        rows = a.get("lines") or []
        if translation:
            for row in rows:
                if isinstance(row, dict) and isinstance(row.get("task"), str):
                    row["also_tasks"] = groups.get(row["task"], [])
        v = verify_rn({"lines": rows}, expected)
        rn_lines.update(v["lines"])
        rn_skipped.update(v["skipped"])
        what = "файлы RU и EN собраны кодом"
        if rn_skipped:
            what += "; без строки по решению агента: " + "; ".join(f"{u} ({why[:80]})" for u, why in rn_skipped.items())
        rec.update(summary=rec["summary"], applied=[{"file": f"release notes: строк {len(rn_lines)}", "what": what}])
        if v["problems"]:
            rec["pending_units"] = [uid for uid in expected if uid not in rn_lines]
            probs = [f"{u}: {x}" for u, ps in v["problems"].items() for x in ps]
            rec.update(status="partial", problems=probs, note="; ".join(probs[:2]))
        else:
            rec.update(status="done", note=rec["summary"])

    for base in [b for b in queue if b["kind"] == "release_notes"]:
        recs += attempt(base, rn=True)

    wrote_notes = any(r["kind"] == "release_notes" and r["applied"] for r in recs)
    if wrote_notes:
        DRAFT.write_release_notes(ds, units, final, index, rn_lines)

    else:
        # Earlier runs may already have replaced the historical file. Restore it
        # from the old snapshot without regenerating notes while tickets are pending.
        for lang in ds.langs:
            target = ds.result_dir / f"MD_{lang}/docs" / P.RELEASE_NOTES_DIR / ds.versions["release_notes_file"]
            if (releases.parse_release_notes(read_text(target) or "") or {}).get("version") == ds.release:
                DRAFT.preserve_previous_note(ds, lang, target)

    pages = {}
    for record in recs:
        for op in record["applied"]:
            if op.get("file", "").startswith("docs/"):
                pages.setdefault(op["file"], []).append({"task": record["unit"], **op})
    if wrote_notes:
        for lang in ds.langs:
            page = f"docs/MD_{lang}/docs/{P.RELEASE_NOTES_DIR}/{ds.versions['release_notes_file']}"
            field = {"rus": "ru", "eng": "en"}[lang]
            pages[page] = [{"task": uid, "what": row[field]} for uid, row in rn_lines.items()]
    save_json(ds.agent_dir / "page_changes.json", pages)

    for r in recs:
        if r["id"] in seconds:
            r["seconds"] = seconds[r["id"]]
    for r in recs:
        r.setdefault("seconds", None)

    # --- итог
    for r in recs:
        if r["unit"] in by_id or r["unit"] is None:
            prompts[r["id"]] = render_task(ds, r, by_id, conf, final)
    refresh_workspace(ds, recs, prompts, by_id, translation)
    ds.agent_dir.mkdir(parents=True, exist_ok=True)
    if (w / "progress.md").is_file():
        shutil.copyfile(w / "progress.md", ds.agent_dir / "progress.md")
    if wrote_notes:
        save_json(ds.agent_dir / "release_lines.json", rn_lines)
    save_json(qpath, {"command": command, "launched": launch, "built_at": time.time(), "items": recs})
    save_json(ds.agent_dir / "final_decisions.json", final)
    return {"items": recs, "final": final, "launched": launch, "command": command}


def summary_md(ds, res: Dict[str, Any], decisions: Dict[str, str]) -> str:
    recs = res["items"]
    counts: Dict[str, int] = {}
    for r in recs:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    L = [f"# Журнал работы агента: {ds.name}", "",
         "Состояние: " + (", ".join(f"{NAMES[k]} - {v}" for k, v in sorted(counts.items())) or "заданий нет") + ".", ""]
    waiting = [r["id"] for r in recs if r["status"] == "prepared"]
    if waiting and not res["launched"]:
        L += [f"Откройте в редакторе только папку `{ds.rel(workspace(ds))}` и дайте агенту задания из `tasks/` по порядку "
              "из `AGENTS.md`, затем запустите `agent` еще раз. Ждут ответа: " + ", ".join(waiting) + ".", ""]
    total = sum(r.get("seconds") or 0 for r in recs)
    if total:
        L += [f"Время агента: {total // 60} мин {total % 60} с. Ход работы: `agent/progress.md`.", ""]
    L += ["| Задание | Состояние | Решение | Правок | Время | Итог |", "| --- | --- | --- | --- | --- | --- |"]
    for r in recs:
        sec = r.get("seconds")
        t = f"{sec // 60}:{sec % 60:02d}" if sec is not None else "-"
        L.append(f"| {r['id']} | {NAMES[r['status']]} | {r.get('decision') or '-'} | {len(r['applied'])} | {t} | "
                 f"{(r.get('note') or '-').replace('|', '/')[:200]} |")
    detail = [r for r in recs if r["status"] not in ("prepared", "waiting")]
    if detail:
        L += ["", "## Подробности", ""]
    for r in detail:
        L += [f"### {r['id']}: {NAMES[r['status']]}", ""]
        if r["summary"]:
            L += [f"Итог агента: {r['summary']}", ""]
        if r["problems"]:
            L += ["Причины отклонения:", ""] + [f"- {p}" for p in r["problems"]] + [""]
        if r["applied"]:
            L += ["Внесено кодом:", ""] + [f"- `{a['file']}`: {a['what']}" for a in r["applied"]] + [""]
        if r["approx"]:
            L += [f"Цитат принято с поправкой на опечатку: {len(r['approx'])}.", ""]
        if r["questions"]:
            L += ["Замечания агента (ответа не требуют):", ""] + [f"- {q}" for q in r["questions"]] + [""]
        if r["steps"]:
            L += ["Шаги агента:", ""] + [f"- {x}" for x in r["steps"]] + [""]
    changed = {k: v for k, v in res["final"].items() if decisions.get(k) != v}
    if changed:
        L += ["", "## Решения агента", ""] + [f"- {k}: {V.DECISION_TEXT[v]}" for k, v in changed.items()]
    return "\n".join(L) + "\n"
