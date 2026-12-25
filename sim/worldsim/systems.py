"""Code-driven systems: calendar, weather, harvest, prices, income, market, food, debts, tax,
movement and gossip. The language model never touches any of this."""

from __future__ import annotations

import json

from . import cal, land, psyche
from .nature import rumor
from .db import jdump, set_meta
from .state import InvariantError, World, floor1

RAIN_LABELS = ["大旱", "少雨", "雨水正常", "多雨", "暴雨"]


def start_turn(w: World, turn: int) -> int:
    set_meta(w.con, "turn", turn)
    return w.event("turn", f"{cal.label(turn)}开始。", causes=[])


def aging(w: World) -> None:
    t = w.turn
    if cal.xun_of(t) != 0:
        return
    month = cal.month_of(t)
    te = w.turn_event()
    for p in w.people():
        if p["birth_month"] == month:
            w.con.execute("UPDATE people SET age = age + 1 WHERE id = ?", (p["id"],))
            w.event("age", f"{p['name']}满{cal.cn_num(p['age'] + 1)}岁。", causes=[te],
                    actors=[p["id"]], place=p["home"])


def weather(w: World) -> int:
    t = w.turn
    probs = w.cfg["rain_probs"][cal.season(t)]
    r = w.rng("weather", t).random()
    rain, acc = len(probs) - 1, 0.0
    for i, p in enumerate(probs):
        acc += p
        if r < acc:
            rain = i
            break
    prev = w.weather(t - 1)
    winter = cal.season(t) == "winter"
    pass_open = int(rain < 4 and not winter)
    mountain_open = int(rain < 4)
    notes = []
    if (w.ws("pass_blocked_until", 0) or 0) >= t and pass_open:
        pass_open = 0
        notes.append("山口被土匪占着，出不去也进不来")
    if rain == 4:
        notes.append("山洪下来，山口和去山神庙的山路都走不通")
    was_open = bool(prev["pass_open"]) if prev else True
    if winter and was_open and rain < 4:
        notes.append("入冬，大雪封了山口")
    if not winter and not was_open and pass_open:
        notes.append("山口重新能走了")
    summary = f"{RAIN_LABELS[rain]}。" + ("；".join(notes) + "。" if notes else "")
    causes = [w.turn_event()]
    prev_rain = prev["rain"] if prev else 2
    ev = w.event("weather", summary, causes=causes, data={"rain": rain},
                 important=rain == 4 or (rain == 0 and prev_rain != 0) or bool(notes))
    w.con.execute("INSERT INTO weather VALUES (?,?,?,?,?,?)",
                  (t, rain, RAIN_LABELS[rain], pass_open, mountain_open, ev))
    return ev


def _condition(w: World, window: list[int]) -> tuple[float, list[int]]:
    year = cal.year_of(w.turn)
    lo, hi = cal.abs_turn(year, window[0]), cal.abs_turn(year, window[1])
    rows = w.con.execute("SELECT rain, event FROM weather WHERE turn BETWEEN ? AND ? ORDER BY turn",
                         (lo, hi)).fetchall()
    if not rows:
        return 1.0, []
    avg = sum(r["rain"] for r in rows) / len(rows)
    cond = max(0.3, min(1.1, 1.0 - abs(avg - 2.2) * 0.35))
    return round(cond, 3), [r["event"] for r in rows]


def produce(w: World, aid: str, food: float) -> None:
    """Grain grown on the land. Harvest is the only place food enters the town from nothing."""
    w.con.execute("UPDATE accounts SET food = round(food + ?, 3) WHERE id = ?", (round(food, 3), aid))
    w.note_flow(aid, 0, food, "收成")


