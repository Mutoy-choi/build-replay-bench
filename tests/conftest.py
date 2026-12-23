"""Tests that open a task need the pinned engine. Without it they are skipped.

POB_REPO=ABS/pob-play POE_LINUX_RUNTIME=ABS/pob-runtime python -m pytest   (omit the runtime on Windows)
"""
import os
from pathlib import Path
import sys

import pytest

from poe1bench import arena_core
from poe1bench.arena_core import assets, worker


@pytest.fixture
def room(tmp_path, monkeypatch):
    """Open one task in this process. The returned call(name, **arguments) gives the tool's result."""
    if "POB_REPO" not in os.environ:
        pytest.skip("needs the pinned engine (POB_REPO)")
    runtime = os.environ.get("POE_LINUX_RUNTIME")
    if runtime:
        monkeypatch.setenv("POE_LINUX_BOOTSTRAP", str(Path(arena_core.__file__).with_name("launch.lua")))

    def open_task(track, *, with_opening=False):
        identity = assets.suite_identity(track)
        assets.stage_host(tmp_path / "host", identity, track, None, runtime and Path(runtime))
        env = worker.game(tmp_path / "host", tmp_path / "room", track, identity["version"], None, identity["interface"],
                          objective=worker.BEST_ELIGIBLE)
        def call(name, **arguments):
            return env.call(name, arguments)["result"]

        call.reply, call.catalog = env.call, env.public.name_catalog
        return (env.hello(), call) if with_opening else call

    paths = sys.path[:]
    yield open_task
    # A worker process serves one task, so forget the staged modules before the next one.
    sys.path[:] = paths
    for name, module in list(sys.modules.items()):
        if str(getattr(module, "__file__", None) or "").startswith(str(tmp_path)):
            del sys.modules[name]
