"""The mountain village's skin over the human-nature layer (nature/mind.py): its trait words, which of
its events stir people, how its wishes count as met, and what a village childhood leaves behind."""

from __future__ import annotations

import json

from . import cal
from .nature import mind
from .state import World


def _money_enough(w, p, goal):
    return w.account(p["household"])["money"] >= goal.get("value", 10 ** 9)


def _debt_free(w, p, goal):
    if w.con.execute("SELECT 1 FROM debts WHERE borrower = ? AND status IN ('open','overdue')",
                     (p["household"],)).fetchone():
        return False
    had = w.con.execute("SELECT 1 FROM debts WHERE borrower = ?", (p["household"],)).fetchone()
    return had is not None


def _knows(w, p, goal):
    return w.knows(p["id"], goal.get("fact"))


def _new_want(w, p, old, rng):
    from .life import WANTS
    in_debt = w.con.execute("SELECT 1 FROM debts WHERE borrower = ? AND status IN ('open','overdue')",
                            (p["household"],)).fetchone()
    options = [x for x in WANTS if x[1] != old.get("category") and x[2]["type"] != "married"
               and (x[2]["type"] != "debt_free" or in_debt)]
    text, cat, goal = rng.choice(options)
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
    goal_checks={"money_at_least": _money_enough, "debt_free": _debt_free, "know_fact": _knows},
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
