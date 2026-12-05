"""Build a local, line-addressable evidence log from the actual inputs and accepted edits."""
import html
import json
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from . import changelog, docs, product, profile, validation, releases
from .common import load_json, save_json, save_text


def optional(path, default):
    return load_json(path) if path.is_file() else default


def build(ds):
    units = {u["id"]: u for u in optional(ds.data_dir / "05_units.json", {}).get("units", [])}
    facts = optional(ds.run_dir / "facts/results.json", {})
    facts = {r["id"]: r for r in (facts.get("rows", []) if isinstance(facts, dict) else facts)}
    workspace = ds.run_dir / product.OUT_WORKSPACE
    records = []
    new = ds.slot(product.SLOT_CODE_NEW)
    log_path = new / profile.app_changelog(ds.profile)
    release_entries = {}
    if log_path.is_file():
        for version in changelog.parse_changelog(log_path):
            for i, entry in enumerate(version["entries"], 1):
                release_entries[f"{version['version']}#{i}"] = entry
    jira_template = validation.jira_template(ds)

    @lru_cache(maxsize=256)
    def lines(path):
        return path.read_text(encoding="utf-8", errors="replace").splitlines() if path.is_file() else []

    def location(path, start, end, role):
        content = lines(path)
        if not (1 <= start <= end <= len(content)):
            return None
        return {"file": str(path.resolve()), "start": start, "end": end, "role": role,
                "snippet": "\n".join(content[start-1:min(end,start+5)])[:1600]}

    def exact(path, quote, role):
        if not quote.strip() or not path.is_file():
            return None
        content = "\n".join(lines(path))
        position = content.find(quote)
        if position < 0 or content.find(quote, position + 1) >= 0:
            return None
        start = content.count("\n", 0, position) + 1
        return location(path, start, start + quote.count("\n"), role)

    def add(uid, page, title, evs, target=None, replacement="", status="applied"):
        refs = []
        unit = units.get(uid, {})
        for entry in unit.get("entries", []):
            actual = release_entries.get(entry["id"])
            if actual:
                refs.append(location(log_path, actual["line_start"], actual["line_end"], "Запись задачи"))
        for ev in evs:
            if not isinstance(ev, dict):
                continue
            src, quote = str(ev.get("source", "")), str(ev.get("quote", ""))
            located = None
            if src.startswith(("sources/", "docs/")) and ".." not in Path(src).parts:
                located = exact(workspace / src, quote, "Цитата агента")
            if src in ("changelog", "материалы задания") and quote:
                located = exact(log_path, quote, "Цитата агента")
            if not located and src in ("jira", "материалы задания") and quote:
                for path in ds.jira_files():
                    located = exact(path, quote, "Выгрузка Jira")
                    if located:
                        break
            if quote and (src.startswith("sources/") or src in ("code", "i18n", "материалы задания")):
                old = ds.slot(product.SLOT_CODE_OLD)
                material = quote.lstrip("+-").strip()
                candidates = []
                for f in unit.get("files", []):
                    path = Path(f["path"])
                    if path.is_absolute() or ".." in path.parts or not f.get("relevant"):
                        continue
                    root = old if quote.startswith("-") else new
                    raw = exact(root / path, material, "Исходный код")
                    if raw:
                        candidates.append(raw)
                if len(candidates) == 1:
                    refs.extend(candidates)
            if located:
                refs.append(located)
            elif quote:
                refs.append({"role": "Цитата агента", "label": src, "snippet": quote})
        target_ref = exact(target, replacement, "Результат") if target else None
        url = jira_template.replace("{key}", uid) if unit.get("task") else ""
        records.append({"id":len(records)+1, "task":uid, "page":page, "title":title, "status":status,
                        "target":target_ref, "refs":[r for r in refs if r],
                        "jira":url if urlsplit(url).scheme in ("http","https") else ""})

    for item in optional(ds.agent_dir / "queue.json", {}).get("items", []):
        if not item.get("applied"):
            continue
        try:
            answer = optional(workspace / "answers" / (item["id"] + ".json"), {})
        except json.JSONDecodeError:
            answer = {}
        if not isinstance(answer, dict):
            answer = {}
        for op in item.get("applied", []):
            page = op.get("file", "")
            if not page.startswith("docs/") or ".." in Path(page).parts:
                continue
            matches = [e for e in (answer.get("edits") or []) if isinstance(e, dict) and e.get("file")==page and e.get("what")==op["what"]]
            edit = op if "evidence" in op else matches[0] if len(matches)==1 else {}
            target = ds.result_dir / page[5:]
            add(item["unit"], page, op["what"], edit.get("evidence", []), target, edit.get("replace", ""))
            if op.get("label"):
                labels = optional(ds.data_dir / "03_i18n_rows.json", {}).get("new", [])
                for name in sorted({r["file"] for r in labels if r["value"] == op["label"]}):
                    ref = exact(new / name, op["label"], "Перевод интерфейса")
                    if ref:
                        records[-1]["refs"].append(ref)
    release_lines = optional(ds.agent_dir / "release_lines.json", {})
    # Older runs lack release_lines.json. Keep only lines actually present in the rendered notes.
    if not (ds.agent_dir / "release_lines.json").exists():
        for path in sorted((workspace / "answers").glob("release_notes*.json")):
            try:
                answer = optional(path, {})
            except json.JSONDecodeError:
                continue
            for row in answer.get("lines", []) if isinstance(answer, dict) else []:
                if isinstance(row, dict) and row.get("task"):
                    release_lines[row["task"]] = row
    for uid, row in release_lines.items():
        for lang, field in (("rus","ru"),("eng","en")):
            page = f"docs/MD_{lang}/docs/{product.RELEASE_NOTES_DIR}/{ds.versions['release_notes_file']}"
            target = ds.result_dir / page[5:]
            claim = row.get(field, "")
            if claim and any(claim in line for line in lines(target)):
                quote = facts.get(uid, {}).get("quote")
                evidence = [{"source": "материалы задания", "quote": quote}] if quote else []
                add(uid, page, claim, evidence, target, claim)
    for uid, row in facts.items():
        quote = row.get("quote", "")
        source = "changelog" if any(quote and quote in e["text"] for e in units.get(uid, {}).get("entries", [])) else "материалы задания"
        page = row.get("page", "")
        if page:
            page = f"docs/MD_{ds.profile.get('guide_language', ds.langs[0])}/docs/{page}"
        add(uid, page, row.get("claim") or row.get("reason",""),
            [{"source":source,"quote":quote}] if quote else [], status=row["rn"])
    # Include mechanical version replacements and other rule-driven fixes in the same log.
    review = optional(ds.data_dir / "07_review.json", {})
    for op in review.get("code_edits", []):
        lang, path = op.get("lang"), op.get("file")
        if not lang or not path:
            continue
        add("Версия", f"docs/MD_{lang}/docs/{path}", f"{op['variable']}: {op['old']} → {op['new']}", [])
        pkg = new / profile.app_package_json(ds.profile)
        ref = exact(pkg, '"version": "' + ds.versions["ui_new"] + '"', "Версия пакета")
        if ref and op["variable"] == ds.profile["ui_version_label"]:
            records[-1]["refs"].append(ref)
        target = ds.result_dir / f"MD_{lang}/docs" / path
        hits = [n for n, text in enumerate(lines(target), 1) if op["variable"] in text and op["new"] in text]
        if len(hits) == 1:
            records[-1]["target"] = location(target, hits[0], hits[0], "Результат")
    for lang in ds.langs:
        folder = product.RELEASE_NOTES_DIR
        old_root = ds.slot(product.SLOT_DOCS_OLD)
        name = ds.versions["release_notes_file"]
        old_notes = docs.docs_root(old_root, lang) / folder
        previous = old_notes / name
        old_info = releases.parse_release_notes("\n".join(lines(previous)))
        if not old_info:
            continue
        result = ds.result_dir / f"MD_{lang}/docs" / folder
        for archive in sorted(result.glob("*.md")):
            if archive.name == name or (old_notes / archive.name).exists():
                continue
            if not lines(archive) or lines(archive)[1:] != lines(previous)[1:]:
                continue
            add("История релизов", f"docs/MD_{lang}/docs/{folder}/{archive.name}",
                f"Сохранена предыдущая запись из {name}", [], archive, lines(archive)[0])
            records[-1]["refs"].append(location(previous, 1, len(lines(previous)), "Предыдущая запись"))
            build_file = old_root / ".gitlab-ci.yml"
            for n, line in enumerate(lines(build_file), 1):
                if line.strip().startswith("BUILD_MARK:"):
                    records[-1]["refs"].append(location(build_file, n, n, "Версия сборки документации"))
                    break
            nav = result / ".pages"
            added = [line for line in lines(nav) if line.strip() == "- " + archive.name]
            if len(added) == 1:
                add("История релизов", f"docs/MD_{lang}/docs/{folder}/.pages",
                    "Добавлена ссылка на предыдущий выпуск", [], nav, added[0])
                records[-1]["refs"].append(location(archive, 1, 1, "Предыдущий выпуск"))
    return records


