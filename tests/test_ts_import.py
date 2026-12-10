"""A missing TypeScript import is placed in the file's own import order."""
import unittest

from prtriage import ts_import as Q


class Insert(unittest.TestCase):
    def test_joins_an_existing_brace_import(self):
        t = "import {b, d} from './m';\nimport {x} from './z';\n"
        self.assertEqual(Q.insert_ts_import(t, "c", "./m", False).splitlines()[0],
                         "import {b, c, d} from './m';")

    def test_default_import(self):
        t = "import {a} from './a';\nimport {z} from './z';\n"
        self.assertIn("import randomString from './g';",
                      Q.insert_ts_import(t, "randomString", "./g", True))

    def test_first_when_sorted_first(self):
        t = "import {b} from './b';\n"
        self.assertTrue(Q.insert_ts_import(t, "a", "./a", False).startswith("import {a} from './a';"))


class Bindings(unittest.TestCase):
    def test_import_forms(self):
        t = ("import a, {b as c, type D} from './x';\nimport * as ns from './y';\n"
             "import {\n\tm,\n\tn,\n} from './z';\n")
        self.assertEqual(set(Q.ts_imports(t)), {"a", "c", "D", "ns", "m", "n"})


if __name__ == "__main__":
    unittest.main()
