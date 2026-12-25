"""Human nature, the same in any world: how well people keep accounts, how rational they are, the drive
that rises when something happens and fades, long-run wishes that change when met, and temperament
that grows out of nature and upbringing.

Nothing here names grain, villages or immortals. A setting supplies a Skin: its trait words, which of
its events stir people and how much, how its wishes are judged met, and what marks a childhood leaves."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Callable

from .. import cal
from ..db import jdump

DRIVE_DECAY = 0.85


@dataclass
class Skin:
    numerate: set[str]                  # traits of people who keep careful accounts
    innumerate: set[str]                # traits of people who tend to be muddled
    steady: set[str]                    # traits that make for level-headed choices
    rash: set[str]                      # traits that make for impulsive ones
    drive_events: dict[str, tuple[str, int]]          # event kind -> (who is stirred, how much)
    goal_checks: dict[str, Callable] = field(default_factory=dict)   # goal type -> fn(w, person, goal)
    new_want: Callable | None = None    # fn(w, person, old_want, rng) -> new want
    goal_failed: dict[str, Callable] = field(default_factory=dict)  # goal type -> fn(w, person, goal): out of reach
    give_up_years: int = 10             # a wish with no way to tell it is met is let go after this many years
    childhood_marks: Callable | None = None           # fn(w, person, rng) -> (traits to add, schooled)
    drift_rules: list[tuple[str, int, str]] = field(default_factory=list)  # (event kind, times a year, trait)


# ---- money sense and rationality ---------------------------------------------------------

def numeracy_from(traits: list[str], rng, skin: Skin) -> int:
    """2: knows every coin; 1: knows roughly; 0: muddled."""
    if skin.numerate & set(traits):
        return 2
    if skin.innumerate & set(traits):
        return 0 if rng.random() < 0.6 else 1
    return 1 if rng.random() < 0.75 else (2 if rng.random() < 0.5 else 0)


def rationality_from(traits: list[str], rng, skin: Skin) -> int:
    """Percent of the time someone acts in their own clear interest. Most people are mostly rational,
    a few always are, and some lapse often, by different amounts."""
    t = set(traits)
    if skin.steady & t and not skin.rash & t and rng.random() < 0.5:
        return 100
    base = rng.randint(82, 96) - 6 * len(skin.rash & t) + 3 * len(skin.steady & t)
    return max(55, min(100, base))


def lapses(w, person, *tag) -> bool:
    """Does this person act on impulse this time, against their own clear interest?"""
    return w.rng("lapse", person["id"], w.turn, *tag).random() * 100 >= person["rationality"]


def money_sense_text(p) -> str:
    acc = {2: "算账一笔一笔很清楚", 1: "家里的账大概有数，细处记不清",
           0: "算账稀里糊涂，常弄不清欠了多少、该先还哪笔"}[p["numeracy"]]
    r = p["rationality"]
    mind = ("做事向来有分寸，从不意气用事" if r >= 100 else "大多时候拿得定主意，偶尔也会一时糊涂" if r >= 88
            else "时常凭一时性子做事，事后才后悔" if r >= 75 else "常常不顾后果，想到什么做什么")
    return f"{acc}；{mind}"


def init_people(w, skin: Skin) -> None:
    for p in w.con.execute("SELECT * FROM people ORDER BY id").fetchall():
        rng = w.rng("mind", p["id"])
        traits = json.loads(p["traits"])
        w.con.execute("UPDATE people SET numeracy = ?, rationality = ? WHERE id = ?",
                      (numeracy_from(traits, rng, skin), rationality_from(traits, rng, skin), p["id"]))


# ---- drive -----------------------------------------------------------------------------------

def drive_label(d: int) -> str:
    return "心气平和" if d <= 20 else "心里憋着事" if d <= 50 else "憋着一股劲，容易冲动"


def decay_drive(w) -> None:
    w.con.execute("UPDATE people SET drive = CAST(drive * ? AS INTEGER) WHERE alive = 1 AND drive > 0",
                  (DRIVE_DECAY,))


def stir(w, skin: Skin, who_of: Callable) -> None:
    """Raise the drive of whoever this turn's events touched; who_of(event, role) names them."""
    for e in w.con.execute("SELECT * FROM events WHERE turn = ? ORDER BY id", (w.turn,)).fetchall():
        rule = skin.drive_events.get(e["kind"])
        if not rule:
            continue
        role, amount = rule
        for pid in sorted(set(who_of(e, role))):
            if w.is_person(pid):
                w.con.execute("UPDATE people SET drive = min(100, drive + ?) WHERE id = ? AND alive = 1",
                              (amount, pid))


# ---- wishes -----------------------------------------------------------------------------------

