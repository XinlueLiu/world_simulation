"""The action catalog. Each action says what it costs, where it happens, what the actor must know,
whether it is hostile, and how code resolves it. The model only picks among these."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from typing import Callable

from . import cal
from .db import jdump
from .state import World, floor1

TOWN = ("cunkou", "citang", "qianjia", "cundong")
SHOPS = ("cundong", "qianjia")


class Problems(list):
    """Reasons an action is refused, each tagged: afford, reach, knowledge, role or invalid."""

    def add(self, tag: str, text: str) -> None:
        self.append({"tag": tag, "text": text})


@dataclass
class Spec:
    name: str
    label: str
    args: dict
    check: Callable
    resolve: Callable
    hostile: Callable = field(default=lambda w, pid, a: False)
    serves: frozenset = frozenset()
    traits: frozenset = frozenset()


# ---- shared checks --------------------------------------------------------------------------

def _as_number(v):
    """Numbers may come back as strings, and debt ids written the way the prompt shows them ("债7")."""
    if isinstance(v, bool):
        return None
    if isinstance(v, str):
        m = re.fullmatch(r"\s*(?:债务?编号|债)?\s*(-?\d+(?:\.\d+)?)\s*(?:文|斗)?\s*", v)
        if not m:
            return None
        v = float(m.group(1))
    return v if isinstance(v, (int, float)) else None


def _int(args, key, lo=1, hi=10 ** 9):
    v = _as_number(args.get(key))
    if v is None or v != int(v) or not lo <= int(v) <= hi:
        return None
    return int(v)


def _num(args, key, lo=0.1, hi=10 ** 6):
    v = _as_number(args.get(key))
    if v is None or not lo <= float(v) <= hi:
        return None
    return round(float(v), 1)


def _target(w: World, pid: str, args: dict, probs: Problems, key: str = "target"):
    t = args.get(key)
    if not w.is_person(t):
        probs.add("invalid", f"没有这个人：{t}")
        return None
    if t == pid:
        probs.add("invalid", "对象不能是自己")
        return None
    if not w.knows_person(pid, t):
        probs.add("knowledge", f"{w.name(pid)}不认识{w.name(t)}")
        return None
    if not w.can_reach(pid, w.person(t)["location"]):
        probs.add("reach", f"{w.name(t)}在{w.name(w.person(t)['location'])}，这一旬去不了")
    return t


def _fact(w: World, pid: str, args: dict, probs: Problems):
    fid = args.get("fact")
    f = w.fact(fid)
    if f is None:
        probs.add("invalid", f"没有这条消息：{fid}")
        return None
    if not w.knows(pid, fid):
        probs.add("knowledge", f"{w.name(pid)}并不知道“{f['text']}”")
        return None
    return f


def _debt(w: World, args: dict, probs: Problems):
    did = _int(args, "debt")
    row = w.con.execute("SELECT * FROM debts WHERE id = ?", (did,)).fetchone() if did else None
    if row is None:
        probs.add("invalid", f"没有这笔债：{args.get('debt')}")
    elif row["status"] not in ("open", "overdue"):
        probs.add("invalid", "这笔债已经了结")
        return None
    return row


def _money(w: World, pid: str) -> int:
    return w.account(w.person(pid)["household"])["money"]


def _food(w: World, pid: str) -> float:
    return w.account(w.person(pid)["household"])["food"]


def _reach_any(w: World, pid: str, places, probs: Problems):
    for pl in places:
        if w.can_reach(pid, pl):
            return pl
    probs.add("reach", f"这一旬到不了{'或'.join(w.name(p) for p in places)}")
    return None


def _deed(w: World, text: str, actor: str, ev: int, witnesses, harm_to=None) -> str:
    """A thing someone did becomes a piece of news that can travel."""
    fid = w.new_fact("deed", text, subject=actor, harm_to=harm_to, spread=0.4, source_event=ev)
    for p in sorted(set(witnesses) | {actor}):
        w.learn(p, fid, None, ev)
    return fid


def _harmful(w: World, pid: str, args: dict) -> bool:
    f = w.fact(args.get("fact"))
    return bool(f and f["harm_to"] and f["harm_to"] != pid and f["harm_to"] != args.get("target"))


# ---- actions --------------------------------------------------------------------------------

def check_work(w, pid, a):
    probs = Problems()
    p = w.person(pid)
    if not w.can_reach(pid, p["work_place"]):
        probs.add("reach", f"离{w.name(p['work_place'])}太远，做不了本行")
    return probs


def resolve_work(w, pid, a, d, causes):
    p = w.person(pid)
    extra = 20 if w.is_child(p) else p["income"] // 3 + 20
    extra = min(extra, w.account("g_village")["money"])
    w.transfer("g_village", p["household"], money=extra)
    return w.event("work", f"{p['name']}起早贪黑多做活计，多挣{cal.cn_num(extra)}文。", causes=causes,
                   decision=d, actors=[pid], place=p["work_place"])


BUY_TURNS = 12  # enough to lay in grain after harvest for the lean months


def check_buy(w, pid, a):
    probs = Problems()
    qty = _num(a, "qty", 0.5, 200)
    if qty is None:
        probs.add("invalid", "买粮数量不对")
        return probs
    _reach_any(w, pid, SHOPS, probs)
    limit = round(w.household_need(w.person(pid)["household"]) * BUY_TURNS, 1)
    if qty > limit:
        probs.add("invalid", f"粮仓一次最多卖给一户{cal.cn_num(BUY_TURNS)}旬的口粮（{limit}斗）")
    # Short of the full sum, the money buys what it can; only less than half a dou is turned away.
    if _money(w, pid) < int(round(0.5 * w.price())):
        probs.add("afford", f"半斗米要{int(round(0.5 * w.price()))}文，家里只有{_money(w, pid)}文")
    return probs


def resolve_buy(w, pid, a, d, causes):
    from .systems import buy, offered_stock
    qty = _num(a, "qty", 0.5, 200)
    p = w.person(pid)
    got = buy(w, p["household"], qty, w.price(), offered_stock(w, w.turn))
    note = "" if got >= qty else f"（只买到{cal.cn_dou(got)}）"
    return w.event("buy", f"{p['name']}去买米{cal.cn_dou(got)}，每斗{cal.cn_num(w.price())}文{note}。",
                   causes=causes + [w.price_event()], decision=d, actors=[pid], place="qianjia",
                   data={"qty": got})


def check_sell(w, pid, a):
    probs = Problems()
    qty = _num(a, "qty", 0.5, 500)
    if qty is None:
        probs.add("invalid", "卖粮数量不对")
        return probs
    _reach_any(w, pid, SHOPS, probs)
    if qty > _food(w, pid):
        probs.add("afford", f"家里只有{_food(w, pid)}斗粮")
    return probs


def resolve_sell(w, pid, a, d, causes):
    from .systems import _sell_to_sellers
    qty = _num(a, "qty", 0.5, 500)
    p = w.person(pid)
    sold = _sell_to_sellers(w, p["household"], qty, int(w.price() * 0.8))
    return w.event("sell", f"{p['name']}把{cal.cn_dou(sold)}粮卖给粮仓。", causes=causes + [w.price_event()],
                   decision=d, actors=[pid], place="qianjia", data={"qty": sold})


def check_borrow(w, pid, a):
    probs = Problems()
    lender = _target(w, pid, a, probs, "lender")
    amount = _int(a, "amount", 50, 20000)
    if amount is None:
        probs.add("invalid", "借款数目不对")
    if lender and w.person(lender)["household"] == w.person(pid)["household"]:
        probs.add("invalid", "不能向自家人借钱")
    return probs


def resolve_borrow(w, pid, a, d, causes):
    t = w.turn
    lender = a["lender"]
    amount = _int(a, "amount", 50, 20000)
    lacc = w.person(lender)["household"]
    bacc = w.person(pid)["household"]
    acc = w.account(lacc)
    b = w.account(bacc)
    if lacc == "h_qian":
        ok = amount <= 3000 and acc["money"] >= amount and (b["rice_mu"] > 0 or w.trust(lender, pid) >= -10)
        year_due = cal.abs_turn(cal.year_of(t), w.cfg["spring_loan_due"])
        rate, due = 0.01, max(t + 6, year_due if cal.tiy(t) < 24 else t + 9)
    else:
        ok = w.trust(lender, pid) >= 30 and amount <= acc["money"] * 0.3
        rate, due = 0.005, t + 9
    if not ok:
        w.adjust_trust(pid, lender, -5)
        return w.event("refused", f"{w.name(pid)}向{w.name(lender)}借{cal.cn_num(amount)}文，被婉拒了。",
                       causes=causes, decision=d, actors=[pid, lender])
    w.transfer(lacc, bacc, money=amount)
    ev = w.event("borrow", f"{w.name(pid)}向{w.name(lender)}借{cal.cn_num(amount)}文，"
                           f"每旬利息{rate * 100:g}分，{cal.label(due)}还。",
                 causes=causes, decision=d, actors=[pid, lender], important=amount >= 1000)
    w.con.execute("INSERT INTO debts (lender, borrower, principal, balance, rate, due, status, note, created_turn,"
                  " origin_event) VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (lacc, bacc, amount, float(amount), rate, due, "open", "借款", t, ev))
    return ev


def check_lend(w, pid, a):
    probs = Problems()
    target = _target(w, pid, a, probs)
    amount = _int(a, "amount", 50, 20000)
    if amount is None:
        probs.add("invalid", "借出数目不对")
    elif amount > _money(w, pid):
        probs.add("afford", f"家里只有{_money(w, pid)}文")
    if target and w.person(target)["household"] == w.person(pid)["household"]:
        probs.add("invalid", "不能借给自家人")
    return probs


def resolve_lend(w, pid, a, d, causes):
    t = w.turn
    target, amount = a["target"], _int(a, "amount", 50, 20000)
    tacc = w.person(target)["household"]
    if w.account(tacc)["money"] >= 2000:
        return w.event("refused", f"{w.name(pid)}要借钱给{w.name(target)}，对方说不缺钱。",
                       causes=causes, decision=d, actors=[pid, target])
    rate = 0.0 if "心软" in w.traits(pid) else 0.005
    w.transfer(w.person(pid)["household"], tacc, money=amount)
    ev = w.event("lend", f"{w.name(pid)}借给{w.name(target)}{cal.cn_num(amount)}文"
                         f"{'，不要利息' if rate == 0 else ''}，{cal.label(t + 9)}还。",
                 causes=causes, decision=d, actors=[pid, target], important=True)
    w.con.execute("INSERT INTO debts (lender, borrower, principal, balance, rate, due, status, note, created_turn,"
                  " origin_event) VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (w.person(pid)["household"], tacc, amount, float(amount), rate, t + 9, "open", "借款", t, ev))
    w.adjust_trust(target, pid, 15)
    return ev


def check_repay(w, pid, a):
    probs = Problems()
    debt = _debt(w, a, probs)
    amount = _int(a, "amount", 1, 10 ** 7)
    if amount is None:
        probs.add("invalid", "还款数目不对")
    if debt is None or amount is None:
        return probs
    if debt["borrower"] != w.person(pid)["household"]:
        probs.add("role", "这不是他家欠的债")
    if amount > _money(w, pid):
        probs.add("afford", f"家里只有{_money(w, pid)}文")
    if amount > debt["balance"] + 1:
        probs.add("invalid", "还的比欠的多")
    return probs


def resolve_repay(w, pid, a, d, causes):
    debt = w.con.execute("SELECT * FROM debts WHERE id = ?", (_int(a, "debt"),)).fetchone()
    amount = min(_int(a, "amount", 1, 10 ** 7), int(round(debt["balance"])))
    w.transfer(debt["borrower"], debt["lender"], money=amount)
    rest = round(debt["balance"] - amount, 2)
    status = "paid" if rest < 1 else debt["status"]
    w.con.execute("UPDATE debts SET balance = ?, status = ? WHERE id = ?", (max(rest, 0), status, debt["id"]))
    tail = "，债还清了" if status == "paid" else f"，还欠{cal.cn_num(rest)}文"
    return w.event("repay", f"{w.name(pid)}还给{w.name(debt['lender'])}{cal.cn_num(amount)}文{tail}。",
                   causes=causes + [debt["origin_event"]], decision=d, actors=[pid], important=status == "paid",
                   data={"debt": debt["id"], "amount": amount})


def check_give(w, pid, a):
    probs = Problems()
    _target(w, pid, a, probs)
    money = _int(a, "money", 0, 10 ** 7) if "money" in a else 0
    food = _num(a, "food", 0, 1000) if "food" in a else 0
    if money is None or food is None or (money == 0 and food == 0):
        probs.add("invalid", "送的东西不对")
        return probs
    if money > _money(w, pid):
        probs.add("afford", f"家里只有{_money(w, pid)}文")
    if food > _food(w, pid):
        probs.add("afford", f"家里只有{_food(w, pid)}斗粮")
    return probs


def resolve_give(w, pid, a, d, causes):
    target = a["target"]
    money = _int(a, "money", 0, 10 ** 7) if "money" in a else 0
    food = _num(a, "food", 0, 1000) if "food" in a else 0
    w.transfer(w.person(pid)["household"], w.person(target)["household"], money=money, food=food)
    w.adjust_trust(target, pid, 10 + money // 200 + int(food * 3))
    what = "、".join(x for x in (f"{cal.cn_num(money)}文钱" if money else "",
                                 f"{cal.cn_dou(food)}米" if food else "") if x)
    return w.event("give", f"{w.name(pid)}送给{w.name(target)}{what}。", causes=causes, decision=d,
                   actors=[pid, target], important=money >= 200 or food >= 2)


def check_ask(w, pid, a):
    probs = Problems()
    _target(w, pid, a, probs)
    if a.get("need") not in ("food", "money"):
        probs.add("invalid", "求助只能求粮或求钱")
    if _num(a, "qty", 0.5, 5000) is None:
        probs.add("invalid", "求助数量不对")
    return probs


KIND_TRAITS = {"心软": 15, "重义": 12, "温和": 8, "好客": 8, "老实": 5, "吝啬": -15, "贪财": -10, "记仇": -5}


def willingness(w, helper: str, asker: str) -> int:
    """How ready the helper is to help: their own feeling for the asker, family, neighbours, need and temper."""
    from .life import kin
    score = w.trust(helper, asker)
    if asker in sum(kin(w, helper).values(), []):
        score += 40
    if w.person(helper)["home"] == w.person(asker)["home"]:
        score += 10
    if w.person(asker)["hunger"] >= 2:
        score += 15  # a neighbour going hungry is hard to turn away
    score += sum(KIND_TRAITS.get(t, 0) for t in json.loads(w.person(helper)["traits"]))
    recent = w.con.execute("SELECT COUNT(*) FROM events WHERE kind = 'help' AND turn > ? AND actors = ?",
                           (w.turn - 6, jdump([asker, helper]))).fetchone()[0]
    return score - 12 * recent


def resolve_ask(w, pid, a, d, causes):
    target, need, qty = a["target"], a["need"], _num(a, "qty", 0.5, 5000)
    tacc = w.account(w.person(target)["household"])
    will = willingness(w, target, pid)
    share = 0.5 if will >= 40 else 0.3
    if need == "food":
        surplus = tacc["food"] - w.household_need(tacc["id"]) * 2
        amount = round(min(qty, max(0, surplus) * share), 1) if will >= 10 else 0
    else:
        surplus = tacc["money"] - 800
        amount = int(min(qty, max(0, surplus) * share)) if will >= 10 else 0
    if (need == "food" and amount < 0.5) or (need == "money" and amount < 10):
        if w.trust(pid, target) > 0:
            w.adjust_trust(pid, target, -2)
        why = "家里也不宽裕" if will >= 10 else "交情不够"
        return w.event("refused", f"{w.name(pid)}向{w.name(target)}求助，{w.name(target)}{why}，没有答应。",
                       causes=causes, decision=d, actors=[pid, target])
    if need == "food":
        w.transfer(tacc["id"], w.person(pid)["household"], food=amount)
        what = f"{cal.cn_dou(amount)}米"
    else:
        w.transfer(tacc["id"], w.person(pid)["household"], money=int(amount))
        what = f"{cal.cn_num(amount)}文钱"
    w.adjust_trust(pid, target, 15)
    w.adjust_trust(target, pid, 3)  # helping someone ties you to them a little
    return w.event("help", f"{w.name(pid)}向{w.name(target)}求助，{w.name(target)}拿出{what}相助。",
                   causes=causes, decision=d, actors=[pid, target], important=True)


def check_travel(w, pid, a):
    probs = Problems()
    place = a.get("place")
    if not w.con.execute("SELECT 1 FROM places WHERE id = ?", (place,)).fetchone():
        probs.add("invalid", f"没有这个地方：{place}")
        return probs
    loc = w.person(pid)["location"]
    if place == loc:
        probs.add("invalid", "已经在那里了")
        return probs
    days = w.path_days(loc, place)
    if days is None:
        probs.add("reach", f"去{w.name(place)}的路断了")
    elif days > w.cfg["days_per_turn"]:
        probs.add("reach", f"去{w.name(place)}要{days}天，一旬走不到")
    return probs


def resolve_travel(w, pid, a, d, causes):
    place = a["place"]
    old = w.person(pid)["location"]
    w.con.execute("UPDATE people SET location = ? WHERE id = ?", (place, pid))
    return w.event("move", f"{w.name(pid)}从{w.name(old)}动身去{w.name(place)}。", causes=causes + [w.weather()["event"]],
                   decision=d, actors=[pid], place=place, important=place == "shankou")


def check_tell(w, pid, a):
    probs = Problems()
    _target(w, pid, a, probs)
    _fact(w, pid, a, probs)
    return probs


def resolve_tell(w, pid, a, d, causes):
    target, f = a["target"], w.fact(a["fact"])
    ev = w.event("tell", f"{w.name(pid)}把“{f['text']}”告诉了{w.name(target)}。", causes=causes + [f["source_event"]],
                 decision=d, actors=[pid, target], important=f["kind"] == "secret" or bool(f["harm_to"]),
                 data={"fact": f["id"]})
    new = w.learn(target, f["id"], pid, ev)
    w.adjust_trust(target, pid, 3 if new else 0)
    return ev


def check_spread(w, pid, a):
    probs = Problems()
    _fact(w, pid, a, probs)
    loc = w.person(pid)["location"]
    if loc not in TOWN:
        probs.add("reach", "这里没什么人，传不开")
    return probs


def _broadcast(w, pid, f, ev, penalty):
    loc = w.person(pid)["location"]
    learners = [x for x in w.present_at(loc) if x != pid and x != f["subject"]]
    if loc != "cunkou":
        learners += [x for x in w.present_at("cunkou") if x not in learners and x != pid and x != f["subject"]]
    n = 0
    for x in sorted(learners):
        if w.learn(x, f["id"], pid, ev):
            n += 1
            if f["harm_to"] and penalty:
                w.adjust_trust(x, f["harm_to"], -penalty)
    return n


def resolve_spread(w, pid, a, d, causes):
    f = w.fact(a["fact"])
    loc = w.person(pid)["location"]
    ev = w.event("spread", f"{w.name(pid)}在{w.name(loc)}到处说“{f['text']}”。", causes=causes + [f["source_event"]],
                 decision=d, actors=[pid] + ([f["subject"]] if f["subject"] else []), place=loc, important=True)
    n = _broadcast(w, pid, f, ev, 10)
    w.con.execute("UPDATE facts SET spread = max(spread, 0.5) WHERE id = ?", (f["id"],))
    # Only worth a chronicle line when it reached several new ears or hurts someone.
    data = json.loads(w.con.execute("SELECT data FROM events WHERE id = ?", (ev,)).fetchone()[0])
    data.update({"learned": n, "fact": f["id"]})
    w.con.execute("UPDATE events SET data = ?, important = ? WHERE id = ?",
                  (jdump(data), int(n >= 3 or bool(f["harm_to"] and n >= 1)), ev))
    return ev


def check_expose(w, pid, a):
    probs = Problems()
    f = _fact(w, pid, a, probs)
    if f is not None and f["kind"] != "secret":
        probs.add("invalid", "这不是谁的秘密")
    if f is not None and f["subject"] == pid:
        probs.add("invalid", "不能揭自己的短")
    if w.person(pid)["location"] not in TOWN:
        probs.add("reach", "这里没什么人，传不开")
    return probs


def resolve_expose(w, pid, a, d, causes):
    f = w.fact(a["fact"])
    loc = w.person(pid)["location"]
    ev = w.event("expose", f"{w.name(pid)}当众揭出：{f['text']}。", causes=causes + [f["source_event"]],
                 decision=d, actors=[pid, f["subject"]], place=loc, important=True, data={"fact": f["id"]})
    _broadcast(w, pid, f, ev, 15)
    w.con.execute("UPDATE facts SET spread = 0.5 WHERE id = ?", (f["id"],))
    w.adjust_trust(f["subject"], pid, -40)
    _deed(w, f"{w.name(pid)}当众揭了{w.name(f['subject'])}的短", pid, ev, [f["subject"]], harm_to=pid)
    return ev


def check_press(w, pid, a):
    probs = Problems()
    debt = _debt(w, a, probs)
    if debt is None:
        return probs
    if not w.controls(pid, debt["lender"]):
        probs.add("role", "这笔债不归他管")
    members = w.members(debt["borrower"])
    if members and not any(w.can_reach(pid, m["location"]) for m in members):
        probs.add("reach", "欠债的人这一旬找不到")
    return probs


def resolve_press(w, pid, a, d, causes):
    debt = w.con.execute("SELECT * FROM debts WHERE id = ?", (_int(a, "debt"),)).fetchone()
    bacc = w.account(debt["borrower"])
    pay = int(min(debt["balance"], bacc["money"] * 0.7))
    if pay > 0:
        w.transfer(debt["borrower"], debt["lender"], money=pay)
    rest = round(debt["balance"] - pay, 2)
    seized = 0.0
    if rest > 1:
        spare = bacc["food"] - w.household_need(debt["borrower"]) * _press_keep_turns(w, debt)
        unit = w.price() * 0.8
        seized = floor1(max(0.0, min(spare, rest / unit)))
        if seized > 0:
            w.transfer(debt["borrower"], debt["lender"], food=seized)
            rest = round(rest - seized * unit, 2)
    status = "paid" if rest < 1 else debt["status"]
    w.con.execute("UPDATE debts SET balance = ?, status = ? WHERE id = ?", (max(rest, 0), status, debt["id"]))
    took = f"逼出{cal.cn_num(pay)}文" + (f"，又拉走{cal.cn_dou(seized)}粮抵债" if seized else "")
    tail = "，债算是清了" if status == "paid" else f"，还欠{cal.cn_num(rest)}文"
    borrowers = [m["id"] for m in w.members(debt["borrower"])]
    first = not w.con.execute("SELECT 1 FROM events WHERE kind = 'press' AND data = ?",
                              (jdump({"debt": debt["id"]}),)).fetchone()
    ev = w.event("press", f"{w.name(pid)}上门向{w.name(debt['borrower'])}逼债，{took}{tail}。",
                 causes=causes + [debt["origin_event"]], decision=d, actors=[pid] + borrowers,
                 data={"debt": debt["id"]}, important=first or status == "paid" or seized > 0)
    for b in borrowers:
        w.adjust_trust(b, pid, -25)
    _deed(w, f"{w.name(pid)}上门逼{w.name(debt['borrower'])}还债", pid, ev, borrowers, harm_to=pid)
    return ev


def check_extend(w, pid, a):
    probs = Problems()
    debt = _debt(w, a, probs)
    if _int(a, "turns", 1, 9) is None:
        probs.add("invalid", "宽限只能一到九旬")
    if debt is not None and not w.controls(pid, debt["lender"]):
        probs.add("role", "这笔债不归他管")
    return probs


def resolve_extend(w, pid, a, d, causes):
    debt = w.con.execute("SELECT * FROM debts WHERE id = ?", (_int(a, "debt"),)).fetchone()
    turns = _int(a, "turns", 1, 9)
    due = max(debt["due"], w.turn) + turns
    w.con.execute("UPDATE debts SET due = ?, status = 'open' WHERE id = ?", (due, debt["id"]))
    for m in w.members(debt["borrower"]):
        w.adjust_trust(m["id"], pid, 15)
    first = not w.con.execute("SELECT 1 FROM events WHERE kind = 'extend' AND data = ?",
                              (jdump({"debt": debt["id"]}),)).fetchone()
    return w.event("extend", f"{w.name(pid)}答应{w.name(debt['borrower'])}的债宽限到{cal.label(due)}。",
                   causes=causes + [debt["origin_event"]], decision=d, data={"debt": debt["id"]},
                   actors=[pid] + [m["id"] for m in w.members(debt["borrower"])], important=first)


def check_hoard(w, pid, a):
    probs = Problems()
    acc = w.account(w.person(pid)["household"])
    if not acc["seller"]:
        probs.add("role", "他家不卖粮，谈不上囤粮")
    return probs


def resolve_hoard(w, pid, a, d, causes):
    acc = w.person(pid)["household"]
    w.con.execute("UPDATE accounts SET hoard_until = ? WHERE id = ?", (w.turn + 2, acc))
    ev = w.event("hoard", f"{w.name(acc)}把存粮收进后仓，只拿三成出来卖。", causes=causes, decision=d,
                 actors=[pid], place="qianjia", important=True)
    witnesses = [m["id"] for m in w.members(acc)] + w.present_at(w.person(pid)["work_place"])
    _deed(w, f"{w.name(acc)}把存粮收起来不卖，等着涨价", pid, ev, witnesses, harm_to=pid)
    return ev


def check_relief(w, pid, a):
    probs = Problems()
    aid = a.get("account") or w.person(pid)["household"]
    try:
        acc = w.account(aid)
    except KeyError:
        probs.add("invalid", f"没有这个账户：{aid}")
        return probs
    if acc["kind"] != "household" or not w.controls(pid, aid):
        probs.add("role", f"{w.name(pid)}做不了{acc['name']}的主")
    qty = _num(a, "qty", 0.5, 2000)
    if qty is None:
        probs.add("invalid", "施粮数量不对")
    elif qty > acc["food"]:
        probs.add("afford", f"{acc['name']}只有{acc['food']}斗粮")
    to = a.get("to", "village")
    if to != "village":
        _target(w, pid, {"target": to}, probs)
    elif not w.can_reach(pid, "citang") and not w.can_reach(pid, "shanmiao"):
        probs.add("reach", "到不了能施粥的地方")
    return probs


def resolve_relief(w, pid, a, d, causes):
    from .systems import adjust_mood
    aid = a.get("account") or w.person(pid)["household"]
    qty = _num(a, "qty", 0.5, 2000)
    to = a.get("to", "village")
    if to == "village":
        w.transfer(aid, "g_village", food=qty)
        w.consume("g_village", qty)
        adjust_mood(w, int(qty // 5) + 2)
        text = f"{w.name(pid)}从{w.name(aid)}拿出{cal.cn_dou(qty)}米施粥，接济缺粮的村民。"
        actors = [pid]
    else:
        w.transfer(aid, w.person(to)["household"], food=qty)
        w.adjust_trust(to, pid, 15)
        text = f"{w.name(pid)}从{w.name(aid)}拨出{cal.cn_dou(qty)}米接济{w.name(to)}。"
        actors = [pid, to]
    return w.event("relief", text, causes=causes, decision=d, actors=actors, important=True)


def check_pray(w, pid, a):
    probs = Problems()
    if not w.can_reach(pid, "shanmiao"):
        probs.add("reach", "到不了山神庙")
    if _money(w, pid) < 50:
        probs.add("afford", "连五十文香火钱都拿不出")
    if w.person(pid)["household"] == "h_guan":
        probs.add("invalid", "观里的人不用给自己上香火")
    return probs


def resolve_pray(w, pid, a, d, causes):
    w.transfer(w.person(pid)["household"], "h_guan", money=50)
    w.adjust_trust(pid, "tao_yiqing", 5)
    w.adjust_trust("tao_yiqing", pid, 5)
    return w.event("pray", f"{w.name(pid)}到山神庙上香，添了五十文香火钱。", causes=causes, decision=d,
                   actors=[pid, "tao_yiqing"], place="shanmiao")


def check_levy(w, pid, a):
    probs = Problems()
    if not w.controls(pid, "h_yicang"):
        probs.add("role", "只有管义仓的人能摊派")
    if cal.tiy(w.turn) < 25:
        probs.add("role", "秋收之前没有名目摊派")
    target = _target(w, pid, a, probs)
    if target and _money(w, target) < 200:
        probs.add("afford", f"{w.name(target)}家拿不出二百文")
    return probs


def resolve_levy(w, pid, a, d, causes):
    target = a["target"]
    tacc = w.person(target)["household"]
    w.transfer(tacc, w.person(pid)["household"], money=200)
    victims = [m["id"] for m in w.members(tacc)]
    ev = w.event("levy", f"{w.name(pid)}以“补交义仓”的名义向{w.name(tacc)}多收了二百文。", causes=causes,
                 decision=d, actors=[pid] + victims, important=True)
    for v in victims:
        w.adjust_trust(v, pid, -30)
    _deed(w, f"{w.name(pid)}借义仓的名义向{w.name(tacc)}多要钱", pid, ev, victims, harm_to=pid)
    return ev


def _eligible(w, p) -> bool:
    lo, hi = w.cfg["life"]["marriage_age_f" if p["gender"] == "F" else "marriage_age_m"]
    return p["spouse"] is None and lo <= p["age"] <= hi


def check_propose(w, pid, a):
    probs = Problems()
    target = _target(w, pid, a, probs)
    me = w.person(pid)
    if not _eligible(w, me):
        probs.add("role", f"{me['name']}眼下不能议亲")
    if target:
        t = w.person(target)
        if t["gender"] == me["gender"]:
            probs.add("invalid", "只能和异性议亲")
        elif not _eligible(w, t):
            probs.add("invalid", f"{t['name']}眼下不能议亲")
        elif target in (me["father"], me["mother"]) or pid in (t["father"], t["mother"]) or (
                me["father"] and me["father"] == t["father"]) or (me["mother"] and me["mother"] == t["mother"]):
            probs.add("invalid", "近亲不能成婚")
        groom = pid if me["gender"] == "M" else target
        price = w.cfg["life"]["bride_price"]
        if me["gender"] == "M" and _money(w, groom) < price:
            probs.add("afford", f"彩礼要{price}文，家里只有{_money(w, groom)}文")
    return probs


def resolve_propose(w, pid, a, d, causes):
    from . import match
    from .life import marry
    target = a["target"]
    me, t = w.person(pid), w.person(target)
    if match.refusal(w, pid, target):
        # Turned down before: this time the one who refused answers it themselves.
        return match.ask_again(w, pid, target, "提亲", causes) or w.event(
            "refused", f"{w.name(pid)}又想向{w.name(target)}提亲，上回的话还没回，先搁着。", causes=causes,
            decision=d, actors=[pid, target])
    groom = pid if me["gender"] == "M" else target
    price = w.cfg["life"]["bride_price"]
    heads = [m["id"] for m in w.members(t["household"]) if m["id"] != target and not w.is_child(m)]
    against = sorted(heads, key=lambda h: (w.trust(h, pid), h))
    family_ok = not against or w.trust(against[0], pid) >= 0
    if w.trust(target, pid) < 40 or not family_ok or _money(w, groom) < price:
        if w.trust(target, pid) < 40:
            why, by = f"{w.name(target)}对{w.name(pid)}没那个意思", target
        elif not family_ok:
            why, by = f"{w.name(against[0])}信不过{w.name(pid)}，不答应", against[0]
        else:
            why, by = "男家拿不出彩礼", target
        w.adjust_trust(pid, target, -5)
        if by != target or w.trust(target, pid) < 40:
            match.remember_refusal(w, pid, target, by, why)
        return w.event("refused", f"{w.name(pid)}托媒人去向{w.name(target)}提亲，{why}。", causes=causes,
                       decision=d, actors=[pid, target], important=True)
    return marry(w, groom, pid if groom != pid else target, causes, decision=d, how="提亲")


def check_treat(w, pid, a):
    probs = Problems()
    if "郎中" not in w.person(pid)["job"]:
        probs.add("role", "他不会看病")
    target = _target(w, pid, a, probs)
    if target and not w.person(target)["sick"]:
        probs.add("invalid", f"{w.name(target)}没有生病")
    return probs


def resolve_treat(w, pid, a, d, causes):
    target = a["target"]
    t = w.person(target)
    fee = min(w.cfg["life"]["doctor_fee"], w.account(t["household"])["money"])
    if fee > 0 and t["household"] != w.person(pid)["household"]:
        w.transfer(t["household"], w.person(pid)["household"], money=fee)
    cured = w.rng("treat", w.turn, target).random() < w.cfg["life"]["recover_treated"]
    if cured:
        w.con.execute("UPDATE people SET sick = 0 WHERE id = ?", (target,))
    w.adjust_trust(target, pid, 10)
    text = f"{w.name(pid)}给{w.name(target)}看病，收了{cal.cn_num(fee)}文" + ("，病见好了。" if cured else "，病还没好。")
    return w.event("treat", text, causes=causes, decision=d, actors=[pid, target], important=True)


# ---- seeing the doctor, going out through the pass, answering talk ------------------------

def _doctor(w, pid):
    return next((q for q in w.people() if "郎中" in q["job"] and not q["sick"] and q["id"] != pid), None)


def check_see_doctor(w, pid, a):
    probs = Problems()
    target = a.get("target") or pid
    if not w.is_person(target) or w.person(target)["household"] != w.person(pid)["household"]:
        probs.add("invalid", "只能给自己或家里人请郎中")
        return probs
    if not w.person(target)["sick"]:
        probs.add("invalid", f"{w.name(target)}没有生病")
    doc = _doctor(w, pid)
    if doc is None:
        probs.add("reach", "村里没有能看病的郎中")
    elif not w.can_reach(pid, doc["location"]):
        probs.add("reach", f"到不了{w.name(doc['location'])}找{doc['name']}")
    fee = w.cfg["life"]["doctor_fee"]
    if _money(w, pid) < fee:
        probs.add("afford", f"诊金要{fee}文，家里只有{_money(w, pid)}文")
    return probs


def resolve_see_doctor(w, pid, a, d, causes):
    target = a.get("target") or pid
    doc = _doctor(w, pid)
    fee = w.cfg["life"]["doctor_fee"]
    w.transfer(w.person(pid)["household"], doc["household"], money=fee)
    cured = w.rng("treat", w.turn, target).random() < w.cfg["life"]["recover_treated"]
    if cured:
        w.con.execute("UPDATE people SET sick = 0 WHERE id = ?", (target,))
    w.adjust_trust(target, doc["id"], 8)
    text = f"{w.name(pid)}请{doc['name']}给{w.name(target)}看病，付了诊金{cal.cn_num(fee)}文" + \
        ("，病见好了。" if cured else "，病还没好。")
    return w.event("treat", text, causes=causes, decision=d, actors=[pid, doc["id"], target], important=True)


def check_venture(w, pid, a):
    from .economy import VENTURES
    probs = Problems()
    kind = a.get("kind")
    if kind not in VENTURES:
        probs.add("invalid", f"山外的事只有：{'、'.join(VENTURES)}")
        return probs
    label, cost, _, needs_pass = VENTURES[kind]
    if kind == "捐官" and w.ws("cheap_office"):
        cost //= 2
    p = w.person(pid)
    if needs_pass and not w.weather()["pass_open"]:
        probs.add("reach", "山口封着，出不去")
    if _money(w, pid) < cost:
        probs.add("afford", f"{label}要{cost}文，家里只有{_money(w, pid)}文")
    if kind == "赶考" and not (p["gender"] == "M" and 16 <= p["age"] <= 45 and "识字" in w.traits(pid)):
        probs.add("invalid", "赶考要识字的成年男子")
    if kind == "外出做工" and not (16 <= p["age"] <= 45 and not p["sick"]):
        probs.add("invalid", "外出做工要十六到四十五岁、身子好的人")
    if w.con.execute("SELECT 1 FROM ventures WHERE person = ? AND status IN ('waiting','away')", (pid,)).fetchone():
        probs.add("invalid", "上一件山外的事还没有结果")
    return probs


def resolve_venture(w, pid, a, d, causes):
    from .economy import VENTURES
    kind = a["kind"]
    label, cost, turns, _ = VENTURES[kind]
    if kind == "捐官" and w.ws("cheap_office"):
        cost //= 2
    p = w.person(pid)
    if cost:
        w.transfer(p["household"], "g_outside", money=cost)
    away = kind in ("赶考", "外出做工")
    ev = w.event("venture_start", f"{p['name']}{label}" + (f"，花了{cal.cn_num(cost)}文" if cost else "") + "。",
                 causes=causes, decision=d, actors=[pid], place="shankou" if away else p["home"], important=True,
                 data={"kind": kind})
    status = "away" if kind == "外出做工" else "waiting"
    w.con.execute("INSERT INTO ventures (person, household, kind, cost, start, due, status, origin_event)"
                  " VALUES (?,?,?,?,?,?,?,?)", (pid, p["household"], kind, cost, w.turn, w.turn + turns, status, ev))
    if away:
        w.con.execute("UPDATE people SET away_until = ?, location = 'shankou' WHERE id = ?", (w.turn + turns, pid))
    return ev


def outside_buy_tun(w) -> dict:
    t = {"max_qty": 3.0, "turns": 2, "road_fee_per_dou": 20, "rob_base": 0.03, "rob_per_bandits": 30,
         "hurt_chance": 0.3, "min_age": 16, "max_age": 55}
    t.update(w.cfg.get("tunables", {}).get("outside_buy", {}))
    return t


def town_price(w) -> int | None:
    """The market town's rice price as last heard in the village, or None before any news came."""
    row = w.con.execute("SELECT price FROM regions WHERE kind = '集镇' AND updated > 0").fetchone()
    return row["price"] if row else None


