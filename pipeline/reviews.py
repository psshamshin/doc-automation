"""Журнал независимой проверки. Непроверенные замечания переходят в следующий раунд."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from .common import load_json, save_json, save_text

DIRECTORIES = {"map": "work/code-map/reviews", "doc-map": "work/doc-map-reviews", "docs": "work/review/rounds"}


def directory(ws: Path, kind: str) -> Path:
    return ws / DIRECTORIES[kind]


def state(ws: Path, kind: str) -> Dict[str, Any]:
    path = directory(ws, kind) / "pending.json"
    return load_json(path) if path.is_file() else {"round": 0, "pending": {}}


def clean(ws: Path, kind: str) -> bool:
    current = state(ws, kind)
    return current["round"] > 0 and not current["pending"] and not current.get("error")


def _required_text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"нужно непустое поле {label}")
    return value.strip()


def _read_round(path, previous, number):
    data = load_json(path)
    if not isinstance(data, dict) or not all(isinstance(data.get(k), list) for k in ("new", "resolved")):
        raise ValueError("нужны массивы new и resolved")
    pending = dict(previous)
    closed = {}
    for row in data["resolved"]:
        uid = row.get("id") if isinstance(row, dict) else None
        if not isinstance(uid, str) or uid not in pending:
            raise ValueError(f"неизвестное или повторное закрытие {uid}")
        evidence = _required_text(row.get("evidence"), "evidence")
        closed[uid] = evidence
        del pending[uid]
    existing = {(x["description"], x["source"]) for x in pending.values()}
    for i, row in enumerate(data["new"], 1):
        if not isinstance(row, dict):
            raise ValueError("замечание должно быть объектом")
        description = _required_text(row.get("description"), "description")
        source = _required_text(row.get("source"), "source")
        if (description, source) not in existing:
            pending[f"R{number}-{i:03}"] = {"description": description, "source": source}
            existing.add((description, source))
    return pending, closed


def record(ws: Path, kind: str, number: int) -> Dict[str, Any]:
    root = directory(ws, kind)
    current = state(ws, kind)
    if number != current["round"] + 1:
        raise ValueError("номер раунда не следует за последней записью")
    pending, closed, error = current["pending"], {}, None
    try:
        pending, closed = _read_round(root / f"round-{number}.json", pending, number)
    except (OSError, ValueError) as exc:
        error = str(exc)
    lines = [f"# Проверка, раунд {number}", "", "## Открытые замечания", ""]
    for uid, issue in pending.items():
        lines.append(f"- **{uid}**. {issue['description']} Доказательство: {issue['source']}")
    if not pending:
        lines.append("Нет.")
    if closed:
        lines += ["", "## Закрытые в этом раунде", ""]
        lines += [f"- **{uid}**. {evidence}" for uid, evidence in closed.items()]
    if error:
        lines += ["", "## Ошибка отчета", "", error]
    lines += ["", f"Открытых замечаний: {len(pending)}", ""]
    next_state = {"round": number, "pending": pending, "error": error}
    save_text(root / f"round-{number}.md", "\n".join(lines))
    temp = root / "pending.tmp"
    save_json(temp, next_state)
    temp.replace(root / "pending.json")
    return next_state
