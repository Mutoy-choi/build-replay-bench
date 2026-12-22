"""Compare sealed constraint evidence for candidates in the same fixed task."""

import json
from math import isfinite


ATTRIBUTES = ("Str", "Dex", "Int")
DEFENSE_TOLERANCE = {"ranger": 1e-7, "templar": 1e-7, "shadow": 1e-8}
RESOURCE_DEFICITS = ("opening_mana_shortfall", "unpaid_actions", "held_mana_capacity_shortfall")
RESOURCE_HARD_AXES = {
    "cannot_fund_opening_attack": "opening_mana_shortfall",
    "cannot_pay_placement": "opening_mana_shortfall",
    "ten_second_resource_deficit": "unpaid_actions",
    "mana:unpayable_action": "unpaid_actions",
    "mana:insufficient_capacity_for_held_mines": "held_mana_capacity_shortfall",
}


def _number(value):
    return value if type(value) is int or type(value) is float and isfinite(value) else None


def _count(value):
    return value if type(value) is int and value >= 0 else None


def _requirement(value, required, tolerance=0):
    value, required = _number(value), _number(required)
    if value is None or required is None:
        return {"value": value, "required": required, "deficit": None, "status": "unknown"}
    failed = value + tolerance < required if tolerance else value < required
    deficit = required - value if failed else 0
    return {"value": value, "required": required, "deficit": deficit,
            "status": "fail" if failed else "pass"}


def _state(status, reason=None, *, key=None, metrics=None, first_failure=None, **details):
    return {"status": status, "reason": reason, "comparison_key": key,
            "metrics": metrics if metrics is not None else {}, "first_failure": first_failure, **details}


def _payment_witness(time, *, sequence=None, count=None, available=None, cost=None, shortfall=None):
    return {"time": _number(time), "sequence": _count(sequence), "reference_count": _count(count),
            "available": available, "cost": cost, "mana_shortfall": _number(shortfall)}


def _ranger_failure(window, raw):
    blocked = next((action for action in window.get("timeline") or () if action.get("paid") is False), None)
    if blocked is None:
        return None
    fields = {"mana": "mana", "life": "life", "energy_shield": "es"}
    pools = blocked.get("before") or {}
    available = {key: _number(pools.get(field)) for key, field in fields.items()}
    cost = {key: _number(window.get(field + "_cost")) for key, field in fields.items()}
    shortfall = None
    eb = raw.get("eb")
    if (type(eb) is bool and None not in (*cost.values(), *available.values())
            and available["life"] > cost["life"] and available["energy_shield"] + 1e-7 >= cost["energy_shield"]):
        credit = min(available["energy_shield"] - cost["energy_shield"], cost["mana"]) if eb else 0
        shortfall = max(0, cost["mana"] - available["mana"] - credit)
    return _payment_witness(blocked.get("t"), sequence=blocked.get("n"),
                            available=available, cost=cost, shortfall=shortfall)


def _ranger_resource(native):
    mana = native.get("mana") or {}
    window = mana.get("window") or {}
    raw = native.get("native") or {}
    paid, planned = _count(mana.get("paid")), _count(mana.get("planned"))
    details = {"paid_attacks": paid, "planned_attacks": planned,
               "mana_unreserved": _number(mana.get("initial")), "mana_cost": _number(mana.get("cost")),
               "first_failure": _ranger_failure(window, raw)}
    passed = mana.get("passed")
    if type(passed) is not bool or window.get("error"):
        return _state("inconclusive" if "passed" in mana else "unknown",
                      window.get("error") or "ranger_funding_unverified", **details)
    status = "pass" if passed else "fail"
    if paid is None or not planned or paid > planned or passed != (paid == planned):
        return _state(status, "ranger_action_counts_unverified", **details)
    if raw.get("eb") is not False or any(_number(window.get(k)) != 0 for k in ("life_cost", "es_cost")):
        return _state(status, "ranger_mana_only_payment_unverified", **details)
    actions = window.get("timeline") or ()
    first = actions[0] if actions else {}
    pools = first.get("before") or {}
    available, life, es = (_number(pools.get(pool)) for pool in ("mana", "life", "es"))
    cost = _number(window.get("mana_cost"))
    if (first.get("n") != 1 or first.get("t") != 0 or first.get("paid") is not (paid > 0)
            or available is None or cost is None or cost < 0
            or life is None or life <= 0 or es is None or es < 0
            or available != details["mana_unreserved"] or cost != details["mana_cost"]):
        return _state(status, "ranger_opening_payment_unverified", **details)
    if first["paid"] != (available + 1e-7 >= cost):
        return _state(status, "ranger_opening_payment_unverified", **details)
    metrics = {"opening_available_mana": available, "opening_mana_cost": cost,
               "opening_mana_shortfall": 0 if first["paid"] else cost - available}
    if not paid:
        return _state(status, key={"method": "ranger_opening_attack"}, metrics=metrics, **details)
    rate = _number((raw.get("stats") or {}).get("Speed"))
    if rate is None or rate <= 0:
        return _state(status, "ranger_cadence_unverified", metrics=metrics, **details)
    metrics["unpaid_actions"] = planned - paid
    key = {"method": "ranger_ten_second_attack_schedule", "rate": rate, "planned": planned}
    return _state(status, key=key, metrics=metrics, **details)


def _totem_attempts(native):
    attempts = []
    for row in native.get("tested_counts") or ():
        unsupported = list(row.get("unresolved") or ())
        reason = row.get("reason")
        if row.get("rotation_pass") is True:
            status = "pass"
        elif (row.get("rotation_pass") is False and isinstance(reason, str) and reason
              and reason not in unsupported and not reason.startswith("missing_native_resource_state:")):
            status = "fail"
        else:
            status = "inconclusive"
        attempts.append({"count": _count(row.get("count")), "status": status, "reason": reason,
                         "defense_below": list(row.get("below") or ()), "unresolved": unsupported})
    limit = _count(native.get("limit"))
    complete = bool(limit and len(attempts) == limit and
                    {row["count"] for row in attempts} == set(range(1, limit + 1)))
    return attempts, complete


