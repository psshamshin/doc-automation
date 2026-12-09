import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from pipeline.run import add_named_guides


class NamedGuideTest(unittest.TestCase):
    def test_named_sections_extend_map_without_common_nouns(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            docs = base / "docs/src/MD_rus/docs/guide"
            docs.mkdir(parents=True)
            for page in ("Архив событий", "Пользователи", "Поиск"):
                (docs / (page + ".md")).write_text(f'# Раздел "{page}"')
            unit = {"decision": {"class_draft": {"value": "Д3"}}, "entries": [],
                    "jira": {"description": "Рядовые пользователи. Страницы:\n-Архив событий\n-Поиск"},
                    "doc_candidates": [{"doc": "guide/original.md", "why": ["карта"]}]}
            ds = SimpleNamespace(langs=["rus"], profile={"guide_dirs": ["guide"]})
            add_named_guides(ds, base, [unit])
            self.assertEqual({p["doc"] for p in unit["doc_candidates"]},
                             {"guide/original.md", "guide/Архив событий.md", "guide/Поиск.md"})