def outside_buy_cost(w, qty: float) -> int:
    return int(round(qty * (town_price(w) + outside_buy_tun(w)["road_fee_per_dou"])))


def check_buy_outside(w, pid, a):
    probs = Problems()
    t = outside_buy_tun(w)
    p = w.person(pid)
    qty = _num(a, "qty", 0.5, t["max_qty"])
    if qty is None:
        probs.add("invalid", f"一个人一趟最多背{t['max_qty']:g}斗，至少半斗")
        return probs
    if town_price(w) is None:
        probs.add("knowledge", "还不知道镇上的米价")
        return probs
    if not w.weather()["pass_open"]:
        probs.add("reach", "山口封着，出不去")
    if not (t["min_age"] <= p["age"] <= t["max_age"]) or p["sick"]:
        probs.add("invalid", f"出山背粮要{t['min_age']}到{t['max_age']}岁、身子好的人")
    cost = outside_buy_cost(w, qty)
    if _money(w, pid) < cost:
        probs.add("afford", f"{qty:g}斗米连路费要{cost}文，家里只有{_money(w, pid)}文")
    if w.con.execute("SELECT 1 FROM ventures WHERE person = ? AND status IN ('waiting','away')", (pid,)).fetchone():
        probs.add("invalid", "上一件山外的事还没有结果")
    return probs