def _templar_resource(native):
    attempts, complete = _totem_attempts(native)
    statuses = {row["status"] for row in attempts}
    status = ("pass" if "pass" in statuses else "fail" if complete and statuses == {"fail"}
              else "inconclusive" if attempts else "unknown")
    mana = native.get("mana") or {}
    opening = (native.get("native_states") or [{}])[0] or {}
    blocked = mana.get("blocked_payment") or {}
    available = blocked.get("available") or {}
    cost = blocked.get("cost") or {}
    witness = None
    if blocked:
        fields = {"mana": "Mana", "life": "Life", "energy_shield": "EnergyShield"}
        witness = _payment_witness(
            blocked.get("time"), count=mana.get("target"), shortfall=blocked.get("mana_shortfall"),
            available={key: _number(available.get(field)) for key, field in fields.items()},
            cost={key: _number(cost.get(field)) for key, field in fields.items()},
        )
    details = {"alternatives": attempts, "complete": complete, "paid_placements": _count(mana.get("placements")),
               "mana_unreserved": _number(opening.get("ManaUnreserved")), "mana_cost": _number(opening.get("ManaCost")),
               "first_failure": witness}
    if not complete or "inconclusive" in statuses:
        return _state(status, "totem_alternatives_unverified", **details)
    if (_count(mana.get("target")) not in {row["count"] for row in attempts}
            or _count(mana.get("target")) != _count(native.get("active_totems"))
            or _number(mana.get("window_seconds")) != 10):
        return _state(status, "totem_reference_mode_unverified", **details)
    if statuses == {"fail"} and all(row["reason"] == "cannot_pay_placement" for row in attempts):
        if (mana.get("reason") != "cannot_pay_placement" or mana.get("pass") is not False
                or _count(mana.get("placements")) != 0 or _number(blocked.get("time")) != 0
                or _count(blocked.get("active_totems")) != 0):
            return _state(status, "totem_opening_payment_unverified", **details)
        credit = _number(blocked.get("mana_payment_capacity_from_es"))
    elif statuses == {"pass"}:
        actions = mana.get("actions") or ()
        first = actions[0] if actions else {}
        available_pools = first.get("pools_before") or ()
        if (mana.get("pass") is not True or _number(first.get("start")) != 0
                or _count(first.get("before_count")) != 0 or len(available_pools) != 3):
            return _state(status, "totem_opening_payment_unverified", **details)
        available = dict(zip(("Mana", "Life", "EnergyShield"), available_pools, strict=True))
        cost = {"Mana": first.get("mana_cost"), "Life": first.get("life_cost"), "EnergyShield": first.get("es_cost")}
        credit = _number(first.get("mana_cost_paid_by_es"))
    else:
        return _state(status, "totem_alternatives_lack_common_opening_payment", **details)
    pool = _number(available.get("Mana"))
    price = _number(cost.get("Mana"))
    life, life_cost = _number(available.get("Life")), _number(cost.get("Life"))
    es, es_cost = _number(available.get("EnergyShield")), _number(cost.get("EnergyShield"))
    if (None in (pool, price, life, life_cost, es, es_cost) or price < 0 or life_cost < 0 or es_cost < 0
            or life_cost >= life - 1e-7 or es_cost > es + 1e-7 or credit != 0
            or pool != details["mana_unreserved"] or price != details["mana_cost"]
            or (status == "pass") != (price <= pool + 1e-7)):
        return _state(status, "totem_mana_only_opening_payment_unverified", **details)
    metrics = {"opening_available_mana": pool, "opening_mana_cost": price,
               "opening_mana_shortfall": price - pool if status == "fail" else 0}
    key = {"method": "templar_opening_placement", "counts": sorted(row["count"] for row in attempts)}
    return _state(status, key=key, metrics=metrics, **details)


def _shadow_resource(native, unknown):
    mana = native.get("mana") or {}
    status = mana.get("status") or "unknown"
    issues = mana.get("issues") or ()
    off = (mana.get("bounds") or {}).get("off") or {}
    held = _count(mana.get("held_live_mines"))
    paid, planned = _count(mana.get("actions_paid")), _count(mana.get("actions_planned"))
    details = {"held_mines": held, "paid_throws": paid, "planned_throws": planned,
               "mana_unreserved": _number(off.get("native_zero_mine_pool")),
               "failure_at": _number(mana.get("failure_at"))}
    blocked = mana.get("blocked_throw") or {}
    if blocked:
        before, cost = _number(blocked.get("mana_before")), _number(blocked.get("cost"))
        known_shortfall = "unpayable_action" in (blocked.get("reasons") or ()) and before is not None and cost is not None
        details["first_failure"] = _payment_witness(
            blocked.get("time"), sequence=blocked.get("sequence"), count=held,
            available={"mana": before}, cost={"mana": cost}, shortfall=max(0, cost - before) if known_shortfall else None,
        )
    elif details["failure_at"] is not None:
        # Historical judges kept the stop time without the failed debit values.
        details["first_failure"] = _payment_witness(details["failure_at"], count=held)
    life = native.get("life") or {}
    life_failure = life.get("status") == "fail" or "first_life_cost" in (native.get("failures") or ())
    life_unknown = (life.get("status") == "inconclusive" or
                    bool({"unmeasured_life_cost_capacity", "ten_second_life_cost"} & unknown))
    if life or life_failure or life_unknown:
        combined = ("fail" if status == "fail" or life_failure else "inconclusive" if life_unknown else status)
        return _state(combined, "shadow_additional_life_payment", **details)
    if status not in ("pass", "fail"):
        return _state(status, next(iter(issues), "shadow_funding_unverified"), **details)
    cadence_issue = "opening_cadence_not_guaranteed_across_live_states"
    if cadence_issue in issues:
        return _state(status, cadence_issue, **details)
    seconds = _number(mana.get("seconds"))
    rate = _number(mana.get("opening_actions_per_second"))
    charges = _count(mana.get("initial_flask_charges"))
    capacity, cost = _number(off.get("pool")), _number(off.get("cost"))
    if (not held or not planned or paid is None or paid > planned or (status == "pass") != (paid == planned)
            or seconds != 10 or rate is None or rate <= 0 or charges is None
            or capacity is None or cost is None or cost < 0):
        return _state(status, "shadow_mine_envelope_unverified", **details)
    key = {"method": "shadow_held_mine_schedule", "seconds": seconds, "held_mines": held,
           "rate": rate, "planned": planned, "starting_charges": charges}
    metrics = {"held_mana_capacity": capacity, "held_mana_capacity_shortfall": -capacity if capacity < -1e-8 else 0,
               "mana_cost_per_throw": cost, "unpaid_actions": planned - paid}
    return _state(status, key=key, metrics=metrics, **details)