def wishes_met(w, skin: Skin) -> None:
    """A long-run wish stays until it is met; then the person takes up a new one. A wish already met when it
    was taken does not count until it has been out of reach and met again. A wish that has become impossible
    is let go, and so, after enough years, is one nothing in the world can tell is met."""
    from .. import cal
    year_end = cal.tiy(w.turn) == cal.TURNS_PER_YEAR
    give_up = w.cfg.get("tunables", {}).get("wants", {}).get("give_up_years", skin.give_up_years)
    for p in w.people():
        want = json.loads(p["want"])
        goal = want.get("goal", {})
        check = skin.goal_checks.get(goal.get("type"))
        met = bool(check and check(w, p, goal))
        if "start_met" not in want:
            want.update(start_met=met, since=w.turn)
            w.con.execute("UPDATE people SET want = ? WHERE id = ?", (jdump(want), p["id"]))
            continue
        if want["start_met"]:
            if not met:
                want["start_met"] = False
                w.con.execute("UPDATE people SET want = ? WHERE id = ?", (jdump(want), p["id"]))
            continue
        failed = skin.goal_failed.get(goal.get("type"))
        why = None
        if met:
            why = "met"
        elif failed and failed(w, p, goal):
            why = "failed"
        elif not check and year_end and not w.is_child(p) and (w.turn - want["since"]) >= give_up * cal.TURNS_PER_YEAR \
                and w.rng("giveup", p["id"], w.turn).random() < 0.3:
            why = "gave_up"
        if why is None or skin.new_want is None:
            continue
        new = skin.new_want(w, p, want, w.rng("newwant", p["id"], w.turn))
        new["was"] = want.get("text")
        new.update(start_met=bool(skin.goal_checks.get(new["goal"]["type"], lambda *_: False)(w, p, new["goal"])),
                   since=w.turn)
        if why == "met":
            w.con.execute("UPDATE people SET want = ?, drive = min(100, drive + 10) WHERE id = ?",
                          (jdump(new), p["id"]))
            w.event("want_met", f"{p['name']}了了一桩心愿（{want.get('text')}），如今想的是{new['text']}。",
                    causes=[w.turn_event()], actors=[p["id"]], important=True)
        else:
            w.con.execute("UPDATE people SET want = ? WHERE id = ?", (jdump(new), p["id"]))
            how = "眼看是成不了了" if why == "failed" else "盼了多年没有着落，慢慢放下了"
            w.event("want_dropped", f"{p['name']}的心愿（{want.get('text')}）{how}，如今想的是{new['text']}。",
                    causes=[w.turn_event()], actors=[p["id"]], important=True)


# ---- temperament -------------------------------------------------------------------------------

def shape_child(w, skin: Skin, pid: str) -> list[str]:
    """When a child comes of age, upbringing marks the temperament, and money sense comes partly from
    the parents and partly from how the child grew up."""
    p = w.person(pid)
    rng = w.rng("upbringing", pid)
    traits = json.loads(p["traits"])
    marks, schooled, poor = skin.childhood_marks(w, p, rng) if skin.childhood_marks else ([], False, False)
    for m in marks:
        if m not in traits:
            traits.append(m)
    traits = traits[:5]
    parents = [w.person(x) for x in (p["father"], p["mother"]) if x]
    num = max([q["numeracy"] for q in parents] or [1])
    if rng.random() < 0.3:
        num = max(0, num - 1)
    if schooled or (poor and rng.random() < 0.4):
        num = min(2, num + 1)
    if skin.numerate & set(traits):
        num = 2
    w.con.execute("UPDATE people SET traits = ?, numeracy = ?, rationality = ? WHERE id = ?",
                  (jdump(traits), num, rationality_from(traits, rng, skin), pid))
    return marks


def temper_drift(w, skin: Skin) -> None:
    """Once a year, what someone went through may change them a little."""
    lo, hi = w.turn - cal.TURNS_PER_YEAR + 1, w.turn
    for p in w.people():
        if w.is_child(p):
            continue
        rng = w.rng("drift", p["id"], w.turn)
        traits = json.loads(p["traits"])
        for kind, times, trait in skin.drift_rules:
            n = w.con.execute("SELECT COUNT(*) FROM events WHERE kind = ? AND turn BETWEEN ? AND ? AND actors LIKE ?",
                              (kind, lo, hi, f'%"{p["id"]}"%')).fetchone()[0]
            from ..life import CLASHES
            clash = any(c <= set(traits) | {trait} for c in CLASHES)  # no 心软 on top of 吝啬 and the like
            if n >= times and trait not in traits and not clash and rng.random() < 0.3:
                traits.append(trait)
                if len(traits) > 5:
                    traits.pop(0)
                bg = json.loads(p["background"] or "{}")
                bg["temper"] = (bg.get("temper", "") + f"；{cal.year_name(cal.year_of(w.turn))}后添了{trait}的性子").lstrip("；")
                w.con.execute("UPDATE people SET traits = ?, background = ? WHERE id = ?",
                              (jdump(traits), jdump(bg), p["id"]))
                break
