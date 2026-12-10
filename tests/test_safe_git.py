import os
import subprocess
import tempfile
import time
import unittest

from prtriage import safe_git as FB


class SlowHookTimesOutCleanly(unittest.TestCase):
    def test_timeout_returns_an_error_and_stops_the_children(self):
        root = tempfile.mkdtemp()
        subprocess.run(["git", "init", "-q", root], check=True)
        mark = os.path.join(root, "still-running")
        start = time.time()
        rc, out, err = FB.git(root, ["-c", f"alias.slow=!sleep 3; touch {mark}", "slow"],
                              timeout=1)
        self.assertEqual(rc, 124)
        self.assertIn("timed out after 1s", err)
        self.assertLess(time.time() - start, 3)
        time.sleep(3)
        self.assertFalse(os.path.exists(mark))


if __name__ == "__main__":
    unittest.main()