def resolve_buy_outside(w, pid, a, d, causes):
    t = outside_buy_tun(w)
    p = w.person(pid)
    qty = _num(a, "qty", 0.5, t["max_qty"])
    cost = outside_buy_cost(w, qty)
    w.transfer(p["household"], "g_outside", money=cost)
    ev = w.event("venture_start", f"{p['name']}带着{cal.cn_num(cost)}文出山，去青石镇买{qty:g}斗米背回来。",
                 causes=causes, decision=d, actors=[pid], place="shankou", important=True,
                 data={"kind": "出山买粮", "qty": qty, "price": town_price(w)})
    w.con.execute("INSERT INTO ventures (person, household, kind, cost, start, due, status, origin_event)"
                  " VALUES (?,?,?,?,?,?,?,?)", (pid, p["household"], "出山买粮", cost, w.turn, w.turn + t["turns"],
                                                "waiting", ev))
    w.con.execute("UPDATE people SET away_until = ?, location = 'shankou' WHERE id = ?", (w.turn + t["turns"], pid))
    return ev


def check_rebut(w, pid, a):
    probs = Problems()
    fid = a.get("fact")
    f = w.fact(fid) if fid else None
    if f is None or not w.knows(pid, fid):
        probs.add("knowledge", f"{w.name(pid)}不知道这条消息：{fid}")
    elif f["subject"] != pid:
        probs.add("invalid", "只能为说自己的话辩白")
    return probs


