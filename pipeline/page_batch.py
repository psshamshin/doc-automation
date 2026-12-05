"""Stage result pages and the matching agent journal, then publish changed files once."""
import hashlib
import os
import shutil
import sqlite3
import tempfile
from contextlib import contextmanager
from copy import copy
from pathlib import Path

from . import product as P
from .common import load_json, save_json
from .layout import DatasetError

DRAFT = ".page-draft"
MANIFEST = "publish.json"


def fingerprint(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def publish(root):
    draft = root / DRAFT
    manifest = draft / MANIFEST
    if not manifest.is_file():
        return
    rows = load_json(manifest)
    for row in rows:
        target = root / row["file"]
        if fingerprint(target) not in (row["before"], row["after"]):
            raise DatasetError(f"Во время сборки изменился файл {target}. Черновик сохранен в {draft}.")
    for row in rows:
        target = root / row["file"]
        if fingerprint(target) == row["after"]:
            continue
        if row["after"] is None:
            target.unlink()
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        # A crash leaves either the previous or the complete new file.
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
            pending = Path(tmp.name)
        try:
            shutil.copy2(draft / row["file"], pending)
            os.replace(pending, target)
        finally:
            pending.unlink(missing_ok=True)
    manifest.unlink()
    shutil.rmtree(draft)


@contextmanager
def run_lock(root):
    db = sqlite3.connect(root / ".run-lock.sqlite", timeout=0)
    try:
        try:
            db.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            raise DatasetError(f"Не удалось заблокировать папку прогона {root}: {exc}") from exc
        publish(root)
        yield
    finally:
        db.close()


@contextmanager
def page_batch(ds):
    draft = ds.run_dir / DRAFT
    if draft.exists():
        shutil.rmtree(draft)  # Completed publication was recovered under run_lock.
    draft.mkdir()
    staged = copy(ds)
    staged._output_root = draft
    before = {}
    for name in (P.OUT_RESULT, P.OUT_AGENT):
        src = ds.run_dir / name
        if src.is_dir():
            shutil.copytree(src, draft / name)
            for path in (draft / name).rglob("*"):
                if path.is_file():
                    before[path.relative_to(draft)] = fingerprint(path)
    yield staged
    rows = []
    for name in (P.OUT_RESULT, P.OUT_AGENT):
        for path in sorted((draft / name).rglob("*")):
            if path.is_file():
                key = path.relative_to(draft)
                after = fingerprint(path)
                if before.get(key) != after:
                    rows.append({"file": key.as_posix(), "before": before.get(key), "after": after})
    for key in sorted(before):
        if not (draft / key).exists():
            rows.append({"file": key.as_posix(), "before": before[key], "after": None})
    save_json(draft / "publish.tmp", rows)
    os.replace(draft / "publish.tmp", draft / MANIFEST)
    publish(ds.run_dir)
