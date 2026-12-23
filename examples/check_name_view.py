"""Check one track without a model: does anything leak through --names anonymous, and is list_next_passives true?

  python examples/check_name_view.py --pob DIR [--runtime DIR] --track ranger

Everything the tools can show is read through the anonymous view and scanned. Exits 1 on any finding.
"""
import argparse
import json
import os
from pathlib import Path
import random
import re
import sys
from tempfile import TemporaryDirectory

from poe1bench import arena_core
from poe1bench.arena_core import assets, masking, worker

parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument("--pob", type=Path, required=True)
parser.add_argument("--runtime", type=Path)
parser.add_argument("--track", choices=assets.SUITE_TRACKS, required=True)
args = parser.parse_args()
os.environ.update(POB_REPO=str(args.pob.resolve()))
if args.runtime:
    os.environ.update(POE_LINUX_RUNTIME=str(args.runtime.resolve()),
                      POE_LINUX_BOOTSTRAP=str(Path(arena_core.__file__).with_name("launch.lua")))
problems = []

with TemporaryDirectory(prefix="poe-names-") as folder:
    stage, identity = Path(folder) / "host", assets.suite_identity(args.track)
    assets.stage_host(stage, identity, args.track, None, args.runtime and args.runtime.resolve())
    env = worker.game(stage, Path(folder) / "room", args.track, identity["version"], None, identity["interface"],
                      objective=worker.BEST_ELIGIBLE)
    sys.modules["environment"].ACTION_LIMIT = 10**9
    catalog = json.loads(json.dumps(env.public.name_catalog()))
    view = masking.View(catalog, 7)
    shown = [view.opening(env.hello())]

    def call(name, **arguments):
        action = view.action({"name": name, "arguments": arguments})
        shown.append(view.reply(json.loads(json.dumps(env.call(action["name"], action["arguments"])))))
        return shown[-1]["result"]

    def pages(name, **arguments):
        offset = 0
        while offset is not None:
            page = call(name, offset=offset, limit=40, **arguments)
            yield from page["entries"]
            offset = page["next_offset"]

    def allocated(draft):
        return set(call("get_draft", draft_id=draft, compact=False)["plan"]["nodes"])

    task = call("observe_task", include_gear=True)
    nodes = {e["id"]: e for kind in sorted(masking.NODE_TYPES) for e in pages("search_passives", node_type=kind)}
    supports = [e["name"] for e in pages("search_supports", selectable_only=False)]
    for node in nodes:
        call("inspect_entry", kind="node", key=str(node))
    for name in supports:
        call("inspect_entry", kind="support", key=name)
    if len(nodes) != len(catalog["nodes"]) or len(supports) != len(catalog["supports"]):
        problems.append("the crawl did not reach every node and support")

    # Every listed route must be what the planner buys, node for node and point for point.
    free = [slot["index"] for slot in task["main_group_slots"] if slot["fixed"] is None]
    gems = [e["name"] for e in pages("search_supports")][:len(free)]
    draft = call("plan_build", ascendancy=task["ascendancies"][0]["name"], supports=gems)["draft_id"]
    rng, routes = random.Random(1), 0
    for _ in range(6):
        own = allocated(draft)
        entries = [e for e in pages("list_next_passives", draft_id=draft, max_points=3) if e["type"] != "Mastery"]
        for entry in rng.sample(entries, min(25, len(entries))):
            field = "asc_goals" if entry["ascendancy"] else "goals"
            bought = allocated(call("extend_build", base_id=draft, **{field: [entry["id"]]})["draft_id"]) - own
            routes += 1
            if bought != {step["id"] for step in entry["path"]} | {entry["id"]} or len(bought) != entry["additional_paid_points"]:
                problems.append(f"route to {entry['id']} differs from the planner")
        chosen = [e for e in rng.sample(entries, min(3, len(entries)))]
        draft = call("extend_build", base_id=draft, goals=[e["id"] for e in chosen if not e["ascendancy"]],
                     asc_goals=[e["id"] for e in chosen if e["ascendancy"]])["draft_id"]

    # Names and IDs recalled from memory must not work.
    unique = {n[2]: n[0] for n in catalog["nodes"] if n[1] in ("Notable", "Keystone")}
    effects = " \n ".join([n[2] for n in catalog["nodes"] if n[1] not in masking.UNIQUE_TYPES]
                          + [masking.without_skill_names(line) for n in env.public.nodes.values() for line in
                             (*n["stats"], *(s for o in n.get("mastery_options", ()) for s in o["stats"]))]
                          + [f"{s['description']} {s['tags']}" for s in env.public.supports.values()])
    scanned = len(shown)
    for name, native in unique.items():
        found = {view.back["node"][e["id"]] for e in call("search_passives", query=name, limit=40)["entries"]}
        if native in found and name not in effects:
            problems.append(f"searching the hidden name {name!r} finds its node")
    for name in catalog["supports"]:
        if "error" not in call("inspect_entry", kind="support", key=name):
            problems.append(f"the hidden gem name {name!r} still resolves")
    for native in unique.values():
        if "error" not in call("inspect_entry", kind="node", key=str(native)):
            problems.append(f"the native node ID {native} still resolves")

interface_words = set(masking.words(json.dumps(env.hello()))) | {"rarity", "item", "level", "quality", "implicits", "field", "natural"}
proper = set(catalog["proper_words"]) - interface_words
hidden = [n for n in {*unique, *catalog["supports"], *catalog["ascendancies"], *masking.SKILL_NAMES, catalog["skill"],
                      catalog["class"]} if n not in effects]
phrases = re.compile("|".join(rf"(?<![A-Za-z]){re.escape(n)}(?![A-Za-z])" for n in hidden))
ID_KEYS = masking.ID_LISTS | {"id", "site", "effect", "class_start_id", "start_id"}


def scan(value, key=None):
    if isinstance(value, dict):
        for k, v in value.items():
            scan(v, k)
    elif isinstance(value, list):
        for v in value:
            scan(v, key)
    elif isinstance(value, str) and key not in ("query", "fingerprint"):
        problems.extend(f"{key}: {hit!r}" for hit in {*phrases.findall(value), *(proper & set(masking.words(value)))})
    elif type(value) is int and key in ID_KEYS and 3 < value < masking.FIRST_SYMBOL:
        problems.append(f"{key}: native-range ID {value}")


for message in shown[:scanned]:
    scan(message)
print(json.dumps({"track": args.track, "nodes": len(nodes), "supports": len(supports), "messages_scanned": scanned,
                  "hidden_names": len(hidden), "routes_checked": routes, "problems": len(problems), "examples": problems[:10]}))
sys.exit(bool(problems))