def resolve_rebut(w, pid, a, d, causes):
    from .nature import rumor
    fid = a["fact"]
    p = w.person(pid)
    here = w.present_at(p["location"])
    n = rumor.rebut(w, pid, fid, here)
    f = w.fact(fid)
    return w.event("rebut", f"{p['name']}在{w.name(p['location'])}当众辩白，说“{f['text']}”不是真的"
                            + (f"，{cal.cn_num(n)}个信得过他的人不再信这话。" if n else "。"),
                   causes=causes + ([f["source_event"]] if f["source_event"] else []), decision=d, actors=[pid],
                   place=p["location"], data={"fact": fid})


# ---- reclaiming land ------------------------------------------------------------------------

def check_reclaim(w, pid, a):
    from . import land
    probs = Problems()
    mu = _num(a, "mu", 0.5, 20)
    if mu is None:
        probs.add("invalid", "开荒亩数不对（半亩到二十亩）")
        return probs
    if not land.reclaim_season(w):
        probs.add("invalid", "开荒要等冬月到正月农闲")
    if land.land_left(w) < mu:
        probs.add("invalid", f"能开的荒地只剩{land.land_left(w)}亩")
    p = w.person(pid)
    adults = [m for m in w.members(p["household"]) if not w.is_child(m) and not m["sick"] and m["away_until"] <= w.turn]
    own = len(adults) // 2          # two able adults clear a mu in a winter
    hired = max(0.0, mu - own)
    if hired * land.HIRE_PER_MU > _money(w, pid):
        probs.add("afford", f"家里人手只够开{own}亩，其余雇人每亩{land.HIRE_PER_MU}文，钱不够")
    return probs


