"""Поток run: досье, пакетный черновик, проверка правок, перевод, release notes. Модель заменена заглушкой."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pipeline import dossier as DOS
from pipeline import flow as FLOW
from pipeline import llm as LLM
from pipeline import product as P
from pipeline.agent import verify as VER
from tests.helpers import Workdir

BORDER = "+--------+------------------+"


class WrapGridTest(unittest.TestCase):
    def test_long_row_is_wrapped_inside_columns(self):
        row = "| Button | Sends an alarm signal to the board configured for the department |"
        out = FLOW.wrap_grid(row, BORDER)
        self.assertTrue(all(len(l) == len(BORDER) for l in out.splitlines()), out)
        self.assertEqual(VER.fit_table(BORDER, out, BORDER)[1], None)
        self.assertIn("department", out)

    def test_fitting_rows_and_text_stay(self):
        row = "| Button | Sends a signal   |"
        self.assertEqual(len(row), len(BORDER))
        self.assertEqual(FLOW.wrap_grid(row, BORDER), row)
        self.assertEqual(FLOW.wrap_grid("| Button | Sends a signal     |", BORDER), row)      # лишние пробелы убираются
        self.assertEqual(FLOW.wrap_grid("plain text", BORDER), "plain text")


class TermsTest(unittest.TestCase):
    def test_russian_variant_used_in_the_guide_comes_first(self):
        new = {("a.ts", "k1"): {"eng": "Department", "rus": "Отделение"},
               ("b.ts", "k2"): {"eng": "Department", "rus": "Подразделение"}}
        pairs = DOS.term_pairs(new, "Подразделение владельца. Выберите подразделение.")
        self.assertEqual(pairs["Department"][0], "Подразделение")
        hits = DOS.pairs_for(pairs, 'Select the "Department" field')
        self.assertEqual(hits[0]["ru"], "Подразделение")
        self.assertEqual(DOS.pairs_for(pairs, "Departments list"), [])          # только целое слово

    def test_no_yo(self):
        self.assertEqual(FLOW.no_yo("тёмная Ёлка"), "темная Елка")

    def test_blank_russian_range_is_anchored_to_previous_line(self):
        lines = ["# T", "", "Para one.", "", "", "Next."]
        find, new = FLOW.ru_span(lines, 4, 5, "New para.")
        self.assertEqual("\n".join(lines).replace(find, new, 1), "# T\n\nPara one.\n\nNew para.\n\nNext.")
        self.assertEqual(FLOW.ru_span(lines, 3, 3, "Para one!"), ("Para one.", "Para one!"))
        rep = ["| a |", "| x |", "| b |", "| x |"]                    # повтор: добавляются соседние строки
        find, new = FLOW.ru_span(rep, 4, 4, "| y |", "\n".join(rep))
        self.assertEqual((find, new), ("| b |\n| x |", "| b |\n| y |"))

    def test_release_note_groups_by_section_and_category(self):
        lines = [{"id": "A", "version": "1.1.0", "category": "fix", "section": "p.md", "text": "a"},
                 {"id": "B", "version": "1.0.0", "category": "new", "section": "general", "text": "b"},
                 {"id": "C", "version": "1.2.0", "category": "new", "section": "p.md", "text": "c"},
                 {"id": "D", "version": "1.3.0", "category": "fix", "section": "p.md", "text": "d"}]
        g = FLOW.rn_groups(lines)
        self.assertEqual([(x["section"], x["category"], [y["id"] for y in x["lines"]]) for x in g],
                         [("p.md", "new", ["C"]), ("p.md", "fix", ["A", "D"]), ("general", "new", ["B"])])

    def test_last_version_orders_numerically(self):
        task = {"changelog": [{"version": "2.9.1"}, {"version": "2.10.0"}, {"version": "2.7.8"}]}
        self.assertEqual(FLOW.last_version(task), "2.10.0")

    def test_release_note_labels_are_only_quoted_words(self):
        self.assertEqual(FLOW.quoted('Added the "Alarm" button; the feed is unavailable «Пуск»'), ["Alarm", "Пуск"])


class CollectTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)

    def test_deploy_config_lists_changed_env_and_package_settings(self):
        for ver, env, pkg in (("old", "VITE_LOCALES=en,ru\nVITE_API=/api\n", {"name": "app", "version": "1.0.0"}),
                              ("new", "# comment\nVITE_API=/api\nVITE_PRODUCT_NAME=Demo\n",
                               {"name": "app", "version": "2.0.0", "dependencies": {"x": "1"}, "vlabs": {"locales": ["en", "es"]}})):
            app = self.tmp / ver / "apps/demo"
            app.mkdir(parents=True)
            (app / ".env").write_text(env, encoding="utf-8")
            (app / "package.json").write_text(json.dumps(pkg), encoding="utf-8")
        out = DOS.deploy_config(self.tmp / "old", self.tmp / "new", "apps/demo")
        self.assertIn("removed .env VITE_LOCALES (was en,ru)", out)
        self.assertIn("added .env VITE_PRODUCT_NAME = Demo", out)
        self.assertIn('added package.json vlabs = {"locales":["en","es"]}', out)
        self.assertFalse(any("VITE_API" in l or "version" in l or "dependencies" in l for l in out), out)

    def test_undocumented_labels_are_short_labels_missing_from_the_guide(self):
        labels = [{"en": "English"}, {"en": "Add to list"}, {"en": "Save"}, {"en": "List was deleted."},
                  {"en": "{{count}} lists"}, {"en": "A very long sentence with many words in it"}]
        self.assertEqual(DOS.undocumented(labels, "click save to keep the card."), ["English", "Add to list"])

    def test_other_product_needs_evidence_beyond_jira(self):
        def unit(rule, files, summary="[other] Fix", text="Fixed sorting"):
            return {"decision": {"product": {"value": "other", "rule": rule, "reasons": ["x"]},
                                 "visibility": {"value": "visible", "rule": "Г1", "reasons": []}},
                    "files": files, "jira": {"summary": summary}, "entries": [{"text": text}]}
        prof = {"short": "DEMO 3"}
        unused = [{"path": "pkg/a.ts", "relevant": True, "reachable_from_app": False, "category": "source"}]
        self.assertIsNone(DOS.prefilter(unit("В2", []), prof))                       # кода нет: решает модель
        self.assertIsNotNone(DOS.prefilter(unit("В6", unused), prof))                # код есть, приложение его не использует
        self.assertIsNone(DOS.prefilter(unit("В6", unused, summary="Settings page in Demo 3"), prof))   # задача называет продукт
        self.assertTrue(DOS.unconfirmed(unit("В2", []), prof))

    def test_library_reads_files_included_into_guide_pages(self):
        root = self.tmp / "MD_eng/docs"
        (root / "guide").mkdir(parents=True)
        (root / "includes").mkdir()
        (root / "guide/010_Page.md").write_text('# Page\n\nText.\n\n{% include "../includes/end.md" %}\n', encoding="utf-8")
        (root / "includes/end.md").write_text("## Editing a parameter\n\nClick the button.\n", encoding="utf-8")
        (root / "includes/unused.md").write_text("## Old\n", encoding="utf-8")
        lib = DOS.Library(self.tmp, ["guide"])
        self.assertEqual(sorted(lib.pages), ["guide/010_Page.md", "includes/end.md"])


def fake_ask(self, stage, instruction, payload, schema, tries=2, effort=""):
    """Заглушка модели: каждая задача - правка первой строки первого раздела английской страницы и строка RN."""
    if stage == "draft":
        rows = []
        for t in payload["tasks"]:
            edits = []
            if t["pages"]:
                page = t["pages"][0]["page"]
                ex = payload["pages"][page]["excerpts"][0]["text"].splitlines()
                line = next(l for l in ex if l.strip())
                edits = [{"page": page, "find": line, "replace": line + f"\n\nAdded for {t['id']}."}]
            rows.append({"id": t["id"], "decision": "doc", "reason": "visible", "evidence": [t["changelog"][0]["text"]],
                         "rn": {"category": "new", "section": "general", "text": f"Change {t['id']}."}, "edits": edits})
        return {"tasks": rows}
    if stage.startswith("translate"):
        out = []
        for pg in payload["pages"]:
            for e in pg["edits"]:
                first = pg["russian_sections"][e["section"]][0]
                n, line = int(first.split(":", 1)[0]), first.split(": ", 1)[1]
                out.append({"id": e["id"], "start": n, "end": n, "replace": line + f"\n\nДобавлено {e['id'].split(':')[0]}."})
        return {"edits": out}
    if stage == "retry":
        return {"tasks": []}
    if stage == "rn":
        return {"lines": [{"ids": [x["id"]], "category": g["category"], "section": g["section"], "text": x["text"]}
                          for g in payload["groups"] for x in g["lines"]]}
    if stage == "rn_translate":
        return {"lines": [{"n": x["n"], "ru": "Изменение тёмной темы " + x["text"]} for x in payload["lines"]]}
    raise AssertionError(stage)


class FlowTest(Workdir):
    def setUp(self):
        super().setUp()
        shutil.rmtree(self.data / P.SLOT_DOCS_REFERENCE)
        cfg = json.loads((self.data / "dataset.json").read_text(encoding="utf-8"))
        cfg.update(release="0.2.0", release_date="01.03.2026")
        (self.data / "dataset.json").write_text(json.dumps(cfg), encoding="utf-8")

    def test_run_drafts_english_then_translates_and_writes_release_notes(self):
        with mock.patch.object(LLM.Client, "ask", fake_ask):
            self.cli("run")
        res = json.loads((self.out / P.OUT_AGENT / "result.json").read_text(encoding="utf-8"))
        done = [uid for uid, r in res["tasks"].items() if r["en"]]
        self.assertTrue(done)
        for uid in done:
            r = res["tasks"][uid]
            self.assertEqual(len(r["ru"]), len(r["en"]), r)
            en = (self.out / P.OUT_RESULT / "MD_eng/docs" / r["en"][0]["page"]).read_text(encoding="utf-8")
            ru = (self.out / P.OUT_RESULT / "MD_rus/docs" / r["ru"][0]["page"]).read_text(encoding="utf-8")
            self.assertIn(f"Added for {uid}.", en)
            self.assertIn(f"Добавлено {uid}.", ru)
        rn = (self.out / P.OUT_RESULT / "MD_rus/docs/release-notes/020.md").read_text(encoding="utf-8")
        self.assertIn("Изменение темной темы", rn)                        # без «ё»
        self.assertNotIn("ё", rn)
        rt = json.loads((self.out / P.OUT_AGENT / "runtime.json").read_text(encoding="utf-8"))
        self.assertEqual(rt["counts"]["edits_en"], sum(len(r["en"]) for r in res["tasks"].values()))
        self.assertTrue((self.out / P.OUT_AGENT / "dossiers.json").is_file())

    def test_task_missing_from_batch_answer_is_asked_again(self):
        seen = []

        def forgetful(self_, stage, instruction, payload, schema, tries=2, effort=""):
            if stage == "draft":
                ids = [t["id"] for t in payload["tasks"]]
                seen.append(ids)
                if len(seen) == 1:                       # первый ответ теряет последнюю задачу пакета
                    payload = dict(payload, tasks=payload["tasks"][:-1])
            return fake_ask(self_, stage, instruction, payload, schema, tries)
        with mock.patch.object(LLM.Client, "ask", forgetful):
            self.cli("run")
        res = json.loads((self.out / P.OUT_AGENT / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(len(seen), 2, seen)
        self.assertEqual(seen[1], seen[0][-1:])
        self.assertNotIn("missing", {r["decision"] for r in res["tasks"].values()})

    def test_model_limit_stops_the_run_and_keeps_the_answer_cache(self):
        def limited(self_, stage, instruction, payload, schema, tries=2, effort=""):
            if stage.startswith("translate"):
                raise LLM.LimitError("claude: You've hit your limit")
            return fake_ask(self_, stage, instruction, payload, schema, tries)
        (self.out / P.OUT_AGENT / "cache").mkdir(parents=True)
        (self.out / P.OUT_AGENT / "cache" / "draft-x.json").write_text("{}", encoding="utf-8")
        with mock.patch.object(LLM.Client, "ask", limited):
            with self.assertRaises(SystemExit) as cm:
                self.cli("run")
        self.assertEqual(cm.exception.code, 3)
        self.assertTrue((self.out / P.OUT_AGENT / "cache" / "draft-x.json").is_file())   # кэш не стерт пересборкой
        self.assertFalse((self.out / P.OUT_AGENT / "result.json").is_file())             # неполный результат не записан

    def test_editor_rejects_unknown_quoted_label_and_ambiguous_find(self):
        with mock.patch.object(LLM.Client, "ask", fake_ask):
            self.cli("run")
        from pipeline.layout import Dataset
        ds = Dataset(str(self.data), out=str(self.out))
        ed = FLOW.Editor(ds, {})
        page = "user-manual/100_Orders.md"
        text = (self.out / P.OUT_RESULT / "MD_eng/docs" / page).read_text(encoding="utf-8")
        line = next(l for l in text.splitlines() if l.startswith("The "))
        ok, probs = ed.check("eng", page, line, line + '\n\nClick "Totally Unknown Button".')
        self.assertIsNone(ok)
        self.assertTrue(any("not a UI label" in p for p in probs), probs)
        ok, probs = ed.check("eng", page, "\n", "x")
        self.assertIsNone(ok)

    def test_russian_label_without_yo_matches_interface_label(self):
        with mock.patch.object(LLM.Client, "ask", fake_ask):
            self.cli("run")
        from pipeline.layout import Dataset
        ed = FLOW.Editor(Dataset(str(self.data), out=str(self.out)), {})
        ed.vocab["rus"] = set(ed.vocab.get("rus", set())) | {"Всё равно добавить"}
        ed.vocab_folded["rus"] = {FLOW.no_yo(v) for v in ed.vocab["rus"]}
        page = "user-manual/100_Orders.md"
        line = next(l for l in ed.docs.text(ed.key("rus", page)).splitlines() if l.strip() and not l.startswith("#"))
        ok, probs = ed.check("rus", page, line, line + "\n\nНажмите «Все равно добавить».")
        self.assertIsNotNone(ok, probs)
        self.assertNotIn("ё", ok[1])

    def test_editor_widens_edit_inside_table_cell_to_whole_rows(self):
        with mock.patch.object(LLM.Client, "ask", fake_ask):
            self.cli("run")
        from pipeline.layout import Dataset
        ds = Dataset(str(self.data), out=str(self.out))
        ed = FLOW.Editor(ds, {})
        page = "user-manual/100_Orders.md"
        key = ed.key("eng", page)
        rows = [BORDER, "| Field  | - Created: date  |", BORDER]
        ed.docs.put(key, ed.docs.text(key) + "\n\n" + "\n".join(rows) + "\n")
        ok, probs = ed.check("eng", page, "- Created: date", "- Created by: name of the user who created it\n- Creation date")
        self.assertIsNotNone(ok, probs)
        self.assertTrue(ok[0].startswith("| Field"), ok)
        self.assertTrue(all(len(l) == len(BORDER) for l in ok[1].splitlines()), ok[1])


if __name__ == "__main__":
    unittest.main()
