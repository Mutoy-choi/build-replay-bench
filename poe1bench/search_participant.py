"""A deterministic, public-JSONL-only search participant."""

import argparse
from hashlib import sha256
from itertools import zip_longest
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock
from time import monotonic


MODEL = "deterministic-public-v2-keystone-retry"
POLICIES = {"baseline": "deterministic-public-v1", "keystone-retry": MODEL,
            "multi-lineage": "deterministic-public-multi-lineage-v1"}
LINEAGE_LIMIT = 3
LINEAGE_PATIENCE = 2
BRANCH_ACTION_RESERVE = 18
DEFENSE = {
    "LifeUnreserved": ("maximum life",),
    "EnergyShield": ("maximum energy shield",),
    "FireResist": ("fire resistance", "elemental resistances"),
    "ColdResist": ("cold resistance", "elemental resistances"),
    "LightningResist": ("lightning resistance", "elemental resistances"),
    "ChaosResist": ("chaos resistance",),
    "SpellSuppressionChance": ("spell suppression", "suppress spell damage"),
    "EffectiveSpellSuppressionChance": ("spell suppression", "suppress spell damage"),
    "PhysicalMaximumHitTaken": ("armour", "physical damage reduction", "maximum life"),
}
ATTRIBUTES = {"Str": "strength", "Dex": "dexterity", "Int": "intelligence"}
RESOURCE = ("mana reservation efficiency", "mana cost", "mana regeneration", "maximum mana")
OFFENSE = ("damage", "critical strike", "penetrates", "speed")


def tool(name, **arguments):
    return {"name": name, "arguments": arguments}


def fractions(candidate, *, normalize=True):
    """Measured shortfalls. An unmeasured axis is absent, even when the expected cost is zero."""
    def deficit(actual, required, scale):
        return max(required - actual, 0) / scale if normalize else max(required - actual, 0)

    values = {}
    for key, required in candidate.get("floors", {}).items():
        actual = candidate.get("defense", {}).get(key)
        if actual is not None:
            values[key] = deficit(actual, required, max(abs(required), 1))
    for key, detail in candidate.get("requirements", {}).items():
        actual, required = detail.get("value"), detail.get("required")
        if actual is not None and required is not None:
            values[key] = deficit(actual, required, max(required, 1))
    resource = candidate.get("resource", {})
    mana = candidate.get("mana") or {}
    opening = resource.get("opening", {})
    mine = resource.get("no_flask", {})
    for available, cost in (
        (resource.get("mana_unreserved"), resource.get("mana_cost_per_attack")),
        (opening.get("ManaUnreserved"), opening.get("ManaCost")),
        (mine.get("pool"), mine.get("cost")),
    ):
        if available is not None and cost is not None:
            values["opening_mana"] = deficit(available, cost, max(cost, abs(available), 1))
    for paid, planned in (
        (resource.get("paid_attacks"), resource.get("planned_attacks")),
        (resource.get("paid_throws"), resource.get("planned_throws")),
    ):
        if paid is not None and planned:
            values["payments"] = deficit(paid, planned, planned)
    paid = mana.get("pass", mana.get("passed"))
    if type(paid) is bool:
        values["funding"] = float(not paid)
    return values


def _resource_scope(candidate):
    """Public context needed to compare opening payment and planned action shortfalls."""
    resource = candidate.get("resource") or {}
    if "opening" in resource:
        mana = candidate.get("mana") or {}
        opening = resource["opening"]
        counts = tuple(row.get("count") for row in resource.get("tested_totem_counts", ()))
        return "placement", mana.get("target"), counts, opening.get("LifeCost"), opening.get("ESCost")
    if "no_flask" in resource:
        return "throw", resource.get("held_mines"), resource.get("planned_throws")
    if "mana_cost_per_attack" in resource:
        blocked = resource.get("blocked_attack") or {}
        cost = blocked.get("base_cost") or {}
        return "attack", resource.get("planned_attacks"), blocked.get("energy_shield_can_pay_mana"), cost.get("life"), cost.get("es")
    return None