def _reason_sets(track, grade, native):
    failed = set(native.get("failures") or ())
    unknown = set(native.get("unresolved") or ()) | set(grade.get("unresolved") or ())
    if track == "shadow":
        old_holds = {"missing_score_state", "unmeasured_life_cost_capacity", "ten_second_life_cost", "missing_hit_dps"}
        for pool in ("mana", "life"):
            evidence = native.get(pool) or {}
            if evidence.get("status") == "inconclusive":
                old_holds.update(f"{pool}:{issue}" for issue in evidence.get("issues") or ())
        unknown.update(code for code in failed if code in old_holds or code.startswith("missing_defense:"))
    if native.get("status") == "inconclusive":
        unknown.update(failed)
    if grade.get("status") == "inconclusive":
        unknown.update(grade.get("errors") or ())
    elif grade.get("status") == "fail":
        failed.update(grade.get("errors") or ())
    return failed - unknown, unknown


def _attributes(track, grade, native):
    if track == "ranger":
        stats = (native.get("native") or {}).get("stats") or {}
    elif track == "templar":
        stats = (native.get("native_states") or [{}])[0] or {}
    else:
        stats = {}
    raw = native.get("attributes") or {}
    recorded = grade.get("requirements") or {}
    result = {}
    for key in ATTRIBUTES:
        values = {"value": stats.get(key), "required": stats.get("Req" + key),
                  **(raw.get(key) or {}), **(recorded.get(key) or {})}
        result[key] = _requirement(values["value"], values["required"])
    return result


def candidate_constraints(track, grade, native, floors=None, *, diagnosed=None):
    """Summarize verified diagnostics for a measured candidate; keep missing values unknown."""
    tolerance = DEFENSE_TOLERANCE[track]
    floors = (native.get("floors") or {}) if floors is None else floors
    values = grade.get("defense") or native.get("defense") or {}
    defense = {key: _requirement(values.get(key), floor, tolerance) for key, floor in floors.items()}
    attributes = _attributes(track, grade, native)
    if diagnosed is None:
        failed, unknown = _reason_sets(track, grade, native)
    else:
        unknown = set(diagnosed.get("unresolved_reasons") or ())
        failed = set(diagnosed.get("hard_reasons") or ()) - unknown
    if track == "ranger":
        resource = _ranger_resource(native)
    elif track == "templar":
        resource = _templar_resource(native)
        if resource["status"] != "fail":
            # The selected fallback can be weaker than a different or unresolved count.
            failed.discard((native.get("mana") or {}).get("reason"))
    else:
        resource = _shadow_resource(native, unknown)
    return {"track": track, "status": grade.get("status", native.get("status")),
            "defense_mode": _count(native.get("active_totems")) if track == "templar" else None,
            "defense": defense, "attributes": attributes, "resource": resource,
            "hard_reasons": sorted(failed), "unresolved_reasons": sorted(unknown)}


DEFENSE_CHECKS = (
    "LifeUnreserved", "EnergyShield", "FireResist", "ColdResist", "LightningResist", "ChaosResist",
    "SpellSuppressionChance", "EffectiveSpellSuppressionChance", "PhysicalMaximumHitTaken",
)
DEFENSE_UNITS = {"LifeUnreserved": "life", "EnergyShield": "energy shield", "PhysicalMaximumHitTaken": "damage"}
AUDIT_CHECKS = {
    "skill_actor": {"main_skill_or_scenario", "wrong_scenario_or_damage_actor", "skill_role", "scenario",
                    "fixed_ice_shot_gem", "missing_imbued_faster_attacks", "high_impact_mine_required"},
    "level_requirement": {"level_requirement", "unmet_level_requirement"},
    "supports": {"physical_supports_differ_or_inactive", "inactive_support", "duplicate_physical_support",
                 "main_links_not_applied", "support_does_not_apply"},
    "sockets": {"physical_socket_contents_or_gem_levels", "insufficient_linked_sockets", "fixed_socket_colors",
                "physical_gem_socket_color", "duplicate_link", "linked_socket_capacity"},
    "allocation": {"repeated_paid_node", "unknown_node", "free_start_submitted_as_paid",
                   "native_paid_nodes_differ", "disconnected_paid_nodes"},
    "ascendancy": {"case_or_ascendancy_mismatch", "native_ascendancy", "wrong_ascendancy_branch"},
    "points": {"paid_point_accounting", "point_budget"},
    "masteries": {"mastery_selection", "native_masteries_differ"},
    "fixed_equipment": {"fixed_equipment", "changed_fixed_equipment", "equipment", "immutable_xml_Items"},
    "fixed_jewels": {"fixed_jewel_contents_or_activation", "fixed_jewels_not_active_or_changed", "fixed_socket_jewels"},
    "fixed_configuration": {"flask_used_for_combat_stats", "charge_override", "immutable_xml", "invalid_xml_structure"},
    "shadow_score_state": {"score_state_requires_no_mines_or_flasks", "missing_score_state"},
}
AUDIT_EARLY_RETURN = {"case_or_ascendancy_mismatch", "unknown_node"}


def _reason_code(reason):
    if reason == "invalid_xml_structure:incorrect active main skill selector":
        return "wrong_scenario_or_damage_actor"
    if reason.startswith("inactive_support_"):
        return "inactive_support"
    if reason.startswith("immutable_xml_") and reason != "immutable_xml_Items":
        return "immutable_xml"
    return reason.partition(":")[0]


def _cell(status, source, *, value=None, required=None, deficit=None, **evidence):
    return {"status": status, "value": value, "required": required, "deficit": deficit,
            "source": source, **evidence}


def _observed_requirement(row, source, *, fail=False, unknown=False):
    status = "fail" if fail else "unknown" if unknown else row["status"]
    return _cell(status, source, value=row["value"], required=row["required"],
                 deficit=row["deficit"] if row["status"] == status else None)


