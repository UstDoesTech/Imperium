"""The game: favour with Augustus decides your rank, and your rank decides your access.

Every consequence is carried out through the Backend, so on a real workspace a
promotion is a real SCIM group change, exile is a real deactivation, and a grant you
make to a friend is a real Unity Catalog GRANT.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Optional

from .backends.base import Backend
from .sqlnames import FQN_RE, _strip
from .model import ObjectPermission, PermissionDenied, Privilege, QueryResult, next_year, roman_year

ACTIVE, RELEGATUS, DEPORTATUS, MORTUUS = "active", "relegatus", "deportatus", "mortuus"


@dataclass
class Player:
    name: str
    rank: int
    favour: int
    wealth: int
    income: int
    status: str = ACTIVE
    flags: set[str] = field(default_factory=set)
    done: set[str] = field(default_factory=set)
    denial_penalty: int = 0
    wrote_letter: bool = False
    rank_since: int = 0


class GameOver(Exception):
    pass


class Game:
    def __init__(self, cfg: dict, backend: Backend,
                 chooser: Optional[Callable[[str], bool]] = None,
                 say: Optional[Callable[[str], None]] = None):
        self.cfg, self.b = cfg, backend
        self.say = say or print
        self.chooser = chooser          # None: choices wait for resolve_choice()
        self.pending: list[dict] = []
        self.current_events: list[dict] = []
        self.last_denied: Optional[str] = None
        self.ranks = cfg["ranks"]
        self.rules = cfg["favour"]
        self.princeps = cfg["princeps"]
        self.gm = cfg["gamemaster"]
        p = cfg["player"]
        rank = next(i for i, r in enumerate(self.ranks) if r["name"] == p["rank"])
        self.p = Player(p["name"], rank, p["favour"], p["wealth"], p.get("income", 0))
        self.year = cfg["start_year"]
        self.p.rank_since = self.year
        self.over = False
        self.b.set_year(self.year)
        self._begin_year()

    # ================================================================ presentation
    @property
    def rank_name(self) -> str:
        return self.ranks[self.p.rank]["name"]

    def status(self) -> str:
        groups = ", ".join(sorted(self.b.groups_of(self.p.name))) or "none"
        flags = f"  marks against you: {', '.join(sorted(self.p.flags))}\n" if self.p.flags else ""
        return (f"{roman_year(self.year)} | {self.rank_name} | favour {self.p.favour}/100 | "
                f"{self.p.wealth:,} HS | {self.p.status}\n  groups: {groups}\n{flags}")

    def missions(self) -> list[dict]:
        out = []
        prev = self.year - 1 if self.year != 1 else -1
        for m in self.cfg.get("missions", []):
            if m.get("repeat") == "yearly":
                m = dict(m, key=f"{m['id']}@{self.year}",
                         prompt=m["prompt"].replace("{prev}", roman_year(prev)),
                         answer_sql=m["answer_sql"].replace("{prev}", str(prev)))
            else:
                m = dict(m, key=m["id"])
            if m["key"] in self.p.done:
                continue
            if self.year < m["from"] or ("until" in m and self.year > m["until"]):
                continue
            need = next(i for i, r in enumerate(self.ranks) if r["name"] == m["rank"])
            if self.p.rank >= need:
                out.append(m)
        return out

    # ================================================================ favour
    def _favour(self, delta: int, why: str) -> None:
        if delta == 0:
            return
        self.p.favour = max(0, min(100, self.p.favour + delta))
        sign = "+" if delta > 0 else ""
        self.say(f"  [favour {sign}{delta} -> {self.p.favour}] {why}")

    def _denied(self, e: PermissionDenied) -> None:
        self.say(f"  {e}")
        if e.missing:
            self.last_denied = e.missing[2]
        else:
            m = re.search(r"(?:Catalog|Schema|Table|View|space|dashboard|job) '([^']+)'", str(e))
            self.last_denied = m.group(1) if m else None
        cap = self.rules.get("max_denial_penalty_per_year", 99)
        delta = self.rules["deltas"]["denied"]
        if self.p.denial_penalty + abs(delta) <= cap:
            self.p.denial_penalty += abs(delta)
            self._favour(delta, "The audit log records the refusal. Augustus reads it.")
        else:
            self.say("  (The delatores have stopped counting this year.)")

    def _guard(self):
        if self.over:
            raise GameOver("The game is over.")
        if self.p.status != ACTIVE:
            raise GameOver(f"You are {self.p.status}. You may only write letters (letter) or end the year.")

    def _attempt(self, fn, *args):
        self._guard()
        try:
            result = fn(*args)
        except PermissionDenied as e:
            self._denied(e)
            return None
        self._auto_check()
        return result

    # ================================================================ player actions
    def sql(self, statement: str) -> Optional[QueryResult]:
        return self._attempt(self.b.sql, self.p.name, statement)

    def ask(self, space: str, question: str):
        out = self._attempt(self.b.ask_genie, self.p.name, space, question)
        if out and out[0].startswith("[INSUFFICIENT_PERMISSIONS]"):
            self._denied(PermissionDenied(out[0]))
        return out

    def view(self, dashboard: str):
        return self._attempt(self.b.view_dashboard, self.p.name, dashboard)

    def publish(self, dashboard: str, embed: bool):
        return self._attempt(self.b.publish_dashboard, self.p.name, dashboard, embed)

    def share(self, kind: str, object_id: str, principal: str, level: Optional[str]):
        lvl = None if level in (None, "none", "NONE") else ObjectPermission.parse(level)
        return self._attempt(self.b.set_object_permission, self.p.name, kind, object_id, principal, lvl)

    def run(self, job: str):
        return self._attempt(self.b.run_job, self.p.name, job)

    def runas(self, job: str, principal: str):
        return self._attempt(self.b.set_job_run_as, self.p.name, job, principal)

    def petition(self, privilege: str, securable_type: str, full_name: str) -> bool:
        """A libellus to Augustus. He grants exactly what you ask for, to you personally."""
        self._guard()
        rules = self.cfg["petitions"]
        fqn = full_name.lower()
        catalog = fqn.split(".")[0]
        if catalog in rules.get("arcana", []):
            self._favour(self.rules["deltas"]["arcana_petition"],
                         f"You asked for the arcana imperii ({catalog}). That was noticed.")
            return False
        need = rules.get("catalogs", {}).get(catalog, rules["default_min_favour"])
        if self.p.favour < need:
            self._favour(self.rules["deltas"]["petition_refused"],
                         f"Refused. {catalog} needs favour {need}.")
            return False
        try:
            self.b.grant(self.princeps, Privilege.parse(privilege), securable_type.upper(), fqn, self.p.name)
        except PermissionDenied as e:
            self.say(f"  The petition could not be carried out: {e}")
            return False
        self._favour(self.rules["deltas"]["petition_granted"],
                     f"Granted: {privilege.upper()} on {securable_type.upper()} {fqn}. "
                     "Exactly that, and nothing else.")
        self._auto_check()
        return True

    def join(self, group: str) -> bool:
        """Petition for membership of a group (a priestly college, say)."""
        self._guard()
        need = self.cfg["petitions"].get("groups", {}).get(group, self.cfg["petitions"]["default_min_favour"])
        if self.p.favour < need:
            self._favour(self.rules["deltas"]["petition_refused"],
                         f"Augustus does not admit you to {group} (needs favour {need}).")
            return False
        self.b.add_member(self.princeps, group, self.p.name)
        self._favour(self.rules["deltas"]["petition_granted"], f"You are enrolled in {group}.")
        return True

    def resolve_choice(self, index: int, yes: bool) -> None:
        if not 0 <= index < len(self.pending):
            self.say("  There is no such question waiting.")
            return
        op = self.pending.pop(index)
        self.say(f"  You answer {'yes' if yes else 'no'}: {op['prompt']}")
        for sub in op["if_yes" if yes else "if_no"]:
            self._op(sub)

    def letter(self) -> None:
        """Tristia: the only thing an exile can do."""
        if self.p.status != RELEGATUS:
            self.say("  Letters are for exiles.")
            return
        if self.p.wrote_letter:
            self.say("  You have already written this year. The Black Sea is frozen.")
            return
        self.p.wrote_letter = True
        self._favour(self.rules["deltas"]["exile_letter"], "A verse letter reaches Rome.")

    def answer(self, mission_id: str, value: str) -> bool:
        self._guard()
        m = next((m for m in self.missions() if m["id"] == mission_id), None)
        if m is None:
            self.say(f"  No open mission called '{mission_id}'.")
            return False
        if "answer_principal" in m:
            ok = value.strip().strip("`").lower() == m["answer_principal"].lower()
        elif "answer_sql" in m:
            expected = self.b.sql(self.gm, m["answer_sql"]).scalar()
            ok = _num(value) == _num(expected)
        else:
            self.say("  This mission is judged by what you do, not what you say.")
            return False
        if ok:
            self._complete(m)
        else:
            self._favour(-2, "Wrong. Augustus dislikes being told wrong numbers.")
        return ok

    # ================================================================ checks
    def _complete(self, m: dict) -> None:
        self.p.done.add(m["key"])
        r = m.get("reward", {})
        self.p.wealth += r.get("wealth", 0)
        self.say(f"  Mission complete: {m['title']}. Lesson: {m.get('lesson', '')}")
        if m.get("epilogue"):
            self.say(f"  {m['epilogue'].strip()}")
        self._favour(r.get("favour", 0), "Augustus is pleased.")

    def _auto_check(self) -> None:
        for m in self.missions():
            chk = m.get("check")
            if chk and self._check(chk):
                self._complete(m)

    def _check(self, chk: dict) -> bool:
        t = chk["type"]
        if t == "job_run_as_kind":
            return self.b.principal_kind(self.b.job_run_as(chk["job"])) == chk["kind"]
        if t == "table_exists":
            return self.b.table_exists(chk["table"])
        if t == "dashboard_safe":
            d = self.b.dashboard_state(chk["dashboard"])
            shared = d["acl"].get(chk["audience"], 0) >= ObjectPermission.CAN_VIEW
            return d["published"] and shared and not self._leaks(chk["dashboard"])
        raise ValueError(f"unknown check {t}")

    def _leaks(self, dashboard: str) -> list[tuple[str, str]]:
        """(viewer, object) pairs a published, embedded dashboard exposes beyond the viewer's rights."""
        d = self.b.dashboard_state(dashboard)
        if not (d["published"] and d["embed_credentials"]):
            return []
        leaks = []
        for viewer, level in d["acl"].items():
            if level < ObjectPermission.CAN_VIEW:
                continue
            for sql in d["datasets"].values():
                for m in FQN_RE.finditer(sql):
                    fqn = ".".join(_strip(x) for x in m.groups())
                    if self.b.can_select(d["publisher"], fqn) and not self.b.can_select(viewer, fqn):
                        leaks.append((viewer, fqn))
        return leaks

    # ================================================================ the year
    def end_year(self) -> None:
        if self.over:
            raise GameOver("The game is over.")
        while self.pending:
            self.say("  You gave no answer. Augustus takes silence as no.")
            self.resolve_choice(0, False)
        self.say(f"\n== The year {roman_year(self.year)} closes ==")
        if self.p.status == ACTIVE:
            self.p.wealth += self.p.income
            self._favour(self.rules.get("yearly_drift", 0), "Out of sight, out of mind.")
            for dash, d in (self.cfg.get("dashboards") or {}).items():
                if self.b.dashboard_state(dash)["publisher"] == self.p.name:
                    leaks = self._leaks(dash)
                    if leaks:
                        who = ", ".join(sorted({f"{v} saw {o}" for v, o in leaks}))
                        self._favour(self.rules["deltas"]["leak"],
                                     f"Your dashboard '{dash}' runs with your credentials: {who}. "
                                     "Like Gallus, you have put your name on what was not yours to show.")
        self._fate()
        if self.over:
            return
        if next_year(self.year) > self.cfg["end_year"]:
            self._finale()
            return
        self.year = next_year(self.year)
        self.b.set_year(self.year)
        self.p.denial_penalty, self.p.wrote_letter = 0, False
        self._begin_year()

    def _begin_year(self) -> None:
        self.say(f"\n==== {roman_year(self.year)} ====")
        self.current_events = [ev for ev in self.cfg.get("events", []) if ev["year"] == self.year]
        for ev in self.cfg.get("events", []):
            if ev["year"] == self.year:
                self.say(f"\n** {ev['title']} **\n{ev['text'].strip()}")
                for op in ev.get("ops", []):
                    self._op(op)
                if ev.get("lesson"):
                    self.say(f"  Lesson: {ev['lesson'].strip()}")
                if self.over:
                    return
        if self.p.status == ACTIVE:
            for m in self.missions():
                self.say(f"\n  Mission [{m['id']}] {m['title']}: {m['prompt'].strip()}")

    # ================================================================ fates
    def _fate(self) -> None:
        r, f = self.rules, self.p.favour
        if self.p.status == RELEGATUS:
            if f >= r["recall_at"]:
                self.b.set_active(self.princeps, self.p.name, True)
                self.p.status = ACTIVE
                self.say("  RECALLED. Your account is reactivated; every grant you held is still there.")
            return
        if self.p.status != ACTIVE:
            return
        if f < r["deport_below"]:
            self._ruin(death="maiestas" in self.p.flags)
        elif f < r["relegate_below"]:
            self.b.set_active(self.princeps, self.p.name, False)
            self.p.status = RELEGATUS
            self.say("  RELEGATIO. You are sent to the edge of the world. Your user is deactivated: "
                     "you keep your citizenship, property and grants, and can use none of them.")
        elif f < r["demote_below"] and self.p.rank > 0:
            self._demote()
        else:
            self._maybe_promote()

    def _maybe_promote(self) -> None:
        if self.p.rank + 1 >= len(self.ranks):
            return
        nxt = self.ranks[self.p.rank + 1]
        if self.year - self.p.rank_since < nxt.get("min_years_in_previous_rank", 0):
            return
        if self.p.favour >= nxt.get("promote_at", 101) and self.p.wealth >= nxt["census"]:
            cur = self.ranks[self.p.rank]
            self.b.add_member(self.princeps, nxt["group"], self.p.name)
            if nxt.get("replaces"):
                self.b.remove_member(self.princeps, cur["group"], self.p.name)
            self.p.rank += 1
            self.p.rank_since = self.year
            self.say(f"  PROMOTED to {nxt['name']}. Added to group {nxt['group']}"
                     + (f", removed from {cur['group']}." if nxt.get("replaces") else ".")
                     + " Everything granted to that group is now yours, and nothing granted"
                       " only to your old group is.")
        elif self.p.favour >= nxt.get("promote_at", 101):
            self.say(f"  Augustus would promote you, but the census for {nxt['name']} is "
                     f"{nxt['census']:,} HS.")

    def _demote(self) -> None:
        cur, low = self.ranks[self.p.rank], self.ranks[self.p.rank - 1]
        self.b.remove_member(self.princeps, cur["group"], self.p.name)
        if cur.get("replaces"):
            self.b.add_member(self.princeps, low["group"], self.p.name)
        self.p.rank -= 1
        self.p.rank_since = self.year
        self.say(f"  DEMOTED to {low['name']}. Removed from {cur['group']}; its grants are gone from you.")

    def _ruin(self, death: bool) -> None:
        name = self.p.name
        owned = self.b.owned_by(name)
        n = self.b.revoke_all(self.princeps, name)
        self.b.delete_principal(self.princeps, name)
        self._confiscate(name)
        self.p.status = MORTUUS if death else DEPORTATUS
        if death:
            self.say("  CONDEMNED for maiestas. Your user is deleted, your "
                     f"{n} grants are revoked, and {len(owned)} objects you owned pass to the fiscus.")
            self.say("  Damnatio memoriae: your statues come down and your name is chiselled off "
                     "the inscriptions. The audit log keeps every line you ever wrote.")
        else:
            self.say(f"  DEPORTATIO. Your user is deleted and {n} grants revoked. "
                     f"Your property ({len(owned)} objects) is confiscated to the fiscus.")
        self.over = True

    def _confiscate(self, name: str) -> None:
        for typ, fqn in self.b.owned_by(name):
            self.b.transfer_ownership(self.princeps, typ, fqn, self.princeps)
            self.say(f"  {typ.lower()} {fqn} now belongs to {self.princeps}.")

    def _finale(self) -> None:
        self.over = True
        self.say("\n==== Finis ====")
        self.say(self.status())
        once = [m for m in self.cfg.get("missions", []) if not m.get("repeat")]
        done = sum(1 for m in once if m["id"] in self.p.done)
        duties = sum(1 for k in self.p.done if "@" in k)
        self.say(f"Missions completed: {done}/{len(once)}; annual duties performed: {duties}")

    # ================================================================ event ops
    def _op(self, op: dict) -> None:
        kind = op["op"]
        actor = op.get("actor", self.princeps)
        try:
            if kind == "message":
                self.say(f"  {op['text']}")
            elif kind == "deactivate":
                self.b.set_active(actor, op["principal"], False)
                self.say(f"  [{op['principal']} deactivated]")
            elif kind == "activate":
                self.b.set_active(actor, op["principal"], True)
                self.say(f"  [{op['principal']} reactivated]")
            elif kind == "delete":
                self.b.delete_principal(actor, op["principal"])
                self.say(f"  [{op['principal']} deleted]")
            elif kind == "confiscate":
                self._confiscate(op["principal"])
            elif kind == "add_member":
                self.b.add_member(actor, op["group"], op["principal"])
            elif kind == "remove_member":
                self.b.remove_member(actor, op["group"], op["principal"])
                self.say(f"  [{op['principal']} removed from {op['group']}]")
            elif kind == "set_admin":
                self.b.set_admin(actor, op["principal"], op.get("admin", True))
                self.say(f"  [{op['principal']} {'is now' if op.get('admin', True) else 'is no longer'} a metastore admin]")
            elif kind == "grant":
                self.b.grant(actor, Privilege.parse(op["privilege"]), op["type"], op["object"], op["principal"])
                self.say(f"  [GRANT {op['privilege']} ON {op['type']} {op['object']} TO {op['principal']}]")
            elif kind == "revoke":
                self.b.revoke(actor, Privilege.parse(op["privilege"]), op["type"], op["object"], op["principal"])
                self.say(f"  [REVOKE {op['privilege']} ON {op['type']} {op['object']} FROM {op['principal']}]")
            elif kind == "transfer":
                self.b.transfer_ownership(actor, op["type"], op["object"], op["owner"])
                self.say(f"  [{op['object']} now owned by {op['owner']}]")
            elif kind == "sql":
                self.say(f"  [{actor}: {op['statement']}]")
                self.b.sql(actor, op["statement"])
            elif kind == "run_job":
                try:
                    self.b.run_job(actor, op["job"])
                    out = op["success"]
                except PermissionDenied as e:
                    self.say(f"  {e}")
                    out = op["failure"]
                self._favour(out.get("favour", 0), out.get("text", ""))
            elif kind == "choice":
                if self.p.status != ACTIVE:
                    for sub in op["if_no"]:
                        self._op(sub)
                elif self.chooser is None:
                    self.pending.append(op)
                    self.say(f"  ? {op['prompt']}")
                else:
                    yes = self.chooser(op["prompt"])
                    for sub in op["if_yes" if yes else "if_no"]:
                        self._op(sub)
            elif kind == "if_grant":
                if self.b.has_grant(op["principal"], Privilege.parse(op["privilege"]), op["object"]):
                    for sub in op["then"]:
                        self._op(sub)
            elif kind == "favour":
                self._favour(op["delta"], op.get("text", ""))
            elif kind == "flag":
                self.p.flags.add(op["name"])
            elif kind == "succession":
                heirs = self.b.admins() - {self.gm, self.princeps}
                if heirs:
                    self.princeps = sorted(heirs)[0]
                    self.say(f"  The metastore passes to {self.princeps}. The principate survives.")
                else:
                    self.say("  No admin remains. Nobody can grant, revoke or recover anything. "
                             "The Republic was never this fragile.")
                orphans = self.b.owned_by(self.cfg["princeps"])
                if orphans:
                    self.say(f"  {len(orphans)} objects are still owned by a deleted principal: "
                             + ", ".join(f for _, f in orphans))
            else:
                raise ValueError(f"unknown op {kind}")
        except PermissionDenied as e:
            self.say(f"  (event step '{kind}' failed: {e})")


def _num(v) -> Optional[float]:
    if v is None:
        return None
    try:
        return float(re.sub(r"[,_\s]", "", str(v)))
    except ValueError:
        return None
