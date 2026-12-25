"""The clan granary's own income: 义田 and a 社仓.

- 义田: the hall owns fields (some from the start, and the land of households that die out with no heir).
  Each year they are rented out, first to named households with hands to spare, the rest to the tenants
  among the other villagers; half the crop comes back to the granary as rent.
- 社仓: in the spring hunger, the granary lends grain to households (and groups of the other villagers)
  who have run short and cannot buy; after the rice harvest they repay it in grain with two-tenths more.
  What is lent is kept as a debt like any other (worth the grain at the spring price, so the 一本一利 cap
  and the usual ways of settling an overdue debt apply), and repaid in grain where the borrower has it."""

from __future__ import annotations

from . import cal
from .state import World, floor1

GRANARY = "h_yicang"


def tun(w: World) -> dict:
    return w.cfg.get("tunables", {}).get("clan_granary") or {}


def enabled(w: World) -> bool:
    return w.cfg.get("architecture", 1) >= 2 and bool(tun(w))


def init(w: World) -> None:
    """The hall's 义田 at the start."""
    if not enabled(w):
        return
    w.con.execute("UPDATE accounts SET rice_mu = rice_mu + ? WHERE id = ?", (tun(w).get("yitian_mu", 0), GRANARY))


# ---- 义田 -------------------------------------------------------------------------------------

def lease(w: World) -> None:
    """At the start of the year the hall rents out its fields."""
    from . import tenancy, villagers
    if not enabled(w) or cal.tiy(w.turn) != 2:
        return
    t = tun(w)
    acc = w.account(GRANARY)
    free = acc["rice_mu"] - tenancy.rented_out(w, GRANARY)
    takers = []
    for h in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0 AND id != ?"
                           " ORDER BY rice_mu + wheat_mu, money, id", (GRANARY,)).fetchall():
        if free < 1:
            break
        if not w.members(h["id"]) or tenancy.arrears_of(w, GRANARY, h["id"]) > 0:
            continue  # the hall does not rent again to a house that still owes it rent
        room = tenancy.capacity(w, h["id"]) - (h["rice_mu"] - tenancy.rented_out(w, h["id"])) \
            - sum(r["mu"] for r in tenancy.rented_in(w, h["id"]))
        mu = min(free, float(int(room)))
        if mu < 1:
            continue
        w.con.execute("INSERT INTO tenancies (landlord, tenant, mu, rent_share, start, origin_event) VALUES (?,?,?,?,?,?)",
                      (GRANARY, h["id"], mu, t.get("rent_share", 0.5), w.turn, w.turn_event()))
        takers.append(f"{h['name']}{mu:g}亩")
        free -= mu
    group_mu = 0.0
    if free >= 1 and villagers.enabled(w):
        group_mu = float(int(free))
    w.set_ws("yitian_group", group_mu)
    if takers or group_mu:
        text = "祠堂把义田佃出去：" + ("、".join(takers) if takers else "")
        if group_mu:
            text += ("；" if takers else "") + f"其余{group_mu:g}亩佃给村里的佃户"
        w.event("yitian", text + f"，秋收交{int(t.get('rent_share', 0.5) * 10)}成租进义仓。",
                causes=[w.turn_event()], place="citang", data={"households": takers, "group_mu": group_mu})


def group_harvest(w: World, unit: float) -> float:
    """The tenants among the other villagers bring in the 义田 they rent and pay the rent. Returns rent."""
    from . import villagers
    mu = w.ws("yitian_group", 0) or 0
    if not enabled(w) or mu <= 0 or not villagers.enabled(w):
        return 0.0
    gid = next((g["id"] for g in villagers.tun(w)["groups"] if g.get("rent_share")), None)
    if not gid or w.account(gid)["size"] <= 0:
        return 0.0
    from .systems import produce
    amount = round(mu * unit, 1)
    if amount <= 0:
        return 0.0
    produce(w, gid, amount)
    rent = floor1(amount * tun(w).get("rent_share", 0.5))
    w.transfer(gid, GRANARY, food=rent)
    return rent


# ---- 社仓 -------------------------------------------------------------------------------------

