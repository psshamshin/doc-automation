"""Гейты сборки: что видно только в dev, решает итоговый код, а не пометки в записях списка изменений."""

import tempfile
import unittest
from pathlib import Path

from pipeline import import_graph as IG
from pipeline import units as U
from tests.helpers import RULES, entry

NO_I18N = {"added": [], "removed": [], "changed": []}


class GatesTest(unittest.TestCase):
    def test_dev_conditions_are_found_in_code_but_not_in_mocks(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            (root / "src" / "__mocks__").mkdir(parents=True)
            (root / "src/router.tsx").write_text("// TODO\n{!!import.meta.env.DEV && (\n  <Route path='/edit-v2' />\n)}\n<Route path='/va' />\n", encoding="utf-8")
            (root / "src/__mocks__/api.ts").write_text("if (import.meta.env.DEV) start()\n", encoding="utf-8")
            files = ["src/router.tsx", "src/__mocks__/api.ts"]
            gates = IG.build_gates(root, files, RULES["visibility"]["build_gate_regex"], skip=lambda f: "__mocks__" in f)
            self.assertEqual([(g["path"], g["line"]) for g in gates], [("src/router.tsx", 2)])
            self.assertIn("/edit-v2", gates[0]["code"])


class EntryWithoutFilesTest(unittest.TestCase):
    def test_mocks_alone_do_not_hide_an_entry_without_files(self):
        on = entry("разделы включены на всех сборках; удалены моки и DEV-гейты", eid="1.0.0#1")
        mocks = entry("удален временный таргет", eid="1.0.0#2")
        files = [{"path": "packages/api/__mocks__/a.ts", "category": "mocks"}]
        v = U.decide_visibility([on, mocks], files, NO_I18N, RULES, {"1.0.0#2": {files[0]["path"]}})
        self.assertNotEqual(v["value"], "not_visible")
        v = U.decide_visibility([mocks], files, NO_I18N, RULES, {"1.0.0#2": {files[0]["path"]}})
        self.assertEqual((v["value"], v["rule"]), ("not_visible", "Г4"))


if __name__ == "__main__":
    unittest.main()
