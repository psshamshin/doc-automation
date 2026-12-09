"""Профиль продукта: выбор по документации, подстановка в правила, база знаний по продуктам."""

import tempfile
import unittest
from pathlib import Path

from pipeline import profile as PROF
from pipeline import releases as R
from tests.helpers import DEMO, ROOT


def docs(root: Path, text: str) -> Path:
    p = root / "docs" / "src" / "MD_rus" / "docs" / "installation-manual" / "055.md"
    p.parent.mkdir(parents=True)
    p.write_text(text, encoding="utf-8")
    return root


class ChooseTest(unittest.TestCase):
    def test_product_is_recognized_by_its_marker_in_the_docs(self):
        with tempfile.TemporaryDirectory() as t:
            d3 = docs(Path(t) / "p3", "| `SECURE_UI_TAG` | Тег образа. По умолчанию: `2.7.3`. |")
            d2 = docs(Path(t) / "p2", "SECURE_CLIENT_VER=2.9.4")
            self.assertEqual(PROF.choose(ROOT, {}, [d3])["name"], "point3")
            self.assertEqual(PROF.choose(ROOT, {}, [d2])["name"], "point2")
            self.assertEqual(PROF.choose(ROOT, {"product": "point3"}, [d2])["name"], "point3")    # dataset.json сильнее
            with self.assertRaises(PROF.ProfileError):
                PROF.choose(ROOT, {"product": "nope"}, [d2])

    def test_profile_is_applied_to_common_rules(self):
        r = PROF.rules_for(ROOT, "point3")
        self.assertEqual(r["attribution"]["app_dir"], "apps/point3")
        self.assertEqual(r["product"]["jira_point_tag"], "point3")
        self.assertIn("apps/point", r["product"]["other_app_dirs"])
        self.assertEqual(PROF.rules_for(ROOT)["attribution"]["app_dir"], "apps/point")

    def test_reference_docs_do_not_choose_the_product(self):
        with tempfile.TemporaryDirectory() as t:
            later = docs(Path(t), "SECURE_UI_TAG")
            notes = later / "docs/src/MD_rus/docs/release-notes"
            notes.mkdir()
            (notes / "020.md").write_text("# [0.2.0]\n")
            base = DEMO / "docs-previous-release"
            self.assertEqual(PROF.choose(ROOT, {}, [base, later])["name"], "point2")

    def test_every_profile_has_the_required_fields(self):
        need = {"name", "title", "short", "detect_in_docs", "app_dir", "entry_dirs", "app_translations_dir", "ui_component",
                "ui_version_label", "ui_version_regex", "guide_dirs", "doc_map", "product"}
        for name, p in PROF.load_all(ROOT).items():
            self.assertFalse(need - set(p), name)
            self.assertTrue((ROOT / p["doc_map"]).is_file(), name)


class KnowledgeTest(unittest.TestCase):
    def test_releases_are_looked_up_within_the_product(self):
        kn = {"releases": [{"release": "2.3.0", "ui": "2.11.1"}, {"release": "3.1.0", "ui": "2.11.1", "product": "point3"}]}
        self.assertEqual(R.find_by_ui(kn, "2.11.1")["release"], "2.3.0")
        self.assertEqual(R.find_by_ui(kn, "2.11.1", "point3")["release"], "3.1.0")


if __name__ == "__main__":
    unittest.main()
