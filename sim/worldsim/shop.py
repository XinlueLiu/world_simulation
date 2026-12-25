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
    """kind, greedy or plain, from the traits of whoever runs the shop."""
    t = tun(w)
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
    helped = w.ws("shop_helped", {}) or {}
    for acc in needy:
        short = round(w.household_need(acc["id"]) - acc["food"], 2)
        able = [m for m in w.members(acc["id"]) if not m["sick"] and m["away_until"] <= w.turn
                and t.get("work_min_age", 16) <= m["age"] <= 60]
        for aid in helpers:
            shop = w.account(aid)
            room = max(0.0, shop["food"] - shop["reserve"]) * t.get("share_per_turn", 0.05) - given[aid]
            if room < short:
                continue
            owner = head(w, aid)
            if able:
                # Work for grain: anyone who sells rice will take a strong back for a few sheng.
                qty = floor1(max(short, t.get("work_dou", 0.6) * len(able)))
                qty = min(qty, room)
                w.transfer(aid, acc["id"], food=qty)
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
                shop = w.account(aid)
                room = max(0.0, shop["food"] - shop["reserve"]) * t.get("share_per_turn", 0.05) - given[aid]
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
