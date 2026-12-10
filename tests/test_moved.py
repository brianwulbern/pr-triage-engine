"""The moved-only board reads only the pulls whose cache key changed since their last read
and whose CI test gates have finished. An unchanged pull is left off at any age, so a settled
red is not re-read every day.
"""
import unittest
from unittest import mock

from prtriage import ci_checks, moved as pulls


def _urls(nums):
    return [f"https://github.com/example-org/x/pull/{n}" for n in nums]


def _status(*checks):
    return ci_checks.CICheckStatus(
        head_sha="sha",
        checks=tuple(ci_checks.CICheck(name=n, state=s, description="", url="")
                     for n, s in checks))


class PartitionMoved(unittest.TestCase):
    def _run(self, nums, cached, running, build_ids=True):
        seen_ttls = []

        def fake_state(target, token):
            return ("sha", ["b" + pulls._pr_num_of(target)] if build_ids else [], False)

        def fake_lookup(repo, pr, sha, ids, ttl, signed_off=False):
            seen_ttls.append(ttl)
            return {"result": {}} if pr in cached else None

        with mock.patch.object(pulls, "_cheap_pr_state", side_effect=fake_state), \
             mock.patch("prtriage.pulls_cache.lookup", side_effect=fake_lookup) as lk, \
             mock.patch.object(pulls, "_ci_running",
                               side_effect=lambda t, k: pulls._pr_num_of(t) in running):
            out = pulls._partition_moved(_urls(nums), "tok", "example-org/x",
                                         {"hit": 0, "miss": 0, "stored": 0})
        return out, seen_ttls, lk

    def test_splits_moved_running_unchanged(self):
        (moved, running, unchanged), _, _ = self._run(
            [5, 4, 3, 2, 1], cached={"5", "3"}, running={"2"})
        self.assertEqual([pulls._pr_num_of(t) for t in moved], ["4", "1"])
        self.assertEqual([pulls._pr_num_of(t) for t in running], ["2"])
        self.assertEqual(unchanged, 2)

    def test_unchanged_never_ages_out(self):
        _, ttls, _ = self._run([5, 4], cached={"5", "4"}, running=set())
        self.assertTrue(ttls)
        self.assertTrue(all(t == float("inf") for t in ttls))

    def test_no_build_ids_skips_cache_and_checks_ci(self):
        (moved, running, unchanged), _, lk = self._run(
            [5, 4], cached={"5", "4"}, running={"5"}, build_ids=False)
        lk.assert_not_called()
        self.assertEqual(unchanged, 0)
        self.assertEqual([pulls._pr_num_of(t) for t in running], ["5"])
        self.assertEqual([pulls._pr_num_of(t) for t in moved], ["4"])


class CIRunning(unittest.TestCase):
    def _running(self, status):
        with mock.patch.object(ci_checks, "fetch_pr_check_runs", return_value=status), \
             mock.patch.object(ci_checks, "get_pull_json", return_value={}), \
             mock.patch("prtriage.ci_checks.head_ci_rows", return_value=[]):
            return pulls._ci_running(_urls([1])[0], "tok")

    def test_pending_gate_is_running(self):
        self.assertTrue(self._running(_status(("ci:test:relevant", "pending"),
                                              ("ci:test:stable", "failure"))))

    def test_finished_gates_are_not_running(self):
        self.assertFalse(self._running(_status(("ci:test:relevant", "failure"),
                                               ("ci:test:stable", "success"))))

    def test_no_test_gate_yet_is_running(self):
        self.assertTrue(self._running(_status(("license/cla", "success"))))

    def test_unreadable_status_reads_the_pull(self):
        self.assertFalse(self._running(None))


if __name__ == "__main__":
    unittest.main()
