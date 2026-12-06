import unittest
from unittest.mock import patch

from scripts.translate_edits import translate


class TranslationTest(unittest.TestCase):
    def test_release_notes_keep_english_and_linked_tasks(self):
        original = {"lines": [{"task": "APP-1", "also_tasks": ["APP-2"], "en": "Person cards can be duplicated."}]}

        def ask(prompt, rows, fields):
            self.assertEqual(rows[0]["terms"], [("Person card", "Карточка персоны")])
            self.assertEqual(fields, ("id", "ru"))
            return [{"id": "APP-1", "ru": "Карточки персон можно дублировать."}]

        result = translate(original, [("Person card", "Карточка персоны")], ask, release_notes=True)
        self.assertEqual(result["lines"][0]["en"], original["lines"][0]["en"])
        self.assertEqual(result["lines"][0]["also_tasks"], ["APP-2"])

    def test_guide_translation_retains_evidence_and_uses_russian_anchor(self):
        edit = {"file": "docs/MD_eng/docs/Search.md", "find": "Search.",
                "replace": "Search by name.", "evidence": [{"source": "changelog", "quote": "Search by name"}]}
        data = {"APP-1": {"edits": [edit]}}

        def ask(prompt, rows, fields):
            self.assertIn("+ Search by name.", rows[0]["english_edit"])
            self.assertEqual(rows[0]["russian_lines"], ["1: Откройте поиск."])
            return [{"id": "APP-1:0", "start": 1, "end": 1, "replace": "Найдите карточку персоны по имени."}]

        with patch("scripts.translate_edits.russian_context", return_value="Откройте поиск."):
            translated = translate(data, [], ask)
        en, ru = translated["APP-1"]["edits"]
        self.assertEqual(en, edit)
        self.assertEqual(ru["evidence"], en["evidence"])
        self.assertEqual(ru["file"], "docs/MD_rus/docs/Search.md")
