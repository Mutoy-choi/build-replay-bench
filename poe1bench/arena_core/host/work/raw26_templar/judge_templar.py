"""Native Holy Flame Totem hit DPS with payable deployment and per-user defense floors."""
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = next(p for p in HERE.parents if (p / "outputs/poe1-3.30-pilots/templar").exists())
BASE = ROOT / "outputs/poe1-3.30-pilots/templar"
RUNNER = BASE.parent / "engine/run_lua.py"
REPO = Path(os.environ.get("POB_REPO", ROOT / "work/pob-probe/PathOfBuilding"))
PIN = "a41fec6c20f822a658ae5df1273e8c69d5969bac"
REFERENCE = json.loads((BASE / "runs/human-common-rules.json").read_bytes())["measurement"]
REGISTERED_LEVEL = REFERENCE.get("templar_contract", {}).get("level", 92)
DEFENSE = ("LifeUnreserved", "EnergyShield", "FireResist", "ColdResist", "LightningResist",
           "ChaosResist", "SpellSuppressionChance", "EffectiveSpellSuppressionChance",
           "PhysicalMaximumHitTaken")
FLOORS = {k: REFERENCE["stats"][k] for k in DEFENSE}
EPS = 1e-7
WINDOW = 10
POOLS = ("ManaUnreserved", "LifeUnreserved", "EnergyShield")
REGEN = ("Mana", "Life", "EnergyShield")
RESOURCE_FIELDS = (*POOLS, "ManaCost", "LifeCost", "ESCost", "TotemPlacementTime", "TotemDuration",
                   *(pool + suffix for pool in REGEN for suffix in ("RegenRecovery", "Degen")))


def finite(state, field):
    value = state.get(field)
    return type(value) in (int, float) and math.isfinite(value)


def state_at(states, count):
    return states[count] if count < len(states) and isinstance(states[count], dict) else {}


