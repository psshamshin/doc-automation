"""Профиль продукта: все, чем продукты (POINT 2, POINT 3) отличаются друг от друга.

Профили лежат в knowledge/products/<имя>.json. Остальные правила общие (knowledge/rules.json). Продукт выбирается сам по
документации прошлого релиза (у каждого профиля своя строка-признак, например переменная версии интерфейса); указать его
явно можно полем "product" в dataset.json набора данных.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Dict, List

from .common import load_json, read_text

PRODUCTS_DIR = "knowledge/products"
DEFAULT = "point2"


class ProfileError(Exception):
    pass


def load_all(base: Path) -> Dict[str, Dict[str, Any]]:
    d = base / PRODUCTS_DIR
    return {p.stem: load_json(p) for p in sorted(d.glob("*.json"))} if d.is_dir() else {}


def _mentions(docs_root: Path, marker: str) -> bool:
    for p in docs_root.rglob("*.md"):
        if marker in (read_text(p) or ""):
            return True
    return False


def choose(base: Path, overrides: Dict[str, Any], docs_roots: List[Path]) -> Dict[str, Any]:
    """Профиль из dataset.json, иначе тот, чья строка-признак есть в документации, иначе профиль по умолчанию."""
    profiles = load_all(base)
    if not profiles:
        raise ProfileError(f"нет профилей продуктов в {PRODUCTS_DIR}")
    name = overrides.get("product")
    if name:
        if name not in profiles:
            raise ProfileError(f"продукт {name} не найден, есть: " + ", ".join(profiles))
        return profiles[name]
    hits = [n for n, p in profiles.items() if p.get("detect_in_docs") and any(_mentions(d, p["detect_in_docs"]) for d in docs_roots)]
    if len(hits) == 1:
        return profiles[hits[0]]
    return profiles.get(DEFAULT) or next(iter(profiles.values()))


def apply(rules: Dict[str, Any], profile: Dict[str, Any]) -> Dict[str, Any]:
    """Общие правила с подставленными настройками продукта."""
    r = copy.deepcopy(rules)
    r["attribution"]["app_dir"] = profile["app_dir"]
    r["attribution"]["entry_dirs"] = profile["entry_dirs"]
    r["i18n"]["app_translations_dir"] = profile["app_translations_dir"]
    r["product"] = dict(profile["product"], title=profile["short"])
    return r


def rules_for(base: Path, name: str = DEFAULT) -> Dict[str, Any]:
    """Общие правила с настройками продукта name: для тестов и отладки без набора данных."""
    from . import product as P
    return apply(load_json(base / P.RULES_FILE), load_all(base)[name])


def app_package_json(profile: Dict[str, Any]) -> str:
    return profile.get("package_json") or f"{profile['app_dir']}/package.json"


def app_changelog(profile: Dict[str, Any]) -> str:
    return profile.get("changelog") or f"{profile['app_dir']}/CHANGELOG.md"
