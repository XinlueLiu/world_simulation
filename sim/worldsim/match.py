"""Refused matches and second proposals.

When a proposal is turned down, the village remembers who turned it down, when and why. If the same two
people are matched again later, by the matchmaker in the marriage season or by a new proposal, code does
not decide: the one who refused gets a fork, with the old reason and what has changed since, and their own
answer (the model's, for a fork worth asking) decides it.
"""
from __future__ import annotations

from . import cal
from .state import World

WAIT_TURNS = 3   # how long a second proposal waits for an answer before it lapses


def pair(a: str, b: str) -> str:
    return "|".join(sorted((a, b)))


def _situation(w: World, a: str, b: str) -> dict:
    pa, pb = w.person(a), w.person(b)
    return {"ages": {a: pa["age"], b: pb["age"]},
            "money": {a: w.account(pa["household"])["money"], b: w.account(pb["household"])["money"]},
            "want": {x: w.want(x).get("text", "") for x in (a, b)}}


def refusal(w: World, a: str, b: str) -> dict | None:
    return (w.ws("refusals", {}) or {}).get(pair(a, b))


def remember_refusal(w: World, asker: str, target: str, by: str, reason: str) -> None:
    refusals = w.ws("refusals", {}) or {}
    refusals[pair(asker, target)] = {"turn": w.turn, "asker": asker, "target": target, "by": by,
                                     "reason": reason, "then": _situation(w, asker, target)}
    w.set_ws("refusals", refusals)


def pending(w: World) -> dict:
    return w.ws("reproposals", {}) or {}


def ask_again(w: World, asker: str, target: str, how: str, causes) -> int | None:
    """The same two people are matched again: put it to whoever refused last time."""
    r = refusal(w, asker, target)
    waiting = pending(w)
    if r is None or r["by"] in waiting or not w.person(r["by"])["alive"]:
        return None
    man, woman = (asker, target)
    if w.cfg.get("architecture", 1) >= 2 and w.person(asker)["gender"] != "M":
        man, woman = target, asker  # it is the man's family that sends the matchmaker
    ev = w.event("repropose", f"{w.name(man)}家又托人向{w.name(woman)}家提亲（{how}），等对方回话。",
                 causes=causes, actors=[asker, target], important=True)
    waiting[r["by"]] = {"asker": asker, "target": target, "turn": w.turn, "how": how, "event": ev}
    w.set_ws("reproposals", waiting)
    return ev


def fork_for(w: World, pid: str) -> str | None:
    p = pending(w).get(pid)
    if not p:
        return None
    r = refusal(w, p["asker"], p["target"])
    asker, target = p["asker"], p["target"]
    other = asker if pid != asker else target
    then, now = r["then"], _situation(w, asker, target)
    who = "你" if pid == target else w.name(target)
    changes = []
    for x in (asker, target):
        name = "你" if x == pid else w.name(x)
        if now["money"][x] != then["money"][x]:
            changes.append(f"{name}家的钱从{then['money'][x]}文到了{now['money'][x]}文")
        if now["want"][x] != then["want"][x]:
            changes.append(f"{name}的心愿从“{then['want'][x]}”变成了“{now['want'][x]}”")
    years = cal.year_of(w.turn) - cal.year_of(r["turn"])
    if w.cfg.get("architecture", 1) >= 2:
        # It is the man's family that sends the matchmaker, whoever asked first.
        man, woman = (asker, target) if w.person(asker)["gender"] == "M" else (target, asker)
        head = f"又有人来提亲：{w.name(man)}家托人向{'你' if woman == pid else w.name(woman)}家提亲。"
    else:
        head = f"又有人来提亲：{w.name(asker)}家托人向{who}提亲。"
    return (f"{head}{cal.label(r['turn'])}你回绝过这门亲，"
            f"当时的理由：{r['reason']}。这{max(years, 0) or '不到一'}年里："
            + ("；".join(changes) if changes else "两家的境况没有什么变化")
            + f"。{w.name(other)}如今{now['ages'][other]}岁。答应还是回绝，由你拿主意")


def answer(w: World, pid: str, accept: bool, reason: str, d=None, causes=None) -> int:
    from .life import marry
    waiting = pending(w)
    p = waiting.pop(pid)
    w.set_ws("reproposals", waiting)
    asker, target = p["asker"], p["target"]
    causes = (causes or []) + [p["event"]]
    if accept:
        groom, bride = (asker, target) if w.person(asker)["gender"] == "M" else (target, asker)
        price = w.cfg["life"]["bride_price"]
        if w.account(w.person(groom)["household"])["money"] < price:
            return w.event("marriage_delay", f"{w.name(pid)}这回点了头，可男家凑不齐彩礼，婚事拖了下来。",
                           causes=causes, decision=d, actors=[asker, target], important=True)
        refusals = w.ws("refusals", {}) or {}
        refusals.pop(pair(asker, target), None)
        w.set_ws("refusals", refusals)
        return marry(w, groom, bride, causes, decision=d, how="再提亲")
    remember_refusal(w, asker, target, pid, reason)
    return w.event("refused", f"{w.name(pid)}又一次回绝了{w.name(asker)}家的提亲：{reason}。", causes=causes,
                   decision=d, actors=[pid, asker, target], important=True)


def lapse(w: World) -> None:
    """A second proposal nobody answered lapses; the old refusal stands."""
    waiting = pending(w)
    for pid in sorted(waiting):
        p = waiting[pid]
        alive = all(w.person(x)["alive"] for x in (pid, p["asker"], p["target"]))
        if not alive or w.turn - p["turn"] >= WAIT_TURNS:
            waiting.pop(pid)
            if alive:
                w.event("refused", f"{w.name(p['asker'])}家又来提亲，{w.name(pid)}没有回话，这门亲又搁下了。",
                        causes=[w.turn_event(), p["event"]], actors=[pid, p["asker"], p["target"]])
    w.set_ws("reproposals", waiting)