def compare_feedback(before, after):
    """Compare publicly measured shortfalls only within their respective axes."""
    old, new = fractions(before, normalize=False), fractions(after, normalize=False)
    left_issues, right_issues = (set(candidate.get("unresolved", ())) | set(candidate.get("missing_defense", ()))
                                 for candidate in (before, after))
    left_errors = set(before.get("errors", ())) - left_issues
    right_errors = set(after.get("errors", ())) - right_issues
    added, removed = right_errors - left_errors, left_errors - right_errors
    shared = old.keys() & new.keys()
    incomplete = (old.keys() != new.keys() or not shared or left_issues or right_issues
                  or before.get("floors", {}) != after.get("floors", {})
                  or "inconclusive" in (before.get("status"), after.get("status"))
                  or _resource_scope(before) != _resource_scope(after)
                  or any((candidate.get("resource") or {}).get("unresolved_reason") for candidate in (before, after)))
    improves = bool(removed) or any(new[key] < old[key] for key in shared)
    worsens = bool(added) or any(new[key] > old[key] for key in shared)
    relation = ("incomparable" if incomplete else "tradeoff" if improves and worsens else
                "improved" if improves else "worsened" if worsens else "equal")
    return {"relation": relation, "added_violations": sorted(added), "removed_violations": sorted(removed)}


def deficiency_themes(values):
    themes = []
    for key in sorted((key for key in values if values[key] > 0), key=lambda key: (-values[key], key)):
        themes.extend(DEFENSE.get(key, (ATTRIBUTES[key],) if key in ATTRIBUTES else ()))
        if key in ("opening_mana", "payments", "funding"):
            themes.extend(RESOURCE)
    return themes


def gem_rank(card, save_mana=False):
    text = " ".join((card["name"], str(card.get("tags", "")), card.get("description", ""))).lower()
    benefit = sum(word in text for word in OFFENSE) + 2 * ("more damage" in text)
    benefit -= 4 * any(word in text for word in ("instead of you", "trigger", "culling strike"))
    costs = card.get("listed_mana_multiplier_percent_by_base_level", {})
    multiplier = max(costs.values(), default=130)
    return ((multiplier, -benefit) if save_mana else (-benefit, multiplier), card["name"])


def node_rank(card, query):
    text = " ".join(card.get("stats", ())).lower()
    values = [float(number) for line in card.get("stats", ())
              if any(word in line.lower() for word in query.split())
              for number in re.findall(r"(?<![0-9.])\d+(?:\.\d+)?", line)]
    tradeoff = any(term in text for term in ("reduced maximum life", "increased mana cost", "cannot",
                                            "reduced attack speed", "reduced cast speed", "reduced defences"))
    return tradeoff, -(min(max(values, default=4), 40) / card["additional_paid_points"]), card["id"]


def targets(pages, field, cap, limit=6, forbidden=()):
    """Take at most one affordable result per query before repeating a theme."""
    used = set(forbidden)
    chosen = []
    for page in pages:
        query = page.get("query", "")
        eligible = [card for card in page["entries"] if card.get("target_field") == field
                    and 0 < card.get("additional_paid_points", 0) <= cap and card["id"] not in used]
        if eligible:
            best = min(eligible, key=lambda card: node_rank(card, query))
            cap -= best["additional_paid_points"]
            used.add(best["id"])
            chosen.append(best["id"])
        if len(chosen) == limit or cap <= 0:
            break
    return chosen


