import unittest
from types import SimpleNamespace
from unittest.mock import patch

from pipeline import sections
from pipeline.agent.tasks import _release_notes_context, exact_passage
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


    def test_grouped_release_notes_get_the_latest_evidence(self):
        def unit(version, description, primary):
            return {
                "entries": [{"text": description, "version": version, "_flags": {"significant": True}}],
                "_fact": {"primary": primary, "rn": "include", "claim": "Old isolated summary"},
                "i18n": {"added": [], "changed": []},
            }

        ds = SimpleNamespace(versions={"previous_release_notes_file": "100.md"}, profile={"guide_dirs": []})
        units = {
            "APP-1": unit("1.9.0", "Read the global settings.", "APP-1"),
            "APP-2": unit("1.10.0", "Read the source settings.", "APP-1"),
        }
        with patch("pipeline.agent.tasks.index_of", return_value={}):
            task = _release_notes_context(ds, units, {"APP-1": "rn", "APP-2": "rn"})
        self.assertIn("Same action, source IDs: APP-2", task)
        self.assertNotIn("### APP-2", task)
        self.assertLess(task.index("1.10.0 APP-2"), task.index("1.9.0 APP-1"))


    def test_noncontiguous_heading_is_labeled_separately_from_the_excerpt(self):
        part = {"heading": "# Archive", "line": 53, "text": "Open the event card."}
        excerpt = exact_passage(part)
        self.assertIn("Heading for context only: # Archive", excerpt)
        self.assertTrue(excerpt.endswith("Exact excerpt from line 53:\nOpen the event card.\n"))
