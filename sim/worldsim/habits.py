"""The village's rules for the human-nature scheduler (nature/decide.py): what counts as a fork in
someone's life, worth a language model's thought, and what people usually do on an ordinary turn,
weighted by their temperament, their situation, and the odd lapse of reason."""

from __future__ import annotations

import json

from .nature import mind
from .state import World


def fork_reason(w: World, p, obs: dict) -> str | None:
    """Why this turn is a real choice for this person, or None for an ordinary turn."""
    acc = w.account(p["household"])
    from . import cal, refugee
    t = cal.tiy(w.turn)
    from . import troops
    tp = troops.pending(w)
    if tp and tp["answer"] is None and refugee.headman(w) == p["id"]:
        return troops.fork_text(w)   # soldiers first: the most urgent thing the village can face
    r = refugee.pending(w)
    if r and r["answer"] is None and refugee.headman(w) == p["id"]:
        return refugee.fork_text(w)
    from . import law, match
    ransom = troops.ransom_fork(w, p)
    if ransom and w.controls(p["id"], p["household"]):
        return ransom
    from . import shop
    stance = shop.stance_fork(w, p)
    if stance:
        return stance
    case = law.case_fork(w, p["id"])
    if case:
        return case
    from . import gov
    official = gov.arrears_fork(w, p["id"]) or gov.report_fork(w, p["id"])
    if official:
        return official
    again = match.fork_for(w, p["id"])
    if again:
        return again
    covered = w.cfg.get("architecture", 1) >= 2 and (w.cfg.get("tunables", {}).get("forks", {}) or {}).get("grain_debt_covered")
    for d in obs["debts"]:
        if covered and d.get("grain") and d["role"] == "欠债" and obs["household"]["food"] >= d["grain"]:
            continue  # a 社仓 loan of grain with the grain in the store: it is paid back in grain when due
        # The weeks a debt falls due, and every so often while it stays unpaid: lend more, press, put off.
        if (d["status"] == "open" and 0 <= d["due_in_turns"] <= 1) or (d["status"] == "overdue" and t % 6 == 0):
            return "债到了要紧的时候"
    if p["drive"] > 50:
        return "心里憋着一股劲"
    want = json.loads(p["want"])
    lc = w.cfg["life"]
    lo, hi = lc["marriage_age_f" if p["gender"] == "F" else "marriage_age_m"]
    ft = w.cfg.get("tunables", {}).get("forks", {}) if w.cfg.get("architecture", 1) >= 2 else {}
    # The man's family sends the matchmaker; a woman's match is answered by her family when it comes.
    saved_for_bride = (want.get("goal", {}).get("then") == "married" and w.cfg.get("architecture", 1) >= 2
                       and w.account(p["household"])["money"] >= want["goal"].get("value", 10 ** 9))
    if (want.get("category") == "love" or saved_for_bride) and not p["spouse"] and lo <= p["age"] <= hi \
            and not (ft.get("men_propose") and p["gender"] == "F"):
        return "到了说亲的年纪"
    for f in obs["facts"]:
        if f["harmful_to"] and f["harmful_to"] != p["id"] and w.is_person(f["harmful_to"]) \
                and w.trust(p["id"], f["harmful_to"]) <= -20 and p["drive"] >= 30:
            return "手里有对头的把柄，心里又有气"
        if f["about"] == p["id"] and f["kind"] == "rumor" and f["harmful_to"] == p["id"]:
            learned = w.con.execute("SELECT turn FROM knowledge WHERE person = ? AND fact = ?",
                                    (p["id"], f["id"])).fetchone()
            if learned and w.turn - learned[0] <= 2:
                return "刚听说别人在背后说自己"
    from . import unrest
    hoard = unrest.fork_hoarder(w, p) or unrest.fork_hungry(w, p)
    if hoard:
        return hoard
    if p["hunger"] >= 3:
        return "饿到走投无路"
    from . import land
    members = [m for m in w.members(p["household"]) if m["away_until"] <= w.turn]
    # A household's land and leaving to work are put to its grown man when it has one, not to the wife.
    man_at_home = ft.get("head_asks") and p["gender"] == "F" and any(
        m["gender"] == "M" and 16 <= m["age"] <= 60 and not m["sick"] for m in members if m["id"] != p["id"])
    wife = ft.get("head_asks") and p["gender"] == "F" and p["spouse"]
    per_head = (acc["rice_mu"] + acc["wheat_mu"] * 0.4 + acc["young_mu"]) / max(1, len(members))
    if per_head < 1.5 and not w.is_child(p) and p["age"] <= 55 and not man_at_home and land.reclaim_season(w) \
            and land.land_left(w) >= 0.5 and t in (32, 1):
        return "家里田少人多，冬闲了，要不要去开荒"
    if per_head < 1.0 and 16 <= p["age"] <= 40 and obs["pass_open"] and t in (5, 6) and not man_at_home and not wife \
            and not w.con.execute("SELECT 1 FROM ventures WHERE person = ? AND status IN ('waiting','away')",
                                  (p["id"],)).fetchone():
        return "家里田少人多，要不要出山谋生"
    if acc["money"] > 20000 and t in (3, 21):
        return "家底厚，有大主意要拿"
    if want.get("category") == "freedom" and obs["pass_open"] and 16 <= p["age"] <= 45 and t in (4, 5):
        return "想走出山去"
    for acc_row in w.con.execute("SELECT * FROM accounts WHERE controllers LIKE ? AND closed = 0",
                                 (f'%"{p["id"]}"%',)).fetchall():
        if obs["price"] < w.cfg["base_price"] * 1.5:
            break
        if ft.get("granary_one_manager"):
            # One question a turn for the public grain: to the first of its keepers who is well and at home.
            keepers = [k for k in json.loads(acc_row["controllers"]) if w.is_person(k) and w.person(k)["alive"]
                       and not w.person(k)["sick"] and w.person(k)["away_until"] <= w.turn]
            if keepers and keepers[0] != p["id"]:
                continue
        return "管着公家的粮，荒年要拿主意"
    return None