class Policy:
    def __init__(self, opening, clock=monotonic, *, variant="baseline"):
        self.interface = opening.get("interface")
        if self.interface not in ("routes-v7-actions", "routes-v12-partial") or opening.get("draft_id") != "d0":
            raise ValueError("Expected an empty routes-v7-actions or routes-v12-partial room")
        if variant not in POLICIES:
            raise ValueError("Unknown search policy variant")
        self.variant = variant
        self.budget = opening["budget"]
        # Keep the injectable clock argument for callers; policy decisions are action-based.
        self.candidates = []
        self.fingerprints = set()
        self.keystone_targets = set()
        self.steps = self.search()
        self.next = next(self.steps)

    def choose(self):
        if self.budget["actions_remaining"] <= 1:
            return self.submission()
        return self.next

    def observe(self, action, reply):
        self.budget = reply["budget"]
        result = reply["result"] if reply["ok"] else {}
        if self.variant == "keystone-retry" and action["name"] == "search_passives":
            cards = [*result.get("entries", ()),
                     *(card for page in result.get("pages", ()) for card in page.get("entries", ()))]
            self.keystone_targets.update(card["id"] for card in cards
                                         if card.get("type") == "Keystone" and card.get("target_field") == "goals")
        if action["name"] == "evaluate_build" and result.get("candidate_id") and result.get("native_call"):
            self.candidates.append(result)
            self.fingerprints.add(result["fingerprint"])
        self.next = None if reply["done"] else self.steps.send(result)

    def best(self):
        def quality(candidate):
            if candidate["status"] == "pass":
                return (0, -candidate["eligible_dps"])
            vector = fractions(candidate)
            violated = tuple(sorted((v for v in vector.values() if v > 0), reverse=True))
            unknown = len(candidate.get("unresolved", ())) + len(candidate.get("missing_defense", ()))
            extra = len(set(candidate.get("errors", ())) - vector.keys())
            return (1, unknown, extra + len(violated), violated, -(candidate.get("raw_dps") or 0))

        return min(self.candidates, key=quality, default=None)

    def submission(self):
        chosen = self.best()
        return tool("submit_build", candidate_id=chosen["candidate_id"]) if chosen else None

    def catalog(self, sockets):
        offers = {}
        for socket in sockets:
            offers[socket] = {}
            offset = 0
            while offset is not None:
                page = yield tool("search_supports", socket=socket, offset=offset, limit=40)
                offers[socket].update((card["name"], card) for card in page.get("entries", ()) if card["selectable"])
                offset = page.get("next_offset")
        return offers

    def initial_gems(self, offers, *, rank=gem_rank):
        def fill(sockets, taken):
            if not sockets:
                return {}
            socket, *rest = sockets
            for card in sorted(offers[socket].values(), key=rank):
                name = card["name"]
                if name not in taken:
                    other = fill(rest, taken | {name})
                    if other is not None:
                        return {socket: name, **other}
            return None

        return fill(sorted(offers, key=lambda socket: (len(offers[socket]), socket)), set())

    def edit(self, *, base_id, add_nodes=None, remove_nodes=None, gems=None):
        """Use the room's edit interface without changing proposal ordering or budgets."""
        if self.interface == "routes-v7-actions":
            if gems is not None:
                return tool("set_supports", base_id=base_id, gems=gems)
            fields = {}
            if add_nodes is not None:
                fields["goals"] = add_nodes
            if remove_nodes is not None:
                fields["remove_goals"] = remove_nodes
            return tool("extend_build", base_id=base_id, **fields)
        fields = {}
        if add_nodes is not None:
            fields["add_nodes"] = add_nodes
        if remove_nodes is not None:
            fields["remove_nodes"] = remove_nodes
        if gems is not None:
            fields["gems"] = gems
        return tool("edit_build", base_id=base_id, **fields)

    def fill_tree(self, draft, themes, *, rounds=6, forbidden=()):
        # Refresh routing costs against the saved draft. Leave points for repairs.
        groups = [themes[i:i + 6] for i in range(0, len(themes), 6)]
        for _ in range(rounds):
            remaining = draft["points_remaining"][0]
            if remaining <= 14:
                break
            pages = []
            for group in groups:
                reply = yield tool("search_passives", draft_id=draft["draft_id"], ascendancy="ordinary",
                                   queries=group, max_added_points=min(16, remaining - 12))
                pages.extend(reply.get("pages", ()))
            goals = targets(pages, "goals", min(23, remaining - 12), limit=8, forbidden=forbidden)
            if not goals:
                break
            update = yield self.edit(base_id=draft["draft_id"], add_nodes=goals)
            if not update.get("ready") or update["points_used"] == draft["points_used"]:
                break
            draft = update
        return draft

    def evaluate(self, draft):
        if not draft.get("ready") or draft.get("matched_candidate_id"):
            return
        complete = yield tool("get_draft", draft_id=draft["draft_id"], compact=False)
        fingerprint = complete.get("fingerprint")
        if fingerprint and fingerprint not in self.fingerprints and self.budget["evaluations_remaining"] > 0:
            return (yield tool("evaluate_build", draft_id=draft["draft_id"]))

    def repair(self, candidate, offers, attempted):
        parent = candidate["draft_id"]
        budget = yield tool("get_draft", draft_id=parent)
        if not budget:
            return None
        # Try removing an explicitly chosen ordinary keystone, newest target first.
        # This rule uses only the verdict and public node types, never a name or DPS.
        if self.variant == "keystone-retry" and candidate["status"] in ("fail", "inconclusive"):
            for goal in reversed(budget.get("goals", ())):
                key = (parent, "remove_keystone", goal)
                if goal not in self.keystone_targets or key in attempted:
                    continue
                attempted.add(key)
                edit = yield self.edit(base_id=parent, remove_nodes=[goal])
                if edit.get("ready") and not edit.get("matched_candidate_id"):
                    return edit
        values = fractions(candidate)
        is_valid = candidate["status"] == "pass"
        needs_mana = any(values.get(key, 0) for key in ("opening_mana", "payments", "funding"))
        themes = deficiency_themes(values)
        if is_valid or not themes:
            themes.extend(OFFENSE)
        themes = list(dict.fromkeys(themes))[:6]
        remaining = budget.get("points_remaining", [0])[0]
        goals = budget.get("goals", [])
        node_attempt = (parent, "goals")
        if node_attempt not in attempted and (remaining or goals):
            attempted.add(node_attempt)
            pages = yield tool("search_passives", draft_id=parent, queries=themes, ascendancy="ordinary",
                               max_added_points=min(max(remaining, 6), 12))
            fresh = targets(pages.get("pages", ()), "goals", min(remaining, 16) or 4, limit=4)
            if fresh and remaining:
                edit = yield self.edit(base_id=parent, add_nodes=fresh)
            elif fresh:
                edit = yield tool("plan_build", base_id=parent, goals=[*goals[:-2], *fresh][:24])
            else:
                edit = {}
            if edit.get("ready") and not edit.get("matched_candidate_id"):
                return edit

        assignments = {row["socket"]: row["name"] for row in budget["supports"]}
        options = sorted((gem_rank(card, needs_mana), socket, name)
                         for socket, cards in offers.items() for name, card in cards.items()
                         if name not in assignments.values())
        for _, socket, name in options:
            key = (parent, socket, name)
            if key in attempted:
                continue
            attempted.add(key)
            return (yield self.edit(base_id=parent, gems=[{"socket": socket, "name": name}]))
        return None

    @staticmethod
    def lane_rank(lane):
        """Rank (picks, entries, ascendancy, goals). A tie falls to the ascendancy's name."""
        return lane

    def can_repair(self):
        return self.budget["evaluations_remaining"] and self.budget["actions_remaining"] > 6

    def refine_best(self, offers, attempted):
        while self.candidates and self.can_repair():
            revised = yield from self.repair(self.best(), offers, attempted)
            if revised is None:
                break
            yield from self.evaluate(revised)

    def new_lineage(self, parent, initial, lanes, themes, used_ascendancies, excluded_targets):
        plan = {"supports": initial["supports"]}
        if parent is not None:
            previous = yield tool("get_draft", draft_id=parent["draft_id"])
            excluded_targets.update(previous.get("goals", ()))
            themes = list(dict.fromkeys([*deficiency_themes(fractions(parent)), *themes]))
        alternate = max((lane for lane in lanes if lane[2] not in used_ascendancies), key=self.lane_rank, default=None)
        if alternate:
            _, _, plan["ascendancy"], plan["asc_goals"] = alternate
            used_ascendancies.add(plan["ascendancy"])
        draft = yield tool("plan_build", **plan)
        if draft.get("ready"):
            draft = yield from self.fill_tree(draft, themes, rounds=4, forbidden=excluded_targets)
        return (yield from self.evaluate(draft))

    def explore_lineages(self, draft, initial, lanes, themes, offers):
        leaders = self.candidates.copy()
        opened, active, stale = 1, 0, 0
        used_ascendancies = {draft.get("ascendancy")}
        excluded_targets, attempted, exhausted = set(), set(), set()
        while self.can_repair():
            best = self.best()
            if best is not None and best["status"] == "pass":
                yield from self.refine_best(offers, attempted)
                return
            if not leaders or active in exhausted or stale >= LINEAGE_PATIENCE:
                if opened < LINEAGE_LIMIT and self.budget["actions_remaining"] >= BRANCH_ACTION_RESERVE:
                    opened += 1
                    parent = leaders[active] if leaders else None
                    seed = yield from self.new_lineage(parent, initial, lanes, themes, used_ascendancies, excluded_targets)
                    if seed and seed.get("native_call"):
                        active, stale = len(leaders), 0
                        leaders.append(seed)
                    continue
                choices = [index for index in range(len(leaders)) if index not in exhausted]
                if not choices:
                    return
                active, stale = next((index for index in choices if index > active), choices[0]), 0

            parent = leaders[active]
            draft = yield from self.repair(parent, offers, attempted)
            if draft is None:
                exhausted.add(active)
                continue
            outcome = yield from self.evaluate(draft)
            if outcome and outcome.get("native_call") and compare_feedback(parent, outcome)["relation"] == "improved":
                leaders[active], stale = outcome, 0
            else:
                stale += 1

    def search(self):
        task = yield tool("observe_task", include_gear=True)
        sockets = task.get("editable_support_sockets", [])
        offers = yield from self.catalog(sockets)
        gems = self.initial_gems(offers)
        if gems is not None and task:
            lanes = []
            for ascendancy in task["ascendancies"]:
                name = ascendancy["name"]
                cap = task["point_budget"]["ascendancy"]
                page = yield tool("search_passives", ascendancy=name, limit=40, max_added_points=cap)
                picks = []
                for card in sorted((c for c in page.get("entries", ()) if c.get("target_field") == "asc_goals"
                                    and c.get("additional_paid_points", 0) > 0),
                                   key=lambda c: node_rank(c, "life mana damage speed resistances")):
                    if card["additional_paid_points"] <= cap:
                        cap -= card["additional_paid_points"]
                        picks.append(card["id"])
                if picks:
                    lanes.append((len(picks), len(page["entries"]), name, picks))
            initial = {"supports": [gems[i] for i in sockets]}
            if lanes:
                _, _, initial["ascendancy"], initial["asc_goals"] = max(lanes, key=self.lane_rank)
            draft = yield tool("plan_build", **initial)
            if not draft.get("ready") and lanes:
                draft = yield tool("plan_build", supports=initial["supports"])
            if draft.get("ready") or self.variant == "multi-lineage":
                themes = list(dict.fromkeys(
                    [*RESOURCE[:2], "maximum life", "elemental resistances", *ATTRIBUTES.values(),
                     *(term for key in task["defense_floors"] for term in DEFENSE.get(key, ())),
                     *OFFENSE[:2]]))
            if draft.get("ready"):
                draft = yield from self.fill_tree(draft, themes)
                yield from self.evaluate(draft)
            if self.variant == "multi-lineage":
                yield from self.explore_lineages(draft, initial, lanes, themes, offers)
            else:
                yield from self.refine_best(offers, set())
        yield self.submission()


