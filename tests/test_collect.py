"""Сбор и рабочая папка навыка на придуманных данных: структура, повторяемость, сравнение с эталоном."""

import hashlib
import json
import shutil
import unittest
from pathlib import Path

from pipeline import compare_view as CV
from pipeline import product as P
from pipeline import skillrun as SR
from tests.helpers import DEMO, ROOT, Workdir

DATA_FILES = ["01_changelog.json", "02_code_diff.json", "02_reachability.json", "03_i18n_diff.json", "03_i18n_rows.json",
              "03_i18n_usage.json", "04_jira.json", "05_units.json", "05_stale_texts.json", "06_docs_index.json",
              "07_code_edits.json"]


def digests(out: Path):
    return {n: hashlib.sha256((out / P.OUT_DATA / n).read_bytes()).hexdigest() for n in DATA_FILES}


class CollectTest(Workdir):
    def setUp(self):
        super().setUp()
        self.collect()

    def test_outputs(self):
        for n in DATA_FILES + ["jira_query.txt"]:
            self.assertTrue((self.out / P.OUT_DATA / n).is_file(), n)

    def test_rule_decisions(self):
        units = json.loads((self.out / P.OUT_DATA / "05_units.json").read_text(encoding="utf-8"))["units"]
        self.assertEqual({u["id"]: u["decision"]["action"]["value"] for u in units},
                         {"GUI-101": "skip", "GUI-102": "skip", "GUI-103": "rn_and_check_doc", "GUI-104": "rn_and_check_langs",
                          "GUI-105": "doc_and_rn", "GUI-106": "doc_and_rn", "NOTASK:0.10.0#7": "review"})

    def test_code_bumps_the_ui_version_in_both_languages(self):
        for lang in ("rus", "eng"):
            page = self.out / P.OUT_RESULT / f"MD_{lang}/docs/administrator-manual/055_Deploying.md"
            self.assertIn("SECURE_CLIENT_VER = 0.10.0", page.read_text(encoding="utf-8"))
        edits = json.loads((self.out / P.OUT_DATA / "07_code_edits.json").read_text(encoding="utf-8"))
        self.assertEqual({(e["lang"], e["new"]) for e in edits}, {("rus", "0.10.0"), ("eng", "0.10.0")})

    def test_no_release_notes_file_before_the_agent(self):
        self.assertFalse((self.out / P.OUT_RESULT / "MD_rus/docs/release-notes/020.md").exists())

    def test_results_are_the_same_on_rerun_and_do_not_hold_absolute_paths(self):
        first = digests(self.out)
        self.collect()
        self.assertEqual(digests(self.out), first)
        for n in DATA_FILES:
            self.assertNotIn(str(ROOT), (self.out / P.OUT_DATA / n).read_text(encoding="utf-8"), n)


class SkillWorkspaceTest(Workdir):
    """Рабочая папка: только разрешенные источники, досье задач, разметка кода, навыки и песочница."""

    def setUp(self):
        super().setUp()
        self.ws = self.tmp / "ws"
        SR.prepare(str(self.data), self.ws)

    def test_sources_without_reference(self):
        names = sorted(p.name for p in (self.ws / "sources").iterdir())
        self.assertIn(P.SLOT_CODE_NEW, names)
        self.assertIn("dataset.json", names)
        self.assertIn("doc_map.json", names)                          # файл, на который ссылается dataset.json
        self.assertNotIn(P.SLOT_DOCS_REFERENCE, names)

    def test_tasks_release_and_code_map(self):
        work = self.ws / "work"
        self.assertIn("GUI-105", (work / "tasks.md").read_text(encoding="utf-8"))
        self.assertIn("## Чейнджлог", (work / "tasks" / "GUI-105.md").read_text(encoding="utf-8"))
        self.assertIn("SECURE_CLIENT_VER 0.8.0 -> 0.10.0", (work / "release.md").read_text(encoding="utf-8"))
        meta = json.loads((work / "code-map" / "meta.json").read_text(encoding="utf-8"))
        self.assertTrue(meta["states"])
        self.assertTrue(all(s == "new" for s in meta["states"].values()))
        self.assertTrue((work / "code-map" / "status.md").is_file())

    def test_skills_agents_and_sandbox(self):
        claude = self.ws / ".claude"
        for skill in ("release-docs", "repo-map", "doc-map"):
            self.assertTrue((claude / "skills" / skill / "SKILL.md").is_file(), skill)
        self.assertTrue((claude / "agents" / "doc-reviewer.md").is_file())
        self.assertTrue((claude / "agents" / "map-reviewer.md").is_file())
        settings = json.loads((claude / "settings.json").read_text(encoding="utf-8"))
        self.assertTrue(settings["sandbox"]["enabled"])
        self.assertTrue((self.ws / "tools" / "pipeline" / "codemap.py").is_file())

    def test_compare_page_from_workspace(self):
        from pipeline import cli as CLI
        CLI.main(["compare", "--out", str(self.ws), "--reference", str(self.data / P.SLOT_DOCS_REFERENCE)])
        cmp_ = json.loads((self.ws / P.OUT_COMPARE / "compare.json").read_text(encoding="utf-8"))
        self.assertIn("user-manual/100_Orders.md", cmp_["rus"]["only_reference"])
        page = (self.ws / P.OUT_COMPARE / "compare.html").read_text(encoding="utf-8")
        self.assertIn("class=\"ph\">Стало", page)
        self.assertNotIn("sources.html", page)