def resolve_reclaim(w, pid, a, d, causes):
    from . import land
    mu = _num(a, "mu", 0.5, 20)
    p = w.person(pid)
    adults = [m for m in w.members(p["household"]) if not w.is_child(m) and not m["sick"] and m["away_until"] <= w.turn]
    hired = max(0.0, mu - len(adults) // 2)
    cost = int(hired * land.HIRE_PER_MU)
    if cost:
        w.transfer(p["household"], "g_village", money=cost)
    where = land.reclaim(w, p["household"], mu)
    text = f"{p['name']}家在{where}开荒{mu}亩" + (f"，雇人花了{cal.cn_num(cost)}文" if cost else "，全家一冬下地") + \
        "，头几年收成薄，五年后才算熟田。"
    return w.event("reclaim", text, causes=causes, decision=d, actors=[pid], place="titian", important=True,
                   data={"mu": mu, "cost": cost})


# ---- debts that will not be paid: land, labour, or the elder's word -------------------------

def debt_tun(w) -> dict:
    t = {"cap_times_principal": 2.0, "overdue_turns": 18, "work_off_per_turn": 60, "work_off_max_turns": 36,
         "elder_cut": 0.5, "elder_turns": 18}
    t.update(w.cfg.get("tunables", {}).get("debts", {}))
    return t


def _overdue_long(w, debt) -> bool:
    return debt["status"] == "overdue" and w.turn - debt["due"] >= debt_tun(w)["overdue_turns"]


def check_take_land(w, pid, a):
    probs = Problems()
    debt = _debt(w, a, probs)
    if debt is None:
        return probs
    if not w.controls(pid, debt["lender"]):
        probs.add("role", "这笔债不归他管")
    if not _overdue_long(w, debt):
        probs.add("invalid", f"要拖欠满{debt_tun(w)['overdue_turns']}旬才能拿田抵债")
    if w.account(debt["borrower"])["rice_mu"] < 0.5:
        probs.add("invalid", f"{w.name(debt['borrower'])}家没有田可以抵")
    return probs


def resolve_take_land(w, pid, a, d, causes):
    debt = w.con.execute("SELECT * FROM debts WHERE id = ?", (_int(a, "debt"),)).fetchone()
    price = land_price(w)
    owned = w.account(debt["borrower"])["rice_mu"]
    mu = min(owned, max(0.5, math.ceil(debt["balance"] / price * 2) / 2))
    value = int(mu * price)
    rest = round(max(0.0, debt["balance"] - value), 2)
    w.con.execute("UPDATE accounts SET rice_mu = round(rice_mu - ?, 1) WHERE id = ?", (mu, debt["borrower"]))
    w.con.execute("UPDATE accounts SET rice_mu = round(rice_mu + ?, 1) WHERE id = ?", (mu, debt["lender"]))
    w.con.execute("UPDATE debts SET balance = ?, status = ? WHERE id = ?",
                  (rest, "paid" if rest < 1 else debt["status"], debt["id"]))
    borrowers = [m["id"] for m in w.members(debt["borrower"])]
    for b in borrowers:
        w.adjust_trust(b, pid, -20)
    tail = "，债算清了" if rest < 1 else f"，还欠{cal.cn_num(rest)}文"
    ev = w.event("land_for_debt", f"{w.name(pid)}拿走{w.name(debt['borrower'])}家{mu:g}亩田抵债（作价{cal.cn_num(value)}文）{tail}。",
                 causes=causes + [debt["origin_event"]], decision=d, actors=[pid] + borrowers[:2], important=True,
                 data={"debt": debt["id"], "mu": mu, "value": value, "from": debt["borrower"], "to": debt["lender"]})
    from . import tenancy
    tenancy.rent_back(w, debt["lender"], debt["borrower"], mu, ev)
    return ev


def check_take_labor(w, pid, a):
    probs = Problems()
    debt = _debt(w, a, probs)
    if debt is None:
        return probs
    if not w.controls(pid, debt["lender"]):
        probs.add("role", "这笔债不归他管")
    if not _overdue_long(w, debt):
        probs.add("invalid", f"要拖欠满{debt_tun(w)['overdue_turns']}旬才能叫人做工抵债")
    if not _bond_worker(w, debt):
        probs.add("invalid", f"{w.name(debt['borrower'])}家没有能来做工的人（只剩照看弟妹的那一个，债主不忍心叫走也算）")
    return probs


def _lender_nature(w, debt) -> str:
    from . import shop
    return shop.nature(w, debt["lender"])


def _has_kids(w, aid) -> bool:
    return any(m["age"] < debt_tun(w).get("kids_age", 15) for m in w.members(aid))


def _press_keep_turns(w, debt) -> int:
    """Turns of grain a creditor leaves a household with children when he takes grain for the debt, by his nature
    (debts.press_keep_turns); one turn when the table is off or there are no children."""
    keep = debt_tun(w).get("press_keep_turns")
    if not keep or not _has_kids(w, debt["borrower"]):
        return 1
    return keep.get(_lender_nature(w, debt), 1)


def _only_carer(w, debt, worker) -> bool:
    """The worker is the one grown-up left looking after younger children, and the creditor's nature
    (debts.spare_only_carer) will not take him from them."""
    spare = debt_tun(w).get("spare_only_carer")
    if not spare or _lender_nature(w, debt) not in spare:
        return False
    others = [m for m in w.members(debt["borrower"]) if m["id"] != worker["id"]]
    return bool(others) and all(m["age"] < debt_tun(w).get("kids_age", 15) for m in others)


def _bond_worker(w, debt):
    bonded = w.ws("bonded", {}) or {}
    able = [m for m in w.members(debt["borrower"]) if 15 <= m["age"] <= 55 and not m["sick"]
            and m["away_until"] <= w.turn and m["id"] not in bonded]
    able.sort(key=lambda m: (m["gender"] != "M", -m["age"], m["id"]))
    able = [m for m in able if not _only_carer(w, debt, m)]
    return able[0] if able else None


def resolve_take_labor(w, pid, a, d, causes):
    t = debt_tun(w)
    debt = w.con.execute("SELECT * FROM debts WHERE id = ?", (_int(a, "debt"),)).fetchone()
    worker = _bond_worker(w, debt)
    turns = min(t["work_off_max_turns"], math.ceil(debt["balance"] / t["work_off_per_turn"]))
    ev = w.event("bonded", f"{worker['name']}被叫到{w.name(debt['lender'])}家做工抵债，每旬抵{cal.cn_num(t['work_off_per_turn'])}文，"
                 f"最多做{cal.cn_num(turns)}旬。", causes=causes + [debt["origin_event"]], decision=d,
                 actors=[pid, worker["id"]], important=True,
                 data={"debt": debt["id"], "turns": turns,
                       "home_ages": [m["age"] for m in w.members(debt["borrower"]) if m["id"] != worker["id"]],
                       "lender_nature": _lender_nature(w, debt)})
    bonded = w.ws("bonded", {}) or {}
    bonded[worker["id"]] = {"debt": debt["id"], "until": w.turn + turns, "event": ev}
    w.set_ws("bonded", bonded)
    w.adjust_trust(worker["id"], pid, -10)
    return ev


def check_ask_elder(w, pid, a):
    from . import refugee
    probs = Problems()
    debt = _debt(w, a, probs)
    if debt is None:
        return probs
    me = w.person(pid)["household"]
    if me not in (debt["lender"], debt["borrower"]):
        probs.add("role", "只有欠债和放债的两家能请族长评理")
    if debt["status"] != "overdue":
        probs.add("invalid", "债还没到期拖欠，用不着评理")
    head = refugee.headman(w)
    if head is None or w.person(head)["household"] in (debt["lender"], debt["borrower"]):
        probs.add("reach", "族长自己就是一方，没人能评这个理")
    return probs


def resolve_ask_elder(w, pid, a, d, causes):
    """The elder's ruling, by the village's custom: a starving household has the debt cut and time to pay;
    otherwise the debt stands and a deadline is set, after which land may be taken."""
    from . import refugee
    t = debt_tun(w)
    debt = w.con.execute("SELECT * FROM debts WHERE id = ?", (_int(a, "debt"),)).fetchone()
    head = refugee.headman(w)
    hungry = any(m["hunger"] for m in w.members(debt["borrower"]))
    due = w.turn + t["elder_turns"]
    if hungry:
        rest = round(max(debt["principal"], debt["balance"] * (1 - t["elder_cut"])), 2)
        ruling = f"念{w.name(debt['borrower'])}家断粮，利钱免去一半，还欠{cal.cn_num(rest)}文，宽到{cal.label(due)}"
    else:
        rest = debt["balance"]
        ruling = f"债照欠，{cal.label(due)}前还清，还不上就拿田抵"
    w.con.execute("UPDATE debts SET balance = ?, due = ?, status = 'open' WHERE id = ?", (rest, due, debt["id"]))
    return w.event("elder_ruling", f"{w.name(pid)}请族长{w.name(head)}评理{w.name(debt['lender'])}和"
                   f"{w.name(debt['borrower'])}的债：{ruling}。", causes=causes + [debt["origin_event"]], decision=d,
                   actors=[pid, head], important=True, data={"debt": debt["id"], "hungry": hungry})


# ---- selling land in hard times -------------------------------------------------------------

def land_sale_tun(w) -> dict:
    t = {"price_per_mu": 4000, "famine_floor": 0.5, "reserve": 3000}
    t.update(w.cfg.get("tunables", {}).get("land_sale", {}))
    return t


def land_price(w) -> int:
    """What a mu of paddy fetches now: in a famine, land is cheap and rice dear."""
    t = land_sale_tun(w)
    ratio = w.price() / w.cfg["base_price"]
    factor = 1.0 if ratio <= 1 else max(t["famine_floor"], 1 - (ratio - 1) * (1 - t["famine_floor"]))
    return int(t["price_per_mu"] * factor)


def land_buyers(w, seller_household: str, mu: float) -> list:
    t = land_sale_tun(w)
    cost = int(land_price(w) * mu)
    return w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0 AND id NOT IN (?, 'h_yicang')"
                         " AND money >= ? ORDER BY money DESC, id", (seller_household, cost + t["reserve"])).fetchall()