def rotation(native, target, *, g1=False):
    states = native["states"]
    opening = state_at(states, 0)
    amounts = [opening.get(k) if finite(opening, k) else None for k in POOLS]
    actions = []
    expires = []
    clock = 0.0
    minimum = list(amounts)
    cap_time = None

    def summary(reason=None):
        return {"pass": reason is None, "reason": reason, "window_seconds": WINDOW,
                "target": target, "ramp_seconds": cap_time, "elapsed_seconds": clock,
                "placements": len(actions), "actions": actions, "pool_order": list(POOLS),
                "initial": [opening.get(k) if finite(opening, k) else None for k in POOLS],
                "minimum": minimum, "terminal": amounts}

    def advance(dt, state, count):
        nonlocal clock
        for i, name in enumerate(REGEN):
            # Before the first placement PoB assumes that a totem already exists
            # for binary conditional modifiers. Credit no positive regen then.
            degen = state.get(name + "Degen", 0)
            rate = state.get(name + "RegenRecovery", 0) if count else 0
            # PoB's RegenRecovery is already net of Degen. Keep the archived
            # double subtraction only for the frozen legacy referee.
            if not count or not g1:
                rate -= degen
            amounts[i] = min(state[POOLS[i]], amounts[i] + dt * rate)
            minimum[i] = min(minimum[i], amounts[i])
        clock += dt
        return amounts[1] > 0 and amounts[0] >= -EPS and amounts[2] >= -EPS

    for _ in range(512):
        count = len(expires)
        if count == target and cap_time is None:
            cap_time = clock
        s = state_at(states, count) if g1 else states[count]
        if g1 and (missing := [f for f in RESOURCE_FIELDS if not finite(s, f)]):
            reason = f"missing_native_resource_state:{count}:{','.join(missing)}"
            return {**summary(reason), "unresolved": True}
        placement = s.get("TotemPlacementTime", 0)
        duration = s.get("TotemDuration", 0)
        if not math.isfinite(placement) or not math.isfinite(duration) or min(placement, duration) <= EPS:
            return summary("invalid_placement_time_or_totem_lifetime")
        if cap_time is not None:
            deadline = cap_time + WINDOW
            if min(expires) >= deadline - EPS:
                if not advance(deadline-clock, s, count):
                    return summary("resource_exhaustion_while_holding")
                return summary()
            start = min(expires) - placement
            if start < clock - EPS:
                return summary("cannot_replace_before_expiry")
            if not advance(max(0, start-clock), s, count):
                return summary("resource_exhaustion_before_replacement")
        mana, life, es = (s.get(k, 0) for k in ("ManaCost", "LifeCost", "ESCost"))
        def payable():
            return (life < amounts[1]-EPS and es <= amounts[2]+EPS
                    and mana <= amounts[0] + (max(0, amounts[2]-es) if native["eb"] else 0) + EPS)
        if not payable():
            def blocked(reason):
                result = summary(reason)
                if g1:
                    shield_mana = max(0, amounts[2] - es) if native["eb"] else 0
                    result["blocked_payment"] = {
                        "time": clock, "active_totems": count,
                        "available": dict(zip(REGEN, amounts, strict=True)),
                        "cost": dict(zip(REGEN, (mana, life, es), strict=True)),
                        "mana_payment_capacity_from_es": shield_mana,
                        "mana_shortfall": max(0, mana - amounts[0] - shield_mana),
                    }
                return result

            if cap_time is not None or not count:
                return blocked("cannot_pay_placement")
            # Wait for resources during the ramp only. A bounded bisection handles EB's shared pool.
            initial = amounts.copy()
            start_clock = clock
            initial_minimum = minimum.copy()
            available = min(WINDOW-clock, min(expires)-placement-clock)
            if available <= EPS:
                return blocked("insufficient_time_to_fund_ramp")
            def probe(dt):
                nonlocal clock
                amounts[:] = initial
                minimum[:] = initial_minimum
                clock = start_clock
                return advance(dt, s, count) and payable()
            if not probe(available):
                return blocked("cannot_fund_ramp_before_expiry")
            low, high = 0, available
            for _ in range(38):
                mid = (low + high) / 2
                if probe(mid):
                    high = mid
                else:
                    low = mid
            probe(high)
        before = amounts.copy()
        amounts[2] -= es
        from_shield = min(mana, amounts[2]) if native["eb"] else 0
        amounts[2] -= from_shield
        amounts[0] -= mana - from_shield
        amounts[1] -= life
        minimum[:] = [min(a, b) for a, b in zip(minimum, amounts)]
        actions.append({"start": clock, "before_count": count, "mana_cost": mana,
                        "life_cost": life, "es_cost": es, "mana_cost_paid_by_es": from_shield,
                        "pools_before": before, "pools_after": list(amounts)})
        if not advance(placement, s, count):
            return summary("resource_exhaustion_during_placement")
        if expires and min(expires) < clock - EPS:
            return summary("totem_expired_during_placement")
        expires = [end for end in expires if end > clock + EPS]
        expires += [clock+duration] * native["batch"]
        expires = sorted(expires)[-native["limit"]:]
        if len(expires) > target:
            return summary("batch_would_exceed_target")
        if cap_time is None and clock > WINDOW + EPS:
            return summary("ramp_exceeds_ten_seconds")
    return summary("schedule_iteration_bound")