def _decision(action, args, reason, gain, alt=("work", {}, "眼下用不着"), serves=True):
    return {"action": action, "args": args, "evidence": [], "reason": reason,
            "expected_gain": {"serves_want": serves, "text": gain}, "risk": {"text": "没什么大风险", "facts": []},
            "rejected_alternative": {"action": alt[0], "args": alt[1], "why": alt[2]}, "by": "code"}


def work_instead(reason: str) -> dict:
    return _decision("work", {}, reason, "日子照常过", serves=False)


def routine(w: World, p, obs: dict) -> dict:
    """An ordinary turn's choice, made by code from temperament and situation. A habit never tries what
    the rules would refuse: if the first idea cannot be done, the person just works."""
    from .actions import ACTIONS
    d = _routine(w, p, obs)
    if ACTIONS[d["action"]].check(w, p["id"], d["args"]):
        return _decision("work", {}, "想做的事这旬办不成，先干活", "日子照常过", serves=False)
    return d


def _routine(w: World, p, obs: dict) -> dict:
    rng = w.rng("habit", w.turn, p["id"])
    acc = w.account(p["household"])
    hh = obs["household"]
    need, price = hh["need_per_turn"], obs["price"]
    traits = set(obs["you"]["traits"])
    fee = w.cfg["life"]["doctor_fee"]
    lapse = mind.lapses(w, p, "habit")

    # A lapse of reason: the impulsive, face-saving or careless thing instead of the sensible one.
    if lapse:
        friends = [k for k in obs["people_you_know"] if k["trust"] >= 30 and k["household"] != hh["id"]]
        if "好面子" in traits and friends and acc["money"] >= 100:
            k = friends[0]
            return _decision("give", {"target": k["id"], "money": min(200, acc["money"] // 4)},
                             "人情面子不能少", "让人家记着这份情", alt=("work", {}, "面子上过不去"))
        if acc["money"] >= 50 and "shanmiao" in obs["errand_places"] and not w.person(p["id"])["job"].endswith("道士"):
            return _decision("pray", {}, "心里没底，去山神庙求个心安", "求山神保佑", alt=("work", {}, "心里不踏实"))
        return _decision("work", {}, "随手干点活", "混过这一旬", serves=False)

    sick = [m for m in w.members(p["household"]) if m["sick"]]
    if sick and acc["money"] >= fee + int(price * need):
        return _decision("see_doctor", {"target": sick[0]["id"]}, f"{sick[0]['name']}病着，得请郎中", "把病看好")
    if hh["food"] < need * 2:
        trip = _town_trip(w, p, obs, acc, need)
        if trip:
            return trip
        affordable = acc["money"] * 0.8 / price
        if affordable >= 0.5:
            qty = round(max(0.5, min(need * 4 - hh["food"], affordable)), 1)
            return _decision("buy_food", {"qty": qty}, "家里粮快吃完了，先买些", "这几旬有口饭吃",
                             alt=("ask_help", {}, "能自己买就不求人"))
        sale = _sell_land(w, p, acc, need, price)
        if sale:
            return sale
        helpers = sorted((k for k in obs["people_you_know"] if k["household"] != hh["id"]),
                         key=lambda k: (-(k["trust"] + (40 if k["relation"] in KIN else 0)), k["id"]))
        if w.cfg.get("architecture", 1) >= 2 and (w.cfg.get("tunables", {}).get("routine") or {}).get("smart_help"):
            # Nobody goes on asking a house that is out of grain itself, or that turned them down just now.
            helpers = [k for k in helpers if not _cannot_help(w, p["id"], k)]
        if helpers:
            k = helpers[0]
            return _decision("ask_help", {"target": k["id"], "need": "food", "qty": round(max(need * 2, 0.5), 1)},
                             f"家里断粮了，去求{k['name']}", "借口粮渡过这几旬", alt=("work", {}, "干活来不及"))
    # Kind people with something to spare look in on hungry neighbours and kin.
    if (acc["food"] > need * 10 or acc["money"] > 4000) and traits & {"心软", "重义", "温和", "好客"}:
        hungry = [k for k in obs["people_you_know"] if k["household"] != hh["id"]
                  and k["trust"] >= 10 and any(m["hunger"] for m in w.members(k["household"]))]
        if hungry:
            k = hungry[0]
            if acc["food"] > need * 10:
                return _decision("give", {"target": k["id"], "food": round(min(3.0, acc["food"] * 0.1), 1)},
                                 f"{k['name']}家断粮了，送些米过去", "邻里有个照应")
            return _decision("give", {"target": k["id"], "money": min(300, acc["money"] // 20)},
                             f"{k['name']}家断粮了，送点钱过去", "邻里有个照应")
    if p["sick"]:
        return _decision("work", {}, "病着，在家歇着", "养好身子", serves=False)
    return _decision("work", {}, "照常干活挣钱", "日子一点点过好")


def _cannot_help(w: World, pid: str, k: dict) -> bool:
    acc = w.account(k["household"])
    if acc["food"] < w.household_need(k["household"]) * 2 and acc["money"] < w.price() * 2:
        return True
    return bool(w.con.execute("SELECT 1 FROM events WHERE kind = 'refused' AND turn >= ? AND actors LIKE ? AND actors LIKE ?",
                              (w.turn - 2, f'%"{pid}"%', f'%"{k["id"]}"%')).fetchone())


def _sell_land(w: World, p, acc, need: float, price: int) -> dict | None:
    """With nothing left to buy rice with and the household going hungry, the head sells a mu of paddy."""
    from .actions import _sell_wheat, land_buyers, land_price
    ripe = acc["rice_mu"] + (acc["wheat_mu"] if _sell_wheat(w) else 0)
    if not p["hunger"] or ripe < 1 or not w.controls(p["id"], acc["id"]) or w.is_child(p):
        return None
    if not land_buyers(w, acc["id"], 1.0) or land_price(w) < price * need * 3:
        return None
    return _decision("sell_land", {"mu": 1.0}, "家里断粮了，没别的法子，卖一亩田换口粮", "一家人先活下来",
                     alt=("ask_help", {}, "求过人了，人家也难"))


def _town_trip(w: World, p, obs: dict, acc, need: float) -> dict | None:
    """When rice in the market town, road costs included, is much cheaper than in the village and the
    pass is open, an able person with the money goes out to buy it."""
    from .actions import outside_buy_cost, outside_buy_tun, town_price
    t = outside_buy_tun(w)
    town = town_price(w)
    if town is None or not obs["pass_open"] or p["sick"] or not t["min_age"] <= p["age"] <= t["max_age"]:
        return None
    if obs["price"] < (town + t["road_fee_per_dou"]) * 1.5:
        return None
    qty = min(t["max_qty"], round(max(need * 3, 0.5), 1))
    while qty >= 0.5 and outside_buy_cost(w, qty) > acc["money"] * 0.8:
        qty = round(qty - 0.5, 1)
    if qty < 0.5:
        return None
    return _decision("buy_outside", {"qty": qty}, "村里米太贵，出山去镇上买，背回来划算", "家里有口粮",
                     alt=("buy_food", {}, "村里的米贵一倍还多"))


KIN = {"父子", "父女", "母子", "母女", "夫妻", "兄弟", "姐妹", "兄妹", "姐弟", "翁婆与儿媳", "岳家与女婿", "师徒"}
