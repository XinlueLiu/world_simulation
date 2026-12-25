"""The village's law: a few plain rules in the world's village_rules.json, applied by the clan elder in the
ancestral hall. Code applies a rule when one covers the case; when none does (the offender is of the elder's
own household, so he cannot judge it), the next eldest clansman is asked, as a fork. Petty theft also lives
here: a person whose temper runs that way, and more so when hungry, sometimes takes from a neighbour."""
from __future__ import annotations

import json

from . import cal
from .state import World, floor1


def rules(w: World) -> dict:
    return w.cfg.get("village_rules") or {}


def offences(w: World, pid: str, kind: str) -> int:
    return (w.ws("offences", {}) or {}).get(pid, {}).get(kind, 0)


def _count(w: World, pid: str, kind: str) -> int:
    seen = w.ws("offences", {}) or {}
    seen.setdefault(pid, {})[kind] = seen.get(pid, {}).get(kind, 0) + 1
    w.set_ws("offences", seen)
    return seen[pid][kind]


def judge_elder(w: World, offender: str) -> str | None:
    """Who judges: the headman, unless the offender is of his household; then the eldest other clansman."""
    from . import refugee
    head = refugee.headman(w)
    if head and w.person(head)["household"] != w.person(offender)["household"]:
        return head
    men = [p for p in w.people() if p["gender"] == "M" and p["age"] >= 40 and p["origin"] == "seed"
           and p["household"] != w.person(offender)["household"]]
    men.sort(key=lambda p: (-p["age"], p["id"]))
    return men[0]["id"] if men else None


def judge(w: World, kind: str, offender: str, victim_household: str | None, cause: int, stolen: dict | None = None
          ) -> int | None:
    """Apply the rule for this offence, or put the case to an elder when the rule cannot be applied."""
    r = rules(w).get(kind)
    elder = judge_elder(w, offender)
    if not r or elder is None:
        return None
    from . import refugee
    if elder != refugee.headman(w):
        cases = w.ws("cases", {}) or {}
        cases[elder] = {"kind": kind, "offender": offender, "victim": victim_household, "turn": w.turn,
                        "event": cause, "stolen": stolen or {}}
        w.set_ws("cases", cases)
        return w.event("case", f"{w.name(offender)}犯了村规（{r['name']}），是族长自家人，族长不便判，"
                       f"交给{w.name(elder)}来断。", causes=[cause], actors=[offender, elder], important=True)
    return punish(w, kind, offender, victim_household, cause, elder, stolen or {})


def punish(w: World, kind: str, offender: str, victim_household: str | None, cause: int, elder: str,
           stolen: dict, level: str | None = None) -> int:
    """Carry out the rule (or the level an elder chose: 从轻, 罚钱, 责打, 逐出)."""
    r = rules(w)[kind]
    n = _count(w, offender, kind)
    p = w.person(offender)
    aid = p["household"]
    done = []
    if stolen and victim_household and kind != "seize_famine":
        food = min(stolen.get("food", 0), w.account(aid)["food"])
        money = min(stolen.get("money", 0), w.account(aid)["money"])
        if food or money:
            w.transfer(aid, victim_household, food=floor1(food), money=int(money))
            done.append("退还原物")
    if level is None:
        beat = r.get("beat") or n >= r.get("beat_from", 99)
        expel = r.get("expel") or n >= r.get("expel_from", 99)
        fine = r.get("fine", 0)
    else:
        beat, expel = level in ("责打", "逐出"), level == "逐出"
        fine = 0 if level == "从轻" else r.get("fine", 0) or 200
    if fine:
        pay = min(fine, w.account(aid)["money"])
        if pay:
            w.transfer(aid, "h_yicang", money=pay)
            done.append(f"罚钱{cal.cn_num(pay)}文入祠堂")
    if kind == "seize_famine" and level is None:
        done.append("在祠堂前罚跪")
    if beat:
        w.con.execute("UPDATE people SET sick = 1 WHERE id = ?", (offender,))
        done.append("在祠堂前责打二十板")
    if level == "从轻":
        done.append("当众训斥一顿")
    text = f"{w.name(elder)}在祠堂按村规（{r['name']}）处置{w.name(offender)}：" + "，".join(done or ["记下一次"])
    if expel:
        text += "，并逐出宗族，离村而去"
    ev = w.event("punish", text + "。", causes=[cause], actors=[offender, elder], important=True,
                 data={"kind": kind, "count": n, "level": level, "beat": bool(beat), "expel": bool(expel)})
    w.new_fact("deed", f"{w.name(offender)}犯村规（{r['name']}）受了罚", subject=offender, harm_to=offender,
               spread=0.6, source_event=ev)
    if expel:
        _leave(w, offender, ev)
    return ev