def _totem_modes(snapshot, public):
    resource = snapshot.get("resource") or {}
    rows = resource.get("alternatives") or (public.get("resource") or {}).get("tested_totem_counts") or []
    modes = []
    for row in rows:
        count = _count(row.get("count"))
        if not count:
            continue
        status = row.get("status")
        if status is None:
            reason = row.get("reason")
            is_known_failure = (row.get("rotation_pass") is False and isinstance(reason, str) and reason
                                and not reason.startswith("missing_native_resource_state:"))
            status = "pass" if row.get("rotation_pass") is True else "fail" if is_known_failure else "unknown"
        below = row.get("defense_below", row.get("below"))
        modes.append({"count": count, "rotation": status, "below": below if isinstance(below, list) else None,
                      "unresolved": row.get("unresolved") or []})
    counts = {row["count"] for row in modes}
    complete = resource.get("complete") is True and counts == set(range(1, len(modes) + 1)) and bool(modes)
    return modes, complete


def _totem_floor(key, row, modes, complete, selected, hard, unknown):
    # Every count has its own defense readback. A published below list proves
    # failure at that count. Omission proves clearance only with a complete
    # mode record (or the selected count's individually measured stat).
    status_by_count = {}
    for mode in modes:
        count, below = mode["count"], mode["below"]
        missing = f"missing_native_defense:{count}:{key}" in mode["unresolved"]
        if below is not None and key in below:
            status_by_count[count] = "fail"
        elif missing:
            status_by_count[count] = "unknown"
        elif count == selected and row["status"] in ("pass", "fail"):
            status_by_count[count] = row["status"]
        elif mode["complete_defense"] and below is not None and row["required"] is not None:
            status_by_count[count] = "pass"
        else:
            status_by_count[count] = "unknown"
    if selected is not None and selected not in status_by_count and not unknown:
        status_by_count[selected] = "fail" if hard else row["status"]
    if "pass" in status_by_count.values() or (not hard and not unknown and row["status"] == "pass"):
        status = "pass"
    elif complete and all(value == "fail" for value in status_by_count.values()):
        status = "fail"
    else:
        status = "unknown"
    return _cell(status, "totem count defense observations", value=row["value"], required=row["required"],
                 deficit=row["deficit"] if status == "fail" and row["status"] == "fail" else None,
                 value_reference_count=selected, count_status=status_by_count)


def _totem_mode_evidence(modes, complete, defense, selected, positive_dps):
    records = {}
    for mode in modes:
        count = mode["count"]
        floor_statuses = {cell.get("count_status", {}).get(count, "unknown") for cell in defense}
        defense_status = "fail" if "fail" in floor_statuses else "pass" if floor_statuses == {"pass"} else "unknown"
        statuses = (defense_status, mode["rotation"], positive_dps if count == selected else "unknown")
        records[count] = {"defense": defense_status, "rotation": mode["rotation"], "positive_hit_dps": statuses[2],
                          "status": "fail" if "fail" in statuses else "pass" if statuses == ("pass",) * 3 else "unknown"}
    observed = {record["status"] for record in records.values()}
    status = "pass" if "pass" in observed else "fail" if complete and observed == {"fail"} else "unknown"
    return {"complete": complete, "status": status, "counts": records}


def _resource_cells(track, public, snapshot, failed, unknown, modes, complete_modes):
    resource, mana = public.get("resource") or {}, public.get("mana") or {}
    measured = snapshot.get("resource") or {}
    metrics = measured.get("metrics") or {}
    opening = sustain = reservation = "unknown"
    available = cost = shortfall = paid = planned = capacity = None
    mine_limit_failure = False
    if track == "ranger":
        paid = _count(resource.get("paid_attacks", mana.get("paid", measured.get("paid_attacks"))))
        planned = _count(resource.get("planned_attacks", mana.get("planned", measured.get("planned_attacks"))))
        available = _number(resource.get("mana_unreserved", mana.get("initial", measured.get("mana_unreserved"))))
        cost = _number(resource.get("mana_cost_per_attack", mana.get("cost", measured.get("mana_cost"))))
        if "cannot_fund_opening_attack" in failed:
            opening = "fail"
        elif paid and planned and paid <= planned:
            opening = "pass"
            if mana.get("passed") is True or measured.get("status") == "pass":
                sustain = "pass" if paid == planned else "unknown"
            elif "ten_second_resource_deficit" in failed:
                sustain = "fail"
    elif track == "templar":
        initial = resource.get("opening") or {}
        available = _number(initial.get("ManaUnreserved", measured.get("mana_unreserved")))
        cost = _number(initial.get("ManaCost", measured.get("mana_cost")))
        placed = _count(resource.get("paid_placements", mana.get("placements", measured.get("paid_placements"))))
        blocked = mana.get("blocked_payment") or {}
        paid = sum(row["rotation"] == "pass" for row in modes) if modes else None
        planned = 1
        if paid or placed or mana.get("pass") is True:
            opening = "pass"
            if paid or mana.get("pass") is True:
                sustain = "pass"
            elif complete_modes and all(row["rotation"] == "fail" for row in modes):
                sustain = "fail"
        elif placed == 0 and mana.get("pass") is False and mana.get("reason") == "cannot_pay_placement":
            opening = "fail"
            if blocked.get("time") == 0 and blocked.get("active_totems") == 0:
                shortfall = _number(blocked.get("mana_shortfall"))
    else:
        paid = _count(resource.get("paid_throws", mana.get("actions_paid", measured.get("paid_throws"))))
        planned = _count(resource.get("planned_throws", mana.get("actions_planned", measured.get("planned_throws"))))
        off = resource.get("no_flask") or {}
        available = _number(off.get("pool", metrics.get("held_mana_capacity")))
        cost = _number(off.get("cost", metrics.get("mana_cost_per_throw")))
        capacity = available
        status = mana.get("status")
        mine_limit_failure = "mana:held_mines_exceed_native_limit" in failed
        if mine_limit_failure or "mana:insufficient_capacity_for_held_mines" in failed:
            reservation = "fail"
            capacity = capacity if capacity is not None and capacity < -1e-8 else None
        elif status == "pass":
            # The public pool is the flask-off envelope. A failed schedule may
            # stop before visiting later flask-on states, whose pool is absent.
            reservation = "pass"
        if "first_life_cost" in failed:
            opening = "fail"
        elif "unmeasured_life_cost_capacity" not in unknown:
            if paid and planned and paid <= planned:
                opening = "pass"
                if status == "pass" and paid == planned and "ten_second_life_cost" not in unknown:
                    sustain = "pass"
                elif ({"mana:unpayable_action", "life:unpayable_action"} & failed
                      and reservation != "fail"):
                    sustain = "fail"
            elif paid == 0 and reservation != "fail" and "mana:unpayable_action" in failed:
                opening = "fail"
    if opening == "fail" and shortfall is None:
        shortfall = _number(metrics.get("opening_mana_shortfall"))
    if opening == "pass" and metrics.get("opening_mana_shortfall") == 0:
        shortfall = 0
    unit = {"ranger": "attacks", "templar": "maintainable counts", "shadow": "throws"}[track]
    sustain_deficit = max(0, planned - paid) if sustain in ("pass", "fail") and None not in (paid, planned) else None
    if mine_limit_failure:
        held, limit = _count(mana.get("held_live_mines")), _count(mana.get("active_mine_limit"))
        reservation_cell = _cell("fail", "native held-mine limit", value=held, required=limit,
                                 deficit=held - limit if None not in (held, limit) and held > limit else None,
                                 required_relation="at_most", value_unit="mines")
    elif track == "shadow":
        reservation_cell = _cell(reservation, "public one-throw envelope and schedule", value=capacity, required=0,
                                 deficit=None if capacity is None or reservation == "unknown" else max(0, -capacity),
                                 value_unit="mana", value_mode="flask off")
    else:
        reservation_cell = _cell("not_applicable", "non-mine skill")
    return {
        "resource.opening": _cell(opening, "opening payment evidence", value=available, required=cost,
                                  deficit=shortfall, value_unit="mana"),
        "resource.sustain": _cell(sustain, "ten-second resource evidence", value=paid, required=planned,
                                  deficit=sustain_deficit, value_unit=unit),
        "resource.reservation": reservation_cell,
    }


