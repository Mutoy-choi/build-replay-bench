import os
from pathlib import Path
import subprocess
import sys

import pytest

SCRIPT = Path(__file__).parents[1] / "examples/check_name_view.py"


@pytest.mark.skipif("POB_REPO" not in os.environ, reason="needs the pinned engine (POB_REPO)")
@pytest.mark.parametrize("track", ["templar", "ranger", "shadow"])
def test_anonymous_view_leaks_no_name_or_id(track):
    runtime = os.environ.get("POE_LINUX_RUNTIME")
    command = [sys.executable, SCRIPT, "--pob", os.environ["POB_REPO"], "--track", track]
    run = subprocess.run(command + (["--runtime", runtime] if runtime else []), capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
