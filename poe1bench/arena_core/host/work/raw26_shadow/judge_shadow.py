"""Native Spark of the Nova mine hit DPS and ten-second resource judge."""
import collections
from fractions import Fraction
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = next(p for p in HERE.parents if (p / "outputs/poe1-3.30-pilots").is_dir())
SOURCE = ROOT / "outputs/poe1-3.30-pilots/shadow_standard"
FIELDS = ("LifeUnreserved", "EnergyShield", "FireResist", "ColdResist", "LightningResist",
          "ChaosResist", "SpellSuppressionChance", "EffectiveSpellSuppressionChance", "PhysicalMaximumHitTaken")
REPO = Path(os.environ.get("POB_REPO", ROOT / "work/pob-probe/PathOfBuilding"))
PIN = "a41fec6c20f822a658ae5df1273e8c69d5969bac"
LUA = ROOT / "outputs/poe1-3.30-pilots/engine/run_lua.py"
spec = importlib.util.spec_from_file_location("mine_resources", ROOT / "outputs/poe1-playability/resources.py")
resources = importlib.util.module_from_spec(spec)
spec.loader.exec_module(resources)


def native(xml_path):
    with tempfile.TemporaryDirectory(prefix="pob_raw_shadow_") as tmp:
        path = Path(tmp)
        (path / "scenario.xml").write_bytes(Path(xml_path).read_bytes())
        p = subprocess.run([sys.executable, str(LUA), str(HERE / "shadow.lua"), "--repo", str(REPO),
                            "--output-dir", str(path)], capture_output=True, timeout=120)
        if p.returncode:
            raise RuntimeError(p.stderr.decode("utf-8", "replace")[-1700:])
        if json.loads((path / "shadow_timing.json").read_bytes())["source_commit"] != PIN:
            raise RuntimeError("wrong PoB source commit")
        return json.loads((path / "native.json").read_bytes())


def evaluate(xml_path, details=False, *, floors=None):
    rules = json.loads((SOURCE / "runs/human-common-rules.json").read_bytes())["measurement"]
    limits = {field: rules["stats"][field] for field in FIELDS} if floors is None else floors
    return grade(native(xml_path), rules, limits, details,
                 g1=os.environ.get("POE_ARENA_RULESET") == "g1",
                 life_rules=os.environ.get("POE_ARENA_SHADOW_LIFE") == "1",
                 structured_failures=os.environ.get("POE_ARENA_STRUCTURED_SHADOW_FAILURES") == "1")


