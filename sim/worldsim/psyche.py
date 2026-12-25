"""The mountain village's skin over the human-nature layer (nature/mind.py): its trait words, which of
its events stir people, how its wishes count as met, and what a village childhood leaves behind."""

from __future__ import annotations

import json

from . import cal
from .nature import mind
from .state import World


def _money_enough(w, p, goal):
    enough = w.account(p["household"])["money"] >= goal.get("value", 10 ** 9)
    if goal.get("then") == "married" and w.cfg.get("architecture", 1) >= 2:
        return enough and bool(p["spouse"])  # saving for a bride is done only once she is home
    return enough


def _debt_free(w, p, goal):
    if w.con.execute("SELECT 1 FROM debts WHERE borrower = ? AND status IN ('open','overdue')",
                     (p["household"],)).fetchone():
        return False
    had = w.con.execute("SELECT 1 FROM debts WHERE borrower = ?", (p["household"],)).fetchone()
    return had is not None


def _knows(w, p, goal):
    return w.knows(p["id"], goal.get("fact"))


def _married(w, p, goal):
    return p["spouse"] is not None


def _married_to(w, p, goal):
    return p["spouse"] == goal.get("person")


def _married_to_failed(w, p, goal):
    q = w.person(goal["person"]) if w.is_person(goal.get("person")) else None
    return q is None or not q["alive"] or (q["spouse"] is not None and q["spouse"] != p["id"]) \
        or (p["spouse"] is not None and p["spouse"] != goal["person"])


def _person_married(w, p, goal):
    q = w.person(goal["person"]) if w.is_person(goal.get("person")) else None
    return bool(q and q["spouse"])


def _person_gone(w, p, goal):
    q = w.person(goal["person"]) if w.is_person(goal.get("person")) else None
    return q is None or not q["alive"]


def _food_secure(w, p, goal):
    """Through a whole year without the household going hungry, and food in store for the winter."""
    if cal.tiy(w.turn) != cal.TURNS_PER_YEAR:
        return False
    members = [m["id"] for m in w.members(p["household"])]
    start = w.turn - cal.TURNS_PER_YEAR
    hungry = any(w.con.execute("SELECT 1 FROM events WHERE kind = 'hunger' AND turn > ? AND actors LIKE ? LIMIT 1",
                               (start, f'%"{m}"%')).fetchone() for m in members)
    return not hungry and w.account(p["household"])["food"] >= w.household_need(p["household"]) * goal.get("turns", 9)


def _loans_collected(w, p, goal):
    """After the autumn: this year's loans are back with interest, and the granary holds enough."""
    if cal.tiy(w.turn) < goal.get("after_tiy", 27):
        return False
    aid = p["household"]
    year_start = w.turn - cal.tiy(w.turn)
    if w.con.execute("SELECT 1 FROM debts WHERE lender = ? AND status IN ('open','overdue') AND due <= ?",
                     (aid, w.turn)).fetchone():
        return False
    if not w.con.execute("SELECT 1 FROM debts WHERE lender = ? AND status = 'paid' AND created_turn > ? - 36",
                         (aid, year_start)).fetchone():
        return False
    return w.account(aid)["food"] >= goal.get("food", 0)


def _went_out(w, p, goal):
    # Going out to work or to sit the exams counts; a trip to the town to carry rice back does not.
    kinds = ("外出做工", "赶考") if w.cfg.get("architecture", 1) >= 2 else ("外出做工", "出山买粮", "赶考")
    return w.con.execute(f"SELECT 1 FROM ventures WHERE person = ? AND kind IN ({','.join('?' * len(kinds))}) "
                         "AND status IN ('back','done')", (p["id"], *kinds)).fetchone() is not None


def _respected(w, p, goal):
    if set(json.loads(p["traits"])) & {"秀才", "有虚衔"}:
        return True
    rows = w.con.execute("SELECT trust FROM relationships r JOIN people q ON q.id = r.a "
                         "WHERE r.b = ? AND q.alive = 1", (p["id"],)).fetchall()
    return len(rows) >= 5 and sum(r[0] for r in rows) / len(rows) >= goal.get("trust", 35)


def _headman(w, p, goal):
    return p["id"] in json.loads(w.account("h_yicang")["controllers"])


def _schooled(w, p, goal):
    who = goal.get("person") or p["id"]
    return w.con.execute("SELECT 1 FROM events WHERE kind = 'school' AND actors LIKE ? LIMIT 1",
                         (f'%"{who}"%',)).fetchone() is not None


def _parents(w, p):
    return [w.person(p[k]) for k in ("father", "mother") if p[k] and w.is_person(p[k])]


def _parents_cared(w, p, goal):
    """A parent lived out their years to die old, at home."""
    return any(not q["alive"] and q["death_cause"] == "老死" for q in _parents(w, p))


