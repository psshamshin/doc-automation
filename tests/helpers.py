"""Общее для тестов: пути и сборка задач на придуманных данных (без записи на диск)."""

import os
from pathlib import Path

from pipeline import changelog as CL
from pipeline import i18n_extract as I18N
from pipeline import import_graph as IG
from pipeline import product as P
from pipeline import profile as PROF
from pipeline import tree_diff as TD
from pipeline import units as U
from pipeline.common import load_json

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "tests" / "data" / "demo"
OLD, NEW = DEMO / P.SLOT_CODE_OLD, DEMO / P.SLOT_CODE_NEW
RULES = PROF.rules_for(ROOT)                       # общие правила с профилем POINT 2
DOC_MAP = load_json(DEMO / "doc_map.json")
UI_OLD, UI_NEW = "0.8.0", "0.10.0"


def entry(text, tags=(), type_="change", task="GUI-1", eid="1.0.0#1"):
    """Запись ченджлога с вычисленными метками и признаками."""
    e = {"id": eid, "task": task, "version": "1.0.0", "section": "", "type": type_, "tags": list(tags),
         "text": text, "code_refs": []}
    e["_markers"] = sorted(U._markers(e, RULES))
    e["_flags"] = U.entry_flags(e, RULES)
    return e


def demo_units():
    cl = CL.collect(NEW / "apps/point/CHANGELOG.md", UI_OLD, UI_NEW)
    code = TD.diff_trees(OLD, NEW, RULES, None)
    entry_dirs = RULES["attribution"]["entry_dirs"]
    reach = set(IG.reachable_from(OLD, entry_dirs)["files"]) | set(IG.reachable_from(NEW, entry_dirs)["files"])
    rows_old, rows_new = I18N.extract_tree(OLD, RULES), I18N.extract_tree(NEW, RULES)
    locs = RULES["i18n"]["diff_locales"]
    units = U.build_units(cl, code, reach, rows_old, rows_new, lambda a, b: I18N.diff_strings(a, b, locs),
                          [], {}, RULES, DOC_MAP)
    return {u["id"]: u for u in units}


# ---------------------------------------------------------------- рабочая папка с придуманными данными

import shutil
import tempfile
import unittest

from pipeline import cli as CLI


class Workdir(unittest.TestCase):
    """Копия придуманных данных и папка результатов во временной папке."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.data = self.tmp / "data"
        shutil.copytree(DEMO, self.data)
        self.out = self.tmp / "out"

    def collect(self):
        from pipeline import run as RUN
        from pipeline.layout import Dataset
        self.ds = Dataset(str(self.data), out=str(self.out))
        RUN.collect(self.ds)
        return self.ds

    def cli(self, command, *extra):
        CLI.main([command, str(self.data), "--out", str(self.out), *extra])
