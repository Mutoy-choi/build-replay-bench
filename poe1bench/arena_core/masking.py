"""What a participant sees of a room: original names, or anonymous names over the same host protocol.

The host, ledger, judge and replay always use original names and IDs. Anonymous names exist only
between the host pipe and the participant pipe, so a room regrades without knowing the mapping.
"""
import json
import random
import re

from .public_request import IntegerToolValidator

NODE_TYPES = {"Normal", "Notable", "Keystone", "Mastery", "Socket", "ClassStart", "AscendClassStart"}
UNIQUE_TYPES = {"Notable", "Keystone", "ClassStart", "AscendClassStart"}  # Named types whose name is not an effect.
SEARCH_TOOLS = ("search_passives", "search_supports")
HOST_ONLY = "match_names"
UNKNOWN = 10**9  # An ID the participant was never shown stays unknown to the host.
FIRST_SYMBOL = 100_000  # Native IDs are below 65,536. Disjoint ranges make a leaked ID detectable.

# Skills that effect text names outright. Words that are also rules (Frenzy, Endurance, Melee, Fork,
# Impale, Rage ...) are deliberately absent: hiding them would remove the effect, not the name.
SKILL_NAMES = (
    "Summon Sentinel of Radiance", "Sentinel of Radiance", "Summon Elemental Relic", "Summon Living Lightning",
    "Living Lightning", "Assassin's Mark", "Brand Recall", "Call of Steel", "Mirage Archer", "Detonate Mines",
    "Nightblade", "Unbound Avatar", "Blink Arrow", "Mirror Arrow", "Unleash", "Barkskin", "Spellslinger",
    "Unearth", "Desecrate", "Plague Bearer", "Convocation", "Kinetic Flux", "Lifetap", "Prismatic Burst",
    "Doom Blast", "Windburst",
)
_SKILLS = re.compile(r"(?<![A-Za-z])(" + "|".join(map(re.escape, SKILL_NAMES)) + r")(?=s?(?![A-Za-z]))")
FIXTURE_ITEMS = (
    ("Simple Robe of the Prodigy", "Item 1"), ("Simple Robe of the Student", "Item 1"), ("Simple Robe", "Body Armour"),
    ("Onyx Amulet of the Bear", "Item 2"), ("Onyx Amulet", "Amulet"), ("Enduring Divine Mana Flask", "Item 3"),
    ("Divine Mana Flask", "Mana Flask"), ("Crude Bow", "Bow"),
)
SIMULATOR = (("Native PoB", "The native simulator"), ("PoB's", "the simulator's"), ("PoB", "the simulator"))
ID_LISTS = {"goals", "asc_goals", "remove_goals", "remove_asc_goals", "before_jewels", "exact_nodes", "nodes",
            "connector_nodes", "add_nodes", "remove_nodes", "gained_nodes", "lost_nodes", "disconnected_nodes", "required_jewel_socket_ids", "required_jewel_sockets", "missing_jewels"}
_ERROR_IDS = re.compile(r"^(unknown_exact_nodes|wrong_branch_or_free_start|unconnected_exact_nodes|mastery_site_mismatch"
                        r"|repeated_mastery_site|target_rejected|missing_required_jewel_sockets|unknown_edit_nodes|not_allocated_edit_nodes|free_start_or_wrong_ascendancy)(?=:)")
NOTICE = (" Unique passives, gems, items, classes and skills carry arbitrary session symbols instead of names. "
          "Effect text and numbers are complete. Text search covers effects, not symbols. "
          "Use inspect_entry with an ID or symbol you have seen.")


def words(text):
    return re.findall(r"[a-z]+", text.casefold())


def without_skill_names(text, replacement=" "):
    return _SKILLS.sub(replacement, text)


def proper_words(names, effect_text):
    """Words that occur only in names. Anything effect text uses is a rule term and stays."""
    rules = {w for line in effect_text for w in words(without_skill_names(line))}
    stems = rules | {w.removesuffix("s") for w in rules} | {w + "s" for w in rules}
    return {w for name in names for w in words(name) if len(w) > 2 and w not in stems}


def neutral_stat_id(stat, proper):
    return "_".join("x" if part in proper else part for part in stat.split("_"))