class SeededLegalSearch(Policy):
    """Random feasible proposals from public menus. Only final selection uses DPS."""

    def __init__(self, opening, *, seed, clock=monotonic):
        from random import Random

        self.rng = Random(seed)
        super().__init__(opening, clock)

    def sample_goals(self, entries, field, cap):
        # Costs from d0 are conservative when the routes share connectors.
        choices = [card for card in entries if card.get("target_field") == field]
        self.rng.shuffle(choices)
        selected = []
        for card in choices:
            cost = card["additional_paid_points"]
            if 0 < cost <= cap:
                selected.append(card["id"])
                cap -= cost
                if len(selected) == 24:
                    break
        return selected

    def search(self):
        task = yield tool("observe_task")
        sockets = task["editable_support_sockets"]
        offers = yield from self.catalog(sockets)
        lanes = [lane["name"] for lane in task["ascendancies"]]
        menus = {}
        for lane in ["ordinary", *lanes]:
            page = yield tool("search_passives", ascendancy=lane, node_type="Notable", limit=40)
            menus[lane] = page["entries"]
        caps = task["point_budget"]
        while self.budget["evaluations_remaining"]:
            gems = self.initial_gems(offers, rank=lambda _: self.rng.random())
            if gems is None:
                break
            lane = self.rng.choice(lanes)
            draft = yield tool("plan_build", ascendancy=lane, supports=[gems[i] for i in sockets],
                               goals=self.sample_goals(menus["ordinary"], "goals", caps["regular"]),
                               asc_goals=self.sample_goals(menus[lane], "asc_goals", caps["ascendancy"]))
            yield from self.evaluate(draft)
        yield self.submission()