def life_payment(raw, mana, trace=False):
    """Certify stationary life-only mine costs in the no-hit, zero-charge opening."""
    def hold(reason, **evidence):
        return {"status": "inconclusive", "issues": [reason], **evidence}

    profile = raw.get("life_profile")
    if not isinstance(profile, dict) or profile.get("version") != 1:
        return hold("missing_native_life_profile")
    if profile.get("unsupported"):
        return hold(profile["unsupported"])
    if mana["status"] != "pass" or mana.get("flask_uses") != 0:
        return hold("life_requires_funded_mana_schedule_without_flasks")
    try:
        maximum = resources.integer(raw["stats"], "MineMaximumThrowCount")
        expected = {(state, buff, n) for state in ("ordinary", "full", "low")
                    for buff in (False, True) for n in range(maximum + 1)}
        seen = set()
        funding = set()
        for row in profile["rows"]:
            state, buff = row["state"], row["buff"]
            count = resources.integer(row, "mines")
            key = (state, buff, count)
            if (key not in expected or key in seen or type(buff) is not bool
                    or resources.integer(row, "actual_mines") != count
                    or row["actual_full"] is not (state == "full")
                    or row["actual_low"] is not (state == "low")
                    or row["actual_buff"] is not buff):
                return hold("unconfirmed_native_life_state")
            seen.add(key)
            if row["unsupported"]:
                return hold("unsupported_native_life_mechanic",
                            native_mechanics=row["unsupported"], state=list(key))
            capacity, unreserved, cost, rate, recovery, flat_recovery = (
                Fraction(str(resources.number(row, field))) for field in
                ("capacity", "unreserved", "cost", "rate", "recovery", "flat_recovery")
            )
            # PoB's forced LowLife config clips LifeRecoverable for hit estimates.
            # Native unsupported markers exclude an actual recovery ceiling.
            if ((state != "low" and capacity != unreserved) or not 0 < capacity <= unreserved
                    or cost <= 0 or not 0 < rate < 100
                    or recovery < 0 or abs(recovery - flat_recovery) > Fraction("0.00000001")):
                return hold("uncertified_native_life_funding")
            funding.add((unreserved, cost, rate, recovery))
        if seen != expected or len(funding) != 1:
            return hold("incomplete_or_variable_native_life_profile")
        capacity, cost, rate, recovery = funding.pop()
        if (Fraction(str(raw["action_rate"])) != rate
                or Fraction(str(raw["stats"]["LifeUnreserved"])) != capacity
                or Fraction(str(raw["stats"]["LifeCost"])) != cost
                or maximum != mana["held_live_mines"]):
            return hold("life_profile_mismatch_with_scored_build")
    except (KeyError, TypeError, ValueError, OverflowError):
        return hold("invalid_native_life_evidence")

    life = capacity
    planned = mana["actions_planned"]
    events = []
    failure = None
    for index in range(planned):
        if index:
            life = min(capacity, life + recovery / rate)
        event = {"sequence": index + 1, "time": float(index / rate),
                 "life_before": float(life), "cost": float(cost)}
        # A life payment must leave positive life, including at the exact boundary.
        if life <= cost:
            failure = {**event, "shortfall_to_cost": float(cost - life)}
            break
        life -= cost
        if trace:
            events.append({**event, "life_after": float(life)})
    result = {"status": "fail" if failure else "pass",
              "issues": ["unpayable_action"] if failure else [],
              "actions_planned": planned, "actions_paid": failure["sequence"] - 1 if failure else planned,
              "starting_life": float(capacity), "life_cost": float(cost), "life_regen_per_second": float(recovery),
              "first_unpayable": failure, "measured_states": len(seen)}
    if trace:
        result.update(events=events, native_states=profile["rows"])
    return result