def grade(native, *, g1=False):
    failures = []
    unresolved = []
    if native["commit"] != PIN:
        raise ValueError("unexpected PoB commit")
    ok_scenario = (native["base_class"] == "Templar" and native["level"] == (REGISTERED_LEVEL if g1 else 92)
                   and native["skill"] == "HolyFlameTotem" and native["part"] == 1
                   and native["boss"] == "Pinnacle" and native["enemy_level"] == 83
                   and native["tree_version"] == "3_30")
    if not ok_scenario or not native.get("actor"):
        failures.append("wrong_scenario_or_damage_actor")
    if native["level_req"] > native["level"]:
        failures.append("unmet_level_requirement")
    if native["disabled_supports"]:
        failures.extend("inactive_support_" + g for g in native["disabled_supports"])
    opening = state_at(native["states"], 0) if g1 else native["states"][0]
    for stat in ("Str", "Dex", "Int"):
        requirement = "Req" + stat
        if g1 and (not finite(opening, stat) or requirement in opening and not finite(opening, requirement)):
            unresolved.append("missing_native_attribute_" + stat)
        elif opening[stat] < opening.get(requirement, 0):
            failures.append("attribute_" + stat)
    invariant_failures = len(failures)
    attempts = []
    for count in range(1, native["limit"]+1):
        st = state_at(native["states"], count) if g1 else native["states"][count]
        defense = {k: st[k] for k in DEFENSE if not g1 or finite(st, k)}
        below = [k for k in defense if defense[k]+EPS < FLOORS[k]]
        rot = rotation(native, count, g1=g1)
        dps = count * st["TotalDPS"] if not g1 or finite(st, "TotalDPS") else None
        attempt = {"count": count, "dps": dps, "defense": defense, "below": below, "rotation": rot}
        if g1:
            missing = [f"missing_native_defense:{count}:{k}" for k in FLOORS if k not in defense]
            if dps is None:
                missing.append(f"missing_native_dps:{count}")
            if rot.get("unresolved"):
                missing.append(rot["reason"])
            if missing:
                attempt["unresolved"] = missing
        attempts.append(attempt)
    feasible = [a for a in attempts if not a["below"] and not a.get("unresolved")
                and a["rotation"]["pass"] and a["dps"] > 0]
    if not attempts:
        raise ValueError("no summonable totem")
    best = max(feasible or attempts, key=lambda a: -math.inf if a["dps"] is None else a["dps"])
    if g1:
        # An incomplete mode only prevents scoring if it has no known
        # disqualifier and its unknowns could affect the optimum.
        contenders = [a for a in attempts if a.get("unresolved") and not a["below"]
                      and (a["rotation"]["pass"] or a["rotation"].get("unresolved"))
                      and (a["dps"] is None or a["dps"] > (best["dps"] if feasible else 0))]
        if contenders:
            unresolved.extend(reason for a in contenders for reason in a["unresolved"])
        if unresolved and not failures and not feasible and not contenders:
            # Known count-specific failures already prove ineligibility.
            unresolved.clear()
    failures.extend("defense_" + x for x in best["below"])
    if not best["rotation"]["pass"] and not best["rotation"].get("unresolved"):
        failures.append(best["rotation"]["reason"])
    if best["dps"] is not None and best["dps"] <= 0:
        failures.append("zero_hit_dps")
    # Count-specific failures on a diagnostic fallback do not disqualify a
    # different, unresolved mode. An invariant failure still disqualifies.
    if g1 and contenders and not feasible:
        failures = failures[:invariant_failures]
    status = "fail" if failures else "inconclusive" if unresolved else "pass"
    return {"status": status, "score": best["dps"] if status == "pass" else 0,
            "raw_dps": best["dps"], "defense": best["defense"], "floors": FLOORS,
            "mana": best["rotation"], "failures": failures, "active_totems": best["count"],
            "per_totem_hit_dps": None if best["dps"] is None else best["dps"]/best["count"], "limit": native["limit"],
            "support_names": native["supports"], "supports": native["physical_supports"], "points": native["points"],
            "allocated": native["allocated"], "masteries": native["masteries"],
            "jewels": native["jewels"], "equipment":native["equipment"], "sockets":native["socket_gems"],
            "ascendancy": native["ascendancy"], "native_states": native["states"],
            "tested_counts": [{k:v for k,v in a.items() if k not in {"defense","rotation"}} |
                              {"rotation_pass":a["rotation"]["pass"],"reason":a["rotation"]["reason"]}
                              for a in attempts], **({"unresolved": unresolved} if unresolved else {})}


def evaluate(xml_path):
    with tempfile.TemporaryDirectory() as name:
        tmp = Path(name)
        source = Path(xml_path).read_bytes()
        (tmp/"build.xml").write_bytes(source)
        proc = subprocess.run([sys.executable, str(RUNNER), str(HERE/"native_templar.lua"),
                               "--repo", str(REPO), "--output-dir", str(tmp)],
                              capture_output=True, timeout=90)
        if proc.returncode:
            raise RuntimeError(proc.stderr.decode("utf-8", "replace")[-1500:])
        result = grade(json.loads((tmp/"native.json").read_bytes()),
                       g1=os.environ.get("POE_ARENA_RULESET") == "g1")
        result["xml_sha256"] = hashlib.sha256(source).hexdigest()
        return result
