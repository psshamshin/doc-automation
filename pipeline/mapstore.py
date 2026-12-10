"""Проверенные снимки карт и сравнение их источников между релизами."""

from __future__ import annotations

import hashlib
import json
import posixpath
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import quote, unquote

from . import docs
from . import product as P
from .common import load_json, semver_key

CODE_INVENTORY_VERSION = 2


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def code_inventory(cm: Dict[str, Any], root: Path, *, legacy=False) -> Dict[str, str]:
    screens = {}
    for screen in cm["screens"]:
        facts = dict(screen)
        # Номер строки помогает найти маршрут, а его смещение не меняет описание экрана.
        if not legacy and "router" in facts:
            facts["router"] = re.sub(r":\d+$", "", facts["router"])
        screens[screen["path"]] = facts
    inventory = {}
    for name, module in cm["modules"].items():
        facts = {k: v for k, v in module.items() if k not in ("new", "docs_eng", "docs_rus")}
        facts["doc_pages"] = {lang: sorted(x["page"] for x in module[lang]) for lang in ("docs_eng", "docs_rus")}
        facts["files"] = {f: digest((root / f).read_bytes()) for f in module["files"]}
        facts["screens"] = [screens[p] for p in module["screens"] if p in screens]
        inventory[name] = digest(json.dumps(facts, sort_keys=True).encode())
    return inventory


def doc_inventory(ds) -> Dict[str, str]:
    inventory = {}
    for lang in ds.langs:
        root = docs.docs_root(ds.slot(P.SLOT_DOCS_OLD), lang)
        for path in sorted(root.rglob("*")):
            if (path.suffix == ".md" or path.name == ".pages") and path.is_file():
                inventory[f"{lang}/{path.relative_to(root).as_posix()}"] = digest(path.read_bytes())
    return inventory


def doc_problems(text: str, pages: Dict[str, str], guide_dirs: list) -> list:
    english = {p.removeprefix("eng/") for p in pages if p.startswith("eng/")}
    required = sorted(p for p in english if p.endswith(".md")
                      and (p == "index.md" or p.split("/")[0] in [*guide_dirs, "includes"]))
    problems = [f"страница не упомянута: {p}" for p in required if p not in text]
    for p in sorted(set(re.findall(r"`([\w./-]+\.md)`", text))):
        if "/" in p and posixpath.normpath(p) not in english:
            problems.append(f"упомянута несуществующая страница: {p}")
    return problems


def delta(previous: Dict[str, str], current: Dict[str, str]) -> Dict[str, list]:
    return {
        "added": sorted(current.keys() - previous.keys()),
        "changed": sorted(k for k in previous.keys() & current.keys() if previous[k] != current[k]),
        "removed": sorted(previous.keys() - current.keys()),
    }


class Store:
    def __init__(self, base: Path, product: str):
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", product):
            raise ValueError(f"недопустимое имя профиля продукта: {product}")
        self.root = base / "knowledge" / "maps" / product

    def _path(self, kind: str, version: str) -> Path:
        return self.root / kind / f"{quote(version, safe='')}.json"

    def find(self, kind: str, version: str, **scope: Any) -> Optional[Dict[str, Any]]:
        """Выбирает снимок этой версии или ближайший более ранний в той же области."""
        exact = self._path(kind, version)
        candidates = [exact] if exact.is_file() else []
        if version != "unknown":
            target = semver_key(version)
            older = [(semver_key(unquote(p.stem)), p) for p in exact.parent.glob("*.json")
                     if p != exact and p.stem != "unknown"]
            candidates += [p for key, p in sorted(older, reverse=True) if key < target]
        for path in candidates:
            entry = load_json(path)
            if entry.get("schema") == 1 and all(entry.get(k) == v for k, v in scope.items()):
                return entry
        return None

    def save(self, kind: str, version: str, entry: Dict[str, Any]) -> Path:
        path = self._path(kind, version)
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as out:
            tmp = Path(out.name)
            try:
                json.dump(dict(entry, schema=1, version=version), out, ensure_ascii=False, indent=2)
                out.write("\n")
                out.close()
                tmp.replace(path)
            finally:
                tmp.unlink(missing_ok=True)
        return path
