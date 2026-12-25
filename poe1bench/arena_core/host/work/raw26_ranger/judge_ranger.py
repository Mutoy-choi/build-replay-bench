"""Fixed 3.30 normal Ice Shot, paid by the actual finite mana flask."""
from decimal import Decimal
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

HERE = Path(__file__).resolve().parent
def locate_workspace():
    for parent in HERE.parents:
        if (parent/"outputs/poe1-3.30-pilots/ranger").exists():
            return parent
    raise RuntimeError("Set up the 3.30 benchmark workspace or use the packaged runner.")

ROOT = locate_workspace()
BASE = ROOT/"outputs/poe1-3.30-pilots/ranger"
REPO = Path(os.environ.get("POB_REPO", ROOT/"work/pob-probe/PathOfBuilding"))
RUNNER = ROOT/"outputs/poe1-3.30-pilots/engine/run_lua.py"
COMMIT = "a41fec6c20f822a658ae5df1273e8c69d5969bac"
CASE = "ranger"
HISTORICAL = json.loads((BASE/"runs/human-common-rules.json").read_bytes())["measurement"]
DEFENSE = ("LifeUnreserved", "EnergyShield", "FireResist", "ColdResist", "LightningResist", "ChaosResist",
           "SpellSuppressionChance", "EffectiveSpellSuppressionChance", "PhysicalMaximumHitTaken")
FLOORS = {key: HISTORICAL["stats"][key] for key in DEFENSE}
SAVED_EQUIPMENT = HISTORICAL["equipment"]
TOL = 1.e-7
RESOURCE_FIELDS = ("Speed", "ManaUnreserved", "LifeUnreserved", "EnergyShield", "ManaCost", "LifeCost", "ESCost",
                   "ManaRegen", "ManaDegen", "LifeRegen", "LifeDegen", "EnergyShieldRegen", "EnergyShieldDegen",
                   "ManaPercentCost")
ATTRIBUTES = ("Str", "Dex", "Int")
UNSUPPORTED_COSTS = ("ManaPercentCost", "LifePercentCost", "SoulCost", "RageCost",
                     "ManaPercentPerSecondCost", "LifePercentPerSecondCost", "ESPercentPerSecondCost")


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def funding_inputs(raw):
    """Describe the missing and unsupported data before a g1 funding calculation."""
    stats = raw["stats"]
    missing = [name for name in RESOURCE_FIELDS if not finite(stats.get(name))]
    if missing:
        return "unmeasured_resource:" + ",".join(missing)
    for name in UNSUPPORTED_COSTS:
        if not finite(stats.get(name)):
            return "unmeasured_resource:" + name
        if stats[name] != 0:
            return "unsupported_resource:" + name
    nonnegative = set(RESOURCE_FIELDS) - {"ManaUnreserved", "LifeUnreserved"}
    if any(stats[name] < 0 for name in nonnegative):
        return "negative_resource_measurement"
    if not isinstance(raw.get("eb"), bool):
        return "unmeasured_eldritch_battery"
    return None


def flask_problem(flask):
    if not isinstance(flask, dict) or not isinstance(flask.get("enduring"), bool):
        return "unmeasured_mana_flask"
    if any(not finite(flask.get(name)) or flask[name] < 0 for name in ("rate", "duration", "charges", "per_use")):
        return "unmeasured_mana_flask"
    if any(flask[name] != int(flask[name]) for name in ("charges", "per_use")):
        return "invalid_mana_flask_charges"
    return None

def xml_bytes(obj):
    if isinstance(obj, (str, Path)): return Path(obj).read_bytes()
    if isinstance(obj, ET.ElementTree): obj=obj.getroot()
    if isinstance(obj, ET.Element): return ET.tostring(obj,encoding="utf-8",xml_declaration=True)
    if isinstance(obj, bytes): return obj
    raise TypeError("Expected an XML path, Element or XML bytes")

