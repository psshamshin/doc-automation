"""Журнал независимой проверки. Непроверенные замечания переходят в следующий раунд."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from .common import load_json, save_json, save_text
from . import review_scope

DIRECTORIES = {"map": "work/code-map/reviews", "doc-map": "work/doc-map-reviews", "docs": "work/review/rounds"}


def directory(ws: Path, kind: str) -> Path:
    return ws / DIRECTORIES[kind]


def state(ws: Path, kind: str) -> Dict[str, Any]:
    path = directory(ws, kind) / "pending.json"
    return load_json(path) if path.is_file() else {"round": 0, "pending": {}}


def clean(ws: Path, kind: str) -> bool:
    current = state(ws, kind)
    if current["round"] <= 0 or current["pending"] or current.get("error"):
        return False
    if kind != "docs" or "snapshot_round" not in current:
        return True
    snapshot = review_scope.snapshot_path(directory(ws, kind), current["snapshot_round"])
    return snapshot.is_file() and load_json(snapshot) == review_scope.capture(ws)


def has_snapshot(ws: Path, current):
    number = current.get("snapshot_round")
    return number is not None and review_scope.snapshot_path(directory(ws, "docs"), number).is_file()


def prepare_docs(ws: Path, number: int):
    root = directory(ws, "docs")
    root.mkdir(parents=True, exist_ok=True)
    current = state(ws, "docs")
    if number != current["round"] + 1:
        raise ValueError("номер раунда не следует за последней записью")
    return review_scope.prepare(ws, root, number, current)


def _required_text(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"нужно непустое поле {label}")
    return value.strip()


def _read_round(path, previous, number, targets=None, fixed=None):
    data = load_json(path)
    if not isinstance(data, dict) or not all(isinstance(data.get(k), list) for k in ("new", "resolved")):
        raise ValueError("нужны массивы new и resolved")
    checked = data.get("checked", [])
    if targets is not None and (not isinstance(checked, list)
            or not all(isinstance(item, str) and item in targets for item in checked)):
        raise ValueError("checked должен содержать только ID из work/review-targets.json")
    pending = dict(previous)
    closed = {}
    for row in data["resolved"]:
        uid = row.get("id") if isinstance(row, dict) else None
        if not isinstance(uid, str) or uid not in pending:
            raise ValueError(f"неизвестное или повторное закрытие {uid}")
        if fixed is not None and uid not in fixed:
            raise ValueError(f"{uid}: исправление не было заявлено и не входит в этот раунд")
        evidence = _required_text(row.get("evidence"), "evidence")
        closed[uid] = evidence
        del pending[uid]
    existing = {(x["description"], x["source"]) for x in pending.values()}
    by_key = {x["key"]: uid for uid, x in pending.items() if x.get("key")}
    for i, row in enumerate(data["new"], 1):
        if not isinstance(row, dict):
            raise ValueError("замечание должно быть объектом")
        description = _required_text(row.get("description"), "description")
        source = _required_text(row.get("source"), "source")
        key = row.get("key")
        if targets is not None or key is not None:
            key = _required_text(key, "key")
        if key in by_key:
            issue = pending[by_key[key]]
            if source not in issue["source"].splitlines():
                pending[by_key[key]] = {**issue, "source": issue["source"] + "\n" + source}
        elif (description, source) not in existing:
            uid = f"R{number}-{i:03}"
            pending[uid] = {"description": description, "source": source}
            if key:
                pending[uid]["key"] = key
                by_key[key] = uid
            existing.add((description, source))
    return pending, closed, checked if targets is not None else []


def record(ws: Path, kind: str, number: int) -> Dict[str, Any]:
    root = directory(ws, kind)
    current = state(ws, kind)
    if number != current["round"] + 1:
        raise ValueError("номер раунда не следует за последней записью")
    pending, closed, error = current["pending"], {}, None
    targets_path = ws / "work/review-targets.json"
    scope_path = root / f"round-{number}-scope.json"
    checked = set(current.get("checked", []))
    snapshot_round = current.get("snapshot_round")
    try:
        targets = set(load_json(targets_path)) if kind == "docs" and targets_path.is_file() else None
        scoped = kind == "docs" and scope_path.is_file()
        if kind == "docs" and snapshot_round is not None and not scoped:
            raise ValueError("Сначала подготовьте файл объема проверки")
        snapshot = None
        allowed, fixed = targets, None
        if scoped:
            scope = load_json(scope_path)
            snapshot = review_scope.capture(ws)
            if scope["issues"] or scope["snapshot"] != review_scope.digest(snapshot):
                raise ValueError("Объем проверки устарел или содержит незаявленные исправления")
            allowed = set(scope["targets"]) if targets is not None else None
            fixed = None if scope["full"] else set(scope["fixed"])
        pending, closed, verified = _read_round(root / f"round-{number}.json", pending, number, allowed, fixed)
        if targets is not None:
            invalidated = allowed if scoped else set()
            checked = ((checked - invalidated) | set(verified)) & targets
            if targets - checked:
                missing = ", ".join(sorted(targets - checked))
                error = f"Не охвачены пункты проверки: {missing}"
                if scoped:
                    pending = {**current["pending"], **pending}
                    closed = {}
        if snapshot is not None and not error:
            review_scope.save_snapshot(review_scope.snapshot_path(root, number), snapshot)
            snapshot_round = number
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
    if kind == "docs" and targets_path.is_file():
        next_state["checked"] = sorted(checked)
    if snapshot_round is not None:
        next_state["snapshot_round"] = snapshot_round
    save_text(root / f"round-{number}.md", "\n".join(lines))
    temp = root / "pending.tmp"
    save_json(temp, next_state)
    temp.replace(root / "pending.json")
    return next_state
