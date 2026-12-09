"""Рабочая папка навыка release-docs: запреты чтения, досье задачи, разбор журнала агента."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from pipeline import skillrun as SR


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
        unit = {"id": "GUI-1", "versions": ["2.1.0"], "jira": {"summary": "Alarm button", "description": "Send alarm"},
                "entries": [{"version": "2.1.0", "section": "Added", "text": "Alarm button", "_flags": {"significant": True}},
                            {"version": "2.1.0", "section": "Added", "text": "tests", "_flags": {"test": True}}],
                "files": [{"path": "apps/x/Alarm.tsx", "status": "added", "added_lines": 5, "removed_lines": 0,
                           "category": "source", "reachable_from_app": True, "relevant": True}]}
        d = {"rules": "product: this product", "ui_labels": [{"key": "alarm", "state": "added", "en": "Alarm", "ru": "Тревога"}],
             "screen_labels": [], "undocumented_labels": ["Alarm"], "code": ["+ <Button>Alarm</Button>"],
             "pages": [{"page": "operator-manual/070_Panel.md", "sections": [1]}], "related": []}
        md = SR.task_md(unit, d, None, {"operator-manual/070_Panel.md": "Operator panel"})
        for part in ("# GUI-1: Alarm button", "2.1.0, Added: Alarm button", "tests (тест)", "| alarm | added |",
                     "apps/x/Alarm.tsx", "operator-manual/070_Panel.md` (Operator panel)", '"Alarm"', "tasks.py diff GUI-1"):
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
    def test_review_and_fix_until_clean(self):
        tmp = Path(tempfile.mkdtemp()).resolve()
        (tmp / "work" / "code-map").mkdir(parents=True)
        runner = SR.Runner(tmp, "sonnet", [])
        issues = {1: 3, 2: 0}
        calls = []

        def session(name, text, agent=None):
            calls.append((name, agent))
            if name.startswith("review-map-"):
                n = int(name.rsplit("-", 1)[1])
                (tmp / f"work/code-map/review-{n}.md").write_text(f"# Раунд {n}\n\nЗамечаний: {issues[n]}\n")
            return {}
        runner.session = session
        self.assertTrue(runner.rounds("map"))
        self.assertEqual(calls, [("review-map-1", "map-reviewer"), ("map-fix-1", None), ("review-map-2", "map-reviewer")])
        self.assertEqual(runner.state["rounds"]["map"], {"1": 3, "2": 0})
        self.assertEqual(SR.count_issues(tmp / "work/code-map/review-1.md"), 3)
        self.assertIsNone(SR.count_issues(tmp / "missing.md"))
        shutil.rmtree(tmp)


if __name__ == "__main__":
    unittest.main()
