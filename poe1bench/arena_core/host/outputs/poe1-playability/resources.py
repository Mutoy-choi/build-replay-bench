"""Finite mana-capacity audit for the fixed Spark mine or self-cast benchmark."""
import math


EPS = 1e-8


class UnsupportedResourceData(ValueError):
    """Missing native measurements or mechanics outside the resource model."""


def number(data, key):
    if not isinstance(data,dict):
        raise UnsupportedResourceData(f"invalid native row for {key}")
    value = data.get(key)
    if type(value) not in (int, float) or not math.isfinite(value):
        raise UnsupportedResourceData(f"missing or nonfinite {key}")
    return value


def integer(data, key):
    value = number(data, key)
    if value < 0 or value != int(value):
        raise UnsupportedResourceData(f"invalid discrete {key}: {value}")
    return int(value)


def envelope(rows, mine_count):
    """Use measured lower capacity/recovery/rate and upper cost across all live counts."""
    if not isinstance(rows,list):
        raise UnsupportedResourceData("expected native mine measurements")
    indexed = {}
    for row in rows:
        count = integer(row, "mines")
        if count in indexed:
            raise UnsupportedResourceData(f"duplicate native mine count {count}")
        indexed[count] = row
    if not all(i in indexed for i in range(mine_count + 1)):
        raise UnsupportedResourceData(f"native measurements incomplete for 0..{mine_count} mines")
    chosen = [indexed[i] for i in range(mine_count + 1)]
    capacities = [number(r,"unreserved_mana") for r in chosen]
    costs = [number(r,"mana_cost") for r in chosen]
    rates = [number(r,"action_rate") for r in chosen]
    if min(costs) < 0 or min(rates) <= 0:
        raise UnsupportedResourceData("negative action cost or nonpositive cadence")
    regeneration = min(number(r,"mana_regen") - number(r,"mana_degen") for r in chosen)
    flask_rate = min(number(r,"flask_recovery") for r in chosen)
    if flask_rate < 0:
        raise UnsupportedResourceData("negative flask mana recovery")
    return {"pool":min(capacities), "native_zero_mine_pool":capacities[0],
            "cost":max(costs), "max_actions_per_second":min(rates),
            "net_regen":regeneration, "flask_recovery":flask_rate}