def _leave(w: World, pid: str, cause: int) -> None:
    """Someone driven out of the clan walks out of the valley; a household left with nobody closes, its land
    going to the clan's hall."""
    p = w.person(pid)
    w.con.execute("UPDATE people SET alive = 0, died_turn = ?, death_cause = '逐出宗族', away_until = 0 WHERE id = ?",
                  (w.turn, pid))
    if p["spouse"]:
        w.con.execute("UPDATE people SET spouse = NULL WHERE id = ?", (p["spouse"],))
    aid = p["household"]
    if not w.members(aid):
        acc = w.account(aid)
        w.transfer(aid, "g_outside", money=acc["money"], food=acc["food"])
        w.con.execute("UPDATE accounts SET rice_mu = rice_mu + ?, wheat_mu = wheat_mu + ? WHERE id = 'h_yicang'",
                      (acc["rice_mu"], acc["wheat_mu"]))
        w.con.execute("UPDATE accounts SET closed = 1, rice_mu = 0, wheat_mu = 0 WHERE id = ?", (aid,))
    w.event("leave", f"{p['name']}被逐出宗族，从山口出山去了。", causes=[cause], actors=[pid], place="shankou",
            important=True)


def case_fork(w: World, pid: str) -> str | None:
    c = (w.ws("cases", {}) or {}).get(pid)
    if not c:
        return None
    r = rules(w)[c["kind"]]
    return (f"族里要你来断一桩事：{w.name(c['offender'])}犯了村规（{r['name']}），这是第"
            f"{cal.cn_num(offences(w, c['offender'], c['kind']) + 1)}回。村规写的是：{r['text']}"
            f"可{w.name(c['offender'])}是族长家里人。怎么处置由你定")


def decide_case(w: World, pid: str, level: str, cause: int) -> int:
    cases = w.ws("cases", {}) or {}
    c = cases.pop(pid)
    w.set_ws("cases", cases)
    return punish(w, c["kind"], c["offender"], c["victim"], c["event"], pid, c["stolen"], level=level)


def lapse_cases(w: World) -> None:
    cases = w.ws("cases", {}) or {}
    for pid in sorted(cases):
        c = cases[pid]
        if w.turn - c["turn"] >= 3 or not w.person(pid)["alive"] or not w.person(c["offender"])["alive"]:
            cases.pop(pid)
            if w.person(pid)["alive"] and w.person(c["offender"])["alive"]:
                w.event("case", f"{w.name(pid)}迟迟没断{w.name(c['offender'])}的事，这事不了了之。",
                        causes=[w.turn_event(), c["event"]], actors=[pid, c["offender"]])
    w.set_ws("cases", cases)


def petty(w: World) -> None:
    """Petty theft by temper: the light-fingered take from a neighbour now and then, more when hungry."""
    t = rules(w).get("petty")
    if not t:
        return
    from . import unrest
    for p in w.people():
        if w.is_child(p) or p["sick"] or p["away_until"] > w.turn:
            continue
        traits = set(json.loads(p["traits"]))
        if traits & set(t["traits_down"]) or not traits & set(t["traits_up"]) and not p["hunger"]:
            continue
        chance = t["base"] * (t["hungry_times"] if p["hunger"] else 1) * (1.5 if p["rationality"] < 40 else 1)
        rng = w.rng("petty", w.turn, p["id"])
        if rng.random() >= chance:
            continue
        nbrs = [h for h in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0 AND id != ?"
                                         " ORDER BY id", (p["household"],)).fetchall()
                if any(m["home"] == p["home"] for m in w.members(h["id"])) and (h["food"] > 3 or h["money"] > 300)]
        if not nbrs:
            continue
        h = rng.choice(nbrs)
        food = floor1(min(h["food"] * 0.2, rng.uniform(*t["food"]))) if h["food"] > 3 else 0
        money = 0 if food else int(min(h["money"] * 0.2, rng.randint(*t["money"])))
        if not food and not money:
            continue
        what = cal.cn_dou(food) + "粮" if food else cal.cn_num(money) + "文钱"
        catch = min(0.9, t["catch_per_man"] * unrest.able_men(w, h["id"]) + t["catch_per_guard"] * unrest.guards(w, h["id"]))
        if rng.random() < catch:
            victims = [m["id"] for m in w.members(h["id"]) if not w.is_child(m)]
            for v in victims:
                w.adjust_trust(v, p["id"], -25)
            ev = w.event("theft", f"{p['name']}顺手拿{h['name']}的{what}，被当场撞见。", causes=[w.turn_event()],
                         actors=[p["id"]] + victims[:2], important=True, data={"caught": True, "petty": True})
            judge(w, "theft", p["id"], h["id"], ev)
        else:
            w.transfer(h["id"], p["household"], food=food, money=money)
            ev = w.event("theft", f"{h['name']}丢了{what}，不知是谁拿的。", causes=[w.turn_event()],
                         actors=[p["id"]], data={"caught": False, "petty": True, "by": p["id"], "household": h["id"]})
            from . import gov
            gov.offer_report(w, h["id"], p["id"], "theft", ev, int(food * w.price() + money), known=False)
            fid = w.new_fact("secret", f"{p['name']}偷拿过{h['name']}的{what}", subject=p["id"], harm_to=p["id"],
                             spread=0.0, source_event=ev)
            w.learn(p["id"], fid, None, ev)
