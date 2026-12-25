"""粮铺主人: what the grain shops do with their stock depends on who runs them.

The price floor is the lowest any of the shops will sell at, and it follows their heads: a greedy owner holds
his price however much rice is piling up, a soft-hearted one lets it go cheap. When neighbours have neither
grain nor money, a kind owner gives credit, takes work for grain or sets up a porridge pot; a greedy one does
none of it (and the village may come to his door, see unrest.py). Rice kept from one year to the next goes
stale, so a hoard costs its owner something. Numbers live in tunables.json under "shop_owner"."""

from __future__ import annotations

from . import cal
from .state import World, floor1


def tun(w: World) -> dict:
    return w.cfg.get("tunables", {}).get("shop_owner") or {}


def enabled(w: World) -> bool:
    return w.cfg.get("architecture", 1) >= 2 and bool(tun(w))


def sellers(w: World) -> list:
    return [a for a in w.con.execute("SELECT * FROM accounts WHERE seller = 1 AND closed = 0 ORDER BY id").fetchall()
            if w.members(a["id"])]


def head(w: World, aid: str) -> str:
    from .unrest import acc_head
    return acc_head(w, aid)


def nature(w: World, aid: str) -> str:
    """kind, greedy or plain, from the traits of whoever runs the shop (plain once nobody is left in it)."""
    t = tun(w)
    if not w.members(aid):
        return "plain"
    traits = set(w.traits(head(w, aid)))
    kind = bool(traits & set(t.get("kind_traits", [])))
    greedy = bool(traits & set(t.get("greedy_traits", [])))
    if kind and not greedy:
        return "kind"
    if greedy and not kind:
        return "greedy"
    return "plain"


def price_floor(w: World, offered: dict[str, float]) -> float:
    """The lowest share of the usual price the shops will sell at, weighted by how much each has to sell."""
    t = tun(w)
    floors = t.get("floor", {})
    total = sum(offered.values())
    if not enabled(w) or total <= 0:
        return 0.6
    return sum(floors.get(nature(w, aid), 0.6) * q for aid, q in offered.items() if q > 0) / total


def keep(w: World, aid: str) -> tuple[int, float]:
    """What a shop's family keeps back before it gives anything away: a year of its own living and food, and the
    money the trade needs to go on (buying the harvest, the porters)."""
    t = tun(w)
    members = w.members(aid)
    if not t.get("keep_years"):
        return 0, 0.0
    years = t["keep_years"]
    turns = cal.TURNS_PER_YEAR * years
    living = sum(w.cfg["living_cost_child"] if w.is_child(m) else w.cfg["living_cost_adult"] for m in members)
    money = int(living * turns + t.get("trade_money", 0))
    food = w.household_need(aid) * turns
    return money, food


def can_spare(w: World, aid: str) -> float:
    """Grain the shop can give this turn without eating into a year of its family's own food. Cash does not stop it
    (giving grain costs grain, and work for grain now pays the shop a wage) unless shop_owner.relief_needs_money."""
    shop = w.account(aid)
    money, food = keep(w, aid)
    if tun(w).get("relief_needs_money") and shop["money"] < money:
        return 0.0
    free = max(0.0, shop["food"] - shop["reserve"] - food)
    return free * tun(w).get("share_per_turn", 0.05)


