"""Cold, seeded parity check of the v8 static attribute preview against native PoB.

No model calls or persistent game data. Run separately for each track:
    python examples/check_attribute_preview.py --pob PATH --track ranger
Use --runtime PATH on Linux. Every accepted random draft is evaluated by the
normal native grader, regardless of whether the build is eligible.
"""
import argparse
import json
import os
from pathlib import Path
import random
import tempfile

from poe1bench.arena_core import assets, worker


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pob", type=Path, required=True)
    parser.add_argument("--runtime", type=Path)
    parser.add_argument("--track", choices=assets.SUITE_TRACKS, required=True)
    parser.add_argument("--count", type=int, default=100)
    parser.add_argument("--seed", type=int, default=12345)
    opts = parser.parse_args()
    if opts.count < 1:
        parser.error("--count must be positive")
    pob = opts.pob.resolve()
    runtime = opts.runtime and opts.runtime.resolve()
    assets.verify_engine(pob, runtime)
    os.environ["POB_REPO"] = str(pob)
    if runtime:
        from poe1bench import arena_core
        os.environ["POE_LINUX_RUNTIME"] = str(runtime)
        os.environ["POE_LINUX_BOOTSTRAP"] = str(Path(arena_core.__file__).with_name("launch.lua"))
    rng = random.Random(opts.seed)
    matches = {"value": 0, "required": 0}
    mismatches, invalid, rows = [], 0, 0
    with tempfile.TemporaryDirectory(prefix="poe-attr-parity-") as temporary:
        root = Path(temporary)
        identity = assets.suite_identity(opts.track)
        stage = root / "host"
        assets.stage_host(stage, identity, opts.track, None, runtime)
        env = worker.game(stage, root / "room", opts.track, identity["version"], None,
                          identity["interface"], objective=worker.BEST_ELIGIBLE)
        if env.interface != "routes-v12-partial":
            raise RuntimeError("Expected routes-v12-partial")
        drafter = env.drafter
        while rows < opts.count and rows + invalid < 10 * opts.count:
            asc, goals, asc_goals, masteries, before = drafter.graph.random_plan(rng)
            state = drafter.plan({
                "ascendancy": asc, "goals": goals, "asc_goals": asc_goals,
                "before_jewels": before,
                "masteries": [{"site": site, "effect": effect}
                              for site, effect in masteries.items()],
                "supports": rng.sample(sorted(drafter.selectable), len(drafter.slots)),
            })
            if not state["ready"]:
                invalid += 1
                continue
            predicted = drafter.attributes(state)
            with tempfile.TemporaryDirectory(dir=root, prefix="candidate-") as candidate:
                verdict = drafter.evaluate(state, Path(candidate))
                if not verdict["native_call"]:
                    raise RuntimeError("Ready draft did not receive native measurement")
                actual = verdict["requirements"]
            rows += 1
            for attr in ("Str", "Dex", "Int"):
                for field in ("value", "required"):
                    measured = actual.get(attr, {}).get(field, 0 if field == "required" else None)
                    if predicted[attr][field] == measured:
                        matches[field] += 1
                    else:
                        mismatches.append({"row": rows, "attribute": attr, "field": field,
                                           "preview": predicted[attr][field], "native": measured})
            if rows % 10 == 0:
                print(json.dumps({"track": opts.track, "rows": rows, "mismatches": len(mismatches)}),
                      flush=True)
    print(json.dumps({"track": opts.track, "seed": opts.seed, "ready_builds": rows,
                      "skipped_unready": invalid, "expected_per_field": 3 * rows,
                      "matches": matches, "mismatches": mismatches}, sort_keys=True))
    return int(rows != opts.count or bool(mismatches))


if __name__ == "__main__":
    raise SystemExit(main())
