import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from genome import BASELINE, Case, Result, catalog, cases, choose, decision, oracle, run, solve, verify


class GenomeTest(unittest.TestCase):
    def test_weighted_detour(self):
        c = cases(1)[2]
        self.assertEqual(oracle(c), 4)
        for h in ("zero", "manhattan"):
            self.assertTrue(verify(c, solve(c, h), 4))

    def test_unreachable(self):
        c = cases(1)[0]
        self.assertIsNone(oracle(c))
        self.assertTrue(verify(c, solve(c, "manhattan"), None))

    def test_same_start_goal(self):
        c = cases(1)[1]
        self.assertEqual(solve(c, "manhattan").cost, 0)

    def test_invalid_path_nonadjacent(self):
        c = cases(1)[2]
        self.assertFalse(verify(c, Result((c.start,c.goal),4,2), 4))

    def test_invalid_path_out_of_bounds(self):
        c = cases(1)[2]
        self.assertFalse(verify(c, Result((c.start,(-1,0),c.goal),4,3), 4))

    def test_wrong_cost(self):
        c = cases(1)[2]
        self.assertFalse(verify(c, Result(None,9,1), 4))

    def test_unknown_heuristic(self):
        with self.assertRaises(KeyError):
            solve(cases(1)[1], "external-code")

    def test_reject_failed_on_holdout(self):
        self.assertEqual(decision("heap+manhattan", {"passed":1,"total":1,"expanded":10},
                                  {"passed":0,"total":1,"expanded":1}), "REJECT")

    def test_no_gain(self):
        r = {"passed":1,"total":1,"expanded":10}
        self.assertEqual(decision("heap+manhattan",r,r), "NO_IMPROVEMENT")

    def test_choose_excludes_incorrect(self):
        self.assertEqual(choose({BASELINE:{"passed":1,"total":1,"expanded":10},
                                 "broken":{"passed":0,"total":1,"expanded":1}}), BASELINE)

    def test_no_eligible(self):
        with self.assertRaises(ValueError):
            choose({"broken":{"passed":0,"total":1,"expanded":1}})

    def test_catalog_does_not_trust_external_approval(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/"catalog.json"
            p.write_text(json.dumps([{"repository":"x/y","commit":"a"*40,
                                     "status":"APPROVED","command":"untrusted"}]))
            self.assertEqual(catalog(p), [{"repository":"x/y","commit":"a"*40,
                                          "status":"UNREVIEWED_METADATA_ONLY"}])

    def test_catalog_rejects_unpinned(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/"catalog.json"
            p.write_text('[{"repository":"x/y","commit":"main"}]')
            with self.assertRaises(ValueError):
                catalog(p)

    def test_report_and_hash(self):
        a, b = run(), run()
        self.assertEqual(a,b)
        self.assertFalse(a["external_code_executed"])
        self.assertFalse(a["automatically_integrated"])
        self.assertEqual(a["holdout"]["candidate"]["passed"],21)
        self.assertEqual(a["decision"], "PROPOSE_FOR_HUMAN_REVIEW")
        digest = a.pop("sha256")
        canonical = json.dumps(a,sort_keys=True,separators=(",",":"),ensure_ascii=False)
        self.assertEqual(digest,hashlib.sha256(canonical.encode()).hexdigest())


if __name__ == "__main__":
    unittest.main()