def relief(w: World) -> None:
    """Neighbours with neither grain for this turn nor money to buy it: what the shops do about it."""
    if not enabled(w):
        return
    t = tun(w)
    price = w.price()
    te = w.turn_event()
    shops = {a["id"]: nature(w, a["id"]) for a in sellers(w)}
    helpers = [aid for aid, n in shops.items() if n == "kind"] + [aid for aid, n in shops.items() if n == "plain"]
    if not helpers:
        return
    needy = []
    for acc in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0 AND seller = 0"
                             " ORDER BY id").fetchall():
        need = w.household_need(acc["id"])
        if need > 0 and acc["food"] < need and acc["money"] < price * 0.5:
            needy.append(acc)
    given = {aid: 0.0 for aid in helpers}
    spare = {aid: can_spare(w, aid) for aid in helpers}
    helped = w.ws("shop_helped", {}) or {}
    for acc in needy:
        short = round(w.household_need(acc["id"]) - acc["food"], 2)
        able = [m for m in w.members(acc["id"]) if not m["sick"] and m["away_until"] <= w.turn
                and t.get("work_min_age", 16) <= m["age"] <= 60]
        for aid in helpers:
            shop = w.account(aid)
            room = spare[aid] - given[aid]
            if room < short:
                continue
            owner = head(w, aid)
            if able and stances_on(w) and not stance(w, aid)["work"]:
                continue  # this season the head takes no one on to work for grain
            if able:
                # Work for grain: anyone who sells rice will take a strong back for a few sheng.
                qty = floor1(max(short, t.get("work_dou", 0.6) * len(able)))
                qty = min(qty, room)
                w.transfer(aid, acc["id"], food=qty)
                _labour(w, aid, len(able))
                text = f"{acc['name']}没米下锅，{'、'.join(m['name'] for m in able[:2])}去{shop['name']}帮工，换了{cal.cn_dou(qty)}米。"
                kind_of = "work_for_grain"
            elif shops[aid] == "kind":
                qty = floor1(short)
                w.transfer(aid, acc["id"], food=qty)
                text = f"{acc['name']}只剩老的小的，没米下锅，{w.name(owner)}让{shop['name']}熬了粥送去，{cal.cn_dou(qty)}米。"
                kind_of = "porridge"
            else:
                continue
            given[aid] += qty
            helped[aid] = w.turn
            w.event(kind_of, text, causes=[te], actors=[owner] + [m["id"] for m in w.members(acc["id"])][:2],
                    data={"shop": aid, "household": acc["id"], "qty": qty})
            break
        else:
            # A kind shop that can spare it lets the household take rice on credit until the next harvest.
            for aid in helpers:
                room = spare[aid] - given[aid]
                if shops[aid] != "kind" or room < short:
                    continue
                qty = floor1(max(short, w.household_need(acc["id"]) * t.get("credit_turns", 3)))
                qty = min(qty, room)
                owner = head(w, aid)
                due = _next_harvest(w)
                w.transfer(aid, acc["id"], food=qty)
                money = round(qty * price)
                ev = w.event("credit_grain", f"{w.name(owner)}让{acc['name']}先赊{cal.cn_dou(qty)}米，折{cal.cn_num(money)}文，"
                             f"秋后再还。", causes=[te], actors=[owner] + [m["id"] for m in w.members(acc["id"])][:1],
                             data={"shop": aid, "household": acc["id"], "qty": qty})
                w.con.execute("INSERT INTO debts (lender, borrower, principal, balance, rate, due, status, note, created_turn,"
                              " origin_event) VALUES (?,?,?,?,0,?,'open','赊粮',?,?)",
                              (aid, acc["id"], money, money, due, w.turn, ev))
                given[aid] += qty
                helped[aid] = w.turn
                break
    w.set_ws("shop_helped", helped)


def _labour(w: World, aid: str, hands: int) -> None:
    """Work for grain is work: what the hands carry and mill is sold in the village like any other day's work, so
    the shop takes in a day's wage for each of them (as far as the village purse goes)."""
    wage = tun(w).get("work_wage", 0) * hands
    pay = min(wage, w.account("g_village")["money"])
    if pay > 0:
        w.transfer("g_village", aid, money=pay)


def spoil(w: World) -> None:
    """At the new year, rice kept since before the last harvest goes stale: a share of a big store is lost."""
    if not enabled(w) or cal.tiy(w.turn) != 1 or w.turn <= cal.TURNS_PER_YEAR:
        return  # the first new year of a run: the opening stock's age is not known
    t = tun(w)
    for shop in sellers(w):
        free = max(0.0, shop["food"] - shop["reserve"])
        if free < t.get("spoil_min", 100):
            continue
        lost = floor1(free * t.get("spoil_rate", 0.1))
        if lost <= 0:
            continue
        w.consume(shop["id"], lost)
        w.event("spoil", f"{shop['name']}仓里压了一年多的陈米霉了{cal.cn_dou(lost)}。", causes=[w.turn_event()],
                actors=[head(w, shop["id"])], data={"shop": shop["id"], "lost": lost})