def write(ds):
    records = build(ds)
    save_json(ds.run_dir / "sources.json", records)
    esc = html.escape
    parts = ['<!doctype html><html lang="ru"><meta charset="utf-8"><title>Источники изменений</title>',
             '<style>body{font:16px/1.5 system-ui;max-width:940px;margin:32px auto;padding:0 20px;color:#273342}article{border-top:1px solid #ccd4dc;padding:14px 0}article:target{background:#fff8da}pre{white-space:pre-wrap;overflow-wrap:anywhere}small{color:#586778}a{color:#174f96}h3{margin:4px 0}summary{cursor:pointer}</style><h1>Источники изменений</h1>']
    for row in records:
        parts.append(f'<article id="r{row["id"]}"><small>{esc(row["task"])} · {esc(row["status"])} · {esc(row["page"])}</small><h3>{esc(row["title"])}</h3>')
        if row["jira"]:
            parts.append(f'<a href="{esc(row["jira"], quote=True)}">Задача Jira</a> ')
        for ref in ([row["target"]] if row["target"] else []) + row["refs"]:
            label = ref["role"]
            if ref.get("file"):
                path = Path(ref["file"])
                label += f' · {path.name} · строки {ref["start"]}–{ref["end"]}'
                link = f'<a href="{esc(path.as_uri(),quote=True)}">{esc(str(path))}</a>'
            else:
                label += " · " + ref.get("label","")
                link = ""
            parts.append(f'<details><summary>{esc(label)}</summary>{link}<pre>{esc(ref["snippet"])}</pre></details>')
        if not row["refs"]:
            parts.append('<small>Точная ссылка на основание отсутствует в данных прогона.</small>')
        parts.append('</article>')
    save_text(ds.run_dir / "sources.html", "\n".join(parts) + "</html>")
    return records