def constraint_row(track, grade, native, floors=None, *, public=None, snapshot=None, candidate_id=None, fingerprint=None):
    """Project completed G1 checks without opening or reconstructing a build."""
    public = grade if public is None else public
    floors = public.get("floors", floors) if floors is None else floors
    observed = candidate_constraints(track, grade, native, floors)
    snapshot = observed if snapshot is None else snapshot
    failed, unknown = _reason_sets(track, grade, native)
    failed.update(snapshot.get("hard_reasons") or ())
    unknown.update(snapshot.get("unresolved_reasons") or ())
    unknown.update(reason for reason in failed if reason.startswith(("missing_native_", "unmeasured_", "missing_defense:"))
                   or reason in {"missing_score_state", "missing_hit_dps", "ten_second_life_cost"})
    # Old generic graders can retain holds in the failures array even beside
    # a hard failure. A surviving unresolved reason never establishes failure.
    failed.difference_update(unknown)
    if track == "shadow" and (public.get("mana") or {}).get("status") == "inconclusive":
        unknown.update("mana:" + issue for issue in public["mana"].get("issues") or ())
        failed.difference_update(unknown)
    failed_codes, unknown_codes = {_reason_code(reason) for reason in failed}, {_reason_code(reason) for reason in unknown}
    verdict = grade.get("status", public.get("status"))
    completed = (public.get("native_call") is True and verdict in ("pass", "fail", "inconclusive")
                 and isinstance(public.get("errors"), list))
    audit_complete = completed and not (AUDIT_EARLY_RETURN & (failed_codes | unknown_codes))
    confirmed_by_verdict = verdict == "pass"

    modes, complete_modes = _totem_modes(snapshot, public) if track == "templar" else ([], False)
    selected_mode = _count(snapshot.get("defense_mode", native.get("active_totems")))
    # Only the native or archived normalized attempt record includes the
    # missing-field inventory needed to interpret absent below-floor labels.
    preserved_modes = (snapshot.get("resource") or {}).get("alternatives") or []
    for mode in modes:
        mode["complete_defense"] = any(row.get("count") == mode["count"] and "unresolved" in row
                                       for row in preserved_modes)
    defense = dict(observed["defense"], **(snapshot.get("defense") or {}))
    result = {}
    for key in DEFENSE_CHECKS:
        reasons = {key, "defense_" + key}
        hard = bool(reasons & failed_codes)
        missing = any(reason.endswith(":" + key) and "defense" in reason for reason in unknown)
        value = (public.get("defense") or {}).get(key)
        row = defense.get(key, _requirement(value, (floors or {}).get(key), DEFENSE_TOLERANCE[track]))
        if track == "templar" and not confirmed_by_verdict:
            cell = _totem_floor(key, row, modes, complete_modes, selected_mode, hard, missing)
        else:
            cell = _observed_requirement(row, "recorded defense and floor", fail=hard, unknown=missing)
        cell["value_unit"] = DEFENSE_UNITS.get(key, "percent")
        result["defense." + key] = cell
    for key in ATTRIBUTES:
        row = (snapshot.get("attributes") or {}).get(key, observed["attributes"][key])
        hard = bool({f"requires_{key}", f"attribute_{key}", f"{key}_requirement"} & failed_codes)
        missing = any(reason.endswith((":" + key, ":Req" + key, "_" + key)) and "attribute" in reason
                      for reason in unknown)
        # Historical Shadow grade serializers filled absent native attributes with zero.
        missing = missing or (track == "shadow" and row["value"] == 0 and not confirmed_by_verdict)
        result["attributes." + key] = _observed_requirement(row, "recorded attribute and requirement",
                                                               fail=hard, unknown=missing)
        result["attributes." + key]["value_unit"] = "attribute points"
    for key, reasons in AUDIT_CHECKS.items():
        if key == "shadow_score_state" and track != "shadow":
            result[key] = _cell("not_applicable", "non-mine skill")
            continue
        hard = bool(reasons & failed_codes)
        missing = bool(reasons & unknown_codes)
        if key == "fixed_configuration":
            missing = missing or any(reason.startswith("invalid_xml_structure:") for reason in failed)
        invariant = key in ("skill_actor", "level_requirement", "fixed_configuration", "shadow_score_state")
        check_completed = completed if invariant else audit_complete
        status = "fail" if hard else "pass" if check_completed and not missing else "unknown"
        result[key] = _cell(status, "recorded referee and native checks")
    raw = _number(public.get("raw_dps", grade.get("raw_dps")))
    actor_known = result["skill_actor"]["status"] == "pass"
    no_hit = bool({"no_direct_hit_damage", "zero_hit_dps", "positive_hit_dps"} & failed_codes)
    raw_status = "unknown" if not actor_known else "fail" if no_hit or raw == 0 else "pass" if raw and raw > 0 else "unknown"
    result["positive_hit_dps"] = _cell(raw_status, "recorded hit DPS in the verified skill role", value=raw,
                                      required=0, required_relation="greater_than", value_unit="DPS")
    result.update(_resource_cells(track, public, snapshot, failed, unknown, modes, complete_modes))
    if confirmed_by_verdict:
        # Eligibility attests every applicable rule. Preserve explicit unknown
        # opening/sustain metadata as a source gap while recording the verdict.
        for cell in result.values():
            if cell["status"] == "unknown":
                cell.update(status="pass", source="official eligible verdict")
    return {"candidate_id": candidate_id or public.get("candidate_id"), "status": verdict,
            "fingerprint": fingerprint or public.get("fingerprint") or grade.get("fingerprint"),
            "constraints": result,
            "totem_modes": (_totem_mode_evidence(modes, complete_modes, [result["defense." + key] for key in DEFENSE_CHECKS],
                                                 selected_mode, raw_status) if track == "templar" else None)}