def _parents_lost(w, p, goal):
    ps = _parents(w, p)
    return not ps or all(not q["alive"] and q["death_cause"] != "老死" for q in ps)


def want_tun(w: World) -> dict:
    return w.cfg.get("tunables", {}).get("wants", {})


def _declined(w: World, pid: str) -> dict:
    return (w.ws("declined", {}) or {}).get(pid, {})


def note_decision(w: World, pid: str, fork: str | None, action: str) -> None:
    """Count the times a person answered a fork about a wish with a no (asked about leaving, stayed)."""
    if not fork:
        return
    for cat, rule in want_tun(w).get("declined", {}).items():
        if cat.startswith("_") or not any(fork.startswith(f) for f in rule["forks"]):
            continue
        if action not in rule["yes"]:
            seen = w.ws("declined", {}) or {}
            seen.setdefault(pid, {})[cat] = seen.get(pid, {}).get(cat, 0) + 1
            w.set_ws("declined", seen)


def want_weight(w: World, p, cat: str) -> float:
    """How likely a person is to take up a wish of this kind, from temperament, age and standing."""
    t = want_tun(w)
    weight = t.get("base", 10)
    for trait in json.loads(p["traits"]):
        weight += t.get("traits", {}).get(cat, {}).get(trait, 0)
    old_age = t.get("old_age", {}).get(cat)
    if old_age and p["age"] > old_age["over"]:
        weight *= old_age["factor"]
    weight += t.get("origin", {}).get(cat, {}).get(p["origin"], 0)
    # Where someone came from: those who fled into the valley, or married into it, seldom long to leave it.
    origin = p["origin"]
    if t.get("wives_as_married_in") and p["gender"] == "F" and p["spouse"]:
        origin = "married_in"  # any wife, married in from outside or within the village
    weight *= t.get("origin_factor", {}).get(cat, {}).get(origin, 1.0)
    never = t.get("never", {})
    if cat == "love" and any(k in p["job"] for k in never.get("love_jobs", [])):
        return 0  # those who have left the world do not seek a match
    if never.get(cat, {}).get("over") is not None and p["age"] > never[cat]["over"]:
        return 0
    if cat == "money" and never.get("money_rich") and w.account(p["household"])["money"] >= never["money_rich"]:
        return 0  # a household already this rich does not dream of saving for a house
    damp = t.get("popular_damp", 0)
    if damp:
        # A wish many in the village already hold is a little less likely to be taken up again.
        same = sum(1 for q in w.people() if q["id"] != p["id"] and not w.is_child(q)
                   and json.loads(q["want"]).get("category") == cat)
        weight /= 1 + damp * same
    if cat == "family" and not any(p[k] and w.person(p[k])["alive"] for k in ("father", "mother")):
        return 0
    if _declined(w, p["id"]).get(cat, 0) >= t.get("declined_limit", 2):
        return 0
    floor = 0 if old_age and p["age"] > old_age["over"] and old_age["factor"] == 0 else t.get("min", 1)
    rare = t.get("rare", {}).get(cat)
    if rare and w.account(p["household"])["money"] >= rare.get("money_over", 10 ** 9):
        return max(floor, weight) * rare.get("factor", 1.0)  # a rich house seldom worries about bread
    return max(floor, weight)


def fitting_want(w, p, rng, exclude=()) -> dict:
    """A first wish for someone grown, weighted by their temper, age and standing."""
    from .life import WANTS
    options = [x for x in WANTS if x[1] not in exclude and x[2]["type"] != "debt_free"]
    weights = [want_weight(w, p, x[1]) for x in options]
    text, cat, goal = rng.choices(options, weights if any(weights) else None)[0]
    if goal["type"] == "money_at_least":
        goal = {"type": "money_at_least", "value": max(goal["value"], w.account(p["household"])["money"] * 2)}
    return {"text": text, "category": cat, "goal": goal}


def _new_want(w, p, old, rng):
    from .life import WANTS
    in_debt = w.con.execute("SELECT 1 FROM debts WHERE borrower = ? AND status IN ('open','overdue')",
                            (p["household"],)).fetchone()
    old_text = old.get("text") or ""
    near = want_tun(w).get("no_near_repeat") and w.cfg.get("architecture", 1) >= 2
    options = [x for x in WANTS if x[1] != old.get("category") and x[0] != old.get("text")
               and not (near and old_text and (x[0] in old_text or old_text in x[0]))
               and (x[2]["type"] != "married" or not p["spouse"])
               and (x[2]["type"] != "debt_free" or in_debt)]
    weights = [want_weight(w, p, x[1]) for x in options]
    if not any(weights):
        weights = [1] * len(options)
    text, cat, goal = rng.choices(options, weights)[0]
    if goal["type"] == "money_at_least":
        goal = {"type": "money_at_least", "value": max(goal["value"], w.account(p["household"])["money"] * 2)}
    return {"text": text, "category": cat, "goal": goal}


