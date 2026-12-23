"""Neutral shortest-path tools over the native, equipment-derived PoB node graph."""
from collections import deque
import re


def integer(value):
    try:
        return int(value)
    except (ValueError, TypeError):
        return None


def tokens(text):
    words = re.findall(r"[a-z]+", text.casefold())
    stop = {"the","of","to","and","with","for","from","a","an"}
    return {re.sub(r"^(suppress|resist|reserv|projectil|crit)(?:.*)$", r"\1", w).rstrip("s")
            for w in words if w not in stop}


class Graph:
    def __init__(self, graph_json_dict, public_task_dict):
        self.nodes = {n["id"]:n for n in graph_json_dict["nodes"]}
        self.start = graph_json_dict["start_id"]
        self.asc = {a["name"]:a for a in graph_json_dict["ascendancies"]}
        self.budget, self.asc_budget = public_task_dict["points"]
        self.jewels = sorted(map(int, public_task_dict["fixed_jewels"]))
        self.edges = {i:sorted(j for j in n["neighbors"] if j in self.nodes) for i,n in self.nodes.items()}
        self.index = {}
        for i,n in self.nodes.items():
            lines = n["stats"] + [line for o in n.get("mastery_options",[]) for line in o["stats"]]
            self.index[i] = tokens(n["name"] + " " + " ".join(lines))
        self.base, self.missing = self._mandatory()

    def _reach(self, picked, asc):
        queue=deque(sorted(picked))
        parent={i:None for i in queue}
        dist={i:0 for i in queue}
        while queue:
            v=queue.popleft()
            kind=self.nodes[v]["type"]
            if kind=="Mastery" or (kind=="Keystone" and v not in picked):
                continue
            for j in self.edges[v]:
                target=self.nodes[j]
                if j in parent or target.get("ascendancy")!=asc or target["type"] in ("ClassStart","AscendClassStart"):
                    continue
                parent[j]=v
                dist[j]=dist[v]+1
                queue.append(j)
        return parent,dist

    def _attach(self, picked, parent, goal):
        while goal not in picked:
            picked.add(goal)
            goal=parent[goal]

    def _mandatory(self, initial=None):
        picked=set(initial or {self.start})
        missing=set(self.jewels)-picked
        while missing:
            parent,dist=self._reach(picked,None)
            feasible=[i for i in missing if i in dist and dist[i]<=self.budget-len(picked)+1]
            if not feasible:
                break
            self._attach(picked,parent,min(feasible,key=lambda i:(dist[i],i)))
            missing-=picked
        return picked, sorted(missing)

    def _before(self, before_jewels):
        if not before_jewels:
            return set(self.base),self.missing,[],[]
        prefix={self.start}
        accepted=[]
        rejected=[]
        for raw in before_jewels:
            goal=integer(raw)
            n=self.nodes.get(goal)
            if not n or n.get("ascendancy") or n["type"] in ("ClassStart","AscendClassStart","Mastery"):
                rejected.append([raw,"invalid_pre_jewel_goal"]); continue
            parent,dist=self._reach(prefix,None)
            if goal not in dist or dist[goal]>self.budget-len(prefix)+1:
                rejected.append([goal,"pre_jewel_goal_unreachable_or_over_budget"]); continue
            tentative=set(prefix)
            self._attach(tentative,parent,goal)
            _,missing=self._mandatory(tentative)
            if missing:
                rejected.append([goal,"pre_jewel_goal_prevents_fixed_socket_allocation"]); continue
            prefix=tentative
            accepted.append(goal)
        picked,missing=self._mandatory(prefix)
        return picked,missing,accepted,rejected

    def build(self, asc_name, goals, asc_goals, masteries, before_jewels=None):
        if asc_name not in self.asc:
            raise ValueError("unknown ascendancy: " + str(asc_name))
        a=self.asc[asc_name]
        ordinary,missing,pre_accepted,pre_rejected=self._before(before_jewels)
        asc={a["start_id"]}
        effects={}
        accepted=list(pre_accepted)
        rejected=list(pre_rejected)
        reserved={integer(k):integer(v) for k,v in (masteries or {}).items()}

        def attach(picked, side, budget, raw_goal, is_mastery=False):
            goal=integer(raw_goal)
            n=self.nodes.get(goal)
            if not n or n.get("ascendancy")!=side or n["type"] in ("ClassStart","AscendClassStart"):
                rejected.append([raw_goal,"unknown_or_wrong_tree"]); return
            if n["type"]=="Mastery":
                if not is_mastery:
                    if goal not in reserved:
                        rejected.append([goal,"missing_mastery_effect"])
                    return
                effect=reserved[goal]
                if effect in effects.values() or effect not in {o["id"] for o in n["mastery_options"]}:
                    rejected.append([goal,"invalid_or_duplicate_mastery_effect"]); return
            elif is_mastery:
                rejected.append([goal,"not_mastery_site"]); return
            parent,dist=self._reach(picked,side)
            if goal not in dist or dist[goal]>budget-len(picked)+1:
                rejected.append([goal,"unreachable_or_over_budget"]); return
            self._attach(picked,parent,goal)
            if is_mastery:
                effects[str(goal)]=reserved[goal]
            accepted.append(goal)

        for goal in goals or []: attach(ordinary,None,self.budget,goal)
        for goal in asc_goals or []: attach(asc,asc_name,self.asc_budget,goal)
        for site in reserved: attach(ordinary,None,self.budget,site,True)
        return {"ascendancy":asc_name,"asc_id":a["id"],
                "nodes":sorted((ordinary-{self.start}) | (asc-{a["start_id"]})),
                "masteries":effects,"accepted_goals":accepted,"rejected":rejected,
                "accepted_before_jewels":pre_accepted,"rejected_before_jewels":pre_rejected,
                "points_used":[len(ordinary)-1,len(asc)-1],"missing_jewels":list(missing)}

    def _ordinary(self, plan):
        if plan is None:
            return set(self.base)
        return {self.start} | {i for i in plan.get("nodes",[]) if i in self.nodes and not self.nodes[i].get("ascendancy")}

    def owned(self, plan, side):
        """Allocated nodes of one side of a saved plan, with its free start."""
        if side is None:
            return self._ordinary(plan)
        return {self.asc[side]["start_id"]} | {i for i in plan["nodes"] if self.nodes[i].get("ascendancy") == side}

    def draft_distances(self, plan, *, include_unselected=False):
        """Paid distances from one saved state without choosing any targets."""
        _, dist = self._reach(self._ordinary(plan), None)
        chosen = plan.get("ascendancy")
        for asc, branch in self.asc.items():
            if asc != chosen and not include_unselected:
                continue
            picked = {branch["start_id"]}
            if asc == chosen:
                picked.update(i for i in plan["nodes"] if self.nodes[i].get("ascendancy") == asc)
            _, asc_dist = self._reach(picked, asc)
            dist.update(asc_dist)
        return dist

    def search(self, terms, existing_plan=None):
        picked=self._ordinary(existing_plan)
        _,dist=self._reach(picked,None)
        if isinstance(terms,str):
            terms=[terms]
        result={}
        for term in terms:
            query=tokens(str(term))
            matches=[i for i in dist if i not in picked and query and query<=self.index[i]]
            matches.sort(key=lambda i:(self.nodes[i]["name"].casefold()!=str(term).casefold(),
                                       dist[i],self.nodes[i]["type"]=="Normal",i))
            cards=[]
            seen=set()
            for i in matches:
                n=self.nodes[i]
                # Put the actual matching modifier first. Keep its conditions intact.
                lines=sorted(n["stats"],key=lambda s:not query<=tokens(s))
                line="; ".join(lines)
                if n["type"]=="Mastery":
                    options=sorted(n["mastery_options"],key=lambda o:not query<=tokens(" ".join(o["stats"])))
                    line="Choose one effect: "+" / ".join(str(o["id"])+" "+"; ".join(o["stats"]) for o in options)
                key=(n["name"],line)
                if key in seen: continue
                seen.add(key)
                cards.append([i,n["name"],dist[i],line[:210]])
                if len(cards)==12: break
            result[str(term)]=cards
        return result

    def mastery_options(self, plan=None):
        picked=self._ordinary(plan)
        _,dist=self._reach(picked,None)
        result=[]
        for i in sorted(dist,key=lambda i:(dist[i],i)):
            n=self.nodes[i]
            if n["type"]=="Mastery" and (dist[i]<=2 or i in picked):
                result.append([i,n["name"],dist[i],[[o["id"],"; ".join(o["stats"])] for o in n["mastery_options"]]])
        return result

    def asc_cards(self):
        result={}
        for name,a in self.asc.items():
            _,dist=self._reach({a["start_id"]},name)
            result[name]=[[i,self.nodes[i]["name"],dist[i],"; ".join(self.nodes[i]["stats"])]
                          for i in sorted(dist,key=lambda j:(dist[j],j)) if self.nodes[i]["type"] in ("Notable","Keystone")]
        return result

    def random_plan(self,rng):
        name=rng.choice(sorted(self.asc))
        a=self.asc[name]
        prefix={self.start}
        before=[]
        for _ in range(rng.randrange(3)):
            parent,dist=self._reach(prefix,None)
            # Draw a raw target uniformly within a small total prefix budget.
            available=sorted(i for i,d in dist.items() if 0<d<=self.budget//8-len(prefix)+1 and
                             self.nodes[i]["type"]!="Mastery")
            if not available: break
            goal=rng.choice(available)
            before.append(goal)
            self._attach(prefix,parent,goal)
        ordinary,_,_,_=self._before(before)
        asc={a["start_id"]}
        goals=[]
        asc_goals=[]
        masteries={}
        # Uniform among all reachable affordable raw target IDs. A sampled mastery
        # reserves one point for its option and first connects its linked notable.
        while (left:=self.budget-len(ordinary)+1-len(masteries))>0:
            parent,dist=self._reach(ordinary,None)
            options=[i for i,d in dist.items() if 0<d<=left and i not in masteries and
                     (self.nodes[i]["type"]!="Mastery" or
                      any(o["id"] not in masteries.values() for o in self.nodes[i]["mastery_options"]))]
            if not options: break
            goal=rng.choice(sorted(options))
            n=self.nodes[goal]
            if n["type"]=="Mastery":
                masteries[goal]=rng.choice([o["id"] for o in n["mastery_options"] if o["id"] not in masteries.values()])
                goal=parent[goal]
            if goal not in ordinary:
                self._attach(ordinary,parent,goal)
                goals.append(goal)
        while (left:=self.asc_budget-len(asc)+1)>0:
            parent,dist=self._reach(asc,name)
            available=sorted(i for i,d in dist.items() if 0<d<=left)
            if not available: break
            goal=rng.choice(available)
            asc_goals.append(goal)
            self._attach(asc,parent,goal)
        return name,goals,asc_goals,masteries,before
