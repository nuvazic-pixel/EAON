import unittest
from discover import discover


class DiscoveryTest(unittest.TestCase):
    def test_pins_public_limits_and_ignores_commands(self):
        calls = []
        def fetch(path):
            calls.append(path)
            if path.startswith("/search/"):
                return {"items":[{"full_name":f"a/r{i}","private":False,
                                  "default_branch":"main","command":"untrusted"}
                                 for i in range(10)]}
            return {"sha":"a"*40}
        records = discover(fetch)
        self.assertEqual(len(records),5)
        self.assertEqual(len(calls),6)
        self.assertNotIn("command",records[0])
        self.assertEqual(records[0]["status"],"UNREVIEWED_METADATA_ONLY")

    def test_private_and_malformed_repositories_not_resolved(self):
        calls=[]
        def fetch(path):
            calls.append(path)
            return {"items":[{"full_name":"a/b","private":True,"default_branch":"main"},
                             {"full_name":"../b","private":False,"default_branch":"main"}]}
        with self.assertRaises(ValueError):
            discover(fetch)
        self.assertEqual(len(calls),1)

    def test_unpinned_fails(self):
        def fetch(path):
            if path.startswith("/search/"):
                return {"items":[{"full_name":"a/b","private":False,"default_branch":"main"}]}
            return {"sha":"main"}
        with self.assertRaises(ValueError):
            discover(fetch)

    def test_incomplete_fails(self):
        with self.assertRaises(ValueError):
            discover(lambda _: {"items":[], "incomplete_results":True})


if __name__ == "__main__":
    unittest.main()