def lend(w: World) -> None:
    """In the spring hunger the granary lends grain to those who have run short and cannot buy."""
    from . import villagers
    if not enabled(w):
        return
    t = tun(w)
    forgive_children(w)
    lo, hi = t.get("lend_tiy", [9, 15])
    if not lo <= cal.tiy(w.turn) <= hi:
        return
    price = max(w.price(), 1)
    stock = w.account(GRANARY)["food"]
    budget = floor1(stock - max(t.get("reserve", 30), stock * t.get("reserve_share", 0.4)))
    if budget < 1:
        return
    due = cal.abs_turn(cal.year_of(w.turn), t.get("due_tiy", 26))
    lent = []
    kids_only = t.get("no_children_loans")
    for h in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0 AND id != ?"
                           " ORDER BY food, id", (GRANARY,)).fetchall():
        if budget < 1:
            break
        need = w.household_need(h["id"])
        if not w.members(h["id"]) or h["food"] >= need * 2 or h["money"] >= price * need * 2:
            continue
        if kids_only and cared_for(w, w.members(h["id"])):
            continue  # children alone, and the old alone, are fed by the clan, not lent to
        if w.con.execute("SELECT 1 FROM debts WHERE borrower = ? AND lender = ? AND note = '社仓借粮'"
                         " AND status IN ('open', 'overdue')", (h["id"], GRANARY)).fetchone():
            continue
        qty = floor1(min(need * t.get("lend_turns", 6), budget))
        if qty < 1:
            continue
        w.transfer(GRANARY, h["id"], food=qty)
        budget = round(budget - qty, 1)
        value = int(qty * price)
        ev = w.event("shecang_lend", f"{h['name']}青黄不接，从社仓借了{cal.cn_dou(qty)}粮，约好秋后还"
                     f"{cal.cn_dou(floor1(qty * (1 + t.get('interest', 0.2))))}。", causes=[w.turn_event()],
                     actors=[m["id"] for m in w.members(h["id"])][:2], place="citang",
                     data={"household": h["id"], "qty": qty})
        w.con.execute("INSERT INTO debts (lender, borrower, principal, balance, rate, due, status, note, created_turn,"
                      " origin_event) VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (GRANARY, h["id"], value, round(value * (1 + t.get("interest", 0.2)), 2), 0.0, due, "open",
                       "社仓借粮", w.turn, ev))
        owed = w.ws("shecang_grain", {}) or {}
        did = w.con.execute("SELECT last_insert_rowid()").fetchone()[0]
        owed[str(did)] = floor1(qty * (1 + t.get("interest", 0.2)))
        w.set_ws("shecang_grain", owed)
        lent.append(h["id"])
    # Groups of the other villagers that have run out borrow too, as a whole.
    groups = w.ws("shecang_groups", {}) or {}
    for g in villagers.groups(w) if villagers.enabled(w) else []:
        if budget < 1 or g["id"] in groups or g["size"] <= 0:
            continue
        need = villagers.need(w, g, price)
        if g["food"] >= need * t.get("group_below_turns", 2) or g["money"] >= price * need * 2:
            continue
        qty = floor1(min(need * t.get("group_lend_turns", t.get("lend_turns", 6)), budget))
        if qty < 1:
            continue
        w.transfer(GRANARY, g["id"], food=qty)
        budget = round(budget - qty, 1)
        groups[g["id"]] = floor1(qty * (1 + t.get("interest", 0.2)))
        w.event("shecang_lend", f"{g['name']}青黄不接，从社仓借了{cal.cn_dou(qty)}粮。", causes=[w.turn_event()],
                place="citang", data={"group": g["id"], "qty": qty})
    w.set_ws("shecang_groups", groups)


def cared_for(w: World, members) -> bool:
    """Households the clan feeds rather than lends to: children alone (under no_loan_age), or the old alone."""
    t = tun(w)
    if not members:
        return False
    young = t.get("no_loan_age")
    if young and all(m["age"] < young for m in members):
        return True
    if all(w.is_child(m) for m in members):
        return True
    old = t.get("elder_age") if t.get("no_loans_to_old") else None
    return bool(old) and all(m["age"] >= old for m in members)