def check_sell_land(w, pid, a):
    probs = Problems()
    mu = _num(a, "mu", 0.5, 50)
    acc = w.account(w.person(pid)["household"])
    if mu is None:
        probs.add("invalid", "卖田要写亩数，至少半亩")
        return probs
    ripe = acc["rice_mu"] + (acc["wheat_mu"] if _sell_wheat(w) else 0)
    if ripe < mu:
        probs.add("afford", f"家里只有熟田{ripe:g}亩")
    if not w.controls(pid, acc["id"]) or w.is_child(w.person(pid)):
        probs.add("role", "田是家里的，要当家的人才能卖")
    if not land_buyers(w, acc["id"], mu):
        probs.add("reach", f"村里没有人拿得出{int(land_price(w) * mu)}文来买")
    return probs


def resolve_sell_land(w, pid, a, d, causes):
    mu = _num(a, "mu", 0.5, 50)
    acc = w.account(w.person(pid)["household"])
    buyer = land_buyers(w, acc["id"], mu)[0]
    cost = int(land_price(w) * mu)
    w.transfer(buyer["id"], acc["id"], money=cost)
    paddy = min(mu, acc["rice_mu"]) if _sell_wheat(w) else mu
    wheat = round(mu - paddy, 1)  # paddy goes first; dry wheat land only when the paddy is gone
    w.con.execute("UPDATE accounts SET rice_mu = round(rice_mu - ?, 1), wheat_mu = round(wheat_mu - ?, 1) WHERE id = ?",
                  (paddy, wheat, acc["id"]))
    w.con.execute("UPDATE accounts SET rice_mu = round(rice_mu + ?, 1), wheat_mu = round(wheat_mu + ?, 1) WHERE id = ?",
                  (paddy, wheat, buyer["id"]))
    ev = w.event("land_sale", f"{w.name(pid)}把{mu:g}亩田卖给{buyer['name']}，得了{cal.cn_num(cost)}文（每亩"
                 f"{cal.cn_num(land_price(w))}文）。", causes=causes, decision=d,
                 actors=[pid] + [m["id"] for m in w.members(buyer["id"])][:2], important=True,
                 data={"mu": mu, "cost": cost, "buyer": buyer["id"], "from": acc["id"], "to": buyer["id"]})
    from . import tenancy
    if paddy > 0:
        tenancy.rent_back(w, buyer["id"], acc["id"], paddy, ev)
    return ev


def _sell_wheat(w) -> bool:
    return w.cfg.get("architecture", 1) >= 2 and bool((w.cfg.get("tunables", {}).get("prompt") or {}).get("split_fields"))


# ---- 吃大户: theft, a crowd at the granary door, and guards -----------------------------------

def _hoard_target(w, pid, a, probs):
    from . import unrest
    target = _target(w, pid, a, probs)
    if not target:
        return None, None
    aid = w.person(target)["household"]
    if aid == w.person(pid)["household"]:
        probs.add("invalid", "不能对自己家下手")
        return None, None
    talk = (w.ws("hoard_talk", {}) or {}).get(aid)
    if not talk or talk["year"] != cal.year_of(w.turn):
        probs.add("knowledge", f"没听说{w.name(target)}家囤着粮")
        return None, None
    if not w.knows(pid, talk["fact"]):
        probs.add("knowledge", f"{w.name(pid)}不知道{w.name(target)}家囤着粮")
        return None, None
    if not unrest.famine(w):
        probs.add("invalid", "眼下不是荒年")
    if w.account(aid)["food"] < 1:
        probs.add("invalid", f"{w.name(target)}家仓里已经没粮了")
    return target, aid


def check_steal(w, pid, a):
    probs = Problems()
    p = w.person(pid)
    if w.is_child(p) or p["sick"]:
        probs.add("invalid", "病着或者还是孩子，干不了这个")
    _hoard_target(w, pid, a, probs)
    return probs


def resolve_steal(w, pid, a, d, causes):
    from . import unrest
    t = unrest.tun(w)
    target = a["target"]
    aid = w.person(target)["household"]
    rng = w.rng("steal", w.turn, pid)
    catch = min(0.9, t["catch_per_guard"] * unrest.guards(w, aid) + t["catch_per_man"] * unrest.able_men(w, aid))
    owner = w.account(aid)["name"]
    victims = [m["id"] for m in w.members(aid) if not w.is_child(m)]
    if rng.random() < catch:
        hurt = rng.random() < t["hurt_chance"]
        if hurt:
            w.con.execute("UPDATE people SET sick = 1 WHERE id = ?", (pid,))
        for v in victims:
            w.adjust_trust(v, pid, -40)
        text = f"{w.name(pid)}夜里去{owner}偷粮，被抓了个正着" + ("，挨了一顿打，病倒了。" if hurt else "，空着手被轰了出来。")
        ev = w.event("theft", text, causes=causes, decision=d, actors=[pid] + victims[:2], important=True,
                     data={"caught": True, "hurt": hurt})
        _deed(w, text.rstrip("。"), pid, ev, victims, harm_to=pid)
        from . import law
        law.judge(w, "theft", pid, aid, ev)
        return ev
    if rng.random() >= t["steal_success"]:
        return w.event("theft", f"{w.name(pid)}夜里摸到{owner}仓边，没找到下手的地方，空手回来了。", causes=causes,
                       decision=d, actors=[pid], data={"caught": False, "qty": 0})
    qty = floor1(min(t["steal_max"], w.account(aid)["food"] * 0.1))
    w.transfer(aid, w.person(pid)["household"], food=qty)
    ev = w.event("theft", f"{owner}仓里夜里少了{cal.cn_dou(qty)}粮，不知是谁拿的。", causes=causes, decision=d,
                 actors=[pid], important=True, data={"caught": False, "qty": qty, "by": pid, "household": aid})
    from . import gov
    gov.offer_report(w, aid, pid, "theft", ev, int(qty * w.price()), known=False)
    fid = w.new_fact("secret", f"{w.name(pid)}夜里偷了{owner}{cal.cn_dou(qty)}粮", subject=pid, harm_to=pid,
                     spread=0.0, source_event=ev)
    w.learn(pid, fid, None, ev)
    return ev


def check_rally(w, pid, a):
    probs = Problems()
    p = w.person(pid)
    if w.is_child(p) or p["sick"]:
        probs.add("invalid", "病着或者还是孩子，挑不起这个头")
    _hoard_target(w, pid, a, probs)
    return probs