def harvest(w: World) -> int | None:
    t = cal.tiy(w.turn)
    cfg = w.cfg
    if t == cfg["wheat_harvest_turn"]:
        crop, col, per_mu, window, sale = "麦", "wheat_mu", cfg["wheat_yield_per_mu"], cfg["wheat_window"], cfg["village_wheat_sale"]
    elif t == cfg["rice_harvest_turn"]:
        crop, col, per_mu, window, sale = "稻", "rice_mu", cfg["rice_yield_per_mu"], cfg["rice_window"], cfg["village_rice_sale"]
    else:
        return None
    sale = sale * village_scale(w)
    cond, rain_events = _condition(w, window)
    cond *= w.ws("harvest_mult", 1.0) or 1.0   # locusts and the like, set by the outside trend
    w.set_ws("harvest_mult", 1.0)
    quality = "丰收" if cond >= 1.0 else "平收" if cond >= 0.8 else "歉收" if cond >= 0.55 else "大歉收"
    # Rice needs the stream: more paddy than it can water in a dry year, and every field gets less.
    water = land.water_factor(w, 0 if cond < 0.6 else 1 if cond < 0.8 else 2) if col == "rice_mu" else 1.0
    if col == "rice_mu":
        sale *= water
    parts, per_household, total = [], {}, 0.0
    # A household that farms only rented land still brings in its crop and pays the rent (land.tenant_harvest).
    tenants = col == "rice_mu" and bool(w.cfg.get("tunables", {}).get("land", {}).get("tenant_harvest"))
    for acc in w.con.execute(f"SELECT * FROM accounts WHERE ({col} > 0 OR young_mu > 0 OR (? AND id IN"
                             " (SELECT tenant FROM tenancies WHERE ended IS NULL))) AND closed = 0"
                             " ORDER BY id", (tenants,)).fetchall():
        if not w.members(acc["id"]):
            continue
        if col == "wheat_mu" and land.fallow(w, acc["id"]):
            continue  # resting this season
        from . import tenancy
        young = acc["young_mu"] * land.young_share(w, acc) if col == "rice_mu" else 0
        mu, rented = tenancy.farmed(w, acc, col, young)   # only as much as the household's hands can work
        unit = per_mu * cond * water * land.fert_factor(acc["fertility"])
        amount = round(mu * unit, 1)
        if amount <= 0:
            continue
        produce(w, acc["id"], amount)
        per_household[acc["id"]] = amount
        total += amount
        for r, worked in rented:
            rent = floor1(worked * unit * r["rent_share"])
            if rent > 0 and (w.members(r["landlord"]) or r["landlord"] == "h_yicang"):
                rent = round(rent + tenancy.arrears_of(w, r["landlord"], acc["id"]), 1)  # last season's shortfall first
                paid = floor1(min(rent, w.account(acc["id"])["food"]))
                if paid > 0:
                    w.transfer(acc["id"], r["landlord"], food=paid)
                tenancy.set_arrears(w, r["landlord"], acc["id"], round(rent - paid, 1))
                parts.append(f"{acc['name']}交{w.account(r['landlord'])['name']}租子{cal.cn_dou(paid)}"
                             + (f"（还欠{cal.cn_dou(rent - paid)}）" if rent - paid >= 0.1 else ""))
        if acc["landlord"]:
            rent = floor1(amount * acc["rent_share"])
            w.transfer(acc["id"], acc["landlord"], food=rent)
            parts.append(f"{acc['name']}交{w.name(acc['landlord'])}租子{cal.cn_dou(rent)}")
    parts.insert(0, f"有名有姓的各家共收{crop}{cal.cn_dou(total)}")
    from . import villagers
    if villagers.enabled(w):
        from . import granary
        yitian = granary.group_harvest(w, per_mu * cond * water) if col == "rice_mu" else 0.0
        got, sold = villagers.harvest(w, col, per_mu * cond * water, _sell_to_sellers)
        parts.append(f"其余村民各家收{crop}{cal.cn_dou(got)}，把{cal.cn_dou(sold)}新粮卖给粮仓和磨坊")
        if yitian:
            parts.append(f"佃种义田的人家交义仓租子{cal.cn_dou(yitian)}")
    else:
        # The other villagers sell part of their own harvest to the grain sellers.
        village_sale = round(sale * cond, 1)
        produce(w, "g_village", village_sale)
        # New grain floods in at harvest, so it changes hands near the ordinary price, not the hungry-season price.
        sold = _sell_to_sellers(w, "g_village", village_sale, int(min(w.price(), w.cfg["base_price"]) * 0.7))
        parts.append(f"其余村民把{cal.cn_dou(sold)}新粮卖给粮仓和磨坊")
        leftover = w.account("g_village")["food"]
        if leftover > 0:
            w.consume("g_village", leftover)  # kept for their own tables
    ev = w.event("harvest", f"{crop}熟，{quality}（年景{int(cond * 100)}分）。" + "；".join(parts) + "。",
                 causes=[w.turn_event()] + rain_events,
                 data={"crop": crop, "condition": cond, "households": per_household, "village_sold": sold},
                 important=True)
    return ev


def _sell_to_sellers(w: World, src: str, qty: float, unit_price: int) -> float:
    remaining = qty
    gt = w.cfg.get("tunables", {}).get("grain_trade") or {} if w.cfg.get("architecture", 1) >= 2 else {}
    keep = {}
    if gt.get("buy_cash_share"):
        # A dealer keeps some cash back when buying the harvest, so it is not left without a coin for months.
        keep = {s["id"]: int(s["money"] * (1 - gt["buy_cash_share"]))
                for s in w.con.execute("SELECT id, money FROM accounts WHERE seller = 1 AND closed = 0")}
    for share in (True, False):  # first each seller takes its share, then whoever has money takes the rest
        sellers = w.con.execute("SELECT * FROM accounts WHERE seller = 1 AND closed = 0 AND id != ?"
                                " ORDER BY money DESC, id", (src,)).fetchall()
        for s in sellers:
            if remaining <= 0:
                break
            can_afford = max(0, s["money"] - keep.get(s["id"], 0)) // max(unit_price, 1)
            cap = qty * (0.7 if s["id"] == "h_qian" else 0.3) + 0.5 if share else remaining
            take = floor1(min(remaining, can_afford, cap))
            if take <= 0:
                continue
            w.transfer(s["id"], src, money=int(take * unit_price))
            w.transfer(src, s["id"], food=take)
            remaining = round(remaining - take, 1)
    return round(qty - remaining, 1)


def village_scale(w: World) -> float:
    return w.account("g_village")["size"] / w.cfg["village_base_size"]


def village_demand(w: World, turn: int) -> float:
    t = cal.tiy(turn)
    for lo, hi, amount in w.cfg["village_demand"]:
        if lo <= t <= hi:
            return round(float(amount) * village_scale(w), 1)
    return 0.0


def offered_stock(w: World, turn: int) -> dict[str, float]:
    out = {}
    for s in w.con.execute("SELECT * FROM accounts WHERE seller = 1 AND closed = 0 ORDER BY id"):
        free = max(0.0, s["food"] - s["reserve"])
        if s["hoard_until"] >= turn:
            free *= 0.3
        out[s["id"]] = floor1(free)
    return out


