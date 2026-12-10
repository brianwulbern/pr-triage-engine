import os
import subprocess
import sys
import tempfile
import unittest

from prtriage import board_digest

LOG = """\
🔧 prtriage 1.0.0
  triaging 101 ... done
  triaging 102 ... done
════ OPEN-PR READINESS BOARD (6 pulls) ════
🟢 FORWARD-SAFE (2)
    #101  green, nothing diff-attributable
    #102  green after a re-run
🛑 DO NOT LAND (1)
    #103  compile break in a module the change touches
  ⛔ 1  🟢 2  ⏳ 3
  ⏰ #104  asked 6 working days ago
  ⏰ #105  asked 7 working days ago
  🔔 #104  reminded @dev-a
  ⏸  #106  waiting on @dev-b
🛢️  already held for the database team: #107, #108 \u2014 no new commits
  progress: 6/6
▶ the forward script --apply 101 102
WOULD POST on #103
"""


def _digest(text):
    with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False, encoding="utf-8") as f:
        f.write(text)
    try:
        return board_digest.digest(f.name)
    finally:
        os.unlink(f.name)


class Digest(unittest.TestCase):
    def setUp(self):
        self.out = _digest(LOG).splitlines()

    def test_keeps_the_header_and_counts(self):
        self.assertIn("OPEN-PR READINESS BOARD (6 pulls)", self.out)
        self.assertIn("counts: ⛔ 1  🟢 2  ⏳ 3", self.out)

    def test_quiet_sections_fold_to_numbers_and_loud_ones_keep_lines(self):
        self.assertIn("🟢 FORWARD-SAFE (2): #101 #102", self.out)
        self.assertIn("🛑 DO NOT LAND (1)", self.out)
        self.assertIn("  #103  compile break in a module the change touches", self.out)

    def test_asks_and_holds_fold_into_one_list_per_kind(self):
        self.assertIn("⏰ stale asks, need a new reviewer (2): #104 #105", self.out)
        self.assertIn("🔔 reminded (1): #104", self.out)
        self.assertIn("⏸ awaiting sign-off (1): #106", self.out)
        self.assertIn("🛢 database team held (2): #107 #108", self.out)

    def test_keeps_decisions_and_drops_progress(self):
        self.assertIn("▶ the forward script --apply 101 102", self.out)
        self.assertIn("WOULD POST on #103", self.out)
        self.assertIn("🔧 prtriage 1.0.0", self.out)
        self.assertFalse(any("triaging" in ln or "progress" in ln for ln in self.out))

    def test_long_lines_are_cut(self):
        out = _digest("Traceback " + "x" * 300 + "\n")
        self.assertEqual(len(out), board_digest.W + 1)
        self.assertTrue(out.endswith("…"))

    def test_runs_as_a_module(self):
        r = subprocess.run([sys.executable, "-m", "prtriage.board_digest", os.devnull],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
