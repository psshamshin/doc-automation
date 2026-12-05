import unittest
from pipeline import facts

class FactsTest(unittest.TestCase):
    def test_foreign_requires_external_attribution_and_no_reachable_source(self):
        unit={"decision":{"product":{"value":"other","rule":"В2"}},"files":[]}
        self.assertTrue(facts.foreign(unit))
        unit["files"]=[{"relevant":True,"reachable_from_app":True,"category":"source"}]
        self.assertFalse(facts.foreign(unit))

    def test_review_without_counterevidence_keeps_confirmed_release_fact(self):
        first={"rn":"include","claim":"feature","quote":"evidence"}
        second={"rn":"review","doc":"review","contradiction":""}
        self.assertEqual(facts.merge(first,second,{}),dict(second,**first))
        second["contradiction"]="disabled"
        self.assertEqual(facts.merge(first,second,{"patch":"disabled"}),second)

    def test_guide_requires_matching_anchor_on_selected_page(self):
        row={"doc":"edit","rn":"skip","page":"p","anchor":"absent"}
        packet={"excerpt":[{"page":"p","text":"actual paragraph"}]}
        self.assertEqual(facts.validate(row,packet)["doc"],"review")
        row["anchor"]="actual paragraph"
        self.assertEqual(facts.validate(row,packet)["doc"],"edit")