def helped_lately(w: World, aid: str) -> bool:
    turn = (w.ws("shop_helped", {}) or {}).get(aid)
    return turn is not None and w.turn - turn <= tun(w).get("goodwill_turns", 12)


def _next_harvest(w: World) -> int:
    k = cal.tiy(w.turn)
    wheat, rice = w.cfg["wheat_harvest_turn"], w.cfg["rice_harvest_turn"]
    nxt = wheat if k < wheat else rice if k < rice else cal.TURNS_PER_YEAR + wheat
    return w.turn - k + nxt + 1


# ---- 卖法: the head's stance on selling, set by the model about once a season (shop_owner.stance) -------------

STANCE_KEY = "粮铺这一季怎么卖粮"
CREDIT = ("none", "kin", "known")


def stance_tun(w: World) -> dict:
    return tun(w).get("stance") or {}


def stances_on(w: World) -> bool:
    return enabled(w) and bool(stance_tun(w))


def default_stance(w: World, aid: str) -> dict:
    """What a head of this nature does without thinking it over (also code's answer when the model is not asked or
    its answer is turned away)."""
    d = stance_tun(w).get("defaults", {}).get(nature(w, aid)) or {}
    return {"level": d.get("level", 1.0), "floor": d.get("floor", tun(w).get("floor", {}).get(nature(w, aid), 0.6)),
            "kin_off": d.get("kin_off", 0.0), "friend_off": d.get("friend_off", 0.0),
            "credit": d.get("credit", "none"), "credit_cap": d.get("credit_cap", 0.0), "work": d.get("work", True)}


def stance(w: World, aid: str) -> dict:
    s = (w.ws("price_stance", {}) or {}).get(aid)
    return s if s and s.get("head") == head(w, aid) else default_stance(w, aid)


def _stock_turns(w: World, aid: str) -> int:
    """How many turns the shop's stock would last at what the whole village eats."""
    from . import systems, villagers
    need = sum(w.need(p) for p in w.people()) + (villagers.demand(w, 1) if villagers.enabled(w)
                                                  else systems.village_demand(w, w.turn))
    return int(w.account(aid)["food"] / max(need, 1))


def _situation(w: World, aid: str) -> dict:
    from . import troops, unrest
    pass_shut = sum(1 for (o,) in w.con.execute("SELECT pass_open FROM weather WHERE turn > ? AND turn <= ?",
                                                (w.turn - 3, w.turn)) if not o)
    return {"famine": unrest.famine(w), "troops": bool(troops.pending(w)), "pass_shut": pass_shut >= 3,
            "head": head(w, aid)}


def stance_fork(w: World, p) -> str | None:
    """The fork for a shop head when it is time to settle how to sell: after each harvest, when a famine begins
    or ends, at a new head, when soldiers come or go or the pass has been shut for three turns; once a season."""
    if not stances_on(w):
        return None
    aid = p["household"]
    acc = w.account(aid)
    if not acc["seller"] or head(w, aid) != p["id"]:
        return None
    st = stance_tun(w)
    last = (w.ws("price_stance", {}) or {}).get(aid)
    now = _situation(w, aid)
    k = cal.tiy(w.turn)
    after_harvest = k in (w.cfg["wheat_harvest_turn"] + 1, w.cfg["rice_harvest_turn"] + 1)
    if last and last.get("head") == p["id"]:
        changed = after_harvest or any(now[x] != last["situation"].get(x) for x in ("famine", "troops", "pass_shut"))
        if not changed or w.turn - last["turn"] < st.get("min_turns", 9):
            return None
    return STANCE_KEY + "：" + stance_brief(w, aid)