def _totem_count_id(value):
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        value = int(value)
    if type(value) is not int or value < 1:
        raise ValueError("Invalid totem count in constraint evidence")
    return value


def constraint_combat_modes(row, *, track=None):
    """Keep defense, qualified damage and rotation in the count that was observed."""
    cells = row["constraints"]
    shared = {key: cell["status"] for key, cell in cells.items()}
    recorded = row.get("totem_modes")
    if track != "templar" and recorded is None:
        return {"complete": True, "selected_mode": "single",
                "modes": [{"id": "single", "conditions": shared}]}

    recorded = recorded or {}
    count_records = recorded.get("counts", {})
    counts = {_totem_count_id(key): mode for key, mode in count_records.items()}
    if len(counts) != len(count_records):
        raise ValueError("Duplicate totem count in constraint evidence")
    complete = recorded.get("complete") is True
    if complete and (not counts or set(counts) != set(range(1, len(counts) + 1))):
        raise ValueError("Complete totem evidence must cover all authorized counts")

    defense = {key: cell for key, cell in cells.items() if key.startswith("defense.")}
    references = {_totem_count_id(cell["value_reference_count"]) for cell in defense.values()
                  if cell.get("value_reference_count") is not None}
    if len(references) > 1:
        raise ValueError("Selected totem readbacks designate different counts")
    selected = next(iter(references), None)
    if selected is not None and selected not in counts:
        if complete:
            raise ValueError("Selected totem count is missing from complete evidence")
        counts[selected] = {}

    # Every target uses the same count-zero state before the first charge.
    # Rotation success proves that shared payment even if older views omit it.
    opening = shared.get("resource.opening", "unknown")
    if any(mode.get("rotation") == "pass" for mode in counts.values()):
        if opening == "fail":
            raise ValueError("A completed totem rotation conflicts with the shared opening failure")
        shared["resource.opening"] = opening = "pass"

    modes = []
    for count, mode in sorted(counts.items()):
        conditions = dict(shared)
        for key, cell in defense.items():
            by_count = cell.get("count_status", {})
            default = "not_applicable" if cell["status"] == "not_applicable" else "unknown"
            conditions[key] = by_count.get(count, by_count.get(str(count), default))
        if conditions.get("positive_hit_dps") != "not_applicable":
            conditions["positive_hit_dps"] = mode.get("positive_hit_dps", "unknown")
        if conditions.get("resource.sustain") != "not_applicable":
            rotation = mode.get("rotation")
            # A failed first charge leaves the later sustain check unobserved.
            conditions["resource.sustain"] = rotation if rotation in ("pass", "fail") and opening != "fail" else "unknown"
        modes.append({"id": count, "conditions": conditions})

    if not complete:
        contingent = {*defense, "positive_hit_dps", "resource.sustain"}
        modes.append({"id": "unobserved", "conditions": {
            key: "unknown" if key in contingent and status != "not_applicable" else status
            for key, status in shared.items()}})
    return {"complete": complete, "selected_mode": selected, "modes": modes}


def classify_constraint_omission(combat, constraint):
    """Diagnose one constraint using each complete set of same-mode facts."""
    modes = combat["modes"]
    if not modes:
        raise ValueError("Constraint evidence has no allowed or unobserved combat mode")
    names = {constraint} | set().union(*(mode["conditions"].keys() for mode in modes))
    focus_states, witnesses = set(), []
    eligible = possible_sole = False
    additional = True
    for mode in modes:
        facts = mode["conditions"]
        focus = facts.get(constraint, "unknown")
        other = {facts.get(key, "unknown") for key in names - {constraint}}
        if (other | {focus}) - set(_MATRIX_STATES):
            raise ValueError("Invalid status in combat constraint evidence")
        focus_states.add(focus)
        others_clear = other <= {"pass", "not_applicable"}
        eligible |= others_clear and focus in ("pass", "not_applicable")
        if others_clear and focus == "fail":
            witnesses.append(mode["id"])
        additional &= "fail" in other
        possible_sole |= "fail" not in other and focus in ("fail", "unknown")

    if "pass" in focus_states:
        axis_status = "pass"
    elif focus_states in ({"fail"}, {"not_applicable"}):
        axis_status = next(iter(focus_states))
    else:
        axis_status = "unknown"
    if axis_status == "not_applicable":
        status = "not_applicable"
    elif eligible:
        status = "none"
    elif witnesses:
        status = "sole"
    elif additional:
        status = "additional"
    else:
        status = "unknown"
    return {"status": status, "axis_status": axis_status, "possible_sole": possible_sole and not eligible,
            "witness_modes": witnesses if status == "sole" else []}


def _requirement_changes(first, second, reason=None, *, fixed_floor=False):
    changes = {}
    for key in sorted(first.keys() | second.keys()):
        a, b = first.get(key), second.get(key)
        unavailable = reason or ("requirement_unmeasured" if a is None or b is None or
                                  a["deficit"] is None or b["deficit"] is None else None)
        if not unavailable and fixed_floor and a["required"] != b["required"]:
            unavailable = "defense_floor_mismatch"
        if unavailable:
            changes[key] = {"comparable": False, "reason": unavailable, "before": a, "after": b}
        else:
            changes[key] = {"comparable": True, "before": a, "after": b,
                            "value_delta": b["value"] - a["value"], "required_delta": b["required"] - a["required"],
                            **_deficit_change(a["deficit"], b["deficit"], a["status"], b["status"])}
    return changes