def schedule(raw, seconds, volleys, use_flask, trace=False):
    kind = raw["action_kind"]
    if kind not in ("mine", "self_cast"):
        raise UnsupportedResourceData(f"unsupported action {kind}")
    rate = number(raw,"action_rate")
    if not 0 < rate < 100:
        raise UnsupportedResourceData("unsupported opening action rate")
    planned = math.ceil(seconds * rate - 1e-10)
    live_count = 0
    if kind == "mine":
        maximum = integer(raw["stats"], "MineMaximumThrowCount")
        limit = integer(raw["stats"], "ActiveMineLimit")
        if maximum < 1 or maximum < number(raw["stats"], "MineThrowCount") - EPS:
            raise UnsupportedResourceData("unproved maximum mines per throw")
        live_count = maximum * volleys
        if live_count > limit:
            return {"status":"fail","issues":["held_mines_exceed_native_limit"],"failure_at":0,
                    "held_live_mines":live_count,"active_mine_limit":limit,"actions_planned":planned,
                    "actions_paid":0,"seconds":seconds,"events":[]}
    modes = {"off":envelope(raw["native_no_flask"]["rows"],live_count),
             "on":envelope(raw["native_mines"]["rows"],live_count)}
    if abs(modes["off"]["flask_recovery"])>EPS:
        raise UnsupportedResourceData("flask-disabled measurement contains flask recovery")
    flask = raw["flask"]
    duration = number(flask,"duration_seconds")
    per_use = integer(flask,"charges_per_use")
    charges = integer(flask,"starting_charges")
    if use_flask and (duration<=0 or per_use<=0 or flask.get("enduring_at_full_mana") is not True):
        raise UnsupportedResourceData("funded Enduring mana flask parameters missing or unsupported")
    start_charges = charges
    events = []
    def log(event, t, **fields):
        if trace:
            events.append({"event":event,"time":round(t,9),**fields})
    mode = "off"
    mana = max(0,modes[mode]["pool"])
    minimum = None
    previous_time = 0.
    until = 0.
    coverage = 0.
    uses = 0
    issues = []
    failed_at = None
    paid = 0
    def drink(t):
        nonlocal mode, mana, until, charges, uses
        # A charge is consumed only after mana has been spent or while visibly depleted.
        if use_flask and mode=="off" and charges>=per_use and mana < modes["off"]["pool"]-EPS:
            mode = "on"
            mana = min(mana,max(0,modes["on"]["pool"]))
            until = t+duration
            charges -= per_use
            uses += 1
            log("flask_use",t,charges_remaining=charges,expires_at=round(until,9),mana=mana)
    def advance(t):
        nonlocal mode, mana, previous_time, coverage
        while previous_time < t-EPS:
            block_end = min(t,until) if mode=="on" else t
            dt = block_end-previous_time
            active = modes[mode]
            before=mana
            gain = dt*(active["net_regen"]+active["flask_recovery"])
            mana = max(0,min(active["pool"],mana+gain))
            log("recover",block_end,from_time=round(previous_time,9),state=mode,
                net_regen_amount=dt*active["net_regen"],flask_amount=dt*active["flask_recovery"],
                mana_before=before,mana_after=mana)
            if mode=="on":
                coverage += dt
            previous_time = block_end
            if mode=="on" and block_end>=until-EPS:
                mode="off"
                mana=min(mana,max(0,modes[mode]["pool"]))
                log("flask_expired",block_end,charges_remaining=charges,mana=mana)
                # No activation on a full pool. Wait for the next payment in that case.
                if block_end < seconds-EPS:
                    drink(block_end)
    for i in range(planned):
        t=i/rate
        advance(t)
        active=modes[mode]
        before=mana
        cost=active["cost"]
        if active["pool"] < -EPS:
            issues.append("insufficient_capacity_for_held_mines")
        if mana+EPS < cost:
            issues.append("unpayable_action")
        # Starts are separated by 1/rate. The final action does not need another
        # start within the window. Physical client animation timing is external.
        if i+1 < planned and active["max_actions_per_second"]+EPS < rate:
            issues.append("opening_cadence_not_guaranteed_across_live_states")
        if issues:
            failed_at=t
            log("action_failed",t,sequence=i+1,state=mode,mana_before=before,cost=cost,
                spendable_capacity=active["pool"],reasons=list(issues))
            break
        mana=max(0,mana-cost)
        paid+=1
        minimum = mana if minimum is None else min(minimum,mana)
        log("action_paid",t,sequence=i+1,state=mode,mana_before=before,cost=cost,mana_after=mana,
            spendable_capacity=active["pool"],charges_remaining=charges)
        drink(t)
    if not issues:
        advance(seconds)
    status="pass"
    if issues:
        status=("inconclusive" if issues==["opening_cadence_not_guaranteed_across_live_states"] else "fail")
    return {"status":status,"issues":issues,"failure_at":failed_at,"seconds":seconds,
            "held_live_mines":live_count,"opening_actions_per_second":rate,"bounds":modes,
            "actions_planned":planned,"actions_paid":paid,"minimum_remaining_after_paid_action":minimum,
            "initial_flask_charges":start_charges,"remaining_flask_charges":charges,"flask_uses":uses,
            "flask_active_seconds_simulated":coverage,"events":events}


def audit_resources(raw):
    """Return a tri-state result for the opening contract plus separate stress diagnostics."""
    if not isinstance(raw,dict):
        return {"status":"inconclusive","issues":["expected native output object"],"opening":None,"stress":{}}
    def measured(seconds, volleys, flask, trace=False):
        try:
            return schedule(raw,seconds,volleys,flask,trace)
        except (KeyError,TypeError,UnsupportedResourceData) as exc:
            return {"status":"inconclusive","issues":[str(exc)],"seconds":seconds,"events":[]}
    opening=measured(10,1,True,True)
    stress={"no_flask_10s":measured(10,1,False), "starting_charges_only_30s":measured(30,1,True)}
    if raw.get("action_kind")=="mine":
        stress["two_volleys_10s"]=measured(10,2,True)
    return {"status":opening["status"], "issues":opening["issues"],"opening":opening,"stress":stress,
            "scope":"Pays for all scheduled starts at opening cadence while holding the measured native capacity of one full throw. No kills, charge gain, leech, mana-on-hit or refunds from unreservation. Flask starts after first payment and can restart when depleted.",
            "requires_client_observation":(["mine arming, manual detonation, re-arming and live occupancy between throws"] if raw.get("action_kind")=="mine" else []) +
                                          ["animation/server timing, interruptions and movement"]}