def set_price(w: World) -> int:
    t = w.turn
    offered = sum(offered_stock(w, t).values())
    named_need = sum(w.need(p) for p in w.people())
    k = cal.tiy(t)
    wheat, rice = w.cfg["wheat_harvest_turn"], w.cfg["rice_harvest_turn"]
    left = (wheat - k) if k < wheat else (rice - k) if k < rice else (cal.TURNS_PER_YEAR - k + wheat)
    left = max(left, 1)
    from . import villagers
    gt = w.cfg.get("tunables", {}).get("grain_trade") or {} if w.cfg.get("architecture", 1) >= 2 else {}
    if gt and k < wheat:
        # The grain dealers know the wheat harvest only carries part of the way to the rice: they reckon on
        # part of the summer too, so a spring stock is not sold off as if the wheat would fill every bowl.
        left += int((rice - wheat) * gt.get("summer_share", 0.5))
    village = villagers.demand(w, left) if villagers.enabled(w) else sum(village_demand(w, x) for x in range(t, t + left))
    demand = village + named_need * left * 0.25
    if gt:
        dry = sum(1 for r in w.con.execute("SELECT rain FROM weather WHERE turn > ? AND turn <= ?",
                                           (t - gt.get("dry_lookback", 6), t)) if r[0] <= gt.get("dry_rain", 0))
        if dry >= gt.get("dry_turns", 2):
            demand *= gt.get("dry_factor", 1.3)  # a dry season: they expect a poor harvest and hold back
    from . import shop
    if shop.stances_on(w):
        # Only buyers who can pay (or get credit) count: rice nobody can buy does not hold the price up.
        demand *= _can_pay_share(w, demand)
    ratio = demand / offered if offered > 0 else 5.0
    if shop.stances_on(w):
        # Each head's stance for the season: how far above or below the going rate, and the least he will take.
        floor, level = shop.stance_terms(w, offered_stock(w, t))
        market = min(5.0, ratio ** 0.8) * level
    else:
        floor = shop.price_floor(w, offered_stock(w, t)) if shop.enabled(w) else 0.6  # who runs the shops decides
        market = min(5.0, ratio ** 0.8)
    target = w.cfg["base_price"] * (w.ws("price_mult", 1.0) or 1.0) * max(floor, market)
    old = w.price(t - 1)
    price = int(round(0.5 * old + 0.5 * target))
    causes = [w.turn_event(), w.weather()["event"]]
    prev_ev = w.price_event(t - 1)
    if prev_ev:
        causes.append(prev_ev)
    harvest_ev = w.con.execute("SELECT id FROM events WHERE turn = ? AND kind = 'harvest'", (t,)).fetchone()
    if harvest_ev:
        causes.append(harvest_ev["id"])
    for h in w.con.execute("SELECT id FROM events WHERE kind = 'hoard' AND turn >= ?", (t - 2,)):
        causes.append(h["id"])
    change = (price - old) / old if old else 0
    trend = "涨" if price > old else "落" if price < old else "平"
    ev = w.event("price", f"米价每斗{cal.cn_num(price)}文（{trend}）；粮仓和磨坊可卖存粮{cal.cn_dou(offered)}。",
                 causes=causes, data={"price": price, "offered": offered, "demand": demand},
                 important=abs(change) >= 0.15)
    w.con.execute("INSERT INTO prices VALUES (?,?,?,?,?)", (t, price, offered, demand, ev))
    return ev


def _can_pay_share(w: World, demand: float) -> float:
    """Of the grain wanted until the next harvest, the share its buyers could pay for at the current price: the
    money in their hands and what the shops would let them have on credit."""
    price = max(w.price(w.turn - 1) or w.cfg["base_price"], 1)
    money = w.con.execute("SELECT COALESCE(SUM(money), 0) FROM accounts WHERE (kind = 'household' AND seller = 0"
                          " AND closed = 0 AND id != 'h_yicang') OR id LIKE 'gv_%'").fetchone()[0]
    from . import shop
    credit = shop.credit_total(w) * price
    return max(0.05, min(1.0, (money + credit) / max(demand * price, 1)))


def econ_tun(w: World) -> dict:
    return w.cfg.get("tunables", {}).get("economy") or {}


def outside_share(w: World) -> float:
    """How much of the village's usual takings from outside (mountain goods and crafts sold beyond the pass)
    come in this turn (economy.outside_income): none while the pass is shut, less with soldiers about, and as
    much as trade in the times allows."""
    oi = econ_tun(w).get("outside_income")
    if not oi:
        return 1.0
    if not w.weather()["pass_open"]:
        return oi.get("pass_closed", 0.0)
    share = 1.0
    from . import troops
    if troops.pending(w):
        share *= oi.get("troops", 0.5)
    if oi.get("follow_trend"):
        from .trend import stage
        s = stage(w)
        share *= s["trader"] if s else 1.0
    return share


def income(w: World) -> int:
    t = w.turn
    w.transfer("g_outside", "g_village", money=int(w.cfg["village_income"] * village_scale(w) * outside_share(w)))
    total = 0
    away_no_pay = econ_tun(w).get("away_no_pay")
    for p in w.people():
        if p["sick"] or p["income"] <= 0:
            continue
        if away_no_pay and p["away_until"] > t:
            continue  # working outside: nobody is doing his job in the village
        amount = p["income"]
        if p["id"] == "lin_qing" and cal.season(t) == "winter":
            amount = 0  # no herbs in winter
        if amount and w.account("g_village")["money"] >= amount:
            w.transfer("g_village", p["household"], money=amount)
            total += amount
    for acc in w.con.execute("SELECT * FROM accounts WHERE temple_income > 0 ORDER BY id").fetchall():
        gift = min(acc["temple_income"], w.account("g_village")["money"])  # offerings only from what the village has
        if gift > 0:
            w.transfer("g_village", acc["id"], money=gift)
    from . import villagers
    villagers.wages(w)
    # Salt, cloth, oil, tools: everyday costs paid to the other villagers, as far as each household can.
    spent = 0
    credit = econ_tun(w).get("living_credit")
    owed = (w.ws("living_owed", {}) or {}) if credit else {}
    cut = []
    for acc in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0 ORDER BY id").fetchall():
        cost = sum(w.cfg["living_cost_child"] if w.is_child(m) else w.cfg["living_cost_adult"] for m in w.members(acc["id"]))
        due = cost + owed.get(acc["id"], 0)  # what is owed from before is paid off first
        pay = min(due, acc["money"])
        if pay > 0:
            w.transfer(acc["id"], "g_village", money=pay)
            spent += pay
        if credit:
            # What it cannot pay is taken on credit at the village's shops, up to a few turns' worth; past that
            # nobody gives it more, and the household goes without.
            left = due - pay
            limit = cost * credit.get("limit_turns", 6)
            if left > limit:
                cut.append(acc["id"])
                left = limit
            if left > 0:
                owed[acc["id"]] = left
            else:
                owed.pop(acc["id"], None)
    if credit:
        w.set_ws("living_owed", owed)
        w.set_ws("credit_cut", cut)
    return w.event("income", f"各家照常做工，工钱和香火共{cal.cn_num(total)}文入账；油盐布匹等日常开销共{cal.cn_num(spent)}文。",
                   causes=[w.turn_event()], data={"total": total, "spent": spent})