def forgive_children(w: World) -> None:
    """Households of children alone owe the 社仓 nothing: the clan lets the loan go."""
    if not enabled(w) or not tun(w).get("no_children_loans"):
        return
    owed = w.ws("shecang_grain", {}) or {}
    for d in w.con.execute("SELECT * FROM debts WHERE lender = ? AND note = '社仓借粮' AND status IN ('open','overdue')"
                           " ORDER BY id", (GRANARY,)).fetchall():
        members = w.members(d["borrower"])
        if not cared_for(w, members):
            continue
        w.con.execute("UPDATE debts SET balance = 0, status = 'forgiven' WHERE id = ?", (d["id"],))
        owed.pop(str(d["id"]), None)
        who = "只剩孩子" if all(m["age"] < 20 for m in members) else "只剩老人"
        w.event("debt_forgiven", f"{w.account(d['borrower'])['name']}{who}，祠堂把社仓的借粮一笔勾销。",
                causes=[w.turn_event(), d["origin_event"]], actors=[m["id"] for m in members][:2], place="citang",
                data={"debt": d["id"]})
    w.set_ws("shecang_grain", owed)


def repay_in_grain(w: World, d) -> bool:
    """A 社仓 debt falls due: repay in grain what the household can spare. True if it is paid off."""
    owed = w.ws("shecang_grain", {}) or {}
    grain = owed.get(str(d["id"]))
    if grain is None:
        return False
    acc = w.account(d["borrower"])
    spare = floor1(acc["food"] - w.household_need(d["borrower"]) * 2)
    pay = floor1(min(grain, spare))
    if pay <= 0:
        return False
    w.transfer(d["borrower"], GRANARY, food=pay)
    left = floor1(grain - pay)
    if left <= 0.05:
        owed.pop(str(d["id"]))
        w.set_ws("shecang_grain", owed)
        w.con.execute("UPDATE debts SET balance = 0, status = 'paid' WHERE id = ?", (d["id"],))
        w.event("debt_paid", f"{acc['name']}秋后还了社仓{cal.cn_dou(pay)}粮，两清。", causes=[w.turn_event(), d["origin_event"]],
                data={"debt": d["id"]})
        return True
    owed[str(d["id"])] = left
    w.set_ws("shecang_grain", owed)
    w.con.execute("UPDATE debts SET balance = ? WHERE id = ?", (round(d["balance"] * left / grain, 2), d["id"]))
    return False


def settle_money(w: World, debt_id: int) -> None:
    """A 社仓 debt paid off in money: forget the grain owed."""
    owed = w.ws("shecang_grain", {}) or {}
    if owed.pop(str(debt_id), None) is not None:
        w.set_ws("shecang_grain", owed)


def collect_groups(w: World) -> None:
    """At the rice harvest, before they sell their new grain, the groups repay the 社仓 in grain, as much as
    they can spare; what is left waits for next autumn."""
    from . import villagers
    if not enabled(w):
        return
    groups = w.ws("shecang_groups", {}) or {}
    for gid in sorted(groups):
        g = w.account(gid)
        price = max(w.price(), 1)
        need = villagers.need(w, g, price)
        spare = floor1(g["food"] - need * 3)
        pay = floor1(min(groups[gid], max(0.0, spare)))
        if pay > 0:
            w.transfer(gid, GRANARY, food=pay)
        # Those with no land of their own pay the rest in money from their wages, at the harvest price.
        cash = int(min((groups[gid] - pay) * price, max(0, g["money"] - need * price * 3)))
        if cash > 0:
            w.transfer(gid, GRANARY, money=cash)
            pay = floor1(pay + cash / price)
        rest = floor1(groups[gid] - pay)
        if rest > 0.05 and g["size"] > 0:
            groups[gid] = rest   # carried to next autumn; nobody can squeeze a whole group
        else:
            groups.pop(gid)
        if pay > 0:
            w.event("shecang_repay", f"{g['name']}秋后还了社仓{cal.cn_dou(pay)}粮"
                    + (f"，还欠{cal.cn_dou(rest)}" if rest > 0.05 else "") + "。",
                    causes=[w.turn_event()], place="citang", data={"group": gid, "qty": pay})
    w.set_ws("shecang_groups", groups)
