"""Общее для скриптов навыка: рабочая папка, пакет pipeline из нее, набор данных."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def root() -> Path:
    start = Path(os.environ.get("DOC_WORKSPACE") or Path.cwd()).resolve()
    for d in (start, *start.parents):
        if (d / "work").is_dir() and (d / "sources").is_dir() and (d / "tools" / "pipeline").is_dir():
            return d
    sys.exit("рабочая папка не найдена: запустите скрипт из папки, подготовленной командой "
             "`python3 -m pipeline skill <набор> --out <папка> --prepare-only` проекта doc-automation")


def dataset():
    ws = root()
    sys.path.insert(0, str(ws / "tools"))
    from pipeline.layout import Dataset
    return Dataset(str(ws / "sources"), out=str(ws))


def task_file(ws: Path, uid: str) -> Path:
    return ws / "work" / "tasks" / f"{uid.replace(':', '_').replace('#', '_')}.md"
