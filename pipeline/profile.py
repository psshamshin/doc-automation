"""Профиль продукта: все, чем продукты (POINT 2, POINT 3) отличаются друг от друга.

Профили лежат в knowledge/products/<имя>.json. Остальные правила общие (knowledge/rules.json). Продукт определяется по
документации и снимкам кода. Явный выбор задается полем "product" в dataset.json набора данных.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Dict, List, Optional

from .common import load_json, read_text, semver_key

PRODUCTS_DIR = "knowledge/products"
DEFAULT = "point2"


class ProfileError(Exception):
    pass


def load_all(base: Path) -> Dict[str, Dict[str, Any]]:
    d = base / PRODUCTS_DIR
    return {p.stem: dict(load_json(p), name=p.stem) for p in sorted(d.glob("*.json"))} if d.is_dir() else {}


def _mentions(docs_root: Path, marker: str) -> bool:
    for p in docs_root.rglob("*.md"):
        if marker in (read_text(p) or ""):
            return True
    return False


def choose(base: Path, overrides: Dict[str, Any], docs_roots: List[Path],
           code_roots: Optional[List[Path]] = None) -> Dict[str, Any]:
    """Выбирает профиль из настроек, документации или однозначно опознанных снимков кода."""
    from . import releases

    profiles = load_all(base)
    if not profiles:
        raise ProfileError(f"нет профилей продуктов в {PRODUCTS_DIR}")
    name = overrides.get("product")
    if name:
        if name not in profiles:
            raise ProfileError(f"продукт {name} не найден, есть: " + ", ".join(profiles))
        return profiles[name]
    matching_code = {n: p for n, p in profiles.items() if code_roots
                     and all((root / p["app_dir"]).is_dir() and releases.ui_version_of(root, p) for root in code_roots)}
    candidates = matching_code or profiles
    versions = [(root, releases.docs_releases(root) or releases.docs_releases(root, "eng")) for root in docs_roots]
    if versions:
        # Если рядом есть материалы для сравнения, профиль определяет только базовая документация.
        def version_key(item):
            return semver_key(item[1][0]["version"]) if item[1] else (0, 0, 0)
        oldest = min(map(version_key, versions))
        versions = [item for item in versions if version_key(item) == oldest]
    hits = [n for n, p in candidates.items() if p.get("detect_in_docs")
            and any(_mentions(root, p["detect_in_docs"]) for root, _ in versions)]
    if len(hits) == 1:
        return profiles[hits[0]]
    if hits:
        candidates = {n: candidates[n] for n in hits}
    components = {key for _, history in versions for item in history[:1] for key in item["components"]}
    by_component = [n for n, p in candidates.items() if p["ui_component"] in components]
    if len(by_component) == 1:
        return candidates[by_component[0]]
    if len(candidates) == 1 and matching_code:
        return next(iter(candidates.values()))
    raise ProfileError("продукт не определился по входным данным. Укажите product в dataset.json или --product. "
                       "Доступные профили: " + ", ".join(profiles))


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