class ReferenceLookupTest(Workdir):
    def test_reference_is_also_looked_for_next_to_the_project(self):
        from pipeline.layout import Dataset
        ds = Dataset(str(self.data), out=str(self.out))
        self.assertIn(ds.base.parent / P.REFERENCE_DIR, ds.reference_candidates())
        self.assertIn(ds.base / P.REFERENCE_DIR, ds.reference_candidates())


class CompareViewTest(unittest.TestCase):
    def test_three_columns(self):
        fr = CV.file_rows("заголовок\nстарая строка\nудалят оба\nконец\n", "заголовок\nновая строка\nконец\nдобавил пайплайн\n",
                          "заголовок\nновая строка\nконец\n")
        self.assertEqual(fr["stats"], {"same": 2, "diff": 0, "gen": 1, "ref": 0})
        changed = next(r for r in fr["rows"] if r[3] == "chg")
        self.assertEqual((changed[0], changed[1]), ("<mark>старая</mark> строка", "<mark>новая</mark> строка"))
        self.assertEqual(CV.file_rows("версия 1\n", "версия 2\n", "версия 3\n")["stats"]["diff"], 1)

    def test_new_file_lines_are_aligned_between_pipeline_and_writer(self):
        fr = CV.file_rows(None, "# Выпуск\n\n**Изменения**\n\n- Поиск: исправлено\n", "# Выпуск\n\n- Поиск: исправлено быстро\n")
        kinds = [(r[3], r[4]) for r in fr["rows"]]
        self.assertEqual(kinds[0], ("add", "add"))                                   # общий заголовок в одной строке
        self.assertIn(("chg", "chg"), kinds)                                         # похожие строки рядом
        self.assertEqual(fr["stats"]["gen"], 2)                                      # раздел и пустая строка только у пайплайна

    def test_page_is_escaped_and_self_contained(self):
        fr = CV.file_rows("a <b>\n", "a <script>x</script>\n", "a <b>\n")
        page = CV.render_page({"rus": [{"path": "p.md", "kind": "gen", **fr}]}, "Сравнение")
        self.assertNotIn("<script>x</script>", page)
        self.assertNotIn("http", page)
        self.assertIn(".sc{flex:1;min-height:0;overflow:auto", page)         # окна прокручиваются, а не растягиваются по содержимому


class ProjectFilesTest(unittest.TestCase):
    def test_knowledge_files_parse(self):
        for p in sorted((ROOT / P.KNOWLEDGE_DIR).glob("*.json")):
            json.loads(p.read_text(encoding="utf-8"))

    def test_every_rule_group_is_documented(self):
        doc = (ROOT / "docs" / "RULES.md").read_text(encoding="utf-8")
        for rid in ("П1", "А1", "Б1", "В1", "Г1", "Д2", "Е1", "К1", "К6", "З1"):
            self.assertIn(f"| {rid} |", doc)


if __name__ == "__main__":
    unittest.main()