def buy(w: World, buyer: str, qty: float, price: int, offered: dict[str, float]) -> float:
    """Buy up to qty from the sellers at price, spreading across whoever has stock. With the shop heads' stances
    each shop asks this buyer its own price (kin and friends get something off) and the buyer goes to the
    cheapest first; a household short of money takes what the shops will let it have on credit."""
    from . import shop
    got = 0.0
    named = shop.stances_on(w) and w.account(buyer)["kind"] == "household"
    asks = {sid: (shop.price_for(w, sid, buyer, price) if named else price) for sid in offered if sid != buyer}
    for sid in sorted(asks, key=lambda s: (asks[s], -offered[s], s)):
        if got >= qty:
            break
        p = asks[sid]
        take = floor1(min(qty - got, offered[sid], w.account(buyer)["money"] / max(p, 1)))
        if take <= 0:
            continue
        w.transfer(buyer, sid, money=min(w.account(buyer)["money"], int(round(take * p))))
        w.transfer(sid, buyer, food=take)
        offered[sid] = round(offered[sid] - take, 1)
        got = round(got + take, 1)
    if named and got < qty:
        for sid in sorted(asks, key=lambda s: (asks[s], s)):
            if got >= qty:
                break
            take = floor1(min(qty - got, offered[sid], shop.credit_room(w, sid, buyer, asks[sid])))
            if take <= 0:
                continue
            w.transfer(sid, buyer, food=take)
            shop.on_credit(w, sid, buyer, take, asks[sid])
            offered[sid] = round(offered[sid] - take, 1)
            got = round(got + take, 1)
    return got


def market(w: World) -> int:
    t = w.turn
    price = w.price()
    offered = offered_stock(w, t)
    from . import villagers
    grouped = villagers.enabled(w)
    if grouped:
        got = villagers.buy_pass(w, price, offered, 0.5, buy)   # half now, the rest after the named households
    else:
        # The other villagers tighten their belts (wild greens, roots) when rice is dear.
        want = round(village_demand(w, t) * min(1.0, w.cfg["base_price"] / price) ** 0.8, 1)
        got = buy(w, "g_village", want, price, offered)
        w.consume("g_village", w.account("g_village")["food"])
        unmet = round(want - got, 1)
    bought = {}
    for acc in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND seller = 0 AND closed = 0"
                             " ORDER BY id").fetchall():
        need = w.household_need(acc["id"])
        if need == 0:
            continue
        # When rice is dear people buy hand to mouth; when it is cheap after harvest, the sensible lay
        # grain in for the lean months, as far as their money and their head for accounts allow.
        cover = 3 if price <= w.cfg["base_price"] * 1.3 else 1.5
        head = _head(w, acc["id"])
        rng = w.rng("stock", t, acc["id"])
        if price <= w.cfg["base_price"] * 0.85 and head is not None:
            sensible = head["numeracy"] >= 1 and rng.random() * 100 < head["rationality"]
            if sensible:
                cover = 12
            elif head["numeracy"] == 0:
                cover = 3 * (0.4 + 0.6 * rng.random())
        if acc["food"] >= need * min(cover, 2) * (1 if cover <= 3 else 4):
            continue
        qty = round(need * cover - acc["food"], 1)
        qty = round(min(qty, acc["money"] * 0.7 / price), 1) if cover > 3 else qty
        if qty <= 0:
            continue
        n = buy(w, acc["id"], qty, price, offered)
        if n:
            bought[acc["id"]] = n
    if grouped:
        got = round(got + villagers.buy_pass(w, price, offered, 1.0, buy), 1)
        unmet = villagers.eat(w, price)
    mood = _mood(w)
    mood += int(round((60 - mood) * 0.1))  # moods drift back toward ordinary
    if unmet > 0:
        mood -= 10
    if price > 150:
        mood -= 5
    # Neighbours going hungry weigh on everyone, not just the other villagers' own shortfall.
    households = [a["id"] for a in w.con.execute("SELECT id FROM accounts WHERE kind = 'household' AND closed = 0")]
    hungry = sum(1 for h in households if any(m["hunger"] for m in w.members(h)))
    share = hungry / len(households) if households else 0
    mood -= int(round(20 * share))
    if w.weather()["rain"] == 0:
        mood -= 3  # a drought worries everyone, before any grain runs out
    if price < 110 and unmet == 0 and share == 0:
        mood += 4
    mood = max(0, min(100, mood))
    from . import mood as moods
    if moods.enabled(w):
        mood = moods.update(w, price, unmet)
    w.con.execute("INSERT INTO village VALUES (?,?,?,?)", (t, w.account("g_village")["size"], mood, unmet))
    summary = f"其余村民买粮{cal.cn_dou(got)}"
    if unmet > 0:
        summary += f"，还有{cal.cn_dou(unmet)}买不到"
    summary += f"；各家共买粮{cal.cn_dou(sum(bought.values()))}。"
    prev_unmet = w.con.execute("SELECT unmet FROM village WHERE turn = ?", (t - 1,)).fetchone()
    ev = w.event("market", summary, causes=[w.turn_event(), w.price_event()],
                 data={"village": got, "unmet": unmet, "households": bought},
                 important=unmet > 0 and not (prev_unmet and prev_unmet["unmet"] > 0))
    if mood < 30 and _mood(w, t - 1) >= 30:
        w.event("unrest", "村里怨声四起，都说粮价是被人抬起来的。", causes=[ev], important=True)
    if mood < 15 and _mood(w, t - 1) >= 15:
        w.event("unrest", "几十个买不到粮的村民聚到钱家大院门口，求开仓平粜。", causes=[ev],
                place="qianjia", important=True)
    return ev