def resolve_rally(w, pid, a, d, causes):
    from . import unrest
    t = unrest.tun(w)
    target = a["target"]
    aid = w.person(target)["household"]
    rng = w.rng("rally", w.turn, pid)
    hungry = set(unrest.hungry_households(w)) - {aid}
    from . import mood
    if mood.enabled(w):
        # Men from the households in the worst mood join first; a household that is still getting by stays home.
        hungry = {h for h in hungry if mood.of(w, h) < mood.tun(w).get("join_below", 45)} | {w.person(pid)["household"]}
    joiners = [q for q in w.people() if q["household"] in hungry and q["gender"] == "M" and 16 <= q["age"] <= 55
               and not q["sick"] and q["away_until"] <= w.turn and "怕事" not in w.traits(q["id"])
               and (q["id"] == pid or w.trust(q["id"], pid) >= 0) and q["household"] != aid]
    if mood.enabled(w):
        joiners.sort(key=lambda q: (q["id"] != pid, mood.of(w, q["household"]), q["id"]))
    joiners = joiners[:12]
    if not any(q["id"] == pid for q in joiners):
        joiners = [w.person(pid)] + joiners[:11]
    from . import villagers
    if villagers.enabled(w):
        # Men of the hungry groups of other villagers join the crowd: a quarter of them able, a third willing.
        share = (lambda g: mood.willing_share(w, g["id"])) if mood.enabled(w) else (lambda g: 0.33)
        crowd = len(joiners) + int(sum(g["size"] * 0.25 * share(g) for g in villagers.hungry_poor(w)))
    else:
        unmet = w.con.execute("SELECT unmet FROM village ORDER BY turn DESC LIMIT 1").fetchone()
        crowd = len(joiners) + (int(w.account("g_village")["size"] * 0.03) if unmet and unmet[0] > 0 else 0)
    defend = unrest.able_men(w, aid) * t["defender_weight"] + unrest.guards(w, aid) * t["guard_weight"]
    chance = crowd / (crowd + defend) if crowd + defend else 1.0
    owner = w.account(aid)["name"]
    victims = [m["id"] for m in w.members(aid) if not w.is_child(m)]
    others = [q["name"] for q in joiners if q["id"] != pid]
    names = ("、".join(others[:4]) + ("等" if len(others) > 4 else "")) or "几个"
    for v in victims:
        for q in joiners:
            w.adjust_trust(v, q["id"], -40 if q["id"] == pid else -20)
    if rng.random() < chance:
        took = floor1(w.account(aid)["food"] * t["rally_take"])
        homes = sorted({q["household"] for q in joiners})
        each = floor1(took * 0.7 / max(1, len(homes)))
        for h in homes:
            if each > 0:
                w.transfer(aid, h, food=each)
        w.transfer(aid, "g_village", food=round(took - each * len(homes), 1))
        text = f"{w.name(pid)}领着{names}一伙饿急了的人围了{owner}，逼着开仓，分走了{cal.cn_dou(took)}粮。"
        ev = w.event("seize", text, causes=causes, decision=d, actors=[pid] + victims[:2], important=True,
                     data={"ok": True, "took": took, "crowd": crowd, "defend": defend, "household": aid})
    else:
        hurt = rng.random() < t["hurt_chance"]
        if hurt:
            w.con.execute("UPDATE people SET sick = 1 WHERE id = ?", (pid,))
        by = "家里人和乡勇" if unrest.guards(w, aid) else "家里人和长工"
        text = (f"{w.name(pid)}领着{names}去围{owner}，被{owner}的{by}打散了"
                + ("，领头的挨了打，病倒在家。" if hurt else "。"))
        ev = w.event("seize", text, causes=causes, decision=d, actors=[pid] + victims[:2], important=True,
                     data={"ok": False, "crowd": crowd, "defend": defend, "hurt": hurt, "household": aid})
    _deed(w, text.rstrip("。"), pid, ev, victims, harm_to=target)
    from . import law
    law.judge(w, "seize_famine", pid, aid, ev)
    data = json.loads(w.con.execute("SELECT data FROM events WHERE id = ?", (ev,)).fetchone()["data"])
    if data.get("ok") and w.person(pid)["alive"]:
        from . import gov
        gov.offer_report(w, aid, pid, "seize", ev, int(data["took"] * w.price()))
    return ev


def check_guards(w, pid, a):
    from . import unrest
    t = unrest.tun(w)
    probs = Problems()
    n = _int(a, "count")
    aid = w.person(pid)["household"]
    if n is None or not 1 <= n <= t["max_guards"]:
        probs.add("invalid", f"乡勇一次雇一到{t['max_guards']}个")
        return probs
    if not w.controls(pid, aid) or w.is_child(w.person(pid)):
        probs.add("role", "要当家的人才能雇人")
    cost = n * t["guard_money"] * t["guard_season"]
    if _money(w, pid) < cost:
        probs.add("afford", f"雇{n}个乡勇一季要{cost}文，家里只有{_money(w, pid)}文")
    return probs


def resolve_guards(w, pid, a, d, causes):
    from . import unrest
    t = unrest.tun(w)
    n = _int(a, "count")
    aid = w.person(pid)["household"]
    g = w.ws("guards", {}) or {}
    g[aid] = {"count": n, "until": w.turn + t["guard_season"]}
    w.set_ws("guards", g)
    owner = w.account(aid)["name"]
    ev = w.event("guards", f"{owner}雇了{cal.cn_num(n)}个乡勇守仓，每人每旬{cal.cn_num(t['guard_money'])}文管饭。",
                 causes=causes, decision=d, actors=[pid], important=True, data={"count": n})
    fid = w.new_fact("deed", f"{owner}雇了乡勇守仓", subject=pid, spread=0.7, source_event=ev)
    w.learn(pid, fid, None, ev)
    return ev


# ---- an elder judging a case the rules cannot settle -----------------------------------------

LEVELS = ("从轻", "罚钱", "责打", "逐出")


def check_judge(w, pid, a):
    probs = Problems()
    if pid not in (w.ws("cases", {}) or {}):
        probs.add("invalid", "眼下没有要你断的事")
    if a.get("level") not in LEVELS:
        probs.add("invalid", f"处置只能是：{'、'.join(LEVELS)}")
    return probs


def resolve_judge(w, pid, a, d, causes):
    from . import law
    return law.decide_case(w, pid, a["level"], causes[0] if causes else w.turn_event())


# ---- the shop head's selling stance ----------------------------------------------------------

def check_price_stance(w, pid, a):
    from . import shop
    probs = Problems()
    for e in shop.check_stance(w, pid, a):
        probs.add("invalid" if "当家" not in e else "role", e)
    return probs


def resolve_price_stance(w, pid, a, d, causes):
    from . import shop
    return shop.set_stance(w, pid, a, d, causes)


# ---- soldiers -------------------------------------------------------------------------------

def check_troops(w, pid, a):
    from . import refugee, troops
    probs = Problems()
    p = troops.pending(w)
    if not p or p["answer"] is not None:
        probs.add("invalid", "眼下没有兵要来")
    elif refugee.headman(w) != pid:
        probs.add("role", "这事由族长替村里拿主意")
    if a.get("choice") not in ("pay", "hide", "resist"):
        probs.add("invalid", "choice 只能是 pay（打发）、hide（躲）或 resist（硬顶）")
    elif a["choice"] == "hide" and p and not p["warned"]:
        probs.add("invalid", "没有风声，兵已经到了，来不及藏")
    return probs


def resolve_troops(w, pid, a, d, causes):
    from . import troops
    return troops.answer(w, pid, a["choice"], d, causes)


def check_arrears(w, pid, a):
    probs = Problems()
    arr = w.ws("arrears")
    if not arr or arr["pid"] != pid:
        probs.add("role", "眼下没有要你这个里长催的田赋")
        return probs
    if a.get("way") not in ("垫上", "报官差"):
        probs.add("invalid", "way 只能是 垫上 或 报官差")
    elif a["way"] == "垫上" and _money(w, pid) < sum(arr["owed"].values()):
        probs.add("afford", f"要垫{sum(arr['owed'].values())}文，家里只有{_money(w, pid)}文")
    return probs


def resolve_arrears(w, pid, a, d, causes):
    from . import gov
    return gov.answer_arrears(w, pid, a["way"], d, causes)


def check_report(w, pid, a):
    from . import gov
    probs = Problems()
    r = (w.ws("reports", {}) or {}).get(pid)
    if not r:
        probs.add("invalid", "眼下没有要去县里告的事")
        return probs
    if not isinstance(a.get("go"), bool):
        probs.add("invalid", "go 只能是 true（告）或 false（不告）")
    elif a["go"] and w.account(r["victim"])["money"] < gov.fee_for(w, r):
        probs.add("afford", f"打点要{gov.fee_for(w, r)}文，家里只有{w.account(r['victim'])['money']}文")
    return probs


def resolve_report(w, pid, a, d, causes):
    from . import gov
    return gov.answer_report(w, pid, a["go"], d, causes)


def check_ransom(w, pid, a):
    from . import troops
    probs = Problems()
    if not troops.ransom_fork(w, w.person(pid)):
        probs.add("invalid", "家里没有人被拉壮丁")
        return probs
    t = troops.tun(w)
    cost = t["ransom"] if a.get("way") == "赎" else t["substitute"] if a.get("way") == "顶替" else None
    if cost is None:
        probs.add("invalid", "way 只能是 赎 或 顶替")
    elif _money(w, pid) < cost:
        probs.add("afford", f"要{cost}文，家里只有{_money(w, pid)}文")
    return probs


def resolve_ransom(w, pid, a, d, causes):
    from . import troops, villagers
    t = troops.tun(w)
    p = w.person(pid)
    conscripts = w.ws("conscripts", {}) or {}
    cid = next(c for c in sorted(conscripts) if w.person(c)["household"] == p["household"]
               and w.person(c)["away_until"] > w.turn)
    way = a["way"]
    cost = t["ransom"] if way == "赎" else t["substitute"]
    w.transfer(p["household"], "g_outside", money=cost)
    w.con.execute("UPDATE people SET away_until = 0, location = home WHERE id = ?", (cid,))
    w.con.execute("UPDATE ventures SET status = 'back' WHERE person = ? AND kind = '当兵' AND status = 'away'", (cid,))
    conscripts.pop(cid)
    w.set_ws("conscripts", conscripts)
    text = f"{w.name(pid)}花{cal.cn_num(cost)}文"
    if way == "顶替" and villagers.enabled(w):
        g = max(villagers.groups(w), key=lambda x: (x["size"], x["id"]))
        rng = w.rng("substitute", w.turn, cid)
        sub = villagers.promote(w, g["id"], rng, gender="M", age=(18, 35), job="种田", why="收了钱，替人去当兵")
        w.con.execute("UPDATE people SET away_until = ?, location = 'shankou' WHERE id = ?",
                      (w.turn + 2 * cal.TURNS_PER_YEAR, sub))
        text += f"雇{w.name(sub)}顶替，把{w.name(cid)}换了回来"
    else:
        text += f"把{w.name(cid)}从官兵手里赎了回来"
    return w.event("ransom", text + "。", causes=causes, decision=d, actors=[pid, cid], important=True)


