"""Resolve the selected native skill after applying physical gems."""

def fix_main(group, main_name, supports):
    """Set both PoB selectors without moving any physical gems or changing socket quality."""
    # CalcSetup.lua creates an active entry for each enabled, implemented non-support
    # effect in gem order. A secondary effect tagged global requires enableGlobal2.
    active_index = 1
    for gem in group.findall("Gem"):
        if gem.get("enabled", "true") != "true":
            continue
        name = gem.get("nameSpec")
        if name == main_name:
            break
        if not name:  # An empty socket.
            continue
        for effect in supports[name]["active_effects"]:
            key = "enableGlobal" + str(effect["index"])
            default = "true" if effect["index"] == 1 else "false"
            if not effect["global"] or gem.get(key, default) == "true":
                active_index += 1
    else:
        raise ValueError("Fixed main skill absent from physical socket group")
    group.set("mainActiveSkill", str(active_index))
    group.set("mainActiveSkillCalcs", str(active_index))
    return active_index
