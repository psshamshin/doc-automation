import unittest

from pipeline import sections
from pipeline.agent.verify import broken_grid_rows, verify_rn


class SectionEditorTest(unittest.TestCase):
    def test_anchor_keeps_its_section_and_translation(self):
        ru = "# Обзор\nТекст\n## Картотека\nСуществующие списки.\nНовая строка."
        en = "# Overview\nText\n## Index\nExisting lists.\nNext line."
        _, part = sections.passages(ru, set(), anchor="Существующие списки.")[0]
        _, translated = sections.passages(en, set(), preferred=[part["number"]])[0]
        self.assertIn("Новая строка.", part["text"])
        self.assertIn("Existing lists.", translated["text"])

    def test_grid_borders_checked_after_inserting_multiline_cell(self):
        table = "+---+---+\n| A | B |\n+---+---+\n"
        self.assertEqual(broken_grid_rows(table), 0)
        self.assertGreater(broken_grid_rows(table.replace("B", "C\nD")), 0)

    def test_shared_line_keeps_all_expected_source_tickets(self):
        row = {"task": "APP-1", "also_tasks": ["APP-2", "OTHER-1"], "ru": "Добавлен поиск.",
               "en": "Search was added.", "section": "Поиск", "category": "new"}
        checked = verify_rn({"lines": [row]}, ["APP-1", "APP-2"])
        self.assertEqual(checked["problems"], {})
        self.assertEqual(set(checked["lines"]), {"APP-1", "APP-2"})