def stance_brief(w: World, aid: str) -> str:
    """What the head is shown: stock and how long it lasts, stale rice, prices, the pass, and the village by
    closeness (kin, people the family knows, the rest): how many houses are going without and how many are broke."""
    from . import actions
    acc = w.account(aid)
    turns = _stock_turns(w, aid)
    stale = floor1(max(0.0, acc["food"] - acc["reserve"]) * tun(w).get("spoil_rate", 0.1))
    town = actions.town_price(w)
    s = _situation(w, aid)
    groups = {"kin": [0, 0, 0], "known": [0, 0, 0], "other": [0, 0, 0]}
    for h in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0 AND seller = 0"
                           " AND id != 'h_yicang' ORDER BY id").fetchall():
        members = w.members(h["id"])
        if not members:
            continue
        g = groups[relation(w, aid, h["id"])]
        g[0] += 1
        g[1] += any(m["hunger"] for m in members)
        g[2] += h["money"] < w.price() * w.household_need(h["id"]) * 2
    names = {"kin": "亲戚", "known": "熟人", "other": "其余人家"}
    village = "；".join(f"{names[k]}{v[0]}户（断粮{v[1]}户、没钱买米{v[2]}户）" for k, v in groups.items() if v[0])
    return (f"仓里存粮{cal.cn_dou(acc['food'])}，按全村的吃法够卖{turns}旬，明年开春约有{cal.cn_dou(stale)}要成陈米；"
            f"现钱{cal.cn_num(acc['money'])}文。米价每斗{cal.cn_num(w.price())}文"
            + (f"，青石镇每斗{cal.cn_num(town)}文" if town else "") + "。"
            + ("山口封了几旬。" if s["pass_shut"] else "") + ("有兵在附近。" if s["troops"] else "")
            + ("村里在闹饥荒。" if s["famine"] else "") + f"村里：{village}。"
            + "定这一季怎么卖：比行情高几成或低几成、最低卖到多少、给亲戚熟人让几成、赊给谁、让不让没钱的人帮工换粮")


def check_stance(w: World, pid: str, a: dict) -> list[str]:
    st = stance_tun(w)
    errs = []
    acc = w.account(w.person(pid)["household"])
    if not stances_on(w) or not acc["seller"] or head(w, acc["id"]) != pid:
        errs.append("只有粮铺当家的能定粮铺的卖法")
    lo, hi = st.get("level_range", [0.5, 1.5])
    flo, fhi = st.get("floor_range", [0.3, 1.5])
    for key, (a_lo, a_hi) in (("level", (lo, hi)), ("floor", (flo, fhi)), ("kin_off", (0, 0.5)),
                              ("friend_off", (0, 0.5)), ("credit_cap", (0, st.get("credit_cap_max", 10)))):
        try:
            v = float(a.get(key))
        except (TypeError, ValueError):
            errs.append(f"{key} 要填数字")
            continue
        if not a_lo <= v <= a_hi:
            errs.append(f"{key} 只能在 {a_lo} 到 {a_hi} 之间")
    if a.get("credit") not in CREDIT:
        errs.append("credit 只能是 none（谁都不赊）、kin（只赊亲戚）或 known（亲戚熟人都赊）")
    return errs


def set_stance(w: World, pid: str, a: dict, decision: int | None, causes: list) -> int:
    aid = w.person(pid)["household"]
    s = {k: float(a[k]) for k in ("level", "floor", "kin_off", "friend_off", "credit_cap")}
    s.update(credit=a["credit"], work=a.get("work") not in (False, "false", "否", 0), turn=w.turn, head=pid,
             situation=_situation(w, aid))
    all_s = w.ws("price_stance", {}) or {}
    all_s[aid] = s
    w.set_ws("price_stance", all_s)
    base = w.cfg["base_price"]
    lv = s["level"]
    level = "照行情" if abs(lv - 1) < 0.05 else (f"比行情高{cal.cn_num(round((lv - 1) * 10))}成" if lv > 1
                                                else f"比行情低{cal.cn_num(round((1 - lv) * 10))}成")
    off = "；".join(x for x in (f"亲戚让{cal.cn_num(round(s['kin_off'] * 10))}成" if s["kin_off"] >= 0.05 else "",
                               f"熟人让{cal.cn_num(round(s['friend_off'] * 10))}成" if s["friend_off"] >= 0.05 else "")
                    if x) or "谁来都一个价"
    credit = {"none": "谁都不赊", "kin": "只赊亲戚", "known": "亲戚熟人都赊"}[s["credit"]]
    if s["credit"] != "none":
        credit += f"，每家最多赊{cal.cn_dou(s['credit_cap'])}"
    return w.event("price_stance", f"{w.name(pid)}定下这一季{w.account(aid)['name']}的卖法：{level}，最低每斗"
                   f"{cal.cn_num(int(base * s['floor']))}文；{off}；{credit}；"
                   + ("没钱的可以来帮工换粮。" if s["work"] else "不让人帮工换粮。"),
                   causes=causes, decision=decision, actors=[pid], important=True, data={k: s[k] for k in s
                                                                                         if k != "situation"})