def _head(w: World, aid: str):
    adults = [m for m in w.members(aid) if not w.is_child(m)]
    return sorted(adults, key=lambda m: (-m["age"], m["id"]))[0] if adults else None


def _mood(w: World, turn: int | None = None) -> int:
    turn = w.turn if turn is None else turn
    row = w.con.execute("SELECT mood FROM village WHERE turn <= ? ORDER BY turn DESC LIMIT 1",
                        (turn,)).fetchone()
    return row["mood"] if row else 60


def adjust_mood(w: World, delta: int) -> None:
    t = w.turn
    from . import mood as moods
    if moods.enabled(w):
        moods.shift_all(w, delta)
    row = w.con.execute("SELECT mood FROM village WHERE turn = ?", (t,)).fetchone()
    if row:
        w.con.execute("UPDATE village SET mood = ? WHERE turn = ?", (max(0, min(100, row["mood"] + delta)), t))


def orphans(w: World) -> None:
    """Households of children only are fed from the clan granary while it has grain. With the clan granary
    tunables, so are households of the old alone (孤老) who have neither grain nor money; in a famine the
    children come first and the old only while the granary keeps some grain back for the working families."""
    from . import unrest
    cg = w.cfg.get("tunables", {}).get("clan_granary") or {}
    old_age = cg.get("elder_age", 0) if w.cfg.get("architecture", 1) >= 2 else 0
    price = w.price()
    rows = w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0 ORDER BY id").fetchall()
    kids = [a for a in rows if w.members(a["id"]) and all(w.is_child(m) for m in w.members(a["id"]))]
    elders = [a for a in rows if old_age and w.members(a["id"]) and a["id"] != "h_yicang"
              and all(m["age"] >= old_age for m in w.members(a["id"]))
              and a["money"] < price * w.household_need(a["id"]) * 2]
    mixed = [a for a in rows if cg.get("old_with_young") and old_age and a not in kids + elders
             and a["id"] != "h_yicang" and _old_and_young(w, a["id"], old_age)
             and a["money"] < price * w.household_need(a["id"]) * 2]
    famine = bool(elders) and unrest.famine(w)
    for acc in kids + elders + mixed:
        members = w.members(acc["id"])
        is_old = acc in elders
        need = w.household_need(acc["id"])
        if acc["food"] >= need:
            continue
        stock = w.account("h_yicang")["food"]
        if is_old and famine and stock <= cg.get("elder_famine_keep", 30):
            continue  # in a famine the granary keeps what is left for the families with children and workers
        give = floor1(min(need * 2, stock - (cg.get("elder_famine_keep", 30) if is_old and famine else 0)))
        if give <= 0:
            continue
        w.transfer("h_yicang", acc["id"], food=give)
        first = not w.con.execute("SELECT 1 FROM events WHERE kind = 'orphan_care' AND actors LIKE ?",
                                  (f'%"{members[0]["id"]}"%',)).fetchone()
        who = "孤老" if is_old else "相依为命的一老一小" if acc in mixed else "无依无靠的"
        w.event("orphan_care", f"祠堂按族规从义仓拨{cal.cn_dou(give)}米给{who}{'、'.join(m['name'] for m in members)}。",
                causes=[w.turn_event()], actors=[m["id"] for m in members], place="citang", important=first)


def _old_and_young(w: World, aid: str, old_age: int) -> bool:
    """Only the old and children live here: nobody of working age (clan_granary.old_with_young)."""
    members = w.members(aid)
    return bool(members) and all(w.is_child(m) or m["age"] >= old_age for m in members) \
        and any(w.is_child(m) for m in members) and any(m["age"] >= old_age for m in members)


def dependents_only(w: World, aid: str) -> bool:
    """Children alone, the old alone, or the old with children: the households the clan granary feeds."""
    cg = w.cfg.get("tunables", {}).get("clan_granary") or {}
    old_age = cg.get("elder_age", 60)
    members = w.members(aid)
    return bool(members) and all(w.is_child(m) or m["age"] >= old_age for m in members)


