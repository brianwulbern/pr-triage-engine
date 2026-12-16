"""Changed specs are compared with the specs each CI build actually ran."""
import unittest

from prtriage import spec_coverage as S

ROOT = "modules/test/playwright/tests/"
REDIRECT = "search-web/main/redirect.spec.ts"


class UnrunSpecs(unittest.TestCase):
    def _unrun(self, builds, paths=(ROOT + REDIRECT,)):
        return S.unrun_specs(paths, {}, builds)

    def test_no_spec_ran_at_all(self):
        self.assertEqual(self._unrun([{"specs_run": []}]), [ROOT + REDIRECT])

    def test_only_other_specs_ran(self):
        self.assertEqual(self._unrun([{"specs_run": ["stable/home.spec.ts"]}]),
                         [ROOT + REDIRECT])

    def test_a_spec_that_ran_in_any_build_is_covered(self):
        self.assertEqual(self._unrun([{"specs_run": []}, {"specs_run": [REDIRECT]}]), [])

    def test_a_pull_without_specs_has_nothing_to_report(self):
        self.assertEqual(self._unrun([{"specs_run": []}], ("modules/a/A.java",)), [])

    def test_builds_that_do_not_say_what_ran_report_nothing(self):
        self.assertEqual(self._unrun([{}]), [])
        self.assertEqual(self._unrun([None]), [])


if __name__ == "__main__":
    unittest.main()
