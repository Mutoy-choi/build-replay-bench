"""Random legal agent: the floor that a model has to beat.

It measures 12 plans. Each takes a random ascendancy, 4 to 16 random notables and a random gem in
every socket. It reads no effect text and learns nothing from a result. FILL below 1 leaves some
sockets empty.

  --agent ABS_PYTHON -I -S -B ABS/random_agent.py SEED [FILL]
"""
import json
import random
import sys

rng = random.Random(int(sys.argv[1]))
fill = float(sys.argv[2]) if len(sys.argv) > 2 else 1.0
opening = json.loads(sys.stdin.buffer.readline())


def call(name, **arguments):
    print(json.dumps({"name": name, "arguments": arguments}), flush=True)
    line = sys.stdin.buffer.readline()
    if not line:
        raise SystemExit("Host closed the pipe")
    reply = json.loads(line)
    if reply["done"]:
        raise SystemExit
    return reply["result"]


def every(name, **arguments):
    offset, entries = 0, []
    while offset is not None:
        page = call(name, limit=40, offset=offset, **arguments)
        entries += page["entries"]
        offset = page["next_offset"]
    return entries


sockets = opening["editable_support_sockets"]
gems = {socket: sorted(e["name"] for e in every("search_supports", socket=socket)) for socket in sockets}
notables = sorted((e["ascendancy"] or "", e["id"]) for e in every("search_passives", node_type="Notable"))
branches = sorted({branch for branch, _ in notables} - {""})
for _ in range(opening["budget"]["evaluations_remaining"]):
    branch = rng.choice(branches)
    goals = rng.sample([i for owner, i in notables if owner in ("", branch)], rng.randint(4, 16))
    supports = []
    for socket in sockets:
        names = [name for name in gems[socket] if name not in supports]
        supports.append(rng.choice(names) if rng.random() < fill else "")
    draft = call("plan_build", ascendancy=branch, goals=goals, supports=supports)
    if draft["ready"]:
        call("evaluate_build", draft_id=draft["draft_id"])
print("null", flush=True)