# ---- a second proposal ------------------------------------------------------------------------

def check_answer_proposal(w, pid, a):
    from . import match
    probs = Problems()
    if pid not in match.pending(w):
        probs.add("invalid", "眼下没有人等你回话")
    if not isinstance(a.get("accept"), bool):
        probs.add("invalid", "accept 要写 true 或 false")
    return probs


def resolve_answer_proposal(w, pid, a, d, causes):
    import json as _json

    from . import match
    row = w.con.execute("SELECT parsed FROM decisions WHERE id = ?", (d,)).fetchone() if d else None
    reason = (_json.loads(row[0]).get("reason") if row and row[0] else "") or "还是不合适"
    return match.answer(w, pid, a["accept"], reason, d, causes)


# ---- refugees at the pass -------------------------------------------------------------------

def check_refugees(w, pid, a):
    from . import refugee
    probs = Problems()
    r = refugee.pending(w)
    if not r or r["answer"] is not None:
        probs.add("invalid", "山口眼下没有等着落户的人")
    elif refugee.headman(w) != pid:
        probs.add("role", "收不收外来人，要管祠堂义仓的人替村里拿主意")
    if not isinstance(a.get("accept"), bool):
        probs.add("invalid", "accept 要写 true（收）或 false（不收）")
    return probs


def resolve_refugees(w, pid, a, d, causes):
    from . import refugee
    return refugee.answer(w, pid, a["accept"], d, causes)


def _always(w, pid, a):
    return True


# Hunger trumps any wish: grain taken for a starving household serves whatever the person wants.
_ANY_WANT = frozenset({"money", "love", "food", "safety", "freedom", "status", "knowledge", "family"})


ACTIONS: dict[str, Spec] = {s.name: s for s in [
    Spec("work", "多做活计，多挣些钱", {}, check_work, resolve_work),
    Spec("buy_food", "去粮铺买米", {"qty": "斗"}, check_buy, resolve_buy),
    Spec("sell_food", "把粮卖给粮铺（八折）", {"qty": "斗"}, check_sell, resolve_sell),
    Spec("borrow", "向某人借钱", {"lender": "人物编号", "amount": "文"}, check_borrow, resolve_borrow),
    Spec("lend", "借钱给某人", {"target": "人物编号", "amount": "文"}, check_lend, resolve_lend),
    Spec("repay", "还债", {"debt": "债务编号", "amount": "文"}, check_repay, resolve_repay),
    Spec("give", "送钱或送米给某人", {"target": "人物编号", "money": "文", "food": "斗"}, check_give, resolve_give),
    Spec("ask_help", "向某人求助", {"target": "人物编号", "need": "food 或 money", "qty": "数量"}, check_ask, resolve_ask),
    Spec("travel", "动身去另一个地方", {"place": "地点编号"}, check_travel, resolve_travel),
    Spec("tell", "把一条消息告诉某人", {"target": "人物编号", "fact": "消息编号"}, check_tell, resolve_tell,
         hostile=_harmful, serves=frozenset({"status", "money", "safety", "love", "family"}),
         traits=frozenset({"嘴快", "记仇", "精明", "泼辣"})),
    Spec("spread_rumor", "在人多的地方散布一条消息", {"fact": "消息编号"}, check_spread, resolve_spread,
         hostile=_harmful, serves=frozenset({"status", "money", "love", "knowledge"}),
         traits=frozenset({"嘴快", "记仇", "好面子", "泼辣"})),
    Spec("expose_secret", "当众揭别人的秘密", {"fact": "消息编号"}, check_expose, resolve_expose,
         hostile=_always, serves=frozenset({"status", "safety", "money"}),
         traits=frozenset({"记仇", "强硬", "嘴快", "泼辣"})),
    Spec("press_debt", "上门逼债（拿钱，不够就拉粮）", {"debt": "债务编号"}, check_press, resolve_press,
         hostile=_always, serves=frozenset({"money", "safety", "family"}),
         traits=frozenset({"精明", "强硬", "贪财", "泼辣"})),
    Spec("extend_debt", "答应宽限还债日期", {"debt": "债务编号", "turns": "旬数1-9"}, check_extend, resolve_extend),
    Spec("take_land_for_debt", "拖欠很久的债，拿欠债人家的田抵债（按当时田价作价）", {"debt": "债务编号"},
         check_take_land, resolve_take_land, hostile=_always, serves=frozenset({"money", "safety", "family", "status"}),
         traits=frozenset({"精明", "强硬", "贪财", "吝啬"})),
    Spec("take_labor_for_debt", "拖欠很久的债，叫欠债人家出一个人来自家做工抵债", {"debt": "债务编号"},
         check_take_labor, resolve_take_labor),
    Spec("ask_elder", "为一笔拖欠的债请族长评理（欠债或放债的一方都能请）", {"debt": "债务编号"},
         check_ask_elder, resolve_ask_elder),
    Spec("hoard", "把存粮收起来少卖，等涨价", {}, check_hoard, resolve_hoard,
         hostile=_always, serves=frozenset({"money", "status"}), traits=frozenset({"精明", "贪财", "吝啬"})),
    Spec("relief", "拿粮施粥或接济某人", {"account": "账户编号", "qty": "斗", "to": "village 或 人物编号"},
         check_relief, resolve_relief),
    Spec("pray", "去山神庙上香（五十文）", {}, check_pray, resolve_pray),
    Spec("propose", "向某人提亲（男方出彩礼）", {"target": "人物编号"}, check_propose, resolve_propose),
    Spec("treat", "给病人看病（郎中）", {"target": "人物编号"}, check_treat, resolve_treat),
    Spec("levy_extra", "借义仓的名义多摊派二百文", {"target": "人物编号"}, check_levy, resolve_levy,
         hostile=_always, serves=frozenset({"money", "status"}), traits=frozenset({"贪财", "好面子"})),
    Spec("see_doctor", "给自己或家里病人请郎中（八十文）", {"target": "人物编号（可省，默认自己）"},
         check_see_doctor, resolve_see_doctor),
    Spec("venture", "托人或亲自去山外办事：捐官（五千文）、赶考（一千五百文）、请道士（八百文）、外出做工",
         {"kind": "捐官、赶考、请道士 或 外出做工"}, check_venture, resolve_venture),
    Spec("buy_outside", "亲自出山去青石镇买米背回来（山口通时；来回两旬；一人最多背三斗；镇上米价加路费；乱世路上可能被抢）",
         {"qty": "斗"}, check_buy_outside, resolve_buy_outside),
    Spec("rebut", "为别人说你的闲话当众辩白", {"fact": "消息编号"}, check_rebut, resolve_rebut),
    Spec("reclaim", "冬天农闲去南坡或河滩开荒（两个劳力一冬开一亩，人手不够每亩雇人八百文）",
         {"mu": "亩数"}, check_reclaim, resolve_reclaim),
    Spec("steal_grain", "荒年夜里去囤粮的人家偷粮（一次最多两斗，被抓住要挨打、名声坏）", {"target": "人物编号"},
         check_steal, resolve_steal, hostile=_always, serves=_ANY_WANT,
         traits=frozenset({"胆大", "心野", "倔强", "泼辣", "强硬", "记仇"})),
    Spec("rally_seize", "荒年领着饿急了的人去围囤粮的人家，逼他开仓（吃大户）", {"target": "人物编号"},
         check_rally, resolve_rally, hostile=_always, serves=_ANY_WANT,
         traits=frozenset({"胆大", "强硬", "泼辣", "倔强", "重义", "直爽"})),
    Spec("hire_guards", "雇村里的青壮当乡勇守家守仓（每人每旬四十文管饭，一雇一季）", {"count": "人数"},
         check_guards, resolve_guards),
    Spec("sell_land", "把家里的熟田卖给村里拿得出钱的人家（荒年田贱）", {"mu": "亩数"},
         check_sell_land, resolve_sell_land),
    Spec("price_stance", "粮铺当家定这一季怎么卖粮",
         {"level": "比行情的倍数，0.5 到 1.5（1 照行情）", "floor": "最低卖到基准价的几成，0.3 到 1.5",
          "kin_off": "给亲戚让几成，0 到 0.5", "friend_off": "给熟人让几成，0 到 0.5",
          "credit": "none 谁都不赊、kin 只赊亲戚、known 亲戚熟人都赊", "credit_cap": "每家最多赊几斗，0 到 10",
          "work": "true 让没钱的人帮工换粮 / false 不让"}, check_price_stance, resolve_price_stance),
    Spec("judge_case", "替族里断一桩犯村规的事", {"level": "从轻、罚钱、责打 或 逐出"}, check_judge, resolve_judge),
    Spec("answer_troops", "替村里决定怎么对付要进村的兵", {"choice": "pay（凑钱粮打发）、hide（藏粮藏人进山）或 resist（硬顶）"},
         check_troops, resolve_troops),
    Spec("answer_arrears", "当里长，替交不齐田赋的人家垫上，或者报给官差催逼", {"way": "垫上 或 报官差"},
         check_arrears, resolve_arrears),
    Spec("report_to_county", "家里被偷被抢，去不去县里告状", {"go": "true 告 / false 不告"}, check_report, resolve_report),
    Spec("ransom", "家里人被拉了壮丁：花钱赎回来，或者雇穷人去顶替", {"way": "赎 或 顶替"}, check_ransom, resolve_ransom),
    Spec("answer_proposal", "回复又来提亲的人家：答应还是回绝", {"accept": "true 答应 / false 回绝"},
         check_answer_proposal, resolve_answer_proposal),
    Spec("answer_refugees", "替村里决定收不收山口来求落户的人", {"accept": "true 收 / false 不收"},
         check_refugees, resolve_refugees),
]}
