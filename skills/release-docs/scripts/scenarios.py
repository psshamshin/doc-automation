"""Факты, связанные места и выпуск заметок по сценариям."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from functools import lru_cache
from pathlib import PurePosixPath


KEY = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
SOURCE = re.compile(r"(sources/.+):([1-9][0-9]*)(?:-([1-9][0-9]*))?")


def enabled(ws):
    path = ws / "data/skill_tasks.json"
    return path.is_file() and json.loads(path.read_text(encoding="utf-8")).get("plan_version") == 2


def text(value):
    return isinstance(value, str) and bool(value.strip())


def key(value):
    return isinstance(value, str) and KEY.fullmatch(value) is not None


def validate(ws, group):
    """Проверяет форму и адреса доказательств. Смысл ссылок проверяет рецензент."""
    issues = []

    @lru_cache(maxsize=None)
    def line_count(path):
        return len(path.read_text(encoding="utf-8", errors="replace").splitlines())

    def citation(value):
        match = SOURCE.fullmatch(value) if isinstance(value, str) else None
        if not match or ".." in PurePosixPath(match[1]).parts:
            return False
        path = (ws / match[1]).resolve()
        if not path.is_relative_to((ws / "sources").resolve()) or not path.is_file():
            return False
        return int(match[2]) <= int(match[3] or match[2]) <= line_count(path)

    facts = group.get("facts", [])
    if not isinstance(facts, list):
        return ["facts: нужен список"]
    known = set()
    for fact in facts:
        if not isinstance(fact, dict) or not key(fact.get("id")) or fact["id"] in known:
            issues.append("facts: для каждого факта нужен уникальный id")
            continue
        fid = fact["id"]
        known.add(fid)
        if not text(fact.get("statement")) or not all(citation(fact.get(field)) for field in ("source", "product_source")):
            issues.append(f"{fid}: нужны statement и две точные ссылки sources/файл:строки (поведение и применимость)")

    used = set()

    def use(ids, label):
        if (not isinstance(ids, list) or not ids or not all(isinstance(fid, str) and fid in known for fid in ids)
                or len(set(ids)) != len(ids)):
            issues.append(f"{label}: нужны уникальные id подтвержденных facts")
        else:
            used.update(ids)

    if group["decision"] != "skip":
        if not key(group.get("scenario")):
            issues.append("нужен scenario в виде короткого ключа")
        use(group["release_note"].get("facts"), "release_note")
    elif known:
        issues.append("для skip список facts должен быть пустым")

    for page in group["pages"]:
        sections = page.get("sections")
        if not isinstance(sections, list) or not sections:
            issues.append(f"{page['path']}: нужен список sections")
            continue
        section_ids = set()
        updated = False
        for section in sections:
            if (not isinstance(section, dict) or not key(section.get("id")) or section["id"] in section_ids
                    or not text(section.get("location")) or not text(section.get("expected"))
                    or section.get("status") not in ("updated", "unchanged", "open")):
                issues.append(f"{page['path']}: для места нужны уникальный id, location, status и expected")
                continue
            section_ids.add(section["id"])
            if section["status"] == "updated":
                updated = True
                use(section.get("facts"), f"{page['path']} {section['id']}")
        if (page["status"] == "updated") != updated or any(
            isinstance(section, dict) and section.get("status") == "open" for section in sections
        ) and page["status"] != "open":
            issues.append(f"{page['path']}: согласуйте статус страницы со статусами ее мест")
    if known - used:
        issues.append(f"факты без назначения: {', '.join(sorted(known - used))}")
    return issues


def candidates(groups):
    return [{"scenario": group["scenario"], "ids": group["ids"], "en": group["release_note"]["en"]}
            for group in groups if group["decision"] != "skip"]


def links(ws, groups):
    path = ws / "work/scenario-links.json"
    if not path.is_file():
        return {}, {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or set(data) - {"aliases", "preferred"}:
        raise ValueError("work/scenario-links.json: допустимы поля aliases и preferred")
    aliases = data.get("aliases", {})
    preferred = data.get("preferred", {})
    by_task = {uid: row["scenario"] for row in candidates(groups) for uid in row["ids"]}
    names = set(by_task.values())
    if not isinstance(aliases, dict) or any(
        not isinstance(target, str) or alias not in names or target not in names or target in aliases
        for alias, target in aliases.items()
    ):
        raise ValueError("work/scenario-links.json: укажите пары существующих сценариев без цепочек")
    if not isinstance(preferred, dict) or any(
        not isinstance(uid, str) or uid not in by_task or aliases.get(by_task[uid], by_task[uid]) != scenario
        for scenario, uid in preferred.items()
    ):
        raise ValueError("work/scenario-links.json: preferred должен указывать задачу того же сценария")
    return aliases, preferred


def notes(groups, aliases, preferred):
    buckets = defaultdict(list)
    for group in groups:
        if group["decision"] != "skip":
            scenario = group["scenario"]
            buckets[aliases.get(scenario, scenario)].append(group)
    for scenario, rows in buckets.items():
        uid = preferred.get(scenario)
        primary = next((row for row in rows if uid in row["ids"]), None)
        if primary is None:
            primary = next((row for row in rows if row["scenario"] == scenario), rows[0])
        yield {**primary["release_note"], "scenario": scenario,
               "ids": sorted({task for row in rows for task in row["ids"]})}


def review_targets(groups, release_notes):
    targets = {f"rn:{note['scenario']}": {"ids": note["ids"], "expected": note["en"]}
               for note in release_notes}
    for group in groups:
        for page in group["pages"]:
            for section in page["sections"]:
                if section["status"] == "updated":
                    uid = f"{min(group['ids'])}:{page['path']}:{section['id']}"
                    targets[uid] = {"ids": group["ids"], "location": section["location"],
                                    "expected": section["expected"], "facts": section["facts"]}
    return targets
