import json
import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
ROOT = next(p for p in HERE.parents if (p / "outputs/poe1-3.30-pilots").exists())
PILOTS = ROOT / "outputs/poe1-3.30-pilots"
OUT = ROOT / "outputs/poe1-raw-defense"
REPO = Path(os.environ.get("POB_REPO", ROOT / "work/pob-probe/PathOfBuilding"))
sys.path.insert(0, str(PILOTS / "engine"))
import episode
episode.REPO = REPO
CASES = {"shadow": ("Shadow", "shadow_standard"), "ranger": ("Ranger", "ranger"), "templar": ("Templar", "templar")}
FIELDS = ["LifeUnreserved","EnergyShield","FireResist","ColdResist","LightningResist","ChaosResist",
          "SpellSuppressionChance","EffectiveSpellSuppressionChance","PhysicalMaximumHitTaken"]

def save(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")

def load(path):
    return json.loads(path.read_bytes())

def fixture(case):
    cls, key = CASES[case]
    return episode.standardize((PILOTS/key/"scenario.xml").read_bytes(), cls)
