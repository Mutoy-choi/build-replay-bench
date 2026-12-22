"""Evaluate the frozen Spark miner against an explicit set of defense minima."""
import importlib.util
import math
from pathlib import Path


HERE = Path(__file__).resolve().parent
ROOT = next(p for p in HERE.parents if (p / "work/raw26_shadow/judge_shadow.py").is_file())
SOURCE = ROOT / "work/raw26_shadow/judge_shadow.py"


def evaluate(xml_path, floors, details=False):
    """Use one native PoB process. Each call has its own immutable grading context."""
    spec = importlib.util.spec_from_file_location("frozen_shadow_measurement", SOURCE)
    native = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(native)
    if set(floors) - set(native.FIELDS):
        raise ValueError("Unknown defense field in the threshold specification")
    if any(type(x) not in (float, int) or not math.isfinite(x) for x in floors.values()):
        raise ValueError("Defense minima must be finite numbers")
    limits = {field: floors.get(field, -math.inf) for field in native.FIELDS}
    result = native.evaluate(xml_path, details=details, floors=limits)
    result["floors"] = dict(floors)
    return result