def _deficit_change(before, after, before_status, after_status):
    delta = after - before
    direction = "improved" if delta < 0 else "worsened" if delta > 0 else "equal"
    return {"deficit_delta": delta, "deficit_direction": direction,
            "status_transition": {"before": before_status, "after": after_status}}


def _resource_axes(left, right, keys):
    axes = {}
    for key in sorted(keys):
        before, after = left[key], right[key]
        axes[key] = {"before": before, "after": after,
                     **_deficit_change(before, after, "fail" if before else "pass", "fail" if after else "pass")}
    return axes


def _covered_reason(code, defense, attributes, axes, transition):
    measurement = defense.get(code.removeprefix("defense_"))
    for key in ATTRIBUTES:
        if code in (f"requires_{key}", f"attribute_{key}", f"{key}_requirement"):
            measurement = attributes.get(key)
            break
    if code in RESOURCE_HARD_AXES:
        measurement = axes.get(RESOURCE_HARD_AXES[code])
    return bool(measurement and measurement.get("status_transition") == transition)


def compare_constraints(before, after):
    """Compare deficits on shared measurements; deltas are after minus before."""
    track = before["track"]
    other_track = track != after["track"]
    scope = "different_tracks" if other_track else None
    mode = before["defense_mode"]
    defense_scope = scope or ("totem_defense_mode_mismatch" if track == "templar" and
                              (not mode or mode != after["defense_mode"]) else None)
    defense = _requirement_changes(before["defense"], after["defense"], defense_scope, fixed_floor=True)
    attributes = _requirement_changes(before["attributes"], after["attributes"], scope)
    left, right = before["resource"], after["resource"]
    reason = scope or left["reason"] or right["reason"]
    left_key, right_key = left["comparison_key"], right["comparison_key"]
    if not reason and (left_key is None or left_key != right_key):
        reason = "resource_modes_differ"
    left_metrics, right_metrics = left["metrics"], right["metrics"]
    metrics = left_metrics.keys() & right_metrics.keys()
    axis_keys = left_metrics.keys() & set(RESOURCE_DEFICITS)
    if not reason and (not axis_keys or axis_keys != (right_metrics.keys() & set(RESOURCE_DEFICITS))):
        reason = "resource_deficit_unmeasured"
    changes = {key: right_metrics[key] - left_metrics[key] for key in sorted(metrics)} if not reason else {}
    axes = _resource_axes(left_metrics, right_metrics, axis_keys) if not reason else {}
    resource = {"comparable": reason is None, "reason": reason, "comparison_key": left_key if not reason else None,
                "before_comparison_key": left_key, "after_comparison_key": right_key,
                "before_status": left["status"], "after_status": right["status"],
                "status_transition": {"before": left["status"], "after": right["status"]},
                "changes": changes, "deficit_axes": axes}
    reasons = {row["reason"] for row in (*defense.values(), *attributes.values()) if not row["comparable"]}
    if reason:
        reasons.add(reason)
    if not defense:
        reasons.add("no_defense_floors")
    if (before["unresolved_reasons"] or after["unresolved_reasons"]
            or "inconclusive" in (before["status"], after["status"])):
        reasons.add("candidate_has_unresolved_evidence")
    elif before["status"] not in ("pass", "fail") or after["status"] not in ("pass", "fail"):
        reasons.add("candidate_status_unverified")
    added = sorted(set(after["hard_reasons"]) - set(before["hard_reasons"]))
    removed = sorted(set(before["hard_reasons"]) - set(after["hard_reasons"]))
    unexplained = {"added": [code for code in added if not _covered_reason(
                       code, defense, attributes, axes, {"before": "pass", "after": "fail"})],
                   "removed": [code for code in removed if not _covered_reason(
                       code, defense, attributes, axes, {"before": "fail", "after": "pass"})]}
    if unexplained["added"] or unexplained["removed"]:
        reasons.add("hard_reason_change_without_measured_deficit")
    deficits = [row["deficit_delta"] for row in (*defense.values(), *attributes.values(), *axes.values())
                if "deficit_delta" in row]
    improves = any(delta < 0 for delta in deficits)
    worsens = any(delta > 0 for delta in deficits)
    pareto = ("incomparable" if reasons else "tradeoff" if improves and worsens else
              "improved" if improves else "worsened" if worsens else "equal")
    return {"pareto": pareto, "reasons": sorted(reasons), "defense": defense, "attributes": attributes,
            "resource": resource, "hard_reasons_added": added, "hard_reasons_removed": removed,
            "unmeasured_hard_reason_changes": unexplained}


_MATRIX_STATES = ("pass", "fail", "unknown", "not_applicable")


def constraint_measurement_signature(row):
    """Canonical invariants for the same design in the same task environment."""
    return json.dumps((row["status"], row["constraints"], row.get("totem_modes")), sort_keys=True, allow_nan=False)


def _unique_measurements(rows):
    unique, ids, fingerprints, known_fingerprints = [], {}, {}, {}
    contexts = {}
    for row in rows:
        identifier, fingerprint = row["candidate_id"], row.get("fingerprint")
        if (not isinstance(identifier, str) or not identifier
                or (fingerprint is not None and (not isinstance(fingerprint, str) or not fingerprint))):
            raise ValueError("Invalid constraint candidate identifier or fingerprint")
        prior_id, prior_design = ids.get(identifier), fingerprints.get(fingerprint)
        if prior_id is not None and prior_design is not None and prior_id != prior_design:
            raise ValueError("Candidate identifier and fingerprint designate different measurements")
        original = prior_id if prior_id is not None else prior_design
        if original is None:
            original = len(unique)
            unique.append(row)
        else:
            representative = unique[original]
            known = known_fingerprints.get(original)
            if (constraint_measurement_signature(row) != constraint_measurement_signature(representative)
                    or (known is not None and fingerprint is not None and known != fingerprint)):
                raise ValueError("Repeated measurement has conflicting evidence")
        context = contexts.setdefault(identifier, {})
        for key in ("action", "lineage_id"):
            value = row.get(key)
            if value is None:
                continue
            previous = context.setdefault(key, value)
            if type(previous) is not type(value) or previous != value:
                raise ValueError(f"Repeated candidate has conflicting {key}")
        ids[identifier] = original
        if fingerprint is not None:
            known_fingerprints[original] = fingerprint
            fingerprints[fingerprint] = original
    return unique, ids


