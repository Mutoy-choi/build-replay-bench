"""Same pinned native Ice Shot and ten-second resource judge, with explicit trial floors."""
import importlib.util
import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = next(p for p in HERE.parents if (p/"work/raw26_ranger/judge_ranger.py").exists())
spec = importlib.util.spec_from_file_location("frozen_ice_shot_grader", ROOT/"work/raw26_ranger/judge_ranger.py")
frozen = importlib.util.module_from_spec(spec)
spec.loader.exec_module(frozen)

FLOORS = {"LifeUnreserved":3000, "EnergyShield":0, "FireResist":75, "ColdResist":75, "LightningResist":75,
          "ChaosResist":-45, "SpellSuppressionChance":80, "EffectiveSpellSuppressionChance":80, "PhysicalMaximumHitTaken":3000}

def evaluate(xml_path, floors=FLOORS):
    if set(floors)!=set(frozen.DEFENSE) or any(not math.isfinite(v) for v in floors.values()):
        raise ValueError("Expected one finite floor for every Ranger defense field")
    result=frozen.evaluate(xml_path)
    failures=[reason for reason in result["failures"] if reason not in frozen.DEFENSE]
    failures.extend(k for k,v in result["defense"].items() if v+frozen.TOL<floors[k])
    status="fail" if failures else "inconclusive" if result["unresolved"] else "pass"
    result.update(floors=dict(floors),failures=failures,status=status,score=result["raw_dps"] if status=="pass" else None)
    return result