def _childhood(w, p, rng):
    def count(kind):
        return w.con.execute("SELECT COUNT(*) FROM events WHERE kind = ? AND actors LIKE ?",
                             (kind, f'%"{p["id"]}"%')).fetchone()[0]
    marks = []
    poor = w.account(p["household"])["money"] < 500
    if count("hunger") >= 6:
        marks.append("坚韧" if rng.random() < 0.5 else "节俭")
    if any(p[k] and not w.person(p[k])["alive"] for k in ("father", "mother")):
        marks.append("沉默" if rng.random() < 0.5 else "好强")
    if poor and rng.random() < 0.5:
        marks.append("节俭")
    schooled = count("school") >= 3
    if schooled:
        marks.append("识字")
    return marks, schooled, poor


SKIN = mind.Skin(
    numerate={"精明", "识字", "节俭", "吝啬", "贪财", "谨慎", "心细", "秀才"},
    innumerate={"爱幻想", "贪嘴", "直爽", "胆大", "心野", "好客", "爱说笑"},
    steady={"谨慎", "精明", "节俭", "沉默", "坚韧", "吝啬", "心细"},
    rash={"胆大", "好面子", "嘴快", "倔强", "心野", "爱幻想", "泼辣", "贪嘴"},
    drive_events={"death": ("kin", 40), "press": ("borrower", 30), "refused": ("asker", 8),
                  "hunger": ("actors", 6), "spread": ("subject", 25), "expose": ("subject", 35),
                  "marriage": ("actors", 15), "venture": ("actors", 20), "hire": ("actors", 10),
                  "rebut": ("actors", 10), "distort": ("subject", 15)},
    goal_checks={"money_at_least": _money_enough, "debt_free": _debt_free, "know_fact": _knows,
                 "married": _married, "married_to": _married_to, "person_married": _person_married,
                 "food_secure": _food_secure, "loans_collected": _loans_collected, "went_out": _went_out,
                 "respected": _respected, "headman": _headman, "schooled": _schooled,
                 "parents_cared": _parents_cared},
    goal_failed={"married_to": _married_to_failed, "person_married": _person_gone, "parents_cared": _parents_lost},
    new_want=_new_want,
    childhood_marks=_childhood,
    drift_rules=[("hunger", 6, "节俭"), ("help", 5, "重义"), ("refused", 5, "记仇"), ("give", 5, "心软")],
)

MOUTHY = {"嘴快", "泼辣", "爱说笑"}
# How a story grows when the village retells it.
EMBELLISHMENTS = ["，听说还不止一回", "，据说是故意的", "，连族长都知道了", "，背地里还骂了人",
                  "，有人亲眼看见的", "，家里人也都晓得"]


def init_people(w: World) -> None:
    mind.init_people(w, SKIN)


def start_of_turn(w: World) -> None:
    mind.decay_drive(w)


def _who(w: World, e, role: str) -> list[str]:
    from .life import kin
    actors = json.loads(e["actors"] or "[]")
    if role == "actors":
        return actors
    if role == "asker":
        return actors[:1]
    if role == "borrower":
        return actors[1:] or actors
    if role == "kin" and actors and w.is_person(actors[0]):
        dead = actors[0]
        return sum(kin(w, dead).values(), []) + [m["id"] for m in w.members(w.person(dead)["household"])]
    if role == "subject":
        fid = json.loads(e["data"] or "{}").get("fact")
        f = w.fact(fid) if fid else None
        return [f["subject"]] if f and f["subject"] else []
    return []


def end_of_turn(w: World) -> None:
    mind.stir(w, SKIN, lambda e, role: _who(w, e, role))
    mind.wishes_met(w, SKIN)
    if cal.tiy(w.turn) == cal.TURNS_PER_YEAR:
        mind.temper_drift(w, SKIN)


def shape_child(w: World, pid: str) -> list[str]:
    return mind.shape_child(w, SKIN, pid)


def plan_text(w: World, p) -> str:
    """What the person means to do about now, from their situation (not stored)."""
    acc = w.account(p["household"])
    if p["hunger"] or acc["food"] < w.household_need(p["household"]):
        return "先给家里弄到口粮"
    due = w.con.execute("SELECT * FROM debts WHERE borrower = ? AND status IN ('open','overdue') ORDER BY due",
                        (p["household"],)).fetchone()
    if due and (due["status"] == "overdue" or due["due"] - w.turn <= 3):
        return f"凑钱还债（债务编号 {due['id']}）"
    if any(m["sick"] for m in w.members(p["household"])):
        return "给家里的病人请郎中"
    want = json.loads(p["want"])
    if want.get("category") == "love" and not p["spouse"]:
        return "托人说一门亲事"
    return f"照着心愿慢慢来：{want.get('text', '')}"
