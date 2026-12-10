"""Разметка кода: модули, экраны, каркас приложения, импорты через индексные файлы, перенос описаний между версиями."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from pipeline import codemap as CM
from pipeline import mapstore as MAP

FILES = {
    "package.json": '{"name": "@x/root"}',
    "apps/shop/package.json": '{"name": "@x/shop"}',
    "apps/shop/src/app/routes.ts": "export const routes = {\n  orders: {\n    list: '/orders',\n  },\n  info: '/info',\n};\n",
    "apps/shop/src/app/App.tsx": "import { Navbar } from '../widgets/navbar/Navbar';\nimport Router from './router';\n",
    "apps/shop/src/app/router.tsx": (
        "import { OrdersPage } from '@x/pages';\nimport { InfoPage } from '../pages/info/InfoPage';\n"
        "import { routes } from './routes';\n\nfunction Info() {\n  return <InfoPage mode=\"full\" />;\n}\n\n"
        "export default function Router() {\n  return (\n    <Switch>\n"
        "      <Route path={routes.orders.list} component={OrdersPage} />\n"
        "      {/* <Route path=\"/old\" component={OrdersPage} /> */}\n"
        "      <Route path={routes.info} component={Info} />\n"
        "      {import.meta.env.DEV && (\n        <Route path=\"/dev\" component={OrdersPage} />\n      )}\n"
        "    </Switch>\n  );\n}\n"),
    "apps/shop/src/widgets/navbar/Navbar.tsx": "export const Navbar = () => null;\n",
    "apps/shop/src/pages/info/InfoPage.tsx": "export const InfoPage = () => null;\n",
    "packages/pages/package.json": '{"name": "@x/pages"}',
    "packages/pages/index.ts": "export { OrdersPage } from './orders/OrdersPage';\nexport { Other } from './other/Other';\n",
    "packages/pages/orders/OrdersPage.tsx": "import { useT } from './i18n';\nconst u = import.meta.env.VITE_ORDERS;\nexport const OrdersPage = () => null;\n",
    "packages/pages/orders/i18n.ts": "export const en = { title: 'Orders list' };\n",
    "packages/pages/other/Other.tsx": "export const Other = () => null;\n",
}


class CodeMapTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.root = self.tmp / "new"
        for rel, text in FILES.items():
            (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.root / rel).write_text(text)
        (self.tmp / "old" / "packages" / "pages" / "orders").mkdir(parents=True)
        rows = [{"locale": "en", "key": "title", "value": "Orders list", "file": "packages/pages/orders/i18n.ts"},
                {"locale": "ru", "key": "title", "value": "Список заказов", "file": "packages/pages/orders/i18n.ts"}]
        docs = {"eng": {"guide/orders.md": 'Open the "Orders list" page.'}, "rus": {"guide/orders.md": "Список заказов"}}
        self.cm = CM.build(self.tmp / "old", self.root, "apps/shop", ["apps/shop/src"], rows, {"en": "eng", "ru": "rus"},
                           {}, docs, [])

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_modules_by_layer(self):
        self.assertEqual(CM.module_of("packages/monokit/features/send-alarm/AlarmButton.tsx"), "packages/monokit/features/send-alarm")
        self.assertEqual(CM.module_of("apps/point3/src/app/router.tsx"), "apps/point3/src/app")
        self.assertEqual(CM.module_of("packages/pages/video-analytics/i18n/index.ts"), "packages/pages/video-analytics")
        self.assertEqual(CM.module_of("packages/utils/src/date.ts"), "packages/utils")
        files = [f"packages/pages/point/{d}/F{i}.tsx" for d in ("users", "roles") for i in range(30)] + ["packages/pages/point/index.ts"]
        mod = CM.split_large(files, limit=40)
        self.assertEqual(mod["packages/pages/point/users/F1.tsx"], "packages/pages/point/users")
        self.assertEqual(mod["packages/pages/point/index.ts"], "packages/pages/point")

    def test_screens_from_router(self):
        sc = {s["path"]: s for s in self.cm["screens"]}
        self.assertEqual(set(sc), {"/orders", "/info", "/dev"})                    # закомментированный маршрут не считается
        self.assertEqual(sc["/orders"]["module"], "packages/pages/orders")         # через индексный файл пакета
        self.assertEqual(sc["/info"]["module"], "apps/shop/src/pages/info")       # компонент объявлен в роутере
        self.assertTrue(sc["/dev"]["dev_only"])
        self.assertFalse(sc["/orders"]["dev_only"])

    def test_route_location_does_not_invalidate_a_dependent_module(self):
        name = "packages/pages/orders"
        screen = next(s for s in self.cm["screens"] if s["path"] == "/orders")
        before = MAP.code_inventory(self.cm, self.root)[name]
        old_location = MAP.code_inventory(self.cm, self.root, legacy=True)[name]
        router, line = screen["router"].rsplit(":", 1)
        screen["router"] = f"{router}:{int(line) + 3}"
        self.assertEqual(MAP.code_inventory(self.cm, self.root)[name], before)
        self.assertNotEqual(MAP.code_inventory(self.cm, self.root, legacy=True)[name], old_location)
        self.assertEqual(screen["router"], f"{router}:{int(line) + 3}")
        screen["auth"] = "orders:read"
        self.assertNotEqual(MAP.code_inventory(self.cm, self.root)[name], before)

    def test_named_import_from_barrel_does_not_pull_whole_package(self):
        self.assertNotIn("packages/pages/other", self.cm["modules"])
        self.assertEqual(self.cm["modules"]["packages/pages/orders"]["screens"], ["/orders", "/dev"])

    def test_shell_labels_env_and_docs(self):
        self.assertEqual(self.cm["modules"]["apps/shop/src/widgets/navbar"]["screens"], [CM.SHELL])
        orders = self.cm["modules"]["packages/pages/orders"]
        self.assertIn("VITE_ORDERS", orders["env"])
        self.assertEqual(orders["labels"][0]["ru"], "Список заказов")
        self.assertEqual(orders["docs_eng"][0]["page"], "guide/orders.md")
        self.assertFalse(orders["new"])
        self.assertTrue(self.cm["modules"]["apps/shop/src/pages/info"]["new"])

    def test_descriptions_carry_over_between_versions(self):
        out1 = self.tmp / "map1"
        meta = {"repo": "x-root", "app": "apps/shop", "version": "1.0"}
        st = CM.write_map(self.cm, out1, "Shop", meta, None, set())
        self.assertTrue(all(s == "new" for s in st.values()))
        self.assertEqual(set(CM.undescribed(out1)), set(self.cm["modules"]) | {"README.md"})
        for name in self.cm["modules"]:
            card = out1 / "modules" / f"{CM.slug(name)}.md"
            card.write_text(card.read_text().replace(CM.TODO, f"**Назначение:** {name}"))
        out2 = self.tmp / "map2"
        stored = {"descriptions": {name: f"**Назначение:** {name}" for name in self.cm["modules"]}}
        changed = {"apps/shop/src/widgets/navbar", "apps/shop/src/pages/info"}
        st2 = CM.write_map(self.cm, out2, "Shop", dict(meta, version="1.1"), stored, changed)
        self.assertEqual(st2["apps/shop/src/widgets/navbar"], "changed")
        self.assertEqual(st2["packages/pages/orders"], "kept")
        self.assertEqual(st2["apps/shop/src/pages/info"], "changed")
        nav = (out2 / "modules" / f"{CM.slug('apps/shop/src/widgets/navbar')}.md").read_text()
        self.assertIn(CM.CHANGED_NOTE, nav)
        self.assertIn("apps/shop/src/widgets/navbar", CM.undescribed(out2))           # пометка не снята: не обновлено
        self.assertNotIn("packages/pages/orders", CM.undescribed(out2))
        self.assertEqual(CM.read_desc(nav), "**Назначение:** apps/shop/src/widgets/navbar")
        self.assertIn("Обновить (изменились в релизе): 2", (out2 / "status.md").read_text())
        self.assertEqual(json.loads((out2 / "meta.json").read_text())["kinds"]["packages/pages/orders"], "feature")

    def test_task_section_links_cards_and_repo_id(self):
        rows = CM.task_section(["packages/pages/orders/OrdersPage.tsx"], self.cm)
        self.assertTrue(any("work/code-map/modules/packages__pages__orders.md" in r and "guide/orders.md" in r for r in rows))
        self.assertEqual(CM.repo_id(self.root), "x-root")
        (self.tmp / "lerna-app@2.11.1").mkdir()
        self.assertEqual(CM.repo_id(self.tmp / "lerna-app@2.11.1"), "lerna-app")


if __name__ == "__main__":
    unittest.main()