class View:
    """One participant's names. seed=None shows originals and only removes the host-only search switch."""

    def __init__(self, catalog=None, seed=None):
        self.seed = seed
        self.anonymous = seed is not None
        self.raw = False
        self.validators = {}
        if not self.anonymous:
            return
        if not isinstance(catalog, dict):
            raise ValueError("Anonymous names require the host name catalog")
        rng = random.Random(f"names:{seed}")
        nodes = catalog["nodes"]
        ids = [n[0] for n in nodes] + catalog["effects"]
        if max(ids) >= FIRST_SYMBOL:
            raise ValueError("Native IDs overlap the symbol range")
        symbols = rng.sample(range(FIRST_SYMBOL, 1_000_000), len(ids))
        self.node = dict(zip((n[0] for n in nodes), symbols))
        self.effect = dict(zip(catalog["effects"], symbols[len(nodes):]))
        self.type = {n[0]: n[1] for n in nodes}

        def numbered(label, names):
            order = list(range(1, len(names) + 1))
            rng.shuffle(order)
            width = len(str(len(names)))
            return {name: f"{label} {number:0{width}}" for name, number in zip(names, order)}

        self.support = numbered("Support", catalog["supports"])
        self.branch = numbered("Branch", catalog["ascendancies"])
        self.skill = numbered("Skill", SKILL_NAMES)
        self.trigger = numbered("Effect", catalog["active_effects"])
        self.proper = set(catalog["proper_words"])
        self.skill_words = self.proper & set(words(catalog["skill"]))
        self.words = [(catalog["skill"], "Main Skill")]
        self.words += [(name, self.support[name]) for name in catalog["fixed_supports"]]
        self.words.sort(key=lambda pair: -len(pair[0]))
        self.back = {name: {v: k for k, v in getattr(self, name).items()}
                     for name in ("node", "effect", "support", "branch")}

    def mapping(self):
        if not self.anonymous:
            return {"names": "original"}
        return {"names": "anonymous", "seed": self.seed, **{key: getattr(self, key) for key in
                ("node", "effect", "support", "branch", "skill", "trigger")}}

    # Participant to host -------------------------------------------------------------------------
    def action(self, action):
        self.raw = False
        name, args = action["name"], action["arguments"]
        if not isinstance(args, dict):
            return action
        args = {key: value for key, value in args.items() if key != HOST_ONLY or name not in SEARCH_TOOLS}
        if not self.anonymous:
            return {"name": name, "arguments": args}
        validator = self.validators.get(name)
        if validator is None or next(validator.iter_errors(args), None) is not None:
            # The host rejects these arguments for the same reason and quotes only the participant's own text.
            self.raw = True
            return {"name": name, "arguments": args}
        node = lambda i: self.back["node"].get(i, i + UNKNOWN)
        out = dict(args)
        for key in ID_LISTS & args.keys():
            out[key] = [node(i) for i in args[key]]
        if "masteries" in args:
            out["masteries"] = [{"site": node(m["site"]), "effect": self.back["effect"].get(m["effect"], m["effect"] + UNKNOWN)}
                                for m in args["masteries"]]
        if "ascendancy" in args and args["ascendancy"] != "ordinary":
            out["ascendancy"] = self.back["branch"].get(args["ascendancy"], "?" + args["ascendancy"])
        if "supports" in args:
            out["supports"] = [self._support_in(s) for s in args["supports"]]
        if "gems" in args:
            out["gems"] = [{**g, "name": self._support_in(g["name"])} for g in args["gems"]]
        if name == "inspect_entry":
            key = args["key"]
            if args["kind"] == "support":
                out["key"] = self._support_in(key)
            elif key.isascii() and key.isdecimal():
                out["key"] = str(node(int(key)))
        if name in SEARCH_TOOLS:
            out[HOST_ONLY] = False
        return {"name": name, "arguments": out}

    def _support_in(self, name):
        return self.back["support"].get(name, "?" + name)

    # Host to participant -------------------------------------------------------------------------
    def opening(self, event):
        event = json.loads(json.dumps(event))
        for tool in event["tools"]:
            tool["function"]["parameters"]["properties"].pop(HOST_ONLY, None)
        self.validators = {t["function"]["name"]: IntegerToolValidator(t["function"]["parameters"]) for t in event["tools"]}
        if not self.anonymous:
            return event
        for tool in event["tools"]:
            tool["function"] = self._plain(tool["function"])
        event["instructions"] = self._simulator(event["instructions"]) + NOTICE
        return {**event, "version": "anonymous-task", "case": "task",
                **({"state": self._walk(event["state"])} if "state" in event else {})}

    def reply(self, event):
        if not self.anonymous:
            return event
        event = dict(event)
        if not (self.raw and event.get("ok") is False):
            event["result"] = self._walk(event["result"])
        if "state" in event:
            event["state"] = self._walk(event["state"])
        return event

    def _simulator(self, text):
        for old, new in SIMULATOR:
            text = text.replace(old, new)
        return text

    def _plain(self, value):
        if isinstance(value, str):
            return self._simulator(value)
        if isinstance(value, list):
            return [self._plain(v) for v in value]
        if isinstance(value, dict):
            return {k: self._plain(v) for k, v in value.items()}
        return value

    def text(self, value):
        value = _SKILLS.sub(lambda m: self.skill[m[0]], value)
        for old, new in self.words:
            value = value.replace(old, new)
        return self._simulator(value)

    def _id(self, i):
        return self.node.get(i, i - UNKNOWN)

    def _effect_id(self, i):
        return self.effect.get(i, i - UNKNOWN)

    def _name(self, kind, name):
        if not isinstance(name, str) or not name:
            return name
        return name[1:] if name.startswith("?") else getattr(self, kind)[name]

    def _error(self, text):
        if text.startswith("invalid_mastery_effect:"):
            code, site, effect = text.split(":")
            return f"{code}:{self._id(int(site))}:{self._effect_id(int(effect))}"
        if text.startswith("choose_a_public_ascendancy:"):
            code, names = text.split(":", 1)
            return f"{code}:{','.join(sorted(self._name('branch', name) for name in names.split(',')))}"
        if text.startswith("unavailable_support_at_socket:"):
            code, socket, name = text.split(":", 2)
            return f"{code}:{socket}:{self._name('support', name)}"
        if text.startswith("duplicate_support:"):
            code, name = text.split(":", 1)
            return f"{code}:{self._name('support', name)}"
        if match := _ERROR_IDS.match(text):
            return match[0] + re.sub(r"\d+(?!\d| total)", lambda m: str(self._id(int(m[0]))), text[match.end():])
        return self.text(text)

    def _stats(self, value):
        if not isinstance(value, dict):  # An empty Lua table arrives as [].
            return value
        return {neutral_stat_id(k, self.proper): v for k, v in value.items()}

    def _walk(self, value, key=None):
        if isinstance(value, list):
            if key in ID_LISTS:
                return [self._id(i) if type(i) is int else i for i in value]
            if key in ("supports", "gems", "inactive_supports") and all(isinstance(v, str) for v in value):
                return [self._name("support", v) for v in value]
            if key == "stat_names":
                return [neutral_stat_id(v, self.proper) for v in value]
            if key == "quality_stats_per_percent" or key == "stats" and value and all(isinstance(v, list) for v in value):
                return [[neutral_stat_id(stat, self.proper), *rest] for stat, *rest in value]
            if key in ("errors", "unresolved"):
                return [self._error(v) for v in value]
            if key == "mastery_options":
                return [{"id": self._effect_id(o["id"]), "stats": [self.text(s) for s in o["stats"]]} for o in value]
            if key == "active_effects":
                return [{**v, "id": self.trigger[v["id"]]} for v in value]
            return [self._walk(v, key) for v in value]
        if isinstance(value, str):
            if key == "error":
                return self._error(value)
            if key == "scoring_mechanics":  # The rules may shorten the fixed skill's name.
                return re.sub(r"[A-Za-z]+", lambda m: "Main Skill" if m[0].casefold() in self.skill_words else m[0], self.text(value))
            return value if key in ("query", "input", "fingerprint") else self.text(value)
        if not isinstance(value, dict):
            return self._id(value) if key in ("class_start_id", "start_id") and type(value) is int else value
        if key == "masteries" and value.keys() != {"site", "effect"}:
            return {str(self._id(int(site))): self._effect_id(effect) for site, effect in value.items()}
        if key == "effects_by_base_level":
            return {level: self._stats(stats) for level, stats in value.items()}
        if key == "levels_by_slot_base_level":
            return {level: {**row, "stats": self._stats(row["stats"])} for level, row in value.items()}
        if key == "gear" or key == "jewels_by_socket":
            return {slot: self._item(raw) for slot, raw in value.items()}
        out = {}
        for k, v in value.items():
            if k == "ascendancy":
                out[k] = self._name("branch", v)
            elif k == "fixed":
                out[k] = "Main Skill" if v == self.words_skill else self._name("support", v)
            elif k == "class":
                out[k] = "Class"
            elif k == "case":
                out[k] = "task"
            elif k == "patch":
                out[k] = "synthetic"
            elif k == "encounter":
                out[k] = "level 83 boss"
            elif k in ("site", "effect") and value.keys() == {"site", "effect"}:
                out[k] = self._id(v) if k == "site" else self._effect_id(v)
            else:
                out[k] = self._walk(v, k)
        if value.get("type") in NODE_TYPES and "id" in value:
            native = value["id"]
            out["id"] = self._id(native)
            if value["type"] in UNIQUE_TYPES:
                out["name"] = f"{value['type']} {out['id']}"
        elif "start_id" in value and "name" in value:
            out["name"] = self._name("branch", value["name"])
        elif "socket" in value and "name" in value or "color" in value and "tags" in value:
            out["name"] = self._name("support", value["name"])
        elif value.keys() >= {"id", "problem"} or key == "rejected_targets" and "id" in value:
            out["id"] = self._id(value["id"])
        return out

    @property
    def words_skill(self):
        return next(old for old, new in self.words if new == "Main Skill")

    def _item(self, raw):
        for old, new in FIXTURE_ITEMS:
            raw = raw.replace(old, new)
        return self.text(raw)