def measure(obj):
    text = xml_bytes(obj)
    target = _development_target(os.environ.get("POE_ARENA_RULESET") == "g1")
    # Never inherit the probe switch from the caller's environment.
    env = dict(os.environ, POE_RANGER_SELECTOR_PROBE="1" if target else "0")
    with tempfile.TemporaryDirectory(prefix="ice-shot-") as name:
        temp=Path(name)
        (temp/"build.xml").write_bytes(text)
        p=subprocess.run([sys.executable,str(RUNNER),str(HERE/"measure_ranger.lua"),"--repo",str(REPO),
                          "--output-dir",str(temp)],capture_output=True,timeout=75,env=env)
        if p.returncode:
            raise RuntimeError(p.stderr.decode("utf-8","replace")[-1100:])
        return json.loads((temp/"measurement.json").read_bytes())

# The synthetic Ranger fixture supplies this contract.
# The stock Lua field "part" normalizes an absent selector to 1 for both skills.
_DEVELOPMENT_MAINS = {
    "ice_shot_arrow": ("IceShot", 1, "Arrow"),
}


def _development_target(strict):
    contract = HISTORICAL.get("ranger_contract", {}) if strict else {}
    if "_development_main" not in contract:
        return None
    selection = contract["_development_main"]
    if not isinstance(selection, str) or selection not in _DEVELOPMENT_MAINS:
        raise ValueError("Unknown development Ranger main selection")
    return _DEVELOPMENT_MAINS[selection]


def _development_identity(target, r):
    skill, part, name = target
    native = r.get("native_selector")
    if not isinstance(native, dict) or not {"part", "name", "has_parts"} <= native.keys():
        raise ValueError("Missing native Ranger selector evidence")
    selected = (native["has_parts"] is (part is not None)
                and type(native["part"]) is type(part) and native["part"] == part
                and native["name"] == name and type(r.get("part")) is int
                and sum(bool(g["is_main"]) for g in r["socket_gems"]) == 1)
    return skill, selected


def validate_native(r, *, strict=False):
    fails=[]
    flags=r["direct_flags"]
    registered=HISTORICAL.get("ranger_contract",{}) if strict else {}
    skill, selected = "IceShot", True
    development = _development_target(strict)
    if development:
        skill, selected = _development_identity(development, r)
    level=registered.get("level",92)
    if not (r["class"]=="Ranger" and r["level"]==level and r["tree"]=="3_30" and r["boss"]=="Pinnacle"
            and r["enemy_level"]==83 and r["distance"]==40 and r["main_slot"]=="Body Armour"
            and selected and r["main_skill"]==skill and r["part"]==1
            and flags["attack"] and flags["projectile"] and flags["hit"]
            and not any(flags[f] for f in ("mine","trap","totem","minion","brand","triggered","disable"))):
        fails.append("main_skill_or_scenario")
    item_lines = lambda rows: {slot: value.splitlines() for slot, value in rows.items()}
    jewel_state = lambda rows: {slot: (j["id"], j["active"], j["raw"].splitlines()) for slot, j in rows.items()}
    if item_lines(r["items"]) != item_lines(SAVED_EQUIPMENT): fails.append("changed_fixed_equipment")
    if jewel_state(r["jewels"]) != jewel_state(HISTORICAL["jewels"]): fails.append("fixed_jewels_not_active_or_changed")
    if r["enabled_flasks"]: fails.append("flask_used_for_combat_stats")
    if any(v not in (0,False) for v in r["input"].values()) or r["input"].get("overrideInspirationCharges")!=0:
        fails.append("charge_override")
    if not all(0<=v<=cap for v,cap in zip(r["points"],HISTORICAL["points"],strict=True)):
        fails.append("point_budget")
    if r.get("max_level_req",0)>level: fails.append("level_requirement")
    for attr in ATTRIBUTES:
        value, requirement = (r["stats"].get(k, None if strict else 0) for k in (attr, "Req"+attr))
        if (not strict or (finite(value) and finite(requirement))) and value < requirement:
            fails.append("requires_"+attr)
    gems=r["socket_gems"]
    filled = [g for g in gems if g["name"]]  # An empty socket is legal and adds nothing.
    if len(gems)!=6 or len(r["supports"])!=len(filled)-1 or not all(g["applied"] for g in r["supports"]):
        fails.append("main_links_not_applied")
    if sum(g["is_main"] and g["id"]==skill and g["enabled"]
           and (not development or (g.get("game_id") == "Metadata/Items/Gems/SkillGem" + skill
                                    and g.get("variant_id") == skill))
           and g["level"]==registered.get("gem_level",19) and g["quality"]==registered.get("gem_quality",20)
           and ("gem_position" not in registered or g.get("pos")==registered["gem_position"]) for g in gems)!=1:
        fails.append("fixed_main_gem" if development else "fixed_ice_shot_gem")
    if not any(e["id"]=="SupportFasterAttacks" for e in r["extra_effects"]):
        fails.append("missing_imbued_faster_attacks")
    return fails

