"""Score a 3.30 Holy Flame Totem submission at the declared defensive floors."""
import importlib.util
import math
from pathlib import Path


HERE = Path(__file__).resolve().parent
NATIVE_GRADER = HERE.parent / "raw26_templar" / "judge_templar.py"


class ActiveFloors(dict):
    """An unspecified field is still measured and has no pass/fail threshold."""

    def __missing__(self, _):
        return -math.inf


def evaluate(xml_path, floors):
    # The pinned grader reads its competition floors from a module variable.
    # A separate module instance per call also keeps concurrent arenas independent.
    spec = importlib.util.spec_from_file_location("pob_templar_declared_floors", NATIVE_GRADER)
    grader = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(grader)
    unexpected = set(floors) - set(grader.DEFENSE)
    if unexpected or not all(isinstance(x, (float, int)) and math.isfinite(x) for x in floors.values()):
        raise ValueError(f"Invalid Templar defensive floors: {floors!r}")
    grader.FLOORS = ActiveFloors(floors)
    result = grader.evaluate(xml_path)
    result["floors"] = dict(floors)
    return result
