"""Рабочая папка навыка release-docs: запреты чтения, досье задачи, разбор журнала агента."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pipeline import codemap as CM
from pipeline import mapstore as MAP
from pipeline import reviews as REV
from pipeline import skillrun as SR
from pipeline.common import load_json, save_json, save_text
from pipeline.layout import Dataset, DatasetError
from tests.helpers import ROOT, Workdir


class DenyRulesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.home = self.tmp / "home"
        for d in ("Desktop/runs/test_1/work", "Desktop/runs/test_0", "Desktop/Point 3/docs", "Documents/repo",
                  ".claude/projects/other", ".codex/sessions", ".config"):
            (self.home / d).mkdir(parents=True)
        (self.home / ".claude" / "projects" / SR.encoded(self.home / "Desktop/runs/test_1")).mkdir()
        (self.home / "Desktop" / "notes [old].md").write_text("x")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_everything_but_the_workspace_path_is_closed(self):
        ws = self.home / "Desktop/runs/test_1"
        rules = SR.deny_rules(ws, self.home, tmp_roots=[])
        h = "/" + str(self.home)
        for closed in ("Documents", "Desktop/Point 3", "Desktop/runs/test_0", ".codex", ".claude/projects/other"):
            self.assertIn(f"Read({h}/{closed}/**)", rules)
        self.assertNotIn(f"Read({h}/Desktop/**)", rules)
        self.assertFalse(any("runs/test_1" in r for r in rules), rules)
        self.assertFalse(any(r.startswith(f"Read({h}/.config") for r in rules))      # служебные каталоги инструментов
        self.assertIn(f"Read({h}/Desktop/notes ?old?.md)", rules)                       # знаки шаблонов не ломают правило

    def test_workspace_outside_home_closes_the_whole_home(self):
        rules = SR.deny_rules(self.tmp / "ws", self.home, tmp_roots=[])
        self.assertEqual(rules[0], f"Read(/{self.home}/**)")

    def test_temp_dirs_of_other_sessions_are_closed(self):
        ws = self.home / "Desktop/runs/test_1"
        tmp_root = self.tmp / "claude-1"
        (tmp_root / "other-session").mkdir(parents=True)
        (tmp_root / SR.encoded(ws)).mkdir()
        rules = SR.deny_rules(ws, self.home, tmp_roots=[tmp_root])
        self.assertIn(f"Read(/{tmp_root}/other-session/**)", rules)
        self.assertFalse(any(SR.encoded(ws) in r and "claude-1" in r for r in rules))

    def test_settings_enable_sandbox(self):
        s = SR.agent_settings(self.home / "Desktop/runs/test_1")
        self.assertTrue(s["sandbox"]["enabled"])
        self.assertTrue(s["sandbox"]["autoAllowBashIfSandboxed"])
        self.assertFalse(s["sandbox"]["allowUnsandboxedCommands"])


class TaskMarkdownTest(unittest.TestCase):
    def test_dossier_has_changelog_labels_files_and_pages(self):
        unit = {"id": "GUI-1", "versions": ["2.1.0"],
                "jira": {"summary": "Alarm button", "description": "Send alarm", "labels": ["old-app"],
                         "components": ["UI"], "fix_versions": ["2.1.0"]},
                "decision": {"product": {"jira_conflict": "old-app"}},
                "entries": [{"version": "2.1.0", "section": "Added", "text": "Alarm button", "_flags": {"significant": True}},
                            {"version": "2.1.0", "section": "Added", "text": "tests", "_flags": {"test": True}}],
                "files": [{"path": "apps/x/Alarm.tsx", "status": "added", "added_lines": 5, "removed_lines": 0,
                           "category": "source", "reachable_from_app": True, "relevant": True}]}
        d = {"rules": "product: this product", "ui_labels": [{"key": "alarm", "state": "added", "en": "Alarm", "ru": "Тревога"}],
             "screen_labels": [], "undocumented_labels": ["Alarm"], "code": ["+ <Button>Alarm</Button>"],
             "pages": [{"page": "operator-manual/070_Panel.md", "sections": [1]}], "related": []}
        md = SR.task_md(unit, d, None, {"operator-manual/070_Panel.md": "Operator panel"})
        for part in ("# GUI-1: Alarm button", "2.1.0, Added: Alarm button", "tests (тест)", "| alarm | added |",
                     "apps/x/Alarm.tsx", "operator-manual/070_Panel.md` (Operator panel)", '"Alarm"', "tasks.py diff GUI-1",
                     "Метки: old-app", "Компоненты: UI", "Версии исправления: 2.1.0", "Jira указывает другой продукт"):
            self.assertIn(part, md)

    def test_skipped_task_shows_reason(self):
        unit = {"id": "GUI-2", "versions": [], "jira": {}, "entries": [], "files": []}
        self.assertIn("отброшено, другой продукт", SR.task_md(unit, None, "другой продукт", {}))


class AuditTest(unittest.TestCase):
    def test_tools_outside_paths_and_costs(self):
        tmp = Path(tempfile.mkdtemp()).resolve()
        ws = tmp / "ws"
        ws.mkdir()
        events = [
            {"type": "system", "subtype": "init"},
            {"type": "user", "message": {"content": "start"}},
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "Bash", "input": {"command": f"cat {ws}/work/tasks.md"}},
                {"type": "tool_use", "name": "Read", "input": {"file_path": "/Users/someone/Desktop/ref/index.md"}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "content": "head: x: Operation not permitted"}]}},
            {"type": "result", "duration_ms": 61000, "num_turns": 7, "total_cost_usd": 1.5,
             "usage": {"input_tokens": 10, "cache_read_input_tokens": 90, "output_tokens": 5}},
        ]
        log = tmp / "session.jsonl"
        log.write_text("\n".join(json.dumps(e) for e in events) + "\nnot json\n")
        rep = SR.audit(ws, log)
        self.assertEqual(rep["tools"], {"Bash": 1, "Read": 1})
        self.assertEqual(rep["outside_paths"], ["/Users/someone/Desktop/ref/index.md"])
        self.assertEqual(len(rep["access_denied"]), 1)
        self.assertEqual((rep["seconds"], rep["turns"], rep["cost_usd"], rep["input_tokens"]), (61, 7, 1.5, 100))
        shutil.rmtree(tmp)


class RoundsTest(unittest.TestCase):
    def test_runner_skips_model_review_if_no_correction_was_marked(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            root = REV.directory(ws, "docs")
            save_text(ws / "result/MD_eng/docs/operator/Panel.md", "Open the panel.\n")
            runner = SR.Runner(ws, "test", [], max_rounds=2)
            calls = []

            def session(name, text, agent=None):
                calls.append(name)
                if name == "review-v2-docs-1":
                    save_json(root / "round-1.json", {"resolved": [], "new": [
                        {"description": "Missing access requirement", "source": "ui.ts:1"},
                    ]})
                elif name == "fix-v2-docs-1":
                    self.assertIn("fix-1.json", text)
                    save_json(root / "fix-1.json", {"fixed": {}})

            runner.session = session
            self.assertFalse(runner.rounds("docs"))
            self.assertEqual(calls, ["review-v2-docs-1", "fix-v2-docs-1"])
            self.assertEqual(set(REV.state(ws, "docs")["pending"]), {"R1-001"})

    def test_repeat_review_only_rechecks_claimed_diffs_and_keeps_unmarked_issues(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            root = REV.directory(ws, "docs")
            en = "result/MD_eng/docs/operator/Panel.md"
            ru = "result/MD_rus/docs/operator/Panel.md"
            other = "result/MD_eng/docs/operator/Search.md"
            target = "APP-1:operator/Panel.md:action"
            save_json(ws / "work/review-targets.json", {target: {"expected": "Open the panel"}})
            save_text(ws / en, "Open the panel.\nSelect an item.\n")
            save_text(ws / ru, "Откройте панель.\nВыберите элемент.\n")
            save_text(ws / other, "Search\n")
            self.assertTrue(REV.prepare_docs(ws, 1)["full"])
            save_json(root / "round-1.json", {"checked": [target], "resolved": [], "new": [
                {"key": "panel/action", "description": "Missing condition", "source": "ui.ts:1"},
                {"key": "search/filter", "description": "Missing filter", "source": "search.ts:2"},
            ]})
            REV.record(ws, "docs", 1)

            save_text(ws / en, "With access, open the panel.\nSelect an item.\n")
            save_text(ws / ru, "При наличии доступа откройте панель.\nВыберите элемент.\n")
            save_json(root / "fix-1.json", {"fixed": {"R1-001": [en, ru]}})
            scope = REV.prepare_docs(ws, 2)
            self.assertFalse(scope["full"])
            self.assertEqual(scope["issues"], [])
            self.assertEqual(scope["fixed"], {"R1-001": [en, ru]})
            self.assertEqual(set(scope["changes"]), {en, ru})
            self.assertIn(" Select an item.", scope["changes"][en])
            self.assertEqual(scope["targets"], [])
            save_json(root / "round-2.json", {"checked": [], "new": [],
                                             "resolved": [{"id": "R1-001", "evidence": "Condition present"}]})
            reviewed = REV.record(ws, "docs", 2)
            self.assertIsNone(reviewed["error"])
            self.assertEqual(list(reviewed["pending"]), ["R1-002"])
            self.assertEqual(reviewed["checked"], [target])

    def test_repeat_review_rejects_unmarked_changes_and_stale_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            root = REV.directory(ws, "docs")
            page = "result/MD_eng/docs/operator/Panel.md"
            other = "result/MD_eng/docs/operator/Search.md"
            save_text(ws / page, "Panel\n")
            save_text(ws / other, "Search\n")
            REV.prepare_docs(ws, 1)
            save_json(root / "round-1.json", {"resolved": [], "new": [
                {"description": "Missing action", "source": "ui.ts:1"},
                {"description": "Missing filter", "source": "search.ts:2"},
            ]})
            REV.record(ws, "docs", 1)
            save_json(root / "fix-1.json", {"fixed": {"R1-001": [page]}})
            self.assertTrue(REV.prepare_docs(ws, 2)["issues"])
            save_text(ws / page, "Panel and action\n")
            self.assertFalse(REV.prepare_docs(ws, 2)["issues"])
            save_json(root / "round-2.json", {"resolved": [
                {"id": "R1-002", "evidence": "Search looked correct"}
            ], "new": []})
            self.assertIn("не было заявлено", REV.record(ws, "docs", 2)["error"])

            save_json(root / "fix-2.json", {"fixed": {"R1-001": [page]}})
            save_text(ws / other, "Unexpected search edit\n")
            self.assertIn(other, " ".join(REV.prepare_docs(ws, 3)["issues"]))
            save_text(ws / other, "Search\n")
            self.assertFalse(REV.prepare_docs(ws, 3)["issues"])
            save_text(ws / page, "Panel edited after scope preparation\n")
            save_json(root / "round-3.json", {"resolved": [
                {"id": "R1-001", "evidence": "Action was present"}
            ], "new": []})
            result = REV.record(ws, "docs", 3)
            self.assertIn("устарел", result["error"])
            self.assertEqual(set(result["pending"]), {"R1-001", "R1-002"})

    def test_review_keeps_uncovered_targets_and_merges_same_issue_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            rounds = REV.directory(ws, "docs")
            save_json(ws / "work/review-targets.json", {"overview:intro": {}, "overview:list": {}})
            save_json(rounds / "round-1.json", {
                "checked": ["overview:list"],
                "new": [{"key": "overview/intro/stale-description", "description": "Old intro", "source": "ui.ts:9"}],
                "resolved": [],
            })
            first = REV.record(ws, "docs", 1)
            self.assertIn("overview:intro", first["error"])
            save_json(rounds / "round-2.json", {
                "checked": ["overview:intro"],
                "new": [{"key": "overview/intro/stale-description", "description": "Intro needs update", "source": "ui.ts:12"}],
                "resolved": [],
            })
            second = REV.record(ws, "docs", 2)
            self.assertIsNone(second["error"])
            self.assertEqual(list(second["pending"]), ["R1-001"])
            self.assertIn("ui.ts:12", second["pending"]["R1-001"]["source"])
            save_json(rounds / "round-3.json", {
                "checked": [], "new": [], "resolved": [{"id": "R1-001", "evidence": "Updated both intro paragraphs"}],
            })
            REV.record(ws, "docs", 3)
            self.assertTrue(REV.clean(ws, "docs"))

    def test_review_and_fix_until_clean(self):
        tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, tmp)
        runner = SR.Runner(tmp, "sonnet", [])
        calls = []

        def session(name, text, agent=None):
            calls.append((name, agent))
            if name.startswith("review-v2-map-"):
                n = int(name.rsplit("-", 1)[1])
                data = {
                    1: {"new": [{"description": "Wrong title", "source": "ui.ts:3"},
                                {"description": "Wrong audience", "source": "ui.ts:12"}], "resolved": []},
                    2: {"new": [], "resolved": [{"id": "R1-001", "evidence": "Confirmed at ui.ts:3"}]},
                    3: {"new": [], "resolved": [{"id": "R1-002", "evidence": "Confirmed at ui.ts:12"}]},
                }[n]
                save_json(REV.directory(tmp, "map") / f"round-{n}.json", data)
            return {}
        runner.session = session
        self.assertTrue(runner.rounds("map"))
        self.assertEqual(calls, [("review-v2-map-1", "map-reviewer"), ("fix-v2-map-1", None),
                                 ("review-v2-map-2", "map-reviewer"), ("fix-v2-map-2", None),
                                 ("review-v2-map-3", "map-reviewer")])
        self.assertEqual(runner.state["rounds"]["map"], {"1": 2, "2": 1, "3": 0})

    def test_missing_or_invalid_review_cannot_erase_pending_findings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rounds = REV.directory(root, "docs")
            save_json(rounds / "round-1.json", {"new": [{"description": "Missing action", "source": "ui.ts:9"}],
                                               "resolved": []})
            REV.record(root, "docs", 1)
            result = REV.record(root, "docs", 2)
            self.assertTrue(result["error"])
            save_json(rounds / "round-3.json", {"new": [], "resolved": [{"id": "R1-001", "evidence": ""}]})
            result = REV.record(root, "docs", 3)
            self.assertTrue(result["error"])
            self.assertEqual(list(result["pending"]), ["R1-001"])
            self.assertFalse(REV.clean(root, "docs"))

    def test_report_does_not_end_work_before_coverage(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            report = root / "work/report.md"
            report.parent.mkdir()
            report.write_text("Partial report exists.")
            runner = SR.Runner(root, "sonnet", [])
            runner.coverage = unittest.mock.Mock(side_effect=[
                {"missing": [f"ISSUE-{i}" for i in range(10)], "issues": ["missing"] * 10},
                {"missing": ["ISSUE-9"], "issues": ["missing"]},
                {"missing": [], "issues": []},
            ])
            runner.session = unittest.mock.Mock()
            runner.complete_docs()
            self.assertEqual([c.args[0] for c in runner.session.call_args_list],
                             ["docs", "docs-repair-1", "docs-repair-2", "docs-repair-3"])
            self.assertIn("ISSUE-9", runner.session.call_args_list[2].args[1])

    def test_no_progress_is_an_incomplete_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = SR.Runner(Path(tmp), "sonnet", [])
            runner.coverage = lambda: {"missing": ["ISSUE-1"], "issues": ["missing"]}
            runner.session = unittest.mock.Mock()
            with self.assertRaisesRegex(DatasetError, "прогон не завершен"):
                runner.complete_docs()


class ProductMapsTest(Workdir):
    def setUp(self):
        super().setUp()
        self.project = self.tmp / "project"
        shutil.copytree(ROOT / "knowledge", self.project / "knowledge", ignore=shutil.ignore_patterns("maps"))
        factory = patch.object(SR, "Dataset", side_effect=lambda *a, **kw: Dataset(*a, **kw, project_root=self.project))
        factory.start()
        self.addCleanup(factory.stop)

    def approve_fixture_maps(self, work, doc_meta):
        code = work / "code-map"
        for path in [code / "README.md", *(code / "modules").glob("*.md")]:
            before = path.read_text()
            path.write_text(before.replace(CM.TODO, "**Назначение:** Пример."))
        pages = ["`./" + p[4:] + "`" for p in doc_meta["inventory"] if p.startswith("eng/")]
        (work / "doc-map.md").write_text("\n".join(pages))
        for kind in ("map", "doc-map"):
            save_json(REV.directory(work.parent, kind) / "round-1.json", {"new": [], "resolved": []})
            REV.record(work.parent, kind, 1)

    def test_preparation_reuses_maps_and_picks_up_unattributed_changes(self):
        first = SR.prepare(str(self.data), self.out, release="0.2.0")
        work = self.out / "work"
        meta = work / "code-map" / "meta.json"
        doc_meta = work / "doc-map.meta.json"
        self.assertEqual(first.overrides["product"], "point2")
        self.assertEqual(first.overrides["release"], "0.2.0")
        self.assertEqual(SR.save_maps(self.out, first), [])
        self.approve_fixture_maps(work, load_json(doc_meta))
        self.assertEqual(len(SR.save_maps(self.out, first)), 2)

        store = MAP.Store(self.project, first.profile["name"])
        version = first.versions["ui_new"]
        entry = store.find("code", version)
        entry.pop("inventory_version")
        entry["inventory"] = MAP.code_inventory(load_json(self.out / "data/code_map.json"),
                                                first.slot("source-code-new"), legacy=True)
        store.save("code", version, entry)

        repeat = self.tmp / "repeat"
        SR.prepare(str(self.data), repeat)
        self.assertTrue(load_json(repeat / meta.relative_to(self.out))["verified"])
        self.assertTrue(load_json(repeat / doc_meta.relative_to(self.out))["verified"])

        code_root = self.data / "source-code-new"
        package = code_root / "apps" / "point" / "package.json"
        save_json(package, dict(load_json(package), version="0.11.0"))
        changed_file = code_root / "apps" / "point" / "src" / "app" / "navigation" / "Navbar.tsx"
        changed_file.write_text(changed_file.read_text() + "\n// source change independent of Jira\n")
        docs = first.slot("docs-previous-release").relative_to((self.out / "sources").resolve())
        index = self.data / docs / "docs" / "src" / "MD_eng" / "docs" / "index.md"
        index.write_text(index.read_text() + "\nNew section.\n")
        next_out = self.tmp / "next"
        next_ds = SR.prepare(str(self.data), next_out, release="0.3.0")
        state = load_json(next_out / meta.relative_to(self.out))
        self.assertEqual(state["stored_version"], "0.10.0")
        self.assertIn("changed", state["states"].values())
        self.assertIn("kept", state["states"].values())
        self.assertFalse(load_json(next_out / doc_meta.relative_to(self.out))["verified"])
        self.assertIn("eng/index.md", (next_out / "work/doc-map-changes.md").read_text())
        self.assertEqual(SR.save_maps(next_out, next_ds), [])

    def test_maps_are_scoped_to_product_and_never_reuse_newer_versions(self):
        first = MAP.Store(self.project, "point2")
        other = MAP.Store(self.project, "storefront")
        for store, version, marker in ((first, "1.1.0", "point old"), (first, "1.3.0", "point new"),
                                       (other, "1.1.0", "storefront")):
            store.save("docs", version, {"text": marker, "guides": ["user-manual"]})
        self.assertEqual(first.find("docs", "1.2.0", guides=["user-manual"])["text"], "point old")
        self.assertEqual(other.find("docs", "1.2.0", guides=["user-manual"])["text"], "storefront")
        self.assertIsNone(other.find("docs", "1.0.0", guides=["user-manual"]))
        self.assertIsNone(other.find("docs", "1.2.0", guides=["operator-manual"]))

    def test_standard_preparation_automatically_selects_a_new_product(self):
        profiles = self.project / "knowledge/products"
        profile = load_json(profiles / "point2.json")
        profile.update(title="Storefront", short="Storefront", detect_in_docs="SHOP_UI_VERSION",
                       app_dir="apps/storefront", entry_dirs=["apps/storefront/src"],
                       app_translations_dir="apps/storefront/src/app/translations", ui_component="storefront-ui")
        save_json(profiles / "storefront.json", profile)
        for snapshot in ("source-code-old", "source-code-new"):
            apps = self.data / snapshot / "apps"
            (apps / "point").rename(apps / "storefront")
        for notes in self.data.glob("docs-*/**/release-notes/*.md"):
            notes.write_text(notes.read_text().replace("point-ui", "storefront-ui"))
        shutil.copytree(ROOT / "pipeline", self.project / "pipeline", ignore=shutil.ignore_patterns("__pycache__"))

        with patch.object(SR, "ROOT", self.project):
            ds = SR.prepare(str(self.data), self.out)
        code = load_json(self.out / "work/code-map/meta.json")
        self.assertEqual((ds.profile["name"], ds.release), ("storefront", "0.2.0"))
        self.assertEqual((code["product"], code["app"], code["version"]), ("storefront", "apps/storefront", "0.10.0"))
        self.assertFalse((self.out / "sources/docs-reference").exists())
        self.assertTrue((self.out / "tools/knowledge/products/storefront.json").is_file())

    def test_workspace_cannot_be_resumed_as_another_release(self):
        from types import SimpleNamespace

        SR.prepare(str(self.data), self.out, release="0.2.0")
        args = SimpleNamespace(out=str(self.out), tasks=None, save_maps=False, prepare_only=True,
                               force=False, product=None, release="0.3.0")
        with self.assertRaisesRegex(DatasetError, "рабочая папка подготовлена для другого"):
            SR.cmd_skill(str(self.data), args)

    def test_portable_workspace_reuses_drafts_without_publishing_them(self):
        ds = SR.prepare(str(self.data), self.out, release="0.2.0")
        code_meta = self.out / "work/code-map/meta.json"
        meta = load_json(code_meta)
        store = MAP.Store(self.project, ds.profile["name"])
        descriptions = {name: "**Назначение:** Черновое описание." for name in meta["inventory"]}
        store.save("code-draft", meta["version"], {**meta, "overview": "Черновой обзор.", "descriptions": descriptions})
        draft = store.root / "docs-draft/0.1.0.md"
        draft.parent.mkdir()
        draft.write_text("Черновик карты.\n")

        repeat = self.tmp / "draft"
        prepared = SR.prepare(str(self.data), repeat, release="0.2.0")
        code = load_json(repeat / code_meta.relative_to(self.out))
        self.assertTrue(code["review_all"])
        self.assertFalse(code["verified"])
        self.assertTrue(all(state == "kept" for state in code["states"].values()))
        self.assertEqual((repeat / "work/doc-map.md").read_text(), draft.read_text())
        self.assertEqual(SR.save_maps(repeat, prepared), [])

        guide = repeat / "skills/release-docs/SKILL.md"
        self.assertTrue(guide.is_file())
        self.assertIn("skills/release-docs/SKILL.md", (repeat / "AGENTS.md").read_text())
        self.assertNotIn(".claude/", guide.read_text())
        self.assertTrue(SR.maps_pass_checks(repeat, "code"))
        self.assertFalse(SR.maps_pass_checks(repeat, "doc"))


if __name__ == "__main__":
    unittest.main()
