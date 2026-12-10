"""Отбор исправлений для повторной проверки документации."""

from __future__ import annotations

from difflib import unified_diff
from hashlib import sha256
import json
from pathlib import Path

from .common import load_json, save_json


def capture(ws: Path):
    result = ws / "result"
    files = {
        path.relative_to(ws).as_posix(): path.read_text(encoding="utf-8", errors="replace")
        for path in sorted(result.rglob("*"))
        if path.is_file() and (path.suffix == ".md" or path.name == ".pages")
        and path.resolve().is_relative_to(result.resolve())
    }
    targets = ws / "work/review-targets.json"
    return {"files": files, "targets": load_json(targets) if targets.is_file() else {}}


def digest(snapshot):
    return sha256(json.dumps(snapshot, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def save_snapshot(path: Path, snapshot):
    temp = path.with_suffix(".tmp")
    save_json(temp, snapshot)
    temp.replace(path)


def snapshot_path(root: Path, number: int):
    return root / f"round-{number}-snapshot.json"


def paths_for(uid, files):
    if uid.startswith("rn:"):
        return {path for path in files if "/docs/release-notes/" in path and path.endswith(".md")}
    parts = uid.split(":", 2)
    if len(parts) < 3:
        return set()
    return {path for path in files if path.endswith(f"/docs/{parts[1]}")}


def prepare(ws: Path, root: Path, number: int, current):
    snapshot = capture(ws)
    previous_round = current.get("snapshot_round")
    previous_path = snapshot_path(root, previous_round)
    full = previous_round is None or not previous_path.is_file()
    scope = {"full": full, "snapshot": digest(snapshot), "fixed": {}, "changes": {},
             "targets": sorted(snapshot["targets"]) if full else [], "issues": []}
    if not full:
        previous = load_json(previous_path)
        old, new = previous["files"], snapshot["files"]
        files = old.keys() | new.keys()
        changed = {path for path in files if old.get(path) != new.get(path)}
        receipt = root / f"fix-{number - 1}.json"
        try:
            fixed = load_json(receipt).get("fixed") if receipt.is_file() else {}
        except (OSError, ValueError, AttributeError):
            fixed = None
        if not isinstance(fixed, dict):
            scope["issues"].append(f"{receipt.name}: нужен объект fixed")
            fixed = {}
        for uid, paths in fixed.items():
            if (uid not in current["pending"] or not isinstance(paths, list) or not paths
                    or not all(isinstance(path, str) and path in files for path in paths)):
                scope["issues"].append(f"{uid}: нужны ID открытого замечания и пути файлов результата")
                continue
            if not changed.intersection(paths):
                scope["issues"].append(f"{uid}: в заявленных файлах нет изменений")
                continue
            scope["fixed"][uid] = sorted(set(paths))
        marked = {path for paths in scope["fixed"].values() for path in paths}
        scope["issues"].extend(f"{path}: изменение не указано в {receipt.name}" for path in sorted(changed - marked))
        for path in sorted(changed & marked):
            scope["changes"][path] = "\n".join(line.rstrip("\n") for line in unified_diff(
                old.get(path, "").splitlines(keepends=True), new.get(path, "").splitlines(keepends=True),
                fromfile=path, tofile=path, n=5,
            ))
        for uid, target in snapshot["targets"].items():
            if previous["targets"].get(uid) == target and uid in current.get("checked", []):
                continue
            if paths_for(uid, new) & changed & marked:
                scope["targets"].append(uid)
            else:
                scope["issues"].append(f"{uid}: новый или измененный пункт без заявленного исправления")
        for uid in previous["targets"].keys() - snapshot["targets"].keys():
            if not paths_for(uid, old) & changed & marked:
                scope["issues"].append(f"{uid}: пункт снят без заявленного изменения")
        scope["targets"].sort()
    save_json(root / f"round-{number}-scope.json", scope)
    return scope
