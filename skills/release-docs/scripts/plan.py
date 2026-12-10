"""Сохраняет решения групп и собирает страницы, журнал и release notes из них."""

from __future__ import annotations

import argparse
from collections import defaultdict
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import tempfile

import _ws
from page_decisions import group_problems
import scenarios


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, text, *, create=False):
    if not create and path.is_file() and path.read_text(encoding="utf-8") == text:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        tmp = Path(handle.name)
        handle.write(text)
    try:
        if create:
            os.link(tmp, path)
        else:
            tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def write_json(path, value, *, create=False):
    write(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n", create=create)


def inputs(ws):
    files = sorted((ws / "work/decisions").glob("*.json"))
    return {path: read_json(path) for path in files}


def selected_tasks(ws):
    return set(read_json(ws / "data/skill_tasks.json")["tasks"])


def validate(selected, groups, ws=None):
    issues = group_problems(selected, groups, {})
    seen = set()
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("ids"), list):
            continue
        ids = group["ids"]
        label = ", ".join(map(str, ids))
        seen.update(uid for uid in ids if isinstance(uid, str))
        if group.get("decision") in ("doc", "rn"):
            note = group.get("release_note")
            if (not isinstance(note, dict) or note.get("category") not in ("new", "change", "fix")
                    or any(not isinstance(note.get(key), str) or not note[key].strip()
                           for key in ("section", "en", "ru"))):
                issues.append(f"{label}: для release_note нужны category, section, en и ru")
        pages = group.get("pages")
        for page in pages if isinstance(pages, list) else ():
            if not isinstance(page, dict) or page.get("status") != "updated":
                continue
            name = page.get("path")
            if isinstance(name, str) and name.startswith("release-notes/"):
                issues.append(f"{label}: release notes собираются из release_note")
            proposal = page.get("proposal")
            if not isinstance(proposal, str) or not proposal.strip():
                issues.append(f"{label}: добавьте предложение для {page.get('path')}")
    missing = sorted(selected - seen)
    if ws is not None and scenarios.enabled(ws) and len(issues) == len(missing):
        for group in groups:
            label = ", ".join(group["ids"])
            issues.extend(f"{label}: {issue}" for issue in scenarios.validate(ws, group))
    return {"missing": missing, "issues": issues}


def record(ws, source, replace=False):
    group = read_json(source)
    selected = selected_tasks(ws)
    errors = validate(selected, [group], ws)
    missing_messages = {f"{uid}: решение не записано" for uid in errors["missing"]}
    problems = [issue for issue in errors["issues"] if issue not in missing_messages]
    if problems:
        raise ValueError("\n".join(problems))
    ids = sorted(group["ids"])
    key = sha256(json.dumps(ids, ensure_ascii=False).encode()).hexdigest()[:20]
    dest = ws / "work/decisions" / f"{key}.json"
    registered = inputs(ws)
    overlap = set(ids).intersection(uid for path, stored in registered.items()
                                     if path != dest for uid in stored["ids"])
    if overlap:
        raise ValueError(f"У задач уже есть другая группа: {', '.join(sorted(overlap))}")
    if dest in registered and registered[dest] == group:
        return
    if dest in registered and not replace:
        raise ValueError(f"Группа уже сохранена: {dest.name}. Для ее уточнения используйте --replace.")
    if replace and dest not in registered:
        raise ValueError("Для --replace укажите точный список задач уже сохраненной группы")
    write_json(dest, group, create=not replace)


def by_page(groups, aliases=None):
    pages = defaultdict(list)
    aliases = aliases or {}
    for group in groups:
        for page in group["pages"]:
            if page["status"] == "updated":
                item = {"ids": group["ids"], **page}
                if "scenario" in group:
                    scenario = group["scenario"]
                    item["scenario"] = aliases.get(scenario, scenario)
                pages[page["path"]].append(item)
    return dict(sorted(pages.items()))


def collect(ws):
    groups = sorted(inputs(ws).values(), key=lambda group: group["ids"])
    status = validate(selected_tasks(ws), groups, ws)
    aliases = {}
    if not status["issues"] and scenarios.enabled(ws):
        write_json(ws / "work/scenario-candidates.json", scenarios.candidates(groups))
        try:
            aliases, _ = scenarios.links(ws, groups)
        except ValueError as error:
            status["issues"].append(str(error))
    write_json(ws / "work/plan-status.json", status)
    if not status["issues"]:
        write_json(ws / "work/page-plan.json", by_page(groups, aliases))
    return groups, status


