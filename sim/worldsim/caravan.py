"""运粮: when rice in the village costs far more than in the market town, the grain sellers send porters.

A seller (the grain shop, the mill) with money and the pass open hires men from the poorest villagers to carry
rice up from the town: it pays the town price and the porters' fee, and the grain arrives a couple of turns
later to be sold at the village market. In bad times part of a load can be robbed on the road."""

from __future__ import annotations

from . import cal
from .state import World, floor1


def tun(w: World) -> dict:
    return w.cfg.get("tunables", {}).get("caravan") or {}


def enabled(w: World) -> bool:
    return w.cfg.get("architecture", 1) >= 2 and bool(tun(w))


def send(w: World) -> None:
    """Sellers who see the gap send porters to the town."""
    from .actions import town_price
    if not enabled(w) or not w.weather()["pass_open"]:
        return
    t = tun(w)
    town = town_price(w)
    if town is None or w.price() < town * t.get("ratio", 1.8):
        return
    if (w.ws("pass_blocked_until", 0) or 0) > w.turn:
        return
    going = w.ws("caravans", {}) or {}
    cost = town + t.get("porter_fee_per_dou", 40)
    for acc in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0 AND seller = 1"
                             " ORDER BY id").fetchall():
        if acc["id"] in going or not w.members(acc["id"]):
            continue
        from . import shop
        if shop.enabled(w) and tun(w).get("keep_trade_money") and acc["money"] < shop.keep(w, acc["id"])[0]:
            continue  # the family's own money for the year and the trade is not spent on porters
        qty = floor1(min(t.get("max_dou", 100), acc["money"] * t.get("money_share", 0.4) / cost))
        if qty < t.get("min_dou", 10):
            continue
        fee = int(qty * t.get("porter_fee_per_dou", 40))
        w.transfer(acc["id"], "g_outside", money=int(qty * town))
        w.transfer(acc["id"], _porters(w), money=fee)
        porters = max(1, int(qty / t.get("dou_per_porter", 3)))
        ev = w.event("caravan", f"村里米价每斗{cal.cn_num(w.price())}文，镇上才{cal.cn_num(town)}文，{acc['name']}雇了"
                     f"{cal.cn_num(porters)}个脚夫去青石镇运{cal.cn_dou(qty)}米回来，工钱{cal.cn_num(fee)}文。",
                     causes=[w.turn_event(), w.price_event() or w.turn_event()], place="shankou", important=True,
                     actors=[m["id"] for m in w.members(acc["id"])][:1],
                     data={"household": acc["id"], "qty": qty, "town": town})
        going[acc["id"]] = {"qty": qty, "due": w.turn + t.get("turns", 2), "event": ev}
    w.set_ws("caravans", going)


def _porters(w: World) -> str:
    from . import villagers
    if villagers.enabled(w):
        poor = [g for g in villagers.groups(w) if g["id"] == "gv_poor" and g["size"] > 0]
        if poor:
            return poor[0]["id"]
    return "g_village"


def arrive(w: World) -> None:
    """Loads that are due come in, unless robbed on the road."""
    if not enabled(w):
        return
    from .actions import outside_buy_tun
    from .trend import stage
    going = w.ws("caravans", {}) or {}
    t = tun(w)
    for aid in sorted(going):
        c = going[aid]
        if c["due"] > w.turn:
            continue
        going.pop(aid)
        ot = outside_buy_tun(w)
        s = stage(w)
        rob = (ot["rob_base"] + (s["bandits"] if s else 0) * ot["rob_per_bandits"]) * t.get("rob_factor", 0.7)
        rng = w.rng("caravan", w.turn, aid)
        got, lost = c["qty"], 0.0
        if rng.random() < rob:
            lost = floor1(c["qty"] * t.get("lost_share", 0.5))
            got = floor1(c["qty"] - lost)
        if w.account(aid)["closed"]:
            continue
        w.transfer("g_outside", aid, food=got)
        text = f"{w.account(aid)['name']}的脚夫从青石镇运回{cal.cn_dou(got)}米"
        if lost:
            text += f"，路上被劫走{cal.cn_dou(lost)}"
        w.event("caravan_back", text + "。", causes=[c["event"]], place="shankou", important=bool(lost),
                data={"household": aid, "qty": got, "lost": lost})
    w.set_ws("caravans", going)
