import json
from pathlib import Path
import subprocess
import sys

import pytest

from poe1bench import search_participant
from poe1bench.arena_core.masking import View

CONTROL = Path(__file__).parents[1] / "examples/name_free_control.py"
COMMAND = [sys.executable, "-I", "-S", "-B", CONTROL, search_participant.__file__]
ACTIONS = 60


def play(view, opening, answer):
    """Let the control act through one name view. Yield each action with original names."""
    with subprocess.Popen(COMMAND, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8") as agent:
        event = view.opening(opening)
        for _ in range(ACTIONS):
            print(json.dumps(event), file=agent.stdin, flush=True)
            action = json.loads(agent.stdout.readline())
            if action is None:
                break
            action = view.action(action)
            action["arguments"].pop("match_names", None)
            yield action
            event = view.reply(json.loads(json.dumps(answer(action))))
        agent.kill()


@pytest.mark.parametrize("track", ["templar", "ranger", "shadow"])
def test_control_acts_the_same_under_any_names(room, track):
    opening, call = room(track, with_opening=True)
    opening, catalog, replies = json.loads(json.dumps(opening)), json.loads(json.dumps(call.catalog())), []

    def ask(action):
        replies.append(call.reply(action["name"], action["arguments"]))
        return replies[-1]

    recorded = list(play(View(), opening, ask))
    assert any(action["name"] == "evaluate_build" for action in recorded)
    for seed in range(20):
        stored = iter(replies)
        assert list(play(View(catalog, seed), opening, lambda action: next(stored))) == recorded, f"name seed {seed}"