def grade(raw, rules, floors, details=False, *, g1=False, life_rules=False, structured_failures=False):
    stats = raw["stats"]
    unknown = []
    if g1:
        defense = {key: stats[key] for key in FIELDS
                   if type(stats.get(key)) in (int, float) and math.isfinite(stats[key])}
        unknown.extend("missing_defense:" + key for key in FIELDS if key not in defense and math.isfinite(floors[key]))
    else:
        defense = {key: stats.get(key, 0) for key in FIELDS}
    hard = [key for key, value in defense.items() if value + 1e-8 < floors[key]]
    if g1:
        score_state = raw.get("score_state")
        # The reader omits this state when the selected active skill is known invalid.
        if not isinstance(score_state, dict) or any(
            type(score_state.get(field)) is not int or score_state[field] < 0
            for field in ("active_mines", "active_flasks")
        ):
            unknown.append("missing_score_state")
        elif score_state["active_mines"] or score_state["active_flasks"]:
            hard.append("score_state_requires_no_mines_or_flasks")
    if (raw["class"], raw["level"], raw["boss"], raw["enemy_level"]) != ("Shadow", 92, "Pinnacle", 83):
        hard.append("scenario")
    if raw["points"][0] > rules["points"][0] or raw["points"][1] > 8 or raw["points"][2] != 0:
        hard.append("point_budget")
    if {k:v.splitlines() for k,v in raw["equipment"].items()} != {k:v.splitlines() for k,v in rules["equipment"].items()}:
        hard.append("equipment")
    # dkjson emits [] for the empty socket map. Keep the native readback intact.
    if raw["jewels"] == []:
        raw = {**raw, "jewels": {}}
    jewels = {k: v["raw"].splitlines() for k, v in raw["jewels"].items()}
    if jewels != {k: v["raw"].splitlines() for k,v in rules["jewels"].items()}:
        hard.append("fixed_socket_jewels")
    for key in ("Str", "Dex", "Int"):
        if stats.get(key, 0) < stats.get("Req" + key, 0):
            hard.append(key + "_requirement")
    if raw["max_level_req"] > raw["level"]:
        hard.append("level_requirement")
    if raw["skill"] != "SparkAltX" or not raw["is_mine"] or raw.get("skill_part") != 1 or raw["skill_disabled"]:
        hard.append("skill_role")
    supports = raw.get("supports", [])
    if any(not s["applied"] for s in supports):
        hard.append("support_does_not_apply")
    if "High-Impact Mine" not in [s["name"] for s in supports if s["applied"]]:
        hard.append("high_impact_mine_required")
    gems = [g["name"] for g in raw["sockets"]]
    if len(gems) != len(set(gems)):
        hard.append("duplicate_link")
    socket_line = re.search(r"^Sockets: (.+)$", rules["equipment"]["Body Armour"], re.M)[1].strip()
    socket_colors = collections.Counter(socket_line.split("-"))
    # 3.30 grants quality for a matching colour. All colours can occupy these sockets.
    if len(gems) > sum(socket_colors.values()):
        hard.append("linked_socket_capacity")
    mana = {"status": "inconclusive", "issues": ["no_native_mine_resource_rows"]}
    if raw.get("flask"):
        try:
            mana = resources.schedule(raw, 10, 1, True, trace=details or structured_failures)
        except (KeyError, ValueError) as exc:
            mana = {"status": "inconclusive", "issues": [str(exc)]}
        if raw.get("eldritch_battery") or stats.get("ESCost", 0):
            mana = {"status":"inconclusive", "issues":["candidate_uses_energy_shield_to_pay_for_skills"],
                    "mana_only_diagnostic":mana}
        if g1 and raw.get("maximum_throw_source"):
            mana["maximum_throw_source"] = raw["maximum_throw_source"]
        if structured_failures and mana["status"] == "fail":
            events = mana.get("events", [])
            if events and events[-1]["event"] == "action_failed":
                mana["blocked_throw"] = {key: events[-1][key] for key in (
                    "time", "sequence", "mana_before", "cost", "reasons",
                )}
        if not details:
            mana.pop("events", None)
    if mana["status"] == "fail":
        hard.extend(["mana:" + reason for reason in mana["issues"]])
    elif mana["status"] == "inconclusive":
        unknown.extend(["mana:" + reason for reason in mana["issues"]])
    life = None
    if g1 and life_rules and (stats.get("LifeCost", 0) or "life_profile" in raw):
        life = life_payment(raw, mana, trace=details)
        if life["status"] == "fail":
            hard.extend("life:" + reason for reason in life["issues"])
        elif life["status"] == "inconclusive":
            unknown.extend("life:" + reason for reason in life["issues"])
    elif stats.get("LifeCost", 0):
        if g1 and "LifeUnreserved" not in defense:
            unknown.append("unmeasured_life_cost_capacity")
        elif stats["LifeCost"] >= stats["LifeUnreserved"]:
            hard.append("first_life_cost")
        elif (stats["LifeCost"] * (mana.get("actions_planned") or 0) +
              10 * max(0,stats.get("LifeDegen",0) - stats.get("LifeRegen",0))) >= stats["LifeUnreserved"]:
            unknown.append("ten_second_life_cost")
    dps = stats.get("TotalDPS", None if g1 else 0)
    if g1 and (type(dps) not in (int, float) or not math.isfinite(dps)):
        dps = None
        unknown.append("missing_hit_dps")
    elif not math.isfinite(dps) or dps <= 0:
        hard.append("positive_hit_dps")
    status = "fail" if hard else "inconclusive" if unknown else "pass"
    result = {"status":status, "score":dps if status=="pass" else 0, "raw_dps":dps,
              "failures":hard if structured_failures else hard+unknown, "defense":defense, "mana":mana, "points":raw["points"],
              "allocated":raw["allocated"], "ascendancy":raw.get("asc"), "supports":supports,
              "masteries":raw["masteries"], "equipment":raw["equipment"], "jewels":raw["jewels"], "sockets":raw["sockets"],
              "attributes":{k:{"value":stats.get(k,0), "required":stats.get("Req"+k,0)} for k in ("Str","Dex","Int")},
              "active_jewels":sorted(int(k) for k,v in raw["jewels"].items() if v["active"])}
    if structured_failures and unknown:
        result["unresolved"] = unknown
    if life is not None:
        result["life"] = life
    if g1 and details:
        result["score_state"] = raw.get("score_state")
    if details:
        result.update(floors=floors, sockets=raw["sockets"], flask=raw.get("flask"), auras=raw.get("aura_conditions"),
                      source_commit=PIN, mine_states=raw.get("native_mines"), no_flask=raw.get("native_no_flask"))
    return result