def simulate(raw,flasks, *, strict=False):
    st=raw["stats"]
    flask=raw.get("flask", {}) if strict else raw["flask"]
    if strict:
        problem = funding_inputs(raw) or (flask_problem(flask) if flasks else None)
        if problem:
            return {"paid":0,"planned":0,"error":problem}

    rate=st.get("Speed",0); mana_cost=st.get("ManaCost",0); life_cost=st.get("LifeCost",0); es_cost=st.get("ESCost",0)
    if not (0<rate<100 and all(math.isfinite(x) and x>=0 for x in (mana_cost,life_cost,es_cost))):
        return {"paid":0,"planned":0,"error":"resource_rate"}
    # No credit for kills, hits, leech, or ES recharge. Prove a funded rotation even on a miss.
    # In the EB case unreserved ES is spent before mana. Independent ES costs are deducted first.
    mana=st.get("ManaUnreserved",0); life=st.get("LifeUnreserved",0); es=st.get("EnergyShield",0)
    mana_max,life_max,es_max=mana,life,es
    mana_rate=st.get("ManaRegen",0)-st.get("ManaDegen",0)
    life_rate=st.get("LifeRegen",0)-st.get("LifeDegen",0)
    es_rate=st.get("EnergyShieldRegen",0)-st.get("EnergyShieldDegen",0)
    count=math.ceil(Decimal(str(rate))*10) if strict else math.ceil(10*rate-TOL)
    previous=0.; active_until=0.; uses=[]; trace=[]; charges=flask.get("charges",0)
    per=flask.get("per_use",0)
    for i in range(count):
        now=i/rate
        dt=now-previous
        active_dt=max(0,min(now,active_until)-previous)
        # The active segment precedes the inactive segment. Cap each individually.
        flask_rate = flask.get("rate",0) if strict else flask["rate"]
        mana=min(mana_max,mana+(mana_rate+flask_rate)*active_dt)
        if strict and mana_max >= 0:
            mana=max(0,mana)
        mana=min(mana_max,mana+mana_rate*(dt-active_dt))
        life=min(life_max,life+life_rate*dt)
        es=min(es_max,es+es_rate*dt)
        if strict:
            if mana_max >= 0:
                mana=max(0,mana)
            es=max(0,es)
        before={"mana":mana,"life":life,"es":es}
        paid=life-life_cost>0 and es+TOL>=es_cost
        if paid:
            es-=es_cost
            debit=min(es,mana_cost) if raw.get("eb") else 0
            paid=mana+TOL>=mana_cost-debit
            if paid:
                es-=debit;mana-=mana_cost-debit;life-=life_cost
                if strict and mana_max >= 0:
                    mana=max(0,mana)
                if strict:
                    es=max(0,es)
        trace.append({"n":i+1,"t":now,"before":before,"paid":paid})
        if not paid: break
        # Pre-activate when the spendable balance can drop below the next two costs.
        # Each use starts after an actual debit and only when the prior effect has ended.
        if (flasks and flask.get("enduring") and mana<mana_max and mana < 2*mana_cost+max(0,-mana_rate)/rate
                and now+TOL>=active_until and per>0 and charges>=per):
            charges-=per; uses.append(now); active_until=now+flask["duration"]
        previous=now
    return {"paid":sum(v["paid"] for v in trace),"planned":count,"uses":uses,"mana_cost":mana_cost,"life_cost":life_cost,
            "es_cost":es_cost,"charges_spent":(flask.get("charges",0) if strict else flask["charges"])-charges,"timeline":trace}

