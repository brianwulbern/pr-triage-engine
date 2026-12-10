"""A git call that cannot hang the run.

A push runs the repository's hooks, and a slow or stuck hook used to hold the whole board. The
call runs git in its own process session, so on a timeout the whole group (git and every hook it
started) is stopped, and the caller gets exit status 124 with a message instead of an exception.

Extracted from the production tool; the function below is the real implementation.
"""
from __future__ import annotations

import os
import subprocess
from typing import Dict, List, Optional, Tuple


def git(root: str, args: List[str], extra_env: Optional[Dict[str, str]] = None,
        inp: Optional[str] = None, timeout: int = 240) -> Tuple[int, str, str]:
    p = subprocess.Popen(["git", "-C", root, *args], stdin=subprocess.PIPE if inp is not None
                         else subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True,
                         env={**os.environ, **(extra_env or {})}, start_new_session=True)
    try:
        out, err = p.communicate(inp, timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, 9)
        except ProcessLookupError:
            pass
        p.communicate()
        return 124, "", (f"git {args[0]} timed out after {timeout}s; stopped it and its "
                         f"hooks")
    return p.returncode, out, err