class FeedbackSearch(SeededLegalSearch):
    """Spend against public route costs, repair deficits, then refine the best pass."""

    def best(self):
        def rank(candidate):
            if candidate["status"] == "pass":
                return (0, -candidate["eligible_dps"])
            unknown = len(candidate.get("unresolved", ())) + len(candidate.get("missing_defense", ()))
            return (1, unknown, sum(fractions(candidate).values()), len(set(candidate["errors"])))

        # min keeps the earliest measurement on ties, including equal eligible DPS.
        return min(self.candidates, key=rank, default=None)

    def repair(self, candidate, offers, attempted):
        if candidate["status"] == "pass":
            return (yield from super().repair(candidate, offers, attempted))

        parent = candidate["draft_id"]
        draft = yield tool("get_draft", draft_id=parent)
        values = fractions(candidate)
        # Cover distinct shortfalls before a second synonym of any one (e.g. mana).
        axes = sorted((k for k in values if values[k] > 0), key=lambda k: (-values[k], k))
        groups = [deficiency_themes({k: values[k]}) for k in axes]
        themes = list(dict.fromkeys(q for group in zip_longest(*groups) for q in group if q))
        remaining = draft["points_remaining"][0]
        if themes and not remaining and draft["goals"] and (parent, "release") not in attempted:
            attempted.add((parent, "release"))
            trimmed = yield tool("plan_build", base_id=parent, goals=draft["goals"][2:])
            if trimmed.get("ready"):
                draft, remaining = trimmed, trimmed["points_remaining"][0]
        if themes and remaining:
            # Re-price from this draft. A single-query page can reach beyond already allocated nodes.
            pages = []
            for query in themes[:3]:
                page = yield tool("search_passives", draft_id=draft["draft_id"], ascendancy="ordinary",
                                  query=query, limit=40, max_added_points=remaining)
                pages.append({"query": query, "entries": page.get("entries", [])})
            # Cycle the priorities, picking at most one affordable target per theme per pass.
            skipped = [card["id"] for page in pages for card in page["entries"]
                       if (parent, "node", card["id"]) in attempted]
            goals = targets(pages * 6, "goals", remaining, forbidden=skipped)
            if goals:
                attempted.update((parent, "node", node) for node in goals)
                edit = yield self.edit(base_id=draft["draft_id"], add_nodes=goals)
                if edit.get("ready") and not edit.get("matched_candidate_id"):
                    return edit

        # With no fresh route, try a socket change, preferring low cost if funding failed.
        attempted.add((parent, "goals"))
        return (yield from super().repair(candidate, offers, attempted))

    def search(self):
        task = yield tool("observe_task")
        sockets = task["editable_support_sockets"]
        offers = yield from self.catalog(sockets)
        gems = self.initial_gems(offers, rank=lambda card: (gem_rank(card)[0], self.rng.random()))
        if gems is not None:
            lane = self.rng.choice(task["ascendancies"])["name"]
            page = yield tool("search_passives", ascendancy=lane, node_type="Notable", limit=40)
            picks = self.sample_goals(page["entries"], "asc_goals", task["point_budget"]["ascendancy"])
            draft = yield tool("plan_build", ascendancy=lane, asc_goals=picks, supports=[gems[i] for i in sockets])
            if draft.get("ready"):
                # Use shared themes once for related floors. Measured deficits drive subsequent edits.
                themes = list(dict.fromkeys(DEFENSE[k][-1] for k, floor in task["defense_floors"].items()
                                            if floor > 0 and k in DEFENSE))
                self.rng.shuffle(themes)
                draft = yield from self.fill_tree(draft, themes, rounds=3)
                yield from self.evaluate(draft)
                yield from self.refine_best(offers, set())
        yield self.submission()


