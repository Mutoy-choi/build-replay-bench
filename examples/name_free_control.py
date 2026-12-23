"""Sanity control for --names: the bundled search policy, but blind to names.

It ranks gems by their stated effects and breaks ties by listing order. Its score must be identical
with original and anonymous names. If it is not, hiding names also changed what the task tells an agent.

  --agent ABS_PYTHON -I -S -B ABS/name_free_control.py ABS/poe1bench/search_participant.py
"""
import importlib.util
import json
import sys

spec = importlib.util.spec_from_file_location("search_participant", sys.argv[1])
bundled = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bundled)
order = {}


def remember(value):
    if isinstance(value, dict):
        for key in ("id", "name"):
            if isinstance(value.get(key), (int, str)):
                order.setdefault((key, value[key]), len(order))
        value = value.values()
    elif not isinstance(value, list):
        return
    for item in value:
        remember(item)


def gem_rank(card, save_mana=False):
    effects = " ".join(stat.replace("_", " ") for stats in card["effects_by_base_level"].values() for stat in stats)
    text = f"{card['tags']} {card['description']} {effects}".lower()
    benefit = sum(word in text for word in bundled.OFFENSE) + 2 * ("added" in text or "damage +% final" in text)
    benefit -= 4 * any(word in text for word in ("instead of you", "trigger", "culling strike", "summon"))
    cost = max(card.get("listed_mana_multiplier_percent_by_base_level", {}).values(), default=130)
    return ((cost, -benefit) if save_mana else (-benefit, cost), order["name", card["name"]])


node_rank = bundled.node_rank
bundled.gem_rank = gem_rank
bundled.node_rank = lambda card, query: (*node_rank(card, query)[:2], order["id", card["id"]])
bundled.Policy.initial_gems.__kwdefaults__["rank"] = gem_rank
bundled.Policy.lane_rank = staticmethod(lambda lane: (*lane[:2], -order["name", lane[2]]))

policy = bundled.Policy(json.loads(sys.stdin.buffer.readline()))
while action := policy.choose():
    print(json.dumps(action), flush=True)
    line = sys.stdin.buffer.readline()
    if not line:
        raise SystemExit("Host closed the pipe")
    reply = json.loads(line)
    if reply["done"]:
        raise SystemExit
    remember(reply["result"])
    policy.observe(action, reply)
print("null", flush=True)