def eat(w: World, market_event: int) -> None:
    for acc in w.con.execute("SELECT * FROM accounts WHERE kind = 'household' AND closed = 0 ORDER BY id").fetchall():
        members = [m for m in w.members(acc["id"]) if m["away_until"] <= w.turn]
        if not members:
            continue
        food = acc["food"]
        # Children eat first, then adults by age.
        order = sorted(members, key=lambda p: (not w.is_child(p), p["age"], p["id"]))
        hungry = []
        eaten = 0.0
        for p in order:
            need = w.need(p)
            if food - eaten + 1e-9 >= need:
                eaten += need
                if p["hunger"]:
                    w.con.execute("UPDATE people SET hunger = 0 WHERE id = ?", (p["id"],))
                if p["sick"]:
                    w.con.execute("UPDATE people SET sick = 0 WHERE id = ?", (p["id"],))
                    w.event("recover", f"{p['name']}吃饱了饭，病好了。", causes=[market_event],
                            actors=[p["id"]], place=p["home"])
            else:
                eaten += max(0.0, food - eaten)
                hungry.append(p)
        w.consume(acc["id"], round(min(eaten, food), 3))
        if hungry:
            names = "、".join(p["name"] for p in hungry)
            ev = w.event("hunger", f"{acc['name']}断粮，{names}挨饿。", causes=[market_event, w.price_event()],
                         data={"household": acc["id"]},
                         actors=[p["id"] for p in hungry], place=hungry[0]["home"],
                         important=any(p["hunger"] == 0 for p in hungry))
            for p in hungry:
                w.con.execute("UPDATE people SET hunger = hunger + 1 WHERE id = ?", (p["id"],))
                if p["hunger"] + 1 >= 2 and not p["sick"]:
                    w.con.execute("UPDATE people SET sick = 1 WHERE id = ?", (p["id"],))
                    w.event("sick", f"{p['name']}饿病了，做不了工。", causes=[ev], actors=[p["id"]],
                            place=p["home"], important=True)


def debts(w: World) -> None:
    t = w.turn
    te = w.turn_event()
    from .actions import debt_tun
    cap = debt_tun(w)["cap_times_principal"]
    work_off(w)
    for d in w.con.execute("SELECT * FROM debts WHERE status IN ('open', 'overdue') ORDER BY id").fetchall():
        # 一本一利: interest stops once what is owed reaches the cap (twice the principal by default).
        balance = round(min(d["balance"] * (1 + d["rate"]), max(d["balance"], d["principal"] * cap)), 2)
        w.con.execute("UPDATE debts SET balance = ? WHERE id = ?", (balance, d["id"]))
        borrower = w.account(d["borrower"])
        lender_name, borrower_name = w.name(d["lender"]), w.name(d["borrower"])
        keep = int(w.household_need(d["borrower"]) * w.price() * 2)
        if d["note"] == "社仓借粮" and (d["status"] == "overdue" or d["due"] == t):
            from . import granary
            if granary.repay_in_grain(w, d):
                continue
            d = w.con.execute("SELECT * FROM debts WHERE id = ?", (d["id"],)).fetchone()
            balance = d["balance"]
        if d["status"] == "open" and d["due"] == t:
            pay = min(int(round(balance)), max(0, borrower["money"] - keep))
            if pay >= int(round(balance)):
                w.transfer(d["borrower"], d["lender"], money=int(round(balance)))
                w.con.execute("UPDATE debts SET balance = 0, status = 'paid' WHERE id = ?", (d["id"],))
                _forget_grain(w, d)
                w.event("debt_paid", f"{borrower_name}到期还清欠{lender_name}的{cal.cn_num(balance)}文。",
                        causes=[te, d["origin_event"]], data={"debt": d["id"]})
            else:
                if pay > 0:
                    w.transfer(d["borrower"], d["lender"], money=pay)
                rest = round(balance - pay, 2)
                w.con.execute("UPDATE debts SET balance = ?, status = 'overdue' WHERE id = ?", (rest, d["id"]))
                first = not w.con.execute("SELECT 1 FROM events WHERE kind = 'default' AND data = ?",
                                          (jdump({"debt": d["id"]}),)).fetchone()
                since = w.con.execute("SELECT turn FROM events WHERE kind IN ('default', 'extend', 'lend', 'borrow')"
                                      " AND data = ? ORDER BY turn DESC LIMIT 1", (jdump({"debt": d["id"]}),)).fetchone()
                rows = w.con.execute("SELECT data FROM events WHERE kind = 'repay' AND turn > ?",
                                     (since["turn"] if since else 0,))
                earlier = sum(x.get("amount", 0) for x in (json.loads(r["data"]) for r in rows) if x.get("debt") == d["id"])
                paid_text = (f"此前已陆续还了{cal.cn_num(earlier)}文，到期这一旬" if earlier else "") + \
                    (f"只还得出{cal.cn_num(pay)}文" if pay else "再拿不出钱")
                w.event("default", f"{borrower_name}欠{lender_name}的债到期，{paid_text}，"
                                   f"尚欠{cal.cn_num(rest)}文。", causes=[te, d["origin_event"], w.price_event()],
                        actors=[m["id"] for m in w.members(d["borrower"])], data={"debt": d["id"]},
                        important=first)
        elif d["status"] == "overdue" and borrower["money"] - keep >= int(round(balance)):
            w.transfer(d["borrower"], d["lender"], money=int(round(balance)))
            w.con.execute("UPDATE debts SET balance = 0, status = 'paid' WHERE id = ?", (d["id"],))
            _forget_grain(w, d)
            w.event("debt_paid", f"{borrower_name}凑够了钱，还清拖欠{lender_name}的{cal.cn_num(balance)}文。",
                    causes=[te, d["origin_event"]], data={"debt": d["id"]}, important=True)


def _forget_grain(w: World, d) -> None:
    if d["note"] == "社仓借粮":
        from . import granary
        granary.settle_money(w, d["id"])


