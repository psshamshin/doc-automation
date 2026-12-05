import json
import shutil

from pipeline import changelog
from tests.helpers import Workdir


class AutomatedReviewTest(Workdir):
    def test_run_without_approval_with_explicit_snapshots(self):
        shutil.rmtree(self.data / "docs-reference")
        manifest = self.data / "dataset.json"
        config = json.loads(manifest.read_text())
        slots = ("source-code-old", "source-code-new", "docs-previous-release")
        config["snapshots"] = {slot: "snapshot-" + str(i) for i, slot in enumerate(slots)}
        for slot, folder in config["snapshots"].items():
            (self.data / slot).rename(self.data / folder)
        manifest.write_text(json.dumps(config))
        self.cli("run", "--dry-run")
        self.assertIn("Проверено: [ ]", (self.out / "review.md").read_text())
        queue = json.loads((self.out / "agent/queue.json").read_text())
        self.assertTrue(any(item["kind"] == "decide" for item in queue["items"]))
        self.assertFalse(queue["launched"])
        self.assertTrue((self.out / "sources.html").is_file())

    def test_changelog_location_and_custom_project_key(self):
        path = self.tmp / "changes.md"
        path.write_text("## [1.2.0]\n### Изменено\n* [app] NEWPROJ-42 Первая строка\n  продолжение\n")
        entry = changelog.parse_changelog(path)[0]["entries"][0]
        self.assertEqual((entry["task"], entry["line_start"], entry["line_end"]), ("NEWPROJ-42", 3, 4))