def evaluate(xml_path):
    strict = os.environ.get("POE_ARENA_RULESET") == "g1"
    r=measure(xml_path)
    st=r["stats"]
    defense={k:st.get(k) for k in DEFENSE}
    unresolved=[]
    if strict:
        missing = [k for k,v in defense.items() if not finite(v)]
        unresolved.extend("unmeasured_defense:" + k for k in missing)
        defense={k:v for k,v in defense.items() if k not in missing}
        unresolved.extend("unmeasured_attribute:" + k for attr in ATTRIBUTES for k in (attr,"Req"+attr)
                          if not finite(st.get(k)))
    elif any(v is None or not math.isfinite(v) for v in defense.values()):
        raise ValueError("Incomplete native defense measurement")
    failed=validate_native(r,strict=strict)
    failed.extend(k for k,v in defense.items() if v+TOL<FLOORS[k])
    damage=st.get("TotalDPS",None if strict else 0)
    if strict and not finite(damage):
        unresolved.append("unmeasured_direct_hit_damage")
        damage=None
    elif not math.isfinite(damage) or damage<=0:
        failed.append("no_direct_hit_damage")
    natural=simulate(r,False,strict=strict)
    # A flask can enter only after a successful debit, so it cannot rescue the opening attack.
    opening_unfunded = strict and natural["planned"] > 0 and natural["paid"] == 0
    enough_without_flask = natural["planned"] > 0 and natural["paid"] == natural["planned"]
    funded=natural if enough_without_flask or opening_unfunded else simulate(r,True,strict=strict)
    if funded["planned"]==0:
        unresolved.append(funded["error"] if strict else "unverified_rotation")
    if funded["paid"]<funded["planned"]:
        conditional=("ManaLeechRate","ManaOnHit") if strict else ("ManaLeechRate","ManaOnHit","EnergyShieldRegen")
        if funded["paid"]==0:
            failed.append("cannot_fund_opening_attack")
        elif any(finite(st.get(k)) and st[k]>0 for k in conditional):
            unresolved.append("additional_recovery_requires_contact_or_timing_evidence")
        else:
            failed.append("ten_second_resource_deficit")
    status="fail" if failed else "inconclusive" if unresolved else "pass"
    funding_unknown = ("error" in funded or any(reason in unresolved for reason in (
        "additional_recovery_requires_contact_or_timing_evidence","unmeasured_conditional_recovery"))
        if strict else bool(unresolved))
    mana={"passed":True if funded["planned"]>0 and funded["paid"]==funded["planned"] else None if funding_unknown else False,
          "paid":funded["paid"],"planned":funded["planned"],"initial":st.get("ManaUnreserved"),"cost":st.get("ManaCost",None if strict else 0),
          "flask_uses":len(funded.get("uses",[])),"charges_spent":funded.get("charges_spent",0),
          "without_flask_paid":natural["paid"],"window":funded}
    return {"status":status,"score":damage if status=="pass" else 0 if status=="fail" else None,"raw_dps":damage,
            "defense":defense,"mana":mana,"failures":failed,"unresolved":unresolved,
            "allocated":r["allocated"],"points":r["points"],"supports":r["supports"],"masteries":r["masteries"],
            "native":r,"character_xml_sha256":hashlib.sha256(xml_bytes(xml_path)).hexdigest()}
