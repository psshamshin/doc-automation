import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest


SCRIPTS = Path(__file__).resolve().parents[1] / "skills/release-docs/scripts"
sys.path.insert(0, str(SCRIPTS))
import page_decisions
import terms
sys.path.remove(str(SCRIPTS))


class ReleaseSkillChecksTest(unittest.TestCase):
    def test_locale_files_pair_by_key_and_module(self):
        rows = [
            {"file": "app/translations/en/archive.ts", "locale": "en", "key": "title", "value": "Archive"},
            {"file": "app/translations/ru/archive.ts", "locale": "ru", "key": "title", "value": "Архив"},
            {"file": "other/i18n.ts", "locale": "ru", "key": "title", "value": "Другое"},
        ]
        result = list(terms.ui_labels(rows, {"en": "eng", "ru": "rus"}, lambda x: x == "Archive", "eng",
                                      "translations/en/archive.ts"))
        self.assertEqual(result, [
            "Archive [app/translations/en/archive.ts#title] -> Архив [app/translations/ru/archive.ts#title]"
        ])

    def test_glossary_reports_document_and_exact_term_line(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "terms.md").write_text("# Список терминов\n|Термин|Определение|\n|Событие|Факт детекции|\n")
            (root / "page.md").write_text("# Раздел\n|Событие|Фильтр|\n")
            self.assertEqual(list(terms.glossary_labels(root, lambda x: x == "Событие", "")),
                             ["terms.md:3: Событие - Факт детекции"])

    def test_coverage_requires_every_task_and_bilingual_update(self):
        with TemporaryDirectory() as directory:
            ws = Path(directory)
            for folder in ("data", "work", "eng", "rus"):
                (ws / folder).mkdir()
            (ws / "data/skill_tasks.json").write_text(json.dumps({"tasks": ["APP-1", "APP-2"]}))
            roots = {lang: ws / lang for lang in ("eng", "rus")}
            for root in roots.values():
                (root / "page.md").write_text("# Guide\n")
            group = {"ids": ["APP-1"], "decision": "doc", "reason": "New workflow",
                     "pages": [{"path": "page.md", "status": "updated", "reason": "Steps added", "source": "app.ts:12"}]}
            path = ws / "work/page-decisions.json"
            path.write_text(json.dumps({"groups": [group]}))
            issues = page_decisions.problems(ws, roots, {"eng": {"page.md": None}})
            self.assertEqual(len(issues), 2)
            group["ids"].append("APP-2")
            path.write_text(json.dumps({"groups": [group]}))
            self.assertEqual(page_decisions.problems(ws, roots, {lang: {"page.md": None} for lang in roots}), [])

    def test_coverage_requires_a_bilingual_note_and_evidence_for_an_unedited_task(self):
        with TemporaryDirectory() as directory:
            ws = Path(directory)
            (ws / "data").mkdir()
            (ws / "work").mkdir()
            (ws / "data/skill_tasks.json").write_text(json.dumps({"tasks": ["APP-1", "APP-2"]}))
            groups = [{"ids": ["APP-1"], "decision": "rn", "pages": [],
                       "reason": "Visible fix", "source": "CHANGELOG.md:10"},
                      {"ids": ["APP-2"], "decision": "skip", "pages": [], "reason": "Tests only"}]
            (ws / "work/page-decisions.json").write_text(json.dumps({"groups": groups}))
            notes = ws / "work/release-notes.json"
            notes.write_text(json.dumps({"lines": [{"ids": ["APP-2"], "en": "Fixed", "ru": "Исправлено"}]}))
            result = page_decisions.coverage(ws, {}, {})
            self.assertFalse(result["missing"])
            self.assertEqual(len(result["issues"]), 3)
            groups[1]["source"] = "diff: tests/test_a.py"
            (ws / "work/page-decisions.json").write_text(json.dumps({"groups": groups}))
            notes.write_text(json.dumps({"lines": [{"ids": ["APP-1"], "en": "Fixed", "ru": "Исправлено"}]}))
            self.assertEqual(page_decisions.coverage(ws, {}, {}), {"missing": [], "issues": []})
