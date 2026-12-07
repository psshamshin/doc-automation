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
        self.cli("run", "--legacy", "--dry-run")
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

    def test_pages_are_published_once_and_recovery_preserves_edits(self):
        from unittest.mock import patch
        from pipeline import page_batch
        from pipeline.layout import Dataset

        ds = Dataset(str(self.data), out=str(self.out))
        page = ds.result_dir / "MD_rus/docs/shared.md"
        page.parent.mkdir(parents=True)
        page.write_text("A\nB\n")
        with page_batch.run_lock(self.out):
            with patch.object(page_batch, "publish", side_effect=OSError("interrupted")):
                with self.assertRaises(OSError):
                    with page_batch.page_batch(ds) as draft:
                        staged = draft.result_dir / page.relative_to(ds.result_dir)
                        staged.write_text(staged.read_text().replace("A", "AA"))
                        staged.write_text(staged.read_text().replace("B", "BB"))
                        self.assertEqual(page.read_text(), "A\nB\n")
        rows = json.loads((self.out / page_batch.DRAFT / page_batch.MANIFEST).read_text())
        self.assertEqual(len(rows), 1)
        with page_batch.run_lock(self.out):
            self.assertEqual(page.read_text(), "AA\nBB\n")
        self.assertFalse((self.out / page_batch.DRAFT).exists())

    def test_historical_note_survives_filename_collision(self):
        from pipeline import docs, draft, product, releases
        from pipeline.layout import Dataset, DatasetError
        from pipeline.run import step_workspace

        ds = Dataset(str(self.data), out=str(self.out))
        base = docs.docs_root(ds.slot(product.SLOT_DOCS_OLD), "rus") / "release-notes"
        original = next(base.glob("*.md"))
        version = releases.parse_release_notes(original.read_text())["version"]
        old_name = releases.release_notes_filename(version)
        original.rename(base / ds.versions["release_notes_file"])
        (base / ".pages").write_text("nav:\n    - " + ds.versions["release_notes_file"] + "\n")
        step_workspace(ds, False)
        target = docs.workspace_root(ds.result_dir, "rus") / "release-notes" / ds.versions["release_notes_file"]
        body = target.read_text()
        for _ in range(2):
            self.assertEqual(draft.preserve_previous_note(ds, "rus", target), old_name)
            self.assertEqual(target.with_name(old_name).read_text(), body)
            self.assertEqual(target.with_name(".pages").read_text().count(old_name), 1)
        target.with_name(old_name).write_text("other content")
        with self.assertRaises(DatasetError):
            draft.preserve_previous_note(ds, "rus", target)
        self.assertEqual(target.read_text(), body)