def report_rows(groups):
    lines = ["# Журнал решений", ""]
    for group in groups:
        ids = ", ".join(group["ids"])
        lines.extend([f"## {ids}", "", f"Решение `{group['decision']}`. {group['reason']}", ""])
        if group.get("source"):
            lines.append(f"- Источник {group['source']}")
        if group.get("scenario"):
            lines.append(f"- Сценарий `{group['scenario']}`.")
        for fact in group.get("facts", []):
            lines.append(f"- Факт `{fact['id']}`. {fact['statement']} Поведение: {fact['source']}. Сборка: {fact['product_source']}.")
        for page in group["pages"]:
            lines.append(f"- `{page['path']}` (`{page['status']}`). {page['reason']}. Источник {page['source']}")
            for section in page.get("sections", []):
                lines.append(f"  - {section['location']} (`{section['status']}`). {section['expected']}")
        if group.get("release_note"):
            lines.append(f"- Release note. {group['release_note']['en']}")
        for item in group.get("questions", []):
            lines.append(f"- Вопрос для уточнения. {item['question']} Источник {item['source']}")
        lines.append("")
    return "\n".join(lines)


def publish(ws, langs, groups, *, build_notes, baseline=None):
    pages = by_page(groups)
    drafts = ws / "work/page-drafts"
    decisions = ws / "work/page-decisions.json"
    old_pages = by_page(read_json(decisions)["groups"]) if decisions.is_file() else {}
    additions = []
    missing = []
    for lang in langs:
        source_root = drafts / f"MD_{lang}/docs"
        output_root = ws / f"result/MD_{lang}/docs"
        for name in pages:
            path = source_root / name
            text = path.read_text(encoding="utf-8") if path.is_file() else ""
            if not text.strip():
                missing.append(path.relative_to(ws).as_posix())
            else:
                additions.append((output_root / name, text))
        if baseline is not None:
            for name in sorted(old_pages.keys() - pages.keys()):
                original = baseline[lang] / name
                text = original.read_text(encoding="utf-8") if original.is_file() else None
                additions.append((output_root / name, text))
        nav_dirs = {parent for name in pages.keys() | old_pages.keys() for parent in PurePosixPath(name).parents}
        for directory in sorted(nav_dirs):
            path = source_root / directory / ".pages"
            if path.is_file():
                additions.append((output_root / directory / ".pages", path.read_text(encoding="utf-8")))

    write_json(ws / "work/draft-status.json", {"missing": missing})
    if missing:
        raise ValueError("Не все черновики готовы. Список в work/draft-status.json.")

    planned = scenarios.enabled(ws)
    notes = (list(scenarios.notes(groups, *scenarios.links(ws, groups))) if planned else
             [{**group["release_note"], "ids": group["ids"]} for group in groups
              if group["decision"] in ("doc", "rn")])
    for target, _ in additions:
        if not target.resolve().is_relative_to((ws / "result").resolve()):
            raise ValueError(f"Путь за пределами result: {target}")
    for target, content in additions:
        if content is None:
            target.unlink(missing_ok=True)
        else:
            write(target, content)
    write_json(decisions, {"groups": groups})
    write_json(ws / "work/release-notes.json", {"lines": notes})
    if planned:
        write_json(ws / "work/review-targets.json", scenarios.review_targets(groups, notes))
    write(ws / "work/log.md", report_rows(groups))
    build_notes()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("record")
    add.add_argument("file", type=Path)
    add.add_argument("--replace", action="store_true")
    commands.add_parser("collect")
    commands.add_parser("publish")
    args = parser.parse_args()
    ws = _ws.root()
    try:
        if args.command == "record":
            record(ws, args.file, args.replace)
            return
        groups, status = collect(ws)
        if status["issues"]:
            raise ValueError("Разбор не завершен. Подробности в work/plan-status.json.")
        if args.command == "publish":
            import rn
            ds = _ws.dataset()
            from pipeline import docs, product

            baseline = {lang: docs.docs_root(ds.slot(product.SLOT_DOCS_OLD), lang) for lang in ds.langs}
            publish(ws, ds.langs, groups, build_notes=rn.main, baseline=baseline)
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
