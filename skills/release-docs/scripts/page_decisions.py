"""Механическая проверка решений по связанным страницам."""
from __future__ import annotations

import json
from pathlib import PurePosixPath


def problems(ws, roots, changes):
    selected = set(json.loads((ws / "data/skill_tasks.json").read_text(encoding="utf-8"))["tasks"])
    try:
        data = json.loads((ws / "work/page-decisions.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return [f"work/page-decisions.json: {error}"]
    groups = data.get("groups") if isinstance(data, dict) else None
    if not isinstance(groups, list):
        return ["work/page-decisions.json: нужен список groups"]
    issues, seen = [], set()
    for n, group in enumerate(groups, 1):
        ids = group.get("ids") if isinstance(group, dict) else None
        if not isinstance(ids, list) or not ids or not all(isinstance(x, str) for x in ids):
            issues.append(f"Группа {n}: нужен непустой список ID")
            continue
        label = ", ".join(ids)
        for uid in ids:
            if uid in seen or uid not in selected:
                issues.append(f"{uid}: ID повторяется или отсутствует в наборе прогона")
            seen.add(uid)
        decision, pages = group.get("decision"), group.get("pages")
        if (decision not in ("doc", "rn", "skip") or not isinstance(pages, list)
                or not isinstance(group.get("reason"), str) or not group["reason"].strip()):
            issues.append(f"{label}: нужны decision, reason и список pages")
            continue
        listed, updated = set(), 0
        for page in pages:
            rel = page.get("path") if isinstance(page, dict) else None
            status = page.get("status") if isinstance(page, dict) else None
            if (not isinstance(rel, str) or PurePosixPath(rel).is_absolute()
                    or ".." in PurePosixPath(rel).parts or PurePosixPath(rel).suffix != ".md"
                    or rel in listed):
                issues.append(f"{label}: неверный или повторный путь страницы: {rel}")
                continue
            listed.add(rel)
            if (status not in ("updated", "unchanged", "open")
                    or any(not isinstance(page.get(key), str) or not page[key].strip() for key in ("reason", "source"))):
                issues.append(f"{label} {rel}: нужны status, reason и source")
                continue
            if status == "updated":
                updated += 1
                if not all((root / rel).is_file() and rel in changes.get(lang, {}) for lang, root in roots.items()):
                    issues.append(f"{label} {rel}: правка не найдена во всех языках")
            elif status == "open":
                issues.append(f"{label} {rel}: решение осталось открытым")
            elif not any((root / rel).is_file() for root in roots.values()):
                issues.append(f"{label} {rel}: страница не найдена")
        if decision == "doc" and not updated:
            issues.append(f"{label}: решение doc требует хотя бы одной страницы со статусом updated")
        elif decision != "doc" and updated:
            issues.append(f"{label}: статус updated требует решения doc")
    issues.extend(f"{uid}: решение не записано" for uid in sorted(selected - seen))
    return issues
