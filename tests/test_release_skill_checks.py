import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest


SCRIPTS = Path(__file__).resolve().parents[1] / "skills/release-docs/scripts"
sys.path.insert(0, str(SCRIPTS))
import page_decisions
import plan
import terms
sys.path.remove(str(SCRIPTS))

from pipeline.draft import agent_label


class ReleaseSkillChecksTest(unittest.TestCase):
    def test_adjacent_deployment_question_is_logged_without_blocking_a_release(self):
        with TemporaryDirectory() as directory:
            ws = Path(directory)
            (ws / "work").mkdir()
            (ws / "data").mkdir()
            (ws / "data/skill_tasks.json").write_text('{"tasks":["APP-1","APP-2"]}')
            groups = [
                {"ids": ["APP-1"], "decision": "rn", "reason": "New records filter", "pages": [],
                 "source": "src/filter.ts:20-26", "release_note": {
                     "category": "new", "section": "general",
                     "en": "Added a date filter.", "ru": "Добавлен фильтр по дате.",
                 }, "questions": [{
                     "question": "How is the optional service provisioned?",
                     "source": "deployment/proxy.conf:5-10",
                 }]},
                {"ids": ["APP-2"], "decision": "skip", "reason": "Cosmetic dropdown flicker",
                 "pages": [], "source": "ui/styles.css:3-5"},
            ]
            self.assertEqual(plan.validate({"APP-1", "APP-2"}, groups)["issues"], [])
            plan.publish(ws, ("eng", "rus"), groups, build_notes=lambda: None)
            self.assertEqual(page_decisions.coverage(ws, {}, {}), {"missing": [], "issues": []})
            self.assertIn("How is the optional service provisioned?", (ws / "work/log.md").read_text())
            self.assertEqual([row["ids"] for row in plan.read_json(ws / "work/release-notes.json")["lines"]],
                             [["APP-1"]])
            groups[1]["release_note"] = groups[0]["release_note"]
            self.assertTrue(any("skip" in issue for issue in plan.validate({"APP-1", "APP-2"}, groups)["issues"]))
            groups[0]["questions"] = [{"question": "Source missing"}]
            self.assertTrue(any("question и source" in issue
                                for issue in plan.validate({"APP-1", "APP-2"}, groups)["issues"]))

    def test_release_note_section_uses_the_bilingual_title_of_a_new_page(self):
        path = "admin-manual/120_Audit_log.md"
        current = {
            lang: {"files": [{"path": path, "headings": [{"level": 1, "text": title}]}]}
            for lang, title in (("eng", "Audit log"), ("rus", "Аудит-лог"))
        }
        self.assertEqual(agent_label(path, {}, "rus", current), "Аудит-лог")
        self.assertEqual(agent_label(path, {}, "eng", current), "Audit log")
        self.assertEqual(agent_label("Аудит-лог", {}, "eng", current), "Audit log")

    def test_group_records_survive_retries_and_publish_combined_pages_once(self):
        with TemporaryDirectory() as directory:
            ws = Path(directory)
            (ws / "data").mkdir()
            (ws / "data/skill_tasks.json").write_text('{"tasks":["APP-1","APP-2"]}')
            planned_page = "guide/usage.md"
            submission = ws / "input.json"

            def submit(ids, label):
                row = {
                    "ids": ids, "decision": "doc", "reason": label,
                    "pages": [{"path": planned_page, "status": "updated", "reason": label,
                               "source": "src/usage.ts:2-4", "proposal": label}],
                    "release_note": {"category": "change", "section": planned_page, "en": label, "ru": label},
                }
                submission.write_text(json.dumps(row))
                plan.record(ws, submission)

            submit(["APP-1"], "Step one")
            submit(["APP-1"], "Step one")
            with self.assertRaisesRegex(ValueError, "уже сохранена"):
                submit(["APP-1"], "Overwritten")
            with self.assertRaisesRegex(ValueError, "другая группа"):
                submit(["APP-1", "APP-2"], "Conflicting group")
            self.assertEqual(plan.collect(ws)[1]["missing"], ["APP-2"])
            submit(["APP-2"], "Step two")
            groups, status = plan.collect(ws)
            self.assertFalse(status["issues"])
            self.assertEqual([p["proposal"] for p in plan.by_page(groups)[planned_page]], ["Step one", "Step two"])

            rendered = []
            for lang in ("eng", "rus"):
                rendered.append(ws / f"result/MD_{lang}/docs" / planned_page)
            english = ws / "work/page-drafts/MD_eng/docs" / planned_page
            english.parent.mkdir(parents=True)
            english.write_text("# Steps\n\nStep one and step two.\n")
            with self.assertRaisesRegex(ValueError, "Не все черновики"):
                plan.publish(ws, ("eng", "rus"), groups, build_notes=lambda: None)
            self.assertFalse(rendered[0].exists())
            russian = ws / "work/page-drafts/MD_rus/docs" / planned_page
            russian.parent.mkdir(parents=True)
            russian.write_text("# Шаги\n\nПервый и второй шаг.\n")
            plan.publish(ws, ("eng", "rus"), groups, build_notes=lambda: None)
            self.assertEqual([path.read_text() for path in rendered], [english.read_text(), russian.read_text()])
            for path in rendered:
                os.utime(path, (123456, 123456))
            plan.publish(ws, ("eng", "rus"), groups, build_notes=lambda: None)
            self.assertEqual([path.stat().st_mtime for path in rendered], [123456, 123456])
            self.assertEqual([x["ids"] for x in plan.read_json(ws / "work/release-notes.json")["lines"]],
                             [["APP-1"], ["APP-2"]])
            self.assertIn("src/usage.ts:2-4", (ws / "work/log.md").read_text())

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