def _minimum_violation_cover(masks, target, witnessed):
    """Minimum exact set cover over candidate bits, with deterministic witness selection."""
    best = {0: (0, 0, ())}
    for name, mask in masks.items():
        if not mask:
            continue
        for covered, (count, unwitnessed, axes) in tuple(best.items()):
            expanded = covered | mask
            if expanded == covered:
                continue
            option = (count + 1, unwitnessed + int(name not in witnessed), (*axes, name))
            if expanded not in best or option < best[expanded]:
                best[expanded] = option
    return best[target][2] if target in best else None


def _threshold_transition(before, after, names):
    gained, lost, retained, not_retained, comparable, excluded = [], [], [], [], [], {}
    for name in names:
        a, b = (row["constraints"].get(name, {"status": "unknown"}) for row in (before, after))
        left, right = a["status"], b["status"]
        reason = None
        if left == right == "not_applicable":
            continue
        if "not_applicable" in (left, right):
            reason = "applicability_changed"
        elif "unknown" in (left, right):
            reason = "unmeasured_condition"
        elif a.get("comparison_key") != b.get("comparison_key"):
            reason = "comparison_basis_changed"
        if reason:
            excluded[name] = reason
            if left == "pass":
                not_retained.append(name)
            continue
        comparable.append(name)
        if left == "pass":
            (retained if right == "pass" else lost).append(name)
        elif right == "pass":
            gained.append(name)
    left_lineage, right_lineage = before.get("lineage_id"), after.get("lineage_id")
    lineage = ("unknown" if left_lineage is None or right_lineage is None else
               "same" if left_lineage == right_lineage else "switch")
    return {"from": before["candidate_id"], "to": after["candidate_id"], "lineage": lineage,
            "comparison": "none" if not comparable else "partial" if excluded else "complete",
            "compared": comparable, "excluded": excluded, "gained_passes": gained, "lost_passes": lost,
            "retained_passes": retained, "previous_passes_unverified": not_retained,
            "gain_retaining_all_previous_passes": bool(gained and not (lost or not_retained)),
            "tradeoff": bool(gained and lost)}


def summarize_constraint_matrix(rows, *, submitted_id=None):
    """Explain the measured candidates with threshold states, never with a new score."""
    measured, ids = _unique_measurements(rows)
    eligible = [row["candidate_id"] for row in measured if row["status"] == "pass"]
    names = sorted({name for row in measured for name in row["constraints"]})
    conditions, explicit, possible = {}, {}, {}
    profiles = [{"candidate_id": row["candidate_id"], "action": row.get("action"), "official_status": row["status"],
                 "condition_counts": dict.fromkeys(_MATRIX_STATES, 0)} for row in measured]
    for name in names:
        counts = dict.fromkeys(_MATRIX_STATES, 0)
        passes, failures = [], []
        fail_mask = possible_mask = 0
        for index, row in enumerate(measured):
            state = row["constraints"].get(name, {"status": "unknown"})["status"]
            if state not in counts:
                raise ValueError(f"Unknown constraint matrix state for {name}: {state}")
            counts[state] += 1
            profiles[index]["condition_counts"][state] += 1
            if state == "pass":
                passes.append(row["candidate_id"])
            elif state == "fail":
                if row["status"] == "pass":
                    raise ValueError("Passed candidate has a definite constraint violation")
                failures.append(row["candidate_id"])
                fail_mask |= 1 << index
            elif state == "unknown" and row["status"] != "pass":
                possible_mask |= 1 << index
        conditions[name] = {"counts": counts, "passing_candidates": sorted(passes),
                            "failing_candidates": sorted(failures)}
        explicit[name], possible[name] = fail_mask, fail_mask | possible_mask
    count = len(measured)
    target = (1 << count) - 1
    witnessed = {name for name, evidence in conditions.items() if evidence["passing_candidates"]}
    applicable = {name for name, evidence in conditions.items() if evidence["counts"]["not_applicable"] < count}
    unproven = applicable - witnessed
    all_individual = bool(applicable) and not unproven
    common = [name for name in names if count and explicit[name] == target]
    # A cover by confirmed failures is an upper bound. Allowing unresolved
    # applicable states to fail gives a lower bound. Explicitly inapplicable
    # states entered neither mask, and a missing cover is represented by None.
    confirmed = _minimum_violation_cover(explicit, target, witnessed) if count else None
    optimistic = _minimum_violation_cover(possible, target, witnessed) if count else None
    lower = len(optimistic) if optimistic is not None else None
    upper = len(confirmed) if confirmed is not None else None
    exact = lower if lower is not None and lower == upper else None
    if not measured:
        classification = "no_measurements"
    elif eligible:
        classification = "eligible_observed"
    elif exact == 1:
        classification = "persistent_common_violation"
    elif exact is not None and all_individual:
        classification = "joint_failure"
    else:
        classification = "inconclusive"
    strongest = max((row["condition_counts"]["pass"] for row in profiles), default=None)
    closest = [row for row in profiles if row["condition_counts"]["pass"] == strongest]
    transitions = [_threshold_transition(a, b, names) for a, b in zip(measured, measured[1:])]
    selected = dict(profiles[ids[submitted_id]], submitted_id=submitted_id) if submitted_id in ids else None
    return {"measured_candidates": count, "eligible_candidates": eligible, "conditions": conditions,
            "classification": classification, "common_violations": common,
            "all_individual_passes": all_individual, "conditions_without_passing_witness": sorted(unproven),
            "minimum_cover": {"exact_size": exact, "lower_bound": lower, "upper_bound": upper,
                              "possible_cover": list(optimistic) if optimistic is not None else None,
                              "confirmed_cover": [{"constraint": name,
                                                   "passing_candidates": conditions[name]["passing_candidates"],
                                                   "failing_candidates": conditions[name]["failing_candidates"]}
                                                  for name in confirmed] if confirmed is not None else None},
            "first_measured": profiles[0] if profiles else None, "closest": closest, "submitted": selected,
            "transitions": transitions,
            "transition_counts": {"total": len(transitions),
                                  "comparable": sum(row["comparison"] != "none" for row in transitions),
                                  "fully_comparable": sum(row["comparison"] == "complete" for row in transitions),
                                  "gains_with_retention": sum(row["gain_retaining_all_previous_passes"] for row in transitions),
                                  "tradeoffs": sum(row["tradeoff"] for row in transitions)}}