def work_off(w: World) -> None:
    """Someone working off a household's debt at the lender's: each turn's labour comes off what is owed."""
    from .actions import debt_tun
    t = debt_tun(w)
    bonded = w.ws("bonded", {}) or {}
    for pid in sorted(bonded):
        b = bonded[pid]
        d = w.con.execute("SELECT * FROM debts WHERE id = ?", (b["debt"],)).fetchone()
        p = w.person(pid)
        if d is None or d["status"] not in ("open", "overdue") or not p["alive"] or w.turn > b["until"]:
            bonded.pop(pid)
            if d is not None and p["alive"]:
                w.event("bonded_end", f"{p['name']}在{w.name(d['lender'])}家做工抵债期满回家。",
                        causes=[w.turn_event(), b["event"]], actors=[pid])
            continue
        rest = round(max(0.0, d["balance"] - t["work_off_per_turn"]), 2)
        w.con.execute("UPDATE debts SET balance = ?, status = ? WHERE id = ?",
                      (rest, "paid" if rest < 1 else d["status"], d["id"]))
        if rest < 1:
            bonded.pop(pid)
            w.event("debt_paid", f"{p['name']}在{w.name(d['lender'])}家做工，把债抵清了。",
                    causes=[w.turn_event(), b["event"]], actors=[pid], data={"debt": d["id"]}, important=True)
    w.set_ws("bonded", bonded)


def granary(w: World) -> int | None:
    """Each autumn the farming households give grain to the clan granary (义仓)."""
    if cal.tiy(w.turn) != w.cfg["granary_turn"]:
        return None
    raised = w.fact("R4")["truth"] == 1 and cal.year_of(w.turn) == 1
    rate = w.cfg["granary_raised_per_mu"] if raised else w.cfg["granary_per_mu"]
    price = w.price()
    parts, short, ages = [], [], {}
    for acc in w.con.execute("SELECT * FROM accounts WHERE rice_mu + wheat_mu > 0 AND closed = 0 ORDER BY id").fetchall():
        if not w.members(acc["id"]):
            continue
        if (w.cfg.get("tunables", {}).get("clan_granary") or {}).get("levy_spares_dependents") \
                and dependents_only(w, acc["id"]):
            continue  # the granary would only hand it back to them
        due = round((acc["rice_mu"] + acc["wheat_mu"]) * rate, 1)
        ages[acc["id"]] = [m["age"] for m in w.members(acc["id"])]
        food_part = floor1(min(due, acc["food"]))
        if food_part > 0:
            w.transfer(acc["id"], "h_yicang", food=food_part)
        rest_money = int(round((due - food_part) * price))
        paid_money = min(rest_money, acc["money"])
        if paid_money > 0:
            w.transfer(acc["id"], "h_yicang", money=paid_money)
        if paid_money < rest_money:
            short.append(acc["name"])
        parts.append(due)
    village_share = round(min(20 * village_scale(w), w.account("g_village")["money"] / max(price, 1)), 1)
    if village_share > 0:
        w.transfer("g_village", "h_yicang", money=int(village_share * price))
    adjust_mood(w, -8 if raised else -2)
    sheng = cal.cn_num(round(rate * 10))
    summary = ("今年祠堂多收一倍，" if raised else "") + \
        f"各家往义仓交粮，每亩{sheng}升，{cal.cn_num(len(parts))}户共交{cal.cn_dou(sum(parts))}。"
    if short:
        summary += "交不齐的：" + "、".join(short) + "。"
    causes = [w.turn_event()]
    r4 = w.fact("R4")
    if raised and r4["source_event"]:
        causes.append(r4["source_event"])
    return w.event("granary", summary, causes=causes, actors=["hu_delu"], place="citang", important=True,
                   data={"ages": ages})


def return_home(w: World, acted: set[str]) -> None:
    te = w.turn_event()
    for p in w.people():
        if p["location"] == p["home"] or p["id"] in acted or p["away_until"] > w.turn:
            continue
        # Someone who went somewhere on purpose stays a turn to do what they went for.
        if w.con.execute("SELECT 1 FROM events WHERE kind = 'move' AND decision IS NOT NULL AND turn >= ?"
                         " AND actors = ?", (w.turn - 1, jdump([p["id"]]))).fetchone():
            continue
        days = w.path_days(p["location"], p["home"])
        if days is not None and days <= w.cfg["days_per_turn"]:
            w.con.execute("UPDATE people SET location = home WHERE id = ?", (p["id"],))
            w.event("move", f"{p['name']}从{w.name(p['location'])}回到{w.name(p['home'])}。",
                    causes=[te, w.weather()["event"]], actors=[p["id"]], place=p["home"])


def talkative(w: World, speaker: str, listener: str, gt: dict) -> float:
    """How readily this person passes a story on. With the gossip tunables, only loose tongues spread news
    around; everyone else tells only the people closest to them, and less often."""
    if not gt:
        return 1.0
    traits = set(json.loads(w.person(speaker)["traits"]))
    if traits & psyche.MOUTHY:
        return gt.get("mouthy", 1.0)
    if traits & set(gt.get("quiet_traits", [])):
        return 0.0
    if w.trust(listener, speaker) >= gt.get("close_trust", 30):
        return gt.get("close_share", 0.3)
    return 0.0


