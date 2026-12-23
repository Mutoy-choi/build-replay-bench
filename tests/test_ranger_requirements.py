NO_STRENGTH = ["Chance to Poison", "Withering Touch", "Overcharge", "Added Chaos Damage", "Elemental Proliferation"]


def test_absent_strength_requirement_is_measured_as_zero(room):
    call = room("ranger")
    draft = call("plan_build", ascendancy="Deadeye", supports=NO_STRENGTH)
    verdict = call("evaluate_build", draft_id=draft["draft_id"])
    assert not [error for error in verdict["errors"] if error.startswith("unmeasured")]
    assert verdict["requirements"]["Str"]["required"] == 0