def serve(variant="keystone-retry"):
    """The isolated process consumes only its public opening and subsequent replies."""
    opening = json.loads(sys.stdin.buffer.readline())
    if variant in ("seeded-legal", "seeded-feedback"):
        factory = SeededLegalSearch if variant == "seeded-legal" else FeedbackSearch
        policy = factory(opening, seed=int(os.environ["POE_SEARCH_SEED"]))
    else:
        policy = Policy(opening, variant=variant)
    while action := policy.choose():
        sys.stdout.buffer.write((json.dumps(action, ensure_ascii=False) + "\n").encode())
        sys.stdout.buffer.flush()
        raw = sys.stdin.buffer.readline()
        if not raw:
            return
        reply = json.loads(raw)
        if reply["done"]:
            return
        policy.observe(action, reply)
    sys.stdout.buffer.write(b"null\n")
    sys.stdout.buffer.flush()


class _PolicyProcess:
    """One owned child and a cancellable pipe exchange on Windows and Linux."""
    def __init__(self, command, *, cwd, env, policy_sha256=None, model=MODEL, stderr=subprocess.DEVNULL):
        # This controller is used only by the installed parent package. The
        # isolated policy can still run this source file without the package.
        from .arena_core import worker

        self.command, self.cwd, self.env = command, cwd, env
        self.policy_sha256 = policy_sha256
        self.model = model
        self.stderr = stderr
        self.worker = worker
        self.lock = Lock()
        self.process = None
        self.closed = False

    def __enter__(self):
        self.io = self.worker.PipeCalls("poe-public-policy")
        self.thread = self.io.thread
        return self

    def __exit__(self, *_exc):
        with self.lock:
            self.closed = True
            if self.process is not None and self.process.poll() is None:
                self.process.kill()
        self.io.close(timeout=2)
        if self.process is not None:
            self._close_process(self.process)

    def _close_process(self, process):
        process.wait(timeout=2)
        process.stdout.close()
        try:
            process.stdin.close()
        except OSError as exc:
            if not self.worker.closed_host_pipe(exc):
                raise

    def _transact(self, packet, deadline, delivered):
        if self.process is None:
            try:
                if self.policy_sha256 is not None:
                    _verify_policy(Path(self.command[-1]), self.policy_sha256)
                process = subprocess.Popen(self.command, cwd=self.cwd, env=self.env, stdin=subprocess.PIPE,
                                           stdout=subprocess.PIPE, stderr=self.stderr)
            except ValueError:
                return "policy_digest_mismatch", None
            except OSError:
                return "policy_start_failed", None
            with self.lock:
                if self.closed:
                    process.kill()
                    self._close_process(process)
                    return "policy_timeout", None
                self.process = process
        process = self.process
        if monotonic() >= deadline:
            return "policy_timeout", None
        try:
            if process.stdin.write(packet) != len(packet):
                raise OSError("Short policy write")
            process.stdin.flush()
            delivered.set()
            raw = process.stdout.readline()
        except OSError:
            return "policy_pipe_failed", None
        if raw.endswith(b"\n"):
            return "line", raw
        code = process.wait()
        if code:
            return "policy_exited", code
        return ("policy_partial_frame" if raw else "eof"), None

    def exchange(self, _turn, packet, deadline, evidence):
        delivered = Event()
        try:
            kind, value = self.io.call(deadline, lambda: self._transact(packet, deadline, delivered))
        except self.worker.PipeDeadline:
            kind, value = "policy_timeout", None
        evidence["local_write_completed"] = (True if delivered.is_set() else
                                             None if kind == "policy_timeout" else False)
        if kind == "eof" or (kind == "line" and value.strip() == b"null"):
            evidence["participant_finished"] = True
            evidence["local_finish"] = "eof" if kind == "eof" else "declared"
            return None
        if kind != "line":
            evidence["fault"] = {"kind": kind}
            if kind == "policy_exited":
                evidence["fault"]["return_code"] = value
            return None
        try:
            text = value.decode().strip()
        except UnicodeDecodeError:
            text = ""  # The shared action parser charges one malformed action.
        return {"model": self.model, "done": True, "done_reason": "stop", "message": {"content": text}}


def _verify_policy(path, expected):
    actual = sha256(path.read_bytes()).hexdigest()
    if actual != expected:
        raise ValueError("Policy SHA-256 does not match the expected source")
    return actual




if __name__ == "__main__":
    serve(os.environ.get("POE_SEARCH_POLICY", "keystone-retry"))
