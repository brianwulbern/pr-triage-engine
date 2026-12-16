"""Which spec file a test case belongs to, and which specs a diff changes."""
import unittest

from prtriage import spec_coverage as S

ROOT = "modules/test/playwright/tests/"


class SpecOfCase(unittest.TestCase):
    def test_reads_the_file_from_the_case_name(self):
        name = "search-web/main/redirect.spec.ts > Links > with a > in the title"
        self.assertEqual(S.spec_of_case(name, "PASSED"), "search-web/main/redirect.spec.ts")
        self.assertEqual(S.spec_of_case(name, "failed"), "search-web/main/redirect.spec.ts")

    def test_a_case_without_a_result_did_not_run(self):
        for status in ("UNTESTED", "INCOMPLETE", "BLOCKED", "", None):
            self.assertIsNone(S.spec_of_case("a/b.spec.ts > c", status))

    def test_batch_rows_and_java_tests_are_not_specs(self):
        for name in ("playwright-js-tomcat90-mysql57/0/0", "com.product.FooTest", "", None):
            self.assertIsNone(S.spec_of_case(name, "PASSED"))


class ChangedSpecs(unittest.TestCase):
    def test_deleted_specs_and_helpers_are_left_out(self):
        paths = [ROOT + "a/x.spec.ts", ROOT + "a/gone.spec.ts", ROOT + "a/pages/Page.ts"]
        patches = {ROOT + "a/gone.spec.ts": "diff --git a/x b/x\ndeleted file mode 100644\n"}
        self.assertEqual(S.changed_specs(paths, patches), [ROOT + "a/x.spec.ts"])

    def test_a_renamed_spec_is_looked_up_by_its_new_name(self):
        old, new = ROOT + "a/old.spec.ts", ROOT + "a/new.spec.ts"
        patches = {old: f"diff --git a/{old} b/{new}\nrename from {old}\nrename to {new}\n"}
        self.assertEqual(S.changed_specs([old], patches), [new])


if __name__ == "__main__":
    unittest.main()