def gossip(w: World) -> None:
    t = w.turn
    rng = w.rng("gossip", t)
    gt = w.cfg.get("tunables", {}).get("gossip") or {}
    te = w.turn_event()
    town = {"cunkou", "citang", "qianjia", "cundong"}
    visitors = [p["id"] for p in w.people()
                if p["location"] in town and not w.is_child(p) and rng.random() < 0.25]
    since = w.turn - 18
    for place in w.con.execute("SELECT * FROM places ORDER BY id").fetchall():
        present = sorted(set(w.present_at(place["id"])) | (set(visitors) if place["id"] == "cunkou" else set()))
        learned = []
        known = {pid: {r[0] for r in w.con.execute("SELECT fact FROM knowledge WHERE person = ?", (pid,))}
                 for pid in present}
        for speaker in present:
            for f in w.spreading_facts(speaker, since):
                if f["spread"] <= 0:
                    continue
                for listener in present:
                    if listener == speaker or f["id"] in known[listener]:
                        continue
                    if f["subject"] == listener:
                        continue  # nobody gossips about you to your face
                    talk = talkative(w, speaker, listener, gt)
                    if talk <= 0:
                        continue
                    if rng.random() < place["gossip"] * f["spread"] * talk and rumor.believes(w, listener, speaker, rng):
                        learned.append((listener, speaker, f))
        if not learned:
            continue
        causes = sorted({te} | {f["source_event"] for _, _, f in learned if f["source_event"]})
        text = "；".join(f"{w.name(l)}从{w.name(s)}那里听说“{f['text']}”" for l, s, f in learned[:6])
        if len(learned) > 6:
            text += f"等{cal.cn_num(len(learned))}件"
        rumor_first = any(f["kind"] in ("rumor", "deed") for _, _, f in learned)
        ev = w.event("gossip", f"{place['name']}：{text}。", causes=causes, place=place["id"],
                     actors=sorted({l for l, _, _ in learned}),
                     data={"learned": [[l, s, f["id"]] for l, s, f in learned], "rumor": rumor_first})
        for listener, speaker, f in learned:
            fid = f["id"]
            if f["kind"] in ("rumor", "secret", "deed") and f["subject"] and w.is_person(f["subject"]):
                sp = w.person(speaker)
                if gt.get("retell"):
                    fid = rumor.retell(w, f, sp, w.person(f["subject"]), rng, gt, psyche.MOUTHY, ev)
                elif rng.random() < rumor.distortion_chance(w, sp, w.person(f["subject"]), psyche.MOUTHY, gt.get("distortion")) and \
                        not any(e in f["text"] for e in psyche.EMBELLISHMENTS):
                    fid = rumor.distort(w, f, speaker, rng, psyche.EMBELLISHMENTS, ev)
                if fid != f["id"]:
                    w.event("distort", f"{sp['name']}跟{w.name(listener)}说起“{f['text']}”时添了油加了醋："
                                       f"“{w.fact(fid)['text']}”。", causes=[ev], actors=[speaker, listener],
                            place=place["id"], data={"fact": fid, "from": f["id"]})
            w.learn(listener, fid, speaker, ev)


def fade_rumors(w: World) -> None:
    """Old rumors are talked about less and less."""
    w.con.execute("UPDATE facts SET spread = round(spread * 0.97, 4) WHERE kind = 'rumor' AND spread > 0.02")


def snapshot(w: World) -> None:
    for acc in w.con.execute("SELECT * FROM accounts WHERE (kind != 'group' AND closed = 0) OR id = 'g_village'"
                             " ORDER BY id"):
        w.con.execute("INSERT INTO snapshots VALUES (?,?,?,?)", (w.turn, acc["id"], acc["food"], acc["money"]))


def totals(w: World) -> tuple[int, float]:
    m, f = w.con.execute("SELECT COALESCE(SUM(money), 0), COALESCE(SUM(food), 0) FROM accounts").fetchone()
    return int(m), float(f)


GIFT_PHASES = ("粮铺赈济", "向某人求助", "送钱或送米给某人", "拿粮施粥或接济某人")


def check_invariants(w: World, start: tuple[int, float] | None = None) -> None:
    bad = w.con.execute("SELECT id, food, money FROM accounts WHERE food < -1e-6 OR money < 0").fetchall()
    if bad:
        raise InvariantError("negative account: " + jdump([dict(r) for r in bad]))
    strict = w.cfg.get("architecture", 1) >= 2 and (w.cfg.get("tunables", {}).get("checks") or {}).get("strict")
    if strict and start is not None:
        # Money only moves between accounts (the outside world is an account too); grain only enters by the
        # harvest and leaves by being eaten or spoiling. Both are recorded in flows, so the totals must match them.
        money, food = totals(w)
        moved = w.con.execute("SELECT COALESCE(SUM(money), 0), COALESCE(SUM(food), 0) FROM flows WHERE turn = ?",
                              (w.turn,)).fetchone()
        if money != start[0] or moved[0] != 0:
            raise InvariantError(f"money not conserved in turn {w.turn}: {start[0]} -> {money}, flows {moved[0]}")
        if abs((food - start[1]) - moved[1]) > 0.05:
            raise InvariantError(f"grain changed outside harvest and eating in turn {w.turn}: "
                                 f"{start[1]:.2f} -> {food:.2f}, recorded {moved[1]:.2f}")
        # A household that gave grain away this turn does not go hungry the same turn.
        for aid, in w.con.execute(f"SELECT DISTINCT account FROM flows WHERE turn = ? AND food < 0 AND phase IN"
                                  f" ({','.join('?' * len(GIFT_PHASES))})", (w.turn, *GIFT_PHASES)):
            if w.con.execute("SELECT 1 FROM events WHERE turn = ? AND kind = 'hunger' AND"
                             " json_extract(data, '$.household') = ?", (w.turn, aid)).fetchone():
                raise InvariantError(f"{aid} gave grain away and went hungry in turn {w.turn}")
        # Nobody working outside the mountains makes a decision in the village.
        away = w.con.execute("SELECT d.person FROM decisions d JOIN ventures v ON v.person = d.person WHERE d.turn = ?"
                             " AND v.kind = '外出做工' AND v.start < ? AND ? < v.due", (w.turn, w.turn, w.turn)).fetchone()
        if away:
            raise InvariantError(f"{away[0]} decided in the village while working outside in turn {w.turn}")
    for e in w.con.execute("SELECT id, kind, causes, decision FROM events WHERE turn = ?", (w.turn,)):
        if e["kind"] not in ("turn", "seed") and not json.loads(e["causes"]) and e["decision"] is None:
            raise InvariantError(f"event {e['id']} has no cause")