def relation(w: World, seller: str, buyer: str) -> str:
    """kin (close family across the two houses), known (someone in the shop family trusts someone there), or other."""
    from . import life
    sellers_ = w.members(seller)
    buyers_ = {m["id"] for m in w.members(buyer)}
    for m in sellers_:
        k = life.kin(w, m["id"])
        if buyers_ & set(k["children"] + k["parents"] + k["siblings"] + k["spouse"]):
            return "kin"
    friend = stance_tun(w).get("friend_trust", 30)
    if any(w.trust(m["id"], b) >= friend for m in sellers_ for b in buyers_):
        return "known"
    return "other"


def price_for(w: World, seller: str, buyer: str, price: float) -> int:
    """The price this shop asks this buyer: the going price less what the head lets kin and friends have off."""
    if not stances_on(w):
        return int(price)
    s = stance(w, seller)
    rel = relation(w, seller, buyer)
    off = s["kin_off"] if rel == "kin" else s["friend_off"] if rel == "known" else 0.0
    return max(1, round(price * (1 - off)))


def credit_room(w: World, seller: str, buyer: str, price: float) -> float:
    """Grain the shop will let this household take on credit now, by the head's stance."""
    if not stances_on(w):
        return 0.0
    s = stance(w, seller)
    rel = relation(w, seller, buyer)
    if s["credit"] == "none" or (s["credit"] == "kin" and rel != "kin") or rel == "other":
        return 0.0
    owed = w.con.execute("SELECT COALESCE(SUM(balance), 0) FROM debts WHERE lender = ? AND borrower = ? AND"
                         " note = '赊米' AND status IN ('open', 'overdue')", (seller, buyer)).fetchone()[0]
    return floor1(max(0.0, s["credit_cap"] - owed / max(price, 1)))


def stance_terms(w: World, offered: dict[str, float]) -> tuple[float, float]:
    """The heads' floors and levels, weighted by how much each has to sell."""
    total = sum(q for q in offered.values() if q > 0)
    if total <= 0:
        return 0.6, 1.0
    floor = sum(stance(w, aid)["floor"] * q for aid, q in offered.items() if q > 0) / total
    level = sum(stance(w, aid)["level"] * q for aid, q in offered.items() if q > 0) / total
    return floor, level


def credit_total(w: World) -> float:
    """Grain the shops would let all the households take on credit this season (for reckoning what can be paid)."""
    if not stances_on(w):
        return 0.0
    total = 0.0
    for s in sellers(w):
        st = stance(w, s["id"])
        if st["credit"] == "none":
            continue
        for h in w.con.execute("SELECT id FROM accounts WHERE kind = 'household' AND seller = 0 AND closed = 0"
                               " AND id != 'h_yicang'").fetchall():
            if w.members(h["id"]):
                total += credit_room(w, s["id"], h["id"], w.price())
    return total


def on_credit(w: World, seller: str, buyer: str, qty: float, price: int) -> None:
    """Rice taken on credit: a debt to the shop, due after the next harvest."""
    value = round(qty * price)
    k = cal.tiy(w.turn)
    wheat, rice = w.cfg["wheat_harvest_turn"], w.cfg["rice_harvest_turn"]
    ahead = (wheat - k) if k < wheat else (rice - k) if k < rice else (cal.TURNS_PER_YEAR - k + wheat)
    ev = w.event("credit_rice", f"{w.account(buyer)['name']}在{w.account(seller)['name']}赊了{cal.cn_dou(qty)}米，"
                 f"作价{cal.cn_num(value)}文，收了新粮再还。", causes=[w.turn_event()],
                 actors=[m["id"] for m in w.members(buyer)][:2], data={"seller": seller, "qty": qty, "value": value})
    w.con.execute("INSERT INTO debts (lender, borrower, principal, balance, rate, due, status, note, created_turn,"
                  " origin_event) VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (seller, buyer, value, float(value), 0.0, w.turn + max(ahead, 1) + 3, "open", "赊米", w.turn, ev))
